"""OAuth flow, Meta client, account persistence, and token refresh tests."""

import logging
import os
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.auth import (
    OAUTH_STATE_COOKIE_NAME,
    get_accounts_needing_token_refresh,
    get_meta_client,
    upsert_account,
)
from app.config import Settings
from app.db import apply_migrations_async, get_db_conn
from app.main import create_app
from app.meta import (
    INSTAGRAM_GRAPH_BASE_URL,
    INSTAGRAM_OAUTH_AUTHORIZE_URL,
    INSTAGRAM_OAUTH_TOKEN_URL,
    MetaAPIError,
    MetaInstagramClient,
    UnsupportedAccountTypeError,
)
from app.security import (
    create_oauth_state,
    decrypt_token,
    encrypt_token,
    generate_encryption_key,
    verify_oauth_state,
)
from worker.celery_app import celery_app
from worker.tokens import refresh_expiring_tokens_async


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
        rowcount: int = 0,
    ) -> None:
        self._row = row
        self._rows = rows or []
        self.rowcount = rowcount

    async def fetchone(self) -> dict[str, Any] | None:
        return self._row

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._rows


class _FakeAsyncConn:
    """In-memory async PostgreSQL connection stub for pure SQL repository routes."""

    def __init__(self, initial_accounts: list[dict[str, Any]] | None = None) -> None:
        self.accounts: dict[str, dict[str, Any]] = {}
        for account in initial_accounts or []:
            self.accounts[account["ig_user_id"]] = dict(account)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(
        self,
        query: str,
        params: tuple[Any, ...] | None = None,
    ) -> _FakeCursor:
        normalized = " ".join(query.split())
        if normalized.startswith("INSERT INTO accounts"):
            assert params is not None
            ig_user_id, username, account_type, access_token_enc, token_expires_at = params
            now = datetime.now(UTC)
            existing = self.accounts.get(ig_user_id)
            if existing is None:
                row = {
                    "id": uuid4(),
                    "ig_user_id": ig_user_id,
                    "username": username,
                    "account_type": account_type,
                    "access_token_enc": access_token_enc,
                    "token_expires_at": token_expires_at,
                    "created_at": now,
                    "updated_at": now,
                }
            else:
                row = {
                    **existing,
                    "username": username,
                    "account_type": account_type,
                    "access_token_enc": access_token_enc,
                    "token_expires_at": token_expires_at,
                    "updated_at": now,
                }
            self.accounts[ig_user_id] = row
            return _FakeCursor(row={k: v for k, v in row.items() if k != "access_token_enc"})

        if "FROM accounts ORDER BY created_at DESC" in normalized:
            rows = sorted(
                self.accounts.values(),
                key=lambda item: item["created_at"],
                reverse=True,
            )
            safe_rows = [{k: v for k, v in row.items() if k != "access_token_enc"} for row in rows]
            return _FakeCursor(rows=safe_rows)

        if "WHERE token_expires_at > NOW()" in normalized:
            rows = [
                {
                    "id": row["id"],
                    "ig_user_id": row["ig_user_id"],
                    "account_type": row["account_type"],
                    "access_token_enc": row["access_token_enc"],
                    "token_expires_at": row["token_expires_at"],
                }
                for row in self.accounts.values()
            ]
            return _FakeCursor(rows=rows)

        if normalized.startswith("UPDATE accounts SET access_token_enc"):
            assert params is not None
            access_token_enc, token_expires_at, account_id = params
            for row in self.accounts.values():
                if row["id"] == account_id:
                    row["access_token_enc"] = access_token_enc
                    row["token_expires_at"] = token_expires_at
                    row["updated_at"] = datetime.now(UTC)
                    return _FakeCursor(rowcount=1)
            return _FakeCursor(rowcount=0)

        raise AssertionError(f"Unexpected SQL executed in fake connection: {normalized}")


