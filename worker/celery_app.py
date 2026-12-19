"""Celery application configuration for background publishing and token refresh."""

import logging

from celery import Celery
from celery.schedules import crontab
from celery.signals import after_setup_logger, after_setup_task_logger

from app.config import get_settings
from app.logging import SecretRedactingFilter, configure_logging

settings = get_settings()
configure_logging(settings.log_level)


def attach_secret_redaction_to_logger(target_logger: logging.Logger | None = None) -> None:
    """Attach SecretRedactingFilter to Celery and root loggers and quiet httpx URL logs."""
    loggers = [logging.getLogger(), logging.getLogger("celery")]
    if target_logger is not None:
        loggers.append(target_logger)

    for log_obj in loggers:
        for handler in log_obj.handlers:
            if not any(isinstance(flt, SecretRedactingFilter) for flt in handler.filters):
                handler.addFilter(SecretRedactingFilter())

    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)


@after_setup_logger.connect
def _on_celery_setup_logger(logger: logging.Logger, **_kwargs: object) -> None:
    attach_secret_redaction_to_logger(logger)


@after_setup_task_logger.connect
def _on_celery_setup_task_logger(logger: logging.Logger, **_kwargs: object) -> None:
    attach_secret_redaction_to_logger(logger)


attach_secret_redaction_to_logger()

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
