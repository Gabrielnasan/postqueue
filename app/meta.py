"""Async client for the official Meta Instagram API with Instagram Login."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlencode

import httpx

from app.logging import redact_secrets

INSTAGRAM_OAUTH_AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
INSTAGRAM_OAUTH_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
INSTAGRAM_GRAPH_BASE_URL = "https://graph.instagram.com"
INSTAGRAM_LOGIN_SCOPES: tuple[str, ...] = (
    "instagram_business_basic",
    "instagram_business_content_publish",
)


class MetaAPIError(RuntimeError):
    """Raised when a Meta/Instagram API request fails or returns invalid data."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: int | None = None,
        error_type: str | None = None,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.error_type = error_type
        super().__init__(redact_secrets(message))


class UnsupportedAccountTypeError(ValueError):
    """Raised when an Instagram account is not a Business or Creator profile."""

    def __init__(self, raw_account_type: str | None) -> None:
        self.raw_account_type = raw_account_type
        super().__init__(
            "Only Instagram Business or Creator accounts can publish via the official Meta API."
        )


@dataclass(frozen=True, slots=True)
class ShortLivedTokenResponse:
    """Short-lived Instagram user access token returned from code exchange."""

    access_token: str
    user_id: str | None = None


@dataclass(frozen=True, slots=True)
class LongLivedTokenResponse:
    """Long-lived Instagram user access token (~60 days) returned by Meta Graph."""

    access_token: str
    token_type: str
    expires_in: int


@dataclass(frozen=True, slots=True)
class InstagramProfile:
    """Minimal Instagram professional profile returned by /me."""

    ig_user_id: str
    username: str
    account_type: Literal["business", "creator"]


def normalize_account_type(raw_account_type: str | None) -> Literal["business", "creator"]:
    """Normalize Meta's account_type value and reject non-professional accounts."""
    normalized = (raw_account_type or "").strip().upper()
    if normalized == "BUSINESS":
        return "business"
    if normalized in {"MEDIA_CREATOR", "CREATOR"}:
        return "creator"
    raise UnsupportedAccountTypeError(raw_account_type)


