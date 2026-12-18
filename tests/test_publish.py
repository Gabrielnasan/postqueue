"""Idempotent Reels publishing worker, Meta container lifecycle, and Postgres tests."""

import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from app.config import Settings
from app.db import apply_migrations_async
from app.logging import SecretRedactingFilter
from app.meta import MetaInstagramClient
from app.security import encrypt_token, generate_encryption_key
from app.storage import LocalMediaStorage
from worker.celery_app import attach_secret_redaction_to_logger, celery_app
from worker.publish import publish_post_async, sweep_due_posts_async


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


class _FakePublishConn:
    """In-memory async PostgreSQL stub for worker publishing and sweep queries."""

    def __init__(
        self,
        *,
        accounts: list[dict[str, Any]] | None = None,
        posts: list[dict[str, Any]] | None = None,
        attempts: list[dict[str, Any]] | None = None,
    ) -> None:
        self.accounts: dict[UUID, dict[str, Any]] = {
            acc["id"]: dict(acc) for acc in (accounts or [])
        }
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

        if normalized.startswith("SELECT id FROM scheduled_posts"):
            assert params is not None
            limit = params[0]
            now = datetime.now(UTC)
            due = [
                post
                for post in self.posts.values()
                if post["status"] == "scheduled"
                and post["scheduled_at"] <= now
                and post["published_media_id"] is None
            ]
            due.sort(key=lambda item: item["scheduled_at"])
            return _FakeCursor(rows=[{"id": post["id"]} for post in due[:limit]])

        if normalized.startswith("WITH candidate AS"):
            assert params is not None
            post_id = params[0]
            post = self.posts.get(post_id)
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
                    "auth_mode": account.get("auth_mode", "instagram_login"),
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

        if "SET status = 'failed'" in normalized:
            assert params is not None
            post_id = params[0]
            post = self.posts.get(post_id)
            if post is None or post["published_media_id"] is not None:
                return _FakeCursor(rowcount=0)
            post["status"] = "failed"
            post["updated_at"] = datetime.now(UTC)
            return _FakeCursor(rowcount=1)

        if "SET status = 'scheduled', scheduled_at = NOW() + make_interval" in normalized:
            assert params is not None
            backoff_seconds, post_id = params
            post = self.posts.get(post_id)
            if post is None or post["published_media_id"] is not None:
                return _FakeCursor(rowcount=0)
            now = datetime.now(UTC)
            post["status"] = "scheduled"
            post["scheduled_at"] = now + timedelta(seconds=backoff_seconds)
            post["updated_at"] = now
            return _FakeCursor(rowcount=1)

        raise AssertionError(f"Unexpected SQL executed in fake publish connection: {normalized}")


def _worker_settings(
    *,
    poll_interval: int = 1,
    max_poll_attempts: int = 5,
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
        publish_poll_interval_seconds=poll_interval,
        publish_max_poll_attempts=max_poll_attempts,
    )


