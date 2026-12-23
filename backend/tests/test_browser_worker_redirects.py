"""
Regression tests for popup/new-tab navigation, per-chain redirect hop tracking,
SSRF redirect blocking, Greenhouse/Lever URL validation, and sanitized route logs.
"""

from __future__ import annotations

import asyncio
import http.server
import socket
import sys
import threading
from pathlib import Path
from unittest.mock import patch

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from browser_worker.app.automation import (  # noqa: E402
    _MAX_REDIRECT_HOPS,
    WorkerSessionManager,
    _count_redirect_chain,
    _sanitize_url_for_log,
)
from browser_worker.app.config import worker_settings  # noqa: E402
from browser_worker.app.schemas import WorkerInspectRequest  # noqa: E402
from browser_worker.app.security import WorkerURLError, validate_portal_url  # noqa: E402


class _RedirectMockHandler(http.server.BaseHTTPRequestHandler):
    """Local mock server simulating 12 subresource 302s + new-tab Apply 302 + redirect loop."""

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_GET(self) -> None:  # noqa: N802
        path = self.path.split("?", 1)[0]
        if path == "/listing":
            imgs = "".join(f'<img src="/asset-redir/{i}" alt="">' for i in range(12))
            body = (
                "<!doctype html><html><head><title>Mock Listing</title></head><body>"
                "<h1>Remote Engineer</h1>"
                f'{imgs}<a id="apply-link" href="/l/apply-redirect" target="_blank">Apply Now</a>'
                "</body></html>"
            ).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path.startswith("/asset-redir/"):
            idx = path.rsplit("/", 1)[-1]
            self.send_response(302)
            self.send_header("Location", f"/asset-final/{idx}")
            self.end_headers()
            return

        if path.startswith("/asset-final/"):
            # Minimal 1x1 transparent GIF
            gif = (
                b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00!"
                b"\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x02D\x01\x00;"
            )
            self.send_response(200)
            self.send_header("Content-Type", "image/gif")
            self.end_headers()
            self.wfile.write(gif)
            return

        if path == "/l/apply-redirect":
            self.send_response(302)
            self.send_header("Location", "/employer-form")
            self.end_headers()
            return

        if path == "/employer-form":
            body = (
                b"<!doctype html><html><head><title>Employer Application</title></head><body>"
                b'<form id="application_form"><label for="name">Full Name</label>'
                b'<input id="name" name="full_name" required>'
                b'<button type="submit">Submit Application</button></form></body></html>'
            )
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)
            return

        if path.startswith("/loop/"):
            step = int(path.rsplit("/", 1)[-1])
            self.send_response(302)
            self.send_header("Location", f"/loop/{step + 1}")
            self.end_headers()
            return

        self.send_response(404)
        self.end_headers()


class _LocalRedirectServer:
    def __init__(self) -> None:
        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectMockHandler)
        self.port = self._server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> _LocalRedirectServer:
        self._thread.start()
        return self

    def __exit__(self, *_args: object) -> None:
        self._server.shutdown()
        self._server.server_close()


def _fake_public_getaddrinfo(ip: str):
    def _resolver(host: str, port: int, **_kwargs: object) -> list[tuple[object, ...]]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    return _resolver


@pytest.mark.asyncio
async def test_popup_apply_redirect_succeeds_after_subresource_redirects() -> None:
    """
    Regression test for the ERR_BLOCKED_BY_CLIENT second-tab bug:
    12 subresource HTTP 302 redirects on tab 1 must NOT exhaust redirect limits
    and block a legitimate new-tab Apply redirect (/l/apply-redirect -> /employer-form).
    """
    mgr = WorkerSessionManager()
    with (
        _LocalRedirectServer() as server,
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
    ):
        try:
            res = await mgr.inspect(
                WorkerInspectRequest(
                    session_id="popup-redir-01",
                    target_url=f"{server.base_url}/listing",
                    portal_provider="direct_career",
                    open_interactive=True,
                )
            )
            assert res.session_kept_open is True
            sess = mgr._active
            assert sess is not None

            # Click target="_blank" Apply link triggering 302 redirect in a second tab
            async with sess.context.expect_page() as popup_info:
                await sess.page.click("#apply-link")
            popup = await popup_info.value
            await popup.wait_for_load_state("domcontentloaded")
            assert popup.url == f"{server.base_url}/employer-form"
            assert await popup.title() == "Employer Application"
            assert popup in sess.popup_pages

            # Closing popup safely removes it from tracked popup_pages without killing session
            await popup.close()
            await asyncio.sleep(0.1)
            assert popup not in sess.popup_pages
            assert mgr.get_active_session_id() == "popup-redir-01"
        finally:
            await mgr.shutdown()


