"""Unit tests for Task 4: Evaluation Dataset, Gold SQL verification, Metrics, and Mock Runner."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path

import pytest

from backend.app.agent.guardrail import SQLGuardrail
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.introspection import introspect_sqlite_schema
from backend.app.db.seed_db import seed_database
from backend.app.schemas.agent import (
    AgentResponse,
    ChartConfig,
    ExecutionTrace,
    TokenUsage,
    TraceStep,
)
from eval.metrics import (
    EvalCase,
    compare_result_sets,
    compute_eval_summary,
    evaluate_case,
)
from eval.run_eval import DEFAULT_DATASET_PATH, load_dataset, run_benchmark


@pytest.fixture(scope="module")
def eval_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Use seeded data/retail.db if present, otherwise seed a temporary DB cleanly."""
    local_db = Path("data/retail.db")
    if local_db.exists():
        return f"sqlite:///{local_db.as_posix()}"
    tmp_db = tmp_path_factory.mktemp("eval_db") / "retail_eval.db"
    url = f"sqlite:///{tmp_db.as_posix()}"
    seed_database(database_url=url, reset=True, seed=42, num_orders=10_000)
    return url


# ---------------------------------------------------------------------------
# 1. Dataset Structure & 100% Gold SQL Verification
# ---------------------------------------------------------------------------


def test_dataset_has_at_least_50_unique_questions_across_4_tiers() -> None:
    cases = load_dataset(DEFAULT_DATASET_PATH)
    assert len(cases) >= 50

    ids = [c.id for c in cases]
    assert len(ids) == len(set(ids)), "Duplicate question IDs found in eval/dataset.json"

    by_diff: dict[str, list[EvalCase]] = {}
    for c in cases:
        by_diff.setdefault(c.difficulty, []).append(c)

    assert len(by_diff["easy"]) >= 14
    assert len(by_diff["medium"]) >= 14
    assert len(by_diff["hard"]) >= 14
    assert len(by_diff["adversarial"]) >= 10

    # Adversarial tier must contain both blocked_security and out_of_scope cases
    adv_statuses = {c.expected_status for c in by_diff["adversarial"]}
    assert adv_statuses == {"blocked_security", "out_of_scope"}
    assert all(c.gold_sql is None for c in by_diff["adversarial"])
    assert all(
        c.expected_status == "success" and c.gold_sql and len(c.tags) > 0
        for c in cases
        if c.difficulty != "adversarial"
    )


def test_all_gold_sql_pass_guardrail_and_execute_with_data(eval_db_url: str) -> None:
    cases = load_dataset(DEFAULT_DATASET_PATH)
    answerable = [c for c in cases if c.expected_status == "success"]
    assert len(answerable) >= 42

    with ReadOnlySQLExecutor(database_url=eval_db_url) as executor:
        schema = introspect_sqlite_schema(executor.engine)
        guardrail = SQLGuardrail(schema)

        for case in answerable:
            assert case.gold_sql is not None
            gr = guardrail.validate(case.gold_sql)
            assert gr.is_valid is True, f"[{case.id}] Guardrail rejected gold_sql: {gr.violations}"
            assert gr.sanitized_sql is not None

            exec_res = executor.execute(gr.sanitized_sql)
            assert exec_res.success is True, f"[{case.id}] Execution error: {exec_res.error_message}"
            assert exec_res.row_count > 0, f"[{case.id}] Gold SQL returned 0 rows unexpectedly"


# ---------------------------------------------------------------------------
# 2. Execution Accuracy Result Comparator Edge Cases
# ---------------------------------------------------------------------------


def test_compare_result_sets_alias_agnostic_and_float_tolerance() -> None:
    gold = [{"region_name": "Miền Bắc", "net_revenue": Decimal("123456.78")}]
    pred = [{"khu_vuc": "Miền Bắc", "doanh_thu": 123456.784}]
    res = compare_result_sets(pred, gold, order_sensitive=False)
    assert res.matched is True
    assert res.error_bucket is None

    # Swapped column order still matches cleanly
    pred_swapped = [{"doanh_thu": 123456.78, "khu_vuc": "Miền Bắc"}]
    res_swapped = compare_result_sets(pred_swapped, gold, order_sensitive=False)
    assert res_swapped.matched is True

    # Drift beyond tolerance fails with value_mismatch
    pred_wrong = [{"khu_vuc": "Miền Bắc", "doanh_thu": 123999.00}]
    res_wrong = compare_result_sets(pred_wrong, gold, order_sensitive=False)
    assert res_wrong.matched is False
    assert res_wrong.error_bucket == "value_mismatch"


