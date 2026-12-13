"""PostgreSQL connection pool and pure SQL migration runner via psycopg."""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import psycopg
from fastapi import Request
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import get_settings
from app.logging import configure_logging

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
MIGRATION_LOCK_ID = 742901


def create_pool(database_url: str) -> AsyncConnectionPool:
    """Create an unopened async psycopg connection pool returning dict rows."""
    return AsyncConnectionPool(
        conninfo=database_url,
        min_size=1,
        max_size=10,
        open=False,
        kwargs={"row_factory": dict_row},
    )


async def check_db_health(pool: AsyncConnectionPool) -> bool:
    """Execute a lightweight query to verify database connectivity."""
    try:
        async with pool.connection() as conn:
            await conn.execute("SELECT 1")
        return True
    except Exception as exc:
        logger.warning("Database health check failed (%s)", type(exc).__name__)
        return False


async def apply_migrations_async(
    database_url: str,
    migrations_dir: Path = MIGRATIONS_DIR,
) -> list[str]:
    """Apply pending pure SQL migrations idempotently under a PostgreSQL advisory lock."""
    if not migrations_dir.exists():
        logger.warning("Migrations directory does not exist: %s", migrations_dir)
        return []

    sql_files = sorted(migrations_dir.glob("*.sql"))
    if not sql_files:
        return []

    applied_now: list[str] = []
    async with await psycopg.AsyncConnection.connect(
        database_url,
        autocommit=True,
        row_factory=dict_row,
    ) as conn:
        await conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_ID,))
        try:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    version TEXT PRIMARY KEY,
                    applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cursor = await conn.execute("SELECT version FROM schema_migrations")
            rows = await cursor.fetchall()
            already_applied = {row["version"] for row in rows}

            for sql_file in sql_files:
                if sql_file.name in already_applied:
                    continue

                sql_content = sql_file.read_text(encoding="utf-8").strip()
                async with conn.transaction():
                    if sql_content:
                        await conn.execute(sql_content)
                    await conn.execute(
                        "INSERT INTO schema_migrations (version) VALUES (%s)",
                        (sql_file.name,),
                    )
                applied_now.append(sql_file.name)
                logger.info("Applied database migration: %s", sql_file.name)
        finally:
            await conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_ID,))

    return applied_now


async def get_db_conn(
    request: Request,
) -> AsyncIterator[psycopg.AsyncConnection[dict[str, Any]]]:
    """FastAPI dependency yielding an async PostgreSQL connection from the app pool."""
    pool: AsyncConnectionPool = request.app.state.db_pool
    async with pool.connection() as conn:
        yield conn


def _run_cli() -> None:
    if len(sys.argv) < 2 or sys.argv[1] != "migrate":
        print("Usage: python -m app.db migrate", file=sys.stderr)
        raise SystemExit(2)

    settings = get_settings()
    configure_logging(settings.log_level)

    if sys.platform == "win32":
        applied = asyncio.run(
            apply_migrations_async(settings.database_url),
            loop_factory=asyncio.SelectorEventLoop,
        )
    else:
        applied = asyncio.run(apply_migrations_async(settings.database_url))

    if applied:
        logger.info("Migrations applied: %s", ", ".join(applied))
    else:
        logger.info("Database schema is already up to date")


if __name__ == "__main__":
    _run_cli()
