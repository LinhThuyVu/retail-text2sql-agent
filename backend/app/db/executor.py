"""Read-only SQLite query executor with JSON-safe result serialization."""

from __future__ import annotations

import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from backend.app.db.session import create_sqlite_engine


class SQLExecutionResult(BaseModel):
    """Outcome of executing a validated SQL query against read-only SQLite."""

    success: bool
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    row_count: int = 0
    error_message: str | None = None
    duration_ms: float = 0.0


def _to_json_safe(value: Any) -> Any:
    """Convert SQLite/SQLAlchemy cell values into clean JSON-serializable primitives."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


class ReadOnlySQLExecutor:
    """Executes SQL strictly through a read-only SQLite connection (mode=ro + PRAGMA query_only=ON)."""

    def __init__(
        self,
        database_url: str | None = None,
        *,
        engine: Engine | None = None,
    ) -> None:
        if engine is not None:
            self._engine = engine
            self._owns_engine = False
        else:
            self._engine = create_sqlite_engine(database_url, read_only=True)
            self._owns_engine = True

    @property
    def engine(self) -> Engine:
        return self._engine

    def execute(self, sql: str) -> SQLExecutionResult:
        """Run a read-only SQL query and return structured, JSON-safe results."""
        t0 = time.perf_counter()
        try:
            with self._engine.connect() as conn:
                # Defense-in-depth: ensure query_only is active even if an external engine was passed
                query_only = conn.execute(text("PRAGMA query_only")).scalar_one()
                if int(query_only) != 1:
                    conn.execute(text("PRAGMA query_only=ON"))

                result = conn.execute(text(sql))
                columns = list(result.keys())
                raw_rows = result.fetchall()
                rows = [
                    {col: _to_json_safe(val) for col, val in zip(columns, row, strict=False)}
                    for row in raw_rows
                ]
                duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                return SQLExecutionResult(
                    success=True,
                    columns=columns,
                    rows=rows,
                    row_count=len(rows),
                    error_message=None,
                    duration_ms=duration_ms,
                )
        except SQLAlchemyError as exc:
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            # Extract concise underlying SQLite error message for self-correction feedback
            orig = getattr(exc, "orig", None)
            err_msg = str(orig) if orig is not None else str(exc)
            return SQLExecutionResult(
                success=False,
                error_message=err_msg,
                duration_ms=duration_ms,
            )
        except Exception as exc:  # pragma: no cover - defensive fallback
            duration_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return SQLExecutionResult(
                success=False,
                error_message=str(exc),
                duration_ms=duration_ms,
            )

    def close(self) -> None:
        if self._owns_engine:
            self._engine.dispose()

    def __enter__(self) -> ReadOnlySQLExecutor:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()