def _oauth_settings(
    *,
    meta_app_id: str = "meta_app_123",
    meta_app_secret: str = "meta_secret_456",
    encryption_key: str | None = None,
) -> Settings:
    resolved_key = generate_encryption_key() if encryption_key is None else encryption_key
    return Settings(
        app_env="test",
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=resolved_key,
        meta_app_id=meta_app_id,
        meta_app_secret=meta_app_secret,
        meta_redirect_uri="http://localhost:8000/auth/instagram/callback",
        meta_api_version="v22.0",
        oauth_state_ttl_seconds=600,
    )


def test_oauth_state_roundtrip_and_expiration() -> None:
    key = generate_encryption_key()
    other_key = generate_encryption_key()
    state = create_oauth_state(key)

    assert verify_oauth_state(state, key, max_age_seconds=600) is True
    assert verify_oauth_state(f"{state}tampered", key, max_age_seconds=600) is False
    assert verify_oauth_state(state, other_key, max_age_seconds=600) is False
    assert verify_oauth_state("", key, max_age_seconds=600) is False
    assert (
        verify_oauth_state(
            state,
            key,
            max_age_seconds=600,
            current_time=int(time.time()) + 1200,
        )
        is False
    )


def test_meta_client_build_authorize_url() -> None:
    client = MetaInstagramClient(
        app_id="1234567890",
        app_secret="secret_abc",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
    )

    url = client.build_authorize_url("signed_state_value")
    parsed = urlparse(url)
    params = parse_qs(parsed.query)

    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == INSTAGRAM_OAUTH_AUTHORIZE_URL
    assert params == {
        "client_id": ["1234567890"],
        "redirect_uri": ["http://localhost:8000/auth/instagram/callback"],
        "response_type": ["code"],
        "scope": ["instagram_business_basic,instagram_business_content_publish"],
        "state": ["signed_state_value"],
    }


@pytest.mark.asyncio
async def test_meta_client_oauth_flow_and_code_fragment_stripping() -> None:
    captured_requests: list[tuple[str, str, dict[str, Any]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == INSTAGRAM_OAUTH_TOKEN_URL:
            form_body = parse_qs(request.content.decode("utf-8"))
            captured_requests.append((request.method, str(request.url), form_body))
            return httpx.Response(
                200,
                json={"access_token": "IGQ_short_token_123456", "user_id": 17841400000001},
            )

        if str(request.url).startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/access_token"):
            params = dict(request.url.params)
            captured_requests.append((request.method, str(request.url), params))
            return httpx.Response(
                200,
                json={
                    "access_token": "IGAA_long_lived_token_abcdef",
                    "token_type": "bearer",
                    "expires_in": 5184000,
                },
            )

        if str(request.url).startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/v22.0/me"):
            params = dict(request.url.params)
            captured_requests.append((request.method, str(request.url), params))
            if params.get("access_token") == "business_token":
                return httpx.Response(
                    200,
                    json={
                        "user_id": "17841400000002",
                        "username": "studio_biz",
                        "account_type": "BUSINESS",
                    },
                )
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "user_id": "17841400000001",
                            "username": "ai_cuts_creator",
                            "account_type": "MEDIA_CREATOR",
                        }
                    ]
                },
            )

        return httpx.Response(404, json={"error": {"message": "Not found"}})

    client = MetaInstagramClient(
        app_id="app_id_1",
        app_secret="app_secret_1",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        transport=httpx.MockTransport(handler),
    )

    short_token = await client.exchange_code_for_short_lived_token("auth_code_999#_")
    assert short_token.access_token == "IGQ_short_token_123456"
    assert short_token.user_id == "17841400000001"
    assert captured_requests[0][2]["code"] == ["auth_code_999"]

    long_token = await client.exchange_for_long_lived_token(short_token.access_token)
    assert long_token.access_token == "IGAA_long_lived_token_abcdef"
    assert long_token.expires_in == 5184000

    creator_profile = await client.get_user_profile(long_token.access_token)
    assert creator_profile.ig_user_id == "17841400000001"
    assert creator_profile.username == "ai_cuts_creator"
    assert creator_profile.account_type == "creator"

    business_profile = await client.get_user_profile("business_token")
    assert business_profile.account_type == "business"


