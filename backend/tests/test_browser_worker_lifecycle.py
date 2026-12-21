"""
Focused regression tests for Playwright browser lifecycle recovery,
route-handler closure races, single-active-session locking, manual-submit protection,
and sanitized traceback logging in polling_agent.py.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from browser_worker.app.automation import (  # noqa: E402
    ActiveApplicationConflictError,
    WorkerSessionManager,
    _safe_route_call,
)
from browser_worker.app.config import worker_settings  # noqa: E402
from browser_worker.app.schemas import WorkerInspectRequest  # noqa: E402
from browser_worker.app.security import WorkerURLError  # noqa: E402
from browser_worker.local_mock_portal import LocalMockATSServer  # noqa: E402
from browser_worker.polling_agent import _format_sanitized_traceback  # noqa: E402


class TargetClosedError(Exception):
    """Synthetic Playwright TargetClosedError matching class-name detection."""


@pytest.mark.asyncio
async def test_reuse_live_session_and_single_active_session_lock() -> None:
    """Live session is reused for same session_id and blocks a different session_id."""
    mgr = WorkerSessionManager()
    with (
        LocalMockATSServer() as portal,
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
    ):
        target_url = f"{portal.base_url}/mock-ats"
        try:
            res1 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-01",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res1.form_detected is True
            assert mgr.get_active_session_id() == "life-01"
            first_page = mgr._active.page

            # Reuse same live session
            res2 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-01",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res2.form_detected is True
            assert mgr._active.page is first_page

            # Single-active-session lock still rejects another session_id
            with pytest.raises(ActiveApplicationConflictError):
                await mgr.inspect(
                    WorkerInspectRequest(
                        session_id="life-02",
                        target_url=target_url,
                        portal_provider="direct_career",
                        open_interactive=True,
                    )
                )

            # Manual-submit protection: inspect never submits mock form
            assert portal.state.count == 0
        finally:
            await mgr.shutdown()


@pytest.mark.asyncio
async def test_recovery_after_page_closure() -> None:
    """Closing the Playwright page clears stale state and relaunches cleanly on next inspect."""
    mgr = WorkerSessionManager()
    with (
        LocalMockATSServer() as portal,
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
    ):
        target_url = f"{portal.base_url}/mock-ats"
        try:
            res1 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-page-close",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res1.form_detected is True
            old_page = mgr._active.page
            await old_page.close()

            # Liveness helper immediately reports no live active session
            assert mgr.get_active_session_id() is None

            # Next inspect recovers with a fresh open page
            res2 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-page-close",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res2.form_detected is True
            assert mgr._active is not None
            assert mgr._active.page is not old_page
            assert mgr._active.page.is_closed() is False
            assert portal.state.count == 0
        finally:
            await mgr.shutdown()


@pytest.mark.asyncio
async def test_recovery_after_browser_disconnect() -> None:
    """Disconnecting/closing Chromium clears stale handle and relaunches cleanly."""
    mgr = WorkerSessionManager()
    with (
        LocalMockATSServer() as portal,
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
    ):
        target_url = f"{portal.base_url}/mock-ats"
        try:
            res1 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-browser-close",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res1.form_detected is True
            old_browser = mgr._active.browser
            await old_browser.close()

            assert mgr.get_active_session_id() is None

            res2 = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="life-browser-close",
                    target_url=target_url,
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res2.form_detected is True
            assert mgr._active is not None
            assert mgr._active.browser is not old_browser
            assert mgr._active.browser.is_connected() is True
            assert portal.state.count == 0
        finally:
            await mgr.shutdown()


@pytest.mark.asyncio
async def test_launch_cleanup_errors_do_not_mask_original_exception() -> None:
    """Teardown TargetClosedError during failed launch must not mask original WorkerURLError."""
    mgr = WorkerSessionManager()

    fake_page = MagicMock()
    fake_page.set_default_timeout = MagicMock()
    fake_page.goto = AsyncMock(side_effect=RuntimeError("original nav boom"))

    fake_context = MagicMock()
    fake_context.route = AsyncMock()
    fake_context.new_page = AsyncMock(return_value=fake_page)
    fake_context.close = AsyncMock(side_effect=TargetClosedError("context already gone"))

    fake_browser = MagicMock()
    fake_browser.new_context = AsyncMock(return_value=fake_context)
    fake_browser.close = AsyncMock(side_effect=TargetClosedError("browser already gone"))

    fake_pw = MagicMock()
    fake_pw.chromium.launch = AsyncMock(return_value=fake_browser)
    fake_pw.stop = AsyncMock(side_effect=TargetClosedError("pw already stopped"))

    fake_cm = MagicMock()
    fake_cm.start = AsyncMock(return_value=fake_pw)

    with (
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
        patch("playwright.async_api.async_playwright", return_value=fake_cm),
    ):
        with pytest.raises(WorkerURLError, match="Navigation blocked or failed"):
            await mgr._ensure_open_session(
                session_id="mask-test",
                target_url="http://127.0.0.1:18090/mock-ats",
                portal_provider="direct_career",
                headless=True,
            )
    assert mgr._active is None


@pytest.mark.asyncio
async def test_inspect_clears_stale_session_on_target_closed_error() -> None:
    """If page.title() raises TargetClosedError mid-inspect, stale session ref is cleared."""
    mgr = WorkerSessionManager()
    fake_sess = MagicMock()
    fake_sess.session_id = "mid-close"
    fake_sess.browser.is_connected.return_value = True
    fake_sess.page.is_closed.return_value = False
    fake_sess.page.title = AsyncMock(side_effect=TargetClosedError("Target closed mid-inspect"))
    fake_sess.close = AsyncMock()
    mgr._active = fake_sess

    with patch.object(mgr, "_ensure_open_session", AsyncMock(return_value=fake_sess)):
        with pytest.raises(TargetClosedError):
            await mgr.inspect(
                WorkerInspectRequest(
                    session_id="mid-close",
                    target_url="https://boards.greenhouse.io/example/jobs/123",
                    portal_provider="greenhouse",
                    open_interactive=True,
                )
            )
    assert mgr._active is None
    fake_sess.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_safe_route_call_tolerates_target_closed_error() -> None:
    """Async route handler operations swallow TargetClosedError cleanly on page-closure race."""

    async def _closed_route() -> None:
        raise TargetClosedError("Target page, context or browser has been closed")

    await _safe_route_call(_closed_route(), "abort")


def test_format_sanitized_traceback_hides_sensitive_exception_message() -> None:
    """Sanitized traceback logs class + stack frames while omitting exception message text."""
    secret_marker = "SUPER_SECRET_TOKEN_AND_CANDIDATE_EMAIL@example.com"
    try:
        raise TargetClosedError(f"leaked value={secret_marker}")
    except TargetClosedError as exc:
        formatted = _format_sanitized_traceback(exc)

    assert "TargetClosedError" in formatted
    assert "test_format_sanitized_traceback_hides_sensitive_exception_message" in formatted
    assert secret_marker not in formatted
