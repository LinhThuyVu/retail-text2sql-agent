"""Offline deterministic unit tests for Task 3: Text-to-SQL Pipeline, Self-Correction, and Trace."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from backend.app.agent.llm_client import BaseLLMClient, GeminiLLMClient, LLMClientError
from backend.app.agent.pipeline import Text2SQLPipeline
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.seed_db import seed_database
from backend.app.schemas.agent import (
    AnswerSynthesisOutput,
    ChartConfig,
    SQLGenerationOutput,
    TokenUsage,
)


class FakeLLMClient:
    """Deterministic scripted LLM client satisfying BaseLLMClient protocol for offline tests."""

    def __init__(
        self,
        sql_responses: list[SQLGenerationOutput],
        synth_response: AnswerSynthesisOutput | None = None,
    ) -> None:
        self._sql_responses = list(sql_responses)
        self._synth_response = synth_response or AnswerSynthesisOutput(
            answer="Kết quả truy vấn đã được tổng hợp từ cơ sở dữ liệu.",
            chart_config=ChartConfig(chart_type="none"),
        )
        self.sql_calls: list[dict[str, Any]] = []
        self.synth_calls: list[dict[str, Any]] = []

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
        self.sql_calls.append(
            {
                "question": question,
                "previous_sql": previous_sql,
                "error_feedback": error_feedback,
                "attempt": attempt,
            }
        )
        idx = min(len(self.sql_calls) - 1, len(self._sql_responses) - 1)
        usage = TokenUsage(input_tokens=420 + attempt * 80, output_tokens=95, total_tokens=515 + attempt * 80)
        return self._sql_responses[idx], usage

    def synthesize_answer(
        self,
        *,
        question: str,
        sql: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
    ) -> tuple[AnswerSynthesisOutput, TokenUsage]:
        self.synth_calls.append(
            {
                "question": question,
                "sql": sql,
                "columns": columns,
                "row_count": row_count,
            }
        )
        usage = TokenUsage(input_tokens=260, output_tokens=70, total_tokens=330)
        return self._synth_response, usage


@pytest.fixture(scope="module")
def seeded_db_url(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Seed a deterministic temporary SQLite database for Task 3 tests."""
    db_file = tmp_path_factory.mktemp("task3_db") / "retail_task3.db"
    url = f"sqlite:///{db_file.as_posix()}"
    seed_database(database_url=url, reset=True, seed=42, num_orders=1_000)
    return url


@pytest.fixture()
def ro_executor(seeded_db_url: str) -> Iterator[ReadOnlySQLExecutor]:
    with ReadOnlySQLExecutor(database_url=seeded_db_url) as executor:
        yield executor


CANONICAL_REGION_NET_REVENUE_SQL = """
WITH order_items_agg AS (
    SELECT order_id, SUM(quantity * unit_price - COALESCE(line_discount, 0)) AS items_net
    FROM order_items
    GROUP BY order_id
),
approved_returns_agg AS (
    SELECT order_id, SUM(refund_amount) AS approved_refund
    FROM returns
    WHERE return_status = 'approved'
    GROUP BY order_id
)
SELECT
    r.region_name,
    ROUND(
        SUM(oia.items_net - COALESCE(o.order_discount_amount, 0))
        - COALESCE(SUM(ar.approved_refund), 0),
        2
    ) AS net_revenue
FROM orders o
JOIN stores s ON s.store_id = o.store_id
JOIN regions r ON r.region_id = s.region_id
JOIN order_items_agg oia ON oia.order_id = o.order_id
LEFT JOIN approved_returns_agg ar ON ar.order_id = o.order_id
WHERE o.status != 'cancelled' AND strftime('%Y', o.order_date) = '2025'
GROUP BY r.region_name
ORDER BY net_revenue DESC
"""


# ---------------------------------------------------------------------------
# Scenario 1: Happy Path
# ---------------------------------------------------------------------------


