"""Instagram Login OAuth routes and pure SQL account repository."""

import hmac
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel

from app.config import Settings
from app.db import get_db_conn
from app.logging import redact_secrets
from app.meta import MetaAPIError, MetaInstagramClient, UnsupportedAccountTypeError
from app.security import (
    TokenEncryptionError,
    create_oauth_state,
    encrypt_token,
    verify_oauth_state,
)
from app.settings_store import get_effective_settings, is_configured_value

logger = logging.getLogger(__name__)

OAUTH_STATE_COOKIE_NAME = "postqueue_oauth_state"
OAUTH_STATE_COOKIE_PATH = "/auth/instagram"

router = APIRouter(prefix="/auth", tags=["auth"])


class AccountResponse(BaseModel):
    """Public representation of a connected Instagram account without token fields."""

    id: UUID
    ig_user_id: str
    username: str
    account_type: Literal["business", "creator"]
    token_expires_at: datetime
    created_at: datetime
    updated_at: datetime


async def upsert_account(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    ig_user_id: str,
    username: str,
    account_type: str,
    access_token_enc: str,
    token_expires_at: datetime,
) -> dict[str, Any]:
    """Insert or update a connected Instagram account and return safe metadata."""
    cursor = await conn.execute(
        """
        INSERT INTO accounts (
            ig_user_id,
            username,
            account_type,
            access_token_enc,
            token_expires_at
        )
        VALUES (%s, %s, %s, %s, %s)
        ON CONFLICT (ig_user_id) DO UPDATE SET
            username = EXCLUDED.username,
            account_type = EXCLUDED.account_type,
            access_token_enc = EXCLUDED.access_token_enc,
            token_expires_at = EXCLUDED.token_expires_at,
            updated_at = NOW()
        RETURNING
            id,
            ig_user_id,
            username,
            account_type,
            token_expires_at,
            created_at,
            updated_at
        """,
        (ig_user_id, username, account_type, access_token_enc, token_expires_at),
    )
    row = await cursor.fetchone()
    if row is None:
        raise RuntimeError("Failed to persist Instagram account")
    return row


async def list_accounts(conn: psycopg.AsyncConnection[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return all connected Instagram accounts ordered from newest to oldest."""
    cursor = await conn.execute(
        """
        SELECT
            id,
            ig_user_id,
            username,
            account_type,
            token_expires_at,
            created_at,
            updated_at
        FROM accounts
        ORDER BY created_at DESC
        """
    )
    return await cursor.fetchall()


async def get_accounts_needing_token_refresh(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    threshold_days: int,
    min_token_age_hours: int = 24,
) -> list[dict[str, Any]]:
    """Fetch accounts whose long-lived tokens are eligible for proactive refresh."""
    cursor = await conn.execute(
        """
        SELECT
            id,
            ig_user_id,
            account_type,
            access_token_enc,
            token_expires_at
        FROM accounts
        WHERE token_expires_at > NOW()
          AND token_expires_at <= NOW() + make_interval(days => %s)
          AND updated_at <= NOW() - make_interval(hours => %s)
        ORDER BY token_expires_at ASC
        """,
        (threshold_days, min_token_age_hours),
    )
    return await cursor.fetchall()


async def update_account_token(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    account_id: UUID,
    access_token_enc: str,
    token_expires_at: datetime,
) -> bool:
    """Update an account's encrypted access token and expiration timestamp."""
    cursor = await conn.execute(
        """
        UPDATE accounts
        SET access_token_enc = %s,
            token_expires_at = %s,
            updated_at = NOW()
        WHERE id = %s
        """,
        (access_token_enc, token_expires_at, account_id),
    )
    return cursor.rowcount > 0


async def get_app_settings(request: Request) -> Settings:
    """Retrieve effective runtime settings overlaid from PostgreSQL when available."""
    return await get_effective_settings(request)


def get_meta_client(
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> MetaInstagramClient:
    """Build a configured MetaInstagramClient or return 503 if credentials are missing."""
    app_id = settings.meta_app_id.strip()
    app_secret = settings.meta_app_secret.get_secret_value().strip()
    if not is_configured_value(app_id) or not is_configured_value(app_secret):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Instagram OAuth is not configured",
        )
    return MetaInstagramClient(
        app_id=app_id,
        app_secret=app_secret,
        redirect_uri=settings.meta_redirect_uri,
        api_version=settings.meta_api_version,
    )


def _get_encryption_key(settings: Settings) -> str:
    key = settings.token_encryption_key.get_secret_value().strip()
    if not key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token encryption key is not configured",
        )
    return key


def _wants_html(request: Request) -> bool:
    return "text/html" in request.headers.get("accept", "").lower()


def _callback_error_response(
    request: Request,
    status_code: int,
    detail: str,
) -> JSONResponse | RedirectResponse:
    if _wants_html(request):
        response: JSONResponse | RedirectResponse = RedirectResponse(
            url=f"/?oauth_error={quote(detail)}#accounts",
            status_code=status.HTTP_302_FOUND,
        )
    else:
        response = JSONResponse(status_code=status_code, content={"detail": detail})
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME, path=OAUTH_STATE_COOKIE_PATH)
    return response


