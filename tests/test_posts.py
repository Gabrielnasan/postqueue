"""Scheduled Reel posts API, validation, error visibility, and Postgres tests."""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.db import apply_migrations_async, get_db_conn
from app.main import create_app
from app.posts import (
    MAX_CAPTION_LENGTH,
    cancel_scheduled_post,
    create_scheduled_post,
    get_publish_dispatcher,
    list_publish_attempts,
    list_scheduled_posts,
    prepare_post_for_immediate_publish,
)
from app.security import encrypt_token, generate_encryption_key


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


class _FakePostsConn:
    """In-memory async PostgreSQL stub for scheduled_posts and publish_attempts."""

    def __init__(
        self,
        *,
        account_ids: set[UUID] | None = None,
        posts: list[dict[str, Any]] | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.account_ids: set[UUID] = set(account_ids or set())
        self.posts: dict[UUID, dict[str, Any]] = {
            post["id"]: dict(post) for post in (posts or [])
        }
        self.attempts: list[dict[str, Any]] = [dict(a) for a in (attempts or [])]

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
            exists = params[0] in self.account_ids
            return _FakeCursor(row={"ok": 1} if exists else None)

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
            self.posts[row["id"]] = row
            return _FakeCursor(row=dict(row))

        if "LEFT JOIN LATERAL" in normalized:
            assert params is not None
            status_filter, _, account_id, _, limit, offset = params
            matching = [
                post
                for post in self.posts.values()
                if (status_filter is None or post["status"] == status_filter)
                and (account_id is None or post["account_id"] == account_id)
            ]
            matching.sort(key=lambda item: item["created_at"], reverse=True)
            matching.sort(key=lambda item: item["scheduled_at"])
            sliced = matching[offset : offset + limit]
            enriched: list[dict[str, Any]] = []
            for post in sliced:
                post_attempts = sorted(
                    (a for a in self.attempts if a["post_id"] == post["id"]),
                    key=lambda item: item["tried_at"],
                    reverse=True,
                )
                latest = post_attempts[0] if post_attempts else None
                enriched.append(
                    {
                        **post,
                        "latest_attempt_status_code": latest["status_code"] if latest else None,
                        "latest_attempt_error": latest["error"] if latest else None,
                        "latest_attempt_at": latest["tried_at"] if latest else None,
                    }
                )
            return _FakeCursor(rows=enriched)

        if "FROM scheduled_posts WHERE id = %s" in normalized:
            assert params is not None
            row = self.posts.get(params[0])
            return _FakeCursor(row=dict(row) if row is not None else None)

        if "FROM publish_attempts WHERE post_id = %s" in normalized:
            assert params is not None
            post_attempts = sorted(
                (dict(a) for a in self.attempts if a["post_id"] == params[0]),
                key=lambda item: item["tried_at"],
                reverse=True,
            )
            return _FakeCursor(rows=post_attempts)

        if "SET status = 'cancelled'" in normalized:
            assert params is not None
            row = self.posts.get(params[0])
            if row is None or row["status"] != "scheduled":
                return _FakeCursor(row=None)
            row["status"] = "cancelled"
            row["updated_at"] = datetime.now(UTC)
            return _FakeCursor(row=dict(row))

        if "SET status = 'scheduled', scheduled_at = NOW()" in normalized:
            assert params is not None
            row = self.posts.get(params[0])
            if (
                row is None
                or row["status"] not in {"scheduled", "failed"}
                or row["published_media_id"] is not None
            ):
                return _FakeCursor(row=None)
            now = datetime.now(UTC)
            row["status"] = "scheduled"
            row["scheduled_at"] = now
            row["updated_at"] = now
            return _FakeCursor(row=dict(row))

        raise AssertionError(f"Unexpected SQL executed in fake connection: {normalized}")


def _posts_settings(*, app_env: str = "test") -> Settings:
    return Settings(
        app_env=app_env,
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=generate_encryption_key(),
    )


def _build_post_row(
    *,
    account_id: UUID,
    status_value: str = "scheduled",
    scheduled_at: datetime | None = None,
    published_media_id: str | None = None,
    permalink: str | None = None,
) -> dict[str, Any]:
    now = datetime.now(UTC)
    return {
        "id": uuid4(),
        "account_id": account_id,
        "media_url": "https://cdn.example.com/reels/clip.mp4",
        "caption": "AI short clip",
        "scheduled_at": scheduled_at or (now + timedelta(hours=2)),
        "status": status_value,
        "published_media_id": published_media_id,
        "permalink": permalink,
        "created_at": now,
        "updated_at": now,
    }


def _make_client(
    monkeypatch: pytest.MonkeyPatch,
    fake_conn: _FakePostsConn,
    *,
    app_env: str = "test",
    dispatcher: Any = None,
) -> TestClient:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())

    async def override_db_conn() -> AsyncIterator[_FakePostsConn]:
        yield fake_conn

    application = create_app(_posts_settings(app_env=app_env))
    application.dependency_overrides[get_db_conn] = override_db_conn
    if dispatcher is not None:
        application.dependency_overrides[get_publish_dispatcher] = lambda: dispatcher
    return TestClient(application)


