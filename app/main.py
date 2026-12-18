"""FastAPI application factory and core health endpoint."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from app.auth import router as auth_router
from app.batch import router as batch_router
from app.config import Settings, get_settings
from app.db import apply_migrations_async, check_db_health, create_pool
from app.integrations import router as integrations_router
from app.logging import configure_logging
from app.media import router as media_router
from app.posts import router as posts_router
from app.web import STATIC_DIR
from app.web import router as web_router


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings.log_level)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI) -> AsyncIterator[None]:
        app_instance.state.settings = resolved_settings
        if resolved_settings.auto_migrate:
            await apply_migrations_async(resolved_settings.database_url)

        pool = create_pool(resolved_settings.database_url)
        await pool.open()
        app_instance.state.db_pool = pool
        try:
            yield
        finally:
            await pool.close()

    application = FastAPI(
        title="Postqueue",
        version="0.1.0",
        description="Open-source Instagram Reels scheduler using the official Meta API.",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.include_router(auth_router)
    application.include_router(integrations_router)
    application.include_router(media_router)
    application.include_router(batch_router)
    application.include_router(posts_router)
    application.include_router(web_router)
    application.mount("/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="static")

    @application.get("/health", tags=["system"])
    async def health_check(request: Request) -> JSONResponse:
        """Report API and PostgreSQL connectivity status."""
        pool = getattr(request.app.state, "db_pool", None)
        if pool is None:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "degraded", "database": "error"},
            )

        is_healthy = await check_db_health(pool)
        if not is_healthy:
            return JSONResponse(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                content={"status": "degraded", "database": "error"},
            )

        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={"status": "ok", "database": "ok"},
        )

    return application


app = create_app()