def _seed_account_and_post(
    settings: Settings,
    *,
    plaintext_token: str = "IGAA_live_token_secret_12345",
    encrypted_token: str | None = None,
    token_expires_at: datetime | None = None,
    status_value: str = "scheduled",
    scheduled_at: datetime | None = None,
    published_media_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    now = datetime.now(UTC)
    key = settings.token_encryption_key.get_secret_value()
    account = {
        "id": uuid4(),
        "ig_user_id": "17841400000077",
        "username": "ai_reels_creator",
        "account_type": "creator",
        "access_token_enc": (
            encrypted_token if encrypted_token is not None else encrypt_token(plaintext_token, key)
        ),
        "token_expires_at": token_expires_at or (now + timedelta(days=30)),
    }
    post = {
        "id": uuid4(),
        "account_id": account["id"],
        "media_url": "https://cdn.example.com/reels/video-01.mp4",
        "caption": "AI cuts daily",
        "scheduled_at": scheduled_at or (now - timedelta(minutes=1)),
        "status": status_value,
        "published_media_id": published_media_id,
        "permalink": None,
        "created_at": now - timedelta(hours=1),
        "updated_at": now - timedelta(hours=1),
    }
    return account, post


@pytest.mark.asyncio
async def test_meta_client_publishing_endpoints_with_mock_transport() -> None:
    calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((request.method, path))

        if path == "/v22.0/17841400000077/content_publishing_limit":
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "quota_usage": 3,
                            "config": {"quota_total": 50, "quota_duration": 86400},
                        }
                    ]
                },
            )
        if path == "/v22.0/17841400000077/media":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["media_type"] == ["REELS"]
            assert form["video_url"] == ["https://cdn.example.com/reel.mp4"]
            assert form["caption"] == ["Hello Reels"]
            return httpx.Response(200, json={"id": "container_100"})
        if path == "/v22.0/container_100":
            return httpx.Response(200, json={"status_code": "FINISHED", "id": "container_100"})
        if path == "/v22.0/17841400000077/media_publish":
            form = parse_qs(request.content.decode("utf-8"))
            assert form["creation_id"] == ["container_100"]
            return httpx.Response(200, json={"id": "media_999"})
        if path == "/v22.0/media_999":
            return httpx.Response(
                200,
                json={"permalink": "https://www.instagram.com/reel/Cxyz123/"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id="app_1",
        app_secret="sec_1",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        transport=httpx.MockTransport(handler),
    )
    token = "IGAA_token_123"

    limit = await client.get_content_publishing_limit("17841400000077", token)
    assert limit.quota_usage == 3
    assert limit.quota_total == 50
    assert limit.remaining == 47
    assert limit.has_quota is True

    container_id = await client.create_reel_container(
        "17841400000077",
        token,
        video_url="https://cdn.example.com/reel.mp4",
        caption="Hello Reels",
    )
    assert container_id == "container_100"

    status = await client.get_container_status(container_id, token)
    assert status.status_code == "FINISHED"

    media_id = await client.publish_container("17841400000077", token, creation_id=container_id)
    assert media_id == "media_999"

    permalink = await client.get_media_permalink(media_id, token)
    assert permalink == "https://www.instagram.com/reel/Cxyz123/"
    assert len(calls) == 5


@pytest.mark.asyncio
async def test_publish_post_happy_path_polls_until_finished_and_saves_permalink(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    settings = _worker_settings(poll_interval=60, max_poll_attempts=5)
    account, post = _seed_account_and_post(
        settings,
        plaintext_token="IGAA_super_secret_token_987",
    )
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])
    poll_count = 0
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal poll_count
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_01"})
        if path.endswith("/cnt_01"):
            poll_count += 1
            code = "IN_PROGRESS" if poll_count == 1 else "FINISHED"
            return httpx.Response(200, json={"status_code": code})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "ig_media_555"})
        if path.endswith("/ig_media_555"):
            return httpx.Response(
                200,
                json={"permalink": "https://www.instagram.com/reel/Reel555/"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        sleep_fn=fake_sleep,
    )

    assert result.status == "published"
    assert result.published_media_id == "ig_media_555"
    assert result.permalink == "https://www.instagram.com/reel/Reel555/"
    assert sleep_calls == [60]

    stored_post = fake_conn.posts[post["id"]]
    assert stored_post["status"] == "published"
    assert stored_post["published_media_id"] == "ig_media_555"
    assert stored_post["permalink"] == "https://www.instagram.com/reel/Reel555/"
    assert [a["status_code"] for a in fake_conn.attempts] == [
        "IN_PROGRESS",
        "FINISHED",
        "PUBLISHED",
    ]
    assert "IGAA_super_secret_token_987" not in caplog.text
    assert "ai_reels_creator" not in caplog.text


@pytest.mark.asyncio
async def test_publish_post_is_idempotent_and_never_republishes_published_post() -> None:
    settings = _worker_settings()
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])
    meta_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal meta_calls
        meta_calls += 1
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_once"})
        if path.endswith("/cnt_once"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "ig_media_once"})
        if path.endswith("/ig_media_once"):
            return httpx.Response(
                200,
                json={"permalink": "https://www.instagram.com/reel/Once/"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    first = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
    )
    calls_after_first = meta_calls

    second = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert first.status == "published"
    assert second.status == "skipped"
    assert meta_calls == calls_after_first


@pytest.mark.asyncio
async def test_publish_post_container_error_schedules_retry_then_marks_failed() -> None:
    settings = _worker_settings()
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 2, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_err"})
        if path.endswith("/cnt_err"):
            return httpx.Response(
                200,
                json={"status_code": "ERROR", "status": "Unsupported audio codec"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    retry_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=0,
        max_retries=3,
    )
    assert retry_res.status == "retry_scheduled"
    assert retry_res.retry_countdown_seconds == 60
    assert fake_conn.posts[post["id"]]["status"] == "scheduled"
    assert fake_conn.attempts[-1]["status_code"] == "ERROR"
    assert fake_conn.attempts[-1]["error"] == "Unsupported audio codec"

    final_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=3,
        max_retries=3,
    )
    assert final_res.status == "failed"
    assert fake_conn.posts[post["id"]]["status"] == "failed"
    assert fake_conn.attempts[-1]["status_code"] == "ERROR"


@pytest.mark.asyncio
async def test_publish_post_container_expired_records_expired_and_handles_retry_and_failure() -> (
    None
):
    settings = _worker_settings()
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 2, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_exp"})
        if path.endswith("/cnt_exp"):
            return httpx.Response(
                200,
                json={"status_code": "EXPIRED", "status": "Container expired after 24h"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    retry_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=1,
        max_retries=3,
    )
    assert retry_res.status == "retry_scheduled"
    assert retry_res.retry_countdown_seconds == 120
    assert fake_conn.attempts[-1]["status_code"] == "EXPIRED"

    final_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=3,
        max_retries=3,
    )
    assert final_res.status == "failed"
    assert fake_conn.posts[post["id"]]["status"] == "failed"
    assert fake_conn.attempts[-1]["status_code"] == "EXPIRED"
    assert fake_conn.attempts[-1]["error"] == "Container expired after 24h"


@pytest.mark.asyncio
async def test_publish_post_poll_timeout_marks_failed_after_max_attempts() -> None:
    settings = _worker_settings(poll_interval=15, max_poll_attempts=3)
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])
    sleep_calls: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleep_calls.append(seconds)

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 1, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_slow"})
        if path.endswith("/cnt_slow"):
            return httpx.Response(200, json={"status_code": "IN_PROGRESS"})
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=0,
        max_retries=0,
        sleep_fn=fake_sleep,
    )

    assert res.status == "failed"
    assert sleep_calls == [15, 15]
    assert fake_conn.posts[post["id"]]["status"] == "failed"
    assert "Timed out" in (fake_conn.attempts[-1]["error"] or "")


