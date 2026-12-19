"""Runtime integration configuration, folder browsing, and connection tests API."""

import asyncio
import logging
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import boto3
import psycopg
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.config import Settings
from app.db import get_db_conn
from app.logging import redact_secrets
from app.media import ALLOWED_EXTENSION_TO_MIME
from app.meta import MetaAuthMode, MetaInstagramClient
from app.security import TokenEncryptionError
from app.settings_store import (
    StorageProvider,
    clean_configured_value,
    is_configured_value,
    resolve_effective_settings_from_conn,
    resolve_effective_settings_from_pool,
    save_runtime_overrides,
)
from app.storage import InvalidMediaKeyError, LocalMediaStorage

logger = logging.getLogger(__name__)

CleanupPolicy = Literal["none", "delete", "archive"]
StorageBackend = Literal["local", "s3"]
LOCAL_TEST_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "0.0.0.0"})
EXCLUDED_FOLDER_DIRS: frozenset[str] = frozenset({"published"})

router = APIRouter(prefix="/integrations", tags=["integrations"])


class IntegrationConfigResponse(BaseModel):
    """Public integration settings representation without plaintext secrets."""

    storage_backend: StorageBackend
    storage_provider: StorageProvider
    storage_configured: bool = False
    local_media_dir: str
    local_media_public_base_url: str
    media_cleanup_policy: CleanupPolicy
    s3_endpoint_url: str
    s3_public_base_url: str
    s3_bucket: str
    s3_region: str
    s3_access_key_id: str
    has_s3_secret_access_key: bool
    meta_app_id: str
    has_meta_app_secret: bool
    meta_config_id: str
    meta_auth_mode: MetaAuthMode
    meta_redirect_uri: str
    meta_api_version: str
    meta_configured: bool
    max_upload_mb: int
    app_env: str
    default_media_root: str


class UpdateIntegrationConfigRequest(BaseModel):
    """Partial update payload for storage or Meta integration settings."""

    storage_backend: StorageBackend | None = None
    storage_provider: StorageProvider | None = None
    local_media_dir: str | None = None
    local_media_public_base_url: str | None = None
    media_cleanup_policy: CleanupPolicy | None = None
    s3_endpoint_url: str | None = None
    s3_public_base_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None
    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    meta_config_id: str | None = None
    meta_auth_mode: MetaAuthMode | None = None
    meta_redirect_uri: str | None = None
    meta_api_version: str | None = None


class StorageTestRequest(BaseModel):
    """Optional override fields to test storage connectivity before saving."""

    storage_backend: StorageBackend | None = None
    storage_provider: StorageProvider | None = None
    local_media_dir: str | None = None
    local_media_public_base_url: str | None = None
    s3_endpoint_url: str | None = None
    s3_public_base_url: str | None = None
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None


class MetaTestRequest(BaseModel):
    """Optional override fields to validate Meta OAuth configuration."""

    meta_app_id: str | None = None
    meta_app_secret: str | None = None
    meta_config_id: str | None = None
    meta_auth_mode: MetaAuthMode | None = None
    meta_redirect_uri: str | None = None
    meta_api_version: str | None = None


class ConnectionTestResponse(BaseModel):
    """Result returned by storage or Meta connection tests."""

    ok: bool
    mode: str
    provider: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class LocalFolderItem(BaseModel):
    """Directory entry under the configured local media root."""

    name: str
    relative_path: str
    full_path: str
    video_count: int
    subfolder_count: int


class LocalFoldersResponse(BaseModel):
    """List of selectable folders inside the local media directory."""

    root_dir: str
    current_dir: str
    folders: list[LocalFolderItem]


class CreateLocalFolderRequest(BaseModel):
    """Payload to create a safe subdirectory under the local media root."""

    relative_path: str


def _validate_optional_http_url(raw_url: str | None, *, field_name: str) -> str | None:
    if raw_url is None:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return ""
    if any(ch.isspace() for ch in cleaned):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field_name} cannot contain whitespace",
        )
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"{field_name} must be a valid http or https URL",
        )
    return cleaned.rstrip("/")


