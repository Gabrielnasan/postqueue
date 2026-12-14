"""Reel scheduling, listing, cancellation, and immediate publish API."""

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field, field_validator

from app.config import Settings
from app.db import get_db_conn
from worker.celery_app import celery_app

logger = logging.getLogger(__name__)

MAX_CAPTION_LENGTH = 2200
PUBLISH_POST_TASK_NAME = "worker.publish.publish_post"

PostStatus = Literal["scheduled", "processing", "published", "failed", "cancelled"]
AttemptStatusCode = Literal["IN_PROGRESS", "FINISHED", "ERROR", "EXPIRED", "PUBLISHED"]

UNSUPPORTED_MEDIA_HOSTS: frozenset[str] = frozenset(
    {
        "drive.google.com",
        "docs.google.com",
        "dropbox.com",
        "www.dropbox.com",
        "wetransfer.com",
        "we.tl",
    }
)

PublishDispatcher = Callable[[UUID], None]

router = APIRouter(prefix="/posts", tags=["posts"])


def validate_media_url(value: str, *, require_https: bool = False) -> str:
    """Validate that a media URL is a direct public HTTP(S) URL supported by Meta."""
    cleaned = value.strip()
    if not cleaned or any(ch.isspace() for ch in cleaned):
        raise ValueError("media_url must be a valid non-empty URL without whitespace")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    allowed_schemes = {"https"} if require_https else {"http", "https"}
    if scheme not in allowed_schemes:
        if require_https:
            raise ValueError("media_url must use https in production")
        raise ValueError("media_url must use http or https")

    hostname = (parsed.hostname or "").lower()
    if not hostname or not parsed.netloc:
        raise ValueError("media_url must include a valid host")

    if (
        hostname in UNSUPPORTED_MEDIA_HOSTS
        or hostname.endswith(".dropbox.com")
        or hostname.endswith(".wetransfer.com")
    ):
        raise ValueError(
            "Media URL must be a direct public URL "
            "(Google Drive, Dropbox, and WeTransfer links are not supported by Meta)"
        )

    return cleaned


