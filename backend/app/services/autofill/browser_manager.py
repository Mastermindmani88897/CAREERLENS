"""
Playwright Browser Automation Manager for Phase 27.3.

Provides a hardened, isolated async Chromium context for inspecting supported
external ATS application forms (Greenhouse, Lever) with:
- Pre-navigation and in-flight SSRF / scheme / domain-allowlist enforcement.
- Strict navigation timeouts and resource limits (blocks heavy media/websockets).
- Zero-bypass detection of CAPTCHA, login walls, and anti-bot challenges.
- Deterministic browser/context/page cleanup without leaking candidate PII in logs.
"""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from app.core.config import settings
from app.core.logging import get_logger
from app.services.autofill.exceptions import (
    AccessRestrictedError,
    BrowserAutomationError,
    FormInspectionError,
    InvalidURLError,
    ProhibitedDestinationError,
    UnsupportedProviderError,
)
from app.services.autofill.url_validator import (
    is_prohibited_ip,
    resolve_hostname_ips,
    validate_external_application_url,
)

logger = get_logger("autofill.browser")

_BLOCKED_RESOURCE_TYPES = frozenset({"media", "websocket", "eventsource"})

_CAPTCHA_MARKERS = (
    "verify you are human",
    "verify that you are not a robot",
    "checking your browser",
    "just a moment...",
    "attention required! | cloudflare",
    "complete the security check",
    "please solve the captcha",
)

_AUTH_MARKERS = (
    "sign in to apply",
    "log in to apply",
    "sign in to continue",
    "please log in to view",
    "authentication required",
)


@dataclass(frozen=True)
class BarrierCheckResult:
    """Result of passive detection for CAPTCHA, auth gates, or anti-bot walls."""

    blocked: bool
    captcha_detected: bool = False
    auth_required: bool = False
    reason: str | None = None


@dataclass
class BrowserPageSnapshot:
    """Safe inspection snapshot returned after opening a validated ATS page."""

    final_url: str
    page_title: str
    http_status: int | None = None
    barrier: BarrierCheckResult = field(default_factory=lambda: BarrierCheckResult(blocked=False))


def validate_browser_request_url(
    url: str,
    *,
    is_navigation: bool = False,
    resolve_dns: bool = True,
) -> None:
    """
    Validate URLs intercepted inside Playwright before allowing network dispatch.

    - Document navigation requests must strictly satisfy full ATS URL allowlist
      and SSRF protections (`validate_external_application_url`).
    - Subresource requests (CSS, JS, XHR, fonts, images) must use HTTPS (or safe
      inline `data:`/`blob:`/`about:blank`) and must never target raw IPs or
      prohibited internal/private/loopback/metadata destinations.
    """
    if not url:
        raise InvalidURLError("Empty browser request URL rejected.")

    trimmed = url.strip()
    lower = trimmed.lower()

    if is_navigation:
        if lower == "about:blank":
            return
        validate_external_application_url(trimmed, resolve_dns=resolve_dns)
        return

    # Allow safe non-network browser subresource schemes
    if lower == "about:blank" or lower.startswith("blob:") or lower.startswith("data:"):
        return

    parsed = urlparse(trimmed)
    if parsed.scheme.lower() != "https":
        raise InvalidURLError(
            f"Blocked non-HTTPS subresource scheme '{parsed.scheme}' during form inspection."
        )

    if parsed.username or parsed.password:
        raise InvalidURLError("Blocked subresource URL containing embedded credentials.")

    hostname = (parsed.hostname or "").lower().strip()
    if not hostname:
        raise InvalidURLError("Blocked subresource URL without valid hostname.")

    try:
        ipaddress.ip_address(hostname)
        raise ProhibitedDestinationError(
            "Blocked direct IP subresource request during form inspection."
        )
    except ValueError:
        pass

    if resolve_dns:
        try:
            addr_info = resolve_hostname_ips(hostname, parsed.port or 443)
        except (socket.gaierror, socket.herror) as exc:
            raise InvalidURLError(
                f"DNS resolution failed for subresource host '{hostname}': {exc}"
            ) from exc

        for item in addr_info:
            ip_str = item[4][0]
            if is_prohibited_ip(ip_str):
                raise ProhibitedDestinationError(
                    f"Blocked subresource request resolving to prohibited destination '{ip_str}'."
                )