def test_create_post_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    account_id = uuid4()
    fake_conn = _FakePostsConn(account_ids={account_id})
    scheduled_at = datetime.now(UTC) + timedelta(hours=3)
    max_caption = "a" * MAX_CAPTION_LENGTH

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": "https://cdn.example.com/videos/reel-01.mp4",
                "caption": max_caption,
                "scheduled_at": scheduled_at.isoformat(),
            },
        )

    assert resp.status_code == 201
    body = resp.json()
    assert UUID(body["id"])
    assert body["account_id"] == str(account_id)
    assert body["media_url"] == "https://cdn.example.com/videos/reel-01.mp4"
    assert body["caption"] == max_caption
    assert body["status"] == "scheduled"
    assert body["published_media_id"] is None
    assert body["permalink"] is None
    assert body["latest_attempt_error"] is None


def test_create_post_rejects_unknown_account(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_conn = _FakePostsConn(account_ids=set())
    scheduled_at = datetime.now(UTC) + timedelta(hours=1)

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts",
            json={
                "account_id": str(uuid4()),
                "media_url": "https://cdn.example.com/videos/reel-01.mp4",
                "caption": "Test",
                "scheduled_at": scheduled_at.isoformat(),
            },
        )

    assert resp.status_code == 404
    assert resp.json()["detail"] == "Account not found"


def test_create_post_validation_caption_too_long(monkeypatch: pytest.MonkeyPatch) -> None:
    account_id = uuid4()
    fake_conn = _FakePostsConn(account_ids={account_id})
    scheduled_at = datetime.now(UTC) + timedelta(hours=1)

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": "https://cdn.example.com/videos/reel-01.mp4",
                "caption": "x" * (MAX_CAPTION_LENGTH + 1),
                "scheduled_at": scheduled_at.isoformat(),
            },
        )

    assert resp.status_code == 422
    assert fake_conn.posts == {}


def test_create_post_validation_past_and_naive_scheduled_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    fake_conn = _FakePostsConn(account_ids={account_id})

    with _make_client(monkeypatch, fake_conn) as client:
        past_resp = client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": "https://cdn.example.com/videos/reel-01.mp4",
                "caption": "Past time",
                "scheduled_at": (datetime.now(UTC) - timedelta(minutes=5)).isoformat(),
            },
        )
        naive_resp = client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": "https://cdn.example.com/videos/reel-01.mp4",
                "caption": "Naive time",
                "scheduled_at": "2030-01-01T12:00:00",
            },
        )

    assert past_resp.status_code == 422
    assert naive_resp.status_code == 422
    assert fake_conn.posts == {}