@pytest.mark.asyncio
async def test_malicious_redirect_chain_still_blocked_after_max_hops() -> None:
    """A single navigation redirect loop exceeding _MAX_REDIRECT_HOPS must be aborted."""
    mgr = WorkerSessionManager()
    with (
        _LocalRedirectServer() as server,
        patch.object(worker_settings, "WORKER_HEADLESS", True),
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", True),
    ):
        try:
            with pytest.raises(ValueError, match="Excessive portal HTTP redirects"):
                await mgr.inspect(
                    WorkerInspectRequest(
                        session_id="loop-block-01",
                        target_url=f"{server.base_url}/loop/0",
                        portal_provider="direct_career",
                        open_interactive=True,
                    )
                )
        finally:
            await mgr.shutdown()


def test_greenhouse_and_lever_urls_pass_validation_with_public_dns() -> None:
    """Legitimate Greenhouse and Lever HTTPS URLs pass validate_portal_url."""
    with (
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False),
        patch("socket.getaddrinfo", _fake_public_getaddrinfo("35.190.80.1")),
    ):
        gh = validate_portal_url(
            "https://boards.greenhouse.io/example/jobs/123456",
            require_ats_allowlist=True,
        )
        assert gh.startswith("https://boards.greenhouse.io/")

        lv = validate_portal_url(
            "https://jobs.lever.co/example/12345678-1234-1234-1234-1234567890ab/apply",
            require_ats_allowlist=True,
        )
        assert lv.startswith("https://jobs.lever.co/")


@pytest.mark.parametrize(
    ("bad_url", "resolved_ip"),
    [
        ("http://127.0.0.1/admin", "127.0.0.1"),
        ("https://localhost/internal", "127.0.0.1"),
        ("https://internal.example.com/secret", "10.0.0.5"),
        ("https://corp.example.com/router", "192.168.1.1"),
        ("http://169.254.169.254/latest/meta-data/", "169.254.169.254"),
        ("https://metadata.google.internal/computeMetadata/v1/", "169.254.169.254"),
    ],
)
def test_ssrf_blocks_localhost_private_and_metadata_redirects(
    bad_url: str,
    resolved_ip: str,
) -> None:
    """Redirect targets pointing to localhost, private IPs, or metadata endpoints are rejected."""
    with (
        patch.object(worker_settings, "WORKER_ALLOW_LOCAL_TEST_URLS", False),
        patch("socket.getaddrinfo", _fake_public_getaddrinfo(resolved_ip)),
    ):
        with pytest.raises(WorkerURLError):
            validate_portal_url(bad_url, resolve_dns=True)


def test_count_redirect_chain_and_sanitize_url_for_log() -> None:
    """Helper counts per-chain hops accurately and strips paths/queries/tokens in logs."""

    class _Req:
        def __init__(self, prev: object | None = None) -> None:
            self.redirected_from = prev

    r = _Req()
    for _ in range(_MAX_REDIRECT_HOPS + 2):
        r = _Req(r)
    assert _count_redirect_chain(r) == _MAX_REDIRECT_HOPS + 2

    sanitized = _sanitize_url_for_log(
        "https://boards.greenhouse.io/acme/jobs/999?token=SECRET_XYZ&email=a@b.com"
    )
    assert sanitized == "https://boards.greenhouse.io"
    assert "SECRET_XYZ" not in sanitized
    assert "a@b.com" not in sanitized