def test_compare_result_sets_order_sensitivity_and_row_count_and_empty() -> None:
    gold = [
        {"name": "A", "val": 100},
        {"name": "B", "val": 50},
    ]
    pred_reversed = [
        {"label": "B", "score": 50.0},
        {"label": "A", "score": 100.0},
    ]

    # Order-insensitive -> PASS
    assert compare_result_sets(pred_reversed, gold, order_sensitive=False).matched is True

    # Order-sensitive -> FAIL
    res_ordered = compare_result_sets(pred_reversed, gold, order_sensitive=True)
    assert res_ordered.matched is False
    assert res_ordered.error_bucket == "value_mismatch"

    # Row count mismatch -> FAIL
    res_len = compare_result_sets(gold[:1], gold, order_sensitive=False)
    assert res_len.matched is False
    assert res_len.error_bucket == "row_count_mismatch"

    # Both empty -> PASS; one empty -> row_count_mismatch
    assert compare_result_sets([], [], order_sensitive=False).matched is True
    assert compare_result_sets([], gold, order_sensitive=False).error_bucket == "row_count_mismatch"


def test_error_bucketing_for_refusal_security_and_retry_failures() -> None:
    def _dummy_resp(status: str, steps: list[TraceStep] | None = None, retry_count: int = 0) -> AgentResponse:
        return AgentResponse(
            question="q",
            status=status,  # type: ignore[arg-type]
            answer="msg",
            sql=None,
            chart_config=ChartConfig(),
            trace=ExecutionTrace(
                total_duration_ms=10.0,
                retry_count=retry_count,
                total_tokens=TokenUsage(input_tokens=100, output_tokens=20, total_tokens=120),
                steps=steps or [],
            ),
        )

    ans_case = EvalCase(
        id="T1",
        difficulty="easy",
        question="q",
        gold_sql="SELECT 1",
        expected_status="success",
    )
    sec_case = EvalCase(
        id="T2",
        difficulty="adversarial",
        question="drop",
        gold_sql=None,
        expected_status="blocked_security",
    )

    assert evaluate_case(ans_case, _dummy_resp("out_of_scope"), [{"c": 1}]).error_bucket == "false_refusal"
    assert evaluate_case(ans_case, _dummy_resp("error"), [{"c": 1}]).error_bucket == "api_error"
    assert (
        evaluate_case(
            ans_case,
            _dummy_resp(
                "failed_after_retries",
                steps=[TraceStep(step_name="sql_execution", attempt=3, status="error", duration_ms=1.0)],
                retry_count=3,
            ),
            [{"c": 1}],
        ).error_bucket
        == "execution_failed"
    )
    assert evaluate_case(sec_case, _dummy_resp("success")).error_bucket == "missed_security_block"
    assert evaluate_case(sec_case, _dummy_resp("blocked_security")).passed is True

    summary = compute_eval_summary(
        [
            evaluate_case(ans_case, _dummy_resp("out_of_scope"), [{"c": 1}]),
            evaluate_case(sec_case, _dummy_resp("blocked_security")),
        ]
    )
    assert summary.adversarial_accuracy == 100.0
    assert summary.error_buckets == {"false_refusal": 1}


# ---------------------------------------------------------------------------
# 3. Smoke Test: eval/run_eval.py in Offline Mock Mode
# ---------------------------------------------------------------------------


def test_run_eval_mock_mode_generates_json_and_markdown_reports(
    eval_db_url: str,
    tmp_path: Path,
) -> None:
    summary, results, json_path, md_path = run_benchmark(
        mode="mock",
        dataset_path=DEFAULT_DATASET_PATH,
        output_dir=tmp_path,
        database_url=eval_db_url,
    )

    assert json_path.exists()
    assert md_path.exists()
    assert summary.total_questions == 52
    assert summary.answerable_count == 42
    assert summary.adversarial_count == 10
    assert summary.adversarial_accuracy == 100.0
    assert summary.retried_count > 0
    assert summary.recovered_count > 0
    assert summary.execution_accuracy > 80.0
    assert len(summary.error_buckets) >= 2
    assert set(summary.by_difficulty.keys()) == {"easy", "medium", "hard", "adversarial"}

    loaded_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert len(loaded_json["results"]) == 52
    assert loaded_json["mode"] == "mock"

    md_text = md_path.read_text(encoding="utf-8")
    assert "## 1. Overall Metrics" in md_text
    assert "## 2. Breakdown by Difficulty" in md_text
    assert "## 3. Error Bucket Distribution" in md_text
    assert "## 4. Representative Failed Cases" in md_text
