"""Background task for refreshing long-lived Instagram access tokens."""

import asyncio
import logging
import sys
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.auth import get_accounts_needing_token_refresh, update_account_token
from app.config import Settings, get_settings
from app.meta import MetaAPIError, MetaInstagramClient
from app.security import (
    TokenDecryptionError,
    TokenEncryptionError,
    decrypt_token,
    encrypt_token,
)
from app.settings_store import resolve_effective_settings_from_conn
from worker.celery_app import celery_app

logger = logging.getLogger(__name__)


async def _refresh_single_account(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    account: dict[str, Any],
    client: MetaInstagramClient,
    settings: Settings,
    injected_client: MetaInstagramClient | None,
    encryption_key: str,
) -> bool:
    account_id = account["id"]
    raw_mode = account.get("auth_mode")
    account_auth_mode = "unified_login" if raw_mode == "unified_login" else "instagram_login"
    active_client = (
        injected_client
        if injected_client is not None
        else MetaInstagramClient(
            app_id=settings.meta_app_id,
            app_secret=settings.meta_app_secret.get_secret_value(),
            redirect_uri=settings.meta_redirect_uri,
            api_version=settings.meta_api_version,
            auth_mode=account_auth_mode,
            config_id=settings.meta_config_id,
        )
        if account_auth_mode == "unified_login"
        else client
    )
    try:
        current_token = decrypt_token(account["access_token_enc"], encryption_key)
        if account_auth_mode == "unified_login":
            if not active_client.app_id.strip() or not active_client.app_secret.strip():
                logger.warning(
                    "Skipping Unified Login token refresh for account_id=%s "
                    "(missing Meta App credentials)",
                    account_id,
                )
                return False
            new_token = await active_client.refresh_business_system_user_token(current_token)
        else:
            new_token = await active_client.refresh_long_lived_token(current_token)
        new_token_enc = encrypt_token(new_token.access_token, encryption_key)
        new_expires_at = datetime.now(UTC) + timedelta(seconds=new_token.expires_in)

        async with conn.transaction():
            await update_account_token(
                conn,
                account_id=account_id,
                access_token_enc=new_token_enc,
                token_expires_at=new_expires_at,
            )
    except (TokenDecryptionError, TokenEncryptionError, MetaAPIError) as exc:
        logger.warning(
            "Failed to refresh token for account_id=%s (%s): %s",
            account_id,
            type(exc).__name__,
            exc,
        )
        return False

    logger.info("Refreshed Instagram token for account_id=%s", account_id)
    return True


async def _refresh_with_connection(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    settings: Settings,
    meta_client: MetaInstagramClient | None,
    encryption_key: str,
) -> dict[str, int]:
    effective_settings, _ = await resolve_effective_settings_from_conn(conn, settings)
    client = meta_client or MetaInstagramClient(
        app_id=effective_settings.meta_app_id,
        app_secret=effective_settings.meta_app_secret.get_secret_value(),
        redirect_uri=effective_settings.meta_redirect_uri,
        api_version=effective_settings.meta_api_version,
    )
    accounts = await get_accounts_needing_token_refresh(
        conn,
        threshold_days=effective_settings.token_refresh_threshold_days,
    )
    checked = len(accounts)
    refreshed = 0
    failed = 0

    for account in accounts:
        ok = await _refresh_single_account(
            conn,
            account=account,
            client=client,
            settings=effective_settings,
            injected_client=meta_client,
            encryption_key=encryption_key,
        )
        if ok:
            refreshed += 1
        else:
            failed += 1

    return {"checked": checked, "refreshed": refreshed, "failed": failed}


async def refresh_expiring_tokens_async(
    *,
    settings: Settings,
    meta_client: MetaInstagramClient | None = None,
    conn: psycopg.AsyncConnection[dict[str, Any]] | None = None,
) -> dict[str, int]:
    """Refresh all eligible long-lived Instagram tokens nearing expiration."""
    encryption_key = settings.token_encryption_key.get_secret_value().strip()
    if not encryption_key:
        raise TokenEncryptionError("Token encryption key is not configured")

    if conn is not None:
        return await _refresh_with_connection(
            conn,
            settings=settings,
            meta_client=meta_client,
            encryption_key=encryption_key,
        )

    async with await psycopg.AsyncConnection.connect(
        settings.database_url,
        autocommit=True,
        row_factory=dict_row,
    ) as managed_conn:
        return await _refresh_with_connection(
            managed_conn,
            settings=settings,
            meta_client=meta_client,
            encryption_key=encryption_key,
        )


@celery_app.task(name="worker.tokens.refresh_expiring_tokens")
def refresh_expiring_tokens() -> dict[str, int]:
    """Celery task wrapper to refresh expiring Instagram access tokens."""
    settings = get_settings()
    if sys.platform == "win32":
        return asyncio.run(
            refresh_expiring_tokens_async(settings=settings),
            loop_factory=asyncio.SelectorEventLoop,
        )
    return asyncio.run(refresh_expiring_tokens_async(settings=settings))