def _validate_local_dir_input(raw_dir: str | None) -> str | None:
    if raw_dir is None:
        return None
    cleaned = raw_dir.strip()
    if not cleaned or "\x00" in cleaned:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="local_media_dir must be a valid non-empty directory path",
        )
    return cleaned


def _build_config_response(
    effective: Settings,
    *,
    provider: StorageProvider,
    base: Settings,
) -> IntegrationConfigResponse:
    meta_app_id = clean_configured_value(effective.meta_app_id)
    has_meta_secret = is_configured_value(effective.meta_app_secret.get_secret_value())
    meta_config_id = clean_configured_value(effective.meta_config_id)
    has_enc_key = is_configured_value(effective.token_encryption_key.get_secret_value())
    s3_access_key = clean_configured_value(effective.s3_access_key_id)
    has_s3_secret = is_configured_value(effective.s3_secret_access_key.get_secret_value())
    storage_configured = (
        bool(effective.local_media_dir.strip() and effective.local_media_public_base_url.strip())
        if effective.storage_backend == "local"
        else bool(
            effective.s3_bucket.strip()
            and effective.s3_public_base_url.strip()
            and s3_access_key
            and has_s3_secret
        )
    )
    needs_config_id = effective.meta_auth_mode == "unified_login"
    meta_configured = bool(
        meta_app_id
        and has_meta_secret
        and has_enc_key
        and (meta_config_id if needs_config_id else True)
    )

    return IntegrationConfigResponse(
        storage_backend=effective.storage_backend,
        storage_provider=provider,
        storage_configured=storage_configured,
        local_media_dir=effective.local_media_dir,
        local_media_public_base_url=effective.local_media_public_base_url,
        media_cleanup_policy=effective.media_cleanup_policy,
        s3_endpoint_url=effective.s3_endpoint_url,
        s3_public_base_url=effective.s3_public_base_url,
        s3_bucket=effective.s3_bucket,
        s3_region=effective.s3_region,
        s3_access_key_id=s3_access_key,
        has_s3_secret_access_key=has_s3_secret,
        meta_app_id=meta_app_id,
        has_meta_app_secret=has_meta_secret,
        meta_config_id=meta_config_id,
        meta_auth_mode=effective.meta_auth_mode,
        meta_redirect_uri=effective.meta_redirect_uri,
        meta_api_version=effective.meta_api_version,
        meta_configured=meta_configured,
        max_upload_mb=effective.max_upload_mb,
        app_env=effective.app_env,
        default_media_root=base.local_media_dir,
    )


def _count_dir_contents(path: Path, root_dir: Path) -> tuple[int, int]:
    video_count = 0
    subfolder_count = 0
    try:
        entries = list(path.iterdir())
    except OSError:
        return 0, 0

    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            resolved = entry.resolve()
        except OSError:
            continue
        if not resolved.is_relative_to(root_dir):
            continue
        if resolved.is_dir():
            if entry.name.lower() not in EXCLUDED_FOLDER_DIRS:
                subfolder_count += 1
        elif resolved.is_file() and resolved.suffix.lower() in ALLOWED_EXTENSION_TO_MIME:
            video_count += 1
    return video_count, subfolder_count


def _scan_local_folders_sync(root_dir_raw: str) -> LocalFoldersResponse:
    root_path = Path(root_dir_raw).resolve()
    folders: list[LocalFolderItem] = []

    if root_path.exists() and root_path.is_dir():
        root_videos, root_subdirs = _count_dir_contents(root_path, root_path)
        folders.append(
            LocalFolderItem(
                name=f"Raiz ({root_dir_raw})",
                relative_path="",
                full_path=str(root_path),
                video_count=root_videos,
                subfolder_count=root_subdirs,
            )
        )

        discovered_dirs: list[Path] = []
        for entry in root_path.rglob("*"):
            try:
                resolved = entry.resolve()
            except OSError:
                continue
            if resolved == root_path or not resolved.is_relative_to(root_path):
                continue
            if not resolved.is_dir():
                continue
            rel = resolved.relative_to(root_path)
            if any(part.startswith(".") for part in rel.parts):
                continue
            if rel.parts[0].lower() in EXCLUDED_FOLDER_DIRS:
                continue
            discovered_dirs.append(resolved)

        seen: set[Path] = set()
        for dir_path in sorted(
            discovered_dirs,
            key=lambda p: p.relative_to(root_path).as_posix().lower(),
        ):
            if dir_path in seen:
                continue
            seen.add(dir_path)
            rel_posix = dir_path.relative_to(root_path).as_posix()
            v_count, s_count = _count_dir_contents(dir_path, root_path)
            folders.append(
                LocalFolderItem(
                    name=rel_posix,
                    relative_path=rel_posix,
                    full_path=str(dir_path),
                    video_count=v_count,
                    subfolder_count=s_count,
                )
            )

    return LocalFoldersResponse(
        root_dir=str(root_path),
        current_dir=root_dir_raw,
        folders=folders,
    )


