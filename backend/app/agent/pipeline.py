"""End-to-end Text-to-SQL Agent pipeline with AST Guardrail, Self-Correction Loop, and Execution Trace."""

from __future__ import annotations

import time

from backend.app.agent.glossary import format_glossary_for_prompt, get_glossary_entries
from backend.app.agent.guardrail import SQLGuardrail
from backend.app.agent.llm_client import BaseLLMClient, LLMClientError
from backend.app.agent.schema_linker import link_schema_for_question
from backend.app.core.config import get_settings
from backend.app.db.executor import ReadOnlySQLExecutor, SQLExecutionResult
from backend.app.db.introspection import DatabaseSchema, introspect_sqlite_schema
from backend.app.schemas.agent import (
    AgentResponse,
    ChartConfig,
    ExecutionTrace,
    TokenUsage,
    TraceStep,
)


def _sanitize_chart_config(
    chart: ChartConfig,
    columns: list[str],
    row_count: int,
) -> ChartConfig:
    """Ensure ChartConfig strictly references actual returned columns and sensible row counts."""
    if row_count == 0 or not columns:
        return ChartConfig(chart_type="none", x_col=None, y_cols=[], title=chart.title)

    col_set = set(columns)
    safe_x = chart.x_col if chart.x_col in col_set else None
    safe_y = [c for c in chart.y_cols if c in col_set]

    if chart.chart_type in ("bar", "line", "pie"):
        if row_count < 2 or safe_x is None or not safe_y:
            fallback_type = "none" if row_count <= 1 else "table"
            return ChartConfig(
                chart_type=fallback_type,
                x_col=None,
                y_cols=[],
                title=chart.title,
            )

    return ChartConfig(
        chart_type=chart.chart_type,
        x_col=safe_x,
        y_cols=safe_y,
        title=chart.title,
    )


