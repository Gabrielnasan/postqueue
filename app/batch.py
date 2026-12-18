"""Batch Reel scheduling and local folder automation endpoints."""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field, field_validator

from app.config import Settings
from app.db import get_db_conn
from app.media import ALLOWED_EXTENSION_TO_MIME, get_media_storage, is_valid_mp4_or_mov_header
from app.posts import (
    MAX_CAPTION_LENGTH,
    PostSummaryResponse,
    account_exists,
    create_scheduled_post,
    validate_media_url,
)
from app.settings_store import get_effective_settings
from app.storage import (
    InvalidMediaKeyError,
    LocalMediaFile,
    LocalMediaStorage,
    MediaStorage,
    StorageError,
    build_media_object_key,
)

logger = logging.getLogger(__name__)

MAX_BATCH_SIZE = 100
DEFAULT_INTERVAL_MINUTES = 1440
MIN_INTERVAL_MINUTES = 5
MAX_INTERVAL_MINUTES = 43200
EXCLUDED_AUTO_SUBDIRS: frozenset[str] = frozenset({"published"})

router = APIRouter(prefix="/posts/batch", tags=["posts"])


def _validate_future_utc_datetime(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("scheduled timestamp must include a timezone offset (e.g. UTC)")
    if value.astimezone(UTC) <= datetime.now(UTC):
        raise ValueError("scheduled timestamp must be in the future")
    return value


def _validate_caption_length(value: str) -> str:
    if len(value) > MAX_CAPTION_LENGTH:
        raise ValueError(f"Caption must be at most {MAX_CAPTION_LENGTH} characters")
    return value


class BatchScheduleItem(BaseModel):
    """Single video item inside an explicit batch schedule request."""

    media_url: str
    caption: str | None = None
    scheduled_at: datetime | None = None

    @field_validator("media_url")
    @classmethod
    def _validate_media_url(cls, value: str) -> str:
        return validate_media_url(value)

    @field_validator("caption")
    @classmethod
    def _validate_caption(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _validate_caption_length(value)

    @field_validator("scheduled_at")
    @classmethod
    def _validate_scheduled_at(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        return _validate_future_utc_datetime(value)


class BatchScheduleRequest(BaseModel):
    """Payload to schedule a list of Reel URLs sequentially with fixed intervals."""

    account_id: UUID
    items: list[BatchScheduleItem] = Field(min_length=1, max_length=MAX_BATCH_SIZE)
    start_at: datetime
    interval_minutes: int = Field(
        default=DEFAULT_INTERVAL_MINUTES,
        ge=MIN_INTERVAL_MINUTES,
        le=MAX_INTERVAL_MINUTES,
    )
    default_caption: str = ""
    skip_already_scheduled: bool = True

    @field_validator("start_at")
    @classmethod
    def _validate_start_at(cls, value: datetime) -> datetime:
        return _validate_future_utc_datetime(value)

    @field_validator("default_caption")
    @classmethod
    def _validate_default_caption(cls, value: str) -> str:
        return _validate_caption_length(value)


class FolderBatchScheduleRequest(BaseModel):
    """Payload to scan a local folder and schedule eligible MP4/MOV Reels."""

    account_id: UUID
    subfolder: str = ""
    filenames: list[str] | None = None
    start_at: datetime
    interval_minutes: int = Field(
        default=DEFAULT_INTERVAL_MINUTES,
        ge=MIN_INTERVAL_MINUTES,
        le=MAX_INTERVAL_MINUTES,
    )
    sort_by: Literal["name", "modified_asc", "modified_desc"] = "name"
    default_caption: str = ""
    use_sidecar_captions: bool = True
    skip_already_scheduled: bool = True
    limit: int = Field(default=50, ge=1, le=MAX_BATCH_SIZE)

    @field_validator("start_at")
    @classmethod
    def _validate_start_at(cls, value: datetime) -> datetime:
        return _validate_future_utc_datetime(value)

    @field_validator("default_caption")
    @classmethod
    def _validate_default_caption(cls, value: str) -> str:
        return _validate_caption_length(value)


class SkippedBatchItem(BaseModel):
    """Describes an item skipped during batch or folder scheduling."""

    source: str
    reason: str


class BatchScheduleResponse(BaseModel):
    """Summary of scheduled and skipped posts produced by a batch operation."""

    scheduled: list[PostSummaryResponse]
    skipped: list[SkippedBatchItem]
    total_scheduled: int
    total_skipped: int


async def get_active_media_urls_for_account(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    account_id: UUID,
    media_urls: list[str],
) -> set[str]:
    """Return URLs already scheduled, processing, or published for an account."""
    if not media_urls:
        return set()

    cursor = await conn.execute(
        """
        SELECT media_url
        FROM scheduled_posts
        WHERE account_id = %s
          AND status IN ('scheduled', 'processing', 'published')
          AND media_url = ANY(%s)
        """,
        (account_id, media_urls),
    )
    rows = await cursor.fetchall()
    return {row["media_url"] for row in rows}


def _validate_local_video_file(
    file_path: Path,
    *,
    max_bytes: int,
    max_upload_mb: int,
) -> str | None:
    try:
        size_bytes = file_path.stat().st_size
    except OSError:
        return "Failed to inspect local video file"

    if size_bytes == 0:
        return "File is empty"
    if size_bytes > max_bytes:
        return f"File exceeds maximum allowed size of {max_upload_mb} MB"

    try:
        with file_path.open("rb") as src:
            header = src.read(12)
    except OSError:
        return "Failed to read local video header"

    if not is_valid_mp4_or_mov_header(header):
        return "File header does not match a valid MP4 or MOV video"

    return None


def _read_sidecar_caption(
    video_path: Path,
    *,
    root_dir: Path,
    default_caption: str,
) -> tuple[str | None, str | None]:
    sidecar = video_path.with_suffix(".txt")
    if not sidecar.exists():
        return default_caption, None

    try:
        resolved = sidecar.resolve()
    except OSError:
        return default_caption, None

    if not resolved.is_relative_to(root_dir) or not resolved.is_file():
        return default_caption, None

    try:
        text = resolved.read_text(encoding="utf-8").strip()
    except (UnicodeDecodeError, OSError):
        return None, "Failed to read UTF-8 sidecar caption"

    if len(text) > MAX_CAPTION_LENGTH:
        return None, f"Sidecar caption exceeds {MAX_CAPTION_LENGTH} characters"

    return text, None


def _sort_local_files(files: list[LocalMediaFile], sort_by: str) -> list[LocalMediaFile]:
    if sort_by == "modified_asc":
        return sorted(files, key=lambda f: (f.modified_at, f.object_key.lower()))
    if sort_by == "modified_desc":
        return sorted(files, key=lambda f: (f.modified_at, f.object_key.lower()), reverse=True)
    return sorted(files, key=lambda f: f.object_key.lower())


async def _get_app_settings(request: Request) -> Settings:
    return await get_effective_settings(request)


@router.post("", status_code=status.HTTP_201_CREATED, response_model=BatchScheduleResponse)
async def create_batch_posts(
    payload: BatchScheduleRequest,
    settings: Annotated[Settings, Depends(_get_app_settings)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> BatchScheduleResponse:
    """Schedule multiple Reel URLs sequentially from a start time and interval."""
    if settings.app_env == "production":
        for item in payload.items:
            try:
                validate_media_url(item.media_url, require_https=True)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc

    if not await account_exists(conn, payload.account_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    existing_urls: set[str] = set()
    if payload.skip_already_scheduled:
        existing_urls = await get_active_media_urls_for_account(
            conn,
            account_id=payload.account_id,
            media_urls=[item.media_url for item in payload.items],
        )

    to_create: list[tuple[str, str, datetime]] = []
    skipped: list[SkippedBatchItem] = []
    seen_in_batch: set[str] = set()
    slot_index = 0

    for item in payload.items:
        if payload.skip_already_scheduled and (
            item.media_url in existing_urls or item.media_url in seen_in_batch
        ):
            skipped.append(
                SkippedBatchItem(
                    source=item.media_url,
                    reason="Media URL is already scheduled or published",
                )
            )
            continue

        scheduled_at = item.scheduled_at
        if scheduled_at is None:
            scheduled_at = payload.start_at + timedelta(
                minutes=payload.interval_minutes * slot_index
            )
            slot_index += 1

        caption = payload.default_caption if item.caption is None else item.caption
        to_create.append((item.media_url, caption, scheduled_at))
        seen_in_batch.add(item.media_url)

    created_rows: list[dict[str, Any]] = []
    if to_create:
        async with conn.transaction():
            for media_url, caption, scheduled_at in to_create:
                row = await create_scheduled_post(
                    conn,
                    account_id=payload.account_id,
                    media_url=media_url,
                    caption=caption,
                    scheduled_at=scheduled_at,
                )
                created_rows.append(row)

    logger.info(
        "Batch scheduled posts account_id=%s scheduled=%d skipped=%d",
        payload.account_id,
        len(created_rows),
        len(skipped),
    )
    return BatchScheduleResponse(
        scheduled=[PostSummaryResponse.model_validate(row) for row in created_rows],
        skipped=skipped,
        total_scheduled=len(created_rows),
        total_skipped=len(skipped),
    )


@router.post(
    "/from-folder",
    status_code=status.HTTP_201_CREATED,
    response_model=BatchScheduleResponse,
)
async def schedule_from_local_folder(
    payload: FolderBatchScheduleRequest,
    settings: Annotated[Settings, Depends(_get_app_settings)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
) -> BatchScheduleResponse:
    """Scan a local folder for valid MP4/MOV Reels and schedule them sequentially."""
    if not await account_exists(conn, payload.account_id):
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    local_dir = settings.local_media_dir.strip()
    local_public_base = settings.local_media_public_base_url.strip()
    if not local_dir or (settings.storage_backend == "local" and not local_public_base):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Local media directory is not configured",
        )

    local_scanner = LocalMediaStorage(
        root_dir=local_dir,
        public_base_url=local_public_base or "http://localhost:8000/media/files",
    )

    if settings.storage_backend == "local" and settings.app_env == "production":
        try:
            validate_media_url(local_scanner.public_base_url, require_https=True)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    try:
        local_scanner.resolve_safe_subdir(payload.subfolder)
        discovered = await asyncio.to_thread(
            local_scanner.list_videos,
            allowed_extensions=ALLOWED_EXTENSION_TO_MIME,
            subfolder=payload.subfolder,
            exclude_top_dirs=EXCLUDED_AUTO_SUBDIRS,
        )
    except InvalidMediaKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if payload.filenames is not None:
        wanted = {name.strip() for name in payload.filenames if name.strip()}
        discovered = [
            item
            for item in discovered
            if item.object_key in wanted or Path(item.object_key).name in wanted
        ]

    candidates = _sort_local_files(discovered, payload.sort_by)[: payload.limit]
    if not candidates:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No eligible MP4/MOV videos found in local folder",
        )

    existing_urls: set[str] = set()
    if settings.storage_backend == "local" and payload.skip_already_scheduled:
        existing_urls = await get_active_media_urls_for_account(
            conn,
            account_id=payload.account_id,
            media_urls=[item.media_url for item in candidates],
        )

    max_upload_mb = max(1, settings.max_upload_mb)
    max_bytes = max_upload_mb * 1024 * 1024

    prepared_items: list[tuple[str, str]] = []
    skipped: list[SkippedBatchItem] = []

    for candidate in candidates:
        if settings.storage_backend == "local" and payload.skip_already_scheduled:
            if candidate.media_url in existing_urls:
                skipped.append(
                    SkippedBatchItem(
                        source=candidate.object_key,
                        reason="Media URL is already scheduled or published",
                    )
                )
                continue

        try:
            video_path = local_scanner.resolve_safe_path(candidate.object_key)
        except InvalidMediaKeyError:
            skipped.append(
                SkippedBatchItem(source=candidate.object_key, reason="Invalid local file path")
            )
            continue

        file_error = _validate_local_video_file(
            video_path,
            max_bytes=max_bytes,
            max_upload_mb=max_upload_mb,
        )
        if file_error is not None:
            skipped.append(SkippedBatchItem(source=candidate.object_key, reason=file_error))
            continue

        if payload.use_sidecar_captions:
            caption, caption_error = _read_sidecar_caption(
                video_path,
                root_dir=local_scanner.root_dir,
                default_caption=payload.default_caption,
            )
            if caption_error is not None or caption is None:
                skipped.append(
                    SkippedBatchItem(
                        source=candidate.object_key,
                        reason=caption_error or "Invalid caption",
                    )
                )
                continue
        else:
            caption = payload.default_caption

        if settings.storage_backend == "local":
            target_media_url = candidate.media_url
        else:
            ext = Path(candidate.object_key).suffix.lower()
            s3_key = build_media_object_key(ext)
            try:
                with video_path.open("rb") as src:
                    uploaded = await storage.upload_fileobj(
                        src,
                        key=s3_key,
                        content_type=candidate.content_type,
                        size_bytes=candidate.size_bytes,
                    )
            except (StorageError, OSError) as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=f"Failed to upload {candidate.object_key}: {exc}",
                ) from exc

            target_media_url = uploaded.url
            if settings.app_env == "production":
                try:
                    validate_media_url(target_media_url, require_https=True)
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=str(exc)) from exc

        prepared_items.append((target_media_url, caption))

    created_rows: list[dict[str, Any]] = []
    if prepared_items:
        async with conn.transaction():
            for slot_index, (media_url, caption) in enumerate(prepared_items):
                scheduled_at = payload.start_at + timedelta(
                    minutes=payload.interval_minutes * slot_index
                )
                row = await create_scheduled_post(
                    conn,
                    account_id=payload.account_id,
                    media_url=media_url,
                    caption=caption,
                    scheduled_at=scheduled_at,
                )
                created_rows.append(row)

    logger.info(
        "Folder batch scheduled posts account_id=%s scheduled=%d skipped=%d",
        payload.account_id,
        len(created_rows),
        len(skipped),
    )
    return BatchScheduleResponse(
        scheduled=[PostSummaryResponse.model_validate(row) for row in created_rows],
        skipped=skipped,
        total_scheduled=len(created_rows),
        total_skipped=len(skipped),
    )
