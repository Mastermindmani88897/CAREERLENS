"""Security helpers for worker-backend authentication and SSRF URL enforcement."""

from __future__ import annotations

import hmac
import ipaddress
import socket
from typing import Annotated
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import worker_settings

_bearer = HTTPBearer(auto_error=False)
_CGNAT = ipaddress.ip_network("100.64.0.0/10")


class WorkerURLError(ValueError):
    """Raised when a destination URL fails scheme, hostname, or SSRF checks."""


def require_worker_auth(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """Enforce constant-time Bearer secret verification between backend and worker."""
    expected = worker_settings.effective_secret
    if not expected:
        if worker_settings.ENVIRONMENT.lower() == "test":
            return
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Browser worker authentication secret is not configured.",
        )

    if auth is None or auth.scheme.lower() != "bearer" or not auth.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid worker Bearer authorization.",
        )

    if not hmac.compare_digest(auth.credentials.strip(), expected):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Invalid browser worker credentials.",
        )


def is_prohibited_ip(ip_str: str) -> bool:
    """Return True if IP falls within loopback, private, link-local, metadata, or CGNAT space."""
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    ):
        return True

    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT:
        return True

    return False


def validate_portal_url(
    url: str,
    *,
    require_ats_allowlist: bool = False,
    resolve_dns: bool = True,
) -> str:
    """
    Validate an employer application portal URL prior to Chromium navigation.
    Rejects local/private/metadata network targets unless WORKER_ALLOW_LOCAL_TEST_URLS=True.
    """
    if not url or not isinstance(url, str):
        raise WorkerURLError("Target URL cannot be empty.")

    cleaned = url.strip()
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise WorkerURLError("Target URL contains prohibited control characters.")

    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if parsed.username or parsed.password:
        raise WorkerURLError("URLs containing embedded credentials are prohibited.")

    hostname = (parsed.hostname or "").lower().strip()
    if not hostname:
        raise WorkerURLError("Target URL must specify a hostname.")

    allow_local = bool(worker_settings.WORKER_ALLOW_LOCAL_TEST_URLS)
    if allow_local and hostname in ("127.0.0.1", "localhost"):
        if scheme not in ("http", "https"):
            raise WorkerURLError("Local test portal URL must use http or https.")
        return cleaned

    if scheme != "https":
        raise WorkerURLError("External employer portal URL must use HTTPS.")

    try:
        ipaddress.ip_address(hostname)
        raise WorkerURLError("Direct IP address hostnames are prohibited.")
    except ValueError:
        pass

    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith(".local"):
        raise WorkerURLError(f"Prohibited local hostname '{hostname}'.")

    if require_ats_allowlist:
        allowed = [
            d.lower().strip() for d in worker_settings.WORKER_ALLOWED_ATS_DOMAINS if d.strip()
        ]
        if not any(hostname == d or hostname.endswith(f".{d}") for d in allowed):
            raise WorkerURLError(f"Hostname '{hostname}' is not in the permitted ATS allowlist.")

    if resolve_dns:
        port = parsed.port or 443
        try:
            infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
        except OSError as exc:
            raise WorkerURLError(f"DNS lookup failed for '{hostname}': {exc}") from exc
        if not infos:
            raise WorkerURLError(f"No DNS records found for '{hostname}'.")
        for info in infos:
            ip_val = str(info[4][0])
            if is_prohibited_ip(ip_val):
                raise WorkerURLError(
                    f"Destination host '{hostname}' resolved to prohibited internal IP."
                )

    return cleaned