class Text2SQLPipeline:
    """Orchestrates Schema Linking, SQL Generation, AST Guardrail, Read-Only Execution, Self-Correction, and Synthesis."""

    def __init__(
        self,
        *,
        llm_client: BaseLLMClient,
        executor: ReadOnlySQLExecutor,
        schema: DatabaseSchema | None = None,
        max_retries: int | None = None,
        max_limit: int | None = None,
    ) -> None:
        settings = get_settings()
        self._llm = llm_client
        self._executor = executor
        self._schema = schema
        self._max_retries = (
            max_retries if max_retries is not None else settings.SQL_MAX_RETRIES
        )
        self._max_limit = max_limit if max_limit is not None else settings.SQL_DEFAULT_LIMIT
        self._guardrail: SQLGuardrail | None = None

    def _get_schema_and_guardrail(self) -> tuple[DatabaseSchema, SQLGuardrail]:
        if self._schema is None:
            self._schema = introspect_sqlite_schema(self._executor.engine)
        if self._guardrail is None:
            self._guardrail = SQLGuardrail(self._schema, max_limit=self._max_limit)
        return self._schema, self._guardrail

    def run(self, question: str, *, skip_synthesis: bool = False) -> AgentResponse:
        """Execute the full Text-to-SQL pipeline for a user question and return AgentResponse with full trace."""
        pipeline_t0 = time.perf_counter()
        steps: list[TraceStep] = []
        total_tokens = TokenUsage()

        def _finalize_trace(
            *,
            retry_count: int,
            linked_tables: list[str],
            glossary_rules: list[str],
        ) -> ExecutionTrace:
            return ExecutionTrace(
                total_duration_ms=round((time.perf_counter() - pipeline_t0) * 1000.0, 2),
                retry_count=retry_count,
                linked_tables=linked_tables,
                glossary_rules_used=glossary_rules,
                total_tokens=total_tokens,
                steps=steps,
            )

        # ------------------------------------------------------------------
        # Stage 1: Dynamic Schema Introspection + Schema Linking + Glossary
        # ------------------------------------------------------------------
        t0 = time.perf_counter()
        try:
            schema, guardrail = self._get_schema_and_guardrail()
            link_result = link_schema_for_question(question, schema, fallback_to_full=True)
            linked_tables = link_result.linked_tables
            schema_context = schema.format_for_prompt(
                selected_tables=linked_tables, style="markdown"
            )
            glossary_entries = get_glossary_entries(question)
            glossary_rules = [entry.key for entry in glossary_entries]
            glossary_context = format_glossary_for_prompt(question)
        except Exception as exc:
            steps.append(
                TraceStep(
                    step_name="schema_linking_and_glossary",
                    attempt=0,
                    status="error",
                    duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    details={"error": str(exc)},
                )
            )
            return AgentResponse(
                question=question,
                status="error",
                answer=f"Không thể khởi tạo ngữ cảnh schema cơ sở dữ liệu: {exc}",
                trace=_finalize_trace(retry_count=0, linked_tables=[], glossary_rules=[]),
            )

        steps.append(
            TraceStep(
                step_name="schema_linking_and_glossary",
                attempt=0,
                status="success",
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                details={
                    "seed_tables": link_result.seed_tables,
                    "bridge_tables": link_result.bridge_tables,
                    "linked_tables": linked_tables,
                    "used_fallback_full_schema": link_result.used_fallback_full_schema,
                    "glossary_rules_used": glossary_rules,
                },
            )
        )

        # ------------------------------------------------------------------
        # Stages 2-4: SQL Generation -> AST Guardrail -> Execution (+ Self-Correction)
        # ------------------------------------------------------------------
        previous_sql: str | None = None
        error_feedback: str | None = None
        final_sql: str | None = None
        exec_result: SQLExecutionResult | None = None
        retries_used = 0

        for attempt in range(0, self._max_retries + 1):
            retries_used = attempt

            # Stage 2: SQL Generation (Structured Output)
            gen_t0 = time.perf_counter()
            try:
                sql_output, gen_usage = self._llm.generate_sql(
                    question=question,
                    schema_context=schema_context,
                    glossary_context=glossary_context,
                    previous_sql=previous_sql,
                    error_feedback=error_feedback,
                    attempt=attempt,
                )
            except LLMClientError as exc:
                steps.append(
                    TraceStep(
                        step_name="sql_generation",
                        attempt=attempt,
                        status="error",
                        duration_ms=round((time.perf_counter() - gen_t0) * 1000.0, 2),
                        details={"error": str(exc)},
                    )
                )
                return AgentResponse(
                    question=question,
                    status="error",
                    answer=f"Lỗi khi gọi mô hình LLM: {exc}",
                    sql=previous_sql,
                    trace=_finalize_trace(
                        retry_count=attempt,
                        linked_tables=linked_tables,
                        glossary_rules=glossary_rules,
                    ),
                )

            total_tokens = total_tokens + gen_usage
            steps.append(
                TraceStep(
                    step_name="sql_generation",
                    attempt=attempt,
                    status="success" if sql_output.can_answer else "out_of_scope",
                    duration_ms=round((time.perf_counter() - gen_t0) * 1000.0, 2),
                    token_usage=gen_usage,
                    details={
                        "can_answer": sql_output.can_answer,
                        "reasoning": sql_output.reasoning,
                        "sql": sql_output.sql,
                        "assumptions": sql_output.assumptions,
                        "refusal_reason": sql_output.refusal_reason,
                        "is_retry": attempt > 0,
                    },
                )
            )

            # Out-of-scope short-circuit (do NOT execute SQL)
            if not sql_output.can_answer:
                refusal_msg = (
                    sql_output.refusal_reason
                    or "Câu hỏi nằm ngoài phạm vi dữ liệu bán lẻ hiện có trong hệ thống."
                )
                return AgentResponse(
                    question=question,
                    status="out_of_scope",
                    answer=refusal_msg,
                    sql=None,
                    chart_config=ChartConfig(chart_type="none"),
                    trace=_finalize_trace(
                        retry_count=attempt,
                        linked_tables=linked_tables,
                        glossary_rules=glossary_rules,
                    ),
                )

            candidate_sql = (sql_output.sql or "").strip()
            if not candidate_sql:
                previous_sql = ""
                error_feedback = (
                    "Model returned can_answer=true but sql was empty. "
                    "Provide a valid SQLite SELECT statement."
                )
                if attempt < self._max_retries:
                    continue
                break

            # Stage 3: sqlglot AST Guardrail
            guard_t0 = time.perf_counter()
            guard_res = guardrail.validate(candidate_sql)
            guard_ms = round((time.perf_counter() - guard_t0) * 1000.0, 2)
            steps.append(
                TraceStep(
                    step_name="ast_guardrail",
                    attempt=attempt,
                    status="passed" if guard_res.is_valid else guard_res.violation_type.lower(),
                    duration_ms=guard_ms,
                    details={
                        "is_valid": guard_res.is_valid,
                        "violation_type": guard_res.violation_type,
                        "violations": guard_res.violations,
                        "referenced_tables": guard_res.referenced_tables,
                        "limit_injected": guard_res.limit_injected,
                        "limit_capped": guard_res.limit_capped,
                        "sanitized_sql": guard_res.sanitized_sql,
                    },
                )
            )

            if not guard_res.is_valid:
                # Fail-fast on SECURITY_VIOLATION — NEVER retry to bypass security!
                if guard_res.violation_type == "SECURITY_VIOLATION":
                    reason = "; ".join(guard_res.violations)
                    return AgentResponse(
                        question=question,
                        status="blocked_security",
                        answer=(
                            "Truy vấn đã bị AST Guardrail chặn ngay lập tức do vi phạm chính sách "
                            f"bảo mật chỉ đọc: {reason}"
                        ),
                        sql=candidate_sql,
                        chart_config=ChartConfig(chart_type="none"),
                        trace=_finalize_trace(
                            retry_count=attempt,
                            linked_tables=linked_tables,
                            glossary_rules=glossary_rules,
                        ),
                    )

                # Recoverable SCHEMA_OR_SYNTAX_ERROR -> feed exact error back for Self-Correction
                previous_sql = candidate_sql
                error_feedback = "AST Guardrail error: " + "; ".join(guard_res.violations)
                if attempt < self._max_retries:
                    continue
                break

            # Stage 4: Read-Only SQLite Execution
            assert guard_res.sanitized_sql is not None
            sanitized_sql = guard_res.sanitized_sql
            current_exec = self._executor.execute(sanitized_sql)
            steps.append(
                TraceStep(
                    step_name="sql_execution",
                    attempt=attempt,
                    status="success" if current_exec.success else "error",
                    duration_ms=current_exec.duration_ms,
                    details={
                        "row_count": current_exec.row_count,
                        "columns": current_exec.columns,
                        "error_message": current_exec.error_message,
                    },
                )
            )

            if not current_exec.success:
                previous_sql = sanitized_sql
                error_feedback = f"SQLite execution error: {current_exec.error_message}"
                if attempt < self._max_retries:
                    continue
                break

            # Execution succeeded!
            final_sql = sanitized_sql
            exec_result = current_exec
            break

        # Exhausted retry budget without a successful execution
        if exec_result is None or final_sql is None:
            return AgentResponse(
                question=question,
                status="failed_after_retries",
                answer=(
                    f"Không thể tạo và thực thi câu SQL hợp lệ sau {self._max_retries} vòng tự sửa lỗi. "
                    f"Lỗi gần nhất: {error_feedback or 'Không xác định'}"
                ),
                sql=previous_sql,
                chart_config=ChartConfig(chart_type="none"),
                trace=_finalize_trace(
                    retry_count=retries_used,
                    linked_tables=linked_tables,
                    glossary_rules=glossary_rules,
                ),
            )

        # ------------------------------------------------------------------
        # Stage 5: Answer Synthesis + ChartConfig Validation (optional)
        # ------------------------------------------------------------------
        if skip_synthesis:
            steps.append(
                TraceStep(
                    step_name="answer_synthesis",
                    attempt=retries_used,
                    status="skipped",
                    duration_ms=0.0,
                    details={"skipped": True, "reason": "skip_synthesis=True"},
                )
            )
            return AgentResponse(
                question=question,
                status="success",
                answer=f"[Synthesis skipped] Query returned {exec_result.row_count} row(s).",
                sql=final_sql,
                columns=exec_result.columns,
                rows=exec_result.rows,
                row_count=exec_result.row_count,
                chart_config=ChartConfig(chart_type="none"),
                trace=_finalize_trace(
                    retry_count=retries_used,
                    linked_tables=linked_tables,
                    glossary_rules=glossary_rules,
                ),
            )

        synth_t0 = time.perf_counter()
        try:
            synth_output, synth_usage = self._llm.synthesize_answer(
                question=question,
                sql=final_sql,
                columns=exec_result.columns,
                rows=exec_result.rows,
                row_count=exec_result.row_count,
            )
        except LLMClientError as exc:
            steps.append(
                TraceStep(
                    step_name="answer_synthesis",
                    attempt=retries_used,
                    status="error",
                    duration_ms=round((time.perf_counter() - synth_t0) * 1000.0, 2),
                    details={"error": str(exc)},
                )
            )
            return AgentResponse(
                question=question,
                status="error",
                answer=f"Truy vấn SQL đã chạy thành công nhưng lỗi khi tổng hợp câu trả lời: {exc}",
                sql=final_sql,
                columns=exec_result.columns,
                rows=exec_result.rows,
                row_count=exec_result.row_count,
                chart_config=ChartConfig(chart_type="none"),
                trace=_finalize_trace(
                    retry_count=retries_used,
                    linked_tables=linked_tables,
                    glossary_rules=glossary_rules,
                ),
            )

        total_tokens = total_tokens + synth_usage
        safe_chart = _sanitize_chart_config(
            synth_output.chart_config,
            exec_result.columns,
            exec_result.row_count,
        )
        steps.append(
            TraceStep(
                step_name="answer_synthesis",
                attempt=retries_used,
                status="success",
                duration_ms=round((time.perf_counter() - synth_t0) * 1000.0, 2),
                token_usage=synth_usage,
                details={
                    "chart_type": safe_chart.chart_type,
                    "x_col": safe_chart.x_col,
                    "y_cols": safe_chart.y_cols,
                    "title": safe_chart.title,
                },
            )
        )

        return AgentResponse(
            question=question,
            status="success",
            answer=synth_output.answer,
            sql=final_sql,
            columns=exec_result.columns,
            rows=exec_result.rows,
            row_count=exec_result.row_count,
            chart_config=safe_chart,
            trace=_finalize_trace(
                retry_count=retries_used,
                linked_tables=linked_tables,
                glossary_rules=glossary_rules,
            ),
        )