@pytest.mark.parametrize(
    "bad_url",
    [
        "not-a-url",
        "ftp://cdn.example.com/reel.mp4",
        "https://drive.google.com/file/d/123456/view",
        "https://www.dropbox.com/s/abcdef/reel.mp4",
        "https://wetransfer.com/downloads/12345",
        "https://we.tl/t-abc123",
    ],
)
def test_create_post_validation_invalid_and_non_public_media_urls(
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    account_id = uuid4()
    fake_conn = _FakePostsConn(account_ids={account_id})
    scheduled_at = datetime.now(UTC) + timedelta(hours=1)

    with _make_client(monkeypatch, fake_conn) as client:
        resp = client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": bad_url,
                "caption": "Invalid URL",
                "scheduled_at": scheduled_at.isoformat(),
            },
        )
    assert resp.status_code == 422

    with _make_client(monkeypatch, fake_conn, app_env="production") as prod_client:
        http_prod_resp = prod_client.post(
            "/posts",
            json={
                "account_id": str(account_id),
                "media_url": "http://cdn.example.com/reel.mp4",
                "caption": "HTTP in prod",
                "scheduled_at": scheduled_at.isoformat(),
            },
        )
    assert http_prod_resp.status_code == 422


def test_list_posts_filters_by_status_and_exposes_latest_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    scheduled_post = _build_post_row(account_id=account_id, status_value="scheduled")
    failed_post = _build_post_row(account_id=account_id, status_value="failed")
    now = datetime.now(UTC)
    attempts = [
        {
            "id": uuid4(),
            "post_id": failed_post["id"],
            "container_id": "cnt_old",
            "status_code": "IN_PROGRESS",
            "error": None,
            "tried_at": now - timedelta(minutes=2),
        },
        {
            "id": uuid4(),
            "post_id": failed_post["id"],
            "container_id": "cnt_fail",
            "status_code": "ERROR",
            "error": "Video codec must be H.264",
            "tried_at": now - timedelta(minutes=1),
        },
    ]
    fake_conn = _FakePostsConn(
        account_ids={account_id},
        posts=[scheduled_post, failed_post],
        attempts=attempts,
    )

    with _make_client(monkeypatch, fake_conn) as client:
        all_resp = client.get("/posts")
        failed_resp = client.get("/posts", params={"status": "failed"})
        scheduled_resp = client.get("/posts", params={"status": "scheduled"})
        invalid_resp = client.get("/posts", params={"status": "bogus"})

    assert all_resp.status_code == 200
    assert len(all_resp.json()) == 2

    assert failed_resp.status_code == 200
    failed_items = failed_resp.json()
    assert len(failed_items) == 1
    assert failed_items[0]["id"] == str(failed_post["id"])
    assert failed_items[0]["latest_attempt_status_code"] == "ERROR"
    assert failed_items[0]["latest_attempt_error"] == "Video codec must be H.264"

    assert scheduled_resp.status_code == 200
    scheduled_items = scheduled_resp.json()
    assert len(scheduled_items) == 1
    assert scheduled_items[0]["id"] == str(scheduled_post["id"])
    assert scheduled_items[0]["latest_attempt_error"] is None

    assert invalid_resp.status_code == 422


def test_get_post_detail_includes_publish_attempts_and_404_when_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    failed_post = _build_post_row(account_id=account_id, status_value="failed")
    now = datetime.now(UTC)
    attempts = [
        {
            "id": uuid4(),
            "post_id": failed_post["id"],
            "container_id": "cnt_1",
            "status_code": "IN_PROGRESS",
            "error": None,
            "tried_at": now - timedelta(minutes=3),
        },
        {
            "id": uuid4(),
            "post_id": failed_post["id"],
            "container_id": "cnt_1",
            "status_code": "EXPIRED",
            "error": "Container expired before publish",
            "tried_at": now - timedelta(minutes=1),
        },
    ]
    fake_conn = _FakePostsConn(
        account_ids={account_id},
        posts=[failed_post],
        attempts=attempts,
    )

    with _make_client(monkeypatch, fake_conn) as client:
        detail_resp = client.get(f"/posts/{failed_post['id']}")
        missing_resp = client.get(f"/posts/{uuid4()}")

    assert detail_resp.status_code == 200
    body = detail_resp.json()
    assert body["id"] == str(failed_post["id"])
    assert body["latest_attempt_status_code"] == "EXPIRED"
    assert body["latest_attempt_error"] == "Container expired before publish"
    assert [a["status_code"] for a in body["attempts"]] == ["EXPIRED", "IN_PROGRESS"]

    assert missing_resp.status_code == 404
    assert missing_resp.json()["detail"] == "Post not found"


