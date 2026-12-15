"""Batch Reel scheduling and local folder automation tests."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, BinaryIO, Literal
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.batch import get_active_media_urls_for_account
from app.config import Settings
from app.db import apply_migrations_async, get_db_conn
from app.main import create_app
from app.media import get_media_storage
from app.posts import create_scheduled_post
from app.security import encrypt_token, generate_encryption_key
from app.storage import UploadedObject


class _DummyPool:
    """Minimal async pool stub for testing FastAPI lifespan without PostgreSQL."""

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _FakeCursor:
    """Minimal async cursor stub mimicking psycopg dict_row responses."""

    def __init__(
        self,
        *,
        row: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
    ) -> None:
        self._row = row
        self._rows = rows or []

    async def fetchone(self) -> dict[str, Any] | None:
        return self._row

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeBatchConn:
    """In-memory async PostgreSQL stub for batch scheduling queries."""

    def __init__(
        self,
        *,
        account_ids: set[UUID] | None = None,
        posts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.account_ids: set[UUID] = set(account_ids or set())
        self.posts: list[dict[str, Any]] = [dict(post) for post in (posts or [])]

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(
        self,
        query: str,
        params: tuple[Any, ...] | None = None,
    ) -> _FakeCursor:
        normalized = " ".join(query.split())

        if normalized.startswith("SELECT 1 AS ok FROM accounts WHERE id = %s"):
            assert params is not None
            return _FakeCursor(row={"ok": 1} if params[0] in self.account_ids else None)

        if normalized.startswith("SELECT media_url FROM scheduled_posts"):
            assert params is not None
            account_id, media_urls = params
            wanted = set(media_urls)
            rows = [
                {"media_url": post["media_url"]}
                for post in self.posts
                if post["account_id"] == account_id
                and post["status"] in {"scheduled", "processing", "published"}
                and post["media_url"] in wanted
            ]
            return _FakeCursor(rows=rows)

        if normalized.startswith("INSERT INTO scheduled_posts"):
            assert params is not None
            account_id, media_url, caption, scheduled_at = params
            now = datetime.now(UTC)
            row = {
                "id": uuid4(),
                "account_id": account_id,
                "media_url": media_url,
                "caption": caption,
                "scheduled_at": scheduled_at,
                "status": "scheduled",
                "published_media_id": None,
                "permalink": None,
                "created_at": now,
                "updated_at": now,
            }
            self.posts.append(row)
            return _FakeCursor(row=dict(row))

        raise AssertionError(f"Unexpected SQL executed in fake batch connection: {normalized}")


class _FakeS3Storage:
    """In-memory MediaStorage stub for folder-to-S3 batch tests."""

    def __init__(self) -> None:
        self.uploaded_keys: list[str] = []

    async def upload_fileobj(
        self,
        file_obj: BinaryIO,
        *,
        key: str,
        content_type: str,
        size_bytes: int,
    ) -> UploadedObject:
        file_obj.read()
        self.uploaded_keys.append(key)
        return UploadedObject(
            key=key,
            url=f"https://cdn.example.com/postqueue-media/{key}",
            content_type=content_type,
            size_bytes=size_bytes,
        )


def _sample_mp4_bytes(extra_size: int = 32) -> bytes:
    header = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2avc1mp41"
    return header + (b"\x00" * extra_size)


def _sample_mov_bytes() -> bytes:
    return b"\x00\x00\x00\x14ftypqt  \x00\x00\x00\x00" + (b"\x01" * 32)


def _batch_settings(
    *,
    storage_backend: Literal["s3", "local"] = "local",
    local_media_dir: str = "./media",
    local_media_public_base_url: str = "https://tunnel.example.com/media/files",
    max_upload_mb: int = 300,
) -> Settings:
    return Settings(
        app_env="test",
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=generate_encryption_key(),
        storage_backend=storage_backend,
        local_media_dir=local_media_dir,
        local_media_public_base_url=local_media_public_base_url,
        max_upload_mb=max_upload_mb,
        s3_public_base_url="https://cdn.example.com/postqueue-media",
        s3_bucket="postqueue-media",
        s3_access_key_id="minioadmin",
        s3_secret_access_key="minioadmin123",
    )


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    fake_conn: _FakeBatchConn,
    *,
    settings: Settings | None = None,
    s3_storage: _FakeS3Storage | None = None,
) -> TestClient:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())

    async def override_db_conn() -> AsyncIterator[_FakeBatchConn]:
        yield fake_conn

    application = create_app(settings or _batch_settings())
    application.dependency_overrides[get_db_conn] = override_db_conn
    if s3_storage is not None:
        application.dependency_overrides[get_media_storage] = lambda: s3_storage
    return TestClient(application)


def test_batch_schedule_explicit_items_sequential_and_custom_times(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    fake_conn = _FakeBatchConn(account_ids={account_id})
    start_at = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)
    custom_at = (datetime.now(UTC) + timedelta(days=5)).replace(microsecond=0)

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(account_id),
                "start_at": start_at.isoformat(),
                "interval_minutes": 1440,
                "default_caption": "Default batch caption",
                "items": [
                    {"media_url": "https://cdn.example.com/reels/01.mp4"},
                    {
                        "media_url": "https://cdn.example.com/reels/02.mp4",
                        "caption": "Custom caption 2",
                    },
                    {
                        "media_url": "https://cdn.example.com/reels/03.mp4",
                        "scheduled_at": custom_at.isoformat(),
                    },
                ],
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["total_scheduled"] == 3
    assert body["total_skipped"] == 0

    items = body["scheduled"]
    assert items[0]["caption"] == "Default batch caption"
    assert datetime.fromisoformat(items[0]["scheduled_at"]) == start_at

    assert items[1]["caption"] == "Custom caption 2"
    assert datetime.fromisoformat(items[1]["scheduled_at"]) == start_at + timedelta(minutes=1440)

    assert items[2]["caption"] == "Default batch caption"
    assert datetime.fromisoformat(items[2]["scheduled_at"]) == custom_at


def test_batch_schedule_skips_already_scheduled_or_published_urls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    existing_posts = [
        {
            "account_id": account_id,
            "media_url": "https://cdn.example.com/reels/already-live.mp4",
            "status": "published",
        },
        {
            "account_id": account_id,
            "media_url": "https://cdn.example.com/reels/cancelled-ok.mp4",
            "status": "cancelled",
        },
    ]
    fake_conn = _FakeBatchConn(account_ids={account_id}, posts=existing_posts)
    start_at = (datetime.now(UTC) + timedelta(hours=3)).replace(microsecond=0)

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(account_id),
                "start_at": start_at.isoformat(),
                "interval_minutes": 60,
                "items": [
                    {"media_url": "https://cdn.example.com/reels/already-live.mp4"},
                    {"media_url": "https://cdn.example.com/reels/new-1.mp4"},
                    {"media_url": "https://cdn.example.com/reels/new-1.mp4"},
                    {"media_url": "https://cdn.example.com/reels/cancelled-ok.mp4"},
                ],
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["total_scheduled"] == 2
    assert body["total_skipped"] == 2
    assert [s["media_url"] for s in body["scheduled"]] == [
        "https://cdn.example.com/reels/new-1.mp4",
        "https://cdn.example.com/reels/cancelled-ok.mp4",
    ]
    assert datetime.fromisoformat(body["scheduled"][0]["scheduled_at"]) == start_at
    assert datetime.fromisoformat(body["scheduled"][1]["scheduled_at"]) == (
        start_at + timedelta(minutes=60)
    )


def test_batch_schedule_rejects_unknown_account_and_invalid_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    fake_conn = _FakeBatchConn(account_ids={account_id})
    future = (datetime.now(UTC) + timedelta(hours=1)).isoformat()

    with _make_client(monkeypatch, fake_conn) as client:
        unknown_resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(uuid4()),
                "start_at": future,
                "items": [{"media_url": "https://cdn.example.com/reels/01.mp4"}],
            },
        )
        empty_resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(account_id),
                "start_at": future,
                "items": [],
            },
        )
        bad_interval_resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(account_id),
                "start_at": future,
                "interval_minutes": 1,
                "items": [{"media_url": "https://cdn.example.com/reels/01.mp4"}],
            },
        )
        drive_resp = client.post(
            "/posts/batch",
            json={
                "account_id": str(account_id),
                "start_at": future,
                "items": [{"media_url": "https://drive.google.com/file/d/123/view"}],
            },
        )

    assert unknown_resp.status_code == 404
    assert empty_resp.status_code == 422
    assert bad_interval_resp.status_code == 422
    assert drive_resp.status_code == 422


def test_batch_from_folder_local_mode_with_sidecar_captions_and_ordering(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    account_id = uuid4()
    media_dir = tmp_path / "clips"
    published_dir = media_dir / "published"
    published_dir.mkdir(parents=True)

    (media_dir / "01_first.mp4").write_bytes(_sample_mp4_bytes())
    (media_dir / "01_first.txt").write_text("Caption from sidecar 1", encoding="utf-8")
    (media_dir / "02_second.mov").write_bytes(_sample_mov_bytes())
    (published_dir / "already_done.mp4").write_bytes(_sample_mp4_bytes())

    fake_conn = _FakeBatchConn(account_ids={account_id})
    settings = _batch_settings(
        storage_backend="local",
        local_media_dir=str(media_dir),
        local_media_public_base_url="https://tunnel.example.com/media/files",
    )
    start_at = (datetime.now(UTC) + timedelta(hours=4)).replace(microsecond=0)

    with _make_client(monkeypatch, fake_conn, settings=settings) as client:
        resp = client.post(
            "/posts/batch/from-folder",
            json={
                "account_id": str(account_id),
                "start_at": start_at.isoformat(),
                "interval_minutes": 120,
                "sort_by": "name",
                "default_caption": "Fallback caption",
                "use_sidecar_captions": True,
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["total_scheduled"] == 2
    assert body["total_skipped"] == 0

    first, second = body["scheduled"]
    assert first["media_url"] == "https://tunnel.example.com/media/files/01_first.mp4"
    assert first["caption"] == "Caption from sidecar 1"
    assert datetime.fromisoformat(first["scheduled_at"]) == start_at

    assert second["media_url"] == "https://tunnel.example.com/media/files/02_second.mov"
    assert second["caption"] == "Fallback caption"
    assert datetime.fromisoformat(second["scheduled_at"]) == start_at + timedelta(minutes=120)


def test_batch_from_folder_s3_mode_uploads_valid_videos_and_skips_corrupted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    account_id = uuid4()
    media_dir = tmp_path / "s3_source"
    media_dir.mkdir(parents=True)

    (media_dir / "01_valid.mp4").write_bytes(_sample_mp4_bytes())
    (media_dir / "02_corrupt.mp4").write_bytes(b"not a real mp4 file at all")
    (media_dir / "03_empty.mp4").write_bytes(b"")

    fake_conn = _FakeBatchConn(account_ids={account_id})
    fake_s3 = _FakeS3Storage()
    settings = _batch_settings(
        storage_backend="s3",
        local_media_dir=str(media_dir),
    )
    start_at = (datetime.now(UTC) + timedelta(hours=2)).replace(microsecond=0)

    with _make_client(
        monkeypatch,
        fake_conn,
        settings=settings,
        s3_storage=fake_s3,
    ) as client:
        resp = client.post(
            "/posts/batch/from-folder",
            json={
                "account_id": str(account_id),
                "start_at": start_at.isoformat(),
                "default_caption": "S3 uploaded reel",
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert body["total_scheduled"] == 1
    assert body["total_skipped"] == 2
    assert len(fake_s3.uploaded_keys) == 1
    assert body["scheduled"][0]["media_url"].startswith("https://cdn.example.com/postqueue-media/")

    reasons_by_source = {item["source"]: item["reason"] for item in body["skipped"]}
    assert "does not match a valid MP4 or MOV" in reasons_by_source["02_corrupt.mp4"]
    assert reasons_by_source["03_empty.mp4"] == "File is empty"


def test_batch_from_folder_subfolder_selection_and_traversal_blocked(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    account_id = uuid4()
    media_dir = tmp_path / "root"
    week1 = media_dir / "week1"
    week2 = media_dir / "week2"
    week1.mkdir(parents=True)
    week2.mkdir(parents=True)

    (week1 / "a.mp4").write_bytes(_sample_mp4_bytes())
    (week2 / "b.mp4").write_bytes(_sample_mp4_bytes())

    fake_conn = _FakeBatchConn(account_ids={account_id})
    settings = _batch_settings(
        storage_backend="local",
        local_media_dir=str(media_dir),
        local_media_public_base_url="https://tunnel.example.com/media/files",
    )
    future = (datetime.now(UTC) + timedelta(hours=2)).isoformat()

    with _make_client(monkeypatch, fake_conn, settings=settings) as client:
        ok_resp = client.post(
            "/posts/batch/from-folder",
            json={
                "account_id": str(account_id),
                "subfolder": "week1",
                "start_at": future,
            },
        )
        traversal_resp = client.post(
            "/posts/batch/from-folder",
            json={
                "account_id": str(account_id),
                "subfolder": "../outside",
                "start_at": future,
            },
        )

    assert ok_resp.status_code == 201
    body = ok_resp.json()
    assert body["total_scheduled"] == 1
    assert body["scheduled"][0]["media_url"] == "https://tunnel.example.com/media/files/week1/a.mp4"

    assert traversal_resp.status_code == 400


@pytest.mark.asyncio
async def test_batch_schedule_and_duplicate_skip_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)
    enc_key = generate_encryption_key()
    ig_user_id = f"test_batch_ig_{uuid4().hex[:8]}"

    async with await psycopg.AsyncConnection.connect(
        test_db_url,
        autocommit=True,
        row_factory=psycopg.rows.dict_row,
    ) as conn:
        acc_cursor = await conn.execute(
            """
            INSERT INTO accounts (
                ig_user_id,
                username,
                account_type,
                access_token_enc,
                token_expires_at
            )
            VALUES (%s, %s, 'creator', %s, NOW() + INTERVAL '30 days')
            RETURNING id
            """,
            (ig_user_id, "test_batch_user", encrypt_token("IGAA_test_batch_token", enc_key)),
        )
        acc_row = await acc_cursor.fetchone()
        assert acc_row is not None
        account_id = acc_row["id"]

        try:
            url_1 = f"https://cdn.example.com/batch/{uuid4().hex}/01.mp4"
            url_2 = f"https://cdn.example.com/batch/{uuid4().hex}/02.mp4"
            await create_scheduled_post(
                conn,
                account_id=account_id,
                media_url=url_1,
                caption="First",
                scheduled_at=datetime.now(UTC) + timedelta(hours=2),
            )

            active = await get_active_media_urls_for_account(
                conn,
                account_id=account_id,
                media_urls=[url_1, url_2],
            )
            assert active == {url_1}
        finally:
            await conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
