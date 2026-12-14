"""Validated MP4/MOV media upload endpoint backed by S3-compatible storage."""

import logging
import tempfile
from pathlib import Path
from typing import Annotated, BinaryIO, Literal, cast

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from pydantic import BaseModel

from app.config import Settings
from app.storage import (
    MediaStorage,
    S3MediaStorage,
    StorageError,
    build_media_object_key,
)

logger = logging.getLogger(__name__)

UPLOAD_CHUNK_SIZE = 1024 * 1024
SPOOL_MAX_MEMORY_BYTES = 5 * 1024 * 1024

ALLOWED_EXTENSION_TO_MIME: dict[str, Literal["video/mp4", "video/quicktime"]] = {
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
}
ALLOWED_CLIENT_MIME_TYPES: frozenset[str] = frozenset(
    {
        "video/mp4",
        "video/quicktime",
        "application/octet-stream",
    }
)
VALID_ISOBMFF_BOXES: frozenset[bytes] = frozenset(
    {b"ftyp", b"moov", b"mdat", b"wide", b"free", b"skip"}
)
DISALLOWED_FTYP_BRANDS: frozenset[bytes] = frozenset(
    {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif", b"avis"}
)

router = APIRouter(prefix="/media", tags=["media"])


class MediaUploadResponse(BaseModel):
    """Response returned after validating and storing an uploaded Reel video."""

    media_url: str
    object_key: str
    content_type: Literal["video/mp4", "video/quicktime"]
    size_bytes: int


def resolve_video_format(
    filename: str | None,
    content_type: str | None,
) -> tuple[str, Literal["video/mp4", "video/quicktime"]]:
    """Validate file extension and declared MIME type for MP4/MOV uploads."""
    extension = Path(filename or "").suffix.lower()
    canonical_mime = ALLOWED_EXTENSION_TO_MIME.get(extension)
    if canonical_mime is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only MP4 and MOV video files are supported",
        )

    normalized_mime = (content_type or "").split(";", 1)[0].strip().lower()
    if normalized_mime and normalized_mime not in ALLOWED_CLIENT_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Unsupported video content type; expected MP4 or MOV",
        )

    return extension, canonical_mime


def is_valid_mp4_or_mov_header(header: bytes) -> bool:
    """Return True if the initial bytes match an ISO BMFF MP4/MOV video container."""
    if len(header) < 12:
        return False

    box_type = header[4:8]
    if box_type not in VALID_ISOBMFF_BOXES:
        return False

    if box_type == b"ftyp":
        brand = header[8:12].lower()
        if brand in DISALLOWED_FTYP_BRANDS:
            return False

    return True


def _get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_media_storage(
    settings: Annotated[Settings, Depends(_get_app_settings)],
) -> MediaStorage:
    """Build an S3MediaStorage instance or raise 503 if S3 settings are missing."""
    bucket = settings.s3_bucket.strip()
    public_base_url = settings.s3_public_base_url.strip()
    access_key = settings.s3_access_key_id.strip()
    secret_key = settings.s3_secret_access_key.get_secret_value().strip()
    if not bucket or not public_base_url or not access_key or not secret_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Media storage is not configured",
        )

    return S3MediaStorage(
        endpoint_url=settings.s3_endpoint_url,
        public_base_url=public_base_url,
        bucket=bucket,
        region=settings.s3_region,
        access_key_id=access_key,
        secret_access_key=secret_key,
    )


async def _read_and_validate_stream(
    file: UploadFile,
    spool: BinaryIO,
    *,
    max_bytes: int,
    max_upload_mb: int,
) -> int:
    total_bytes = 0
    header_buf = bytearray()

    while True:
        chunk = await file.read(UPLOAD_CHUNK_SIZE)
        if not chunk:
            break

        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed size of {max_upload_mb} MB",
            )

        if len(header_buf) < 12:
            needed = 12 - len(header_buf)
            header_buf.extend(chunk[:needed])

        spool.write(chunk)

    if total_bytes == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded file is empty",
        )

    if not is_valid_mp4_or_mov_header(bytes(header_buf)):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="File header does not match a valid MP4 or MOV video",
        )

    spool.seek(0)
    return total_bytes


@router.post(
    "/upload",
    status_code=status.HTTP_201_CREATED,
    response_model=MediaUploadResponse,
)
async def upload_media(
    file: Annotated[UploadFile, File(...)],
    settings: Annotated[Settings, Depends(_get_app_settings)],
    storage: Annotated[MediaStorage, Depends(get_media_storage)],
) -> MediaUploadResponse:
    """Validate an MP4/MOV upload and store it in S3-compatible object storage."""
    extension, canonical_content_type = resolve_video_format(
        file.filename,
        file.content_type,
    )
    max_upload_mb = max(1, settings.max_upload_mb)
    max_bytes = max_upload_mb * 1024 * 1024

    try:
        with tempfile.SpooledTemporaryFile(max_size=SPOOL_MAX_MEMORY_BYTES) as spool:
            binary_spool = cast(BinaryIO, spool)
            size_bytes = await _read_and_validate_stream(
                file,
                binary_spool,
                max_bytes=max_bytes,
                max_upload_mb=max_upload_mb,
            )
            object_key = build_media_object_key(extension)
            try:
                uploaded = await storage.upload_fileobj(
                    binary_spool,
                    key=object_key,
                    content_type=canonical_content_type,
                    size_bytes=size_bytes,
                )
            except StorageError as exc:
                raise HTTPException(
                    status_code=status.HTTP_502_BAD_GATEWAY,
                    detail=str(exc),
                ) from exc
    finally:
        await file.close()

    logger.info(
        "Uploaded media object key=%s size_bytes=%d",
        uploaded.key,
        uploaded.size_bytes,
    )
    return MediaUploadResponse(
        media_url=uploaded.url,
        object_key=uploaded.key,
        content_type=canonical_content_type,
        size_bytes=uploaded.size_bytes,
    )