@pytest.mark.asyncio
async def test_meta_client_rejects_personal_account() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "user_id": "17841400000003",
                "username": "personal_user",
                "account_type": "PERSONAL",
            },
        )

    client = MetaInstagramClient(
        app_id="app_id_1",
        app_secret="app_secret_1",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        transport=httpx.MockTransport(handler),
    )

    with pytest.raises(UnsupportedAccountTypeError):
        await client.get_user_profile("IGAA_personal_token_123456")


@pytest.mark.asyncio
async def test_meta_client_refresh_token_and_error_redaction() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("access_token") == "IGAA_fail_token_123456":
            return httpx.Response(
                400,
                json={
                    "error": {
                        "message": "Invalid access_token=IGAA_fail_token_123456",
                        "type": "OAuthException",
                        "code": 190,
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "access_token": "IGAA_refreshed_token_789012",
                "token_type": "bearer",
                "expires_in": 5183944,
            },
        )

    client = MetaInstagramClient(
        app_id="app_id_1",
        app_secret="app_secret_1",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        transport=httpx.MockTransport(handler),
    )

    refreshed = await client.refresh_long_lived_token("IGAA_valid_token_123456")
    assert refreshed.access_token == "IGAA_refreshed_token_789012"
    assert refreshed.expires_in == 5183944

    with pytest.raises(MetaAPIError) as exc_info:
        await client.refresh_long_lived_token("IGAA_fail_token_123456")

    assert exc_info.value.status_code == 400
    assert exc_info.value.error_code == 190
    assert "IGAA_fail_token_123456" not in str(exc_info.value)
    assert "[REDACTED]" in str(exc_info.value)


def test_oauth_login_redirect_sets_state_cookie(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    application = create_app(settings)

    with TestClient(application) as client:
        response = client.get("/auth/instagram/login", follow_redirects=False)

    assert response.status_code == 302
    location = response.headers["location"]
    parsed = urlparse(location)
    params = parse_qs(parsed.query)

    assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == INSTAGRAM_OAUTH_AUTHORIZE_URL
    cookie_value = response.cookies.get(OAUTH_STATE_COOKIE_NAME)
    assert cookie_value is not None
    assert params["state"] == [cookie_value]
    assert verify_oauth_state(
        cookie_value,
        settings.token_encryption_key.get_secret_value(),
    )


def test_oauth_login_returns_503_when_unconfigured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())

    app_missing_meta = create_app(_oauth_settings(meta_app_id="", meta_app_secret=""))
    with TestClient(app_missing_meta) as client:
        resp_meta = client.get("/auth/instagram/login", follow_redirects=False)
    assert resp_meta.status_code == 503

    app_missing_key = create_app(_oauth_settings(encryption_key=""))
    with TestClient(app_missing_key) as client:
        resp_key = client.get("/auth/instagram/login", follow_redirects=False)
    assert resp_key.status_code == 503


def test_oauth_callback_happy_path_encrypts_token_and_returns_safe_account(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    fake_conn = _FakeAsyncConn()

    def meta_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == INSTAGRAM_OAUTH_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "IGQ_short_secret_abc123"})
        if url.startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/access_token"):
            return httpx.Response(
                200,
                json={
                    "access_token": "IGAA_long_lived_secret_xyz987",
                    "token_type": "bearer",
                    "expires_in": 5184000,
                },
            )
        if url.startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/v22.0/me"):
            return httpx.Response(
                200,
                json={
                    "user_id": "17841400000077",
                    "username": "cuts_channel_official",
                    "account_type": "MEDIA_CREATOR",
                },
            )
        return httpx.Response(404)

    mock_client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(meta_handler),
    )

    async def override_db_conn() -> AsyncIterator[_FakeAsyncConn]:
        yield fake_conn

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = override_db_conn
    application.dependency_overrides[get_meta_client] = lambda: mock_client

    with TestClient(application) as client:
        login_resp = client.get("/auth/instagram/login", follow_redirects=False)
        state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]

        callback_resp = client.get(
            "/auth/instagram/callback",
            params={"code": "oauth_code_123#_", "state": state},
        )

    assert callback_resp.status_code == 200
    body = callback_resp.json()
    assert body["ig_user_id"] == "17841400000077"
    assert body["username"] == "cuts_channel_official"
    assert body["account_type"] == "creator"
    assert "access_token" not in body
    assert "access_token_enc" not in body
    assert UUID(body["id"])

    stored = fake_conn.accounts["17841400000077"]
    assert stored["access_token_enc"] != "IGAA_long_lived_secret_xyz987"
    assert (
        decrypt_token(
            stored["access_token_enc"],
            settings.token_encryption_key.get_secret_value(),
        )
        == "IGAA_long_lived_secret_xyz987"
    )

    set_cookie_header = callback_resp.headers.get("set-cookie", "")
    assert f"{OAUTH_STATE_COOKIE_NAME}=" in set_cookie_header
    assert "Max-Age=0" in set_cookie_header

    assert "IGQ_short_secret_abc123" not in caplog.text
    assert "IGAA_long_lived_secret_xyz987" not in caplog.text
    assert "cuts_channel_official" not in caplog.text