def probe_s3_bucket(
    *,
    endpoint_url: str,
    region: str,
    access_key_id: str,
    secret_access_key: str,
    bucket: str,
) -> None:
    """Execute a lightweight S3 HeadBucket call to verify bucket credentials."""
    resolved_endpoint = endpoint_url.strip() or None
    client = boto3.client(
        "s3",
        endpoint_url=resolved_endpoint,
        region_name=region.strip() or "us-east-1",
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            connect_timeout=5,
            read_timeout=5,
            retries={"max_attempts": 1},
        ),
    )
    client.head_bucket(Bucket=bucket)


def _probe_local_directory_sync(local_dir_raw: str, root_dir_raw: str) -> tuple[bool, str, int]:
    target = Path(local_dir_raw).resolve()
    base_root = Path(root_dir_raw).resolve()

    if not target.exists():
        if target.is_relative_to(base_root):
            try:
                target.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return False, f"Não foi possível criar a pasta local: {exc}", 0
        else:
            return False, f"Pasta local não encontrada no container: {local_dir_raw}", 0

    if not target.is_dir():
        return False, f"O caminho informado não é uma pasta: {local_dir_raw}", 0

    probe_file = target / ".postqueue_write_test"
    try:
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink(missing_ok=True)
    except OSError as exc:
        return False, f"Sem permissão de escrita na pasta {local_dir_raw}: {exc}", 0

    storage = LocalMediaStorage(root_dir=target, public_base_url="http://localhost:8000/media/files")
    videos = storage.list_videos(
        allowed_extensions=ALLOWED_EXTENSION_TO_MIME,
        exclude_top_dirs=EXCLUDED_FOLDER_DIRS,
    )
    return True, "", len(videos)


@router.get("/config", response_model=IntegrationConfigResponse)
async def get_integrations_config(request: Request) -> IntegrationConfigResponse:
    """Return effective runtime integration settings without plaintext secrets."""
    base: Settings = request.app.state.settings
    pool = getattr(request.app.state, "db_pool", None)
    effective, provider = await resolve_effective_settings_from_pool(pool, base)
    return _build_config_response(effective, provider=provider, base=base)