class CreatePostRequest(BaseModel):
    """Payload to schedule a new Instagram Reel post."""

    account_id: UUID
    media_url: str
    caption: str = ""
    scheduled_at: datetime

    @field_validator("media_url")
    @classmethod
    def _validate_media_url(cls, value: str) -> str:
        return validate_media_url(value)

    @field_validator("caption")
    @classmethod
    def _validate_caption(cls, value: str) -> str:
        if len(value) > MAX_CAPTION_LENGTH:
            raise ValueError(f"Caption must be at most {MAX_CAPTION_LENGTH} characters")
        return value

    @field_validator("scheduled_at")
    @classmethod
    def _validate_scheduled_at(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("scheduled_at must include a timezone offset (e.g. UTC)")
        if value.astimezone(UTC) <= datetime.now(UTC):
            raise ValueError("scheduled_at must be in the future")
        return value


class PublishAttemptResponse(BaseModel):
    """Execution attempt record for publishing a scheduled Reel."""

    id: UUID
    post_id: UUID
    container_id: str | None
    status_code: AttemptStatusCode
    error: str | None
    tried_at: datetime


class PostSummaryResponse(BaseModel):
    """Scheduled post representation including the latest publish attempt status/error."""

    id: UUID
    account_id: UUID
    media_url: str
    caption: str
    scheduled_at: datetime
    status: PostStatus
    published_media_id: str | None
    permalink: str | None
    created_at: datetime
    updated_at: datetime
    latest_attempt_status_code: AttemptStatusCode | None = None
    latest_attempt_error: str | None = None
    latest_attempt_at: datetime | None = None


class PostDetailResponse(PostSummaryResponse):
    """Detailed scheduled post representation with full publish attempt history."""

    attempts: list[PublishAttemptResponse] = Field(default_factory=list)


class PublishNowResponse(BaseModel):
    """Response returned when queuing a post for immediate publishing."""

    post: PostSummaryResponse
    enqueued: bool


async def account_exists(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    account_id: UUID,
) -> bool:
    """Return True if an Instagram account with the given ID exists."""
    cursor = await conn.execute(
        "SELECT 1 AS ok FROM accounts WHERE id = %s",
        (account_id,),
    )
    return await cursor.fetchone() is not None


async def create_scheduled_post(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    account_id: UUID,
    media_url: str,
    caption: str,
    scheduled_at: datetime,
) -> dict[str, Any]:
    """Insert a new scheduled Reel post and return the created row."""
    cursor = await conn.execute(
        """
        INSERT INTO scheduled_posts (
            account_id,
            media_url,
            caption,
            scheduled_at,
            status
        )
        VALUES (%s, %s, %s, %s, 'scheduled')
        RETURNING
            id,
            account_id,
            media_url,
            caption,
            scheduled_at,
            status,
            published_media_id,
            permalink,
            created_at,
            updated_at
        """,
        (account_id, media_url, caption, scheduled_at),
    )
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("Failed to persist scheduled post")
    return row


async def list_scheduled_posts(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    status_filter: PostStatus | None = None,
    account_id: UUID | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """List scheduled posts with optional filters and their latest publish attempt."""
    cursor = await conn.execute(
        """
        SELECT
            p.id,
            p.account_id,
            p.media_url,
            p.caption,
            p.scheduled_at,
            p.status,
            p.published_media_id,
            p.permalink,
            p.created_at,
            p.updated_at,
            la.status_code AS latest_attempt_status_code,
            la.error AS latest_attempt_error,
            la.tried_at AS latest_attempt_at
        FROM scheduled_posts p
        LEFT JOIN LATERAL (
            SELECT status_code, error, tried_at
            FROM publish_attempts
            WHERE post_id = p.id
            ORDER BY tried_at DESC
            LIMIT 1
        ) la ON TRUE
        WHERE (%s::text IS NULL OR p.status = %s)
          AND (%s::uuid IS NULL OR p.account_id = %s)
        ORDER BY p.scheduled_at ASC, p.created_at DESC
        LIMIT %s OFFSET %s
        """,
        (status_filter, status_filter, account_id, account_id, limit, offset),
    )
    return await cursor.fetchall()


async def get_scheduled_post(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    post_id: UUID,
) -> dict[str, Any] | None:
    """Fetch a single scheduled post by ID."""
    cursor = await conn.execute(
        """
        SELECT
            id,
            account_id,
            media_url,
            caption,
            scheduled_at,
            status,
            published_media_id,
            permalink,
            created_at,
            updated_at
        FROM scheduled_posts
        WHERE id = %s
        """,
        (post_id,),
    )
    return await cursor.fetchone()


async def list_publish_attempts(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    post_id: UUID,
) -> list[dict[str, Any]]:
    """Return publish attempts for a post ordered from newest to oldest."""
    cursor = await conn.execute(
        """
        SELECT
            id,
            post_id,
            container_id,
            status_code,
            error,
            tried_at
        FROM publish_attempts
        WHERE post_id = %s
        ORDER BY tried_at DESC
        """,
        (post_id,),
    )
    return await cursor.fetchall()


async def cancel_scheduled_post(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    post_id: UUID,
) -> dict[str, Any] | None:
    """Atomically cancel a post only if it is currently scheduled."""
    cursor = await conn.execute(
        """
        UPDATE scheduled_posts
        SET status = 'cancelled',
            updated_at = NOW()
        WHERE id = %s
          AND status = 'scheduled'
        RETURNING
            id,
            account_id,
            media_url,
            caption,
            scheduled_at,
            status,
            published_media_id,
            permalink,
            created_at,
            updated_at
        """,
        (post_id,),
    )
    return await cursor.fetchone()


async def prepare_post_for_immediate_publish(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    post_id: UUID,
) -> dict[str, Any] | None:
    """Mark a scheduled or failed unpublished post as due immediately."""
    cursor = await conn.execute(
        """
        UPDATE scheduled_posts
        SET status = 'scheduled',
            scheduled_at = NOW(),
            updated_at = NOW()
        WHERE id = %s
          AND status IN ('scheduled', 'failed')
          AND published_media_id IS NULL
        RETURNING
            id,
            account_id,
            media_url,
            caption,
            scheduled_at,
            status,
            published_media_id,
            permalink,
            created_at,
            updated_at
        """,
        (post_id,),
    )
    return await cursor.fetchone()


def _get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def enqueue_publish_post(post_id: UUID) -> None:
    """Dispatch the background publish task to Celery for a specific post."""
    celery_app.send_task(PUBLISH_POST_TASK_NAME, args=[str(post_id)])


def get_publish_dispatcher() -> PublishDispatcher:
    """FastAPI dependency returning the Celery publish dispatcher."""
    return enqueue_publish_post


@router.post("", status_code=status.HTTP_201_CREATED, response_model=PostSummaryResponse)
async def create_post(
    payload: CreatePostRequest,
    settings: Annotated[Settings, Depends(_get_app_settings)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> PostSummaryResponse:
    """Schedule a new Instagram Reel for future publication."""
    if settings.app_env == "production":
        try:
            validate_media_url(payload.media_url, require_https=True)
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc

    if not await account_exists(conn, payload.account_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    async with conn.transaction():
        row = await create_scheduled_post(
            conn,
            account_id=payload.account_id,
            media_url=payload.media_url,
            caption=payload.caption,
            scheduled_at=payload.scheduled_at,
        )

    logger.info("Scheduled post id=%s account_id=%s", row["id"], row["account_id"])
    return PostSummaryResponse.model_validate(row)


@router.get("", response_model=list[PostSummaryResponse])
async def list_posts(
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
    status_filter: Annotated[PostStatus | None, Query(alias="status")] = None,
    account_id: Annotated[UUID | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[PostSummaryResponse]:
    """List scheduled posts with optional status/account filters and latest error details."""
    rows = await list_scheduled_posts(
        conn,
        status_filter=status_filter,
        account_id=account_id,
        limit=limit,
        offset=offset,
    )
    return [PostSummaryResponse.model_validate(row) for row in rows]


@router.get("/{post_id}", response_model=PostDetailResponse)
async def get_post_detail(
    post_id: UUID,
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> PostDetailResponse:
    """Return a single scheduled post along with all publish attempt records."""
    post_row = await get_scheduled_post(conn, post_id)
    if post_row is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Post not found",
        )

    attempts = await list_publish_attempts(conn, post_id)
    latest = attempts[0] if attempts else None
    detail_payload = {
        **post_row,
        "latest_attempt_status_code": latest["status_code"] if latest else None,
        "latest_attempt_error": latest["error"] if latest else None,
        "latest_attempt_at": latest["tried_at"] if latest else None,
        "attempts": attempts,
    }
    return PostDetailResponse.model_validate(detail_payload)


@router.post("/{post_id}/cancel", response_model=PostSummaryResponse)
async def cancel_post(
    post_id: UUID,
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> PostSummaryResponse:
    """Cancel a scheduled post if it has not yet started processing or publishing."""
    async with conn.transaction():
        cancelled = await cancel_scheduled_post(conn, post_id)
        if cancelled is None:
            existing = await get_scheduled_post(conn, post_id)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Post not found",
                )
            conflict_messages = {
                "published": "Published posts cannot be cancelled",
                "processing": "Posts currently being processed cannot be cancelled",
                "cancelled": "Post is already cancelled",
            }
            detail = conflict_messages.get(
                existing["status"],
                "Only scheduled posts can be cancelled",
            )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=detail,
            )

    logger.info("Cancelled post id=%s", cancelled["id"])
    return PostSummaryResponse.model_validate(cancelled)


@router.post("/{post_id}/publish-now", status_code=status.HTTP_202_ACCEPTED)
async def publish_now(
    post_id: UUID,
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
    dispatch: Annotated[PublishDispatcher, Depends(get_publish_dispatcher)],
) -> PublishNowResponse:
    """Mark an unpublished post due immediately and enqueue it for worker execution."""
    async with conn.transaction():
        prepared = await prepare_post_for_immediate_publish(conn, post_id)
        if prepared is None:
            existing = await get_scheduled_post(conn, post_id)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Post not found",
                )
            if existing["status"] == "published" or existing["published_media_id"] is not None:
                detail = "Published posts cannot be republished"
            elif existing["status"] == "processing":
                detail = "Post is already being processed"
            elif existing["status"] == "cancelled":
                detail = "Cancelled posts cannot be published"
            else:
                detail = "Post cannot be published in its current state"
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=detail,
            )

    enqueued = True
    try:
        dispatch(post_id)
    except Exception as exc:
        enqueued = False
        logger.warning(
            "Immediate Celery dispatch failed for post id=%s (%s); periodic worker will pick it up",
            post_id,
            type(exc).__name__,
        )
    else:
        logger.info("Queued immediate publish for post id=%s", post_id)

    return PublishNowResponse(
        post=PostSummaryResponse.model_validate(prepared),
        enqueued=enqueued,
    )
