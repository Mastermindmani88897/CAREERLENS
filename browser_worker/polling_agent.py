"""
CareerLens Laptop Outbound Polling Agent (Phase 37).

Initiates outbound HTTPS requests from a local Windows machine to the deployed
CareerLens backend, eliminating inbound firewall/router port-forwarding needs.
Maintains strictly one active Chromium session at a time, renews fenced job leases,
never clicks Submit automatically, and cleans up sessions/temp files on exit.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import random
import socket
import traceback
from typing import Any
from urllib.parse import urlparse

import httpx

try:
    from browser_worker.app.automation import WorkerSessionManager, worker_session_manager
    from browser_worker.app.config import worker_settings
    from browser_worker.app.schemas import (
        WorkerFillRequest,
        WorkerInspectRequest,
        WorkerVerifyPortalRequest,
    )
except ImportError:
    from app.automation import WorkerSessionManager, worker_session_manager
    from app.config import worker_settings

    from app.schemas import (
        WorkerFillRequest,
        WorkerInspectRequest,
        WorkerVerifyPortalRequest,
    )

logger = logging.getLogger("careerlens.polling_agent")


def _format_sanitized_traceback(exc: BaseException) -> str:
    """
    Format exception class and stack frame locations WITHOUT exception message text
    so candidate PII, form values, resume content, URLs, or secrets are never logged.
    """
    frames = "".join(traceback.format_tb(exc.__traceback__)).strip()
    if frames:
        return f"{type(exc).__name__}\n{frames}"
    return type(exc).__name__


def validate_backend_poll_url(raw_url: str) -> str:
    """Validate HTTPS backend URL (allowing http://localhost only outside production)."""
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        raise ValueError("CAREERLENS_BACKEND_URL is required to start the polling agent.")
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or not parsed.netloc:
        raise ValueError("CAREERLENS_BACKEND_URL must include a valid host.")
    if parsed.username or parsed.password:
        raise ValueError("CAREERLENS_BACKEND_URL must not contain embedded credentials.")
    is_prod = worker_settings.ENVIRONMENT.strip().lower() in ("production", "prod")
    if scheme == "https":
        return cleaned
    if scheme == "http" and not is_prod and host in ("127.0.0.1", "localhost", "::1"):
        return cleaned
    raise ValueError(
        "CAREERLENS_BACKEND_URL must use HTTPS (HTTP is allowed only for local localhost testing)."
    )


def _agent_headers() -> dict[str, str]:
    secret = worker_settings.effective_secret
    if not secret:
        raise ValueError(
            "WORKER_SHARED_SECRET (or AUTOFILL_WORKER_SECRET) must be set before polling."
        )
    if worker_settings.ENVIRONMENT.strip().lower() in ("production", "prod") and len(secret) < 32:
        raise ValueError("Production worker secret must be at least 32 characters.")
    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
    }


async def _renew_lease_periodically(
    client: httpx.AsyncClient,
    *,
    job_id: str,
    lease_token: str,
    worker_name: str,
    headers: dict[str, str],
    interval_seconds: float,
    abort_event: asyncio.Event,
) -> None:
    """Renew active job lease cleanly while Playwright runs; signal abort if cancelled."""
    interval = max(5.0, interval_seconds)
    while not abort_event.is_set():
        await asyncio.sleep(interval)
        if abort_event.is_set():
            break
        try:
            resp = await client.post(
                f"/api/v1/worker-bridge/jobs/{job_id}/heartbeat",
                json={"worker_name": worker_name, "lease_token": lease_token},
                headers=headers,
            )
            if resp.status_code == 409:
                logger.warning("[polling] Lease lost for job %s; stopping active task.", job_id)
                abort_event.set()
                break
            if resp.status_code == 200 and resp.json().get("should_abort"):
                logger.info("[polling] Backend cancelled session for job %s; aborting.", job_id)
                abort_event.set()
                break
        except httpx.HTTPError as exc:
            logger.warning("[polling] Transient lease renewal failure (%s).", type(exc).__name__)


