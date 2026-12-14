"""S3-compatible object storage adapter for public Reels media uploads."""

import asyncio
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any, BinaryIO, Literal, Protocol
from urllib.parse import quote
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.logging import redact_secrets

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    """Raised when uploading media to S3-compatible or local storage fails."""

    def __init__(self, message: str) -> None:
        super().__init__(redact_secrets(message))


class InvalidMediaKeyError(ValueError):
    """Raised when a requested local media object key is malformed or unsafe."""


@dataclass(frozen=True, slots=True)
class UploadedObject:
    """Metadata returned after storing a media file in object storage."""

    key: str
    url: str
    content_type: str
    size_bytes: int


@dataclass(frozen=True, slots=True)
class LocalMediaFile:
    """Metadata for a video discovered inside the configured local media directory."""

    object_key: str
    media_url: str
    content_type: Literal["video/mp4", "video/quicktime"]
    size_bytes: int
    modified_at: datetime


class MediaStorage(Protocol):
    """Protocol for uploading validated video streams to public object storage."""

    async def upload_fileobj(
        self,
        file_obj: BinaryIO,
        *,
        key: str,
        content_type: str,
        size_bytes: int,
    ) -> UploadedObject:
        """Persist a file-like binary stream and return its public URL metadata."""


def build_media_object_key(extension: str) -> str:
    """Build an opaque object key without embedding client-supplied filenames."""
    normalized = extension.strip().lower()
    if not normalized.startswith("."):
        normalized = f".{normalized}"
    date_prefix = datetime.now(UTC).strftime("%Y/%m/%d")
    return f"reels/{date_prefix}/{uuid4().hex}{normalized}"


class S3MediaStorage:
    """Async S3-compatible media storage powered by boto3 in a worker thread."""

    def __init__(
        self,
        *,
        endpoint_url: str | None,
        public_base_url: str,
        bucket: str,
        region: str,
        access_key_id: str,
        secret_access_key: str,
        s3_client: Any | None = None,
    ) -> None:
        self.bucket = bucket.strip()
        self.public_base_url = public_base_url.strip().rstrip("/")
        if s3_client is not None:
            self._client = s3_client
            return

        resolved_endpoint = endpoint_url.strip() if endpoint_url and endpoint_url.strip() else None
        self._client = boto3.client(
            "s3",
            endpoint_url=resolved_endpoint,
            region_name=region.strip() or "us-east-1",
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": "path"},
            ),
        )

    def build_public_url(self, key: str) -> str:
        """Return the public URL for a stored object key."""
        return f"{self.public_base_url}/{key.lstrip('/')}"

    async def upload_fileobj(
        self,
        file_obj: BinaryIO,
        *,
        key: str,
        content_type: str,
        size_bytes: int,
    ) -> UploadedObject:
        """Upload a binary stream to S3/MinIO with ContentType metadata."""
        try:
            await asyncio.to_thread(
                self._client.upload_fileobj,
                file_obj,
                self.bucket,
                key,
                ExtraArgs={"ContentType": content_type},
            )
        except (BotoCoreError, ClientError, OSError) as exc:
            logger.warning("Object storage upload failed (%s)", type(exc).__name__)
            raise StorageError("Failed to upload media to object storage") from exc

        return UploadedObject(
            key=key,
            url=self.build_public_url(key),
            content_type=content_type,
            size_bytes=size_bytes,
        )


def _write_local_file(target: Path, file_obj: BinaryIO) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("wb") as dst:
        shutil.copyfileobj(file_obj, dst)


class LocalMediaStorage:
    """Local filesystem media storage and folder discovery for self-hosted users."""

    def __init__(
        self,
        *,
        root_dir: str | Path,
        public_base_url: str,
    ) -> None:
        self.root_dir = Path(root_dir).resolve()
        self.public_base_url = public_base_url.strip().rstrip("/")

    def build_public_url(self, key: str) -> str:
        """Return the HTTP(S) URL for a locally stored media object key."""
        encoded = quote(key.lstrip("/"), safe="/")
        return f"{self.public_base_url}/{encoded}"

    def resolve_safe_path(self, key: str) -> Path:
        """Resolve an object key inside root_dir and block path traversal or escapes."""
        if not isinstance(key, str):
            raise InvalidMediaKeyError("Invalid media object key")

        clean_key = key.strip()
        if (
            not clean_key
            or "\x00" in clean_key
            or "\\" in clean_key
            or clean_key.startswith("/")
        ):
            raise InvalidMediaKeyError("Invalid media object key")

        parts = clean_key.split("/")
        if any(part in {"", ".", ".."} for part in parts):
            raise InvalidMediaKeyError("Invalid media object key")

        candidate = (self.root_dir / PurePosixPath(clean_key)).resolve()
        if candidate == self.root_dir or not candidate.is_relative_to(self.root_dir):
            raise InvalidMediaKeyError("Invalid media object key")

        return candidate

    async def upload_fileobj(
        self,
        file_obj: BinaryIO,
        *,
        key: str,
        content_type: str,
        size_bytes: int,
    ) -> UploadedObject:
        """Persist a validated media stream inside the local media directory."""
        target = self.resolve_safe_path(key)
        try:
            await asyncio.to_thread(_write_local_file, target, file_obj)
        except OSError as exc:
            logger.warning("Local media storage write failed (%s)", type(exc).__name__)
            raise StorageError("Failed to store media in local directory") from exc

        return UploadedObject(
            key=key,
            url=self.build_public_url(key),
            content_type=content_type,
            size_bytes=size_bytes,
        )

    def list_videos(
        self,
        *,
        allowed_extensions: dict[str, Literal["video/mp4", "video/quicktime"]],
    ) -> list[LocalMediaFile]:
        """List MP4/MOV video files inside root_dir ordered from newest to oldest."""
        if not self.root_dir.exists() or not self.root_dir.is_dir():
            return []

        discovered: list[LocalMediaFile] = []
        for entry in self.root_dir.rglob("*"):
            try:
                resolved = entry.resolve()
            except OSError:
                continue

            if resolved == self.root_dir or not resolved.is_relative_to(self.root_dir):
                continue
            if not resolved.is_file():
                continue

            rel_path = resolved.relative_to(self.root_dir)
            if any(part.startswith(".") for part in rel_path.parts):
                continue

            content_type = allowed_extensions.get(resolved.suffix.lower())
            if content_type is None:
                continue

            try:
                stat = resolved.stat()
            except OSError:
                continue

            rel_key = rel_path.as_posix()
            discovered.append(
                LocalMediaFile(
                    object_key=rel_key,
                    media_url=self.build_public_url(rel_key),
                    content_type=content_type,
                    size_bytes=stat.st_size,
                    modified_at=datetime.fromtimestamp(stat.st_mtime, tz=UTC),
                )
            )

        discovered.sort(key=lambda item: item.modified_at, reverse=True)
        return discovered