def inspect_barrier_signals(
    *,
    page_title: str,
    body_text_sample: str,
    has_captcha_widget: bool,
    has_login_password_form: bool,
    http_status: int | None = None,
) -> BarrierCheckResult:
    """
    Passively inspect rendered signals for CAPTCHA, login walls, or anti-bot blocks.
    CareerLens never clicks through, solves, or circumvents these barriers.
    """
    title_lower = (page_title or "").lower()
    text_lower = (body_text_sample or "").lower()
    combined = f"{title_lower}\n{text_lower}"

    if http_status in (401, 403):
        return BarrierCheckResult(
            blocked=True,
            auth_required=(http_status == 401),
            captcha_detected=any(m in combined for m in _CAPTCHA_MARKERS),
            reason=f"Target application page returned HTTP {http_status} access restriction.",
        )

    if has_captcha_widget or any(marker in combined for marker in _CAPTCHA_MARKERS):
        return BarrierCheckResult(
            blocked=True,
            captcha_detected=True,
            reason=(
                "External application page presented a CAPTCHA or anti-bot verification gate. "
                "Automated inspection stopped without bypassing."
            ),
        )

    if has_login_password_form or any(marker in combined for marker in _AUTH_MARKERS):
        return BarrierCheckResult(
            blocked=True,
            auth_required=True,
            reason=(
                "External application page requires candidate authentication/sign-in. "
                "Automated inspection stopped without bypassing."
            ),
        )

    return BarrierCheckResult(blocked=False)


async def detect_access_barriers(page: Any, http_status: int | None = None) -> BarrierCheckResult:
    """Inspect a Playwright page (and child frames) for CAPTCHA or authentication walls."""
    try:
        page_title = await page.title()
    except Exception:
        page_title = ""

    try:
        signals = await page.evaluate(
            """() => {
                const bodyText = (document.body?.innerText || '').slice(0, 4000);
                const captchaSel = [
                    'iframe[src*="recaptcha"]',
                    'iframe[src*="hcaptcha"]',
                    'iframe[src*="turnstile"]',
                    '.g-recaptcha',
                    '.h-captcha',
                    '.cf-turnstile',
                    '#cf-challenge-running'
                ].join(', ');
                const hasCaptchaWidget = Boolean(document.querySelector(captchaSel));
                const pwdInput = document.querySelector('input[type="password"]');
                const hasLoginPasswordForm = Boolean(
                    pwdInput && !document.querySelector('#application_form, form.application-form')
                );
                return { bodyText, hasCaptchaWidget, hasLoginPasswordForm };
            }"""
        )
    except Exception:
        signals = {"bodyText": "", "hasCaptchaWidget": False, "hasLoginPasswordForm": False}

    return inspect_barrier_signals(
        page_title=page_title,
        body_text_sample=str(signals.get("bodyText", "")),
        has_captcha_widget=bool(signals.get("hasCaptchaWidget", False)),
        has_login_password_form=bool(signals.get("hasLoginPasswordForm", False)),
        http_status=http_status,
    )


def _get_async_playwright() -> Any:
    """Import Playwright lazily so test environments without browser binaries stay clean."""
    try:
        from playwright.async_api import async_playwright
    except ImportError as exc:
        raise BrowserAutomationError(
            "Playwright is not installed in the backend environment."
        ) from exc
    return async_playwright


