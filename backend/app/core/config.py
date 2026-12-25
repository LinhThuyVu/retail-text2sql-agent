"""Application configuration powered by pydantic-settings."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ENV_FILE = REPO_ROOT / ".env"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and repo-root `.env`."""

    model_config = SettingsConfigDict(
        env_file=DEFAULT_ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    DATABASE_URL: str = Field(
        default="sqlite:///data/retail.db",
        description="SQLite SQLAlchemy connection URL.",
    )
    LLM_PROVIDER: Literal["gemini", "anthropic"] = Field(
        default="gemini",
        description="Active LLM provider ('gemini' or 'anthropic').",
    )
    GEMINI_API_KEY: str = Field(
        default="",
        description="Google Gemini API key for google-genai client.",
    )
    GEMINI_MODEL: str = Field(
        default="gemini-2.5-flash",
        description="Default Gemini model name for Text-to-SQL generation.",
    )
    GEMINI_SQL_THINKING_BUDGET: int | None = Field(
        default=1024,
        ge=0,
        le=24576,
        description="Optional thinking token budget for SQL generation (0 disables thinking).",
    )
    GEMINI_SYNTHESIS_THINKING_BUDGET: int | None = Field(
        default=0,
        ge=0,
        le=24576,
        description="Optional thinking token budget for answer synthesis (0 disables thinking for lower latency).",
    )
    ANTHROPIC_API_KEY: str = Field(
        default="",
        description="Anthropic API key for Claude models.",
    )
    ANTHROPIC_MODEL: str = Field(
        default="claude-sonnet-5-6",
        description="Default Anthropic Claude model name for Text-to-SQL generation.",
    )
    BACKEND_URL: str = Field(
        default="http://localhost:8000",
        description="FastAPI backend base URL used by Streamlit frontend.",
    )
    SQL_DEFAULT_LIMIT: int = Field(
        default=200,
        ge=1,
        le=5000,
        description="Default and maximum row LIMIT enforced by SQL AST guardrail.",
    )
    SQL_MAX_RETRIES: int = Field(
        default=3,
        ge=0,
        le=5,
        description="Maximum number of self-correction retry rounds.",
    )
    LOG_LEVEL: str = Field(
        default="INFO",
        description="Application log level.",
    )

    @property
    def active_model_name(self) -> str:
        """Return configured model name for the active LLM_PROVIDER."""
        if self.LLM_PROVIDER == "anthropic":
            return self.ANTHROPIC_MODEL
        return self.GEMINI_MODEL

    @property
    def sqlite_db_path(self) -> Path | None:
        """Return resolved filesystem path for file-based SQLite URLs, or None for :memory:."""
        return extract_sqlite_path(self.DATABASE_URL)


def extract_sqlite_path(database_url: str) -> Path | None:
    """Extract filesystem Path from a SQLite SQLAlchemy URL.

    Returns ``None`` for in-memory URLs (``sqlite:///:memory:`` or ``sqlite://``).
    """
    prefix = "sqlite:///"
    if not database_url.startswith("sqlite:"):
        raise ValueError(f"Only SQLite DATABASE_URL is supported, got: {database_url!r}")
    if database_url in ("sqlite://", "sqlite:///:memory:"):
        return None
    if not database_url.startswith(prefix):
        raise ValueError(f"Unsupported SQLite URL format: {database_url!r}")

    raw_path = database_url[len(prefix) :]
    if not raw_path or raw_path == ":memory:":
        return None
    # Strip query string if present (e.g. ?mode=ro)
    clean_path = raw_path.split("?", 1)[0]
    return Path(clean_path)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
