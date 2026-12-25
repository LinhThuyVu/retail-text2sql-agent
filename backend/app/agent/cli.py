"""CLI smoke-test runner for the Retail Text-to-SQL Agent pipeline.

Usage (Windows PowerShell):
    python -m backend.app.agent.cli "Doanh thu ròng theo khu vực năm 2025 là bao nhiêu?"
"""

from __future__ import annotations

import argparse
import sys

from backend.app.agent.llm_client import LLMClientError, create_llm_client
from backend.app.agent.pipeline import Text2SQLPipeline
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.schemas.agent import AgentResponse


def _print_pretty_response(response: AgentResponse, max_rows: int = 15) -> None:
    print("\n" + "=" * 72)
    print(f"QUESTION : {response.question}")
    print(f"STATUS   : {response.status}")
    print("=" * 72)

    print("\n--- ANSWER ---")
    print(response.answer)

    if response.sql:
        print("\n--- VALIDATED SQL ---")
        print(response.sql)

    if response.columns and response.rows:
        print(f"\n--- RESULT PREVIEW ({min(len(response.rows), max_rows)} of {response.row_count} rows) ---")
        preview = response.rows[:max_rows]
        col_widths = {
            col: max(len(col), *(len(str(row.get(col, ""))) for row in preview))
            for col in response.columns
        }
        header = " | ".join(col.ljust(min(col_widths[col], 32)) for col in response.columns)
        print(header)
        print("-" * len(header))
        for row in preview:
            line = " | ".join(
                str(row.get(col, ""))[:32].ljust(min(col_widths[col], 32))
                for col in response.columns
            )
            print(line)

    print("\n--- CHART CONFIG ---")
    print(response.chart_config.model_dump_json())

    trace = response.trace
    print("\n--- EXECUTION TRACE ---")
    print(
        f"Total duration: {trace.total_duration_ms:.2f} ms | "
        f"Retries: {trace.retry_count} | "
        f"Tokens: in={trace.total_tokens.input_tokens}, "
        f"out={trace.total_tokens.output_tokens}, "
        f"total={trace.total_tokens.total_tokens}"
    )
    print(f"Linked tables : {', '.join(trace.linked_tables)}")
    print(f"Glossary rules: {', '.join(trace.glossary_rules_used)}")
    print("\nSteps:")
    for idx, step in enumerate(trace.steps, start=1):
        tok_str = (
            f" | tokens={step.token_usage.total_tokens}"
            if step.token_usage is not None
            else ""
        )
        print(
            f"  {idx}. [{step.step_name}] attempt={step.attempt} "
            f"status={step.status} duration={step.duration_ms:.2f}ms{tok_str}"
        )
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run a single Text-to-SQL query through the Retail Agent pipeline."
    )
    parser.add_argument("question", type=str, help="Natural language retail analytics question.")
    parser.add_argument(
        "--database-url",
        type=str,
        default=None,
        help="Optional SQLite DATABASE_URL override.",
    )
    parser.add_argument(
        "--provider",
        choices=["gemini", "anthropic"],
        default=None,
        help="Optional LLM provider override (defaults to LLM_PROVIDER in .env).",
    )
    parser.add_argument(
        "--model",
        type=str,
        default=None,
        help="Optional model override (defaults to active provider model in .env).",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=None,
        help="Optional override for SQL_MAX_RETRIES.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Print raw AgentResponse JSON instead of formatted CLI output.",
    )
    args = parser.parse_args()

    try:
        llm_client = create_llm_client(provider=args.provider, model_name=args.model)
    except LLMClientError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        sys.exit(1)

    with ReadOnlySQLExecutor(database_url=args.database_url) as executor:
        pipeline = Text2SQLPipeline(
            llm_client=llm_client,
            executor=executor,
            max_retries=args.max_retries,
        )
        response = pipeline.run(args.question)

    if args.json:
        print(response.model_dump_json(indent=2))
    else:
        _print_pretty_response(response)


if __name__ == "__main__":
    main()
