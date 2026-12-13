"""Shared pytest fixtures for Postqueue tests."""

import asyncio
import sys

import pytest

from app.config import Settings
from app.security import generate_encryption_key

if sys.platform == "win32":

    @pytest.fixture(scope="session")
    def event_loop_policy() -> asyncio.AbstractEventLoopPolicy:
        """Use SelectorEventLoop on Windows so psycopg async tests can run."""
        return asyncio.WindowsSelectorEventLoopPolicy()


@pytest.fixture
def test_settings() -> Settings:
    """Return isolated Settings suitable for unit tests without external services."""
    return Settings(
        app_env="test",
        log_level="INFO",
        auto_migrate=False,
        database_url="postgresql://postqueue:test@localhost:5432/postqueue",
        redis_url="redis://localhost:6379/0",
        token_encryption_key=generate_encryption_key(),
    )
