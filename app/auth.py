"""Instagram Login OAuth routes and pure SQL account repository."""

import hmac
import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from urllib.parse import quote
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from app.config import Settings
from app.db import get_db_conn
from app.logging import redact_secrets
from app.meta import MetaAPIError, MetaAuthMode, MetaInstagramClient, UnsupportedAccountTypeError
from app.security import (
    TokenDecryptionError,
    TokenEncryptionError,
    create_oauth_state,
    decrypt_token,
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
    auth_mode: MetaAuthMode = "instagram_login"
    client_business_id: str | None = None
    token_expires_at: datetime
    created_at: datetime
    updated_at: datetime


class ConnectTokenRequest(BaseModel):
    """Payload to connect Instagram accounts using an official Meta access token."""

    access_token: str
    auth_mode: Literal["auto", "unified_login", "instagram_login"] = "auto"
    expires_in_days: int = Field(default=60, ge=1, le=365)


class AccountQuotaResponse(BaseModel):
    """Live Instagram content publishing quota summary for a connected account."""

    account_id: UUID
    username: str
    quota_usage: int
    quota_total: int
    remaining: int
    quota_duration: int | None = None


async def upsert_account(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    ig_user_id: str,
    username: str,
    account_type: str,
    access_token_enc: str,
    token_expires_at: datetime,
    auth_mode: MetaAuthMode = "instagram_login",
    client_business_id: str | None = None,
) -> dict[str, Any]:
    """Insert or update a connected Instagram account and return safe metadata."""
    if auth_mode == "instagram_login" and client_business_id is None:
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
                auth_mode = 'instagram_login',
                updated_at = NOW()
            RETURNING
                id,
                ig_user_id,
                username,
                account_type,
                auth_mode,
                client_business_id,
                token_expires_at,
                created_at,
                updated_at
            """,
            (ig_user_id, username, account_type, access_token_enc, token_expires_at),
        )
    else:
        cursor = await conn.execute(
            """
            INSERT INTO accounts (
                ig_user_id,
                username,
                account_type,
                access_token_enc,
                token_expires_at,
                auth_mode,
                client_business_id
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (ig_user_id) DO UPDATE SET
                username = EXCLUDED.username,
                account_type = EXCLUDED.account_type,
                access_token_enc = EXCLUDED.access_token_enc,
                token_expires_at = EXCLUDED.token_expires_at,
                auth_mode = EXCLUDED.auth_mode,
                client_business_id = COALESCE(
                    EXCLUDED.client_business_id,
                    accounts.client_business_id
                ),
                updated_at = NOW()
            RETURNING
                id,
                ig_user_id,
                username,
                account_type,
                auth_mode,
                client_business_id,
                token_expires_at,
                created_at,
                updated_at
            """,
            (
                ig_user_id,
                username,
                account_type,
                access_token_enc,
                token_expires_at,
                auth_mode,
                client_business_id,
            ),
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
            auth_mode,
            client_business_id,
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
            auth_mode,
            client_business_id,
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


async def get_account_for_verification(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    account_id: UUID,
) -> dict[str, Any] | None:
    """Fetch an account row including encrypted token for quota/profile checks."""
    cursor = await conn.execute(
        """
        SELECT
            id,
            ig_user_id,
            username,
            account_type,
            auth_mode,
            client_business_id,
            access_token_enc,
            token_expires_at
        FROM accounts
        WHERE id = %s
        """,
        (account_id,),
    )
    return await cursor.fetchone()


async def delete_account(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    account_id: UUID,
) -> bool:
    """Delete a connected Instagram account and its cascaded posts."""
    cursor = await conn.execute(
        "DELETE FROM accounts WHERE id = %s",
        (account_id,),
    )
    return cursor.rowcount > 0


async def get_app_settings(request: Request) -> Settings:
    """Retrieve effective runtime settings overlaid from PostgreSQL when available."""
    return await get_effective_settings(request)


def build_token_verify_client(
    settings: Settings,
    *,
    auth_mode: MetaAuthMode = "instagram_login",
) -> MetaInstagramClient:
    """Build a MetaInstagramClient configured with the active Graph API version and auth mode."""
    return MetaInstagramClient(
        app_id=settings.meta_app_id.strip(),
        app_secret=settings.meta_app_secret.get_secret_value().strip(),
        redirect_uri=settings.meta_redirect_uri,
        api_version=settings.meta_api_version,
        auth_mode=auth_mode,
        config_id=settings.meta_config_id.strip(),
    )


def get_meta_client(
    request: Request,
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> MetaInstagramClient:
    """Build a configured MetaInstagramClient or redirect/503 if credentials are missing."""
    app_id = settings.meta_app_id.strip()
    app_secret = settings.meta_app_secret.get_secret_value().strip()
    auth_mode: MetaAuthMode = settings.meta_auth_mode
    config_id = settings.meta_config_id.strip()

    missing_core = not is_configured_value(app_id) or not is_configured_value(app_secret)
    missing_config_id = auth_mode == "unified_login" and not is_configured_value(config_id)
    if missing_core or missing_config_id:
        if _wants_html(request):
            err_text = (
                "Configure o Meta App ID, App Secret e Config ID antes de usar o Login Unificado"
                if missing_config_id
                else "Configure o App ID e App Secret da Meta antes de usar o OAuth"
            )
            msg = quote(err_text)
            raise HTTPException(
                status_code=status.HTTP_302_FOUND,
                detail="Instagram OAuth is not configured",
                headers={"Location": f"/?oauth_error={msg}#settings"},
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Instagram OAuth is not configured",
        )
    return MetaInstagramClient(
        app_id=app_id,
        app_secret=app_secret,
        redirect_uri=settings.meta_redirect_uri,
        api_version=settings.meta_api_version,
        auth_mode=auth_mode,
        config_id=config_id,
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
        if meta_client.auth_mode == "unified_login":
            long_token = await meta_client.exchange_code_for_unified_token(code)
            profiles, client_business_id = await meta_client.get_unified_assigned_accounts(
                long_token.access_token
            )
        else:
            short_token = await meta_client.exchange_code_for_short_lived_token(code)
            long_token = await meta_client.exchange_for_long_lived_token(short_token.access_token)
            single_profile = await meta_client.get_user_profile(long_token.access_token)
            profiles = [single_profile]
            client_business_id = None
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

    saved_rows: list[dict[str, Any]] = []
    async with conn.transaction():
        for profile in profiles:
            row = await upsert_account(
                conn,
                ig_user_id=profile.ig_user_id,
                username=profile.username,
                account_type=profile.account_type,
                access_token_enc=encrypted_token,
                token_expires_at=token_expires_at,
                auth_mode=meta_client.auth_mode,
                client_business_id=client_business_id,
            )
            saved_rows.append(row)

    primary_row = saved_rows[0]
    logger.info(
        "Connected %d Instagram account(s) auth_mode=%s primary_id=%s",
        len(saved_rows),
        meta_client.auth_mode,
        primary_row["id"],
    )

    if _wants_html(request):
        response: JSONResponse | RedirectResponse = RedirectResponse(
            url=f"/?connected={quote(primary_row['username'])}&count={len(saved_rows)}#accounts",
            status_code=status.HTTP_302_FOUND,
        )
    else:
        payload = AccountResponse.model_validate(primary_row).model_dump(mode="json")
        response = JSONResponse(status_code=status.HTTP_200_OK, content=payload)
    response.delete_cookie(OAUTH_STATE_COOKIE_NAME, path=OAUTH_STATE_COOKIE_PATH)
    return response


@router.post(
    "/instagram/token",
    status_code=status.HTTP_201_CREATED,
    response_model=AccountResponse,
)
async def connect_with_official_token(
    payload: ConnectTokenRequest,
    response: Response,
    settings: Annotated[Settings, Depends(get_app_settings)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> AccountResponse:
    """Validate an official Meta token (Unified Login or Instagram Login) and save accounts."""
    clean_token = payload.access_token.strip()
    if not clean_token:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Access token cannot be empty",
        )

    encryption_key = _get_encryption_key(settings)
    if payload.auth_mode == "auto":
        resolved_mode: MetaAuthMode = (
            "unified_login" if clean_token.startswith("EAA") else "instagram_login"
        )
    else:
        resolved_mode = payload.auth_mode

    client = build_token_verify_client(settings, auth_mode=resolved_mode)

    try:
        if resolved_mode == "unified_login":
            profiles, client_business_id = await client.get_unified_assigned_accounts(clean_token)
        else:
            single_profile = await client.get_user_profile(clean_token)
            profiles = [single_profile]
            client_business_id = None
    except UnsupportedAccountTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc
    except MetaAPIError as exc:
        code = (
            status.HTTP_400_BAD_REQUEST
            if exc.status_code in {400, 401, 403}
            else status.HTTP_502_BAD_GATEWAY
        )
        raise HTTPException(status_code=code, detail=f"Meta API error: {exc}") from exc

    try:
        encrypted_token = encrypt_token(clean_token, encryption_key)
    except TokenEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid token encryption key configuration",
        ) from exc

    token_expires_at = datetime.now(UTC) + timedelta(days=payload.expires_in_days)
    saved_rows: list[dict[str, Any]] = []
    async with conn.transaction():
        for profile in profiles:
            row = await upsert_account(
                conn,
                ig_user_id=profile.ig_user_id,
                username=profile.username,
                account_type=profile.account_type,
                access_token_enc=encrypted_token,
                token_expires_at=token_expires_at,
                auth_mode=resolved_mode,
                client_business_id=client_business_id,
            )
            saved_rows.append(row)

    primary_row = saved_rows[0]
    logger.info(
        "Connected %d Instagram account(s) via token auth_mode=%s primary_id=%s",
        len(saved_rows),
        resolved_mode,
        primary_row["id"],
    )
    response.headers["X-Connected-Accounts-Count"] = str(len(saved_rows))
    return AccountResponse.model_validate(primary_row)


@router.get("/accounts", response_model=list[AccountResponse])
async def get_accounts(
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> list[AccountResponse]:
    """List connected Instagram accounts without exposing stored access tokens."""
    rows = await list_accounts(conn)
    return [AccountResponse.model_validate(row) for row in rows]


@router.get("/accounts/{account_id}/quota", response_model=AccountQuotaResponse)
async def get_account_quota(
    account_id: UUID,
    settings: Annotated[Settings, Depends(get_app_settings)],
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> AccountQuotaResponse:
    """Query live Instagram content_publishing_limit quota for a connected account."""
    account = await get_account_for_verification(conn, account_id)
    if account is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )

    if account["token_expires_at"] <= datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Instagram access token has expired; reconnect account",
        )

    encryption_key = _get_encryption_key(settings)
    try:
        access_token = decrypt_token(account["access_token_enc"], encryption_key)
    except TokenDecryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to decrypt account access token",
        ) from exc

    raw_mode = account.get("auth_mode")
    account_auth_mode: MetaAuthMode = (
        "unified_login" if raw_mode == "unified_login" else "instagram_login"
    )
    client = build_token_verify_client(settings, auth_mode=account_auth_mode)
    try:
        limit = await client.get_content_publishing_limit(account["ig_user_id"], access_token)
    except MetaAPIError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Meta API error: {exc}",
        ) from exc

    return AccountQuotaResponse(
        account_id=account["id"],
        username=account["username"],
        quota_usage=limit.quota_usage,
        quota_total=limit.quota_total,
        remaining=limit.remaining,
        quota_duration=limit.quota_duration,
    )


@router.delete("/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_account(
    account_id: UUID,
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> Response:
    """Disconnect and delete a connected Instagram account."""
    async with conn.transaction():
        deleted = await delete_account(conn, account_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Account not found",
        )
    return Response(status_code=status.HTTP_204_NO_CONTENT)