@pytest.mark.asyncio
async def test_publish_post_respects_live_content_publishing_limit_quota() -> None:
    settings = _worker_settings()
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])
    created_container = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal created_container
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 50, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            created_container = True
            return httpx.Response(200, json={"id": "should_not_happen"})
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    retry_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=0,
        max_retries=3,
    )
    assert created_container is False
    assert retry_res.status == "retry_scheduled"
    assert "50/50" in (retry_res.error or "")

    failed_res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=3,
        max_retries=3,
    )
    assert created_container is False
    assert failed_res.status == "failed"
    assert fake_conn.posts[post["id"]]["status"] == "failed"


@pytest.mark.asyncio
async def test_publish_post_marks_published_even_if_permalink_fetch_fails() -> None:
    settings = _worker_settings()
    account, post = _seed_account_and_post(settings)
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
            )
        if path.endswith("/media"):
            return httpx.Response(200, json={"id": "cnt_ok"})
        if path.endswith("/cnt_ok"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "ig_live_900"})
        if path.endswith("/ig_live_900"):
            return httpx.Response(500, json={"error": {"message": "Temporary Meta error"}})
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    res = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert res.status == "published"
    assert res.published_media_id == "ig_live_900"
    assert res.permalink is None
    assert fake_conn.posts[post["id"]]["status"] == "published"
    assert fake_conn.posts[post["id"]]["published_media_id"] == "ig_live_900"
    assert fake_conn.attempts[-1]["status_code"] == "PUBLISHED"


