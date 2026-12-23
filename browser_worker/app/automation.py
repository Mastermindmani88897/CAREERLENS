"""Isolated Playwright browser automation engine for single-opportunity workflows."""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlparse

from .config import worker_settings
from .schemas import (
    WorkerFieldOutcome,
    WorkerFieldSchema,
    WorkerFillRequest,
    WorkerFillResponse,
    WorkerInspectRequest,
    WorkerInspectResponse,
    WorkerResumeAttachment,
    WorkerVerifyPortalRequest,
    WorkerVerifyPortalResponse,
)
from .security import WorkerURLError, validate_portal_url

logger = logging.getLogger("careerlens.browser_worker")

_BLOCKED_RESOURCE_TYPES = frozenset({"media", "websocket", "eventsource"})
_MAX_REDIRECT_HOPS = 10

_CAPTCHA_MARKERS = (
    "verify you are human",
    "verify that you are not a robot",
    "checking your browser",
    "please solve the captcha",
)
_AUTH_MARKERS = (
    "sign in to apply",
    "log in to apply",
    "authentication required",
)
_CONFIRMATION_MARKERS = (
    "thank you for applying",
    "thanks for applying",
    "application has been received",
    "we have received your application",
    "your application has been submitted",
    "application submitted",
    "successfully applied",
)
_VALIDATION_MARKERS = (
    "this field is required",
    "please fill out this field",
    "please enter a valid",
    "missing required",
    "please correct the errors",
)
_CONFIRM_REF_RE = re.compile(
    r"(?:confirmation|application|reference|tracking)\s+(?:id|number|code|reference|ref|#)\s*"
    r"[:#]\s*([A-Z0-9][A-Z0-9\-_]{4,31})",
    re.IGNORECASE,
)

_DOM_DETECT_SCRIPT = """(portalProvider) => {
    const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
    const pickForm = () => {
        if (portalProvider === 'greenhouse') {
            return document.querySelector('#application_form')
                || document.querySelector('form[action*="greenhouse"]')
                || document.querySelector('form.application-form')
                || document.querySelector('form');
        }
        if (portalProvider === 'lever') {
            return document.querySelector('form.application-form')
                || document.querySelector('form[action*="lever"]')
                || document.querySelector('form');
        }
        return document.querySelector('form');
    };
    const form = pickForm();
    if (!form) return { formFound: false, rawFields: [] };

    const resolveLabel = (el) => {
        const aria = clean(el.getAttribute('aria-label'));
        if (aria) return { label: aria, accessibleName: aria };
        if (el.id) {
            const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
            if (lbl) {
                const txt = clean(lbl.innerText || lbl.textContent);
                if (txt) return { label: txt, accessibleName: txt };
            }
        }
        const parentLbl = el.closest('label');
        if (parentLbl) {
            const txt = clean(parentLbl.innerText || parentLbl.textContent);
            if (txt) return { label: txt, accessibleName: txt };
        }
        const wrap = el.closest('.field, .application-question, .form-group, fieldset, div, p, li');
        if (wrap) {
            const lbl = wrap.querySelector('label, legend');
            if (lbl) {
                const txt = clean(lbl.innerText || lbl.textContent);
                if (txt) return { label: txt, accessibleName: txt };
            }
        }
        const ph = clean(el.getAttribute('placeholder'));
        const nm = clean(el.getAttribute('name'));
        return { label: ph || nm || 'Unnamed field', accessibleName: aria || ph };
    };

    const nonData = new Set(['hidden', 'submit', 'button', 'reset', 'image', 'password']);
    const controls = Array.from(form.querySelectorAll('input, textarea, select'));
    const rawFields = [];
    const seenRadio = new Set();

    for (const el of controls) {
        const tag = el.tagName.toLowerCase();
        const typeAttr = (el.getAttribute('type') || 'text').toLowerCase();
        if (tag === 'input' && nonData.has(typeAttr)) continue;

        const fieldType = tag === 'textarea' ? 'textarea' : tag === 'select' ? 'select' : typeAttr;
        const nameAttr = clean(el.getAttribute('name')) || null;
        const idAttr = clean(el.getAttribute('id')) || null;

        if (fieldType === 'radio' && nameAttr) {
            if (seenRadio.has(nameAttr)) continue;
            seenRadio.add(nameAttr);
        }

        const { label, accessibleName } = resolveLabel(el);
        const required = el.hasAttribute('required')
            || el.getAttribute('aria-required') === 'true'
            || /\\*$/.test(label);

        let options = [];
        if (tag === 'select') {
            options = Array.from(el.options || [])
                .filter((o) => clean(o.value) || clean(o.text))
                .map((o) => ({ label: clean(o.text) || clean(o.value), value: clean(o.value) }));
        } else if (fieldType === 'radio' && nameAttr) {
            const escapedName = CSS.escape(nameAttr);
            const radios = form.querySelectorAll(`input[type="radio"][name="${escapedName}"]`);
            options = Array.from(radios).map((r) => {
                const rl = resolveLabel(r);
                return { label: rl.label || clean(r.value), value: clean(r.value) || rl.label };
            });
        }

        const strategies = [];
        if (idAttr) strategies.push({ strategy: 'css', value: `#${CSS.escape(idAttr)}` });
        if (nameAttr) {
            strategies.push({ strategy: 'css', value: `${tag}[name="${CSS.escape(nameAttr)}"]` });
        }
        if (label && label !== 'Unnamed field') {
            strategies.push({ strategy: 'label', value: label });
        }

        let currentValue = '';
        if (fieldType === 'checkbox') currentValue = el.checked ? 'true' : '';
        else currentValue = clean(el.value);

        rawFields.push({
            field_key: nameAttr || idAttr || `field_${rawFields.length}`,
            label: label.replace(/\\s*\\*\\s*$/, '').trim() || nameAttr || idAttr || 'Field',
            accessible_name: accessibleName,
            field_type: fieldType,
            tag_name: tag,
            name_attr: nameAttr,
            id_attr: idAttr,
            required: Boolean(required),
            placeholder: clean(el.getAttribute('placeholder')) || null,
            autocomplete: clean(el.getAttribute('autocomplete')) || null,
            accept: clean(el.getAttribute('accept')) || null,
            multiple: Boolean(el.multiple),
            disabled: Boolean(el.disabled),
            readonly: Boolean(el.readOnly),
            current_value: currentValue || null,
            options,
            locator_strategies: strategies,
        });
    }
    return { formFound: true, rawFields };
}"""


