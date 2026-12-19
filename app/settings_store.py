"""Pure SQL runtime integration settings store with Fernet-encrypted secrets."""

import logging
from contextlib import asynccontextmanager
from typing import Any, Literal

from fastapi import Request
from pydantic import SecretStr

from app.config import Settings
from app.security import TokenDecryptionError, decrypt_token, encrypt_token

logger = logging.getLogger(__name__)

StorageProvider = Literal["local", "r2", "s3", "minio"]

PLACEHOLDER_VALUES: frozenset[str] = frozenset(
    {
        "your_meta_app_id",
        "your_meta_app_secret",
        "your_meta_config_id",
        "change_me_s3_access_key",
        "change_me_s3_secret_key",
        "change_me_generate_fernet_key",
        "change_me_postgres_password",
    }
)

SECRET_RUNTIME_KEYS: frozenset[str] = frozenset(
    {
        "meta_app_secret",
        "s3_secret_access_key",
    }
)

PLAIN_RUNTIME_KEYS: frozenset[str] = frozenset(
    {
        "storage_backend",
        "storage_provider",
        "local_media_dir",
        "local_media_public_base_url",
        "media_cleanup_policy",
        "s3_endpoint_url",
        "s3_public_base_url",
        "s3_bucket",
        "s3_region",
        "s3_access_key_id",
        "meta_app_id",
        "meta_config_id",
        "meta_auth_mode",
        "meta_redirect_uri",
        "meta_api_version",
    }
)

ALLOWED_RUNTIME_KEYS: frozenset[str] = PLAIN_RUNTIME_KEYS | SECRET_RUNTIME_KEYS
VALID_PROVIDERS: frozenset[str] = frozenset({"local", "r2", "s3", "minio"})


def is_configured_value(raw: str | None) -> bool:
    """Return True if a setting value is non-empty and not an example placeholder."""
    if not raw:
        return False
    cleaned = raw.strip()
    return bool(cleaned and cleaned not in PLACEHOLDER_VALUES)


def clean_configured_value(raw: str | None) -> str:
    """Return stripped value or empty string if unset or matching a placeholder."""
    if not is_configured_value(raw):
        return ""
    return (raw or "").strip()


def infer_storage_provider(
    settings: Settings,
    explicit_provider: str | None = None,
) -> StorageProvider:
    """Infer user-facing storage provider (local, r2, s3, or minio) safely."""
    if settings.storage_backend == "local":
        return "local"

    if explicit_provider in {"r2", "s3", "minio"}:
        return explicit_provider  # type: ignore[return-value]

    endpoint = settings.s3_endpoint_url.strip().lower()
    if not endpoint or "r2.cloudflarestorage.com" in endpoint:
        return "r2"
    if "minio" in endpoint or endpoint.startswith("http://localhost:9000"):
        return "minio"
    return "s3"


