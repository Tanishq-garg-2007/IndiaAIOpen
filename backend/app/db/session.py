"""Async SQLAlchemy engine, session factory, and DB bootstrap."""

from __future__ import annotations

import ssl
from collections.abc import AsyncGenerator
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import event, inspect, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import get_settings
from app.db.models import Base

_SSL_REQUIRED_MODES = {"require", "verify-ca", "verify-full"}


def _extract_pg_query(url: str) -> tuple[str, str]:
    """Strip asyncpg-incompatible query params and return (clean_url, sslmode)."""
    parts = urlsplit(url)
    if not parts.query:
        return url, ""
    sslmode = ""
    filtered: list[tuple[str, str]] = []
    for k, v in parse_qsl(parts.query, keep_blank_values=True):
        kl = k.lower()
        if kl == "sslmode":
            sslmode = v.strip().lower()
            continue
        if kl == "channel_binding":
            continue
        filtered.append((k, v))
    cleaned = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(filtered), parts.fragment))
    return cleaned, sslmode


def _normalize_database_url(url: str) -> str:
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql+asyncpg://", 1)
    elif url.startswith("postgresql://") and "+asyncpg" not in url:
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    elif url.startswith("sqlite://") and "+aiosqlite" not in url:
        url = url.replace("sqlite://", "sqlite+aiosqlite://", 1)
    if url.startswith("postgresql+asyncpg://"):
        url, _ = _extract_pg_query(url)
    return url


def _build_engine(url: str) -> AsyncEngine:
    sslmode = ""
    if url.startswith(("postgres://", "postgresql://", "postgresql+asyncpg://")):
        _, sslmode = _extract_pg_query(url)
    normalized = _normalize_database_url(url)
    kwargs: dict[str, Any] = {"future": True}
    if normalized.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    else:
        kwargs["pool_pre_ping"] = True
        if sslmode in {"verify-ca", "verify-full"}:
            ctx = ssl.create_default_context()
            ctx.check_hostname = sslmode == "verify-full"
            kwargs["connect_args"] = {"ssl": ctx}
        elif sslmode in _SSL_REQUIRED_MODES:
            kwargs["connect_args"] = {"ssl": "require"}
    engine = create_async_engine(normalized, **kwargs)
    if normalized.startswith("sqlite"):
        @event.listens_for(engine.sync_engine, "connect")
        def _set_sqlite_pragma(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()
    return engine


settings = get_settings()
engine: AsyncEngine = _build_engine(settings.database_url)
AsyncSessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def get_db() -> AsyncGenerator[AsyncSession, None]:
    async with AsyncSessionLocal() as session:
        yield session


SCHEMA_VERSION = 4


async def init_db() -> None:
    def _create_and_migrate(sync_conn: Any) -> None:
        # Hold one transaction lock for this app's release migration on PostgreSQL.
        if sync_conn.dialect.name == "postgresql":
            sync_conn.execute(text("SELECT pg_advisory_xact_lock(165407321)"))
        sync_conn.execute(text(
            "CREATE TABLE IF NOT EXISTS twiggy_schema_migrations (version INTEGER PRIMARY KEY)"
        ))
        if sync_conn.execute(text(
            "SELECT 1 FROM twiggy_schema_migrations WHERE version = :version"
        ), {"version": SCHEMA_VERSION}).scalar():
            return
        Base.metadata.create_all(sync_conn)
        inspector = inspect(sync_conn)
        user_columns = {column["name"] for column in inspector.get_columns("users")}
        if "token_version" not in user_columns:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN token_version INTEGER NOT NULL DEFAULT 0"))
        if "cart_max_total" not in user_columns:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN cart_max_total FLOAT"))
        if "cart_restrictions" not in user_columns:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN cart_restrictions JSON"))
        if "cart_revision" not in user_columns:
            sync_conn.execute(text("ALTER TABLE users ADD COLUMN cart_revision INTEGER NOT NULL DEFAULT 0"))
        chat_columns = {column["name"] for column in inspector.get_columns("chat_conversations")}
        if "checkout_offer" not in chat_columns:
            sync_conn.execute(text("ALTER TABLE chat_conversations ADD COLUMN checkout_offer JSON"))
        if "safety_preferences" not in chat_columns:
            sync_conn.execute(text("ALTER TABLE chat_conversations ADD COLUMN safety_preferences JSON"))
        if "cart_undo" not in chat_columns:
            sync_conn.execute(text("ALTER TABLE chat_conversations ADD COLUMN cart_undo JSON"))
        if "cart_edit_question" not in chat_columns:
            sync_conn.execute(text("ALTER TABLE chat_conversations ADD COLUMN cart_edit_question JSON"))
        if "open_hours" not in {column["name"] for column in inspector.get_columns("restaurants")}:
            sync_conn.execute(text("ALTER TABLE restaurants ADD COLUMN open_hours VARCHAR(64)"))
        if inspector.has_table("confirmation_tokens"):
            cols = {c["name"] for c in inspector.get_columns("confirmation_tokens")}
            if "checkout_policy" not in cols:
                sync_conn.execute(text("ALTER TABLE confirmation_tokens ADD COLUMN checkout_policy JSON"))
            if "reconfirmation_id" not in cols:
                sync_conn.execute(text("ALTER TABLE confirmation_tokens ADD COLUMN reconfirmation_id VARCHAR(36)"))
            if "delivery_address" not in cols:
                sync_conn.execute(
                    text("ALTER TABLE confirmation_tokens ADD COLUMN delivery_address VARCHAR(500)")
                )
            if "reconfirmation_requested" not in cols:
                sync_conn.execute(
                    text("ALTER TABLE confirmation_tokens ADD COLUMN reconfirmation_requested BOOLEAN NOT NULL DEFAULT FALSE")
                )
        sync_conn.execute(text("INSERT INTO twiggy_schema_migrations(version) VALUES (:version)"),
                          {"version": SCHEMA_VERSION})

    async with engine.begin() as conn:
        await conn.run_sync(_create_and_migrate)


async def verify_database_schema() -> None:
    async with engine.connect() as conn:
        exists = await conn.run_sync(lambda sync_conn: inspect(sync_conn).has_table("twiggy_schema_migrations"))
        if not exists:
            raise RuntimeError("Run python -m app.db.migrate before starting the production server.")
        version = await conn.scalar(text("SELECT max(version) FROM twiggy_schema_migrations"))
        if version != SCHEMA_VERSION:
            raise RuntimeError("The database schema does not match this release.")
