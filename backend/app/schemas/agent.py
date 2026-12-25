"""Pydantic v2 schemas for Text-to-SQL structured output, execution trace, and agent response."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class SQLGenerationOutput(BaseModel):
    """Structured LLM output for SQL planning and generation."""

    can_answer: bool = Field(
        description="True if the user's question can be answered from the provided retail SQLite schema; False if out-of-scope or unanswerable."
    )
    refusal_reason: str | None = Field(
        default=None,
        description="Clear explanation when can_answer is False; None otherwise.",
    )
    reasoning: str = Field(
        description="Concise step-by-step SQL plan explaining tables, joins, filters, and business rules applied."
    )
    sql: str | None = Field(
        default=None,
        description="Single valid SQLite SELECT query (may use WITH CTEs). Must be None when can_answer is False.",
    )
    assumptions: list[str] = Field(
        default_factory=list,
        description="Explicit analytical assumptions made while constructing the SQL query.",
    )


class ChartConfig(BaseModel):
    """Chart specification validated against actual SQL result columns."""

    chart_type: Literal["none", "bar", "line", "pie", "table"] = "none"
    x_col: str | None = None
    y_cols: list[str] = Field(default_factory=list)
    title: str | None = None


class AnswerSynthesisOutput(BaseModel):
    """Structured LLM output for data-grounded natural language answer and visualization config."""

    answer: str = Field(
        description="Concise, data-grounded answer citing only numbers actually present in the query result."
    )
    chart_config: ChartConfig = Field(default_factory=ChartConfig)


class TokenUsage(BaseModel):
    """Token accounting for one or more LLM calls."""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def __add__(self, other: TokenUsage) -> TokenUsage:
        return TokenUsage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
        )


class TraceStep(BaseModel):
    """Observability record for a single stage in the Text-to-SQL pipeline."""

    step_name: str
    attempt: int = 0
    status: str
    duration_ms: float
    token_usage: TokenUsage | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class ExecutionTrace(BaseModel):
    """Complete end-to-end observability trace for an agent invocation."""

    total_duration_ms: float = 0.0
    retry_count: int = 0
    linked_tables: list[str] = Field(default_factory=list)
    glossary_rules_used: list[str] = Field(default_factory=list)
    total_tokens: TokenUsage = Field(default_factory=TokenUsage)
    steps: list[TraceStep] = Field(default_factory=list)


AgentStatus = Literal[
    "success",
    "out_of_scope",
    "blocked_security",
    "failed_after_retries",
    "error",
]


class AgentResponse(BaseModel):
    """Top-level response returned by the Text-to-SQL pipeline."""

    question: str
    status: AgentStatus
    answer: str
    sql: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    chart_config: ChartConfig = Field(default_factory=ChartConfig)
    trace: ExecutionTrace
