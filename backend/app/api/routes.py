"""FastAPI REST endpoints: /health, /schema, and /query."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from backend.app.agent.glossary import BUSINESS_GLOSSARY
from backend.app.agent.pipeline import Text2SQLPipeline
from backend.app.api.deps import (
    get_app_settings,
    get_database_schema,
    get_executor,
    get_pipeline,
    is_llm_configured,
)
from backend.app.core.config import Settings
from backend.app.core.logging import get_logger, get_request_id
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.introspection import DatabaseSchema
from backend.app.schemas.api import (
    GlossaryRuleSummary,
    HealthResponse,
    QueryRequest,
    QueryResponse,
    SchemaResponse,
)

logger = get_logger("api.routes")
router = APIRouter()


@router.get("/health", response_model=HealthResponse, tags=["System"])
def health_check(
    executor: ReadOnlySQLExecutor = Depends(get_executor),
    settings: Settings = Depends(get_app_settings),
) -> HealthResponse:
    """Verify read-only SQLite connectivity, table count, and LLM configuration status."""
    probe = executor.execute(
        "SELECT COUNT(*) AS cnt FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    db_connected = probe.success
    table_count = int(probe.rows[0]["cnt"]) if probe.success and probe.rows else 0
    llm_ready = is_llm_configured(settings)

    return HealthResponse(
        status="ok" if db_connected else "degraded",
        db_connected=db_connected,
        table_count=table_count,
        llm_configured=llm_ready,
        model_name=settings.active_model_name,
    )


@router.get("/schema", response_model=SchemaResponse, tags=["Metadata"])
def get_schema_metadata(
    schema: DatabaseSchema = Depends(get_database_schema),
) -> SchemaResponse:
    """Return dynamic SQLite schema metadata (tables, columns, FKs, samples) and Business Glossary."""
    ordered_tables = [schema.tables[name] for name in schema.table_names]
    glossary_rules = [
        GlossaryRuleSummary(
            key=entry.key,
            title=entry.title,
            definition=entry.definition,
            sql_guidance=entry.sql_guidance,
            always_include=entry.always_include,
        )
        for entry in BUSINESS_GLOSSARY
    ]
    return SchemaResponse(
        table_count=len(ordered_tables),
        tables=ordered_tables,
        foreign_keys=list(schema.foreign_keys),
        glossary_rules=glossary_rules,
    )


@router.post("/query", response_model=QueryResponse, tags=["Analytics"])
def run_analytics_query(
    payload: QueryRequest,
    pipeline: Text2SQLPipeline = Depends(get_pipeline),
) -> QueryResponse:
    """Execute a natural language retail analytics question through the Text-to-SQL pipeline."""
    request_id = get_request_id()
    agent_response = pipeline.run(payload.question)
    trace = agent_response.trace

    logger.info(
        "POST /query completed | status=%s | retries=%d | rows=%d | duration_ms=%.2f | tokens=%d",
        agent_response.status,
        trace.retry_count,
        agent_response.row_count,
        trace.total_duration_ms,
        trace.total_tokens.total_tokens,
    )

    return QueryResponse.from_agent_response(
        request_id=request_id,
        agent_response=agent_response,
        include_trace=payload.include_trace,
    )