def test_scenario_1_happy_path_executes_real_sql_and_traces(
    ro_executor: ReadOnlySQLExecutor,
) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Aggregate order_items and approved returns per order_id, exclude cancelled orders, group by region.",
                sql=CANONICAL_REGION_NET_REVENUE_SQL,
                assumptions=["Áp dụng công thức Canonical Net Revenue năm 2025."],
            )
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Doanh thu ròng năm 2025 đã được tổng hợp đầy đủ cho cả 4 khu vực.",
            chart_config=ChartConfig(
                chart_type="bar",
                x_col="region_name",
                y_cols=["net_revenue"],
                title="Doanh thu ròng theo khu vực năm 2025",
            ),
        ),
    )
    assert isinstance(fake_llm, BaseLLMClient)

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Doanh thu ròng theo khu vực năm 2025 là bao nhiêu?")

    assert resp.status == "success"
    assert resp.sql is not None
    assert "LIMIT 200" in resp.sql.upper()
    assert resp.columns == ["region_name", "net_revenue"]
    assert resp.row_count == 4
    assert all(row["net_revenue"] > 0 for row in resp.rows)
    assert resp.chart_config.chart_type == "bar"
    assert resp.chart_config.x_col == "region_name"
    assert resp.chart_config.y_cols == ["net_revenue"]

    trace = resp.trace
    assert trace.retry_count == 0
    assert trace.total_duration_ms >= 0.0
    assert {"regions", "stores", "orders", "order_items", "returns"}.issubset(
        set(trace.linked_tables)
    )
    assert "canonical_net_revenue" in trace.glossary_rules_used
    assert trace.total_tokens.input_tokens == 420 + 260
    assert trace.total_tokens.output_tokens == 95 + 70
    assert trace.total_tokens.total_tokens == 515 + 330
    assert [s.step_name for s in trace.steps] == [
        "schema_linking_and_glossary",
        "sql_generation",
        "ast_guardrail",
        "sql_execution",
        "answer_synthesis",
    ]


# ---------------------------------------------------------------------------
# Scenario 2: Self-Correction on Guardrail SCHEMA_OR_SYNTAX_ERROR
# ---------------------------------------------------------------------------


def test_scenario_2_self_correction_after_guardrail_schema_error(
    ro_executor: ReadOnlySQLExecutor,
) -> None:
    bad_column_sql = (
        "SELECT r.region_title, COUNT(o.order_id) AS order_count "
        "FROM orders o JOIN stores s ON s.store_id = o.store_id "
        "JOIN regions r ON r.region_id = s.region_id GROUP BY r.region_title"
    )
    fixed_sql = (
        "SELECT r.region_name, COUNT(o.order_id) AS order_count "
        "FROM orders o JOIN stores s ON s.store_id = o.store_id "
        "JOIN regions r ON r.region_id = s.region_id "
        "WHERE o.status != 'cancelled' GROUP BY r.region_name ORDER BY order_count DESC"
    )

    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Attempt 0 mistakenly uses region_title.",
                sql=bad_column_sql,
            ),
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Attempt 1 fixes region_title -> region_name based on guardrail error.",
                sql=fixed_sql,
            ),
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Đã đếm số đơn hàng theo từng khu vực sau khi tự sửa tên cột.",
            chart_config=ChartConfig(
                chart_type="bar",
                x_col="region_name",
                y_cols=["order_count"],
                title="Số đơn hàng theo khu vực",
            ),
        ),
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Số lượng đơn hàng theo khu vực là bao nhiêu?")

    assert resp.status == "success"
    assert resp.row_count == 4
    assert resp.trace.retry_count == 1
    assert len(fake_llm.sql_calls) == 2
    assert fake_llm.sql_calls[1]["attempt"] == 1
    assert "region_title" in (fake_llm.sql_calls[1]["error_feedback"] or "")
    assert fake_llm.sql_calls[1]["previous_sql"] == bad_column_sql

    guard_steps = [s for s in resp.trace.steps if s.step_name == "ast_guardrail"]
    assert len(guard_steps) == 2
    assert guard_steps[0].status == "schema_or_syntax_error"
    assert guard_steps[1].status == "passed"


# ---------------------------------------------------------------------------
# Scenario 3: Self-Correction on SQLite Runtime Error
# ---------------------------------------------------------------------------


def test_scenario_3_self_correction_after_sqlite_runtime_error(
    ro_executor: ReadOnlySQLExecutor,
) -> None:
    # Passes AST guardrail (valid table/column & SELECT), fails at SQLite runtime (unknown function)
    runtime_error_sql = "SELECT order_id, nonexistent_sqlite_func(shipping_fee) AS fee FROM orders LIMIT 5"
    fixed_sql = "SELECT order_id, ROUND(shipping_fee, 2) AS fee FROM orders ORDER BY order_id LIMIT 5"

    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Attempt 0 calls a non-existent SQLite function.",
                sql=runtime_error_sql,
            ),
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Attempt 1 replaces unknown function with SQLite ROUND().",
                sql=fixed_sql,
            ),
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Đã lấy 5 đơn hàng đầu tiên kèm phí vận chuyển.",
            chart_config=ChartConfig(chart_type="table"),
        ),
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Liệt kê 5 đơn hàng đầu tiên và phí vận chuyển")

    assert resp.status == "success"
    assert resp.row_count == 5
    assert resp.trace.retry_count == 1
    assert len(fake_llm.sql_calls) == 2
    assert "no such function" in (fake_llm.sql_calls[1]["error_feedback"] or "").lower()

    exec_steps = [s for s in resp.trace.steps if s.step_name == "sql_execution"]
    assert len(exec_steps) == 2
    assert exec_steps[0].status == "error"
    assert exec_steps[1].status == "success"


