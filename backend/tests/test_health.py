from fastapi.testclient import TestClient


def test_health_check_v1(client: TestClient):
    """Verify GET /api/v1/health returns 200 and expected machine-readable payload."""
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["app"] == "CareerLens"
    assert "version" in data


def test_health_check_root_alias(client: TestClient):
    """Verify GET /health alias returns 200 and status ok."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"


def test_root_endpoint(client: TestClient):
    """Verify GET / returns 200 with service metadata."""
    response = client.get("/")
    assert response.status_code == 200
    data = response.json()
    assert data["app"] == "CareerLens"
    assert data["health"] == "/api/v1/health"


def test_openapi_spec(client: TestClient):
    """Verify OpenAPI JSON specification is available."""
    response = client.get("/api/v1/openapi.json")
    assert response.status_code == 200
    data = response.json()
    assert data["info"]["title"] == "CareerLens"


def test_health_requires_no_auth(client: TestClient):
    """Verify health endpoint does not require any credentials, tokens, or auth headers."""
    response = client.get("/api/v1/health", headers={})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_normalize_async_database_url_for_render_and_paas():
    """Verify Render/PaaS postgres:// and postgresql:// URIs normalize cleanly to asyncpg."""
    from app.core.config import _normalize_async_database_url

    assert (
        _normalize_async_database_url("postgres://user:pass@dpg-host:5432/careerlens")
        == "postgresql+asyncpg://user:pass@dpg-host:5432/careerlens"
    )
    assert (
        _normalize_async_database_url("postgresql://user:pass@dpg-host:5432/careerlens")
        == "postgresql+asyncpg://user:pass@dpg-host:5432/careerlens"
    )
    assert (
        _normalize_async_database_url("postgresql+asyncpg://user:pass@localhost:5432/db")
        == "postgresql+asyncpg://user:pass@localhost:5432/db"
    )


def test_settings_env_aliases_and_prod_guard(monkeypatch):
    """Verify APP_ENV / APP_DEBUG aliases apply without bypassing production checks."""
    import pytest
    from pydantic import ValidationError

    from app.core.config import Settings

    monkeypatch.delenv("ENVIRONMENT", raising=False)
    monkeypatch.delenv("DEBUG", raising=False)

    s = Settings(
        APP_ENV="staging",
        APP_DEBUG="false",
        DATABASE_URL="postgresql+asyncpg://user:real_pass@db:5432/app",
        JWT_SECRET_KEY="x" * 32,
        _env_file=None,
    )
    assert s.ENVIRONMENT == "staging"
    assert s.DEBUG is False

    with pytest.raises(ValidationError):
        Settings(
            APP_ENV="production",
            APP_DEBUG="true",
            DATABASE_URL="postgresql+asyncpg://user:real_pass@db:5432/app",
            JWT_SECRET_KEY="x" * 32,
            _env_file=None,
        )
