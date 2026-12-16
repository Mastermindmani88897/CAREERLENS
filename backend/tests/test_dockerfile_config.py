"""Tests verifying production backend Dockerfile configuration and Compose compatibility."""

from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE_PATH = BACKEND_ROOT / "Dockerfile"


def test_backend_dockerfile_healthcheck_and_port_consistency() -> None:
    """Verify valid Dockerfile HEALTHCHECK syntax, non-root user, and consistent port wiring."""
    content = DOCKERFILE_PATH.read_text(encoding="utf-8")

    # Dockerfile HEALTHCHECK must use CMD, never Docker Compose's CMD-SHELL
    assert "CMD-SHELL" not in content
    assert "HEALTHCHECK" in content
    assert "USER careerlens" in content

    # Both local Compose default (8000) and Render dynamic PORT must be supported consistently
    assert "EXPOSE 8000" in content
    assert "${PORT:-8000}" in content
    assert 'curl -f "http://localhost:${PORT:-8000}/health"' in content
    assert "--port ${PORT:-8000}" in content