@dataclass
class ActiveBrowserSession:
    """In-memory handle for a single open interactive employer portal session."""

    session_id: str
    target_url: str
    portal_provider: str
    playwright: Any
    browser: Any
    context: Any
    page: Any
    expires_at: datetime
    dns_pin: dict[str, tuple[str, ...]] = field(default_factory=dict)
    temp_dirs: list[Path] = field(default_factory=list)
    popup_pages: list[Any] = field(default_factory=list)

    async def close(self) -> None:
        self.popup_pages.clear()
        for tdir in self.temp_dirs:
            try:
                for p in tdir.iterdir():
                    p.unlink(missing_ok=True)
                tdir.rmdir()
            except OSError:
                pass
        self.temp_dirs.clear()
        for target in (self.context, self.browser):
            if target is not None:
                try:
                    await target.close()
                except Exception:
                    pass
        if self.playwright is not None:
            try:
                await self.playwright.stop()
            except Exception:
                pass


class ActiveApplicationConflictError(RuntimeError):
    """Raised when attempting a second simultaneous browser application."""

    def __init__(self, active_session_id: str) -> None:
        super().__init__(
            f"Another application browser session ({active_session_id}) is already active. "
            "Finish or close it before starting a new application."
        )
        self.active_session_id = active_session_id


def _is_valid_resume_bytes(filename: str, data: bytes) -> str | None:
    ext = Path(filename).suffix.lower()
    if ext not in (".pdf", ".doc", ".docx", ".txt", ".rtf"):
        return f"Unsupported resume extension '{ext}'."
    if not data or len(data) > 10 * 1024 * 1024:
        return "Resume attachment is empty or exceeds 10 MB."
    if ext == ".pdf" and not data.startswith(b"%PDF-"):
        return "Invalid PDF signature."
    if ext == ".docx" and not data.startswith(b"PK\x03\x04"):
        return "Invalid DOCX signature."
    if ext == ".rtf" and not data.lstrip().startswith(b"{\\rtf"):
        return "Invalid RTF signature."
    if ext == ".txt":
        try:
            decoded = data.decode("utf-8")
        except UnicodeDecodeError:
            return "Invalid UTF-8 text resume encoding."
        if not decoded.strip():
            return "Text resume attachment is empty."
    return None


def _is_extension_accepted(ext: str, accept_attr: str | None) -> bool:
    """Return True when the portal file input accept attribute allows this resume extension."""
    if not accept_attr or not accept_attr.strip():
        return True
    ext_lower = ext.lower()
    mime_map = {
        ".pdf": "application/pdf",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".txt": "text/plain",
        ".rtf": "application/rtf",
    }
    expected_mime = mime_map.get(ext_lower, "")
    tokens = [t.strip().lower() for t in accept_attr.split(",") if t.strip()]
    if not tokens:
        return True
    for tok in tokens:
        if tok == "*/*" or tok == ext_lower:
            return True
        if expected_mime and tok == expected_mime:
            return True
        if expected_mime and tok.endswith("/*") and expected_mime.startswith(tok[:-1]):
            return True
    return False


def _is_target_closed_error(exc: BaseException) -> bool:
    """Return True when an exception indicates a closed Playwright page, context, or browser."""
    if type(exc).__name__ == "TargetClosedError":
        return True
    msg = str(exc).lower()
    return (
        "target page, context or browser has been closed" in msg
        or "target closed" in msg
        or "browser has been closed" in msg
    )


def _is_session_alive(sess: ActiveBrowserSession | None) -> bool:
    """Verify the underlying Playwright browser is connected and page is still open."""
    if sess is None or sess.browser is None or sess.page is None:
        return False
    try:
        is_connected = getattr(sess.browser, "is_connected", None)
        if callable(is_connected) and not is_connected():
            return False
    except Exception:
        return False
    try:
        is_closed = getattr(sess.page, "is_closed", None)
        if callable(is_closed) and is_closed():
            return False
    except Exception:
        return False
    return True


def _sanitize_url_for_log(raw_url: str) -> str:
    """Return only scheme://host for logs — never query strings, paths, tokens, or PII."""
    try:
        parsed = urlparse((raw_url or "").strip())
        scheme = (parsed.scheme or "unknown").lower()
        host = (parsed.hostname or "unknown").lower()
        return f"{scheme}://{host}"
    except Exception:
        return "invalid-url"


