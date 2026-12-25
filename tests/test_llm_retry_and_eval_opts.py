"""Offline unit tests for thinking_budget, 503 transient retry, 429 fail-fast, --skip-synthesis, and --resume."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from backend.app.agent.llm_client import GeminiLLMClient, LLMClientError
from backend.app.core.config import DEFAULT_ENV_FILE, REPO_ROOT, Settings
from backend.app.db.seed_db import seed_database
from backend.app.schemas.agent import (
    AnswerSynthesisOutput,
    ChartConfig,
    SQLGenerationOutput,
    TokenUsage,
)
from eval.metrics import CaseEvalResult
from eval.run_eval import DEFAULT_DATASET_PATH, EvalMockLLMClient, load_dataset, run_benchmark


class _ScriptedGenAIClient:
    """Minimal mock mimicking google.genai.Client.models.generate_content."""

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.models = self

    def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
        idx = len(self.calls)
        self.calls.append({"model": model, "contents": contents, "config": config})
        outcome = self._outcomes[min(idx, len(self._outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _make_fake_response(parsed_obj: Any, *, inp: int = 100, out: int = 25) -> SimpleNamespace:
    return SimpleNamespace(
        parsed=parsed_obj,
        text=parsed_obj.model_dump_json(),
        usage_metadata=SimpleNamespace(
            prompt_token_count=inp,
            candidates_token_count=out,
            total_token_count=inp + out,
        ),
    )


# ---------------------------------------------------------------------------
# 1. Thinking Budget Config & Per-Step Propagation
# ---------------------------------------------------------------------------


def test_thinking_budget_defaults_and_per_step_config() -> None:
    cfg = Settings(_env_file=None)
    assert cfg.GEMINI_SQL_THINKING_BUDGET == 1024
    assert cfg.GEMINI_SYNTHESIS_THINKING_BUDGET == 0

    sql_resp = _make_fake_response(
        SQLGenerationOutput(can_answer=True, reasoning="ok", sql="SELECT 1")
    )
    synth_resp = _make_fake_response(
        AnswerSynthesisOutput(answer="OK", chart_config=ChartConfig(chart_type="none"))
    )
    fake_sdk = _ScriptedGenAIClient([sql_resp, synth_resp])

    client = GeminiLLMClient(
        model_name="gemini-2.5-flash",
        sql_thinking_budget=512,
        synthesis_thinking_budget=0,
        client=fake_sdk,
    )

    client.generate_sql(question="q", schema_context="s", glossary_context="g")
    client.synthesize_answer(question="q", sql="SELECT 1", columns=["c"], rows=[{"c": 1}], row_count=1)

    assert len(fake_sdk.calls) == 2
    assert fake_sdk.calls[0]["config"].thinking_config.thinking_budget == 512
    assert fake_sdk.calls[1]["config"].thinking_config.thinking_budget == 0


def test_config_locks_env_file_to_repo_root() -> None:
    expected_root = Path(__file__).resolve().parents[1]
    assert REPO_ROOT == expected_root
    assert DEFAULT_ENV_FILE == expected_root / ".env"
    assert Path(Settings.model_config["env_file"]) == DEFAULT_ENV_FILE


def test_gemini_thinking_config_falls_back_cleanly_when_unsupported() -> None:
    err_no_zero = RuntimeError("400 INVALID_ARGUMENT: thinking_budget=0 cannot be disabled for this model")
    err_no_level = RuntimeError("400 INVALID_ARGUMENT: thinking_level is not supported")
    ok_resp = _make_fake_response(
        AnswerSynthesisOutput(answer="OK fallback", chart_config=ChartConfig(chart_type="none"))
    )
    fake_sdk = _ScriptedGenAIClient([err_no_zero, err_no_level, ok_resp])

    client = GeminiLLMClient(
        model_name="gemini-3.5-flash",
        synthesis_thinking_budget=0,
        client=fake_sdk,
    )
    out, _usage = client.synthesize_answer(
        question="q", sql="SELECT 1", columns=["c"], rows=[{"c": 1}], row_count=1
    )
    assert out.answer == "OK fallback"
    assert len(fake_sdk.calls) == 3
    assert fake_sdk.calls[0]["config"].thinking_config.thinking_budget == 0
    assert str(fake_sdk.calls[1]["config"].thinking_config.thinking_level).upper().endswith("LOW")
    assert fake_sdk.calls[2]["config"].thinking_config is None


# ---------------------------------------------------------------------------
# 2. Transient 503 Retry & 429 Fail-Fast
# ---------------------------------------------------------------------------


def test_gemini_client_retries_transient_503_and_succeeds() -> None:
    err_503 = RuntimeError(
        "503 UNAVAILABLE. {'error': {'code': 503, 'message': 'high demand', 'status': 'UNAVAILABLE'}}"
    )
    ok_resp = _make_fake_response(
        SQLGenerationOutput(can_answer=True, reasoning="ok", sql="SELECT COUNT(*) FROM orders")
    )
    fake_sdk = _ScriptedGenAIClient([err_503, err_503, ok_resp])

    client = GeminiLLMClient(
        model_name="gemini-2.5-flash",
        transient_max_retries=2,
        transient_backoff_seconds=(0.0, 0.0),
        client=fake_sdk,
    )

    out, usage = client.generate_sql(question="q", schema_context="s", glossary_context="g")
    assert out.can_answer is True
    assert out.sql == "SELECT COUNT(*) FROM orders"
    assert usage.total_tokens == 125
    # 2 transient 503s + 1 final success = 3 calls
    assert len(fake_sdk.calls) == 3


def test_gemini_client_stops_after_max_503_retries() -> None:
    err_503 = RuntimeError("503 UNAVAILABLE. temporary spike")
    fake_sdk = _ScriptedGenAIClient([err_503])

    client = GeminiLLMClient(
        model_name="gemini-2.5-flash",
        transient_max_retries=2,
        transient_backoff_seconds=(0.0, 0.0),
        client=fake_sdk,
    )

    with pytest.raises(LLMClientError, match="503 UNAVAILABLE"):
        client.generate_sql(question="q", schema_context="s", glossary_context="g")

    # Initial attempt + 2 retries = 3 calls max (no infinite loop)
    assert len(fake_sdk.calls) == 3


def test_gemini_client_does_not_retry_on_429_resource_exhausted() -> None:
    err_429 = RuntimeError(
        "429 RESOURCE_EXHAUSTED. {'error': {'code': 429, 'status': 'RESOURCE_EXHAUSTED'}}"
    )
    fake_sdk = _ScriptedGenAIClient([err_429])

    client = GeminiLLMClient(
        model_name="gemini-2.5-flash",
        transient_max_retries=2,
        transient_backoff_seconds=(0.0, 0.0),
        client=fake_sdk,
    )

    with pytest.raises(LLMClientError, match="429 RESOURCE_EXHAUSTED"):
        client.generate_sql(question="q", schema_context="s", glossary_context="g")

    # Fail-fast: strictly 1 call, zero retries
    assert len(fake_sdk.calls) == 1


# ---------------------------------------------------------------------------
# 3. Eval --skip-synthesis & --resume
# ---------------------------------------------------------------------------


class _SpyEvalLLMClient(EvalMockLLMClient):
    """Wraps EvalMockLLMClient while recording exact SQL & synthesis call counts."""

    def __init__(self, cases: list[Any]) -> None:
        super().__init__(cases)
        self.sql_questions: list[str] = []
        self.synth_call_count: int = 0

    def generate_sql(
        self,
        *,
        question: str,
        schema_context: str,
        glossary_context: str,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
        attempt: int = 0,
    ) -> tuple[SQLGenerationOutput, TokenUsage]:
        self.sql_questions.append(question)
        return super().generate_sql(
            question=question,
            schema_context=schema_context,
            glossary_context=glossary_context,
            previous_sql=previous_sql,
            error_feedback=error_feedback,
            attempt=attempt,
        )

    def synthesize_answer(
        self,
        *,
        question: str,
        sql: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
    ) -> tuple[AnswerSynthesisOutput, TokenUsage]:
        self.synth_call_count += 1
        return super().synthesize_answer(
            question=question,
            sql=sql,
            columns=columns,
            rows=rows,
            row_count=row_count,
        )


@pytest.fixture(scope="module")
def opt_eval_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    local_db = Path("data/retail.db")
    if local_db.exists():
        return f"sqlite:///{local_db.as_posix()}"
    tmp_db = tmp_path_factory.mktemp("opt_eval_db") / "retail_opt.db"
    url = f"sqlite:///{tmp_db.as_posix()}"
    seed_database(database_url=url, reset=True, seed=42, num_orders=1_000)
    return url


def test_eval_skip_synthesis_never_calls_synthesize_answer(
    opt_eval_db_url: str,
    tmp_path: Path,
) -> None:
    all_cases = load_dataset(DEFAULT_DATASET_PATH)
    spy = _SpyEvalLLMClient(all_cases)

    summary, results, json_path, _md_path = run_benchmark(
        mode="mock",
        dataset_path=DEFAULT_DATASET_PATH,
        output_dir=tmp_path,
        database_url=opt_eval_db_url,
        limit=4,
        skip_synthesis=True,
        llm_client=spy,
    )

    assert len(results) == 4
    assert summary.execution_accuracy == 100.0
    assert len(spy.sql_questions) == 4
    assert spy.synth_call_count == 0
    saved = json.loads(json_path.read_text(encoding="utf-8"))
    assert saved["skip_synthesis"] is True


def test_eval_resume_skips_completed_cases_and_reruns_api_error_and_missing(
    opt_eval_db_url: str,
    tmp_path: Path,
) -> None:
    all_cases = load_dataset(DEFAULT_DATASET_PATH)
    first_four = all_cases[:4]  # E01, E02, E03, E04

    # Pre-seed eval_results_mock.json: E01 & E02 passed, E03 hit api_error, E04 missing
    preexisting = {
        "mode": "mock",
        "model": "mock-offline-simulator",
        "results": [
            CaseEvalResult(
                id=first_four[0].id,
                difficulty=first_four[0].difficulty,
                question=first_four[0].question,
                expected_status="success",
                actual_status="success",
                gold_sql=first_four[0].gold_sql,
                pred_sql=first_four[0].gold_sql,
                passed=True,
                valid_sql=True,
                duration_ms=10.0,
                total_tokens=500,
            ).model_dump(),
            CaseEvalResult(
                id=first_four[1].id,
                difficulty=first_four[1].difficulty,
                question=first_four[1].question,
                expected_status="success",
                actual_status="success",
                gold_sql=first_four[1].gold_sql,
                pred_sql=first_four[1].gold_sql,
                passed=True,
                valid_sql=True,
                duration_ms=12.0,
                total_tokens=520,
            ).model_dump(),
            CaseEvalResult(
                id=first_four[2].id,
                difficulty=first_four[2].difficulty,
                question=first_four[2].question,
                expected_status="success",
                actual_status="error",
                gold_sql=first_four[2].gold_sql,
                pred_sql=None,
                passed=False,
                valid_sql=False,
                error_bucket="api_error",
                reason="429 RESOURCE_EXHAUSTED",
                duration_ms=1.0,
                total_tokens=0,
            ).model_dump(),
        ],
    }
    (tmp_path / "eval_results_mock.json").write_text(
        json.dumps(preexisting, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    spy = _SpyEvalLLMClient(all_cases)
    summary, results, _json_path, _md_path = run_benchmark(
        mode="mock",
        dataset_path=DEFAULT_DATASET_PATH,
        output_dir=tmp_path,
        database_url=opt_eval_db_url,
        limit=4,
        skip_synthesis=True,
        resume=True,
        llm_client=spy,
    )

    # E01 and E02 MUST be skipped; only E03 (api_error) and E04 (missing) should run
    assert spy.sql_questions == [first_four[2].question, first_four[3].question]
    assert spy.synth_call_count == 0
    assert [r.id for r in results] == ["E01", "E02", "E03", "E04"]
    assert summary.total_questions == 4
    assert summary.execution_accuracy == 100.0
    assert summary.error_buckets == {}
