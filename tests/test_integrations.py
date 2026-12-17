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
from app.meta import INSTAGRAM_GRAPH_BASE_URL, INSTAGRAM_OAUTH_TOKEN_URL, MetaInstagramClient
from app.security import create_oauth_state, decrypt_token, generate_encryption_key
from app.settings_store import (
    apply_runtime_overrides,
    is_configured_value,
    save_runtime_overrides,
)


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
            ig_user_id, username, account_type, token_enc, token_expires_at = params
            from datetime import UTC, datetime
            from uuid import uuid4

            now = datetime.now(UTC)
            row = {
                "id": uuid4(),
                "ig_user_id": ig_user_id,
                "username": username,
                "account_type": account_type,
                "access_token_enc": token_enc,
                "token_expires_at": token_expires_at,
                "created_at": now,
                "updated_at": now,
            }
            self.accounts.append(row)
            return _CursorStub([row])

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
    assert browser_resp.headers["location"] == "/?connected=meuestudio#accounts"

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
        lambda _s: MetaInstagramClient(
            app_id="",
            app_secret="",
            redirect_uri="http://localhost:8000/auth/instagram/callback",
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
        lambda _s: MetaInstagramClient(
            app_id="",
            app_secret="",
            redirect_uri="http://localhost:8000/auth/instagram/callback",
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