async def _execute_claimed_job(
    client: httpx.AsyncClient,
    *,
    job: dict[str, Any],
    session_manager: WorkerSessionManager,
    worker_name: str,
    headers: dict[str, str],
    heartbeat_interval: float,
) -> int:
    """Execute one claimed non-submitting job locally and report outcome under lease_token."""
    job_id = str(job["job_id"])
    lease_token = str(job["lease_token"])
    job_type = str(job["job_type"])
    session_id = str(job["session_id"])

    abort_event = asyncio.Event()
    lease_task = asyncio.create_task(
        _renew_lease_periodically(
            client,
            job_id=job_id,
            lease_token=lease_token,
            worker_name=worker_name,
            headers=headers,
            interval_seconds=heartbeat_interval,
            abort_event=abort_event,
        )
    )

    payload: dict[str, Any] = {
        "worker_name": worker_name,
        "lease_token": lease_token,
        "success": True,
    }
    try:
        if job_type == "inspect_portal":
            res = await session_manager.inspect(
                WorkerInspectRequest(
                    session_id=session_id,
                    target_url=str(job["target_url"]),
                    portal_provider=str(job.get("portal_provider") or "direct_career"),
                    open_interactive=bool(job.get("open_interactive", True)),
                )
            )
            payload["inspect_result"] = res.model_dump()
        elif job_type in ("fill_portal", "apply_answers"):
            res = await session_manager.fill(
                WorkerFillRequest(
                    session_id=session_id,
                    target_url=str(job["target_url"]),
                    portal_provider=str(job.get("portal_provider") or "direct_career"),
                    keep_browser_open=bool(job.get("keep_browser_open", True)),
                    fields=list(job.get("fields") or []),
                    resume=job.get("resume"),
                )
            )
            fill_dict = res.model_dump()
            unavail = job.get("resume_unavailable_reason")
            if (
                job.get("resume") is None
                and unavail
                and fill_dict.get("resume_status")
                in (
                    "skipped_missing",
                    "failed",
                )
            ):
                fill_dict["resume_reason"] = (
                    f"{unavail} Please attach your resume manually on the employer portal."
                )
            payload["fill_result"] = fill_dict
        elif job_type == "verify_portal_submission":
            res = await session_manager.verify_portal_submission(
                WorkerVerifyPortalRequest(
                    session_id=session_id,
                    target_url=str(job["target_url"]),
                    portal_provider=str(job.get("portal_provider") or "direct_career"),
                    wait_seconds=float(job.get("wait_seconds", 1.5)),
                )
            )
            payload["verify_result"] = res.model_dump()
        elif job_type == "close_session":
            closed = await session_manager.close_session(session_id)
            payload["close_result"] = {"session_id": session_id, "closed": closed}
        else:
            payload["success"] = False
            payload["error_message"] = f"Unsupported polled job type '{job_type}'."

        if abort_event.is_set() and job_type != "close_session":
            await session_manager.close_session(session_id)
            payload["success"] = False
            payload["error_message"] = "Job aborted because session was cancelled or lease expired."
    except Exception as exc:
        logger.warning(
            "[polling] Job %s (%s) raised %s",
            job_id,
            job_type,
            _format_sanitized_traceback(exc),
        )
        payload["success"] = False
        payload["error_message"] = f"Browser automation error ({type(exc).__name__})."
    finally:
        abort_event.set()
        lease_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await lease_task

    try:
        res_post = await client.post(
            f"/api/v1/worker-bridge/jobs/{job_id}/result",
            json=payload,
            headers=headers,
        )
        if res_post.status_code == 200:
            data = res_post.json()
            return int(data.get("next_poll_seconds", 10))
        logger.warning(
            "[polling] Result rejected for job %s (HTTP %s).",
            job_id,
            res_post.status_code,
        )
    except httpx.HTTPError as exc:
        logger.warning(
            "[polling] Failed delivering result for job %s (%s).",
            job_id,
            type(exc).__name__,
        )
    return 5


