"""Pydantic v2 API request and response schemas for the FastAPI backend."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from backend.app.db.introspection import ForeignKeyInfo, TableInfo
from backend.app.schemas.agent import (
    AgentResponse,
    AgentStatus,
    ChartConfig,
    ExecutionTrace,
)


class QueryRequest(BaseModel):
    """Incoming natural language analytics query payload."""

    question: str = Field(
        ...,
        min_length=1,
        max_length=1000,
        description="Natural language business question about retail sales.",
    )
    include_trace: bool = Field(
        default=True,
        description="Include full step-by-step ExecutionTrace in response.",
    )

    @field_validator("question")
    @classmethod
    def _validate_question_not_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Question must not be empty or whitespace only.")
        return cleaned


class QueryResponse(BaseModel):
    """Structured analytics response consumed by Streamlit Frontend or API clients."""

    request_id: str
    question: str
    status: AgentStatus
    answer: str
    sql: str | None = None
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    chart_config: ChartConfig = Field(default_factory=ChartConfig)
    trace: ExecutionTrace | None = None

    @classmethod
    def from_agent_response(
        cls,
        *,
        request_id: str,
        agent_response: AgentResponse,
        include_trace: bool = True,
    ) -> QueryResponse:
        return cls(
            request_id=request_id,
            question=agent_response.question,
            status=agent_response.status,
            answer=agent_response.answer,
            sql=agent_response.sql,
            columns=agent_response.columns,
            rows=agent_response.rows,
            row_count=agent_response.row_count,
            chart_config=agent_response.chart_config,
            trace=agent_response.trace if include_trace else None,
        )


class HealthResponse(BaseModel):
    """Backend health check metadata (never exposes secrets/API keys)."""

    status: Literal["ok", "degraded"]
    db_connected: bool
    table_count: int
    llm_configured: bool
    model_name: str


class GlossaryRuleSummary(BaseModel):
    """Serializable Business Glossary entry for Schema Explorer."""

    key: str
    title: str
    definition: str
    sql_guidance: str
    always_include: bool = False


class SchemaResponse(BaseModel):
    """Introspected SQLite database metadata and Business Glossary rules."""

    table_count: int
    tables: list[TableInfo] = Field(default_factory=list)
    foreign_keys: list[ForeignKeyInfo] = Field(default_factory=list)
    glossary_rules: list[GlossaryRuleSummary] = Field(default_factory=list)


class ErrorResponse(BaseModel):
    """Unified structured API error payload (no raw stacktrace exposure)."""

    request_id: str
    error_code: str
    message: str
