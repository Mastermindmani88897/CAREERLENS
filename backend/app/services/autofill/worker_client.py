"""Authenticated HTTP client for communicating with the isolated Playwright browser worker."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import httpx

from app.core.config import settings
from app.core.logging import get_logger
from app.models.candidate import Resume
from app.services.autofill.exceptions import (
    ActiveApplicationConflictError,
    BrowserAutomationError,
    InvalidURLError,
)

logger = get_logger("autofill.worker_client")
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def is_browser_worker_configured() -> bool:
    """Return True when an isolated external Playwright browser worker URL is configured."""
    return bool((settings.AUTOFILL_WORKER_URL or "").strip())


def validate_worker_base_url(raw_url: str, *, is_production: bool | None = None) -> str:
    """
    Validate backend -> browser_worker base URL configuration.
    Allows HTTP only for explicit loopback localhost in non-production dev/test.
    Requires HTTPS for all remote worker connections and all production deployments.
    """
    raw = (raw_url or "").strip().rstrip("/")
    if not raw:
        raise BrowserAutomationError("Browser automation worker URL is not configured.")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").rstrip(".").lower().strip()
    if not host or not parsed.netloc:
        raise BrowserAutomationError("Browser automation worker URL must specify a valid host.")
    if parsed.username or parsed.password:
        raise BrowserAutomationError("Browser automation worker URL must not embed credentials.")
    if parsed.query or parsed.fragment:
        raise BrowserAutomationError(
            "Browser automation worker URL must not include query or fragment parameters."
        )

    prod = (
        settings.ENVIRONMENT.strip().lower() in ("production", "prod")
        if is_production is None
        else is_production
    )
    if scheme == "https":
        return raw
    if scheme == "http":
        if prod:
            raise BrowserAutomationError("Production browser automation worker URL must use HTTPS.")
        if host not in _LOOPBACK_HOSTS:
            raise BrowserAutomationError(
                "Remote browser automation worker URL must use HTTPS "
                "(HTTP is permitted only for local localhost development)."
            )
        return raw

    raise BrowserAutomationError("Browser automation worker URL must use http or https.")


def _worker_base_url() -> str:
    return validate_worker_base_url(settings.AUTOFILL_WORKER_URL)


def _worker_headers() -> dict[str, str]:
    secret = (settings.AUTOFILL_WORKER_SECRET or "").strip()
    if not secret:
        raise BrowserAutomationError(
            "AUTOFILL_WORKER_SECRET must be configured before connecting to the browser worker."
        )
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {secret}",
    }


def read_authorized_resume_base64(resume: Resume) -> tuple[str, str, str]:
    """
    Safely read an authorized candidate Resume file within RESUME_UPLOAD_DIR and return
    (filename, file_type, base64_ascii). Never exposes internal filesystem paths externally.
    """
    if not resume.file_path:
        raise BrowserAutomationError("Selected resume does not have a stored file.")

    upload_root = Path(settings.RESUME_UPLOAD_DIR).resolve()
    raw_path = Path(resume.file_path)
    resolved = raw_path.resolve() if raw_path.is_absolute() else (upload_root / raw_path).resolve()

    try:
        resolved.relative_to(upload_root)
    except ValueError:
        logger.warning(
            "[autofill.worker] Rejected out-of-bounds resume storage path for resume %s",
            resume.id,
        )
        raise BrowserAutomationError(
            "Authorized resume location failed safety verification."
        ) from None

    if not resolved.is_file():
        raise BrowserAutomationError("Selected resume file is unavailable in application storage.")

    raw_bytes = resolved.read_bytes()
    if not raw_bytes or len(raw_bytes) > settings.MAX_RESUME_SIZE_MB * 1024 * 1024:
        raise BrowserAutomationError("Selected resume file size is invalid for upload.")

    encoded = base64.b64encode(raw_bytes).decode("ascii")
    return resume.filename, resume.file_type, encoded


async def _post_worker(path: str, payload: dict[str, Any]) -> dict[str, Any]:
    url = f"{_worker_base_url()}{path}"
    timeout = float(max(5, settings.AUTOFILL_WORKER_TIMEOUT_SECONDS))
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            resp = await client.post(url, json=payload, headers=_worker_headers())
    except httpx.TimeoutException as exc:
        raise BrowserAutomationError(
            "Browser automation worker timed out while communicating with portal."
        ) from exc
    except httpx.HTTPError as exc:
        raise BrowserAutomationError(
            f"Browser automation worker is unreachable ({type(exc).__name__})."
        ) from exc

    if resp.status_code == 409:
        detail = _safe_detail(resp) or "Another active browser session is running on the worker."
        raise ActiveApplicationConflictError(detail)
    if resp.status_code == 400:
        raise InvalidURLError(_safe_detail(resp) or "Portal URL rejected by browser worker.")
    if resp.status_code >= 400:
        raise BrowserAutomationError(
            _safe_detail(resp) or f"Browser worker rejected request (HTTP {resp.status_code})."
        )
    return dict(resp.json())


def _safe_session_segment(session_id: str) -> str:
    cleaned = str(session_id or "").strip()
    if not cleaned:
        raise BrowserAutomationError("Session identifier cannot be empty.")
    return quote(cleaned, safe="")


async def worker_inspect_portal(
    *,
    session_id: str,
    target_url: str,
    portal_provider: str,
    open_interactive: bool = True,
) -> dict[str, Any]:
    sid = _safe_session_segment(session_id)
    return await _post_worker(
        f"/worker/v1/sessions/{sid}/inspect",
        {
            "session_id": session_id,
            "target_url": target_url,
            "portal_provider": portal_provider,
            "open_interactive": open_interactive,
        },
    )


async def worker_fill_portal(
    *,
    session_id: str,
    target_url: str,
    portal_provider: str,
    fields: list[dict[str, Any]],
    resume_payload: dict[str, Any] | None = None,
    keep_browser_open: bool = True,
) -> dict[str, Any]:
    sid = _safe_session_segment(session_id)
    return await _post_worker(
        f"/worker/v1/sessions/{sid}/fill",
        {
            "session_id": session_id,
            "target_url": target_url,
            "portal_provider": portal_provider,
            "keep_browser_open": keep_browser_open,
            "fields": fields,
            "resume": resume_payload,
        },
    )


async def worker_verify_portal_submission(
    *,
    session_id: str,
    target_url: str,
    portal_provider: str,
    wait_seconds: float = 1.5,
) -> dict[str, Any]:
    sid = _safe_session_segment(session_id)
    return await _post_worker(
        f"/worker/v1/sessions/{sid}/verify-portal-submission",
        {
            "session_id": session_id,
            "target_url": target_url,
            "portal_provider": portal_provider,
            "wait_seconds": wait_seconds,
        },
    )


async def worker_close_session(session_id: str) -> None:
    if not is_browser_worker_configured():
        return
    sid = _safe_session_segment(session_id)
    url = f"{_worker_base_url()}/worker/v1/sessions/{sid}"
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            await client.delete(url, headers=_worker_headers())
    except Exception:
        logger.debug("[autofill.worker] Non-blocking worker session close error for %s", session_id)


def _safe_detail(resp: httpx.Response) -> str | None:
    try:
        data = resp.json()
        detail = data.get("detail")
        return str(detail) if detail else None
    except Exception:
        return None
