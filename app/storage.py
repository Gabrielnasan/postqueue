"""S3-compatible object storage adapter for public Reels media uploads."""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, BinaryIO, Protocol
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from app.logging import redact_secrets

logger = logging.getLogger(__name__)


class StorageError(RuntimeError):
    """Raised when uploading media to S3-compatible storage fails."""

    def __init__(self, message: str) -> None:
        super().__init__(redact_secrets(message))


@dataclass(frozen=True, slots=True)
class UploadedObject:
    """Metadata returned after storing a media file in object storage."""

    key: str
    url: str
    content_type: str
    size_bytes: int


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
