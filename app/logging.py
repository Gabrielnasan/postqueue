"""Logging configuration with automatic redaction of tokens and secrets."""

import logging
import re

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # Key-value pairs in URLs, query strings, and log text
    (
        re.compile(
            r"(?i)\b(access_token|client_secret|app_secret|token_encryption_key|"
            r"s3_secret_access_key|secret_key|password)\s*([=:])\s*([^\s&\",;'}]+)"
        ),
        r"\1\2[REDACTED]",
    ),
    # JSON or Python dict fields with quoted values
    (
        re.compile(
            r"(?i)([\"']?(?:access_token|client_secret|app_secret|token_encryption_key|"
            r"s3_secret_access_key|secret_key|password)[\"']?\s*:\s*[\"'])([^\"']+)([\"'])"
        ),
        r"\1[REDACTED]\3",
    ),
    # Bearer authorization headers
    (
        re.compile(r"(?i)\b(Bearer)\s+([A-Za-z0-9._\-+/=]+)"),
        r"\1 [REDACTED]",
    ),
    # Meta / Instagram token prefixes
    (
        re.compile(r"\b(?:IGQ|IGAA|EAA)[A-Za-z0-9_-]{10,}\b"),
        "[REDACTED]",
    ),
    # Database connection string passwords
    (
        re.compile(r"(?i)(postgresql(?:\+[a-z0-9_]+)?://[^:\s/]+:)([^@\s/]+)(@)"),
        r"\1[REDACTED]\3",
    ),
)


def redact_secrets(text: str) -> str:
    """Replace sensitive credentials and tokens in text with [REDACTED]."""
    redacted = text
    for pattern, replacement in _SECRET_PATTERNS:
        redacted = pattern.sub(replacement, redacted)
    return redacted


class SecretRedactingFilter(logging.Filter):
    """Logging filter that strips tokens, passwords, and secrets before output."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except (TypeError, ValueError):
            rendered = str(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {
                        k: redact_secrets(v) if isinstance(v, str) else v
                        for k, v in record.args.items()
                    }
                elif isinstance(record.args, tuple):
                    record.args = tuple(
                        redact_secrets(arg) if isinstance(arg, str) else arg
                        for arg in record.args
                    )
            record.msg = redact_secrets(rendered)
            return True

        record.msg = redact_secrets(rendered)
        record.args = None
        if record.exc_text:
            record.exc_text = redact_secrets(record.exc_text)
        return True


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging with secret redaction attached to all handlers."""
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    formatter = logging.Formatter(
        fmt="%(asctime)s %(levelname)s [%(name)s] %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S%z",
    )

    root_logger = logging.getLogger()
    root_logger.setLevel(numeric_level)

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(formatter)
        root_logger.addHandler(handler)

    for handler in root_logger.handlers:
        has_filter = any(isinstance(flt, SecretRedactingFilter) for flt in handler.filters)
        if not has_filter:
            handler.addFilter(SecretRedactingFilter())
