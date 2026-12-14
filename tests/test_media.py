"""Media upload validation and S3-compatible storage tests."""

import logging
from pathlib import Path
from typing import Any, BinaryIO, Literal

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.main import create_app
from app.media import get_media_storage
from app.security import generate_encryption_key
from app.storage import (
    InvalidMediaKeyError,
    LocalMediaStorage,
    S3MediaStorage,
    StorageError,
    UploadedObject,
)


class _DummyPool:
    """Minimal async pool stub for testing FastAPI lifespan without PostgreSQL."""

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _FakeMediaStorage:
    """In-memory MediaStorage stub capturing uploaded objects."""

    def __init__(self, *, fail_with: Exception | None = None) -> None:
        self.fail_with = fail_with
        self.calls: list[dict[str, Any]] = []

    async def upload_fileobj(
        self,
        file_obj: BinaryIO,
        *,
        key: str,
        content_type: str,
        size_bytes: int,
    ) -> UploadedObject:
        if self.fail_with is not None:
            raise self.fail_with
        payload = file_obj.read()
        self.calls.append(
            {
                "key": key,
                "content_type": content_type,
                "size_bytes": size_bytes,
                "payload_len": len(payload),
            }
        )
        return UploadedObject(
            key=key,
            url=f"https://cdn.example.com/postqueue-media/{key}",
            content_type=content_type,
            size_bytes=size_bytes,
        )


def _media_settings(
    *,
    max_upload_mb: int = 300,
    storage_backend: Literal["s3", "local"] = "s3",
    local_media_dir: str = "./media",
    local_media_public_base_url: str = "http://localhost:8000/media/files",
    s3_access_key_id: str = "minioadmin",
    s3_secret_access_key: str = "minioadmin123",
    s3_bucket: str = "postqueue-media",
    s3_public_base_url: str = "https://cdn.example.com/postqueue-media",
) -> Settings:
    return Settings(
        app_env="test",
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=generate_encryption_key(),
        max_upload_mb=max_upload_mb,
        storage_backend=storage_backend,
        local_media_dir=local_media_dir,
        local_media_public_base_url=local_media_public_base_url,
        s3_endpoint_url="http://localhost:9000",
        s3_public_base_url=s3_public_base_url,
        s3_bucket=s3_bucket,
        s3_region="us-east-1",
        s3_access_key_id=s3_access_key_id,
        s3_secret_access_key=s3_secret_access_key,
    )


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    *,
    settings: Settings | None = None,
    storage: _FakeMediaStorage | None = None,
) -> TestClient:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    application = create_app(settings or _media_settings())
    if storage is not None:
        application.dependency_overrides[get_media_storage] = lambda: storage
    return TestClient(application)


def _sample_mp4_bytes(extra_size: int = 64) -> bytes:
    header = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2avc1mp41"
    return header + (b"\x00" * extra_size)


def _sample_mov_bytes(box: bytes = b"ftypqt  ") -> bytes:
    return b"\x00\x00\x00\x14" + box + b"\x00\x00\x00\x00" + (b"\x01" * 32)


def test_upload_mp4_happy_path(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    storage = _FakeMediaStorage()
    payload = _sample_mp4_bytes(128)

    with _make_client(monkeypatch, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("secret_client_clip_name.MP4", payload, "video/mp4")},
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["object_key"].startswith("reels/")
    assert body["object_key"].endswith(".mp4")
    assert "secret_client_clip_name" not in body["object_key"]
    assert body["media_url"] == f"https://cdn.example.com/postqueue-media/{body['object_key']}"
    assert body["content_type"] == "video/mp4"
    assert body["size_bytes"] == len(payload)

    assert len(storage.calls) == 1
    assert storage.calls[0]["payload_len"] == len(payload)
    assert storage.calls[0]["content_type"] == "video/mp4"
    assert "secret_client_clip_name" not in caplog.text


def test_upload_mov_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _FakeMediaStorage()
    qt_payload = _sample_mov_bytes(b"ftypqt  ")
    moov_payload = _sample_mov_bytes(b"moov\x00\x00\x00\x10")

    with _make_client(monkeypatch, storage=storage) as client:
        resp_qt = client.post(
            "/media/upload",
            files={"file": ("reel.mov", qt_payload, "video/quicktime")},
        )
        resp_octet = client.post(
            "/media/upload",
            files={"file": ("reel.MOV", moov_payload, "application/octet-stream")},
        )

    assert resp_qt.status_code == 201
    assert resp_qt.json()["content_type"] == "video/quicktime"
    assert resp_qt.json()["object_key"].endswith(".mov")

    assert resp_octet.status_code == 201
    assert resp_octet.json()["content_type"] == "video/quicktime"
    assert len(storage.calls) == 2


@pytest.mark.parametrize(
    ("filename", "mime_type"),
    [
        ("clip.avi", "video/x-msvideo"),
        ("cover.png", "image/png"),
        ("notes.txt", "text/plain"),
        ("fake.mp4", "image/png"),
    ],
)
def test_upload_rejects_unsupported_extension_and_mime_type(
    monkeypatch: pytest.MonkeyPatch,
    filename: str,
    mime_type: str,
) -> None:
    storage = _FakeMediaStorage()
    with _make_client(monkeypatch, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": (filename, _sample_mp4_bytes(), mime_type)},
        )

    assert resp.status_code == 415
    assert storage.calls == []


@pytest.mark.parametrize(
    "spoofed_bytes",
    [
        b"just plain text disguised as mp4",
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
        b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00",
        b"\x00\x00\x00\x08ftyp",
    ],
)
def test_upload_rejects_invalid_magic_bytes_spoofed_as_mp4(
    monkeypatch: pytest.MonkeyPatch,
    spoofed_bytes: bytes,
) -> None:
    storage = _FakeMediaStorage()
    with _make_client(monkeypatch, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("spoofed.mp4", spoofed_bytes, "video/mp4")},
        )

    assert resp.status_code == 415
    assert storage.calls == []