@pytest.mark.asyncio
async def test_publish_post_fails_without_retry_on_expired_token_or_decryption_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    settings = _worker_settings()
    expired_account, expired_post = _seed_account_and_post(
        settings,
        token_expires_at=datetime.now(UTC) - timedelta(hours=1),
    )
    bad_cipher_account, bad_cipher_post = _seed_account_and_post(
        settings,
        encrypted_token="not_valid_fernet_ciphertext",
    )
    fake_conn = _FakePublishConn(
        accounts=[expired_account, bad_cipher_account],
        posts=[expired_post, bad_cipher_post],
    )
    meta_called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal meta_called
        meta_called = True
        return httpx.Response(500)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(handler),
    )

    expired_res = await publish_post_async(
        post_id=expired_post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=0,
        max_retries=3,
    )
    bad_cipher_res = await publish_post_async(
        post_id=bad_cipher_post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=0,
        max_retries=3,
    )

    assert meta_called is False
    assert expired_res.status == "failed"
    assert bad_cipher_res.status == "failed"
    assert fake_conn.posts[expired_post["id"]]["status"] == "failed"
    assert fake_conn.posts[bad_cipher_post["id"]]["status"] == "failed"
    assert "not_valid_fernet_ciphertext" not in caplog.text


@pytest.mark.asyncio
async def test_sweep_due_posts_dispatches_only_due_scheduled_unpublished_posts() -> None:
    settings = _worker_settings()
    account, due_post = _seed_account_and_post(settings, status_value="scheduled")
    _, future_post = _seed_account_and_post(
        settings,
        status_value="scheduled",
        scheduled_at=datetime.now(UTC) + timedelta(hours=2),
    )
    _, published_post = _seed_account_and_post(
        settings,
        status_value="published",
        published_media_id="ig_done",
    )
    _, stale_scheduled_with_media = _seed_account_and_post(
        settings,
        status_value="scheduled",
        published_media_id="ig_already_done",
    )
    _, failed_post = _seed_account_and_post(settings, status_value="failed")
    _, cancelled_post = _seed_account_and_post(settings, status_value="cancelled")

    fake_conn = _FakePublishConn(
        accounts=[account],
        posts=[
            due_post,
            future_post,
            published_post,
            stale_scheduled_with_media,
            failed_post,
            cancelled_post,
        ],
    )
    dispatched: list[UUID] = []

    summary = await sweep_due_posts_async(
        settings=settings,
        dispatch=dispatched.append,
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert summary == {"dispatched": 1}
    assert dispatched == [due_post["id"]]


def test_celery_beat_schedule_includes_publish_sweep_and_token_refresh() -> None:
    schedule = celery_app.conf.beat_schedule
    assert "sweep-due-scheduled-posts" in schedule
    assert schedule["sweep-due-scheduled-posts"]["task"] == "worker.publish.sweep_due_posts"
    assert schedule["sweep-due-scheduled-posts"]["schedule"] == 60.0
    assert "refresh-expiring-instagram-tokens" in schedule
    assert schedule["refresh-expiring-instagram-tokens"]["task"] == (
        "worker.tokens.refresh_expiring_tokens"
    )


@pytest.mark.asyncio
async def test_worker_publish_claim_idempotency_and_attempts_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)
    settings = _worker_settings(poll_interval=0, max_poll_attempts=2)
    key = settings.token_encryption_key.get_secret_value()
    ig_user_id = f"test_worker_ig_{uuid4().hex[:8]}"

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
            (ig_user_id, "test_worker_user", encrypt_token("IGAA_pg_worker_token", key)),
        )
        account_row = await account_cursor.fetchone()
        assert account_row is not None
        account_id = account_row["id"]

        try:
            post_cursor = await conn.execute(
                """
                INSERT INTO scheduled_posts (account_id, media_url, caption, scheduled_at, status)
                VALUES (%s, %s, %s, NOW() - INTERVAL '1 minute', 'scheduled')
                RETURNING id
                """,
                (account_id, "https://cdn.example.com/reels/pg-worker.mp4", "PG worker test"),
            )
            post_row = await post_cursor.fetchone()
            assert post_row is not None
            post_id = post_row["id"]

            meta_requests = 0

            def handler(request: httpx.Request) -> httpx.Response:
                nonlocal meta_requests
                meta_requests += 1
                path = request.url.path
                if path.endswith("/content_publishing_limit"):
                    return httpx.Response(
                        200,
                        json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
                    )
                if path.endswith("/media"):
                    return httpx.Response(200, json={"id": "pg_cnt_1"})
                if path.endswith("/pg_cnt_1"):
                    return httpx.Response(200, json={"status_code": "FINISHED"})
                if path.endswith("/media_publish"):
                    return httpx.Response(200, json={"id": "pg_media_1"})
                if path.endswith("/pg_media_1"):
                    return httpx.Response(
                        200,
                        json={"permalink": "https://www.instagram.com/reel/PgLive1/"},
                    )
                return httpx.Response(404)

            mock_client = MetaInstagramClient(
                app_id=settings.meta_app_id,
                app_secret=settings.meta_app_secret.get_secret_value(),
                redirect_uri=settings.meta_redirect_uri,
                transport=httpx.MockTransport(handler),
            )

            first = await publish_post_async(
                post_id=post_id,
                settings=settings,
                meta_client=mock_client,
                conn=conn,
            )
            calls_after_first = meta_requests

            second = await publish_post_async(
                post_id=post_id,
                settings=settings,
                meta_client=mock_client,
                conn=conn,
            )

            assert first.status == "published"
            assert second.status == "skipped"
            assert meta_requests == calls_after_first

            db_post_cur = await conn.execute(
                "SELECT status, published_media_id, permalink FROM scheduled_posts WHERE id = %s",
                (post_id,),
            )
            db_post = await db_post_cur.fetchone()
            assert db_post is not None
            assert db_post["status"] == "published"
            assert db_post["published_media_id"] == "pg_media_1"
            assert db_post["permalink"] == "https://www.instagram.com/reel/PgLive1/"

            attempts_cur = await conn.execute(
                "SELECT status_code FROM publish_attempts WHERE post_id = %s ORDER BY tried_at ASC",
                (post_id,),
            )
            attempts_rows = await attempts_cur.fetchall()
            assert [r["status_code"] for r in attempts_rows] == [
                "IN_PROGRESS",
                "FINISHED",
                "PUBLISHED",
            ]
        finally:
            await conn.execute("DELETE FROM accounts WHERE id = %s", (account_id,))