class SecureBrowserSession:
    """
    Isolated Playwright Chromium session with hardened lifecycle management,
    request interception, timeouts, and guaranteed resource cleanup.
    """

    def __init__(
        self,
        *,
        headless: bool | None = None,
        timeout_ms: int | None = None,
        resolve_dns: bool = True,
    ) -> None:
        self.headless = settings.AUTOFILL_BROWSER_HEADLESS if headless is None else headless
        self.timeout_ms = (
            settings.AUTOFILL_NAVIGATION_TIMEOUT_MS if timeout_ms is None else timeout_ms
        )
        self.resolve_dns = resolve_dns
        self._pw_cm: Any = None
        self._playwright: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self._navigation_redirects = 0
        self._blocked_reason: str | None = None

    async def __aenter__(self) -> SecureBrowserSession:
        async_playwright_fn = _get_async_playwright()
        try:
            self._pw_cm = async_playwright_fn()
            self._playwright = await self._pw_cm.__aenter__()
            self._browser = await self._playwright.chromium.launch(
                headless=self.headless,
                args=[
                    "--disable-dev-shm-usage",
                    "--disable-gpu",
                    "--disable-extensions",
                ],
            )
            self._context = await self._browser.new_context(
                accept_downloads=False,
                ignore_https_errors=False,
                viewport={"width": 1280, "height": 900},
                java_script_enabled=True,
            )
            self._page = await self._context.new_page()
            self._page.set_default_navigation_timeout(self.timeout_ms)
            self._page.set_default_timeout(self.timeout_ms)
            await self._page.route("**/*", self._handle_route)
            logger.info("[autofill.browser] Initialized isolated headless Chromium session.")
            return self
        except BrowserAutomationError:
            await self.close()
            raise
        except Exception as exc:
            await self.close()
            raise BrowserAutomationError(
                f"Failed to initialize browser automation session: {type(exc).__name__}"
            ) from exc

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        await self.close()

    async def _handle_route(self, route: Any) -> None:
        """Intercept and enforce SSRF/scheme/resource limits on every browser request."""
        request = route.request
        resource_type = getattr(request, "resource_type", "")
        is_nav = bool(getattr(request, "is_navigation_request", lambda: False)())

        if resource_type in _BLOCKED_RESOURCE_TYPES:
            await route.abort()
            return

        if is_nav and getattr(request, "frame", None) == getattr(self._page, "main_frame", None):
            self._navigation_redirects += 1
            if self._navigation_redirects > max(1, settings.AUTOFILL_MAX_REDIRECTS + 1):
                self._blocked_reason = "Exceeded maximum allowed navigation redirects."
                await route.abort()
                return

        try:
            validate_browser_request_url(
                request.url,
                is_navigation=is_nav,
                resolve_dns=self.resolve_dns,
            )
        except (InvalidURLError, ProhibitedDestinationError, UnsupportedProviderError) as exc:
            if is_nav:
                self._blocked_reason = exc.message
            logger.warning(
                "[autofill.browser] Aborted %s request to disallowed destination: %s",
                "navigation" if is_nav else "subresource",
                exc.message,
            )
            await route.abort()
            return

        await route.continue_()

    async def navigate(self, url: str) -> BrowserPageSnapshot:
        """
        Navigate safely to a pre-validated external ATS URL and check for access barriers.
        """
        if self._page is None:
            raise BrowserAutomationError("Browser page is not initialized.")

        # Re-validate target URL defensively right before navigation
        canonical_url, _ = validate_external_application_url(url, resolve_dns=self.resolve_dns)
        self._navigation_redirects = 0
        self._blocked_reason = None

        try:
            response = await self._page.goto(
                canonical_url,
                wait_until="domcontentloaded",
                timeout=self.timeout_ms,
            )
        except Exception as exc:
            if self._blocked_reason:
                raise ProhibitedDestinationError(self._blocked_reason) from exc
            exc_name = type(exc).__name__
            if "timeout" in exc_name.lower() or "timeout" in str(exc).lower():
                raise FormInspectionError(
                    f"Timed out loading external application page after {self.timeout_ms}ms."
                ) from exc
            raise FormInspectionError(
                f"Failed to load external application page ({exc_name})."
            ) from exc

        if self._blocked_reason:
            raise ProhibitedDestinationError(self._blocked_reason)

        http_status = getattr(response, "status", None) if response is not None else None
        final_url = str(getattr(self._page, "url", canonical_url) or canonical_url)

        # Validate final landed URL against ATS allowlist & SSRF checks
        validate_external_application_url(final_url, resolve_dns=self.resolve_dns)

        if http_status is not None and http_status >= 400 and http_status not in (401, 403):
            raise FormInspectionError(
                f"External application page is unavailable (HTTP {http_status})."
            )

        # Give client-rendered ATS widgets a brief settle window (bounded)
        try:
            await self._page.wait_for_load_state("networkidle", timeout=min(5000, self.timeout_ms))
        except Exception:
            pass  # Bounded settle; DOM content is already loaded

        try:
            page_title = await self._page.title()
        except Exception:
            page_title = ""

        barrier = await detect_access_barriers(self._page, http_status=http_status)
        if barrier.blocked:
            raise AccessRestrictedError(
                barrier.reason or "External application page restricted automated inspection."
            )

        return BrowserPageSnapshot(
            final_url=final_url,
            page_title=page_title,
            http_status=http_status,
            barrier=barrier,
        )

    @property
    def page(self) -> Any:
        """Return underlying Playwright page handle for form inspection."""
        return self._page

    async def close(self) -> None:
        """Deterministically close page, context, browser, and Playwright runtime."""
        for obj in (self._page, self._context, self._browser):
            if obj is not None:
                try:
                    await obj.close()
                except Exception:
                    pass
        self._page = None
        self._context = None
        self._browser = None

        if self._pw_cm is not None:
            try:
                await self._pw_cm.__aexit__(None, None, None)
            except Exception:
                pass
            self._pw_cm = None
            self._playwright = None


@asynccontextmanager
async def open_secure_browser_session(
    *,
    headless: bool | None = None,
    timeout_ms: int | None = None,
    resolve_dns: bool = True,
) -> AsyncIterator[SecureBrowserSession]:
    """Context manager factory for creating and cleaning up a SecureBrowserSession."""
    session = SecureBrowserSession(
        headless=headless,
        timeout_ms=timeout_ms,
        resolve_dns=resolve_dns,
    )
    async with session:
        yield session