def test_oauth_callback_rejects_invalid_or_missing_state_and_provider_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    fake_conn = _FakeAsyncConn()

    async def override_db_conn() -> AsyncIterator[_FakeAsyncConn]:
        yield fake_conn

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = override_db_conn

    with TestClient(application) as client:
        denied_resp = client.get(
            "/auth/instagram/callback",
            params={"error": "access_denied", "error_description": "User cancelled"},
        )
        assert denied_resp.status_code == 400
        assert "User cancelled" in denied_resp.json()["detail"]

        valid_state = create_oauth_state(settings.token_encryption_key.get_secret_value())
        missing_cookie_resp = client.get(
            "/auth/instagram/callback",
            params={"code": "abc", "state": valid_state},
        )
        assert missing_cookie_resp.status_code == 400
        assert missing_cookie_resp.json()["detail"] == "Invalid or expired OAuth state"

        client.cookies.set(OAUTH_STATE_COOKIE_NAME, valid_state)
        mismatch_resp = client.get(
            "/auth/instagram/callback",
            params={"code": "abc", "state": "different_state"},
        )
        assert mismatch_resp.status_code == 400
        assert mismatch_resp.json()["detail"] == "Invalid or expired OAuth state"


def test_oauth_callback_rejects_personal_account_without_persisting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    fake_conn = _FakeAsyncConn()

    def meta_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == INSTAGRAM_OAUTH_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "IGQ_short_token"})
        if url.startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/access_token"):
            return httpx.Response(
                200,
                json={"access_token": "IGAA_long_token", "expires_in": 5184000},
            )
        return httpx.Response(
            200,
            json={
                "user_id": "17841400000088",
                "username": "personal_account",
                "account_type": "PERSONAL",
            },
        )

    mock_client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(meta_handler),
    )

    async def override_db_conn() -> AsyncIterator[_FakeAsyncConn]:
        yield fake_conn

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = override_db_conn
    application.dependency_overrides[get_meta_client] = lambda: mock_client

    with TestClient(application) as client:
        login_resp = client.get("/auth/instagram/login", follow_redirects=False)
        state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]
        resp = client.get("/auth/instagram/callback", params={"code": "abc", "state": state})

    assert resp.status_code == 400
    assert "Business or Creator" in resp.json()["detail"]
    assert fake_conn.accounts == {}


def test_oauth_callback_returns_502_on_meta_api_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    fake_conn = _FakeAsyncConn()

    def meta_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            400,
            json={
                "error_message": "Invalid code access_token=IGQ_leaked_token_12345",
                "error_type": "OAuthException",
                "code": 400,
            },
        )

    mock_client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(meta_handler),
    )

    async def override_db_conn() -> AsyncIterator[_FakeAsyncConn]:
        yield fake_conn

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = override_db_conn
    application.dependency_overrides[get_meta_client] = lambda: mock_client

    with TestClient(application) as client:
        login_resp = client.get("/auth/instagram/login", follow_redirects=False)
        state = parse_qs(urlparse(login_resp.headers["location"]).query)["state"][0]
        resp = client.get("/auth/instagram/callback", params={"code": "bad", "state": state})

    assert resp.status_code == 502
    assert "IGQ_leaked_token_12345" not in resp.text
    assert fake_conn.accounts == {}


