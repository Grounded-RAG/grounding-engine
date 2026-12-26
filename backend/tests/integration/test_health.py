"""Integration tests for basic application endpoints."""

import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import health as health_module
from app.core.database import dispose_database
from app.main import create_app


def test_repeated_app_lifespans_release_database_connections_on_their_own_loop(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing one API instance must not leave its pooled connections for the next loop."""

    # Exercise the real PostgreSQL pool without requiring MinIO or Qdrant.
    monkeypatch.setattr(
        health_module, "ensure_storage_ready", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(health_module, "ping_qdrant", Mock(return_value=True))

    try:
        for _ in range(2):
            with TestClient(create_app()) as api:
                response = api.get("/health/ready")
                assert response.status_code == 200, response.text
                assert response.json()["checks"]["database"] == "ok"
    finally:
        asyncio.run(dispose_database())
    assert "attached to a different loop" not in caplog.text
    assert "Event loop is closed" not in caplog.text


def test_root_returns_service_metadata(client: TestClient) -> None:
    """Root endpoint should expose basic service metadata."""

    response = client.get("/")

    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "Grounded Backend"
    assert payload["environment"] == "development"
    assert payload["version"] == "0.1.0"


def test_live_health_endpoint(client: TestClient) -> None:
    """Liveness endpoint should report alive."""

    response = client.get("/health/live")

    assert response.status_code == 200
    assert response.json() == {"status": "alive"}


def test_ready_health_endpoint_reports_dependency_status(
    client: TestClient,
    monkeypatch,
) -> None:
    """Readiness endpoint should report dependency readiness."""

    async def database_ready() -> bool:
        return True

    async def storage_ready() -> bool:
        return True

    def qdrant_ready() -> bool:
        return True

    monkeypatch.setattr(health_module, "ping_database", database_ready)
    monkeypatch.setattr(health_module, "ensure_storage_ready", storage_ready)
    monkeypatch.setattr(health_module, "ping_qdrant", qdrant_ready)

    response = client.get("/health/ready")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ready",
        "service": "Grounded Backend",
        "environment": "development",
        "version": "0.1.0",
        "checks": {
            "config": "ok",
            "database": "ok",
            "storage": "ok",
            "vector_store": "ok",
        },
    }


@pytest.mark.parametrize("failed_check", ["database", "storage", "vector_store"])
def test_ready_health_endpoint_returns_503_when_dependency_fails(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    failed_check: str,
) -> None:
    """Readiness endpoint should fail closed when a dependency is unavailable."""

    async def database_ready() -> bool:
        return failed_check != "database"

    async def storage_ready() -> bool:
        return failed_check != "storage"

    def qdrant_ready() -> bool:
        return failed_check != "vector_store"

    monkeypatch.setattr(health_module, "ping_database", database_ready)
    monkeypatch.setattr(health_module, "ensure_storage_ready", storage_ready)
    monkeypatch.setattr(health_module, "ping_qdrant", qdrant_ready)

    response = client.get("/health/ready")

    assert response.status_code == 503
    expected_checks = dict.fromkeys(
        ("config", "database", "storage", "vector_store"), "ok"
    )
    expected_checks[failed_check] = "error"
    assert response.json() == {
        "status": "not_ready",
        "service": "Grounded Backend",
        "environment": "development",
        "version": "0.1.0",
        "checks": expected_checks,
    }