@pytest.mark.asyncio
async def test_unified_login_local_url_uses_resumable_upload(tmp_path: Path) -> None:
    rel_key = "reels/2026/12/18/demo_reel.mp4"
    video_path = tmp_path / rel_key
    video_path.parent.mkdir(parents=True, exist_ok=True)
    video_bytes = b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41" + (b"X" * 1024)
    video_path.write_bytes(video_bytes)

    settings = _worker_settings().model_copy(
        update={
            "meta_auth_mode": "unified_login",
            "storage_backend": "local",
            "local_media_dir": str(tmp_path),
            "local_media_public_base_url": "http://localhost:8000/media/files",
        }
    )
    account, post = _seed_account_and_post(
        settings,
        plaintext_token="EAA_unified_secret_12345",
    )
    account["auth_mode"] = "unified_login"
    post["media_url"] = f"http://localhost:8000/media/files/{rel_key}"
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    uploaded_payloads: list[bytes] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "graph.facebook.com" and path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 1, "config": {"quota_total": 100}}]},
            )
        if request.url.host == "graph.facebook.com" and path.endswith("/media"):
            form = parse_qs((await request.aread()).decode("utf-8"))
            assert form["media_type"] == ["REELS"]
            assert form["upload_type"] == ["resumable"]
            assert "video_url" not in form
            return httpx.Response(
                200,
                json={
                    "id": "cnt_resumable_1",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/cnt_resumable_1",
                },
            )
        if (
            request.url.host == "rupload.facebook.com"
            and path == "/ig-api-upload/v22.0/cnt_resumable_1"
        ):
            assert request.headers.get("authorization") == "OAuth EAA_unified_secret_12345"
            assert request.headers.get("offset") == "0"
            assert request.headers.get("file_size") == str(len(video_bytes))
            body = await request.aread()
            uploaded_payloads.append(body)
            return httpx.Response(200, json={"success": True})
        if request.url.host == "graph.facebook.com" and path.endswith("/cnt_resumable_1"):
            return httpx.Response(200, json={"status_code": "FINISHED"})
        if request.url.host == "graph.facebook.com" and path.endswith("/media_publish"):
            return httpx.Response(200, json={"id": "ig_pub_resumable_1"})
        if request.url.host == "graph.facebook.com" and path.endswith("/ig_pub_resumable_1"):
            return httpx.Response(
                200,
                json={"permalink": "https://www.instagram.com/reel/Resumable1/"},
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        auth_mode="unified_login",
        config_id="cfg_test_resumable",
        transport=httpx.MockTransport(handler),
    )

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        media_storage=LocalMediaStorage(
            root_dir=tmp_path,
            public_base_url="http://localhost:8000/media/files",
        ),
    )

    assert result.status == "published"
    assert result.published_media_id == "ig_pub_resumable_1"
    assert result.permalink == "https://www.instagram.com/reel/Resumable1/"
    assert uploaded_payloads == [video_bytes]


