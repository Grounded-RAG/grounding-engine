"""Shared pytest fixtures."""

import asyncio
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.core.database import dispose_database
from app.main import create_app


@pytest.fixture()
def async_runner() -> Iterator[asyncio.Runner]:
    """Keep each worker's database operations and cleanup on one live event loop."""

    with asyncio.Runner() as runner:
        try:
            yield runner
        finally:
            runner.run(dispose_database())


@pytest.fixture()
def client() -> TestClient:
    """Create a test client with a fresh settings cache."""

    get_settings.cache_clear()
    app = create_app()
    with TestClient(app) as test_client:
        yield test_client
    get_settings.cache_clear()