async def load_runtime_rows(conn: Any) -> dict[str, tuple[str, bool]]:
    """Fetch persisted runtime_settings rows without failing on unavailable/stub DBs."""
    if conn is None or not hasattr(conn, "execute"):
        return {}

    try:
        cursor = await conn.execute(
            """
            SELECT key, value, is_secret
            FROM runtime_settings
            """
        )
        rows = await cursor.fetchall()
    except Exception as exc:
        logger.debug("Skipping runtime_settings lookup (%s)", type(exc).__name__)
        return {}

    parsed: dict[str, tuple[str, bool]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        key = row.get("key")
        value = row.get("value")
        is_secret = bool(row.get("is_secret", False))
        if isinstance(key, str) and key in ALLOWED_RUNTIME_KEYS and isinstance(value, str):
            parsed[key] = (value, is_secret)
    return parsed


async def save_runtime_overrides(
    conn: Any,
    updates: dict[str, str | None],
    *,
    encryption_key: str,
) -> None:
    """Persist plain and Fernet-encrypted runtime setting overrides in PostgreSQL."""
    rows_to_upsert: list[tuple[str, str, bool]] = []

    for key, raw_value in updates.items():
        if key not in ALLOWED_RUNTIME_KEYS:
            raise ValueError(f"Unsupported runtime setting key: {key}")
        if raw_value is None:
            continue

        cleaned = raw_value.strip()
        if key in SECRET_RUNTIME_KEYS:
            if not cleaned:
                continue
            encrypted = encrypt_token(cleaned, encryption_key)
            rows_to_upsert.append((key, encrypted, True))
        else:
            rows_to_upsert.append((key, cleaned, False))

    for key, stored_value, is_secret in rows_to_upsert:
        await conn.execute(
            """
            INSERT INTO runtime_settings (key, value, is_secret, updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (key) DO UPDATE SET
                value = EXCLUDED.value,
                is_secret = EXCLUDED.is_secret,
                updated_at = NOW()
            """,
            (key, stored_value, is_secret),
        )


def apply_runtime_overrides(
    base: Settings,
    rows: dict[str, tuple[str, bool]],
) -> tuple[Settings, StorageProvider]:
    """Overlay DB runtime_settings entries onto base Settings without mutating base."""
    if not rows:
        return base, infer_storage_provider(base)

    encryption_key = base.token_encryption_key.get_secret_value().strip()
    update_dict: dict[str, Any] = {}
    explicit_provider: str | None = None

    for key, (raw_value, is_secret) in rows.items():
        if key == "storage_provider":
            if raw_value in VALID_PROVIDERS:
                explicit_provider = raw_value
            continue

        if not hasattr(base, key):
            continue

        if is_secret:
            if not encryption_key:
                logger.warning("Skipping encrypted runtime setting key=%s (missing key)", key)
                continue
            try:
                decrypted = decrypt_token(raw_value, encryption_key)
            except TokenDecryptionError:
                logger.warning("Failed to decrypt runtime setting key=%s", key)
                continue
            update_dict[key] = SecretStr(decrypted)
        else:
            if key == "storage_backend" and raw_value not in {"local", "s3"}:
                continue
            if key == "media_cleanup_policy" and raw_value not in {"none", "delete", "archive"}:
                continue
            if key == "meta_auth_mode" and raw_value not in {"unified_login", "instagram_login"}:
                continue
            update_dict[key] = raw_value

    effective = base.model_copy(update=update_dict) if update_dict else base
    provider = infer_storage_provider(effective, explicit_provider=explicit_provider)
    return effective, provider


@asynccontextmanager
async def _borrow_pool_conn(pool: Any):
    try:
        ctx = pool.connection(timeout=1.5)
    except TypeError:
        ctx = pool.connection()
    async with ctx as conn:
        yield conn


async def resolve_effective_settings_from_conn(
    conn: Any,
    base: Settings,
) -> tuple[Settings, StorageProvider]:
    """Resolve effective Settings + storage provider using an active DB connection."""
    rows = await load_runtime_rows(conn)
    return apply_runtime_overrides(base, rows)


async def resolve_effective_settings_from_pool(
    pool: Any,
    base: Settings,
) -> tuple[Settings, StorageProvider]:
    """Resolve effective Settings + storage provider from an async pool safely."""
    if pool is None or not hasattr(pool, "connection"):
        return base, infer_storage_provider(base)

    try:
        async with _borrow_pool_conn(pool) as conn:
            return await resolve_effective_settings_from_conn(conn, base)
    except Exception as exc:
        logger.debug("Using base settings (pool unavailable: %s)", type(exc).__name__)
        return base, infer_storage_provider(base)


async def get_effective_settings(request: Request) -> Settings:
    """FastAPI dependency returning Settings overlaid with persisted DB overrides."""
    base: Settings = request.app.state.settings
    pool = getattr(request.app.state, "db_pool", None)
    effective, _ = await resolve_effective_settings_from_pool(pool, base)
    return effective