def test_list_accounts_endpoint_excludes_tokens(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main_module, "create_pool", lambda _url: _DummyPool())
    settings = _oauth_settings()
    now = datetime.now(UTC)
    fake_conn = _FakeAsyncConn(
        initial_accounts=[
            {
                "id": uuid4(),
                "ig_user_id": "17841400000099",
                "username": "creator_one",
                "account_type": "creator",
                "access_token_enc": encrypt_token(
                    "IGAA_secret_stored_token",
                    settings.token_encryption_key.get_secret_value(),
                ),
                "token_expires_at": now + timedelta(days=50),
                "created_at": now,
                "updated_at": now,
            }
        ]
    )

    async def override_db_conn() -> AsyncIterator[_FakeAsyncConn]:
        yield fake_conn

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = override_db_conn

    with TestClient(application) as client:
        resp = client.get("/auth/accounts")

    assert resp.status_code == 200
    items = resp.json()
    assert len(items) == 1
    assert items[0]["ig_user_id"] == "17841400000099"
    assert items[0]["username"] == "creator_one"
    assert items[0]["account_type"] == "creator"
    assert "access_token" not in items[0]
    assert "access_token_enc" not in items[0]
    assert "IGAA_secret_stored_token" not in resp.text


def test_celery_beat_schedule_includes_token_refresh() -> None:
    assert "worker.tokens" in celery_app.conf.include
    schedule = celery_app.conf.beat_schedule
    assert "refresh-expiring-instagram-tokens" in schedule
    assert schedule["refresh-expiring-instagram-tokens"]["task"] == (
        "worker.tokens.refresh_expiring_tokens"
    )


@pytest.mark.asyncio
async def test_refresh_expiring_tokens_success_and_partial_failure(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO)
    settings = _oauth_settings()
    key = settings.token_encryption_key.get_secret_value()
    now = datetime.now(UTC)

    failing_id = uuid4()
    success_id = uuid4()
    fake_conn = _FakeAsyncConn(
        initial_accounts=[
            {
                "id": failing_id,
                "ig_user_id": "17841400000101",
                "username": "fail_user",
                "account_type": "creator",
                "access_token_enc": encrypt_token("IGAA_old_fail_token_111", key),
                "token_expires_at": now + timedelta(days=5),
                "created_at": now - timedelta(days=55),
                "updated_at": now - timedelta(days=55),
            },
            {
                "id": success_id,
                "ig_user_id": "17841400000102",
                "username": "ok_user",
                "account_type": "business",
                "access_token_enc": encrypt_token("IGAA_old_good_token_222", key),
                "token_expires_at": now + timedelta(days=4),
                "created_at": now - timedelta(days=56),
                "updated_at": now - timedelta(days=56),
            },
        ]
    )

    def meta_handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("access_token")
        if token == "IGAA_old_fail_token_111":
            return httpx.Response(
                400,
                json={"error": {"message": "Session expired", "code": 190}},
            )
        if token == "IGAA_old_good_token_222":
            return httpx.Response(
                200,
                json={
                    "access_token": "IGAA_new_good_token_333",
                    "token_type": "bearer",
                    "expires_in": 5184000,
                },
            )
        return httpx.Response(404)

    mock_client = MetaInstagramClient(
        app_id=settings.meta_app_id,
        app_secret=settings.meta_app_secret.get_secret_value(),
        redirect_uri=settings.meta_redirect_uri,
        transport=httpx.MockTransport(meta_handler),
    )

    summary = await refresh_expiring_tokens_async(
        settings=settings,
        meta_client=mock_client,
        conn=fake_conn,  # type: ignore[arg-type]
    )

    assert summary == {"checked": 2, "refreshed": 1, "failed": 1}
    assert (
        decrypt_token(fake_conn.accounts["17841400000102"]["access_token_enc"], key)
        == "IGAA_new_good_token_333"
    )
    assert (
        decrypt_token(fake_conn.accounts["17841400000101"]["access_token_enc"], key)
        == "IGAA_old_fail_token_111"
    )
    assert "IGAA_old_fail_token_111" not in caplog.text
    assert "IGAA_old_good_token_222" not in caplog.text
    assert "IGAA_new_good_token_333" not in caplog.text


