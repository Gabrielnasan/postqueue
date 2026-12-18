"""Idempotent background Reels publishing worker and due-post sweep."""

import asyncio
import logging
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit
from uuid import UUID

import psycopg
from celery import Task
from psycopg.rows import dict_row

from app.config import Settings, get_settings
from app.logging import redact_secrets
from app.meta import (
    ContainerStatusCode,
    MetaAPIError,
    MetaInstagramClient,
    PublishingQuotaExceededError,
)
from app.security import TokenDecryptionError, decrypt_token
from app.settings_store import resolve_effective_settings_from_conn
from app.storage import (
    InvalidMediaKeyError,
    LocalMediaStorage,
    S3MediaStorage,
    StorageError,
)
from worker.celery_app import celery_app

logger = logging.getLogger(__name__)

DEFAULT_MAX_PUBLISH_RETRIES = 3
BASE_RETRY_BACKOFF_SECONDS = 60

CleanupStatus = Literal["skipped", "deleted", "archived", "failed"]
_NON_PUBLIC_MEDIA_HOSTS: frozenset[str] = frozenset(
    {"localhost", "127.0.0.1", "::1", "0.0.0.0", "api"}
)


@dataclass(frozen=True, slots=True)
class PublishResult:
    """Structured outcome of processing a scheduled Reel publish job."""

    post_id: UUID
    status: Literal["published", "failed", "skipped", "retry_scheduled"]
    published_media_id: str | None = None
    permalink: str | None = None
    container_id: str | None = None
    error: str | None = None
    retry_countdown_seconds: int | None = None
    cleanup_status: CleanupStatus | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the publish result into a JSON-compatible dictionary."""
        return {
            "post_id": str(self.post_id),
            "status": self.status,
            "published_media_id": self.published_media_id,
            "permalink": self.permalink,
            "container_id": self.container_id,
            "error": self.error,
            "retry_countdown_seconds": self.retry_countdown_seconds,
            "cleanup_status": self.cleanup_status,
        }


async def find_due_scheduled_post_ids(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    limit: int = 50,
) -> list[UUID]:
    """Return IDs of due unpublished scheduled posts ordered by scheduled_at."""
    cursor = await conn.execute(
        """
        SELECT id
        FROM scheduled_posts
        WHERE status = 'scheduled'
          AND scheduled_at <= NOW()
          AND published_media_id IS NULL
        ORDER BY scheduled_at ASC
        LIMIT %s
        """,
        (limit,),
    )
    rows = await cursor.fetchall()
    return [row["id"] for row in rows]


async def claim_post_for_publish(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    post_id: UUID,
) -> dict[str, Any] | None:
    """Atomically claim a scheduled unpublished post for processing via SKIP LOCKED."""
    cursor = await conn.execute(
        """
        WITH candidate AS (
            SELECT id
            FROM scheduled_posts
            WHERE id = %s
              AND status = 'scheduled'
              AND published_media_id IS NULL
            FOR UPDATE SKIP LOCKED
        ),
        claimed AS (
            UPDATE scheduled_posts sp
            SET status = 'processing',
                updated_at = NOW()
            FROM candidate
            WHERE sp.id = candidate.id
            RETURNING
                sp.id,
                sp.account_id,
                sp.media_url,
                sp.caption,
                sp.scheduled_at,
                sp.status,
                sp.published_media_id
        )
        SELECT
            c.id,
            c.account_id,
            c.media_url,
            c.caption,
            c.scheduled_at,
            c.status,
            c.published_media_id,
            a.ig_user_id,
            a.auth_mode,
            a.access_token_enc,
            a.token_expires_at
        FROM claimed c
        JOIN accounts a ON a.id = c.account_id
        """,
        (post_id,),
    )
    return await cursor.fetchone()


async def record_publish_attempt(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
    status_code: ContainerStatusCode,
    container_id: str | None = None,
    error: str | None = None,
) -> dict[str, Any]:
    """Insert an execution attempt row into publish_attempts with redacted error text."""
    safe_error = redact_secrets(error) if error is not None else None
    cursor = await conn.execute(
        """
        INSERT INTO publish_attempts (
            post_id,
            container_id,
            status_code,
            error
        )
        VALUES (%s, %s, %s, %s)
        RETURNING
            id,
            post_id,
            container_id,
            status_code,
            error,
            tried_at
        """,
        (post_id, container_id, status_code, safe_error),
    )
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("Failed to record publish attempt")
    return row


async def mark_post_published(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
    published_media_id: str,
    permalink: str | None,
) -> bool:
    """Persist published state and permalink idempotently for an unpublished post."""
    cursor = await conn.execute(
        """
        UPDATE scheduled_posts
        SET status = 'published',
            published_media_id = %s,
            permalink = %s,
            updated_at = NOW()
        WHERE id = %s
          AND published_media_id IS NULL
        """,
        (published_media_id, permalink, post_id),
    )
    return cursor.rowcount > 0


async def mark_post_failed(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
) -> bool:
    """Mark an unpublished post as failed after terminal error or retry exhaustion."""
    cursor = await conn.execute(
        """
        UPDATE scheduled_posts
        SET status = 'failed',
            updated_at = NOW()
        WHERE id = %s
          AND published_media_id IS NULL
        """,
        (post_id,),
    )
    return cursor.rowcount > 0


async def requeue_post_for_retry(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
    backoff_seconds: int,
) -> bool:
    """Return a claimed unpublished post to scheduled state with exponential backoff."""
    cursor = await conn.execute(
        """
        UPDATE scheduled_posts
        SET status = 'scheduled',
            scheduled_at = NOW() + make_interval(secs => %s),
            updated_at = NOW()
        WHERE id = %s
          AND published_media_id IS NULL
        """,
        (backoff_seconds, post_id),
    )
    return cursor.rowcount > 0


def _compute_backoff_seconds(retry_attempt: int) -> int:
    return BASE_RETRY_BACKOFF_SECONDS * (2 ** max(0, retry_attempt))


def _is_retryable_meta_error(exc: MetaAPIError) -> bool:
    if isinstance(exc, PublishingQuotaExceededError):
        return True
    if exc.status_code is None:
        return True
    if exc.status_code == 429 or exc.status_code >= 500:
        return True
    if exc.error_code == 9:
        return True
    return False


async def _finalize_failure(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
    status_code: ContainerStatusCode,
    container_id: str | None,
    error: str,
    retryable: bool,
    retry_attempt: int,
    max_retries: int,
) -> PublishResult:
    safe_error = redact_secrets(error)
    if retryable and retry_attempt < max_retries:
        countdown = _compute_backoff_seconds(retry_attempt)
        async with conn.transaction():
            await record_publish_attempt(
                conn,
                post_id=post_id,
                status_code=status_code,
                container_id=container_id,
                error=safe_error,
            )
            await requeue_post_for_retry(
                conn,
                post_id=post_id,
                backoff_seconds=countdown,
            )
        logger.warning(
            "Scheduled retry for post id=%s status_code=%s countdown=%ss",
            post_id,
            status_code,
            countdown,
        )
        return PublishResult(
            post_id=post_id,
            status="retry_scheduled",
            container_id=container_id,
            error=safe_error,
            retry_countdown_seconds=countdown,
        )

    async with conn.transaction():
        await record_publish_attempt(
            conn,
            post_id=post_id,
            status_code=status_code,
            container_id=container_id,
            error=safe_error,
        )
        await mark_post_failed(conn, post_id=post_id)

    logger.warning(
        "Failed publishing post id=%s status_code=%s",
        post_id,
        status_code,
    )
    return PublishResult(
        post_id=post_id,
        status="failed",
        container_id=container_id,
        error=safe_error,
    )


async def _poll_until_finished(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    client: MetaInstagramClient,
    post_id: UUID,
    container_id: str,
    access_token: str,
    settings: Settings,
    retry_attempt: int,
    max_retries: int,
    sleep_fn: Callable[[float], Awaitable[None]],
) -> PublishResult | None:
    max_polls = max(1, settings.publish_max_poll_attempts)
    for attempt in range(1, max_polls + 1):
        container_status = await client.get_container_status(container_id, access_token)
        code = container_status.status_code

        if code == "FINISHED":
            async with conn.transaction():
                await record_publish_attempt(
                    conn,
                    post_id=post_id,
                    container_id=container_id,
                    status_code="FINISHED",
                    error=None,
                )
            return None

        if code == "PUBLISHED":
            return await _finalize_failure(
                conn,
                post_id=post_id,
                status_code="ERROR",
                container_id=container_id,
                error="Container unexpectedly reported PUBLISHED before media_publish",
                retryable=False,
                retry_attempt=retry_attempt,
                max_retries=max_retries,
            )

        if code == "ERROR":
            return await _finalize_failure(
                conn,
                post_id=post_id,
                status_code="ERROR",
                container_id=container_id,
                error=container_status.error_message or "Meta container processing failed",
                retryable=True,
                retry_attempt=retry_attempt,
                max_retries=max_retries,
            )

        if code == "EXPIRED":
            return await _finalize_failure(
                conn,
                post_id=post_id,
                status_code="EXPIRED",
                container_id=container_id,
                error=container_status.error_message
                or "Meta media container expired before publishing",
                retryable=True,
                retry_attempt=retry_attempt,
                max_retries=max_retries,
            )

        if attempt < max_polls:
            await sleep_fn(settings.publish_poll_interval_seconds)

    return await _finalize_failure(
        conn,
        post_id=post_id,
        status_code="ERROR",
        container_id=container_id,
        error="Timed out waiting for Meta media container to finish processing",
        retryable=True,
        retry_attempt=retry_attempt,
        max_retries=max_retries,
    )


def _is_non_public_media_url(media_url: str) -> bool:
    host = (urlsplit(media_url.strip()).hostname or "").lower()
    if not host:
        return True
    return host in _NON_PUBLIC_MEDIA_HOSTS or host.endswith((".local", ".localhost"))


def _resolve_local_media_file(
    media_url: str,
    settings: Settings,
    media_storage: S3MediaStorage | LocalMediaStorage | None,
) -> Path | None:
    local_dir = settings.local_media_dir.strip()
    if not local_dir:
        return None
    local_storage = (
        media_storage
        if isinstance(media_storage, LocalMediaStorage)
        else LocalMediaStorage(
            root_dir=local_dir,
            public_base_url=(
                settings.local_media_public_base_url or "http://localhost:8000/media/files"
            ),
        )
    )
    key = local_storage.extract_key_from_url(media_url)
    if key is None and _is_non_public_media_url(media_url):
        parsed_path = urlsplit(media_url.strip()).path
        marker = "/media/files/"
        if marker in parsed_path:
            raw_key = unquote(parsed_path.split(marker, 1)[1]).lstrip("/")
            if raw_key:
                key = raw_key
    if key is None:
        return None
    try:
        resolved = local_storage.resolve_safe_path(key)
    except InvalidMediaKeyError:
        return None
    return resolved if resolved.is_file() else None


async def _publish_claimed_post(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    claimed: dict[str, Any],
    settings: Settings,
    client: MetaInstagramClient,
    retry_attempt: int,
    max_retries: int,
    sleep_fn: Callable[[float], Awaitable[None]],
    media_storage: S3MediaStorage | LocalMediaStorage | None = None,
) -> PublishResult:
    post_id: UUID = claimed["id"]
    token_expires_at: datetime = claimed["token_expires_at"]
    if token_expires_at <= datetime.now(UTC):
        return await _finalize_failure(
            conn,
            post_id=post_id,
            status_code="ERROR",
            container_id=None,
            error="Instagram access token has expired; reconnect account",
            retryable=False,
            retry_attempt=retry_attempt,
            max_retries=max_retries,
        )

    encryption_key = settings.token_encryption_key.get_secret_value().strip()
    try:
        access_token = decrypt_token(claimed["access_token_enc"], encryption_key)
    except TokenDecryptionError:
        return await _finalize_failure(
            conn,
            post_id=post_id,
            status_code="ERROR",
            container_id=None,
            error="Failed to decrypt account access token",
            retryable=False,
            retry_attempt=retry_attempt,
            max_retries=max_retries,
        )

    ig_user_id: str = claimed["ig_user_id"]
    container_id: str | None = None

    try:
        limit = await client.get_content_publishing_limit(ig_user_id, access_token)
        if not limit.has_quota:
            raise PublishingQuotaExceededError(
                f"Publishing quota exceeded ({limit.quota_usage}/{limit.quota_total})",
                quota_usage=limit.quota_usage,
                quota_total=limit.quota_total,
            )

        if _is_non_public_media_url(claimed["media_url"]):
            if client.auth_mode != "unified_login":
                return await _finalize_failure(
                    conn,
                    post_id=post_id,
                    status_code="ERROR",
                    container_id=None,
                    error=(
                        "URL local (localhost) não é acessível pela Meta no Instagram Login "
                        "legado. Use Login Unificado (upload direto) ou configure Cloudflare R2."
                    ),
                    retryable=False,
                    retry_attempt=retry_attempt,
                    max_retries=max_retries,
                )
            local_file = _resolve_local_media_file(claimed["media_url"], settings, media_storage)
            if local_file is None:
                return await _finalize_failure(
                    conn,
                    post_id=post_id,
                    status_code="ERROR",
                    container_id=None,
                    error=(
                        "Arquivo de vídeo local não encontrado para envio direto à Meta; "
                        "reenvie o vídeo ou configure Cloudflare R2."
                    ),
                    retryable=False,
                    retry_attempt=retry_attempt,
                    max_retries=max_retries,
                )
            container_id = await client.create_and_upload_resumable_reel(
                ig_user_id,
                access_token,
                file_path=local_file,
                caption=claimed["caption"],
            )
        else:
            container_id = await client.create_reel_container(
                ig_user_id,
                access_token,
                video_url=claimed["media_url"],
                caption=claimed["caption"],
            )
        async with conn.transaction():
            await record_publish_attempt(
                conn,
                post_id=post_id,
                container_id=container_id,
                status_code="IN_PROGRESS",
                error=None,
            )

        poll_failure = await _poll_until_finished(
            conn,
            client=client,
            post_id=post_id,
            container_id=container_id,
            access_token=access_token,
            settings=settings,
            retry_attempt=retry_attempt,
            max_retries=max_retries,
            sleep_fn=sleep_fn,
        )
        if poll_failure is not None:
            return poll_failure

        published_media_id = await client.publish_container(
            ig_user_id,
            access_token,
            creation_id=container_id,
        )
    except MetaAPIError as exc:
        return await _finalize_failure(
            conn,
            post_id=post_id,
            status_code="ERROR",
            container_id=container_id,
            error=str(exc),
            retryable=_is_retryable_meta_error(exc),
            retry_attempt=retry_attempt,
            max_retries=max_retries,
        )

    try:
        permalink = await client.get_media_permalink(published_media_id, access_token)
    except MetaAPIError as exc:
        permalink = None
        logger.warning(
            "Published Reel post id=%s media_id=%s but permalink lookup failed (%s)",
            post_id,
            published_media_id,
            exc.status_code,
        )

    async with conn.transaction():
        await mark_post_published(
            conn,
            post_id=post_id,
            published_media_id=published_media_id,
            permalink=permalink,
        )
        await record_publish_attempt(
            conn,
            post_id=post_id,
            container_id=container_id,
            status_code="PUBLISHED",
            error=None,
        )

    logger.info("Published Reel post id=%s media_id=%s", post_id, published_media_id)
    cleanup_status = await cleanup_published_media_async(
        conn,
        post_id=post_id,
        media_url=claimed["media_url"],
        settings=settings,
        storage=media_storage,
    )
    return PublishResult(
        post_id=post_id,
        status="published",
        published_media_id=published_media_id,
        permalink=permalink,
        container_id=container_id,
        cleanup_status=cleanup_status,
    )


async def has_other_pending_posts_for_media_url(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    media_url: str,
    exclude_post_id: UUID,
) -> bool:
    """Return True if another scheduled or processing post still references media_url."""
    cursor = await conn.execute(
        """
        SELECT 1 AS in_use
        FROM scheduled_posts
        WHERE media_url = %s
          AND id <> %s
          AND status IN ('scheduled', 'processing')
        LIMIT 1
        """,
        (media_url, exclude_post_id),
    )
    return await cursor.fetchone() is not None


def _build_cleanup_storage(settings: Settings) -> S3MediaStorage | LocalMediaStorage | None:
    if settings.storage_backend == "local":
        local_dir = settings.local_media_dir.strip()
        public_base = settings.local_media_public_base_url.strip()
        if not local_dir or not public_base:
            return None
        return LocalMediaStorage(root_dir=local_dir, public_base_url=public_base)

    bucket = settings.s3_bucket.strip()
    public_base = settings.s3_public_base_url.strip()
    access_key = settings.s3_access_key_id.strip()
    secret_key = settings.s3_secret_access_key.get_secret_value().strip()
    if not bucket or not public_base or not access_key or not secret_key:
        return None
    return S3MediaStorage(
        endpoint_url=settings.s3_endpoint_url,
        public_base_url=public_base,
        bucket=bucket,
        region=settings.s3_region,
        access_key_id=access_key,
        secret_access_key=secret_key,
    )


async def cleanup_published_media_async(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    post_id: UUID,
    media_url: str,
    settings: Settings,
    storage: S3MediaStorage | LocalMediaStorage | None = None,
) -> CleanupStatus:
    """Apply configured post-publish cleanup (delete or archive) safely."""
    policy = settings.media_cleanup_policy
    if policy == "none":
        return "skipped"

    if await has_other_pending_posts_for_media_url(
        conn,
        media_url=media_url,
        exclude_post_id=post_id,
    ):
        logger.info(
            "Skipping media cleanup for post id=%s (media still referenced by pending posts)",
            post_id,
        )
        return "skipped"

    active_storage = storage or _build_cleanup_storage(settings)
    if active_storage is None:
        logger.warning(
            "Skipping media cleanup for post id=%s (storage backend is not configured)",
            post_id,
        )
        return "skipped"

    object_key = active_storage.extract_key_from_url(media_url)
    if object_key is None:
        return "skipped"

    try:
        if policy == "delete":
            if isinstance(active_storage, LocalMediaStorage):
                removed = await active_storage.delete_file(object_key)
            else:
                removed = await active_storage.delete_object(object_key)
            outcome: CleanupStatus = "deleted" if removed else "skipped"
        else:
            if isinstance(active_storage, LocalMediaStorage):
                archived_key = await active_storage.archive_file(object_key)
            else:
                archived_key = await active_storage.archive_object(object_key)
            outcome = "archived" if archived_key is not None else "skipped"
    except (StorageError, InvalidMediaKeyError, OSError) as exc:
        logger.warning(
            "Post-publish media cleanup failed for post id=%s (%s)",
            post_id,
            type(exc).__name__,
        )
        return "failed"

    if outcome in {"deleted", "archived"}:
        logger.info(
            "Post-publish media cleanup completed for post id=%s status=%s",
            post_id,
            outcome,
        )
    return outcome


async def publish_post_async(
    *,
    post_id: UUID,
    settings: Settings,
    meta_client: MetaInstagramClient | None = None,
    conn: psycopg.AsyncConnection[dict[str, Any]] | None = None,
    retry_attempt: int = 0,
    max_retries: int = DEFAULT_MAX_PUBLISH_RETRIES,
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
    media_storage: S3MediaStorage | LocalMediaStorage | None = None,
) -> PublishResult:
    """Claim and publish a single scheduled Reel post idempotently."""
    async def _run_with_conn(active_conn: psycopg.AsyncConnection[dict[str, Any]]) -> PublishResult:
        effective_settings, _ = await resolve_effective_settings_from_conn(active_conn, settings)
        async with active_conn.transaction():
            claimed = await claim_post_for_publish(active_conn, post_id)
        if claimed is None:
            logger.info(
                "Skipping post id=%s (not scheduled or already published/processing)",
                post_id,
            )
            return PublishResult(post_id=post_id, status="skipped")

        raw_mode = claimed.get("auth_mode")
        account_auth_mode: Literal["unified_login", "instagram_login"] = (
            "unified_login" if raw_mode == "unified_login" else "instagram_login"
        )
        effective_client = meta_client or MetaInstagramClient(
            app_id=effective_settings.meta_app_id,
            app_secret=effective_settings.meta_app_secret.get_secret_value(),
            redirect_uri=effective_settings.meta_redirect_uri,
            api_version=effective_settings.meta_api_version,
            auth_mode=account_auth_mode,
            config_id=effective_settings.meta_config_id,
        )

        return await _publish_claimed_post(
            active_conn,
            claimed=claimed,
            settings=effective_settings,
            client=effective_client,
            retry_attempt=retry_attempt,
            max_retries=max_retries,
            sleep_fn=sleep_fn,
            media_storage=media_storage,
        )

    if conn is not None:
        return await _run_with_conn(conn)

    async with await psycopg.AsyncConnection.connect(
        settings.database_url,
        autocommit=True,
        row_factory=dict_row,
    ) as managed_conn:
        return await _run_with_conn(managed_conn)


async def sweep_due_posts_async(
    *,
    settings: Settings,
    dispatch: Callable[[UUID], None],
    conn: psycopg.AsyncConnection[dict[str, Any]] | None = None,
    limit: int = 50,
) -> dict[str, int]:
    """Find due unpublished scheduled posts and enqueue them for publishing."""
    if conn is not None:
        due_ids = await find_due_scheduled_post_ids(conn, limit=limit)
    else:
        async with await psycopg.AsyncConnection.connect(
            settings.database_url,
            autocommit=True,
            row_factory=dict_row,
        ) as managed_conn:
            due_ids = await find_due_scheduled_post_ids(managed_conn, limit=limit)

    for post_id in due_ids:
        dispatch(post_id)

    if due_ids:
        logger.info("Dispatched %d due scheduled post(s)", len(due_ids))
    return {"dispatched": len(due_ids)}


def _run_async(coro: Awaitable[Any]) -> Any:
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.SelectorEventLoop)
    return asyncio.run(coro)


@celery_app.task(
    bind=True,
    name="worker.publish.publish_post",
    max_retries=DEFAULT_MAX_PUBLISH_RETRIES,
)
def publish_post(self: Task, post_id: str) -> dict[str, Any]:
    """Celery task executing idempotent Reel publication for a scheduled post."""
    parsed_id = UUID(post_id)
    settings = get_settings()
    result: PublishResult = _run_async(
        publish_post_async(
            post_id=parsed_id,
            settings=settings,
            retry_attempt=int(self.request.retries or 0),
            max_retries=int(self.max_retries or DEFAULT_MAX_PUBLISH_RETRIES),
        )
    )
    if result.status == "retry_scheduled":
        countdown = result.retry_countdown_seconds or BASE_RETRY_BACKOFF_SECONDS
        raise self.retry(countdown=countdown)
    return result.to_dict()


@celery_app.task(name="worker.publish.sweep_due_posts")
def sweep_due_posts() -> dict[str, int]:
    """Periodic Celery Beat task sweeping due scheduled Reel posts."""
    settings = get_settings()
    return _run_async(
        sweep_due_posts_async(
            settings=settings,
            dispatch=lambda pid: publish_post.delay(str(pid)),
        )
    )
