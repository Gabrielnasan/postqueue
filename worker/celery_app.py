"""Celery application configuration for background publishing and token refresh."""

from celery import Celery
from celery.schedules import crontab

from app.config import get_settings
from app.logging import configure_logging

settings = get_settings()
configure_logging(settings.log_level)

celery_app = Celery(
    "postqueue",
    broker=settings.redis_url,
    backend=settings.redis_url,
    include=["worker.publish", "worker.tokens"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "sweep-due-scheduled-posts": {
            "task": "worker.publish.sweep_due_posts",
            "schedule": 60.0,
        },
        "refresh-expiring-instagram-tokens": {
            "task": "worker.tokens.refresh_expiring_tokens",
            "schedule": crontab(hour=3, minute=0),
        },
    },
)