def test_upload_rejects_empty_file(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _FakeMediaStorage()
    with _make_client(monkeypatch, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("empty.mp4", b"", "video/mp4")},
        )

    assert resp.status_code == 400
    assert resp.json()["detail"] == "Uploaded file is empty"
    assert storage.calls == []


def test_upload_rejects_file_exceeding_max_upload_mb(monkeypatch: pytest.MonkeyPatch) -> None:
    storage = _FakeMediaStorage()
    settings = _media_settings(max_upload_mb=1)
    oversized = _sample_mp4_bytes(0)[:12] + (b"\x00" * (1024 * 1024 + 1 - 12))

    with _make_client(monkeypatch, settings=settings, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("too_big.mp4", oversized, "video/mp4")},
        )

    assert resp.status_code == 413
    assert "1 MB" in resp.json()["detail"]
    assert storage.calls == []


def test_upload_returns_503_when_s3_not_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _media_settings(s3_access_key_id="", s3_secret_access_key="")
    with _make_client(monkeypatch, settings=settings) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("reel.mp4", _sample_mp4_bytes(), "video/mp4")},
        )

    assert resp.status_code == 503
    assert resp.json()["detail"] == "Media storage is not configured"


def test_upload_returns_502_when_storage_fails_without_leaking_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _FakeMediaStorage(
        fail_with=StorageError("Failed with s3_secret_access_key=super_secret_s3_val"),
    )
    with _make_client(monkeypatch, storage=storage) as client:
        resp = client.post(
            "/media/upload",
            files={"file": ("reel.mp4", _sample_mp4_bytes(), "video/mp4")},
        )

    assert resp.status_code == 502
    assert "super_secret_s3_val" not in resp.text
    assert "[REDACTED]" in resp.text


