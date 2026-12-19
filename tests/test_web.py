"""Tests for the Postqueue web UI routes, static assets, and /system/status."""

from typing import Any

import pytest
from fastapi.testclient import TestClient

import app.main as main_module
import app.web as web_module
from app.config import Settings
from app.main import create_app
from app.security import generate_encryption_key
from app.web import QueueCounts


class _DummyPool:
    """Minimal pool stub for lifespan startup/shutdown without PostgreSQL."""

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None


class _SnapshotCursor:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self._rows = rows

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._rows

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _SnapshotConn:
    def __init__(self, post_rows: list[dict[str, Any]], account_count: int) -> None:
        self._post_rows = post_rows
        self._account_count = account_count

    async def execute(self, query: str) -> _SnapshotCursor:
        if "FROM scheduled_posts" in query:
            return _SnapshotCursor(self._post_rows)
        if "FROM accounts" in query:
            return _SnapshotCursor([{"count": self._account_count}])
        return _SnapshotCursor([])


class _SnapshotConnCtx:
    def __init__(self, conn: _SnapshotConn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _SnapshotConn:
        return self._conn

    async def __aexit__(self, exc_type: object, exc: object, tb: object) -> None:
        return None


class _FakeSnapshotPool:
    def __init__(self, post_rows: list[dict[str, Any]], account_count: int) -> None:
        self._conn = _SnapshotConn(post_rows, account_count)

    def connection(self, timeout: float | None = None) -> _SnapshotConnCtx:
        assert timeout == 1.5
        return _SnapshotConnCtx(self._conn)


def test_root_serves_web_ui_and_static_assets(test_settings: Settings) -> None:
    application = create_app(test_settings)
    client = TestClient(application)

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "text/html" in index_resp.headers["content-type"]
    assert "postqueue" in index_resp.text
    assert "/static/styles.css" in index_resp.text
    assert "/static/app.js" in index_resp.text

    css_resp = client.get("/static/styles.css")
    assert css_resp.status_code == 200
    assert "--accent: #f34620;" in css_resp.text

    js_resp = client.get("/static/app.js")
    assert js_resp.status_code == 200
    assert "loadAllData" in js_resp.text


def test_system_status_operational_returns_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_key = generate_encryption_key()
    settings = Settings(
        app_env="production",
        auto_migrate=False,
        database_url="postgresql://postqueue:super_secret_db_pwd@postgres:5432/postqueue",
        redis_url="redis://redis:6379/0",
        token_encryption_key=secret_key,
        meta_app_id="1234567890",
        meta_app_secret="super_secret_meta_app_secret",
        storage_backend="local",
        media_cleanup_policy="archive",
        max_upload_mb=250,
    )

    async def fake_snapshot(_pool: object) -> tuple[bool, QueueCounts, int]:
        return (
            True,
            QueueCounts(scheduled=5, processing=1, published=12, failed=2, cancelled=1, total=21),
            2,
        )

    async def fake_redis(_url: str) -> bool:
        return True

    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    monkeypatch.setattr(web_module, "fetch_database_snapshot", fake_snapshot)
    monkeypatch.setattr(web_module, "check_redis_health", fake_redis)

    application = create_app(settings)
    with TestClient(application) as client:
        resp = client.get("/system/status")

    assert resp.status_code == 200
    data = resp.json()
    assert data["overall_status"] == "operational"
    assert data["storage_backend"] == "local"
    assert data["media_cleanup_policy"] == "archive"
    assert data["max_upload_mb"] == 250
    assert data["accounts_count"] == 2
    assert data["queue_counts"] == {
        "scheduled": 5,
        "processing": 1,
        "published": 12,
        "failed": 2,
        "cancelled": 1,
        "total": 21,
    }
    assert len(data["services"]) == 4
    assert all(svc["status"] == "operational" for svc in data["services"])


def test_system_status_degraded_when_dependencies_down_and_no_secrets_leaked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token_key = generate_encryption_key()
    settings = Settings(
        app_env="development",
        auto_migrate=False,
        database_url="postgresql://postqueue:very_secret_db_pass_999@postgres:5432/postqueue",
        redis_url="redis://:redis_secret_pwd@redis:6379/0",
        token_encryption_key=token_key,
        meta_app_id="",
        meta_app_secret="meta_secret_leak_check_999",
        s3_secret_access_key="s3_secret_leak_check_999",
    )

    async def fake_snapshot(_pool: object) -> tuple[bool, QueueCounts, int]:
        return False, QueueCounts(), 0

    async def fake_redis(_url: str) -> bool:
        return False

    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    monkeypatch.setattr(web_module, "fetch_database_snapshot", fake_snapshot)
    monkeypatch.setattr(web_module, "check_redis_health", fake_redis)

    application = create_app(settings)
    with TestClient(application) as client:
        resp = client.get("/system/status")

    assert resp.status_code == 200
    data = resp.json()
    assert data["overall_status"] == "degraded"
    by_id = {svc["id"]: svc for svc in data["services"]}
    assert by_id["api"]["status"] == "operational"
    assert by_id["worker"]["status"] == "down"
    assert by_id["database"]["status"] == "down"
    assert by_id["meta"]["status"] == "degraded"
    assert data["accounts_count"] == 0
    assert data["queue_counts"]["total"] == 0

    body_text = resp.text
    for sensitive in (
        "very_secret_db_pass_999",
        "redis_secret_pwd",
        token_key,
        "meta_secret_leak_check_999",
        "s3_secret_leak_check_999",
    ):
        assert sensitive not in body_text


@pytest.mark.asyncio
async def test_fetch_database_snapshot_aggregates_counts() -> None:
    fake_pool = _FakeSnapshotPool(
        post_rows=[
            {"status": "scheduled", "count": 4},
            {"status": "published", "count": 9},
            {"status": "failed", "count": 1},
        ],
        account_count=2,
    )

    ok, counts, accounts_count = await web_module.fetch_database_snapshot(fake_pool)

    assert ok is True
    assert accounts_count == 2
    assert counts == QueueCounts(
        scheduled=4,
        processing=0,
        published=9,
        failed=1,
        cancelled=0,
        total=14,
    )


def test_system_status_operational_when_account_connected_via_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret_key = generate_encryption_key()
    settings = Settings(
        app_env="development",
        auto_migrate=False,
        database_url="postgresql://postqueue:test_pwd@postgres:5432/postqueue",
        redis_url="redis://redis:6379/0",
        token_encryption_key=secret_key,
        meta_app_id="",
        meta_app_secret="",
        storage_backend="local",
    )

    async def fake_snapshot(_pool: object) -> tuple[bool, QueueCounts, int]:
        return True, QueueCounts(scheduled=1, total=1), 1

    async def fake_redis(_url: str) -> bool:
        return True

    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    monkeypatch.setattr(web_module, "fetch_database_snapshot", fake_snapshot)
    monkeypatch.setattr(web_module, "check_redis_health", fake_redis)

    application = create_app(settings)
    with TestClient(application) as client:
        resp = client.get("/system/status")

    assert resp.status_code == 200
    data = resp.json()
    assert data["overall_status"] == "operational"
    by_id = {svc["id"]: svc for svc in data["services"]}
    assert by_id["meta"]["status"] == "operational"
    assert "Conta conectada" in by_id["meta"]["detail"]