@pytest.mark.asyncio
async def test_legacy_instagram_login_rejects_localhost_url_with_clear_error() -> None:
    settings = _worker_settings().model_copy(update={"storage_backend": "local"})
    account, post = _seed_account_and_post(settings)
    account["auth_mode"] = "instagram_login"
    post["media_url"] = "http://localhost:8000/media/files/reels/2026/12/18/demo.mp4"
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 0, "config": {"quota_total": 50}}]},
            )
        raise AssertionError(f"Unexpected Meta call for localhost legacy post: {request.url}")

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        auth_mode="instagram_login",
        transport=httpx.MockTransport(handler),
    )

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert result.status == "failed"
    assert result.error is not None
    assert "Login Unificado" in result.error
    assert "Cloudflare R2" in result.error


def test_celery_logger_attaches_redaction_and_silences_httpx() -> None:
    custom_logger = logging.getLogger("postqueue.test.celery_signal")
    handler = logging.StreamHandler()
    custom_logger.addHandler(handler)
    try:
        attach_secret_redaction_to_logger(custom_logger)
        assert any(isinstance(flt, SecretRedactingFilter) for flt in handler.filters)
        assert logging.getLogger("httpx").level == logging.WARNING
    finally:
        custom_logger.removeHandler(handler)


@pytest.mark.asyncio
async def test_rupload_debug_info_error_is_surfaced_clearly(tmp_path: Path) -> None:
    rel_key = "reels/2026/12/18/debug_err.mp4"
    video_path = tmp_path / rel_key
    video_path.parent.mkdir(parents=True, exist_ok=True)
    video_path.write_bytes(b"\x00\x00\x00\x18ftypisom\x00\x00\x02\x00isomiso2mp41" + (b"Z" * 256))

    settings = _worker_settings(max_poll_attempts=1).model_copy(
        update={
            "meta_auth_mode": "unified_login",
            "storage_backend": "local",
            "local_media_dir": str(tmp_path),
            "local_media_public_base_url": "http://localhost:8000/media/files",
        }
    )
    account, post = _seed_account_and_post(
        settings,
        plaintext_token="EAA_unified_secret_12345",
    )
    account["auth_mode"] = "unified_login"
    post["media_url"] = f"http://localhost:8000/media/files/{rel_key}"
    fake_conn = _FakePublishConn(accounts=[account], posts=[post])

    async def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.url.host == "graph.facebook.com" and path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 0, "config": {"quota_total": 100}}]},
            )
        if request.url.host == "graph.facebook.com" and path.endswith("/media"):
            return httpx.Response(
                200,
                json={
                    "id": "cnt_dbg_1",
                    "uri": "https://rupload.facebook.com/ig-api-upload/v22.0/cnt_dbg_1",
                },
            )
        if request.url.host == "rupload.facebook.com" and path == "/ig-api-upload/v22.0/cnt_dbg_1":
            await request.aread()
            return httpx.Response(
                400,
                json={
                    "debug_info": {
                        "retriable": False,
                        "type": "ProcessingFailedError",
                        "message": "Request processing failed",
                    }
                },
            )
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        auth_mode="unified_login",
        config_id="cfg_test_resumable",
        transport=httpx.MockTransport(handler),
    )

    result = await publish_post_async(
        post_id=post["id"],
        settings=settings,
        meta_client=client,
        conn=fake_conn,  # type: ignore[arg-type]
        retry_attempt=3,
        max_retries=3,
        media_storage=LocalMediaStorage(
            root_dir=tmp_path,
            public_base_url="http://localhost:8000/media/files",
        ),
    )

    assert result.status == "failed"
    assert result.error is not None
    assert "ProcessingFailedError: Request processing failed" in result.error