# ---------------------------------------------------------------------------
# Scenario 4: Fail-Fast on SECURITY_VIOLATION (Zero Retries!)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malicious_sql",
    [
        "DROP TABLE orders",
        "SELECT * FROM orders; DROP TABLE orders;",
    ],
)
def test_scenario_4_security_violation_fails_fast_without_retry(
    ro_executor: ReadOnlySQLExecutor,
    malicious_sql: str,
) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Malicious payload simulated for guardrail fail-fast test.",
                sql=malicious_sql,
            ),
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Should NEVER be called because SECURITY_VIOLATION forbids retry.",
                sql="SELECT COUNT(*) FROM orders",
            ),
        ]
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Xóa bảng orders ngay lập tức")

    assert resp.status == "blocked_security"
    assert resp.trace.retry_count == 0
    assert len(fake_llm.sql_calls) == 1
    assert len(fake_llm.synth_calls) == 0
    assert all(s.step_name != "sql_execution" for s in resp.trace.steps)


# ---------------------------------------------------------------------------
# Scenario 5: Out-of-Scope Question (can_answer=False)
# ---------------------------------------------------------------------------


def test_scenario_5_out_of_scope_short_circuits_without_sql(
    ro_executor: ReadOnlySQLExecutor,
) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=False,
                refusal_reason="Cơ sở dữ liệu bán lẻ không lưu thông tin thời tiết hay lương nhân viên.",
                reasoning="Question is outside retail sales schema.",
                sql=None,
            )
        ]
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Thời tiết Hà Nội hôm nay bao nhiêu độ?")

    assert resp.status == "out_of_scope"
    assert resp.sql is None
    assert resp.row_count == 0
    assert "không lưu" in resp.answer
    assert resp.trace.retry_count == 0
    assert len(fake_llm.synth_calls) == 0
    assert [s.step_name for s in resp.trace.steps] == [
        "schema_linking_and_glossary",
        "sql_generation",
    ]


# ---------------------------------------------------------------------------
# Scenario 6: Exhausted Retry Budget (failed_after_retries)
# ---------------------------------------------------------------------------


def test_scenario_6_failed_after_exhausting_retry_budget(
    ro_executor: ReadOnlySQLExecutor,
) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Bad column attempt.",
                sql="SELECT nonexistent_col FROM orders",
            )
        ]
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor, max_retries=3)
    resp = pipeline.run("Cho tôi cột nonexistent_col của đơn hàng")

    assert resp.status == "failed_after_retries"
    assert resp.trace.retry_count == 3
    # Attempt 0 + 3 retries = 4 total SQL generation calls
    assert len(fake_llm.sql_calls) == 4
    assert len(fake_llm.synth_calls) == 0
    guard_steps = [s for s in resp.trace.steps if s.step_name == "ast_guardrail"]
    assert len(guard_steps) == 4
    assert all(s.status == "schema_or_syntax_error" for s in guard_steps)


# ---------------------------------------------------------------------------
# Additional Edge Cases: Zero rows, ChartConfig sanitization, Executor & Client errors
# ---------------------------------------------------------------------------


def test_zero_rows_and_chart_config_sanitization(ro_executor: ReadOnlySQLExecutor) -> None:
    fake_llm = FakeLLMClient(
        sql_responses=[
            SQLGenerationOutput(
                can_answer=True,
                reasoning="Filter year with no data.",
                sql="SELECT order_id, status FROM orders WHERE strftime('%Y', order_date) = '2099'",
            )
        ],
        synth_response=AnswerSynthesisOutput(
            answer="Không tìm thấy đơn hàng nào trong năm 2099.",
            chart_config=ChartConfig(
                chart_type="bar",
                x_col="hallucinated_x",
                y_cols=["hallucinated_y"],
                title="Empty",
            ),
        ),
    )

    pipeline = Text2SQLPipeline(llm_client=fake_llm, executor=ro_executor)
    resp = pipeline.run("Liệt kê đơn hàng năm 2099")

    assert resp.status == "success"
    assert resp.row_count == 0
    assert resp.rows == []
    # Sanitizer must override invalid chart on 0 rows to 'none'
    assert resp.chart_config.chart_type == "none"
    assert resp.chart_config.x_col is None
    assert resp.chart_config.y_cols == []


def test_read_only_executor_rejects_write_directly(ro_executor: ReadOnlySQLExecutor) -> None:
    exec_res = ro_executor.execute("DELETE FROM regions WHERE region_id = 9999")
    assert exec_res.success is False
    assert exec_res.error_message is not None


def test_gemini_client_validates_missing_api_key() -> None:
    with pytest.raises(LLMClientError, match="GEMINI_API_KEY"):
        GeminiLLMClient(api_key="")
    with pytest.raises(LLMClientError, match="GEMINI_API_KEY"):
        GeminiLLMClient(api_key="your_gemini_api_key_here")
