"""FastAPI application entrypoint for retail-text2sql-agent.

Run locally (Windows PowerShell):
    uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --reload
"""

from __future__ import annotations

import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from backend.app.agent.llm_client import LLMClientError
from backend.app.api.deps import AppRuntimeState
from backend.app.api.routes import router
from backend.app.core.config import Settings, get_settings
from backend.app.core.logging import get_logger, get_request_id, set_request_id, setup_logging
from backend.app.db.executor import ReadOnlySQLExecutor
from backend.app.db.introspection import introspect_sqlite_schema
from backend.app.schemas.api import ErrorResponse

logger = get_logger("api.main")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Application factory creating a configured FastAPI instance with lifespan & middleware."""
    resolved_settings = settings or get_settings()
    setup_logging(resolved_settings.LOG_LEVEL)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        executor = ReadOnlySQLExecutor(database_url=resolved_settings.DATABASE_URL)
        schema = None
        try:
            schema = introspect_sqlite_schema(executor.engine)
            logger.info(
                "Startup complete | database=%s | tables=%d",
                resolved_settings.DATABASE_URL,
                len(schema.tables),
            )
        except Exception as exc:
            logger.warning("Startup schema introspection deferred: %s", exc)

        app.state.runtime = AppRuntimeState(
            settings=resolved_settings,
            executor=executor,
            schema=schema,
        )
        try:
            yield
        finally:
            executor.close()
            logger.info("Shutdown complete | SQLite read-only executor closed")

    app = FastAPI(
        title="Retail Text-to-SQL Agent API",
        version="0.1.0",
        description=(
            "Production-grade Retail Sales Text-to-SQL Backend featuring dynamic schema introspection, "
            "sqlglot AST Guardrail, Self-Correction Loop, and Execution Trace."
        ),
        lifespan=lifespan,
    )

    # CORS for local / Docker Streamlit frontend
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def request_id_and_timing_middleware(request: Request, call_next):
        req_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex[:12]
        set_request_id(req_id)
        t0 = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        response.headers["X-Request-ID"] = req_id
        logger.info(
            "%s %s -> %d (%.2f ms)",
            request.method,
            request.url.path,
            response.status_code,
            elapsed_ms,
        )
        return response

    @app.exception_handler(LLMClientError)
    async def llm_client_error_handler(_request: Request, exc: LLMClientError) -> JSONResponse:
        req_id = get_request_id()
        err_msg = str(exc)
        error_code = (
            "LLM_NOT_CONFIGURED"
            if ("GEMINI_API_KEY" in err_msg or "ANTHROPIC_API_KEY" in err_msg)
            else "LLM_SERVICE_UNAVAILABLE"
        )
        logger.warning("LLMClientError (%s): %s", error_code, err_msg)
        body = ErrorResponse(
            request_id=req_id,
            error_code=error_code,
            message=err_msg,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=body.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        req_id = get_request_id()
        first_err = exc.errors()[0] if exc.errors() else {"msg": "Invalid request payload."}
        loc = ".".join(str(p) for p in first_err.get("loc", []))
        msg = f"{loc}: {first_err.get('msg', 'Validation error')}" if loc else str(first_err.get("msg"))
        body = ErrorResponse(
            request_id=req_id,
            error_code="VALIDATION_ERROR",
            message=msg,
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=body.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(_request: Request, exc: Exception) -> JSONResponse:
        req_id = get_request_id()
        logger.exception("Unhandled server exception: %s", exc)
        body = ErrorResponse(
            request_id=req_id,
            error_code="INTERNAL_SERVER_ERROR",
            message="An internal server error occurred. Please check server logs with request_id.",
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=body.model_dump(),
            headers={"X-Request-ID": req_id},
        )

    app.include_router(router)
    return app


app = create_app()