def test_cancel_post_transitions_scheduled_to_cancelled_and_blocks_other_statuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    scheduled_post = _build_post_row(account_id=account_id, status_value="scheduled")
    published_post = _build_post_row(
        account_id=account_id,
        status_value="published",
        published_media_id="ig_media_1",
        permalink="https://www.instagram.com/reel/abc/",
    )
    processing_post = _build_post_row(account_id=account_id, status_value="processing")
    failed_post = _build_post_row(account_id=account_id, status_value="failed")
    cancelled_post = _build_post_row(account_id=account_id, status_value="cancelled")

    fake_conn = _FakePostsConn(
        account_ids={account_id},
        posts=[scheduled_post, published_post, processing_post, failed_post, cancelled_post],
    )

    with _make_client(monkeypatch, fake_conn) as client:
        ok_resp = client.post(f"/posts/{scheduled_post['id']}/cancel")
        assert ok_resp.status_code == 200
        assert ok_resp.json()["status"] == "cancelled"

        for blocked in (published_post, processing_post, failed_post, cancelled_post):
            conflict_resp = client.post(f"/posts/{blocked['id']}/cancel")
            assert conflict_resp.status_code == 409

        missing_resp = client.post(f"/posts/{uuid4()}/cancel")
        assert missing_resp.status_code == 404


def test_publish_now_enqueues_scheduled_and_failed_posts_via_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    scheduled_post = _build_post_row(
        account_id=account_id,
        status_value="scheduled",
        scheduled_at=datetime.now(UTC) + timedelta(days=2),
    )
    failed_post = _build_post_row(account_id=account_id, status_value="failed")
    fake_conn = _FakePostsConn(
        account_ids={account_id},
        posts=[scheduled_post, failed_post],
    )
    dispatched_ids: list[UUID] = []

    with _make_client(
        monkeypatch,
        fake_conn,
        dispatcher=dispatched_ids.append,
    ) as client:
        resp_scheduled = client.post(f"/posts/{scheduled_post['id']}/publish-now")
        resp_failed = client.post(f"/posts/{failed_post['id']}/publish-now")

    assert resp_scheduled.status_code == 202
    assert resp_scheduled.json()["enqueued"] is True
    assert resp_scheduled.json()["post"]["status"] == "scheduled"

    assert resp_failed.status_code == 202
    assert resp_failed.json()["enqueued"] is True
    assert resp_failed.json()["post"]["status"] == "scheduled"

    assert dispatched_ids == [scheduled_post["id"], failed_post["id"]]


