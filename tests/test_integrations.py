"""Tests for runtime integration settings, folder browser, and connection checks."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

import app.auth as auth_module
import app.integrations as integrations_module
import app.main as main_module
from app.auth import OAUTH_STATE_COOKIE_NAME, get_meta_client
from app.config import Settings
from app.db import get_db_conn
from app.main import create_app
from app.meta import (
    FACEBOOK_GRAPH_BASE_URL,
    FACEBOOK_OAUTH_DIALOG_BASE_URL,
    INSTAGRAM_GRAPH_BASE_URL,
    INSTAGRAM_OAUTH_TOKEN_URL,
    MetaAPIError,
    MetaInstagramClient,
)
from app.security import create_oauth_state, decrypt_token, encrypt_token, generate_encryption_key
from app.settings_store import (
    apply_runtime_overrides,
    is_configured_value,
    save_runtime_overrides,
)
from worker.tokens import refresh_expiring_tokens_async


class _CursorStub:
    def __init__(self, rows: list[dict[str, Any]] | None = None, rowcount: int = 0) -> None:
        self._rows = rows or []
        self.rowcount = rowcount

    async def fetchall(self) -> list[dict[str, Any]]:
        return self._rows

    async def fetchone(self) -> dict[str, Any] | None:
        return self._rows[0] if self._rows else None


class _RuntimeSettingsConn:
    """In-memory connection stub mimicking runtime_settings and account upserts."""

    def __init__(self, initial: dict[str, tuple[str, bool]] | None = None) -> None:
        self.store: dict[str, tuple[str, bool]] = dict(initial or {})
        self.accounts: list[dict[str, Any]] = []

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        yield

    async def execute(
        self,
        query: str,
        params: tuple[Any, ...] | None = None,
    ) -> _CursorStub:
        normalized = " ".join(query.split())
        if "SELECT key, value, is_secret FROM runtime_settings" in normalized:
            rows = [
                {"key": key, "value": val, "is_secret": is_sec}
                for key, (val, is_sec) in self.store.items()
            ]
            return _CursorStub(rows)

        if "INSERT INTO runtime_settings" in normalized and params is not None:
            key, val, is_sec = params
            self.store[str(key)] = (str(val), bool(is_sec))
            return _CursorStub()

        if "INSERT INTO accounts" in normalized and params is not None:
            from datetime import UTC, datetime
            from uuid import uuid4

            if len(params) == 7:
                (
                    ig_user_id,
                    username,
                    account_type,
                    token_enc,
                    token_expires_at,
                    auth_mode,
                    client_business_id,
                ) = params
            else:
                ig_user_id, username, account_type, token_enc, token_expires_at = params
                auth_mode = "instagram_login"
                client_business_id = None

            now = datetime.now(UTC)
            for existing in self.accounts:
                if existing["ig_user_id"] == ig_user_id:
                    existing.update(
                        {
                            "username": username,
                            "account_type": account_type,
                            "access_token_enc": token_enc,
                            "token_expires_at": token_expires_at,
                            "auth_mode": auth_mode,
                            "client_business_id": client_business_id,
                            "updated_at": now,
                        }
                    )
                    return _CursorStub([existing])

            row = {
                "id": uuid4(),
                "ig_user_id": ig_user_id,
                "username": username,
                "account_type": account_type,
                "access_token_enc": token_enc,
                "token_expires_at": token_expires_at,
                "auth_mode": auth_mode,
                "client_business_id": client_business_id,
                "created_at": now,
                "updated_at": now,
            }
            self.accounts.append(row)
            return _CursorStub([row])

        if "FROM accounts WHERE token_expires_at > NOW()" in normalized and params is not None:
            from datetime import UTC, datetime, timedelta

            threshold_days, min_token_age_hours = params
            now = datetime.now(UTC)
            cutoff = now + timedelta(days=int(threshold_days))
            age_cutoff = now - timedelta(hours=int(min_token_age_hours))
            matches = [
                acc
                for acc in self.accounts
                if now < acc["token_expires_at"] <= cutoff and acc["updated_at"] <= age_cutoff
            ]
            return _CursorStub(matches)

        if "UPDATE accounts SET access_token_enc = %s" in normalized and params is not None:
            token_enc, token_expires_at, target_id = params
            for acc in self.accounts:
                if acc["id"] == target_id:
                    acc["access_token_enc"] = token_enc
                    acc["token_expires_at"] = token_expires_at
                    return _CursorStub([acc])
            return _CursorStub()

        if normalized.startswith("DELETE FROM accounts") and params is not None:
            target_id = params[0]
            before = len(self.accounts)
            self.accounts = [acc for acc in self.accounts if acc["id"] != target_id]
            return _CursorStub(rowcount=before - len(self.accounts))

        if "FROM accounts WHERE id = %s" in normalized and params is not None:
            target_id = params[0]
            matches = [acc for acc in self.accounts if acc["id"] == target_id]
            return _CursorStub(matches)

        return _CursorStub()


class _RuntimePool:
    def __init__(self, conn: _RuntimeSettingsConn) -> None:
        self._conn = conn

    async def open(self) -> None:
        return None

    async def close(self) -> None:
        return None

    @asynccontextmanager
    async def connection(self, timeout: float | None = None) -> AsyncIterator[_RuntimeSettingsConn]:
        yield self._conn


def test_runtime_settings_migration_exists_with_expected_schema() -> None:
    migration_path = (
        Path(__file__).resolve().parent.parent / "migrations" / "002_runtime_settings.sql"
    )
    assert migration_path.is_file()
    sql = migration_path.read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS runtime_settings" in sql
    assert "is_secret BOOLEAN" in sql


@pytest.mark.asyncio
async def test_save_and_apply_runtime_overrides_encrypts_and_preserves_secrets(
    test_settings: Settings,
) -> None:
    conn = _RuntimeSettingsConn()
    enc_key = test_settings.token_encryption_key.get_secret_value()

    await save_runtime_overrides(
        conn,
        {
            "storage_backend": "s3",
            "storage_provider": "r2",
            "s3_endpoint_url": "https://acct123.r2.cloudflarestorage.com",
            "s3_bucket": "my-reels",
            "s3_secret_access_key": "r2_secret_value_abc",
            "meta_app_secret": "meta_secret_value_xyz",
        },
        encryption_key=enc_key,
    )

    stored_s3_cipher, s3_is_secret = conn.store["s3_secret_access_key"]
    assert s3_is_secret is True
    assert "r2_secret_value_abc" not in stored_s3_cipher
    assert decrypt_token(stored_s3_cipher, enc_key) == "r2_secret_value_abc"

    # Empty secret update preserves existing ciphertext.
    await save_runtime_overrides(
        conn,
        {"s3_secret_access_key": "", "s3_bucket": "updated-bucket"},
        encryption_key=enc_key,
    )
    assert conn.store["s3_secret_access_key"][0] == stored_s3_cipher

    effective, provider = apply_runtime_overrides(test_settings, conn.store)
    assert provider == "r2"
    assert effective.storage_backend == "s3"
    assert effective.s3_bucket == "updated-bucket"
    assert effective.s3_secret_access_key.get_secret_value() == "r2_secret_value_abc"
    assert effective.meta_app_secret.get_secret_value() == "meta_secret_value_xyz"


def test_get_and_put_integrations_config_never_returns_plaintext_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _RuntimeSettingsConn()
    pool = _RuntimePool(conn)
    monkeypatch.setattr(main_module, "create_pool", lambda _url: pool)

    settings = Settings(
        app_env="test",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        token_encryption_key=generate_encryption_key(),
        meta_app_id="your_meta_app_id",
        meta_app_secret="your_meta_app_secret",
        s3_access_key_id="change_me_s3_access_key",
        s3_secret_access_key="change_me_s3_secret_key",
    )
    assert is_configured_value(settings.meta_app_id) is False

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn

    with TestClient(application) as client:
        initial = client.get("/integrations/config")
        assert initial.status_code == 200
        init_json = initial.json()
        assert init_json["meta_app_id"] == ""
        assert init_json["s3_access_key_id"] == ""
        assert init_json["storage_configured"] is False
        assert init_json["meta_configured"] is False
        assert init_json["has_meta_app_secret"] is False

        updated = client.put(
            "/integrations/config",
            json={
                "storage_provider": "r2",
                "s3_endpoint_url": "https://acct999.r2.cloudflarestorage.com",
                "s3_public_base_url": "https://pub-demo.r2.dev",
                "s3_bucket": "reels-bucket",
                "s3_region": "auto",
                "s3_access_key_id": "ak_r2_demo",
                "s3_secret_access_key": "sk_r2_super_secret_token",
                "meta_app_id": "99887766",
                "meta_app_secret": "meta_app_super_secret_token",
                "meta_redirect_uri": "https://postqueue.example.com/auth/instagram/callback",
            },
        )
        assert updated.status_code == 200
        upd_json = updated.json()
        assert upd_json["storage_backend"] == "s3"
        assert upd_json["storage_provider"] == "r2"
        assert upd_json["storage_configured"] is True
        assert upd_json["s3_bucket"] == "reels-bucket"
        assert upd_json["has_s3_secret_access_key"] is True
        assert upd_json["meta_app_id"] == "99887766"
        assert upd_json["has_meta_app_secret"] is True
        assert upd_json["meta_configured"] is True
        assert "sk_r2_super_secret_token" not in updated.text
        assert "meta_app_super_secret_token" not in updated.text


def test_storage_test_local_and_r2_and_local_folder_browser(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    media_root = tmp_path / "media"
    media_root.mkdir()
    clips_dir = media_root / "cortes"
    clips_dir.mkdir()
    (clips_dir / "clip01.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
    published_dir = media_root / "published"
    published_dir.mkdir()

    conn = _RuntimeSettingsConn()
    pool = _RuntimePool(conn)
    monkeypatch.setattr(main_module, "create_pool", lambda _url: pool)

    settings = Settings(
        app_env="test",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        token_encryption_key=generate_encryption_key(),
        storage_backend="local",
        local_media_dir=str(media_root),
        local_media_public_base_url="http://localhost:8000/media/files",
    )
    application = create_app(settings)

    def fake_probe_s3(**kwargs: Any) -> None:
        if kwargs["bucket"] == "bad-bucket":
            raise ValueError("AccessDenied for secret sk_inline_secret")

    monkeypatch.setattr(integrations_module, "probe_s3_bucket", fake_probe_s3)

    with TestClient(application) as client:
        folders_resp = client.get("/integrations/local/folders")
        assert folders_resp.status_code == 200
        folders = folders_resp.json()["folders"]
        rel_paths = [f["relative_path"] for f in folders]
        assert "" in rel_paths
        assert "cortes" in rel_paths
        assert "published" not in rel_paths
        cortes_entry = next(f for f in folders if f["relative_path"] == "cortes")
        assert cortes_entry["video_count"] == 1

        created = client.post("/integrations/local/folders", json={"relative_path": "semana-01"})
        assert created.status_code == 201
        assert created.json()["relative_path"] == "semana-01"
        assert (media_root / "semana-01").is_dir()

        traversal = client.post("/integrations/local/folders", json={"relative_path": "../escape"})
        assert traversal.status_code == 400

        local_ok = client.post(
            "/integrations/storage/test",
            json={
                "storage_provider": "local",
                "local_media_dir": str(clips_dir),
                "local_media_public_base_url": "http://localhost:8000/media/files",
            },
        )
        assert local_ok.status_code == 200
        assert local_ok.json()["ok"] is True
        assert local_ok.json()["details"]["video_count"] == 1

        r2_ok = client.post(
            "/integrations/storage/test",
            json={
                "storage_provider": "r2",
                "s3_endpoint_url": "https://acct1.r2.cloudflarestorage.com",
                "s3_public_base_url": "https://pub-1.r2.dev",
                "s3_bucket": "good-bucket",
                "s3_region": "auto",
                "s3_access_key_id": "ak_ok",
                "s3_secret_access_key": "sk_ok",
            },
        )
        assert r2_ok.status_code == 200
        assert r2_ok.json()["ok"] is True

        r2_fail = client.post(
            "/integrations/storage/test",
            json={
                "storage_provider": "r2",
                "s3_endpoint_url": "https://acct1.r2.cloudflarestorage.com",
                "s3_public_base_url": "https://pub-1.r2.dev",
                "s3_bucket": "bad-bucket",
                "s3_region": "auto",
                "s3_access_key_id": "ak_ok",
                "s3_secret_access_key": "sk_ok",
            },
        )
        assert r2_fail.status_code == 200
        assert r2_fail.json()["ok"] is False


def test_meta_test_endpoint_validates_placeholders_and_ready_config() -> None:
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=generate_encryption_key(),
        meta_app_id="your_meta_app_id",
        meta_app_secret="your_meta_app_secret",
    )
    application = create_app(settings)
    client = TestClient(application)

    missing = client.post("/integrations/meta/test", json={})
    assert missing.status_code == 200
    assert missing.json()["ok"] is False

    valid = client.post(
        "/integrations/meta/test",
        json={
            "meta_app_id": "12345678",
            "meta_app_secret": "real_secret_value",
            "meta_redirect_uri": "https://my-tunnel.trycloudflare.com/auth/instagram/callback",
            "meta_api_version": "v22.0",
        },
    )
    assert valid.status_code == 200
    body = valid.json()
    assert body["ok"] is True
    assert body["details"]["https_ready"] is True
    assert "real_secret_value" not in valid.text


def test_instagram_callback_redirects_browser_accept_html_and_returns_json_for_api() -> None:
    enc_key = generate_encryption_key()
    conn = _RuntimeSettingsConn()
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=enc_key,
        meta_app_id="123456",
        meta_app_secret="meta_secret",
        meta_redirect_uri="http://localhost:8000/auth/instagram/callback",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == INSTAGRAM_OAUTH_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "short_tok", "user_id": "17841"})
        if url.startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/access_token"):
            return httpx.Response(200, json={"access_token": "long_tok", "expires_in": 5184000})
        if url.startswith(f"{INSTAGRAM_GRAPH_BASE_URL}/v22.0/me"):
            return httpx.Response(
                200,
                json={
                    "user_id": "17841",
                    "username": "meuestudio",
                    "account_type": "MEDIA_CREATOR",
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    meta_client = MetaInstagramClient(
        app_id="123456",
        app_secret="meta_secret",
        redirect_uri=settings.meta_redirect_uri,
        transport=transport,
    )

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn
    application.dependency_overrides[get_meta_client] = lambda: meta_client
    client = TestClient(application)

    state = create_oauth_state(enc_key)
    client.cookies.set(OAUTH_STATE_COOKIE_NAME, state)
    browser_resp = client.get(
        f"/auth/instagram/callback?code=abc&state={state}",
        headers={"Accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert browser_resp.status_code == 302
    assert browser_resp.headers["location"] == "/?connected=meuestudio&count=1#accounts"

    state2 = create_oauth_state(enc_key)
    client.cookies.set(OAUTH_STATE_COOKIE_NAME, state2)
    api_resp = client.get(
        f"/auth/instagram/callback?code=abc&state={state2}",
        headers={"Accept": "application/json"},
    )
    assert api_resp.status_code == 200
    assert api_resp.json()["username"] == "meuestudio"


def test_instagram_login_redirects_browser_when_unconfigured() -> None:
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=generate_encryption_key(),
        meta_app_id="",
        meta_app_secret="",
    )
    application = create_app(settings)
    client = TestClient(application)

    browser_resp = client.get(
        "/auth/instagram/login",
        headers={"Accept": "text/html,application/xhtml+xml"},
        follow_redirects=False,
    )
    assert browser_resp.status_code == 302
    assert "#settings" in browser_resp.headers["location"]
    assert "oauth_error=" in browser_resp.headers["location"]

    api_resp = client.get(
        "/auth/instagram/login",
        headers={"Accept": "application/json"},
    )
    assert api_resp.status_code == 503


def test_connect_with_official_token_encrypts_and_rejects_personal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enc_key = generate_encryption_key()
    conn = _RuntimeSettingsConn()
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=enc_key,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        token = request.url.params.get("access_token", "")
        if token == "IGAA_CREATOR_TOKEN_123":
            return httpx.Response(
                200,
                json={
                    "user_id": "178410001",
                    "username": "criador.oficial",
                    "account_type": "MEDIA_CREATOR",
                },
            )
        if token == "IGAA_PERSONAL_TOKEN":
            return httpx.Response(
                200,
                json={
                    "user_id": "178410002",
                    "username": "conta.pessoal",
                    "account_type": "PERSONAL",
                },
            )
        return httpx.Response(
            400,
            json={"error": {"message": "Invalid OAuth access token.", "code": 190}},
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        auth_module,
        "build_token_verify_client",
        lambda _s, auth_mode="instagram_login": MetaInstagramClient(
            app_id="",
            app_secret="",
            redirect_uri="http://localhost:8000/auth/instagram/callback",
            auth_mode=auth_mode,
            transport=transport,
        ),
    )

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn
    client = TestClient(application)

    ok_resp = client.post(
        "/auth/instagram/token",
        json={"access_token": "IGAA_CREATOR_TOKEN_123", "expires_in_days": 60},
    )
    assert ok_resp.status_code == 201
    assert ok_resp.json()["username"] == "criador.oficial"
    assert ok_resp.json()["account_type"] == "creator"
    assert "IGAA_CREATOR_TOKEN_123" not in ok_resp.text
    assert len(conn.accounts) == 1
    assert (
        decrypt_token(conn.accounts[0]["access_token_enc"], enc_key)
        == "IGAA_CREATOR_TOKEN_123"
    )

    personal_resp = client.post(
        "/auth/instagram/token",
        json={"access_token": "IGAA_PERSONAL_TOKEN"},
    )
    assert personal_resp.status_code == 400
    assert len(conn.accounts) == 1

    bad_resp = client.post(
        "/auth/instagram/token",
        json={"access_token": "IGAA_EXPIRED_BAD"},
    )
    assert bad_resp.status_code == 400
    assert "Invalid OAuth access token." in bad_resp.json()["detail"]


def test_account_quota_and_delete_endpoints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enc_key = generate_encryption_key()
    conn = _RuntimeSettingsConn()
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=enc_key,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(
                200,
                json={"user_id": "1784199", "username": "studio.reels", "account_type": "BUSINESS"},
            )
        if request.url.path.endswith("/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 3, "config": {"quota_total": 50}}]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        auth_module,
        "build_token_verify_client",
        lambda _s, auth_mode="instagram_login": MetaInstagramClient(
            app_id="",
            app_secret="",
            redirect_uri="http://localhost:8000/auth/instagram/callback",
            auth_mode=auth_mode,
            transport=transport,
        ),
    )

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn
    client = TestClient(application)

    created = client.post("/auth/instagram/token", json={"access_token": "IGAA_QUOTA_SECRET"})
    assert created.status_code == 201
    account_id = created.json()["id"]

    quota_resp = client.get(f"/auth/accounts/{account_id}/quota")
    assert quota_resp.status_code == 200
    assert quota_resp.json() == {
        "account_id": account_id,
        "username": "studio.reels",
        "quota_usage": 3,
        "quota_total": 50,
        "remaining": 47,
        "quota_duration": None,
    }
    assert "IGAA_QUOTA_SECRET" not in quota_resp.text

    del_resp = client.delete(f"/auth/accounts/{account_id}")
    assert del_resp.status_code == 204
    assert len(conn.accounts) == 0

    del_missing = client.delete(f"/auth/accounts/{account_id}")
    assert del_missing.status_code == 404


def test_unified_login_migration_exists_with_expected_schema() -> None:
    migration_path = (
        Path(__file__).resolve().parent.parent / "migrations" / "003_unified_login.sql"
    )
    assert migration_path.is_file()
    sql = migration_path.read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS auth_mode" in sql
    assert "ADD COLUMN IF NOT EXISTS client_business_id" in sql
    assert "'unified_login'" in sql


@pytest.mark.asyncio
async def test_unified_login_meta_client_oauth_and_publishing_urls() -> None:
    requests_seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(request)
        path = request.url.path
        if request.url.host == "graph.facebook.com" and path.endswith("/oauth/access_token"):
            return httpx.Response(
                200,
                json={"access_token": "EAA_UNIFIED_SYS_TOKEN", "token_type": "bearer"},
            )
        if request.url.host == "graph.facebook.com" and path.endswith("/me"):
            return httpx.Response(
                200,
                json={"id": "999001", "client_business_id": "123456789"},
            )
        if (
            request.url.host == "graph.facebook.com"
            and path.endswith("/me/assigned_instagram_accounts")
        ):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "178410010", "username": "gdn.loja"},
                        {"id": "178410011", "username": "canal.cortes"},
                    ]
                },
            )
        if request.url.host == "graph.facebook.com" and path.endswith(
            "/178410010/content_publishing_limit"
        ):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 2, "config": {"quota_total": 100}}]},
            )
        if request.url.host == "graph.facebook.com" and path.endswith("/178410010/media"):
            return httpx.Response(200, json={"id": "container_unified_1"})
        return httpx.Response(404, json={"error": {"message": "unexpected path"}})

    client = MetaInstagramClient(
        app_id="meta_app_001",
        app_secret="meta_secret_001",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        api_version="v22.0",
        auth_mode="unified_login",
        config_id="cfg_988001",
        transport=httpx.MockTransport(handler),
    )
    assert client.graph_base_url == FACEBOOK_GRAPH_BASE_URL

    authorize_url = client.build_authorize_url("state_abc")
    assert authorize_url.startswith(f"{FACEBOOK_OAUTH_DIALOG_BASE_URL}/v22.0/dialog/oauth?")
    assert "config_id=cfg_988001" in authorize_url
    assert "client_id=meta_app_001" in authorize_url

    token = await client.exchange_code_for_unified_token("code_123")
    assert token.access_token == "EAA_UNIFIED_SYS_TOKEN"
    assert token.expires_in > 0

    profiles, business_id = await client.get_unified_assigned_accounts(token.access_token)
    assert business_id == "123456789"
    assert [p.username for p in profiles] == ["gdn.loja", "canal.cortes"]
    assert all(p.auth_mode == "unified_login" for p in profiles)
    assert all(p.client_business_id == "123456789" for p in profiles)

    quota = await client.get_content_publishing_limit("178410010", token.access_token)
    assert quota.quota_usage == 2
    assert quota.quota_total == 100

    container_id = await client.create_reel_container(
        ig_user_id="178410010",
        access_token=token.access_token,
        video_url="https://cdn.example.com/reel.mp4",
        caption="Teste unified",
    )
    assert container_id == "container_unified_1"
    assert all(req.url.host == "graph.facebook.com" for req in requests_seen)


@pytest.mark.asyncio
async def test_unified_login_empty_assigned_accounts_raises() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": "999002"})
        if request.url.path.endswith("/me/assigned_instagram_accounts"):
            return httpx.Response(200, json={"data": []})
        return httpx.Response(404)

    client = MetaInstagramClient(
        app_id="meta_app_001",
        app_secret="meta_secret_001",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        auth_mode="unified_login",
        config_id="cfg_988001",
        transport=httpx.MockTransport(handler),
    )
    with pytest.raises(MetaAPIError, match="assigned_instagram_accounts"):
        await client.get_unified_assigned_accounts("EAA_EMPTY_ACCOUNTS")


def test_connect_unified_token_imports_multiple_accounts_and_allows_365_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    enc_key = generate_encryption_key()
    conn = _RuntimeSettingsConn()
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=enc_key,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "graph.facebook.com"
        path = request.url.path
        if path.endswith("/me"):
            return httpx.Response(200, json={"id": "sys_01", "client_business_id": "biz_777"})
        if path.endswith("/me/assigned_instagram_accounts"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {"id": "178420001", "username": "loja.demo.ig"},
                        {"id": "178420002", "username": "canal.de.cortes"},
                    ]
                },
            )
        if path.endswith("/178420001/content_publishing_limit"):
            return httpx.Response(
                200,
                json={"data": [{"quota_usage": 1, "config": {"quota_total": 100}}]},
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        auth_module,
        "build_token_verify_client",
        lambda _s, auth_mode="instagram_login": MetaInstagramClient(
            app_id="",
            app_secret="",
            redirect_uri="http://localhost:8000/auth/instagram/callback",
            auth_mode=auth_mode,
            transport=transport,
        ),
    )

    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn
    client = TestClient(application)

    resp = client.post(
        "/auth/instagram/token",
        json={"access_token": "EAA_UNIFIED_LONG_TOKEN", "expires_in_days": 120},
    )
    assert resp.status_code == 201
    assert resp.headers.get("X-Connected-Accounts-Count") == "2"
    body = resp.json()
    assert body["username"] == "loja.demo.ig"
    assert body["auth_mode"] == "unified_login"
    assert body["client_business_id"] == "biz_777"
    assert "EAA_UNIFIED_LONG_TOKEN" not in resp.text
    assert len(conn.accounts) == 2

    account_id = body["id"]
    quota_resp = client.get(f"/auth/accounts/{account_id}/quota")
    assert quota_resp.status_code == 200
    assert quota_resp.json()["quota_usage"] == 1
    assert quota_resp.json()["remaining"] == 99


def test_integrations_config_and_test_support_unified_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _RuntimeSettingsConn()
    pool = _RuntimePool(conn)
    monkeypatch.setattr(main_module, "create_pool", lambda _url: pool)

    settings = Settings(
        app_env="test",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        token_encryption_key=generate_encryption_key(),
    )
    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn

    with TestClient(application) as client:
        update_resp = client.put(
            "/integrations/config",
            json={
                "meta_auth_mode": "unified_login",
                "meta_app_id": "meta_app_test_1",
                "meta_app_secret": "meta_secret_test_1",
                "meta_config_id": "cfg_test_999",
                "meta_redirect_uri": "http://localhost:8000/auth/instagram/callback",
                "meta_api_version": "v22.0",
            },
        )
        assert update_resp.status_code == 200
        updated = update_resp.json()
        assert updated["meta_auth_mode"] == "unified_login"
        assert updated["meta_config_id"] == "cfg_test_999"
        assert updated["meta_configured"] is True

        missing_cfg = client.post(
            "/integrations/meta/test",
            json={
                "meta_auth_mode": "unified_login",
                "meta_app_id": "meta_app_test_1",
                "meta_config_id": "",
            },
        )
        assert missing_cfg.status_code == 200
        assert missing_cfg.json()["ok"] is False
        assert "Config ID" in missing_cfg.json()["message"]

        ok_cfg = client.post(
            "/integrations/meta/test",
            json={
                "meta_auth_mode": "unified_login",
                "meta_app_id": "meta_app_test_1",
                "meta_config_id": "cfg_test_999",
            },
        )
        assert ok_cfg.status_code == 200
        assert ok_cfg.json()["ok"] is True
        assert "Login Unificado" in ok_cfg.json()["message"]


@pytest.mark.asyncio
async def test_refresh_unified_login_token_uses_fb_exchange_token() -> None:
    from datetime import UTC, datetime, timedelta

    enc_key = generate_encryption_key()
    conn = _RuntimeSettingsConn()
    settings = Settings(
        app_env="test",
        auto_migrate=False,
        token_encryption_key=enc_key,
        meta_auth_mode="unified_login",
        meta_app_id="meta_app_123",
        meta_app_secret="meta_secret_456",
        meta_config_id="cfg_123",
        token_refresh_threshold_days=14,
    )

    expiring_at = datetime.now(UTC) + timedelta(days=3)
    await conn.execute(
        "INSERT INTO accounts VALUES (%s, %s, %s, %s, %s, %s, %s)",
        (
            "178430001",
            "loja.demo.ig",
            "business",
            encrypt_token("EAA_OLD_TOKEN", enc_key),
            expiring_at,
            "unified_login",
            "biz_111",
        ),
    )
    conn.accounts[0]["updated_at"] = datetime.now(UTC) - timedelta(days=2)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "graph.facebook.com"
        assert request.url.params.get("grant_type") == "fb_exchange_token"
        assert request.url.params.get("fb_exchange_token") == "EAA_OLD_TOKEN"
        return httpx.Response(
            200,
            json={"access_token": "EAA_REFRESHED_TOKEN", "expires_in": 5184000},
        )

    unified_client = MetaInstagramClient(
        app_id="meta_app_123",
        app_secret="meta_secret_456",
        redirect_uri="http://localhost:8000/auth/instagram/callback",
        auth_mode="unified_login",
        config_id="cfg_123",
        transport=httpx.MockTransport(handler),
    )

    summary = await refresh_expiring_tokens_async(
        settings=settings,
        meta_client=unified_client,
        conn=conn,  # type: ignore[arg-type]
    )
    assert summary == {"checked": 1, "refreshed": 1, "failed": 0}
    assert decrypt_token(conn.accounts[0]["access_token_enc"], enc_key) == "EAA_REFRESHED_TOKEN"


def test_r2_storage_test_requires_https_public_url_and_defaults_region_auto(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conn = _RuntimeSettingsConn()
    pool = _RuntimePool(conn)
    monkeypatch.setattr(main_module, "create_pool", lambda _url: pool)

    settings = Settings(
        app_env="test",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        token_encryption_key=generate_encryption_key(),
    )
    application = create_app(settings)
    application.dependency_overrides[get_db_conn] = lambda: conn

    monkeypatch.setattr(integrations_module, "probe_s3_bucket", lambda **_kwargs: None)

    with TestClient(application) as client:
        bad_resp = client.post(
            "/integrations/storage/test",
            json={
                "storage_backend": "s3",
                "storage_provider": "r2",
                "s3_endpoint_url": "https://acct123.r2.cloudflarestorage.com",
                "s3_public_base_url": "http://localhost:9000/postqueue-media",
                "s3_bucket": "postqueue-media",
                "s3_access_key_id": "r2_key_123",
                "s3_secret_access_key": "r2_secret_123",
            },
        )
        assert bad_resp.status_code == 200
        assert bad_resp.json()["ok"] is False
        assert "HTTPS" in bad_resp.json()["message"]

        ok_resp = client.post(
            "/integrations/storage/test",
            json={
                "storage_backend": "s3",
                "storage_provider": "r2",
                "s3_endpoint_url": "https://acct123.r2.cloudflarestorage.com",
                "s3_public_base_url": "https://pub-demo123.r2.dev",
                "s3_bucket": "postqueue-media",
                "s3_region": "",
                "s3_access_key_id": "r2_key_123",
                "s3_secret_access_key": "r2_secret_123",
            },
        )
        assert ok_resp.status_code == 200
        body = ok_resp.json()
        assert body["ok"] is True
        assert body["details"]["region"] == "auto"