@pytest.mark.asyncio
async def test_oauth_account_upsert_and_refresh_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)

    settings = _oauth_settings()
    key = settings.token_encryption_key.get_secret_value()
    now = datetime.now(UTC)

    ig_ids = (
        f"test_oauth_expiring_{uuid4().hex[:8]}",
        f"test_oauth_fresh_{uuid4().hex[:8]}",
        f"test_oauth_expired_{uuid4().hex[:8]}",
        f"test_oauth_far_{uuid4().hex[:8]}",
    )

    async with await psycopg.AsyncConnection.connect(
        test_db_url,
        autocommit=True,
        row_factory=psycopg.rows.dict_row,
    ) as conn:
        try:
            expiring_row = await upsert_account(
                conn,
                ig_user_id=ig_ids[0],
                username="expiring_creator",
                account_type="creator",
                access_token_enc=encrypt_token("IGAA_pg_old_token_1", key),
                token_expires_at=now + timedelta(days=5),
            )
            await conn.execute(
                "UPDATE accounts SET updated_at = NOW() - INTERVAL '48 hours' WHERE id = %s",
                (expiring_row["id"],),
            )

            await upsert_account(
                conn,
                ig_user_id=ig_ids[1],
                username="fresh_creator",
                account_type="creator",
                access_token_enc=encrypt_token("IGAA_pg_fresh_token_2", key),
                token_expires_at=now + timedelta(days=5),
            )

            expired_row = await upsert_account(
                conn,
                ig_user_id=ig_ids[2],
                username="expired_creator",
                account_type="business",
                access_token_enc=encrypt_token("IGAA_pg_expired_token_3", key),
                token_expires_at=now - timedelta(days=1),
            )
            await conn.execute(
                "UPDATE accounts SET updated_at = NOW() - INTERVAL '48 hours' WHERE id = %s",
                (expired_row["id"],),
            )

            far_row = await upsert_account(
                conn,
                ig_user_id=ig_ids[3],
                username="far_creator",
                account_type="business",
                access_token_enc=encrypt_token("IGAA_pg_far_token_4", key),
                token_expires_at=now + timedelta(days=45),
            )
            await conn.execute(
                "UPDATE accounts SET updated_at = NOW() - INTERVAL '48 hours' WHERE id = %s",
                (far_row["id"],),
            )

            due = await get_accounts_needing_token_refresh(conn, threshold_days=10)
            due_ids = {row["ig_user_id"] for row in due}
            assert ig_ids[0] in due_ids
            assert ig_ids[1] not in due_ids
            assert ig_ids[2] not in due_ids
            assert ig_ids[3] not in due_ids

            def meta_handler(_request: httpx.Request) -> httpx.Response:
                return httpx.Response(
                    200,
                    json={
                        "access_token": "IGAA_pg_refreshed_token_99",
                        "token_type": "bearer",
                        "expires_in": 5184000,
                    },
                )

            mock_client = MetaInstagramClient(
                app_id=settings.meta_app_id,
                app_secret=settings.meta_app_secret.get_secret_value(),
                redirect_uri=settings.meta_redirect_uri,
                transport=httpx.MockTransport(meta_handler),
            )

            summary = await refresh_expiring_tokens_async(
                settings=settings,
                meta_client=mock_client,
                conn=conn,
            )
            assert summary["refreshed"] >= 1
            assert summary["failed"] == 0

            cursor = await conn.execute(
                "SELECT access_token_enc FROM accounts WHERE id = %s",
                (expiring_row["id"],),
            )
            refreshed_row = await cursor.fetchone()
            assert refreshed_row is not None
            assert (
                decrypt_token(refreshed_row["access_token_enc"], key)
                == "IGAA_pg_refreshed_token_99"
            )
        finally:
            await conn.execute(
                "DELETE FROM accounts WHERE ig_user_id = ANY(%s)",
                (list(ig_ids),),
            )
