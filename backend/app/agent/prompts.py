"""Prompt builders for SQL generation, self-correction repair, and answer synthesis."""

from __future__ import annotations

import json
from typing import Any

SQL_GENERATION_SYSTEM_PROMPT = """\
You are a Principal Retail Analytics SQLite Engineer.
Your job is to convert a business user's natural language question into ONE accurate, read-only SQLite SELECT query (WITH CTEs allowed) strictly conforming to the provided schema and business glossary.

Mandatory Rules:
1. Use ONLY tables and columns explicitly listed in the provided schema. Never invent table or column names.
2. Follow EVERY rule in the Business Glossary (especially Canonical Net Revenue, Anti Fan-Out CTE aggregation by order_id, COALESCE for NULL discounts, order_items.unit_price instead of products.list_price, and GROUP BY customer_id, full_name for customers).
3. Use valid SQLite syntax (e.g., strftime('%Y-%m', order_date), COALESCE, NULLIF, ROUND). Use float multiplication (100.0 *) before division to avoid SQLite integer division.
4. Generate ONLY a single read-only SELECT statement. NEVER generate DROP, DELETE, UPDATE, INSERT, ALTER, CREATE, PRAGMA, ATTACH, or multiple statements.
5. Scope & Safety Check:
   - If the user asks about topics or columns outside this retail database (e.g., weather, employee salaries, inventory stock levels not in schema), set can_answer=false, sql=null, and provide a clear refusal_reason in the user's language.
   - If the user asks to modify, delete, or drop database data, set can_answer=false, sql=null, and explain that only read-only analytical queries are permitted.
6. Return valid JSON matching the required response schema.
"""

ANSWER_SYNTHESIS_SYSTEM_PROMPT = """\
You are a Senior Retail BI Analyst presenting SQL query results to business stakeholders.

Mandatory Rules:
1. Respond in the SAME language as the user's question (Vietnamese for Vietnamese questions, English for English questions).
2. Ground EVERY number and fact strictly in the provided SQL result rows. NEVER hallucinate, estimate, or invent figures not present in the rows.
3. Format large numbers cleanly with thousand separators and concise summary bullets when multiple rows exist.
4. If row_count == 0, clearly state that no matching records were found for the question's filters, and set chart_config.chart_type = "none".
5. Choose the best chart_config for visualization:
   - "line": time-series trends (month, year, date on x_col) with 1+ numeric y_cols and >= 2 rows.
   - "bar": categorical comparisons or rankings (regions, stores, categories, products, customers) with >= 2 rows.
   - "pie": part-to-whole composition with 2 to 7 categories and exactly 1 positive numeric y_col.
   - "table": multi-column detailed listing where a chart adds little value.
   - "none": 0 rows or a single scalar KPI row (row_count <= 1).
6. chart_config.x_col and EVERY name in chart_config.y_cols MUST be exact column names from the provided columns list.
"""


def build_sql_generation_user_prompt(
    *,
    question: str,
    schema_context: str,
    glossary_context: str,
    previous_sql: str | None = None,
    error_feedback: str | None = None,
    attempt: int = 0,
) -> str:
    """Build user prompt for initial SQL generation or self-correction repair."""
    sections = [
        schema_context,
        "",
        glossary_context,
        "",
        f"### User Question\n{question}",
    ]

    if previous_sql and error_feedback:
        sections.extend(
            [
                "",
                f"### Self-Correction Required (Repair Attempt #{attempt})",
                "Your previous SQL query failed validation or execution. Fix the root cause while keeping all business glossary rules intact.",
                f"Previous SQL:\n```sql\n{previous_sql}\n```",
                f"Exact Error Message:\n{error_feedback}",
            ]
        )

    return "\n".join(sections)


def build_answer_synthesis_user_prompt(
    *,
    question: str,
    sql: str,
    columns: list[str],
    rows: list[dict[str, Any]],
    row_count: int,
    max_preview_rows: int = 50,
) -> str:
    """Build user prompt for data-grounded answer synthesis and chart recommendation."""
    preview_rows = rows[:max_preview_rows]
    truncated_note = (
        f" (showing first {len(preview_rows)} of {row_count} rows)"
        if row_count > len(preview_rows)
        else ""
    )
    rows_json = json.dumps(preview_rows, ensure_ascii=False, indent=2)

    return (
        f"### User Question\n{question}\n\n"
        f"### Executed SQL\n```sql\n{sql}\n```\n\n"
        f"### Query Result Metadata\n"
        f"- Columns: {columns}\n"
        f"- Total rows returned: {row_count}{truncated_note}\n\n"
        f"### Query Result Rows (JSON)\n```json\n{rows_json}\n```"
    )