@router.put("/config", response_model=IntegrationConfigResponse)
async def update_integrations_config(
    payload: UpdateIntegrationConfigRequest,
    request: Request,
    conn: Annotated[psycopg.AsyncConnection[dict[str, Any]], Depends(get_db_conn)],
) -> IntegrationConfigResponse:
    """Validate and persist runtime integration settings in PostgreSQL."""
    base: Settings = request.app.state.settings
    updates: dict[str, str | None] = {}

    resolved_backend = payload.storage_backend
    if payload.storage_provider is not None:
        resolved_backend = "local" if payload.storage_provider == "local" else "s3"
        updates["storage_provider"] = payload.storage_provider
    if resolved_backend is not None:
        updates["storage_backend"] = resolved_backend

    if payload.local_media_dir is not None:
        updates["local_media_dir"] = _validate_local_dir_input(payload.local_media_dir)

    if payload.local_media_public_base_url is not None:
        updates["local_media_public_base_url"] = _validate_optional_http_url(
            payload.local_media_public_base_url,
            field_name="local_media_public_base_url",
        )

    if payload.media_cleanup_policy is not None:
        updates["media_cleanup_policy"] = payload.media_cleanup_policy

    if payload.s3_endpoint_url is not None:
        updates["s3_endpoint_url"] = _validate_optional_http_url(
            payload.s3_endpoint_url,
            field_name="s3_endpoint_url",
        )

    if payload.s3_public_base_url is not None:
        updates["s3_public_base_url"] = _validate_optional_http_url(
            payload.s3_public_base_url,
            field_name="s3_public_base_url",
        )

    if payload.s3_bucket is not None:
        updates["s3_bucket"] = payload.s3_bucket.strip()

    if payload.s3_region is not None:
        updates["s3_region"] = payload.s3_region.strip() or "us-east-1"

    if payload.s3_access_key_id is not None:
        updates["s3_access_key_id"] = payload.s3_access_key_id.strip()

    if payload.s3_secret_access_key is not None and payload.s3_secret_access_key.strip():
        updates["s3_secret_access_key"] = payload.s3_secret_access_key.strip()

    if payload.meta_app_id is not None:
        updates["meta_app_id"] = payload.meta_app_id.strip()

    if payload.meta_app_secret is not None and payload.meta_app_secret.strip():
        updates["meta_app_secret"] = payload.meta_app_secret.strip()

    if payload.meta_config_id is not None:
        updates["meta_config_id"] = payload.meta_config_id.strip()

    if payload.meta_auth_mode is not None:
        updates["meta_auth_mode"] = payload.meta_auth_mode

    if payload.meta_redirect_uri is not None:
        validated_redirect = _validate_optional_http_url(
            payload.meta_redirect_uri,
            field_name="meta_redirect_uri",
        )
        if not validated_redirect:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="meta_redirect_uri cannot be empty",
            )
        updates["meta_redirect_uri"] = validated_redirect

    if payload.meta_api_version is not None:
        version = payload.meta_api_version.strip()
        if not version:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="meta_api_version cannot be empty",
            )
        updates["meta_api_version"] = version

    encryption_key = base.token_encryption_key.get_secret_value().strip()
    has_secret_update = any(k in updates for k in ("s3_secret_access_key", "meta_app_secret"))
    if has_secret_update and not encryption_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Token encryption key is not configured",
        )

    try:
        async with conn.transaction():
            await save_runtime_overrides(conn, updates, encryption_key=encryption_key)
    except TokenEncryptionError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Invalid token encryption key configuration",
        ) from exc

    effective, provider = await resolve_effective_settings_from_conn(conn, base)
    logger.info("Updated runtime integration configuration (provider=%s)", provider)
    return _build_config_response(effective, provider=provider, base=base)


@router.get("/local/folders", response_model=LocalFoldersResponse)
async def list_local_folders(request: Request) -> LocalFoldersResponse:
    """List safe selectable directories inside the configured local media root."""
    base: Settings = request.app.state.settings
    pool = getattr(request.app.state, "db_pool", None)
    effective, _ = await resolve_effective_settings_from_pool(pool, base)
    return await asyncio.to_thread(_scan_local_folders_sync, base.local_media_dir)


@router.post(
    "/local/folders",
    status_code=status.HTTP_201_CREATED,
    response_model=LocalFolderItem,
)
async def create_local_folder(
    payload: CreateLocalFolderRequest,
    request: Request,
) -> LocalFolderItem:
    """Create a safe subfolder inside the base local media directory."""
    base: Settings = request.app.state.settings
    root_path = Path(base.local_media_dir).resolve()
    raw_rel = payload.relative_path.strip().strip("/")
    if not raw_rel:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Informe o nome da nova pasta",
        )

    storage = LocalMediaStorage(
        root_dir=root_path,
        public_base_url=base.local_media_public_base_url or "http://localhost:8000/media/files",
    )
    try:
        target = storage.resolve_safe_subdir(raw_rel)
    except InvalidMediaKeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    if target.relative_to(root_path).parts[0].lower() in EXCLUDED_FOLDER_DIRS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="O nome 'published' é reservado para arquivamento",
        )

    try:
        await asyncio.to_thread(target.mkdir, parents=True, exist_ok=True)
    except OSError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Falha ao criar pasta: {exc}",
        ) from exc

    rel_posix = target.relative_to(root_path).as_posix()
    v_count, s_count = await asyncio.to_thread(_count_dir_contents, target, root_path)
    return LocalFolderItem(
        name=rel_posix,
        relative_path=rel_posix,
        full_path=str(target),
        video_count=v_count,
        subfolder_count=s_count,
    )