def _unwrap_payload(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        nested = data.get("data")
        if isinstance(nested, list) and nested and isinstance(nested[0], dict):
            return nested[0]
        return data
    raise MetaAPIError("Unexpected response format from Meta API")


def _build_meta_api_error(response: httpx.Response, fallback: str) -> MetaAPIError:
    message = fallback
    error_code: int | None = None
    error_type: str | None = None

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if isinstance(payload, dict):
        nested = payload.get("error")
        if isinstance(nested, dict):
            raw_message = nested.get("message")
            raw_type = nested.get("type")
            raw_code = nested.get("code")
        else:
            raw_message = payload.get("error_message") or payload.get("message")
            raw_type = payload.get("error_type")
            raw_code = payload.get("code")

        if isinstance(raw_message, str) and raw_message.strip():
            message = raw_message.strip()
        if isinstance(raw_type, str) and raw_type.strip():
            error_type = raw_type.strip()
        if isinstance(raw_code, int):
            error_code = raw_code

    return MetaAPIError(
        message,
        status_code=response.status_code,
        error_code=error_code,
        error_type=error_type,
    )


class MetaInstagramClient:
    """HTTP client for Instagram Login OAuth and token lifecycle endpoints."""

    def __init__(
        self,
        *,
        app_id: str,
        app_secret: str,
        redirect_uri: str,
        api_version: str = "v22.0",
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.redirect_uri = redirect_uri
        self.api_version = api_version
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _create_http_client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=self.timeout_seconds,
            transport=self._transport,
        )

    def build_authorize_url(
        self,
        state: str,
        scopes: Sequence[str] = INSTAGRAM_LOGIN_SCOPES,
    ) -> str:
        """Build the Instagram Login OAuth authorization URL."""
        query = urlencode(
            {
                "client_id": self.app_id,
                "redirect_uri": self.redirect_uri,
                "response_type": "code",
                "scope": ",".join(scopes),
                "state": state,
            }
        )
        return f"{INSTAGRAM_OAUTH_AUTHORIZE_URL}?{query}"

    async def _request_payload(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        network_error_message: str,
        api_error_fallback: str,
    ) -> dict[str, Any]:
        try:
            async with self._create_http_client() as client:
                response = await client.request(method, url, params=params, data=data)
        except httpx.HTTPError as exc:
            raise MetaAPIError(network_error_message) from exc

        if response.status_code >= 400:
            raise _build_meta_api_error(response, api_error_fallback)

        try:
            raw_json = response.json()
        except ValueError as exc:
            raise MetaAPIError(
                "Invalid JSON response from Meta API",
                status_code=response.status_code,
            ) from exc

        return _unwrap_payload(raw_json)

    def _parse_long_lived_token(self, payload: dict[str, Any]) -> LongLivedTokenResponse:
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise MetaAPIError("Meta API response missing long-lived access token")

        raw_expires_in = payload.get("expires_in")
        if isinstance(raw_expires_in, bool) or not isinstance(raw_expires_in, int):
            raise MetaAPIError("Meta API response missing valid expires_in")
        if raw_expires_in <= 0:
            raise MetaAPIError("Meta API returned non-positive expires_in")

        token_type = payload.get("token_type")
        resolved_type = (
            token_type.strip() if isinstance(token_type, str) and token_type.strip() else "bearer"
        )
        return LongLivedTokenResponse(
            access_token=access_token.strip(),
            token_type=resolved_type,
            expires_in=raw_expires_in,
        )

    async def exchange_code_for_short_lived_token(self, code: str) -> ShortLivedTokenResponse:
        """Exchange an OAuth authorization code for a short-lived Instagram token."""
        clean_code = code.removesuffix("#_").strip()
        if not clean_code:
            raise MetaAPIError("Authorization code is empty")

        payload = await self._request_payload(
            "POST",
            INSTAGRAM_OAUTH_TOKEN_URL,
            data={
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "grant_type": "authorization_code",
                "redirect_uri": self.redirect_uri,
                "code": clean_code,
            },
            network_error_message="Failed to reach Meta OAuth token endpoint",
            api_error_fallback="Failed to exchange authorization code",
        )

        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise MetaAPIError("Meta OAuth response missing short-lived access token")

        raw_user_id = payload.get("user_id")
        user_id = str(raw_user_id).strip() if raw_user_id is not None else None
        if user_id == "":
            user_id = None

        return ShortLivedTokenResponse(
            access_token=access_token.strip(),
            user_id=user_id,
        )

    async def exchange_for_long_lived_token(
        self,
        short_lived_token: str,
    ) -> LongLivedTokenResponse:
        """Upgrade a short-lived Instagram token to a 60-day long-lived token."""
        payload = await self._request_payload(
            "GET",
            f"{INSTAGRAM_GRAPH_BASE_URL}/access_token",
            params={
                "grant_type": "ig_exchange_token",
                "client_secret": self.app_secret,
                "access_token": short_lived_token,
            },
            network_error_message="Failed to reach Meta Graph token exchange endpoint",
            api_error_fallback="Failed to exchange for long-lived token",
        )
        return self._parse_long_lived_token(payload)

    async def get_user_profile(self, access_token: str) -> InstagramProfile:
        """Fetch the authenticated Instagram user profile and validate account_type."""
        payload = await self._request_payload(
            "GET",
            f"{INSTAGRAM_GRAPH_BASE_URL}/{self.api_version}/me",
            params={
                "fields": "user_id,username,account_type",
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta Graph profile endpoint",
            api_error_fallback="Failed to fetch Instagram user profile",
        )

        ig_user_id = str(payload.get("user_id") or payload.get("id") or "").strip()
        username = str(payload.get("username") or "").strip()
        if not ig_user_id or not username:
            raise MetaAPIError("Meta profile response missing user_id or username")

        raw_account_type = payload.get("account_type")
        account_type = normalize_account_type(
            raw_account_type if isinstance(raw_account_type, str) else None
        )
        return InstagramProfile(
            ig_user_id=ig_user_id,
            username=username,
            account_type=account_type,
        )

    async def refresh_long_lived_token(self, long_lived_token: str) -> LongLivedTokenResponse:
        """Refresh a valid long-lived Instagram token before it expires."""
        payload = await self._request_payload(
            "GET",
            f"{INSTAGRAM_GRAPH_BASE_URL}/refresh_access_token",
            params={
                "grant_type": "ig_refresh_token",
                "access_token": long_lived_token,
            },
            network_error_message="Failed to reach Meta Graph token refresh endpoint",
            api_error_fallback="Failed to refresh long-lived token",
        )
        return self._parse_long_lived_token(payload)
