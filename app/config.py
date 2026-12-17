"""Application settings loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration for API and worker processes."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    log_level: str = "INFO"
    auto_migrate: bool = True

    database_url: str = (
        "postgresql://postqueue:change_me_postgres_password@localhost:5432/postqueue"
    )
    redis_url: str = "redis://localhost:6379/0"

    token_encryption_key: SecretStr = SecretStr("")

    meta_app_id: str = ""
    meta_app_secret: SecretStr = SecretStr("")
    meta_config_id: str = ""
    meta_auth_mode: Literal["unified_login", "instagram_login"] = "instagram_login"
    meta_redirect_uri: str = "http://localhost:8000/auth/instagram/callback"
    meta_api_version: str = "v22.0"

    s3_endpoint_url: str = "http://localhost:9000"
    s3_public_base_url: str = "http://localhost:9000/postqueue-media"
    s3_bucket: str = "postqueue-media"
    s3_region: str = "us-east-1"
    s3_access_key_id: str = ""
    s3_secret_access_key: SecretStr = SecretStr("")

    storage_backend: Literal["s3", "local"] = "s3"
    local_media_dir: str = "./media"
    local_media_public_base_url: str = "http://localhost:8000/media/files"
    media_cleanup_policy: Literal["none", "delete", "archive"] = "none"

    max_upload_mb: int = 300
    publish_poll_interval_seconds: int = 60
    publish_max_poll_attempts: int = 5
    token_refresh_threshold_days: int = 10
    oauth_state_ttl_seconds: int = 600


@lru_cache
def get_settings() -> Settings:
    """Return a cached application Settings instance."""
    return Settings()
