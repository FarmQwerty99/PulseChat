from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from core.config import settings
from core.logger import get_logger
from core.performance import record_database_query, request_performance
from models import Base

logger = get_logger(__name__)
SQLITE_FALLBACK_URL = "sqlite+aiosqlite:///./local_pulse.db"
DATABASE_OPERATION_TIMEOUT = 8.0


def get_async_database_url() -> str:
    configured_url = (
        settings.database_url.get_secret_value() if settings.database_url else None
    )
    if configured_url is not None:
        configured_url = configured_url.strip()
    if not configured_url:
        return SQLITE_FALLBACK_URL
    if configured_url.startswith("postgres://"):
        configured_url = configured_url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif configured_url.startswith("postgresql://"):
        configured_url = configured_url.replace(
            "postgresql://",
            "postgresql+asyncpg://",
            1,
        )
    if configured_url.startswith("postgresql+"):
        parsed_url = urlsplit(configured_url)
        if not parsed_url.netloc:
            return configured_url
        query = parse_qsl(parsed_url.query, keep_blank_values=True)
        if any(key == "sslmode" for key, _ in query):
            query = [
                ("ssl" if key == "sslmode" else key, value)
                for key, value in query
            ]
        return urlunsplit(
            parsed_url._replace(
                scheme="postgresql+asyncpg",
                query=urlencode(query),
            )
        )
    if configured_url.startswith("sqlite://"):
        return configured_url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    return configured_url


DATABASE_URL = get_async_database_url()
IS_POSTGRESQL = DATABASE_URL.startswith("postgresql+asyncpg://")
POSTGRES_SCHEMA = "staging" if settings.env == "staging" else "public"

_connect_args: dict[str, Any] = (
    {"statement_cache_size": 0}
    if IS_POSTGRESQL
    else {"timeout": 30}
)

_engine_kwargs: dict[str, Any] = (
    {
        "pool_size": 5,
        "max_overflow": 10,
        "pool_recycle": 300,
        "pool_pre_ping": False,
    }
    if IS_POSTGRESQL
    else {}
)

engine: AsyncEngine = create_async_engine(
    DATABASE_URL,
    connect_args=_connect_args,
    **_engine_kwargs,
)
db_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


def _before_cursor_execute(
    _connection: Any,
    _cursor: Any,
    _statement: str,
    _parameters: Any,
    execution_context: Any,
    _executemany: bool,
) -> None:
    if request_performance.get() is not None:
        execution_context._pulsechat_query_started = time.perf_counter()


def _after_cursor_execute(
    _connection: Any,
    _cursor: Any,
    _statement: str,
    _parameters: Any,
    execution_context: Any,
    _executemany: bool,
) -> None:
    started_at = getattr(execution_context, "_pulsechat_query_started", None)
    if started_at is not None:
        record_database_query(time.perf_counter() - started_at)


event.listen(engine.sync_engine, "before_cursor_execute", _before_cursor_execute)
event.listen(engine.sync_engine, "after_cursor_execute", _after_cursor_execute)

if IS_POSTGRESQL:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_postgres_search_path(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET search_path TO {POSTGRES_SCHEMA};")
        cursor.close()
else:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA busy_timeout=30000;")
        cursor.close()


async def _apply_startup_schema_migrations(connection: Any, *, is_postgresql: bool) -> None:
    if is_postgresql:
        await connection.execute(
            text(
                "ALTER TABLE chats "
                "ADD COLUMN IF NOT EXISTS description VARCHAR(300)"
            )
        )
        await connection.execute(
            text(
                "ALTER TABLE chat_members "
                "ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT TRUE"
            )
        )
        await connection.execute(
            text(
                "ALTER TABLE chat_members "
                "ADD COLUMN IF NOT EXISTS left_at TIMESTAMPTZ"
            )
        )
        await connection.execute(
            text("UPDATE chat_members SET is_active = TRUE WHERE is_active IS NULL")
        )
        return

    chat_cols = {
        col[1]
        for col in (await connection.execute(text("PRAGMA table_info(chats)"))).fetchall()
    }
    if "description" not in chat_cols:
        await connection.execute(
            text("ALTER TABLE chats ADD COLUMN description VARCHAR(300)")
        )

    member_cols = {
        col[1]
        for col in (await connection.execute(text("PRAGMA table_info(chat_members)"))).fetchall()
    }
    if "is_active" not in member_cols:
        await connection.execute(
            text("ALTER TABLE chat_members ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1")
        )
    if "left_at" not in member_cols:
        await connection.execute(
            text("ALTER TABLE chat_members ADD COLUMN left_at DATETIME")
        )
    await connection.execute(
        text("UPDATE chat_members SET is_active = 1 WHERE is_active IS NULL")
    )


async def init_db() -> dict[str, str]:
    try:
        async with asyncio.timeout(DATABASE_OPERATION_TIMEOUT):
            async with engine.begin() as connection:
                if IS_POSTGRESQL:
                    await connection.execute(
                        text(f"CREATE SCHEMA IF NOT EXISTS {POSTGRES_SCHEMA}")
                    )
                    await connection.execute(
                        text(f"SET search_path TO {POSTGRES_SCHEMA}")
                    )
                await connection.run_sync(Base.metadata.create_all)
                await _apply_startup_schema_migrations(
                    connection,
                    is_postgresql=IS_POSTGRESQL,
                )

        logger.info(
            "Database schema is ready (schema=%s)",
            POSTGRES_SCHEMA if IS_POSTGRESQL else "sqlite",
            extra={"module_context": "database"},
        )
        return {
            "status": "awake",
            "backend": "postgresql" if IS_POSTGRESQL else "sqlite",
        }
    except Exception as exc:
        logger.exception("Database initialization failed; application will continue")
        return {
            "status": "error",
            "backend": "postgresql" if IS_POSTGRESQL else "sqlite",
            "message": str(exc)[:300] or exc.__class__.__name__,
        }


async def get_db() -> AsyncIterator[AsyncSession]:
    async with db_session_factory() as session:
        if IS_POSTGRESQL and POSTGRES_SCHEMA != "public":
            await session.execute(text(f"SET LOCAL search_path TO {POSTGRES_SCHEMA}"))
        yield session


async def ping_db() -> dict[str, str | float]:
    started_at = time.perf_counter()
    try:
        async with asyncio.timeout(DATABASE_OPERATION_TIMEOUT):
            async with engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        return {
            "status": "awake",
            "backend": "postgresql" if IS_POSTGRESQL else "sqlite",
            "latency_ms": latency_ms,
        }
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started_at) * 1000, 2)
        logger.warning(
            "Database ping failed: %s",
            str(exc)[:300] or exc.__class__.__name__,
            extra={"module_context": "database"},
        )
        return {
            "status": "error",
            "backend": "postgresql" if IS_POSTGRESQL else "sqlite",
            "latency_ms": latency_ms,
        }


async def dispose_db() -> None:
    await engine.dispose()