"""Base health, security, logging, and migration tests."""

import logging
import os
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient

import app.main as main_module
from app.config import Settings
from app.db import apply_migrations_async
from app.logging import SecretRedactingFilter
from app.main import create_app
from app.security import (
    TokenDecryptionError,
    TokenEncryptionError,
    decrypt_token,
    encrypt_token,
    generate_encryption_key,
)


class _DummyPool:
    """Minimal async pool stub for testing FastAPI lifespan without PostgreSQL."""

    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True


def test_encrypt_decrypt_roundtrip() -> None:
    key = generate_encryption_key()
    plaintext = "IGQ_example_long_lived_token_123456"

    ciphertext = encrypt_token(plaintext, key)

    assert ciphertext != plaintext
    assert plaintext not in ciphertext
    assert decrypt_token(ciphertext, key) == plaintext


def test_encrypt_token_rejects_empty_or_invalid_inputs() -> None:
    key = generate_encryption_key()
    secret_value = "super_secret_token_value"

    with pytest.raises(TokenEncryptionError):
        encrypt_token("", key)

    with pytest.raises(TokenEncryptionError) as exc_info:
        encrypt_token(secret_value, "not-a-valid-key")

    assert secret_value not in str(exc_info.value)
    assert "not-a-valid-key" not in str(exc_info.value)


def test_decrypt_token_rejects_wrong_key_and_tampered_ciphertext() -> None:
    key_a = generate_encryption_key()
    key_b = generate_encryption_key()
    secret_value = "IGQ_sensitive_token_payload"
    ciphertext = encrypt_token(secret_value, key_a)

    with pytest.raises(TokenDecryptionError) as wrong_key_exc:
        decrypt_token(ciphertext, key_b)
    assert secret_value not in str(wrong_key_exc.value)

    tampered = f"{ciphertext[:-4]}XXXX"
    with pytest.raises(TokenDecryptionError) as tampered_exc:
        decrypt_token(tampered, key_a)
    assert secret_value not in str(tampered_exc.value)


def test_secret_redacting_filter_masks_sensitive_values() -> None:
    flt = SecretRedactingFilter()

    record = logging.LogRecord(
        name="postqueue.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=(
            "OAuth call failed for URL https://graph.instagram.com/me?access_token=%s "
            "client_secret=%s header=Bearer %s db=%s"
        ),
        args=(
            "IGQWRP1234567890ABCDEF",
            "meta_secret_987654",
            "tok_bearer_secret",
            "postgresql://postqueue:db_pass_123@postgres:5432/postqueue",
        ),
        exc_info=None,
    )

    assert flt.filter(record) is True
    rendered = record.getMessage()

    assert "IGQWRP1234567890ABCDEF" not in rendered
    assert "meta_secret_987654" not in rendered
    assert "tok_bearer_secret" not in rendered
    assert "db_pass_123" not in rendered
    assert "[REDACTED]" in rendered

    json_record = logging.LogRecord(
        name="postqueue.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg='{"access_token": "IGAA_secret_value_123", "ok": true}',
        args=None,
        exc_info=None,
    )
    assert flt.filter(json_record) is True
    assert "IGAA_secret_value_123" not in json_record.getMessage()
    assert "[REDACTED]" in json_record.getMessage()


def test_health_endpoint_ok(monkeypatch: pytest.MonkeyPatch, test_settings: Settings) -> None:
    dummy_pool = _DummyPool()

    async def fake_check_db_health(pool: object) -> bool:
        return pool is dummy_pool

    monkeypatch.setattr(main_module, "create_pool", lambda _url: dummy_pool)
    monkeypatch.setattr(main_module, "check_db_health", fake_check_db_health)

    application = create_app(test_settings)
    with TestClient(application) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
    assert dummy_pool.opened is True
    assert dummy_pool.closed is True


def test_health_endpoint_degraded_when_db_down(
    monkeypatch: pytest.MonkeyPatch,
    test_settings: Settings,
) -> None:
    dummy_pool = _DummyPool()

    async def fake_check_db_health(_pool: object) -> bool:
        return False

    monkeypatch.setattr(main_module, "create_pool", lambda _url: dummy_pool)
    monkeypatch.setattr(main_module, "check_db_health", fake_check_db_health)

    application = create_app(test_settings)
    with TestClient(application) as client:
        response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "error"}


def test_health_endpoint_degraded_without_pool(test_settings: Settings) -> None:
    application = create_app(test_settings)
    client = TestClient(application)
    response = client.get("/health")

    assert response.status_code == 503
    assert response.json() == {"status": "degraded", "database": "error"}


def test_initial_migration_sql_contains_core_tables() -> None:
    migration_path = Path(__file__).resolve().parent.parent / "migrations" / "001_init.sql"
    assert migration_path.is_file()

    sql = migration_path.read_text(encoding="utf-8")
    for expected in (
        "CREATE TABLE IF NOT EXISTS accounts",
        "CREATE TABLE IF NOT EXISTS scheduled_posts",
        "CREATE TABLE IF NOT EXISTS publish_attempts",
        "ig_user_id",
        "access_token_enc",
        "published_media_id",
        "permalink",
        "status_code",
    ):
        assert expected in sql


@pytest.mark.asyncio
async def test_migrations_idempotency_and_health_with_postgres() -> None:
    test_db_url = os.getenv("TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("TEST_DATABASE_URL is not set")

    await apply_migrations_async(test_db_url)
    second_run = await apply_migrations_async(test_db_url)
    assert second_run == []

    async with await psycopg.AsyncConnection.connect(test_db_url) as conn:
        cursor = await conn.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = 'public'
              AND table_name IN (
                  'accounts',
                  'scheduled_posts',
                  'publish_attempts',
                  'schema_migrations'
              )
            """
        )
        rows = await cursor.fetchall()
        table_names = {row[0] for row in rows}

    assert table_names == {
        "accounts",
        "scheduled_posts",
        "publish_attempts",
        "schema_migrations",
    }

    settings = Settings(
        app_env="test",
        auto_migrate=True,
        database_url=test_db_url,
        token_encryption_key=generate_encryption_key(),
    )
    application = create_app(settings)
    with TestClient(application) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}
