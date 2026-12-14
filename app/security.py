"""Symmetric encryption helpers for storing OAuth access tokens at rest."""

import secrets
import time

from cryptography.fernet import Fernet, InvalidToken


class TokenEncryptionError(ValueError):
    """Raised when encrypting an access token fails."""


class TokenDecryptionError(ValueError):
    """Raised when decrypting an access token fails."""


def generate_encryption_key() -> str:
    """Generate a URL-safe base64-encoded 32-byte Fernet key."""
    return Fernet.generate_key().decode("ascii")


def _build_fernet(key: str, error_cls: type[ValueError]) -> Fernet:
    if not isinstance(key, str) or not key.strip():
        raise error_cls("Token encryption key is not configured")
    try:
        return Fernet(key.strip().encode("ascii"))
    except (ValueError, TypeError) as exc:
        raise error_cls("Invalid token encryption key format") from exc


def encrypt_token(plaintext: str, key: str) -> str:
    """Encrypt a plaintext token using Fernet symmetric encryption."""
    if not isinstance(plaintext, str) or not plaintext:
        raise TokenEncryptionError("Token plaintext must not be empty")
    fernet = _build_fernet(key, TokenEncryptionError)
    return fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_token(ciphertext: str, key: str) -> str:
    """Decrypt a Fernet-encrypted token back to plaintext."""
    if not isinstance(ciphertext, str) or not ciphertext:
        raise TokenDecryptionError("Encrypted token must not be empty")
    fernet = _build_fernet(key, TokenDecryptionError)
    try:
        return fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise TokenDecryptionError("Failed to decrypt token") from exc


def create_oauth_state(key: str) -> str:
    """Create a signed, encrypted OAuth CSRF state token using Fernet."""
    fernet = _build_fernet(key, TokenEncryptionError)
    nonce = secrets.token_urlsafe(24)
    return fernet.encrypt(nonce.encode("ascii")).decode("ascii")


def verify_oauth_state(
    state: str,
    key: str,
    max_age_seconds: int = 600,
    *,
    current_time: int | None = None,
) -> bool:
    """Verify an encrypted OAuth state token and enforce its expiration TTL."""
    if not isinstance(state, str) or not state.strip() or max_age_seconds <= 0:
        return False
    try:
        fernet = _build_fernet(key, TokenDecryptionError)
    except TokenDecryptionError:
        return False

    now = int(time.time()) if current_time is None else current_time
    try:
        payload = fernet.decrypt_at_time(
            state.strip().encode("ascii"),
            ttl=max_age_seconds,
            current_time=now,
        )
    except (InvalidToken, ValueError):
        return False
    return bool(payload)