@router.post("/storage/test", response_model=ConnectionTestResponse)
async def test_storage_connection(
    payload: StorageTestRequest,
    request: Request,
) -> ConnectionTestResponse:
    """Test local folder accessibility or S3/Cloudflare R2 bucket connectivity."""
    base: Settings = request.app.state.settings
    pool = getattr(request.app.state, "db_pool", None)
    effective, current_provider = await resolve_effective_settings_from_pool(pool, base)

    provider = payload.storage_provider or current_provider
    backend: StorageBackend = (
        "local"
        if (payload.storage_provider == "local" or payload.storage_backend == "local")
        else (payload.storage_backend or ("local" if provider == "local" else "s3"))
    )
    if backend == "local":
        provider = "local"
    elif provider == "local":
        provider = "s3"

    if backend == "local":
        local_dir = (payload.local_media_dir or effective.local_media_dir).strip()
        public_base = (
            payload.local_media_public_base_url or effective.local_media_public_base_url
        ).strip()
        if not local_dir or not public_base:
            return ConnectionTestResponse(
                ok=False,
                mode="local",
                provider="local",
                message="Informe a pasta local e a URL pública base dos vídeos.",
            )

        ok, err_msg, video_count = await asyncio.to_thread(
            _probe_local_directory_sync,
            local_dir,
            base.local_media_dir,
        )
        if not ok:
            return ConnectionTestResponse(
                ok=False,
                mode="local",
                provider="local",
                message=err_msg,
            )

        parsed_host = (urlsplit(public_base).hostname or "").lower()
        is_localhost = parsed_host in LOCAL_TEST_HOSTS
        note = (
            "Pasta acessível e gravável. No Login Unificado, o Postqueue envia vídeos locais "
            "direto para a Meta (rupload.facebook.com) sem precisar de URL pública. Para fallback "
            "ou Instagram Login legado, configure Cloudflare R2 ou use Cloudflare Tunnel (-Tunnel)."
            if is_localhost
            else "Pasta local pronta com URL pública configurada."
        )
        return ConnectionTestResponse(
            ok=True,
            mode="local",
            provider="local",
            message=note,
            details={"video_count": video_count, "path": local_dir, "is_localhost": is_localhost},
        )

    endpoint_url = (
        payload.s3_endpoint_url
        if payload.s3_endpoint_url is not None
        else effective.s3_endpoint_url
    ).strip()
    public_base = (
        payload.s3_public_base_url
        if payload.s3_public_base_url is not None
        else effective.s3_public_base_url
    ).strip()
    bucket = (payload.s3_bucket if payload.s3_bucket is not None else effective.s3_bucket).strip()
    default_region = "auto" if provider == "r2" else "us-east-1"
    region = (
        payload.s3_region if payload.s3_region is not None else effective.s3_region
    ).strip() or default_region
    if provider == "r2":
        public_host = (urlsplit(public_base).hostname or "").lower()
        if not public_base.lower().startswith("https://") or public_host in LOCAL_TEST_HOSTS:
            return ConnectionTestResponse(
                ok=False,
                mode="s3",
                provider=provider,
                message=(
                    "No Cloudflare R2, a URL pública do bucket precisa ser HTTPS pública "
                    "(ex.: https://pub-xxxx.r2.dev)."
                ),
            )
    access_key = clean_configured_value(
        payload.s3_access_key_id
        if payload.s3_access_key_id is not None
        else effective.s3_access_key_id
    )
    secret_key = clean_configured_value(
        payload.s3_secret_access_key
        if payload.s3_secret_access_key and payload.s3_secret_access_key.strip()
        else effective.s3_secret_access_key.get_secret_value()
    )

    if not bucket or not public_base or not access_key or not secret_key:
        return ConnectionTestResponse(
            ok=False,
            mode="s3",
            provider=provider,
            message="Preencha bucket, URL pública, Access Key ID e Secret/Token para testar.",
        )

    try:
        await asyncio.to_thread(
            probe_s3_bucket,
            endpoint_url=endpoint_url,
            region=region,
            access_key_id=access_key,
            secret_access_key=secret_key,
            bucket=bucket,
        )
    except (BotoCoreError, ClientError, OSError, ValueError) as exc:
        safe_err = redact_secrets(str(exc))
        return ConnectionTestResponse(
            ok=False,
            mode="s3",
            provider=provider,
            message=f"Falha ao conectar no bucket '{bucket}': {safe_err}",
        )

    return ConnectionTestResponse(
        ok=True,
        mode="s3",
        provider=provider,
        message=f"Conexão confirmada com o bucket '{bucket}' ({provider.upper()}).",
        details={"bucket": bucket, "public_base_url": public_base, "region": region},
    )


