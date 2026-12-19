"""Async client for the official Meta Instagram API with Instagram Login."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlencode

import httpx

from app.logging import redact_secrets

INSTAGRAM_OAUTH_AUTHORIZE_URL = "https://www.instagram.com/oauth/authorize"
INSTAGRAM_OAUTH_TOKEN_URL = "https://api.instagram.com/oauth/access_token"
INSTAGRAM_GRAPH_BASE_URL = "https://graph.instagram.com"
FACEBOOK_OAUTH_DIALOG_BASE_URL = "https://www.facebook.com"
FACEBOOK_GRAPH_BASE_URL = "https://graph.facebook.com"
FACEBOOK_RUPLOAD_BASE_URL = "https://rupload.facebook.com"
RESUMABLE_UPLOAD_CHUNK_SIZE = 1024 * 1024
DEFAULT_UNIFIED_TOKEN_TTL_SECONDS = 60 * 24 * 3600
INSTAGRAM_LOGIN_SCOPES: tuple[str, ...] = (
    "instagram_business_basic",
    "instagram_business_content_publish",
)

MetaAuthMode = Literal["unified_login", "instagram_login"]
ContainerStatusCode = Literal["IN_PROGRESS", "FINISHED", "ERROR", "EXPIRED", "PUBLISHED"]
VALID_CONTAINER_STATUS_CODES: frozenset[str] = frozenset(
    {"IN_PROGRESS", "FINISHED", "ERROR", "EXPIRED", "PUBLISHED"}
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


class PublishingQuotaExceededError(MetaAPIError):
    """Raised when the Instagram account has reached its live publishing quota."""

    def __init__(
        self,
        message: str,
        *,
        quota_usage: int | None = None,
        quota_total: int | None = None,
    ) -> None:
        self.quota_usage = quota_usage
        self.quota_total = quota_total
        super().__init__(message, status_code=429, error_code=9)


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
    """Minimal Instagram professional profile returned by Meta Graph."""

    ig_user_id: str
    username: str
    account_type: Literal["business", "creator"]
    auth_mode: MetaAuthMode = "instagram_login"
    client_business_id: str | None = None


@dataclass(frozen=True, slots=True)
class PublishingLimit:
    """Live Instagram content publishing quota returned by Meta Graph."""

    quota_usage: int
    quota_total: int
    quota_duration: int | None = None

    @property
    def remaining(self) -> int:
        """Return remaining publish capacity in the current rolling window."""
        return max(0, self.quota_total - self.quota_usage)

    @property
    def has_quota(self) -> bool:
        """Return True if at least one more publish slot is available."""
        return self.quota_usage < self.quota_total


@dataclass(frozen=True, slots=True)
class ContainerStatus:
    """Processing status for a Meta Reels media container."""

    container_id: str
    status_code: ContainerStatusCode
    error_message: str | None = None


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
        debug_info = payload.get("debug_info")
        if isinstance(nested, dict):
            raw_message = nested.get("message")
            raw_type = nested.get("type")
            raw_code = nested.get("code")
        elif isinstance(debug_info, dict):
            raw_type = debug_info.get("type")
            raw_msg = debug_info.get("message")
            clean_type = raw_type.strip() if isinstance(raw_type, str) and raw_type.strip() else ""
            clean_msg = raw_msg.strip() if isinstance(raw_msg, str) and raw_msg.strip() else ""
            if clean_type and clean_msg:
                raw_message = f"{clean_type}: {clean_msg}"
            else:
                raw_message = clean_type or clean_msg or None
            raw_code = debug_info.get("code")
        else:
            raw_message = payload.get("error_message") or payload.get("message")
            raw_type = payload.get("error_type")
            raw_code = payload.get("code")

        if isinstance(raw_message, str) and raw_message.strip():
            message = raw_message.strip()
        if isinstance(raw_type, str) and raw_type.strip():
            error_type = raw_type.strip()
        if isinstance(raw_code, int) and not isinstance(raw_code, bool):
            error_code = raw_code

    if message == fallback:
        snippet = response.text.strip().replace("\n", " ")[:240]
        if snippet:
            message = f"{fallback} (HTTP {response.status_code}: {snippet})"
        else:
            message = f"{fallback} (HTTP {response.status_code})"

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
        auth_mode: MetaAuthMode = "instagram_login",
        config_id: str = "",
        timeout_seconds: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.app_id = app_id
        self.app_secret = app_secret
        self.redirect_uri = redirect_uri
        self.api_version = api_version
        self.auth_mode: MetaAuthMode = auth_mode
        self.config_id = config_id
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    @property
    def graph_base_url(self) -> str:
        """Return the official Graph API host for the active Meta auth mode."""
        if self.auth_mode == "unified_login":
            return FACEBOOK_GRAPH_BASE_URL
        return INSTAGRAM_GRAPH_BASE_URL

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
        """Build the Meta OAuth authorization URL for Unified Login or Instagram Login."""
        if self.auth_mode == "unified_login":
            query = urlencode(
                {
                    "client_id": self.app_id,
                    "redirect_uri": self.redirect_uri,
                    "config_id": self.config_id,
                    "response_type": "code",
                    "override_default_response_type": "true",
                    "state": state,
                }
            )
            return f"{FACEBOOK_OAUTH_DIALOG_BASE_URL}/{self.api_version}/dialog/oauth?{query}"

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

    async def _request_raw_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        data: dict[str, str] | None = None,
        network_error_message: str,
        api_error_fallback: str,
    ) -> Any:
        try:
            async with self._create_http_client() as client:
                response = await client.request(method, url, params=params, data=data)
        except httpx.HTTPError as exc:
            raise MetaAPIError(network_error_message) from exc

        if response.status_code >= 400:
            raise _build_meta_api_error(response, api_error_fallback)

        try:
            return response.json()
        except ValueError as exc:
            raise MetaAPIError(
                "Invalid JSON response from Meta API",
                status_code=response.status_code,
            ) from exc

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
        raw_json = await self._request_raw_json(
            method,
            url,
            params=params,
            data=data,
            network_error_message=network_error_message,
            api_error_fallback=api_error_fallback,
        )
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

    def _parse_unified_token(self, payload: dict[str, Any]) -> LongLivedTokenResponse:
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token.strip():
            raise MetaAPIError("Meta API response missing access token")

        raw_expires_in = payload.get("expires_in")
        if isinstance(raw_expires_in, int) and not isinstance(raw_expires_in, bool):
            expires_in = raw_expires_in if raw_expires_in > 0 else DEFAULT_UNIFIED_TOKEN_TTL_SECONDS
        else:
            expires_in = DEFAULT_UNIFIED_TOKEN_TTL_SECONDS

        token_type = payload.get("token_type")
        resolved_type = (
            token_type.strip() if isinstance(token_type, str) and token_type.strip() else "bearer"
        )
        return LongLivedTokenResponse(
            access_token=access_token.strip(),
            token_type=resolved_type,
            expires_in=expires_in,
        )

    async def exchange_code_for_unified_token(self, code: str) -> LongLivedTokenResponse:
        """Exchange a Unified Login OAuth code for a Business System User token."""
        clean_code = code.removesuffix("#_").strip()
        if not clean_code:
            raise MetaAPIError("Authorization code is empty")

        payload = await self._request_payload(
            "GET",
            f"{FACEBOOK_GRAPH_BASE_URL}/{self.api_version}/oauth/access_token",
            params={
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "redirect_uri": self.redirect_uri,
                "code": clean_code,
            },
            network_error_message="Failed to reach Meta Unified Login token endpoint",
            api_error_fallback="Failed to exchange Unified Login authorization code",
        )
        return self._parse_unified_token(payload)

    async def get_unified_assigned_accounts(
        self,
        access_token: str,
    ) -> tuple[list[InstagramProfile], str | None]:
        """Discover assigned Instagram accounts and business portfolio for a Unified token."""
        client_business_id: str | None = None
        try:
            me_payload = await self._request_payload(
                "GET",
                f"{FACEBOOK_GRAPH_BASE_URL}/{self.api_version}/me",
                params={
                    "fields": "id,client_business_id",
                    "access_token": access_token,
                },
                network_error_message="Failed to reach Meta business identity endpoint",
                api_error_fallback="Failed to fetch business portfolio metadata",
            )
            raw_business_id = me_payload.get("client_business_id")
            if isinstance(raw_business_id, str) and raw_business_id.strip():
                client_business_id = raw_business_id.strip()
        except MetaAPIError:
            client_business_id = None

        raw_assigned = await self._request_raw_json(
            "GET",
            f"{FACEBOOK_GRAPH_BASE_URL}/{self.api_version}/me/assigned_instagram_accounts",
            params={
                "fields": "id,username",
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta assigned Instagram accounts endpoint",
            api_error_fallback="Failed to fetch assigned Instagram accounts",
        )

        raw_items = raw_assigned.get("data") if isinstance(raw_assigned, dict) else None
        if not isinstance(raw_items, list):
            raise MetaAPIError("Unexpected response format from assigned_instagram_accounts")

        profiles: list[InstagramProfile] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            ig_user_id = str(item.get("id") or item.get("user_id") or "").strip()
            username = str(item.get("username") or "").strip()
            if not ig_user_id or not username:
                continue
            raw_type = item.get("account_type")
            account_type: Literal["business", "creator"] = (
                normalize_account_type(raw_type)
                if isinstance(raw_type, str) and raw_type.strip()
                else "business"
            )
            profiles.append(
                InstagramProfile(
                    ig_user_id=ig_user_id,
                    username=username,
                    account_type=account_type,
                    auth_mode="unified_login",
                    client_business_id=client_business_id,
                )
            )

        if not profiles:
            raise MetaAPIError(
                "No Instagram accounts assigned to this Unified Login token "
                "(/me/assigned_instagram_accounts returned empty)"
            )
        return profiles, client_business_id

    async def refresh_business_system_user_token(
        self,
        access_token: str,
    ) -> LongLivedTokenResponse:
        """Refresh or exchange a Unified Login Business token via graph.facebook.com."""
        payload = await self._request_payload(
            "GET",
            f"{FACEBOOK_GRAPH_BASE_URL}/{self.api_version}/oauth/access_token",
            params={
                "grant_type": "fb_exchange_token",
                "client_id": self.app_id,
                "client_secret": self.app_secret,
                "fb_exchange_token": access_token,
            },
            network_error_message="Failed to reach Meta Unified token refresh endpoint",
            api_error_fallback="Failed to refresh Unified Login token",
        )
        return self._parse_unified_token(payload)

    async def get_content_publishing_limit(
        self,
        ig_user_id: str,
        access_token: str,
    ) -> PublishingLimit:
        """Fetch live rolling-window publishing quota for an Instagram account."""
        payload = await self._request_payload(
            "GET",
            f"{self.graph_base_url}/{self.api_version}/{ig_user_id}/content_publishing_limit",
            params={
                "fields": "quota_usage,config",
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta content publishing limit endpoint",
            api_error_fallback="Failed to query content publishing limit",
        )

        quota_usage = payload.get("quota_usage")
        if isinstance(quota_usage, bool) or not isinstance(quota_usage, int) or quota_usage < 0:
            raise MetaAPIError("Meta API response missing valid quota_usage")

        config = payload.get("config")
        if not isinstance(config, dict):
            raise MetaAPIError("Meta API response missing publishing quota config")

        quota_total = config.get("quota_total")
        if isinstance(quota_total, bool) or not isinstance(quota_total, int) or quota_total <= 0:
            raise MetaAPIError("Meta API response missing valid quota_total")

        raw_duration = config.get("quota_duration")
        quota_duration = (
            raw_duration
            if isinstance(raw_duration, int) and not isinstance(raw_duration, bool)
            else None
        )
        return PublishingLimit(
            quota_usage=quota_usage,
            quota_total=quota_total,
            quota_duration=quota_duration,
        )

    async def create_reel_container(
        self,
        ig_user_id: str,
        access_token: str,
        *,
        video_url: str,
        caption: str = "",
    ) -> str:
        """Create a Reels media container on Meta Graph at publish time."""
        payload = await self._request_payload(
            "POST",
            f"{self.graph_base_url}/{self.api_version}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "video_url": video_url,
                "caption": caption,
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta media container creation endpoint",
            api_error_fallback="Failed to create Reels media container",
        )

        container_id = payload.get("id")
        if not isinstance(container_id, str) or not container_id.strip():
            raise MetaAPIError("Meta API response missing container id")
        return container_id.strip()

    async def get_container_status(
        self,
        container_id: str,
        access_token: str,
    ) -> ContainerStatus:
        """Query the processing status of a Meta media container."""
        payload = await self._request_payload(
            "GET",
            f"{self.graph_base_url}/{self.api_version}/{container_id}",
            params={
                "fields": "status_code,status",
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta container status endpoint",
            api_error_fallback="Failed to fetch media container status",
        )

        raw_status_code = payload.get("status_code")
        if not isinstance(raw_status_code, str):
            raise MetaAPIError("Meta API response missing container status_code")
        normalized_code = raw_status_code.strip().upper()
        if normalized_code not in VALID_CONTAINER_STATUS_CODES:
            raise MetaAPIError(f"Unexpected container status_code: {normalized_code}")

        error_message: str | None = None
        if normalized_code in {"ERROR", "EXPIRED"}:
            raw_status_detail = payload.get("status")
            if isinstance(raw_status_detail, str) and raw_status_detail.strip():
                error_message = redact_secrets(raw_status_detail.strip())

        return ContainerStatus(
            container_id=container_id,
            status_code=cast(ContainerStatusCode, normalized_code),
            error_message=error_message,
        )

    async def publish_container(
        self,
        ig_user_id: str,
        access_token: str,
        *,
        creation_id: str,
    ) -> str:
        """Publish a FINISHED Reels media container to the Instagram feed."""
        payload = await self._request_payload(
            "POST",
            f"{self.graph_base_url}/{self.api_version}/{ig_user_id}/media_publish",
            data={
                "creation_id": creation_id,
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta media_publish endpoint",
            api_error_fallback="Failed to publish media container",
        )

        media_id = payload.get("id")
        if not isinstance(media_id, str) or not media_id.strip():
            raise MetaAPIError("Meta API response missing published media id")
        return media_id.strip()

    async def get_media_permalink(
        self,
        media_id: str,
        access_token: str,
    ) -> str | None:
        """Fetch the permanent Instagram URL (permalink) for a published media object."""
        payload = await self._request_payload(
            "GET",
            f"{self.graph_base_url}/{self.api_version}/{media_id}",
            params={
                "fields": "permalink",
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta media permalink endpoint",
            api_error_fallback="Failed to fetch published media permalink",
        )

        permalink = payload.get("permalink")
        if isinstance(permalink, str) and permalink.strip():
            return permalink.strip()
        return None

    async def create_resumable_reel_container(
        self,
        ig_user_id: str,
        access_token: str,
        *,
        caption: str = "",
    ) -> tuple[str, str]:
        """Initialize a Meta resumable Reels upload session and return (container_id, uri)."""
        payload = await self._request_payload(
            "POST",
            f"{self.graph_base_url}/{self.api_version}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": caption,
                "access_token": access_token,
            },
            network_error_message="Failed to reach Meta resumable container endpoint",
            api_error_fallback="Failed to initialize resumable Reels container",
        )

        container_id = payload.get("id")
        if not isinstance(container_id, str) or not container_id.strip():
            raise MetaAPIError("Meta API response missing resumable container id")
        clean_id = container_id.strip()

        raw_uri = payload.get("uri")
        upload_uri = (
            raw_uri.strip()
            if isinstance(raw_uri, str) and raw_uri.strip()
            else f"{FACEBOOK_RUPLOAD_BASE_URL}/ig-api-upload/{self.api_version}/{clean_id}"
        )
        return clean_id, upload_uri

    async def upload_resumable_video_file(
        self,
        upload_uri: str,
        access_token: str,
        *,
        file_path: Path,
        upload_timeout_seconds: float = 300.0,
    ) -> None:
        """Stream a local video binary directly to Meta's rupload endpoint."""
        if not file_path.is_file():
            raise MetaAPIError("Local video file does not exist for resumable upload")
        file_size = file_path.stat().st_size
        if file_size <= 0:
            raise MetaAPIError("Local video file is empty")

        async def _iter_file_chunks() -> AsyncIterator[bytes]:
            with file_path.open("rb") as handle:
                while True:
                    chunk = await asyncio.to_thread(handle.read, RESUMABLE_UPLOAD_CHUNK_SIZE)
                    if not chunk:
                        break
                    yield chunk

        headers = {
            "Authorization": f"OAuth {access_token}",
            "offset": "0",
            "file_size": str(file_size),
            "Content-Length": str(file_size),
            "Content-Type": "application/octet-stream",
        }
        try:
            async with httpx.AsyncClient(
                timeout=upload_timeout_seconds,
                transport=self._transport,
            ) as http_client:
                response = await http_client.post(
                    upload_uri,
                    headers=headers,
                    content=_iter_file_chunks(),
                )
        except httpx.HTTPError as exc:
            raise MetaAPIError("Failed to stream video binary to Meta rupload") from exc

        if response.status_code >= 400:
            raise _build_meta_api_error(response, "Failed to upload video binary to Meta rupload")

        try:
            parsed = response.json()
        except ValueError:
            parsed = None
        if isinstance(parsed, dict) and parsed.get("success") is False:
            raise _build_meta_api_error(response, "Meta rupload rejected video binary")

    async def create_and_upload_resumable_reel(
        self,
        ig_user_id: str,
        access_token: str,
        *,
        file_path: Path,
        caption: str = "",
    ) -> str:
        """Create a resumable Reels container and upload the local MP4/MOV file directly."""
        container_id, upload_uri = await self.create_resumable_reel_container(
            ig_user_id,
            access_token,
            caption=caption,
        )
        await self.upload_resumable_video_file(
            upload_uri,
            access_token,
            file_path=file_path,
        )
        return container_id