@pytest.mark.asyncio
async def test_s3_media_storage_upload_and_client_error_handling() -> None:
    recorded_uploads: list[tuple[str, str, dict[str, Any], bytes]] = []

    class _StubBotoClient:
        def __init__(self, *, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        def upload_fileobj(
            self,
            file_obj: BinaryIO,
            bucket: str,
            key: str,
            *,
            ExtraArgs: dict[str, Any],
        ) -> None:
            if self.should_fail:
                raise ClientError(
                    {"Error": {"Code": "AccessDenied", "Message": "Denied"}},
                    "PutObject",
                )
            recorded_uploads.append((bucket, key, ExtraArgs, file_obj.read()))

    storage = S3MediaStorage(
        endpoint_url="http://minio:9000",
        public_base_url="https://cdn.example.com/postqueue-media/",
        bucket="postqueue-media",
        region="us-east-1",
        access_key_id="minioadmin",
        secret_access_key="minioadmin123",
        s3_client=_StubBotoClient(),
    )

    from io import BytesIO

    payload = _sample_mp4_bytes(16)
    uploaded = await storage.upload_fileobj(
        BytesIO(payload),
        key="reels/2026/12/14/test123.mp4",
        content_type="video/mp4",
        size_bytes=len(payload),
    )

    assert uploaded.key == "reels/2026/12/14/test123.mp4"
    assert uploaded.url == "https://cdn.example.com/postqueue-media/reels/2026/12/14/test123.mp4"
    assert recorded_uploads == [
        (
            "postqueue-media",
            "reels/2026/12/14/test123.mp4",
            {"ContentType": "video/mp4"},
            payload,
        )
    ]

    failing_storage = S3MediaStorage(
        endpoint_url="http://minio:9000",
        public_base_url="https://cdn.example.com/postqueue-media",
        bucket="postqueue-media",
        region="us-east-1",
        access_key_id="minioadmin",
        secret_access_key="minioadmin123",
        s3_client=_StubBotoClient(should_fail=True),
    )
    with pytest.raises(StorageError):
        await failing_storage.upload_fileobj(
            BytesIO(payload),
            key="reels/2026/12/14/fail.mp4",
            content_type="video/mp4",
            size_bytes=len(payload),
        )


def test_local_storage_upload_and_serve_file_roundtrip(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "user_reels"
    settings = _media_settings(
        storage_backend="local",
        local_media_dir=str(media_dir),
        local_media_public_base_url="https://my-tunnel.example.com/media/files",
    )
    payload = _sample_mp4_bytes(256)

    with _make_client(monkeypatch, settings=settings) as client:
        upload_resp = client.post(
            "/media/upload",
            files={"file": ("cut_01.mp4", payload, "video/mp4")},
        )
        assert upload_resp.status_code == 201
        body = upload_resp.json()
        object_key = body["object_key"]
        assert body["media_url"] == f"https://my-tunnel.example.com/media/files/{object_key}"
        assert (media_dir / object_key).is_file()

        serve_resp = client.get(f"/media/files/{object_key}")
        assert serve_resp.status_code == 200
        assert serve_resp.headers["content-type"] == "video/mp4"
        assert serve_resp.content == payload


def test_local_media_folder_discovery_lists_user_dropped_videos_only(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "watched_folder"
    nested_dir = media_dir / "nested"
    nested_dir.mkdir(parents=True)

    mp4_bytes = _sample_mp4_bytes(64)
    mov_bytes = _sample_mov_bytes()
    (media_dir / "clip_a.mp4").write_bytes(mp4_bytes)
    (nested_dir / "clip_b.MOV").write_bytes(mov_bytes)
    (media_dir / "notes.txt").write_text("ignore me", encoding="utf-8")
    (media_dir / ".hidden.mp4").write_bytes(mp4_bytes)

    settings = _media_settings(
        storage_backend="local",
        local_media_dir=str(media_dir),
        local_media_public_base_url="https://my-tunnel.example.com/media/files",
    )

    with _make_client(monkeypatch, settings=settings) as client:
        list_resp = client.get("/media/local")
        assert list_resp.status_code == 200
        items = list_resp.json()
        keys = {item["object_key"] for item in items}
        assert keys == {"clip_a.mp4", "nested/clip_b.MOV"}

        by_key = {item["object_key"]: item for item in items}
        assert by_key["clip_a.mp4"]["content_type"] == "video/mp4"
        assert (
            by_key["clip_a.mp4"]["media_url"]
            == "https://my-tunnel.example.com/media/files/clip_a.mp4"
        )
        assert by_key["nested/clip_b.MOV"]["content_type"] == "video/quicktime"
        assert (
            by_key["nested/clip_b.MOV"]["media_url"]
            == "https://my-tunnel.example.com/media/files/nested/clip_b.MOV"
        )

        serve_mov = client.get("/media/files/nested/clip_b.MOV")
        assert serve_mov.status_code == 200
        assert serve_mov.headers["content-type"] == "video/quicktime"
        assert serve_mov.content == mov_bytes


def test_local_media_blocks_path_traversal_and_non_video_files(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "safe_media"
    media_dir.mkdir(parents=True)
    (media_dir / "notes.txt").write_text("sensitive", encoding="utf-8")
    outside_video = tmp_path / "outside.mp4"
    outside_video.write_bytes(_sample_mp4_bytes(16))

    local_storage = LocalMediaStorage(
        root_dir=media_dir,
        public_base_url="http://localhost:8000/media/files",
    )
    for bad_key in ("../outside.mp4", "sub/../../outside.mp4", "/etc/passwd", "a\\b.mp4", ""):
        with pytest.raises(InvalidMediaKeyError):
            local_storage.resolve_safe_path(bad_key)

    settings = _media_settings(
        storage_backend="local",
        local_media_dir=str(media_dir),
    )
    with _make_client(monkeypatch, settings=settings) as client:
        txt_resp = client.get("/media/files/notes.txt")
        assert txt_resp.status_code == 404

        encoded_traversal = client.get("/media/files/%2e%2e/outside.mp4")
        assert encoded_traversal.status_code in {400, 404}


def test_local_media_endpoints_disabled_in_s3_mode(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    settings = _media_settings(
        storage_backend="s3",
        local_media_dir=str(tmp_path),
    )
    with _make_client(monkeypatch, settings=settings) as client:
        local_resp = client.get("/media/local")
        file_resp = client.get("/media/files/reel.mp4")

    assert local_resp.status_code == 400
    assert "STORAGE_BACKEND=local" in local_resp.json()["detail"]
    assert file_resp.status_code == 404
