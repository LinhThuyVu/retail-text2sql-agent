"""FastAPI dependency providers and application state container."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status

from backend.app.agent.llm_client import BaseLLMClient, _PLACEHOLDER_KEYS, create_llm_client
from backend.app.agent.pipeline import Text2SQLPipeline
from backend.app.core.config import Settings, get_settings
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.introspection import DatabaseSchema, introspect_sqlite_schema


@dataclass
class AppRuntimeState:
    """Shared runtime resources initialized in FastAPI lifespan."""

    settings: Settings
    executor: ReadOnlySQLExecutor
    schema: DatabaseSchema | None = None


def is_llm_configured(settings: Settings) -> bool:
    """Return True if a non-placeholder API key is configured for the active LLM_PROVIDER (never reveals key)."""
    if settings.LLM_PROVIDER == "anthropic":
        return settings.ANTHROPIC_API_KEY.strip().lower() not in _PLACEHOLDER_KEYS
    return settings.GEMINI_API_KEY.strip().lower() not in _PLACEHOLDER_KEYS


def get_app_settings(request: Request) -> Settings:
    """Resolve Settings from app state (or fallback to get_settings)."""
    runtime: AppRuntimeState | None = getattr(request.app.state, "runtime", None)
    if runtime is not None:
        return runtime.settings
    return get_settings()


def get_executor(request: Request) -> ReadOnlySQLExecutor:
    """Resolve the shared read-only SQLite executor from app state."""
    runtime: AppRuntimeState | None = getattr(request.app.state, "runtime", None)
    if runtime is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database executor is not initialized.",
        )
    return runtime.executor


def get_database_schema(
    request: Request,
    executor: ReadOnlySQLExecutor = Depends(get_executor),
) -> DatabaseSchema:
    """Return cached DatabaseSchema or introspect dynamically on demand."""
    runtime: AppRuntimeState | None = getattr(request.app.state, "runtime", None)
    if runtime is not None and runtime.schema is not None:
        return runtime.schema
    schema = introspect_sqlite_schema(executor.engine)
    if runtime is not None:
        runtime.schema = schema
    return schema


def get_llm_client(
    settings: Settings = Depends(get_app_settings),
) -> BaseLLMClient:
    """Instantiate active provider LLM client via factory (easily overridable in tests)."""
    return create_llm_client(settings)


def get_pipeline(
    llm_client: BaseLLMClient = Depends(get_llm_client),
    executor: ReadOnlySQLExecutor = Depends(get_executor),
    schema: DatabaseSchema = Depends(get_database_schema),
    settings: Settings = Depends(get_app_settings),
) -> Text2SQLPipeline:
    """Build a Text2SQLPipeline wired with DI components."""
    return Text2SQLPipeline(
        llm_client=llm_client,
        executor=executor,
        schema=schema,
        max_retries=settings.SQL_MAX_RETRIES,
        max_limit=settings.SQL_DEFAULT_LIMIT,
    )
