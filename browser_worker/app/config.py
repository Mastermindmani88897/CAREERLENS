"""Configuration for the standalone CareerLens Browser Automation Worker."""

from __future__ import annotations

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_WEAK_SECRET_MARKERS = (
    "changeme",
    "change-me",
    "placeholder",
    "replace-with",
    "secret",
    "password",
    "default",
)


class WorkerSettings(BaseSettings):
    """Environment configuration for the isolated Playwright worker service."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"

    # Optional outbound polling configuration for Render -> Laptop bridge (Phase 37)
    CAREERLENS_BACKEND_URL: str = ""
    WORKER_NAME: str = "windows-local-worker"
    WORKER_POLL_IDLE_SECONDS: float = 10.0
    WORKER_POLL_ACTIVE_SECONDS: float = 2.0
    WORKER_LEASE_HEARTBEAT_SECONDS: float = 20.0

    # Shared Bearer secret between CareerLens backend and browser worker.
    WORKER_SHARED_SECRET: str = ""
    AUTOFILL_WORKER_SECRET: str = ""

    # Browser execution settings
    WORKER_HEADLESS: bool = True
    WORKER_NAVIGATION_TIMEOUT_MS: int = 20000
    WORKER_SESSION_TTL_MINUTES: int = 30
    WORKER_MAX_INSPECTION_FIELDS: int = 150
    WORKER_ALLOW_DIRECT_CAREER_PAGES: bool = True
    WORKER_ALLOWED_ATS_DOMAINS: list[str] = [
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "jobs.lever.co",
    ]

    # Explicit opt-in ONLY for controlled local mock ATS testing (never enable in prod)
    WORKER_ALLOW_LOCAL_TEST_URLS: bool = False

    @property
    def effective_secret(self) -> str:
        return (self.WORKER_SHARED_SECRET or self.AUTOFILL_WORKER_SECRET or "").strip()

    @model_validator(mode="after")
    def validate_worker_security(self) -> WorkerSettings:
        """Reject missing/weak secrets and local test flags in production."""
        if self.ENVIRONMENT.strip().lower() in ("production", "prod"):
            secret = self.effective_secret
            lowered = secret.lower()
            if not secret or len(secret) < 32 or any(m == lowered for m in _WEAK_SECRET_MARKERS):
                raise ValueError(
                    "WORKER_SHARED_SECRET (or AUTOFILL_WORKER_SECRET) must be a strong secret "
                    "of at least 32 characters in production."
                )
            if self.WORKER_ALLOW_LOCAL_TEST_URLS:
                raise ValueError("WORKER_ALLOW_LOCAL_TEST_URLS must be False in production.")
        backend_url = (self.CAREERLENS_BACKEND_URL or "").strip()
        if backend_url:
            from urllib.parse import urlparse

            parsed = urlparse(backend_url)
            host = (parsed.hostname or "").rstrip(".").lower()
            scheme = (parsed.scheme or "").lower()
            if parsed.username or parsed.password:
                raise ValueError("CAREERLENS_BACKEND_URL must not contain embedded credentials.")
            if scheme != "https":
                is_local_dev = (
                    self.ENVIRONMENT.strip().lower() not in ("production", "prod")
                    and scheme == "http"
                    and host in ("127.0.0.1", "localhost", "::1")
                )
                if not is_local_dev:
                    raise ValueError(
                        "CAREERLENS_BACKEND_URL must use HTTPS "
                        "(HTTP allowed only for localhost dev)."
                    )
        return self


worker_settings = WorkerSettings()