def test_publish_now_handles_broker_failure_gracefully(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    scheduled_post = _build_post_row(account_id=account_id, status_value="scheduled")
    fake_conn = _FakePostsConn(account_ids={account_id}, posts=[scheduled_post])

    def failing_dispatcher(_post_id: UUID) -> None:
        raise RuntimeError("Redis connection refused")

    with _make_client(monkeypatch, fake_conn, dispatcher=failing_dispatcher) as client:
        resp = client.post(f"/posts/{scheduled_post['id']}/publish-now")

    assert resp.status_code == 202
    assert resp.json()["enqueued"] is False
    assert resp.json()["post"]["status"] == "scheduled"


def test_publish_now_never_republishes_published_or_processing_or_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    account_id = uuid4()
    published_post = _build_post_row(
        account_id=account_id,
        status_value="published",
        published_media_id="ig_media_999",
        permalink="https://www.instagram.com/reel/xyz/",
    )
    stale_status_with_media_id = _build_post_row(
        account_id=account_id,
        status_value="failed",
        published_media_id="ig_media_already_live",
    )
    processing_post = _build_post_row(account_id=account_id, status_value="processing")
    cancelled_post = _build_post_row(account_id=account_id, status_value="cancelled")

    fake_conn = _FakePostsConn(
        account_ids={account_id},
        posts=[
            published_post,
            stale_status_with_media_id,
            processing_post,
            cancelled_post,
        ],
    )
    dispatched_ids: list[UUID] = []

    with _make_client(
        monkeypatch,
        fake_conn,
        dispatcher=dispatched_ids.append,
    ) as client:
        for post in (
            published_post,
            stale_status_with_media_id,
            processing_post,
            cancelled_post,
        ):
            resp = client.post(f"/posts/{post['id']}/publish-now")
            assert resp.status_code == 409

        missing_resp = client.post(f"/posts/{uuid4()}/publish-now")
        assert missing_resp.status_code == 404

    assert dispatched_ids == []


@pytest.mark.asyncio
async def test_posts_lifecycle_and_lateral_error_query_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)
    enc_key = generate_encryption_key()
    ig_user_id = f"test_posts_ig_{uuid4().hex[:8]}"

    async with await psycopg.AsyncConnection.connect(
        test_db_url,
        autocommit=True,
        row_factory=psycopg.rows.dict_row,
    ) as conn:
        account_cursor = await conn.execute(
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
            (ig_user_id, "test_posts_user", encrypt_token("IGAA_test_token_123", enc_key)),
        )
        account_row = await account_cursor.fetchone()
        assert account_row is not None
        account_id = account_row["id"]

        try:
            future_at = datetime.now(UTC) + timedelta(hours=2)
            created = await create_scheduled_post(
                conn,
                account_id=account_id,
                media_url="https://cdn.example.com/reels/pg-test.mp4",
                caption="Postgres test reel",
                scheduled_at=future_at,
            )
            post_id = created["id"]

            await conn.execute(
                """
                UPDATE scheduled_posts
                SET status = 'failed'
                WHERE id = %s
                """,
                (post_id,),
            )
            await conn.execute(
                """
                INSERT INTO publish_attempts (post_id, container_id, status_code, error, tried_at)
                VALUES
                    (%s, 'cnt_a', 'IN_PROGRESS', NULL, NOW() - INTERVAL '2 minutes'),
                    (%s, 'cnt_a', 'ERROR', 'Invalid video duration', NOW() - INTERVAL '1 minute')
                """,
                (post_id, post_id),
            )

            listed = await list_scheduled_posts(
                conn,
                status_filter="failed",
                account_id=account_id,
            )
            assert len(listed) == 1
            assert listed[0]["id"] == post_id
            assert listed[0]["latest_attempt_status_code"] == "ERROR"
            assert listed[0]["latest_attempt_error"] == "Invalid video duration"

            attempts = await list_publish_attempts(conn, post_id)
            assert [a["status_code"] for a in attempts] == ["ERROR", "IN_PROGRESS"]

            prepared = await prepare_post_for_immediate_publish(conn, post_id)
            assert prepared is not None
            assert prepared["status"] == "scheduled"

            cancelled = await cancel_scheduled_post(conn, post_id)
            assert cancelled is not None
            assert cancelled["status"] == "cancelled"

            await conn.execute(
                """
                UPDATE scheduled_posts
                SET status = 'published', published_media_id = 'ig_live_1'
                WHERE id = %s
                """,
                (post_id,),
            )
            assert await prepare_post_for_immediate_publish(conn, post_id) is None
        finally:
            await conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))