@router.get("/instagram/login")
async def instagram_login(
    settings: Annotated[Settings, Depends(get_app_settings)],
    meta_client: Annotated[MetaInstagramClient, Depends(get_meta_client)],
) -> RedirectResponse:
    """Initiate Instagram Login OAuth flow with a signed CSRF state cookie."""
    encryption_key = _get_encryption_key(settings)
    try:
        state = create_oauth_state(encryption_key)
    except TokenEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid token encryption key configuration",
        ) from exc

    authorize_url = meta_client.build_authorize_url(state)
    response = RedirectResponse(url=authorize_url, status_code=status.HTTP_302_FOUND)
    response.set_cookie(
        key=OAUTH_STATE_COOKIE_NAME,
        value=state,
        httponly=True,
        samesite="lax",
        secure=settings.app_env == "production",
        max_age=settings.oauth_state_ttl_seconds,
        path=OAUTH_STATE_COOKIE_PATH,
    )
    return response


@router.get("/instagram/callback", response_model=AccountResponse)
async def instagram_callback(
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
    meta_client: Annotated[MetaInstagramClient, Depends(get_meta_client)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    error_description: str | None = None,
    error_reason: str | None = None,
) -> JSONResponse | RedirectResponse:
    """Handle Instagram OAuth callback, validate account type, and store encrypted token."""
    if error:
        reason = redact_secrets(error_description or error_reason or error)
        return _callback_error_response(
            request,
            status.HTTP_400_BAD_REQUEST,
            f"Instagram authorization failed: {reason}",
        )

    if not code or not code.strip() or not state or not state.strip():
        return _callback_error_response(
            request,
            status.HTTP_400_BAD_REQUEST,
            "Missing OAuth code or state",
        )

    encryption_key = settings.token_encryption_key.get_secret_value().strip()
    if not encryption_key:
        return _callback_error_response(
            request,
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Token encryption key is not configured",
        )

    cookie_state = request.cookies.get(OAUTH_STATE_COOKIE_NAME)
    if (
        not cookie_state
        or not hmac.compare_digest(cookie_state, state)
        or not verify_oauth_state(
            state,
            encryption_key,
            max_age_seconds=settings.oauth_state_ttl_seconds,
        )
    ):
        return _callback_error_response(
            request,
            status.HTTP_400_BAD_REQUEST,
            "Invalid or expired OAuth state",
        )

    try:
        short_token = await meta_client.exchange_code_for_short_lived_token(code)
        long_token = await meta_client.exchange_for_long_lived_token(short_token.access_token)
        profile = await meta_client.get_user_profile(long_token.access_token)
    except UnsupportedAccountTypeError as exc:
        return _callback_error_response(request, status.HTTP_400_BAD_REQUEST, str(exc))
    except MetaAPIError as exc:
        logger.warning(
            "Instagram OAuth callback failed with Meta API error (status=%s code=%s)",
            exc.status_code,
            exc.error_code,
        )
        return _callback_error_response(
            request,
            status.HTTP_502_BAD_GATEWAY,
            f"Meta API error: {exc}",
        )

    try:
        encrypted_token = encrypt_token(long_token.access_token, encryption_key)
    except TokenEncryptionError:
        return _callback_error_response(
            request,
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Invalid token encryption key configuration",
        )

    token_expires_at = datetime.now(UTC) + timedelta(seconds=long_token.expires_in)

    async with conn.transaction():
        account_row = await upsert_account(
            conn,
            ig_user_id=profile.ig_user_id,
            username=profile.username,
            account_type=profile.account_type,
            access_token_enc=encrypted_token,
            token_expires_at=token_expires_at,
        )

    logger.info(
        "Connected Instagram account id=%s account_type=%s",
        account_row["id"],
        account_row["account_type"],
    )

    if _wants_html(request):
        response: JSONResponse | RedirectResponse = RedirectResponse(
            url=f"/?connected={quote(profile.username)}#accounts",
            status_code=status.HTTP_302_FOUND,
        )
    else:
        payload = AccountResponse.model_validate(account_row).model_dump(mode="json")
        response = JSONResponse(status_code=status.HTTP_200_OK, content=payload)
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME, path=OAUTH_STATE_COOKIE_PATH)
    return response


@router.get("/accounts", response_model=list[AccountResponse])
async def get_accounts(
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> list[AccountResponse]:
    """List connected Instagram accounts without exposing stored access tokens."""
    rows = await list_accounts(conn)
    return [AccountResponse.model_validate(row) for row in rows]
