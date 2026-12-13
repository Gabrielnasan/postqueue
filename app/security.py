"""Symmetric encryption helpers for storing OAuth access tokens at rest."""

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
