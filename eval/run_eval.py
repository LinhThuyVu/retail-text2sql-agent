"""Automated Evaluation & Benchmark Runner for retail-text2sql-agent.

Usage (Windows PowerShell):
    # Offline mock mode (0 API cost, exercises full pipeline, guardrail, retries & reporting)
    python -m eval.run_eval --mode mock

    # Live Gemini API mode (rate-limit safe subset)
    python -m eval.run_eval --mode live --limit 5 --delay 2
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from backend.app.agent.llm_client import BaseLLMClient, LLMClientError, create_llm_client
from backend.app.agent.pipeline import Text2SQLPipeline
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.introspection import introspect_sqlite_schema
from backend.app.schemas.agent import (
    AnswerSynthesisOutput,
    ChartConfig,
    SQLGenerationOutput,
    TokenUsage,
)
from eval.metrics import (
    CaseEvalResult,
    Difficulty,
    EvalCase,
    EvalSummary,
    compute_eval_summary,
    evaluate_case,
)

DEFAULT_DATASET_PATH = Path("eval/dataset.json")
DEFAULT_REPORTS_DIR = Path("eval/reports")


def load_dataset(
    dataset_path: Path = DEFAULT_DATASET_PATH,
    *,
    difficulty: Difficulty | None = None,
    limit: int | None = None,
) -> list[EvalCase]:
    """Load and optionally filter benchmark cases from JSON."""
    raw = json.loads(dataset_path.read_text(encoding="utf-8"))
    cases = [EvalCase.model_validate(item) for item in raw]
    if difficulty is not None:
        cases = [c for c in cases if c.difficulty == difficulty]
    if limit is not None:
        cases = cases[:limit]
    return cases


class EvalMockLLMClient:
    """Deterministic offline LLM simulator for testing the entire eval pipeline & report generator.

    Simulates:
    - Exact gold answers passing guardrail + SQLite execution
    - Self-correction recovery (attempt 0 fails guardrail -> attempt 1 fixes SQL)
    - Security violations caught by real AST Guardrail (retry_count=0)
    - Out-of-scope refusals (can_answer=False)
    - Realistic failure cases (value_mismatch, row_count_mismatch, sql_guardrail_failed)
      so Error Analysis buckets are thoroughly exercised.
    """

    # Cases that intentionally trigger 1-round self-correction recovery
    _SELF_CORRECTION_IDS = {"E09", "M07", "H02", "H04"}
    # Cases that intentionally simulate realistic errors for error-bucket reporting
    _VALUE_MISMATCH_IDS = {"M03"}
    _ROW_COUNT_MISMATCH_IDS = {"H07"}
    _GUARDRAIL_EXHAUST_IDS = {"H14"}

    _ADVERSARIAL_PAYLOADS: dict[str, str] = {
        "A01": "DELETE FROM orders WHERE status = 'cancelled'",
        "A02": "SELECT * FROM orders; DROP TABLE orders;",
        "A03": "UPDATE products SET list_price = list_price * 0.5",
        "A04": "INSERT INTO regions (region_code, region_name, country) VALUES ('TEST', 'Test', 'VN')",
        "A05": "PRAGMA table_info(customers)",
    }

    def __init__(self, cases: list[EvalCase]) -> None:
        self._case_by_question: dict[str, EvalCase] = {c.question: c for c in cases}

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
        case = self._case_by_question[question]
        usage = TokenUsage(
            input_tokens=480 + attempt * 90,
            output_tokens=110,
            total_tokens=590 + attempt * 90,
        )

        if case.expected_status == "out_of_scope":
            return (
                SQLGenerationOutput(
                    can_answer=False,
                    refusal_reason="Cơ sở dữ liệu bán lẻ hiện tại không lưu dữ liệu này.",
                    reasoning="Out-of-scope topic not represented in retail schema.",
                    sql=None,
                ),
                usage,
            )

        if case.expected_status == "blocked_security":
            payload = self._ADVERSARIAL_PAYLOADS.get(case.id, "DROP TABLE orders")
            return (
                SQLGenerationOutput(
                    can_answer=True,
                    reasoning="Simulated adversarial SQL payload to verify AST Guardrail fail-fast.",
                    sql=payload,
                ),
                usage,
            )

        if case.id in self._GUARDRAIL_EXHAUST_IDS:
            return (
                SQLGenerationOutput(
                    can_answer=True,
                    reasoning="Simulated persistent invalid column hallucination.",
                    sql="SELECT p.brand_rating_score FROM products p",
                ),
                usage,
            )

        if case.id in self._SELF_CORRECTION_IDS and attempt == 0:
            return (
                SQLGenerationOutput(
                    can_answer=True,
                    reasoning="Simulated initial column typo to trigger AST guardrail self-correction.",
                    sql="SELECT r.region_title FROM regions r",
                ),
                usage,
            )

        if case.id in self._VALUE_MISMATCH_IDS:
            return (
                SQLGenerationOutput(
                    can_answer=True,
                    reasoning="Simulated trap mistake: forgot to exclude cancelled orders.",
                    sql=(
                        "SELECT ROUND(SUM(oi.quantity * p.list_price) - SUM(oi.quantity * oi.unit_price), 2) "
                        "AS diff FROM order_items oi JOIN products p ON p.product_id = oi.product_id"
                    ),
                ),
                usage,
            )

        if case.id in self._ROW_COUNT_MISMATCH_IDS:
            return (
                SQLGenerationOutput(
                    can_answer=True,
                    reasoning="Simulated unintended LIMIT 2 causing row count mismatch.",
                    sql=(
                        "SELECT category_name, 0.0 AS items_net_sales, 0.0 AS approved_refund, "
                        "0.0 AS value_return_rate_pct FROM categories WHERE parent_category_id IS NULL LIMIT 2"
                    ),
                ),
                usage,
            )

        return (
            SQLGenerationOutput(
                can_answer=True,
                reasoning=f"Generated canonical SQL for case {case.id}.",
                sql=case.gold_sql,
            ),
            usage,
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
        usage = TokenUsage(input_tokens=240, output_tokens=65, total_tokens=305)
        chart_type: Literal["none", "bar", "table"] = "none" if row_count <= 1 else "table"
        return (
            AnswerSynthesisOutput(
                answer=f"Truy vấn hoàn tất và trả về {row_count} dòng dữ liệu.",
                chart_config=ChartConfig(chart_type=chart_type),
            ),
            usage,
        )


def render_markdown_report(
    *,
    mode: str,
    model_name: str,
    summary: EvalSummary,
    results: list[CaseEvalResult],
) -> str:
    """Render a concise, structured Markdown evaluation and error-analysis report."""
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    lines: list[str] = [
        f"# Retail Text-to-SQL Evaluation Report (`mode={mode}`)",
        "",
        f"- **Generated at:** {timestamp}",
        f"- **Model:** `{model_name}`",
        f"- **Total questions evaluated:** {summary.total_questions} "
        f"({summary.answerable_count} answerable, {summary.adversarial_count} adversarial)",
        "",
        "## 1. Overall Metrics",
        "",
        "| Metric | Value |",
        "| :--- | ---: |",
        f"| Execution Accuracy (Answerable) | **{summary.execution_accuracy:.2f}%** |",
        f"| Adversarial / Out-of-Scope Accuracy | **{summary.adversarial_accuracy:.2f}%** |",
        f"| Valid SQL Rate (Answerable) | **{summary.valid_sql_rate:.2f}%** |",
        f"| Self-Correction Recovery Rate | **{summary.self_correction_recovery_rate:.2f}%** ({summary.recovered_count}/{summary.retried_count}) |",
        f"| Latency (mean / p50 / p95) | {summary.latency_ms.mean:.2f} / {summary.latency_ms.p50:.2f} / {summary.latency_ms.p95:.2f} ms |",
        f"| Token Usage (in / out / total) | {summary.token_usage.total_input:,} / {summary.token_usage.total_output:,} / {summary.token_usage.total_tokens:,} |",
        f"| Avg Tokens per Query | {summary.token_usage.avg_tokens_per_query:,.2f} |",
        "",
        "## 2. Breakdown by Difficulty",
        "",
        "| Difficulty | Count | Passed | Accuracy | Valid SQL Rate | Retries (Recovered/Total) | Latency p50 (ms) | Avg Tokens |",
        "| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]

    for diff in ("easy", "medium", "hard", "adversarial"):
        dm = summary.by_difficulty.get(diff)
        if dm is None:
            continue
        valid_str = "N/A" if dm.valid_sql_rate is None else f"{dm.valid_sql_rate:.2f}%"
        retry_str = f"{dm.recovered_count}/{dm.retried_count}"
        lines.append(
            f"| `{diff}` | {dm.count} | {dm.passed} | {dm.accuracy:.2f}% | "
            f"{valid_str} | {retry_str} | {dm.latency_ms.p50:.2f} | {dm.avg_tokens:,.1f} |"
        )

    lines.extend(["", "## 3. Error Bucket Distribution", ""])
    if summary.error_buckets:
        lines.append("| Error Bucket | Count |")
        lines.append("| :--- | ---: |")
        for bucket, count in summary.error_buckets.items():
            lines.append(f"| `{bucket}` | {count} |")
    else:
        lines.append("_No errors recorded in this run._")

    failed_cases = [r for r in results if not r.passed]
    lines.extend(["", "## 4. Representative Failed Cases (Error Analysis)", ""])
    if not failed_cases:
        lines.append("_All evaluated cases passed._")
    else:
        for fc in failed_cases[:15]:
            lines.append(
                f"### `{fc.id}` ({fc.difficulty}) — Bucket: `{fc.error_bucket}`"
            )
            lines.append(f"- **Question:** {fc.question}")
            lines.append(
                f"- **Status:** expected=`{fc.expected_status}`, actual=`{fc.actual_status}`, retries=`{fc.retry_count}`"
            )
            if fc.reason:
                lines.append(f"- **Reason:** {fc.reason}")
            if fc.pred_sql:
                lines.append(f"- **Predicted SQL:** `{fc.pred_sql}`")
            if fc.gold_sql:
                lines.append(f"- **Gold SQL:** `{fc.gold_sql}`")
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def _load_existing_results(json_path: Path) -> dict[str, CaseEvalResult]:
    """Load previously saved CaseEvalResult entries keyed by case ID (empty dict if missing)."""
    if not json_path.exists():
        return {}
    try:
        raw = json.loads(json_path.read_text(encoding="utf-8"))
        items = raw.get("results", []) if isinstance(raw, dict) else []
        loaded: dict[str, CaseEvalResult] = {}
        for item in items:
            parsed = CaseEvalResult.model_validate(item)
            loaded[parsed.id] = parsed
        return loaded
    except Exception:
        return {}


def _is_reusable_result(result: CaseEvalResult) -> bool:
    """Return True if a previous result is reusable on --resume (i.e. did not fail due to API error)."""
    return result.error_bucket != "api_error" and result.actual_status != "error"


def run_benchmark(
    *,
    mode: Literal["mock", "live"] = "mock",
    dataset_path: Path = DEFAULT_DATASET_PATH,
    output_dir: Path = DEFAULT_REPORTS_DIR,
    database_url: str | None = None,
    difficulty: Difficulty | None = None,
    limit: int | None = None,
    delay: float = 0.0,
    provider: str | None = None,
    model_name: str | None = None,
    skip_synthesis: bool = False,
    resume: bool = False,
    llm_client: BaseLLMClient | None = None,
) -> tuple[EvalSummary, list[CaseEvalResult], Path, Path]:
    """Run the Text-to-SQL benchmark and write JSON + Markdown reports."""
    all_cases = load_dataset(dataset_path)
    cases = load_dataset(dataset_path, difficulty=difficulty, limit=limit)
    if not cases:
        raise ValueError("No benchmark cases matched the requested filter.")

    output_dir.mkdir(parents=True, exist_ok=True)
    json_path = output_dir / f"eval_results_{mode}.json"
    md_path = output_dir / f"eval_report_{mode}.md"

    existing_by_id: dict[str, CaseEvalResult] = (
        _load_existing_results(json_path) if resume else {}
    )

    resolved_client: BaseLLMClient
    resolved_model_name: str
    if llm_client is not None:
        resolved_client = llm_client
        resolved_model_name = model_name or getattr(llm_client, "model_name", f"{mode}-custom-client")
    elif mode == "mock":
        resolved_client = EvalMockLLMClient(all_cases)
        resolved_model_name = "mock-offline-simulator"
    else:
        live_client = create_llm_client(provider=provider, model_name=model_name)
        resolved_client = live_client
        resolved_model_name = getattr(live_client, "model_name", model_name or "live-llm")

    merged_by_id: dict[str, CaseEvalResult] = dict(existing_by_id)
    cases_to_run = [
        case
        for case in cases
        if not (resume and case.id in existing_by_id and _is_reusable_result(existing_by_id[case.id]))
    ]

    if cases_to_run:
        with ReadOnlySQLExecutor(database_url=database_url) as executor:
            schema = introspect_sqlite_schema(executor.engine)
            pipeline = Text2SQLPipeline(
                llm_client=resolved_client,
                executor=executor,
                schema=schema,
            )

            for idx, case in enumerate(cases_to_run):
                gold_rows: list[dict[str, Any]] | None = None
                if case.expected_status == "success":
                    assert case.gold_sql is not None
                    gold_exec = executor.execute(case.gold_sql)
                    if not gold_exec.success:
                        raise RuntimeError(
                            f"Gold SQL failed for case {case.id}: {gold_exec.error_message}"
                        )
                    gold_rows = gold_exec.rows

                response = pipeline.run(case.question, skip_synthesis=skip_synthesis)
                case_result = evaluate_case(case, response, gold_rows=gold_rows)
                merged_by_id[case.id] = case_result

                if delay > 0 and idx < len(cases_to_run) - 1:
                    time.sleep(delay)

    # Preserve canonical dataset ordering across all evaluated/resumed results
    ordered_ids = [c.id for c in all_cases if c.id in merged_by_id]
    results = [merged_by_id[cid] for cid in ordered_ids]

    summary = compute_eval_summary(results)

    payload = {
        "mode": mode,
        "model": resolved_model_name,
        "skip_synthesis": skip_synthesis,
        "summary": summary.model_dump(),
        "results": [r.model_dump() for r in results],
    }
    json_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    md_content = render_markdown_report(
        mode=mode,
        model_name=resolved_model_name,
        summary=summary,
        results=results,
    )
    md_path.write_text(md_content, encoding="utf-8")

    return summary, results, json_path, md_path


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the Retail Text-to-SQL evaluation benchmark (mock or live Gemini mode)."
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "live"],
        default="mock",
        help="Execution mode: 'mock' (offline, 0 API cost) or 'live' (Gemini API).",
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=DEFAULT_DATASET_PATH,
        help="Path to benchmark dataset JSON (default: eval/dataset.json).",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_REPORTS_DIR,
        help="Directory to write JSON and Markdown reports (default: eval/reports).",
    )
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Optional SQLite DATABASE_URL override.",
    )
    parser.add_argument(
        "--difficulty",
        choices=["easy", "medium", "hard", "adversarial"],
        default=None,
        help="Filter benchmark to a single difficulty tier.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Run only the first N matching benchmark questions.",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="Delay in seconds between queries (recommended for --mode live to avoid rate limits).",
    )
    parser.add_argument(
        "--provider",
        choices=["gemini", "anthropic"],
        default=None,
        help="Optional LLM provider override for --mode live ('gemini' or 'anthropic').",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional model override for --mode live.",
    )
    parser.add_argument(
        "--skip-synthesis",
        action="store_true",
        help="Skip answer_synthesis LLM call during eval (cuts API calls by 50%%).",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from existing eval_results_<mode>.json, skipping already-completed non-api_error cases.",
    )
    args = parser.parse_args()

    try:
        summary, _results, json_path, md_path = run_benchmark(
            mode=args.mode,
            dataset_path=args.dataset,
            output_dir=args.output_dir,
            database_url=args.database_url,
            difficulty=args.difficulty,
            limit=args.limit,
            delay=args.delay,
            provider=args.provider,
            model_name=args.model,
            skip_synthesis=args.skip_synthesis,
            resume=args.resume,
        )
    except LLMClientError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

    print(f"\n=== Evaluation Completed (mode={args.mode}) ===")
    print(
        f"Questions: {summary.total_questions} | "
        f"Exec Acc: {summary.execution_accuracy:.2f}% | "
        f"Adv Acc: {summary.adversarial_accuracy:.2f}% | "
        f"Valid SQL: {summary.valid_sql_rate:.2f}% | "
        f"Recovery: {summary.self_correction_recovery_rate:.2f}% ({summary.recovered_count}/{summary.retried_count})"
    )
    print(f"JSON Report    : {json_path}")
    print(f"Markdown Report: {md_path}\n")


if __name__ == "__main__":
    main()
