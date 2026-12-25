"""Structured logging configuration with request_id context propagation."""

from __future__ import annotations

import logging
import sys
from contextvars import ContextVar

from backend.app.core.config import get_settings

_request_id_ctx: ContextVar[str] = ContextVar("request_id", default="-")


def set_request_id(request_id: str) -> None:
    """Bind a request_id to the current execution context."""
    _request_id_ctx.set(request_id)


def get_request_id() -> str:
    """Return the active request_id for the current context."""
    return _request_id_ctx.get()


class _RequestIdFilter(logging.Filter):
    """Inject active request_id into every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = get_request_id()
        return True


def setup_logging(level: str | None = None) -> None:
    """Configure application-wide structured logging once using LOG_LEVEL from Settings."""
    resolved_level = (level or get_settings().LOG_LEVEL or "INFO").upper()
    numeric_level = getattr(logging, resolved_level, logging.INFO)

    root_logger = logging.getLogger("retail_agent")
    root_logger.setLevel(numeric_level)
    root_logger.propagate = False

    if not root_logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setLevel(numeric_level)
        handler.addFilter(_RequestIdFilter())
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-7s | req=%(request_id)s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)
    else:
        for handler in root_logger.handlers:
            handler.setLevel(numeric_level)


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the retail_agent namespace."""
    setup_logging()
    return logging.getLogger(f"retail_agent.{name}")
