"""Post-publish media cleanup (delete and archive) tests for S3 and local folders."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from botocore.exceptions import ClientError

from app.config import Settings
from app.db import apply_migrations_async
from app.media import ALLOWED_EXTENSION_TO_MIME
from app.meta import MetaInstagramClient
from app.security import encrypt_token, generate_encryption_key
from app.storage import LocalMediaStorage, S3MediaStorage
from worker.publish import (
    cleanup_published_media_async,
    has_other_pending_posts_for_media_url,
    publish_post_async,
)


class _FakeCursor:
    """Minimal async cursor stub mimicking psycopg dict_row responses."""

    def __init__(
        self,
        *,
        row: dict[str, Any] | None = None,
        rows: list[dict[str, Any]] | None = None,
        rowcount: int = 0,
    ) -> None:
        self._row = row
        self._rows = rows or []
        self.rowcount = rowcount

    async def fetchone(self) -> dict[str, Any] | None:
        return self._row

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeCleanupPublishConn:
    """In-memory async PostgreSQL stub supporting worker publish and cleanup guard."""

    def __init__(
        self,
        *,
        accounts: list[dict[str, Any]] | None = None,
        posts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts: dict[UUID, dict[str, Any]] = {
            acc["id"]: dict(acc) for acc in (accounts or [])
        }
        self.posts: dict[UUID, dict[str, Any]] = {
            post["id"]: dict(post) for post in (posts or [])
        }
        self.attempts: list[dict[str, Any]] = []

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(
        self,
        query: str,
        params: tuple[Any, ...] | None = None,
    ) -> _FakeCursor:
        normalized = " ".join(query.split())

        if normalized.startswith("WITH candidate AS"):
            assert params is not None
            post = self.posts.get(params[0])
            if (
                post is None
                or post["status"] != "scheduled"
                or post["published_media_id"] is not None
            ):
                return _FakeCursor(row=None)
            post["status"] = "processing"
            post["updated_at"] = datetime.now(UTC)
            account = self.accounts[post["account_id"]]
            return _FakeCursor(
                row={
                    "id": post["id"],
                    "account_id": post["account_id"],
                    "media_url": post["media_url"],
                    "caption": post["caption"],
                    "scheduled_at": post["scheduled_at"],
                    "status": post["status"],
                    "published_media_id": post["published_media_id"],
                    "ig_user_id": account["ig_user_id"],
                    "access_token_enc": account["access_token_enc"],
                    "token_expires_at": account["token_expires_at"],
                }
            )

        if normalized.startswith("INSERT INTO publish_attempts"):
            assert params is not None
            post_id, container_id, status_code, error = params
            row = {
                "id": uuid4(),
                "post_id": post_id,
                "container_id": container_id,
                "status_code": status_code,
                "error": error,
                "tried_at": datetime.now(UTC),
            }
            self.attempts.append(row)
            return _FakeCursor(row=dict(row))

        if "SET status = 'published'" in normalized:
            assert params is not None
            published_media_id, permalink, post_id = params
            post = self.posts.get(post_id)
            if post is None or post["published_media_id"] is not None:
                return _FakeCursor(rowcount=0)
            post["status"] = "published"
            post["published_media_id"] = published_media_id
            post["permalink"] = permalink
            post["updated_at"] = datetime.now(UTC)
            return _FakeCursor(rowcount=1)

        if normalized.startswith("SELECT 1 AS in_use FROM scheduled_posts"):
            assert params is not None
            media_url, exclude_post_id = params
            in_use = any(
                post["media_url"] == media_url
                and post["id"] != exclude_post_id
                and post["status"] in {"scheduled", "processing"}
                for post in self.posts.values()
            )
            return _FakeCursor(row={"in_use": 1} if in_use else None)

        raise AssertionError(f"Unexpected SQL executed in fake cleanup connection: {normalized}")


class _StubS3Client:
    """In-memory stub simulating boto3 S3 copy_object and delete_object."""

    def __init__(
        self,
        *,
        initial_keys: set[str] | None = None,
        fail_on_delete: bool = False,
    ) -> None:
        self.keys: set[str] = set(initial_keys or set())
        self.fail_on_delete = fail_on_delete
        self.deleted: list[tuple[str, str]] = []
        self.copied: list[tuple[str, dict[str, str], str]] = []

    def copy_object(
        self,
        *,
        Bucket: str,
        CopySource: dict[str, str],
        Key: str,
    ) -> None:
        self.copied.append((Bucket, CopySource, Key))
        self.keys.discard(CopySource["Key"])
        self.keys.add(Key)

    def delete_object(self, *, Bucket: str, Key: str) -> None:
        if self.fail_on_delete:
            raise ClientError(
                {"Error": {"Code": "InternalError", "Message": "S3 delete failed"}},
                "DeleteObject",
            )
        self.deleted.append((Bucket, Key))
        self.keys.discard(Key)


def _sample_mp4_bytes() -> bytes:
    return b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2avc1mp41" + (b"\x00" * 32)


def _cleanup_settings(
    *,
    storage_backend: Literal["s3", "local"] = "local",
    media_cleanup_policy: Literal["none", "delete", "archive"] = "none",
    local_media_dir: str = "./media",
    local_media_public_base_url: str = "https://tunnel.example.com/media/files",
    s3_public_base_url: str = "https://cdn.example.com/postqueue-media",
) -> Settings:
    return Settings(
        app_env="test",
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=generate_encryption_key(),
        meta_app_id="meta_app_123",
        meta_app_secret="meta_secret_456",
        meta_redirect_uri="http://localhost:8000/auth/instagram/callback",
        meta_api_version="v22.0",
        storage_backend=storage_backend,
        local_media_dir=local_media_dir,
        local_media_public_base_url=local_media_public_base_url,
        media_cleanup_policy=media_cleanup_policy,
        s3_public_base_url=s3_public_base_url,
        s3_bucket="postqueue-media",
        s3_access_key_id="minioadmin",
        s3_secret_access_key="minioadmin123",
        publish_poll_interval_seconds=0,
        publish_max_poll_attempts=2,
    )


def _seed_account_and_post(
    settings: Settings,
    *,
    media_url: str,
    status_value: str = "scheduled",
) -> tuple[dict[str, Any], dict[str, Any]]:
    now = datetime.now(UTC)
    key = settings.token_encryption_key.get_secret_value()
    account = {
        "id": uuid4(),
        "ig_user_id": "17841400000077",
        "username": "ai_reels_creator",
        "account_type": "creator",
        "access_token_enc": encrypt_token("IGAA_live_cleanup_token_123", key),
        "token_expires_at": now + timedelta(days=30),
    }
    post = {
        "id": uuid4(),
        "account_id": account["id"],
        "media_url": media_url,
        "caption": "AI cuts",
        "scheduled_at": now - timedelta(minutes=1),
        "status": status_value,
        "published_media_id": None,
        "permalink": None,
        "created_at": now - timedelta(hours=1),
        "updated_at": now - timedelta(hours=1),
    }
    return account, post


def _mock_meta_client(settings: Settings) -> MetaInstagramClient:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_cleanup_1"})
        if path.endswith("/cnt_cleanup_1"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "ig_media_cleanup_1"})
        if path.endswith("/ig_media_cleanup_1"):
            return httpx.Response(
                200,
                json={"permalink": "https://www.instagram.com/reel/Cleanup1/"},
            )
        return httpx.Response(404)

    return MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )


@pytest.mark.asyncio
async def test_cleanup_policy_none_leaves_media_untouched(tmp_path: Path) -> None:
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    video = media_dir / "keep_me.mp4"
    video.write_bytes(_sample_mp4_bytes())

    settings = _cleanup_settings(
        storage_backend="local",
        media_cleanup_policy="none",
        local_media_dir=str(media_dir),
    )
    account, post = _seed_account_and_post(
        settings,
        media_url="https://tunnel.example.com/media/files/keep_me.mp4",
    )
    fake_conn = _FakeCleanupPublishConn(accounts=[account], posts=[post])

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=_mock_meta_client(settings),
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert result.status == "published"
    assert result.cleanup_status == "skipped"
    assert video.is_file()
    assert not (media_dir / "published").exists()


@pytest.mark.asyncio
async def test_local_cleanup_archive_moves_video_and_sidecar_to_published_dir(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "media"
    sub_dir = media_dir / "week1"
    sub_dir.mkdir(parents=True)
    video = sub_dir / "clip 01.mp4"
    sidecar = sub_dir / "clip 01.txt"
    video.write_bytes(_sample_mp4_bytes())
    sidecar.write_text("Caption 01", encoding="utf-8")

    # Pre-create target to exercise collision-safe renaming
    collision_dir = media_dir / "published" / "week1"
    collision_dir.mkdir(parents=True)
    (collision_dir / "clip 01.mp4").write_bytes(_sample_mp4_bytes())

    settings = _cleanup_settings(
        storage_backend="local",
        media_cleanup_policy="archive",
        local_media_dir=str(media_dir),
    )
    local_storage = LocalMediaStorage(
        root_dir=media_dir,
        public_base_url=settings.local_media_public_base_url,
    )
    account, post = _seed_account_and_post(
        settings,
        media_url=local_storage.build_public_url("week1/clip 01.mp4"),
    )
    fake_conn = _FakeCleanupPublishConn(accounts=[account], posts=[post])

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=_mock_meta_client(settings),
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert result.status == "published"
    assert result.cleanup_status == "archived"
    assert not video.exists()
    assert not sidecar.exists()

    archived_videos = list(collision_dir.glob("clip 01*.mp4"))
    archived_sidecars = list(collision_dir.glob("clip 01*.txt"))
    assert len(archived_videos) == 2
    assert len(archived_sidecars) == 1

    remaining_unarchived = local_storage.list_videos(
        allowed_extensions=ALLOWED_EXTENSION_TO_MIME,
        exclude_top_dirs=frozenset({"published"}),
    )
    assert remaining_unarchived == []


@pytest.mark.asyncio
async def test_local_cleanup_delete_removes_video_and_sidecar(tmp_path: Path) -> None:
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    video = media_dir / "delete_me.mov"
    sidecar = media_dir / "delete_me.txt"
    video.write_bytes(_sample_mp4_bytes())
    sidecar.write_text("Remove caption too", encoding="utf-8")

    settings = _cleanup_settings(
        storage_backend="local",
        media_cleanup_policy="delete",
        local_media_dir=str(media_dir),
    )
    account, post = _seed_account_and_post(
        settings,
        media_url="https://tunnel.example.com/media/files/delete_me.mov",
    )
    fake_conn = _FakeCleanupPublishConn(accounts=[account], posts=[post])

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=_mock_meta_client(settings),
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert result.status == "published"
    assert result.cleanup_status == "deleted"
    assert not video.exists()
    assert not sidecar.exists()


@pytest.mark.asyncio
async def test_s3_cleanup_delete_and_archive_and_external_url_skip() -> None:
    s3_client = _StubS3Client(
        initial_keys={"reels/2026/12/15/one.mp4", "reels/2026/12/15/two.mp4"}
    )
    settings_delete = _cleanup_settings(
        storage_backend="s3",
        media_cleanup_policy="delete",
    )
    s3_storage = S3MediaStorage(
        endpoint_url="http://minio:9000",
        public_base_url=settings_delete.s3_public_base_url,
        bucket=settings_delete.s3_bucket,
        region="us-east-1",
        access_key_id="minioadmin",
        secret_access_key="minioadmin123",
        s3_client=s3_client,
    )
    account, post_delete = _seed_account_and_post(
        settings_delete,
        media_url="https://cdn.example.com/postqueue-media/reels/2026/12/15/one.mp4",
    )
    fake_conn = _FakeCleanupPublishConn(accounts=[account], posts=[post_delete])

    res_delete = await publish_post_async(
        post_id=post_delete["id"],
        settings=settings_delete,
        meta_client=_mock_meta_client(settings_delete),
        conn=fake_conn,  # type: ignore[arg-type]
        media_storage=s3_storage,
    )
    assert res_delete.status == "published"
    assert res_delete.cleanup_status == "deleted"
    assert "reels/2026/12/15/one.mp4" not in s3_client.keys

    settings_archive = _cleanup_settings(
        storage_backend="s3",
        media_cleanup_policy="archive",
    )
    res_archive = await cleanup_published_media_async(
        fake_conn,  # type: ignore[arg-type]
        post_id=uuid4(),
        media_url="https://cdn.example.com/postqueue-media/reels/2026/12/15/two.mp4",
        settings=settings_archive,
        storage=s3_storage,
    )
    assert res_archive == "archived"
    assert "published/reels/2026/12/15/two.mp4" in s3_client.keys
    assert "reels/2026/12/15/two.mp4" not in s3_client.keys

    res_external = await cleanup_published_media_async(
        fake_conn,  # type: ignore[arg-type]
        post_id=uuid4(),
        media_url="https://other-host.example.com/external.mp4",
        settings=settings_delete,
        storage=s3_storage,
    )
    assert res_external == "skipped"


@pytest.mark.asyncio
async def test_cleanup_skips_when_another_pending_post_uses_same_media_url(
    tmp_path: Path,
) -> None:
    media_dir = tmp_path / "media"
    media_dir.mkdir(parents=True)
    video = media_dir / "shared.mp4"
    video.write_bytes(_sample_mp4_bytes())

    shared_url = "https://tunnel.example.com/media/files/shared.mp4"
    settings = _cleanup_settings(
        storage_backend="local",
        media_cleanup_policy="delete",
        local_media_dir=str(media_dir),
    )
    account, first_post = _seed_account_and_post(settings, media_url=shared_url)
    _, second_pending_post = _seed_account_and_post(
        settings,
        media_url=shared_url,
        status_value="scheduled",
    )
    fake_conn = _FakeCleanupPublishConn(
        accounts=[account],
        posts=[first_post, second_pending_post],
    )

    result = await publish_post_async(
        post_id=first_post["id"],
        settings=settings,
        meta_client=_mock_meta_client(settings),
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert result.status == "published"
    assert result.cleanup_status == "skipped"
    assert video.is_file()


@pytest.mark.asyncio
async def test_cleanup_failure_never_marks_published_post_as_failed() -> None:
    s3_client = _StubS3Client(
        initial_keys={"reels/2026/12/15/fail.mp4"},
        fail_on_delete=True,
    )
    settings = _cleanup_settings(
        storage_backend="s3",
        media_cleanup_policy="delete",
    )
    s3_storage = S3MediaStorage(
        endpoint_url="http://minio:9000",
        public_base_url=settings.s3_public_base_url,
        bucket=settings.s3_bucket,
        region="us-east-1",
        access_key_id="minioadmin",
        secret_access_key="minioadmin123",
        s3_client=s3_client,
    )
    account, post = _seed_account_and_post(
        settings,
        media_url="https://cdn.example.com/postqueue-media/reels/2026/12/15/fail.mp4",
    )
    fake_conn = _FakeCleanupPublishConn(accounts=[account], posts=[post])

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=_mock_meta_client(settings),
        conn=fake_conn,  # type: ignore[arg-type]
        media_storage=s3_storage,
    )

    assert result.status == "published"
    assert result.published_media_id == "ig_media_cleanup_1"
    assert result.cleanup_status == "failed"
    assert fake_conn.posts[post["id"]]["status"] == "published"


@pytest.mark.asyncio
async def test_has_other_pending_posts_for_media_url_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)
    enc_key = generate_encryption_key()
    ig_user_id = f"test_cleanup_ig_{uuid4().hex[:8]}"

    async with await psycopg.AsyncConnection.connect(
        test_db_url,
        autocommit=True,
        row_factory=psycopg.rows.dict_row,
    ) as conn:
        acc_cur = await conn.execute(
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
            (ig_user_id, "test_cleanup_user", encrypt_token("IGAA_pg_cleanup_token", enc_key)),
        )
        acc_row = await acc_cur.fetchone()
        assert acc_row is not None
        account_id = acc_row["id"]

        try:
            shared_url = f"https://cdn.example.com/cleanup/{uuid4().hex}/shared.mp4"
            p1_cur = await conn.execute(
                """
                INSERT INTO scheduled_posts (account_id, media_url, caption, scheduled_at, status)
                VALUES (%s, %s, 'Post 1', NOW() + INTERVAL '1 hour', 'published')
                RETURNING id
                """,
                (account_id, shared_url),
            )
            p1_row = await p1_cur.fetchone()
            assert p1_row is not None
            post_1_id = p1_row["id"]

            assert (
                await has_other_pending_posts_for_media_url(
                    conn,
                    media_url=shared_url,
                    exclude_post_id=post_1_id,
                )
                is False
            )

            p2_cur = await conn.execute(
                """
                INSERT INTO scheduled_posts (account_id, media_url, caption, scheduled_at, status)
                VALUES (%s, %s, 'Post 2', NOW() + INTERVAL '2 hours', 'scheduled')
                RETURNING id
                """,
                (account_id, shared_url),
            )
            p2_row = await p2_cur.fetchone()
            assert p2_row is not None

            assert (
                await has_other_pending_posts_for_media_url(
                    conn,
                    media_url=shared_url,
                    exclude_post_id=post_1_id,
                )
                is True
            )
        finally:
            await conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