def _count_redirect_chain(request: Any) -> int:
    """Count HTTP redirect hops for this specific request chain safely."""
    hops = 0
    seen: set[int] = set()
    prev = getattr(request, "redirected_from", None)
    while prev is not None and id(prev) not in seen and hops <= _MAX_REDIRECT_HOPS + 5:
        seen.add(id(prev))
        hops += 1
        prev = getattr(prev, "redirected_from", None)
    return hops


async def _safe_route_call(coro: Any, action_name: str) -> None:
    """Await a Playwright route action while tolerating page-closure races cleanly."""
    try:
        await coro
    except Exception as exc:
        if _is_target_closed_error(exc):
            logger.debug("[worker.ssrf] Ignored %s on closed target.", action_name)
            return
        logger.warning("[worker.ssrf] Route %s failed (%s).", action_name, type(exc).__name__)


class WorkerSessionManager:
    """Enforces single active Playwright Chromium session lifecycle cleanly."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._active: ActiveBrowserSession | None = None

    async def _clear_active_session(self) -> None:
        """Idempotently close and clear the active browser session reference."""
        active = self._active
        self._active = None
        if active is not None:
            await active.close()

    def get_active_session_id(self) -> str | None:
        if self._active is None:
            return None
        if datetime.now(UTC) > self._active.expires_at:
            return None
        if not _is_session_alive(self._active):
            return None
        return self._active.session_id

    async def shutdown(self) -> None:
        async with self._lock:
            await self._clear_active_session()

    async def close_session(self, session_id: str) -> bool:
        async with self._lock:
            if self._active is None:
                return False
            if self._active.session_id != session_id:
                return False
            await self._clear_active_session()
            return True

    async def _validate_open_page_url(self, sess: ActiveBrowserSession) -> None:
        current = str(sess.page.url or "").strip()
        if not current or current == "about:blank":
            return
        validate_portal_url(
            current,
            resolve_dns=True,
            session_dns_pin=sess.dns_pin,
            is_navigation=True,
        )

    async def _ensure_open_session(
        self,
        *,
        session_id: str,
        target_url: str,
        portal_provider: str,
        headless: bool | None,
        navigate_if_needed: bool = True,
    ) -> ActiveBrowserSession:
        dns_pin: dict[str, tuple[str, ...]] = {}
        canonical = validate_portal_url(
            target_url,
            resolve_dns=True,
            session_dns_pin=dns_pin,
            is_navigation=True,
        )

        if self._active is not None:
            if datetime.now(UTC) > self._active.expires_at:
                logger.info(
                    "[worker.session] Expired browser session %s; closing before relaunch.",
                    self._active.session_id,
                )
                await self._clear_active_session()
            elif not _is_session_alive(self._active):
                logger.warning(
                    "[worker.session] Stale/closed browser session %s detected; "
                    "clearing before relaunch.",
                    self._active.session_id,
                )
                await self._clear_active_session()
            elif self._active.session_id != session_id:
                raise ActiveApplicationConflictError(self._active.session_id)
            else:
                try:
                    if navigate_if_needed and self._active.page.url == "about:blank":
                        await self._active.page.goto(
                            canonical,
                            wait_until="domcontentloaded",
                            timeout=worker_settings.WORKER_NAVIGATION_TIMEOUT_MS,
                        )
                    await self._validate_open_page_url(self._active)
                    return self._active
                except Exception as exc:
                    if not _is_target_closed_error(exc):
                        raise
                    logger.warning(
                        "[worker.session] Active session %s closed during reuse; relaunching.",
                        self._active.session_id,
                    )
                    await self._clear_active_session()

        from playwright.async_api import async_playwright

        use_headless = worker_settings.WORKER_HEADLESS if headless is None else headless
        pw = await async_playwright().start()
        browser = None
        context = None
        nav_block_reason: list[str] = []
        popup_pages: list[Any] = []
        try:
            browser = await pw.chromium.launch(
                headless=use_headless,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            context = await browser.new_context(accept_downloads=False)

            def _on_popup_page(new_page: Any) -> None:
                popup_pages.append(new_page)
                logger.info(
                    "[worker.popup] Tracked new tab in session %s (open_popups=%d).",
                    session_id,
                    len(popup_pages),
                )

                def _on_popup_close(*_args: Any) -> None:
                    try:
                        popup_pages.remove(new_page)
                    except ValueError:
                        pass
                    logger.debug(
                        "[worker.popup] Popup closed in session %s (open_popups=%d).",
                        session_id,
                        len(popup_pages),
                    )

                try:
                    new_page.on("close", _on_popup_close)
                except Exception:
                    pass

            try:
                context.on("page", _on_popup_page)
            except Exception:
                pass

            async def _route_guard(route: Any) -> None:
                req = route.request
                if req.resource_type in _BLOCKED_RESOURCE_TYPES:
                    logger.debug(
                        "[worker.ssrf] stage=resource_type blocked=%s target=%s",
                        req.resource_type,
                        _sanitize_url_for_log(req.url),
                    )
                    await _safe_route_call(route.abort("blockedbyclient"), "abort")
                    return
                req_url = req.url.strip()
                lower = req_url.lower()
                if lower == "about:blank" or lower.startswith(("data:", "blob:")):
                    await _safe_route_call(route.continue_(), "continue")
                    return
                is_nav = bool(req.is_navigation_request())
                try:
                    await asyncio.to_thread(
                        validate_portal_url,
                        req_url,
                        resolve_dns=True,
                        session_dns_pin=dns_pin,
                        is_navigation=is_nav,
                    )
                except WorkerURLError as exc:
                    logger.warning(
                        "[worker.ssrf] stage=precheck kind=%s target=%s reason=%s",
                        "navigation" if is_nav else "subresource",
                        _sanitize_url_for_log(req_url),
                        exc,
                    )
                    if is_nav and not nav_block_reason:
                        nav_block_reason.append(str(exc))
                    await _safe_route_call(route.abort("blockedbyclient"), "abort")
                    return

                # Fetch without auto-following redirects so 30x Location targets are SSRF-validated
                # BEFORE Chromium initiates any connection to the redirect destination.
                try:
                    resp = await route.fetch(max_redirects=0)
                except Exception as exc:
                    if _is_target_closed_error(exc):
                        logger.debug("[worker.ssrf] stage=route_fetch skipped on closed target.")
                        return
                    logger.warning(
                        "[worker.ssrf] stage=route_fetch kind=%s target=%s error=%s",
                        "navigation" if is_nav else "subresource",
                        _sanitize_url_for_log(req_url),
                        type(exc).__name__,
                    )
                    await _safe_route_call(route.abort("failed"), "abort")
                    return

                # Validate every 30x redirect hop in Python (per-request, capped at
                # _MAX_REDIRECT_HOPS) because Playwright does not re-enter context.route()
                # after route.fulfill(response=resp) returns a 3xx.
                current_url = req_url
                fetch_method = (req.method or "GET").upper()
                switched_to_get = False
                hops = 0
                final_verified_redirect: str | None = None
                while resp.status in (301, 302, 303, 307, 308):
                    hops += 1
                    if hops > _MAX_REDIRECT_HOPS:
                        msg = (
                            f"Excessive portal HTTP redirects aborted "
                            f"(hops={hops} > {_MAX_REDIRECT_HOPS})."
                        )
                        logger.warning(
                            "[worker.ssrf] stage=redirect_limit kind=%s target=%s hops=%d",
                            "navigation" if is_nav else "subresource",
                            _sanitize_url_for_log(current_url),
                            hops,
                        )
                        if is_nav and not nav_block_reason:
                            nav_block_reason.append(msg)
                        await _safe_route_call(route.abort("blockedbyclient"), "abort")
                        return

                    loc_header = None
                    for hk, hv in resp.headers.items():
                        if hk.lower() == "location":
                            loc_header = hv
                            break
                    if not loc_header:
                        break

                    next_url = urljoin(current_url, loc_header.strip())
                    try:
                        await asyncio.to_thread(
                            validate_portal_url,
                            next_url,
                            resolve_dns=True,
                            session_dns_pin=dns_pin,
                            is_navigation=is_nav,
                        )
                    except WorkerURLError as exc:
                        logger.warning(
                            "[worker.ssrf] stage=redirect_target kind=%s status=%s "
                            "target=%s reason=%s",
                            "navigation" if is_nav else "subresource",
                            resp.status,
                            _sanitize_url_for_log(next_url),
                            exc,
                        )
                        if is_nav and not nav_block_reason:
                            nav_block_reason.append(f"Blocked unsafe redirect: {exc}")
                        await _safe_route_call(route.abort("blockedbyclient"), "abort")
                        return

                    # HTTP spec: 303 always switches to GET; 301/302 after POST/PUT/DELETE
                    # switch to GET in browsers; 307/308 preserve the original method.
                    if resp.status == 303 or (
                        resp.status in (301, 302) and fetch_method in ("POST", "PUT", "DELETE")
                    ):
                        fetch_method = "GET"
                        switched_to_get = True

                    fetch_kwargs: dict[str, Any] = {
                        "url": next_url,
                        "max_redirects": 0,
                    }
                    if switched_to_get:
                        stripped_headers = {
                            k: v
                            for k, v in req.headers.items()
                            if k.lower() not in ("content-length", "content-type")
                        }
                        fetch_kwargs["method"] = "GET"
                        fetch_kwargs["headers"] = stripped_headers

                    final_verified_redirect = next_url
                    current_url = next_url
                    # Follow redirects internally so every hop is SSRF-validated before
                    # Chromium connects to the destination.
                    try:
                        resp = await route.fetch(**fetch_kwargs)
                    except Exception as exc:
                        if _is_target_closed_error(exc):
                            logger.debug(
                                "[worker.ssrf] stage=route_fetch skipped on closed target."
                            )
                            return
                        logger.warning(
                            "[worker.ssrf] stage=route_fetch kind=%s target=%s error=%s",
                            "navigation" if is_nav else "subresource",
                            _sanitize_url_for_log(current_url),
                            type(exc).__name__,
                        )
                        await _safe_route_call(route.abort("failed"), "abort")
                        return

                if is_nav and final_verified_redirect is not None:
                    # Update browser URL bar to the verified final employer origin so
                    # relative assets and form actions resolve against the employer site.
                    await _safe_route_call(
                        route.fulfill(
                            status=303 if switched_to_get else 302,
                            headers={"Location": final_verified_redirect},
                        ),
                        "fulfill",
                    )
                    return

                await _safe_route_call(route.fulfill(response=resp), "fulfill")

            await context.route("**/*", _route_guard)
            page = await context.new_page()
            page.set_default_timeout(worker_settings.WORKER_NAVIGATION_TIMEOUT_MS)
            try:
                await page.goto(
                    canonical,
                    wait_until="domcontentloaded",
                    timeout=worker_settings.WORKER_NAVIGATION_TIMEOUT_MS,
                )
            except Exception as exc:
                if nav_block_reason:
                    raise WorkerURLError(nav_block_reason[0]) from exc
                raise WorkerURLError(
                    f"Navigation blocked or failed ({type(exc).__name__})."
                ) from exc
            if nav_block_reason:
                raise WorkerURLError(nav_block_reason[0])
            validate_portal_url(
                str(page.url or canonical),
                resolve_dns=True,
                session_dns_pin=dns_pin,
                is_navigation=True,
            )
            sess = ActiveBrowserSession(
                session_id=session_id,
                target_url=canonical,
                portal_provider=portal_provider,
                playwright=pw,
                browser=browser,
                context=context,
                page=page,
                expires_at=datetime.now(UTC)
                + timedelta(minutes=max(5, worker_settings.WORKER_SESSION_TTL_MINUTES)),
                dns_pin=dns_pin,
                popup_pages=popup_pages,
            )
            self._active = sess
            return sess
        except Exception:
            for target in (context, browser):
                if target is not None:
                    try:
                        await target.close()
                    except Exception:
                        pass
            try:
                await pw.stop()
            except Exception:
                pass
            raise

    async def _detect_barrier(self, page: Any) -> tuple[bool, str | None]:
        try:
            body_text = (await page.locator("body").inner_text() or "").lower()
        except Exception:
            body_text = ""
        for marker in _CAPTCHA_MARKERS:
            if marker in body_text:
                return True, f"Anti-bot or CAPTCHA challenge detected ('{marker}')."
        try:
            captcha_cnt = await page.locator(
                "[class*='g-recaptcha'], [class*='h-captcha'], [class*='cf-turnstile'], "
                "iframe[src*='recaptcha'], iframe[src*='hcaptcha']"
            ).count()
            if captcha_cnt > 0:
                return True, "Interactive CAPTCHA widget detected on portal page."
        except Exception:
            pass
        for marker in _AUTH_MARKERS:
            if marker in body_text:
                return True, f"Employer portal authentication required ('{marker}')."
        return False, None

    async def inspect(self, req: WorkerInspectRequest) -> WorkerInspectResponse:
        async with self._lock:
            try:
                sess = await self._ensure_open_session(
                    session_id=req.session_id,
                    target_url=req.target_url,
                    portal_provider=req.portal_provider,
                    headless=req.headless,
                )
            except WorkerURLError as exc:
                raise ValueError(str(exc)) from exc

            try:
                page = sess.page
                title = await page.title()
                blocked, reason = await self._detect_barrier(page)
                if blocked:
                    return WorkerInspectResponse(
                        session_id=req.session_id,
                        portal_provider=req.portal_provider,
                        final_url=page.url,
                        page_title=title,
                        form_detected=False,
                        blocked_by_barrier=True,
                        barrier_reason=reason,
                        session_kept_open=req.open_interactive,
                        message=reason or "Portal requires manual user intervention.",
                    )

                dom_res = await page.evaluate(_DOM_DETECT_SCRIPT, req.portal_provider)
                raw_fields = dom_res.get("rawFields") or []
                fields = [
                    WorkerFieldSchema.model_validate(item)
                    for item in raw_fields[: worker_settings.WORKER_MAX_INSPECTION_FIELDS]
                ]
                form_found = bool(dom_res.get("formFound"))
                msg = (
                    f"Inspected {len(fields)} form controls cleanly."
                    if form_found
                    else "No application <form> detected on this page."
                )
                return WorkerInspectResponse(
                    session_id=req.session_id,
                    portal_provider=req.portal_provider,
                    final_url=page.url,
                    page_title=title,
                    form_detected=form_found,
                    detected_fields=fields,
                    session_kept_open=req.open_interactive,
                    message=msg,
                )
            except Exception as exc:
                if _is_target_closed_error(exc):
                    logger.warning(
                        "[worker.session] Target closed during inspect for session %s; "
                        "clearing stale reference.",
                        req.session_id,
                    )
                    await self._clear_active_session()
                raise
            finally:
                if not req.open_interactive and self._active is not None:
                    await self._clear_active_session()

    async def fill(self, req: WorkerFillRequest) -> WorkerFillResponse:
        async with self._lock:
            sess = await self._ensure_open_session(
                session_id=req.session_id,
                target_url=req.target_url,
                portal_provider=req.portal_provider,
                headless=req.headless,
            )
            page = sess.page
            try:
                title = await page.title()
                blocked, reason = await self._detect_barrier(page)
                if blocked:
                    return WorkerFillResponse(
                        session_id=req.session_id,
                        final_url=page.url,
                        page_title=title,
                        form_detected=False,
                        blocked_by_barrier=True,
                        barrier_reason=reason,
                        session_kept_open=req.keep_browser_open,
                        message=reason or "Blocked by portal security gate.",
                    )

                results: list[WorkerFieldOutcome] = []
                filled_count = 0
                verified_count = 0
                skipped_count = 0
                failed_count = 0

                for item in req.fields:
                    ftype = (item.field_type or "text").strip().lower()
                    if ftype == "file":
                        continue
                    if ftype in (
                        "password",
                        "hidden",
                        "submit",
                        "button",
                        "reset",
                        "image",
                        "range",
                        "color",
                        "unsupported",
                    ):
                        skipped_count += 1
                        results.append(
                            WorkerFieldOutcome(
                                field_key=item.field_key,
                                label=item.label,
                                field_type=ftype,
                                mapping_source=item.candidate_source,
                                status="skipped_unsupported",
                                reason=f"Unsupported or sensitive field type '{ftype}'.",
                            )
                        )
                        continue
                    if item.value is None or (
                        isinstance(item.value, str) and not item.value.strip()
                    ):
                        skipped_count += 1
                        results.append(
                            WorkerFieldOutcome(
                                field_key=item.field_key,
                                label=item.label,
                                field_type=item.field_type,
                                mapping_source=item.candidate_source,
                                status="skipped_missing_value",
                                reason="No verified value supplied.",
                            )
                        )
                        continue

                    loc = await self._resolve_locator(page, item.locator_strategies, item.label)
                    if loc is None:
                        failed_count += 1
                        results.append(
                            WorkerFieldOutcome(
                                field_key=item.field_key,
                                label=item.label,
                                field_type=item.field_type,
                                mapping_source=item.candidate_source,
                                status="failed",
                                reason="Target control not found on portal page.",
                            )
                        )
                        continue

                    try:
                        if await loc.is_disabled():
                            skipped_count += 1
                            results.append(
                                WorkerFieldOutcome(
                                    field_key=item.field_key,
                                    label=item.label,
                                    field_type=item.field_type,
                                    mapping_source=item.candidate_source,
                                    status="skipped_unsupported",
                                    reason="Field is disabled.",
                                )
                            )
                            continue
                        if (await loc.get_attribute("readonly")) is not None:
                            skipped_count += 1
                            results.append(
                                WorkerFieldOutcome(
                                    field_key=item.field_key,
                                    label=item.label,
                                    field_type=item.field_type,
                                    mapping_source=item.candidate_source,
                                    status="skipped_unsupported",
                                    reason="Field is read-only.",
                                )
                            )
                            continue

                        val_str = str(item.value)
                        field_verified = False
                        if item.field_type == "select":
                            try:
                                await loc.select_option(label=val_str)
                            except Exception:
                                await loc.select_option(value=val_str)
                            verified_count += 1
                            filled_count += 1
                            field_verified = True
                        elif item.field_type == "checkbox":
                            checked = val_str.lower() in ("true", "1", "yes", "on")
                            if checked:
                                await loc.check()
                            else:
                                await loc.uncheck()
                            verified_count += 1
                            filled_count += 1
                            field_verified = True
                        elif item.field_type == "radio":
                            safe_name = item.field_key.replace("\\", "\\\\").replace("'", "\\'")
                            safe_val = val_str.replace("\\", "\\\\").replace("'", "\\'")
                            radio_loc = page.locator(
                                f"input[type='radio'][name='{safe_name}'][value='{safe_val}']"
                            ).first
                            if await radio_loc.count() > 0:
                                await radio_loc.check()
                            else:
                                await loc.check()
                            verified_count += 1
                            filled_count += 1
                            field_verified = True
                        else:
                            if not item.overwrite_existing:
                                existing = (await loc.input_value() or "").strip()
                                if existing:
                                    skipped_count += 1
                                    results.append(
                                        WorkerFieldOutcome(
                                            field_key=item.field_key,
                                            label=item.label,
                                            field_type=item.field_type,
                                            mapping_source=item.candidate_source,
                                            status="skipped_existing_value",
                                            reason="Existing value preserved.",
                                        )
                                    )
                                    continue
                            await loc.fill(val_str)
                            actual = (await loc.input_value() or "").strip()
                            filled_count += 1
                            if actual == val_str.strip():
                                verified_count += 1
                                field_verified = True

                        results.append(
                            WorkerFieldOutcome(
                                field_key=item.field_key,
                                label=item.label,
                                field_type=item.field_type,
                                mapping_source=item.candidate_source,
                                status="verified" if field_verified else "filled",
                                verified=field_verified,
                            )
                        )
                    except Exception as exc:
                        failed_count += 1
                        results.append(
                            WorkerFieldOutcome(
                                field_key=item.field_key,
                                label=item.label,
                                field_type=item.field_type,
                                mapping_source=item.candidate_source,
                                status="failed",
                                reason=f"Interaction error ({type(exc).__name__}).",
                            )
                        )

                resume_status, resume_reason = await self._attach_resume(sess, page, req.resume)

                return WorkerFillResponse(
                    session_id=req.session_id,
                    final_url=page.url,
                    page_title=title,
                    form_detected=True,
                    filled_count=filled_count,
                    verified_count=verified_count,
                    skipped_count=skipped_count,
                    failed_count=failed_count,
                    resume_status=resume_status,
                    resume_reason=resume_reason,
                    field_results=results,
                    session_kept_open=req.keep_browser_open,
                    message=(
                        "Form fields populated on employer portal without submitting. "
                        "Review the portal page and explicitly click Submit when ready."
                    ),
                )
            finally:
                if not req.keep_browser_open and self._active is not None:
                    await self._active.close()
                    self._active = None

    async def _resolve_locator(
        self,
        page: Any,
        strategies: list[dict[str, Any]],
        label: str,
    ) -> Any | None:
        # Prefer stable CSS/ID selectors over fuzzy label matching to prevent cross-field fills.
        css_strats = [s for s in strategies if s.get("strategy") != "label"]
        label_strats = [s for s in strategies if s.get("strategy") == "label"]
        for strat in css_strats:
            val = str(strat.get("value") or "")
            if not val:
                continue
            try:
                loc = page.locator(val).first
                if await loc.count() > 0:
                    return loc
            except Exception:
                continue
        for strat in label_strats:
            val = str(strat.get("value") or "")
            if not val:
                continue
            try:
                loc = page.get_by_label(val, exact=True).first
                if await loc.count() > 0:
                    return loc
            except Exception:
                continue
        if label:
            try:
                loc = page.get_by_label(label, exact=True).first
                if await loc.count() > 0:
                    return loc
            except Exception:
                pass
        return None

    async def _find_resume_file_input(
        self,
        page: Any,
        resume: WorkerResumeAttachment,
    ) -> Any | None:
        """Locate the employer portal's Resume/CV file input without targeting Cover Letter."""
        if resume.locator_strategies:
            resolved = await self._resolve_locator(page, resume.locator_strategies, "Resume")
            if resolved is not None:
                return resolved
        for selector in (
            "input[type='file']#resume",
            "input[type='file'][name*='resume' i]",
            "input[type='file'][id*='resume' i]",
            "input[type='file'][name*='cv' i]",
            "input[type='file'][id*='cv' i]",
        ):
            try:
                loc = page.locator(selector).first
                if await loc.count() > 0:
                    return loc
            except Exception:
                continue
        all_files = page.locator("input[type='file']")
        count = await all_files.count()
        for idx in range(count):
            cand = all_files.nth(idx)
            try:
                meta = await cand.evaluate(
                    "el => `${el.id || ''} ${el.name || ''} "
                    "${el.getAttribute('aria-label') || ''}`.toLowerCase()"
                )
            except Exception:
                meta = ""
            if "cover" not in (meta or ""):
                return cand
        return None

    async def _attach_resume(
        self,
        sess: ActiveBrowserSession,
        page: Any,
        resume: WorkerResumeAttachment | None,
    ) -> tuple[str, str | None]:
        file_loc = page.locator("input[type='file']")
        if await file_loc.count() == 0:
            return "not_applicable", "No file upload input detected on portal."

        if resume is None:
            return (
                "skipped_missing",
                "No resume attachment provided. Attach your resume manually on the portal.",
            )

        try:
            raw_bytes = base64.b64decode(resume.content_base64.encode("ascii"), validate=True)
        except Exception:
            return (
                "failed",
                "Invalid base64 resume payload. Attach your resume manually on the portal.",
            )

        sig_err = _is_valid_resume_bytes(resume.filename, raw_bytes)
        if sig_err:
            return "skipped_unsupported", f"{sig_err} Attach a supported file manually."

        target_loc = await self._find_resume_file_input(page, resume)
        if target_loc is None:
            return (
                "failed",
                "Could not locate a Resume/CV file input (skipped ambiguous or cover-letter "
                "upload). Please attach your resume manually on the portal.",
            )

        ext = Path(resume.filename).suffix.lower()
        try:
            accept_attr = await target_loc.get_attribute("accept")
        except Exception:
            accept_attr = None
        if not _is_extension_accepted(ext, accept_attr):
            return (
                "skipped_unsupported",
                f"Portal resume input does not accept '{ext}' (accepted: {accept_attr}). "
                "Please attach a supported resume manually.",
            )

        tmp_dir = Path(tempfile.mkdtemp(prefix="careerlens_resume_"))
        safe_name = Path(resume.filename).name
        tmp_path = tmp_dir / safe_name
        try:
            tmp_path.write_bytes(raw_bytes)
            await target_loc.set_input_files(str(tmp_path))

            # Strictly verify attachment using BOTH:
            # 1. DOM FileList contains the intended filename (input.files.length > 0).
            # 2. An independent visible DOM confirmation shows the uploaded filename,
            #    attachment chip, or remove control (never using input_value() as a substitute).
            attached_name = ""
            try:
                attached_name = str(
                    await target_loc.evaluate(
                        "el => (el.files && el.files.length > 0 && el.files[0].name) || ''"
                    )
                    or ""
                )
            except Exception:
                attached_name = ""

            has_matching_file = bool(attached_name) and (
                attached_name.strip().lower() == safe_name.lower()
            )
            if not has_matching_file:
                return (
                    "failed",
                    f"Resume upload could not be verified on file input for {safe_name}. "
                    "Please attach your resume manually on the employer portal.",
                )

            has_visible_confirmation = False
            try:
                has_visible_confirmation = bool(
                    await page.evaluate(
                        """(expectedName) => {
                            const needle = String(expectedName || '').toLowerCase();
                            const isVisible = (el) => {
                                if (!el || el.nodeType !== 1) return false;
                                const style = window.getComputedStyle(el);
                                if (style.display === 'none' || style.visibility === 'hidden') {
                                    return false;
                                }
                                const rect = el.getBoundingClientRect();
                                return rect.width > 0 && rect.height > 0;
                            };
                            if (needle) {
                                const candidates = document.querySelectorAll(
                                    'p, span, div, li, a, strong, em, small, output, label'
                                );
                                for (const el of candidates) {
                                    if (!isVisible(el)) continue;
                                    if (el.children.length > 3) continue;
                                    const txt = (el.textContent || '').trim().toLowerCase();
                                    if (txt && txt.includes(needle)) {
                                        return true;
                                    }
                                }
                            }
                            const removeSelectors = [
                                'button[aria-label*="remove" i]',
                                'button[aria-label*="delete" i]',
                                '[data-testid*="resume" i] button',
                                '[data-testid*="attachment" i]',
                                '.file-upload__filename',
                                '.resume-upload__filename',
                            ];
                            for (const sel of removeSelectors) {
                                for (const el of document.querySelectorAll(sel)) {
                                    if (isVisible(el)) return true;
                                }
                            }
                            return false;
                        }""",
                        safe_name,
                    )
                )
            except Exception:
                has_visible_confirmation = False

            if has_matching_file and has_visible_confirmation:
                return "attached_verified", f"Attached and verified {safe_name}."

            return (
                "failed",
                f"Resume file selected but no visible portal confirmation was detected "
                f"for {safe_name}. Please verify or attach your resume manually.",
            )
        except Exception as exc:
            return (
                "failed",
                f"Resume upload error ({type(exc).__name__}). "
                "Please attach your resume manually on the employer portal.",
            )
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
                tmp_dir.rmdir()
            except OSError:
                sess.temp_dirs.append(tmp_dir)

    async def verify_portal_submission(
        self,
        req: WorkerVerifyPortalRequest,
    ) -> WorkerVerifyPortalResponse:
        """
        Inspect live open portal after the user clicks Submit on the employer page.
        Never clicks Submit; reports evidence truthfully.
        """
        async with self._lock:
            sess = self._active
            if sess is None or sess.session_id != req.session_id:
                return WorkerVerifyPortalResponse(
                    session_id=req.session_id,
                    verification_status="submission_unknown",
                    submitted_verified=False,
                    errors=["No active open browser session found for verification."],
                    message="Browser session is no longer open; submission could not be verified.",
                )

            page = sess.page
            try:
                if req.wait_seconds > 0:
                    try:
                        await page.wait_for_load_state(
                            "networkidle", timeout=int(req.wait_seconds * 1000)
                        )
                    except Exception:
                        pass

                title = await page.title()
                current_url = str(page.url or "")
                validate_portal_url(
                    current_url,
                    resolve_dns=True,
                    session_dns_pin=sess.dns_pin,
                    is_navigation=True,
                )
                blocked, reason = await self._detect_barrier(page)
                if blocked:
                    return WorkerVerifyPortalResponse(
                        session_id=req.session_id,
                        verification_status="manual_intervention_required",
                        submitted_verified=False,
                        current_url=current_url,
                        page_title=title,
                        manual_intervention_reason=reason,
                        message=reason or "Verification blocked by portal barrier.",
                    )

                body_text = await page.locator("body").inner_text() or ""
                lower_body = body_text.lower()
                evidence: list[str] = []

                conf_match = _CONFIRM_REF_RE.search(body_text)
                conf_ref = conf_match.group(1) if conf_match else None

                if "/confirmation" in current_url.lower() or "/thanks" in current_url.lower():
                    evidence.append(f"Confirmation URL observed: {current_url}")
                for sel in (
                    "#application_confirmation",
                    ".confirmation",
                    "[data-qa='confirmation']",
                ):
                    try:
                        if await page.locator(sel).count() > 0:
                            evidence.append(f"Confirmation DOM element matched: {sel}")
                            break
                    except Exception:
                        pass
                for marker in _CONFIRMATION_MARKERS:
                    if marker in lower_body:
                        evidence.append(f"Confirmation phrase observed: '{marker}'")
                        break

                if evidence:
                    await sess.close()
                    self._active = None
                    return WorkerVerifyPortalResponse(
                        session_id=req.session_id,
                        verification_status="submitted_verified",
                        submitted_verified=True,
                        current_url=current_url,
                        page_title=title,
                        confirmation_reference=conf_ref,
                        evidence=evidence,
                        message="Employer submission confirmation verified from live portal.",
                        session_closed=True,
                    )

                val_errors = [m for m in _VALIDATION_MARKERS if m in lower_body]
                if val_errors:
                    return WorkerVerifyPortalResponse(
                        session_id=req.session_id,
                        verification_status="submission_failed",
                        submitted_verified=False,
                        current_url=current_url,
                        page_title=title,
                        errors=val_errors,
                        message="Portal displays validation errors preventing submission.",
                    )

                # Form still visible cleanly -> user hasn't pressed Submit yet
                return WorkerVerifyPortalResponse(
                    session_id=req.session_id,
                    verification_status="verification_pending",
                    submitted_verified=False,
                    current_url=current_url,
                    page_title=title,
                    message=(
                        "Submission confirmation is not yet visible on the portal. "
                        "Ensure you clicked the employer Submit button, then verify again."
                    ),
                )
            except WorkerURLError:
                raise
            except Exception as exc:
                return WorkerVerifyPortalResponse(
                    session_id=req.session_id,
                    verification_status="submission_unknown",
                    submitted_verified=False,
                    errors=[f"Portal inspection error ({type(exc).__name__})."],
                    message="Unable to read portal confirmation state safely.",
                )


worker_session_manager = WorkerSessionManager()
