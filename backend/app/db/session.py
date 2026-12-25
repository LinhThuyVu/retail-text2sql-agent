"""SQLite SQLAlchemy 2.x engine and session management with strict PRAGMA enforcement."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from backend.app.core.config import extract_sqlite_path, get_settings


def create_sqlite_engine(
    database_url: str | None = None,
    *,
    read_only: bool = False,
    echo: bool = False,
) -> Engine:
    """Create a SQLAlchemy 2.x SQLite engine with PRAGMA foreign_keys=ON on every connection.

    When ``read_only=True`` on a file-based SQLite database, connections are opened via
    SQLite URI ``mode=ro`` in addition to setting ``PRAGMA query_only=ON`` as defense-in-depth.
    """
    url = database_url or get_settings().DATABASE_URL
    db_path = extract_sqlite_path(url)

    connect_args: dict[str, Any] = {"check_same_thread": False}
    engine_kwargs: dict[str, Any] = {"echo": echo, "future": True}

    if db_path is not None:
        if read_only:
            resolved = db_path.resolve()
            ro_uri = f"file:{resolved.as_posix()}?mode=ro"

            def _ro_creator() -> sqlite3.Connection:
                return sqlite3.connect(ro_uri, uri=True, check_same_thread=False)

            engine = create_engine("sqlite://", creator=_ro_creator, **engine_kwargs)
        else:
            db_path.parent.mkdir(parents=True, exist_ok=True)
            engine = create_engine(url, connect_args=connect_args, **engine_kwargs)
    else:
        engine = create_engine(url, connect_args=connect_args, **engine_kwargs)

    @event.listens_for(engine, "connect")
    def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            if read_only:
                cursor.execute("PRAGMA query_only=ON")
        finally:
            cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a SQLAlchemy sessionmaker bound to the given engine."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


@contextmanager
def session_scope(engine: Engine) -> Iterator[Session]:
    """Provide a transactional SQLAlchemy session scope."""
    factory = create_session_factory(engine)
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