async def send_startup_heartbeat(
    client: httpx.AsyncClient,
    *,
    worker_name: str,
    session_manager: WorkerSessionManager,
    headers: dict[str, str],
) -> None:
    """Register worker cleanly and reconcile stale pre-restart session state."""
    active_sid = session_manager.get_active_session_id()
    await client.post(
        "/api/v1/worker-bridge/heartbeat",
        json={
            "worker_name": worker_name,
            "status": "busy" if active_sid else "idle",
            "active_session_id": active_sid,
            "capabilities": {
                "headless": worker_settings.WORKER_HEADLESS,
                "single_application_only": True,
                "supported_providers": ["greenhouse", "lever", "direct_career"],
            },
        },
        headers=headers,
    )


async def run_polling_iteration(
    client: httpx.AsyncClient,
    *,
    session_manager: WorkerSessionManager = worker_session_manager,
    worker_name: str | None = None,
    headers: dict[str, str] | None = None,
    heartbeat_interval: float | None = None,
) -> tuple[bool, int]:
    """
    Execute one single outbound claim/process cycle cleanly.
    Returns (did_execute_job, recommended_sleep_seconds).
    """
    eff_name = worker_name or worker_settings.WORKER_NAME or socket.gethostname()
    eff_headers = headers or _agent_headers()
    active_sid = session_manager.get_active_session_id()

    resp = await client.post(
        "/api/v1/worker-bridge/jobs/claim",
        json={"worker_name": eff_name, "active_session_id": active_sid},
        headers=eff_headers,
    )
    resp.raise_for_status()
    data = resp.json()
    job = data.get("job")
    if not job:
        return False, int(data.get("poll_after_seconds", 10))

    next_poll = await _execute_claimed_job(
        client,
        job=job,
        session_manager=session_manager,
        worker_name=eff_name,
        headers=eff_headers,
        heartbeat_interval=float(
            heartbeat_interval or worker_settings.WORKER_LEASE_HEARTBEAT_SECONDS
        ),
    )
    return True, next_poll


async def run_polling_loop(
    backend_url: str,
    *,
    worker_name: str | None = None,
    session_manager: WorkerSessionManager = worker_session_manager,
) -> None:
    """Persistent outbound HTTPS polling loop with Render cold-start backoff & clean exit."""
    base_url = validate_backend_poll_url(backend_url)
    eff_headers = _agent_headers()
    eff_name = worker_name or worker_settings.WORKER_NAME or socket.gethostname()

    backoff = 2.0
    startup_sent = False
    is_local_dev = base_url.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))
    async with httpx.AsyncClient(
        base_url=base_url,
        timeout=25.0,
        trust_env=not is_local_dev,
    ) as client:
        try:
            while True:
                try:
                    if not startup_sent:
                        await send_startup_heartbeat(
                            client,
                            worker_name=eff_name,
                            session_manager=session_manager,
                            headers=eff_headers,
                        )
                        startup_sent = True
                    _ran, sleep_sec = await run_polling_iteration(
                        client,
                        session_manager=session_manager,
                        worker_name=eff_name,
                        headers=eff_headers,
                    )
                    backoff = 2.0
                    if sleep_sec > 0:
                        await asyncio.sleep(sleep_sec)
                except (TimeoutError, httpx.HTTPError) as exc:
                    jitter = random.uniform(0.0, 1.5)  # noqa: S311
                    logger.warning(
                        "[polling] Backend unreachable/cold-starting (%s); retrying in %.1fs.",
                        type(exc).__name__,
                        backoff + jitter,
                    )
                    await asyncio.sleep(backoff + jitter)
                    backoff = min(30.0, backoff * 2.0)
        finally:
            await session_manager.shutdown()


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = argparse.ArgumentParser(
        description="CareerLens outbound browser worker polling agent."
    )
    parser.add_argument(
        "--backend-url",
        default=worker_settings.CAREERLENS_BACKEND_URL,
        help="CareerLens backend HTTPS URL (or http://127.0.0.1 in non-prod dev).",
    )
    parser.add_argument(
        "--worker-name",
        default=worker_settings.WORKER_NAME,
        help="Logical worker identifier.",
    )
    args = parser.parse_args()
    logger.info("Starting CareerLens outbound polling agent '%s'...", args.worker_name)
    try:
        asyncio.run(run_polling_loop(args.backend_url, worker_name=args.worker_name))
    except KeyboardInterrupt:
        logger.info("Polling agent stopped by operator.")


if __name__ == "__main__":
    main()
