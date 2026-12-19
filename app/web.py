"""Web UI routes and non-blocking system status endpoint."""

import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import redis.asyncio as redis_async
from fastapi import APIRouter, Depends, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import Settings
from app.db import check_db_health
from app.settings_store import is_configured_value, resolve_effective_settings_from_pool

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"
APP_VERSION = "0.1.0"

ServiceState = Literal["operational", "degraded", "down"]

router = APIRouter(tags=["web"])


class ServiceHealthItem(BaseModel):
    """Health summary for an individual Postqueue runtime component."""

    id: str
    name: str
    technology: str
    status: ServiceState
    detail: str


class QueueCounts(BaseModel):
    """Aggregate counts of scheduled posts by status."""

    scheduled: int = 0
    processing: int = 0
    published: int = 0
    failed: int = 0
    cancelled: int = 0
    total: int = 0


class SystemStatusResponse(BaseModel):
    """Read-only system health and safe runtime configuration summary."""

    version: str = APP_VERSION
    app_env: str
    storage_backend: Literal["s3", "local"]
    media_cleanup_policy: Literal["none", "delete", "archive"]
    max_upload_mb: int
    meta_api_version: str
    checked_at: datetime
    overall_status: Literal["operational", "degraded"]
    services: list[ServiceHealthItem]
    queue_counts: QueueCounts
    accounts_count: int


def _get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


async def check_redis_health(redis_url: str) -> bool:
    """Ping Redis briefly to verify worker broker availability."""
    client: redis_async.Redis | None = None
    try:
        client = redis_async.from_url(
            redis_url,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )
        return bool(await client.ping())
    except Exception as exc:
        logger.warning("Redis health check failed (%s)", type(exc).__name__)
        return False
    finally:
        if client is not None:
            try:
                await client.aclose()
            except Exception:
                pass


@asynccontextmanager
async def _borrow_connection(pool: Any):
    try:
        ctx = pool.connection(timeout=1.5)
    except TypeError:
        ctx = pool.connection()
    async with ctx as conn:
        yield conn


async def fetch_database_snapshot(pool: Any) -> tuple[bool, QueueCounts, int]:
    """Check PostgreSQL health and fetch non-sensitive queue and account counts."""
    if pool is None:
        return False, QueueCounts(), 0

    if not hasattr(pool, "connection"):
        is_ok = await check_db_health(pool)
        return is_ok, QueueCounts(), 0

    try:
        async with _borrow_connection(pool) as conn:
            post_cursor = await conn.execute(
                """
                SELECT status, COUNT(*)::int AS count
                FROM scheduled_posts
                GROUP BY status
                """
            )
            post_rows = await post_cursor.fetchall()

            account_cursor = await conn.execute(
                "SELECT COUNT(*)::int AS count FROM accounts"
            )
            account_row = await account_cursor.fetchone()
    except Exception as exc:
        logger.warning("Database snapshot query failed (%s)", type(exc).__name__)
        return False, QueueCounts(), 0

    counts_map: dict[str, int] = {
        "scheduled": 0,
        "processing": 0,
        "published": 0,
        "failed": 0,
        "cancelled": 0,
    }
    total = 0
    for row in post_rows:
        status_name = str(row["status"])
        count_val = int(row["count"])
        total += count_val
        if status_name in counts_map:
            counts_map[status_name] = count_val

    queue_counts = QueueCounts(
        scheduled=counts_map["scheduled"],
        processing=counts_map["processing"],
        published=counts_map["published"],
        failed=counts_map["failed"],
        cancelled=counts_map["cancelled"],
        total=total,
    )
    accounts_count = int(account_row["count"]) if account_row else 0
    return True, queue_counts, accounts_count


@router.get("/", include_in_schema=False)
async def serve_web_ui() -> FileResponse:
    """Serve the Postqueue single-page web interface."""
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Cache-Control": "no-cache"},
    )


@router.get("/system/status", response_model=SystemStatusResponse)
async def get_system_status(
    request: Request,
    settings: Annotated[Settings, Depends(_get_app_settings)],
) -> SystemStatusResponse:
    """Return service health, safe runtime config, and live queue counts."""
    pool = getattr(request.app.state, "db_pool", None)
    effective_settings, _ = await resolve_effective_settings_from_pool(pool, settings)
    db_ok, queue_counts, accounts_count = await fetch_database_snapshot(pool)
    redis_ok = await check_redis_health(effective_settings.redis_url)

    needs_config_id = effective_settings.meta_auth_mode == "unified_login"
    meta_configured = bool(
        is_configured_value(effective_settings.meta_app_id)
        and is_configured_value(effective_settings.meta_app_secret.get_secret_value())
        and is_configured_value(effective_settings.token_encryption_key.get_secret_value())
        and (is_configured_value(effective_settings.meta_config_id) if needs_config_id else True)
    )
    meta_ready = meta_configured or accounts_count > 0
    meta_detail = (
        "Respondendo"
        if meta_configured
        else ("Conta conectada (token)" if accounts_count > 0 else "Credenciais pendentes")
    )

    services = [
        ServiceHealthItem(
            id="api",
            name="API do Postqueue",
            technology="FastAPI",
            status="operational",
            detail="Respondendo",
        ),
        ServiceHealthItem(
            id="worker",
            name="Worker de publicação",
            technology="Celery",
            status="operational" if redis_ok else "down",
            detail="Respondendo" if redis_ok else "Redis indisponível",
        ),
        ServiceHealthItem(
            id="database",
            name="Banco de dados",
            technology="PostgreSQL",
            status="operational" if db_ok else "down",
            detail="Respondendo" if db_ok else "Indisponível",
        ),
        ServiceHealthItem(
            id="meta",
            name="Integração com a Meta",
            technology="Graph API",
            status="operational" if meta_ready else "degraded",
            detail=meta_detail,
        ),
    ]

    overall_status: Literal["operational", "degraded"] = (
        "operational"
        if all(service.status == "operational" for service in services)
        else "degraded"
    )

    return SystemStatusResponse(
        version=APP_VERSION,
        app_env=effective_settings.app_env,
        storage_backend=effective_settings.storage_backend,
        media_cleanup_policy=effective_settings.media_cleanup_policy,
        max_upload_mb=effective_settings.max_upload_mb,
        meta_api_version=effective_settings.meta_api_version,
        checked_at=datetime.now(UTC),
        overall_status=overall_status,
        services=services,
        queue_counts=queue_counts,
        accounts_count=accounts_count,
    )