@router.post("/meta/test", response_model=ConnectionTestResponse)
async def test_meta_configuration(
    payload: MetaTestRequest,
    request: Request,
) -> ConnectionTestResponse:
    """Validate Meta Instagram Login OAuth configuration without calling Meta."""
    base: Settings = request.app.state.settings
    pool = getattr(request.app.state, "db_pool", None)
    effective, _ = await resolve_effective_settings_from_pool(pool, base)

    app_id = clean_configured_value(
        payload.meta_app_id if payload.meta_app_id is not None else effective.meta_app_id
    )
    app_secret = clean_configured_value(
        payload.meta_app_secret
        if payload.meta_app_secret and payload.meta_app_secret.strip()
        else effective.meta_app_secret.get_secret_value()
    )
    auth_mode: MetaAuthMode = payload.meta_auth_mode or effective.meta_auth_mode
    config_id = clean_configured_value(
        payload.meta_config_id if payload.meta_config_id is not None else effective.meta_config_id
    )
    redirect_uri = (
        payload.meta_redirect_uri
        if payload.meta_redirect_uri is not None
        else effective.meta_redirect_uri
    ).strip()
    api_version = (
        payload.meta_api_version
        if payload.meta_api_version is not None
        else effective.meta_api_version
    ).strip() or "v22.0"
    enc_key = clean_configured_value(effective.token_encryption_key.get_secret_value())

    if not app_id or not app_secret:
        return ConnectionTestResponse(
            ok=False,
            mode="meta",
            provider=auth_mode,
            message="Preencha o App ID e o App Secret da Meta para validar o OAuth.",
        )

    if auth_mode == "unified_login" and not config_id:
        return ConnectionTestResponse(
            ok=False,
            mode="meta",
            provider=auth_mode,
            message="Preencha o Config ID do Login Unificado gerado no painel da Meta.",
        )

    if not enc_key:
        return ConnectionTestResponse(
            ok=False,
            mode="meta",
            provider=auth_mode,
            message="TOKEN_ENCRYPTION_KEY não está configurada no ambiente.",
        )

    parsed_redirect = urlsplit(redirect_uri)
    if parsed_redirect.scheme.lower() not in {"http", "https"} or not parsed_redirect.netloc:
        return ConnectionTestResponse(
            ok=False,
            mode="meta",
            provider=auth_mode,
            message="Redirect URI inválida; informe uma URL HTTP/HTTPS completa.",
        )

    client = MetaInstagramClient(
        app_id=app_id,
        app_secret=app_secret,
        redirect_uri=redirect_uri,
        api_version=api_version,
        auth_mode=auth_mode,
        config_id=config_id,
    )
    auth_url = client.build_authorize_url("healthcheck-state")
    https_ready = parsed_redirect.scheme.lower() == "https"
    mode_label = "Login Unificado" if auth_mode == "unified_login" else "Instagram Login"
    msg = (
        f"Credenciais do {mode_label} válidas e prontas para OAuth."
        if https_ready
        else f"Credenciais do {mode_label} válidas. Em produção, use Redirect URI HTTPS."
    )
    return ConnectionTestResponse(
        ok=True,
        mode="meta",
        provider=auth_mode,
        message=msg,
        details={
            "auth_mode": auth_mode,
            "authorize_host": urlsplit(auth_url).netloc,
            "api_version": api_version,
            "redirect_uri": redirect_uri,
            "https_ready": https_ready,
        },
    )
