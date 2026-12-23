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
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")


class WorkerURLError(ValueError):
    """Raised when a destination URL fails scheme, hostname, or SSRF checks."""


def require_worker_auth(
    auth: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """Enforce constant-time Bearer secret verification between backend and worker."""
    expected = worker_settings.effective_secret
    if not expected:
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
    """Return True if IP is loopback, private, link-local, metadata, CGNAT, or non-global."""
    try:
        ip = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        return True

    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip in _NAT64_WELL_KNOWN:
            # RFC 6052 well-known NAT64 prefix: validate the embedded IPv4 against all SSRF rules.
            ip = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)

    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global
    ):
        return True

    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT:
        return True

    return False


_PROHIBITED_HOSTNAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "instance-data",
    }
)

_PROHIBITED_SUFFIXES = (
    ".local",
    ".localhost",
    ".localdomain",
    ".internal",
    ".home",
    ".arpa",
)


def _is_loopback_test_host(hostname: str) -> bool:
    return hostname in ("127.0.0.1", "localhost", "::1")


def resolve_and_validate_host(hostname: str, port: int) -> tuple[str, ...]:
    """Resolve hostname via DNS and fail closed if lookup fails or returns any prohibited IP."""
    try:
        infos = socket.getaddrinfo(hostname, port, proto=socket.IPPROTO_TCP)
    except OSError as exc:
        raise WorkerURLError(f"DNS lookup failed for '{hostname}': {exc}") from exc
    if not infos:
        raise WorkerURLError(f"No DNS records found for '{hostname}'.")

    ips: list[str] = []
    for info in infos:
        raw_ip = str(info[4][0])
        if is_prohibited_ip(raw_ip):
            raise WorkerURLError(
                f"Destination host '{hostname}' resolved to prohibited internal IP."
            )
        if raw_ip not in ips:
            ips.append(raw_ip)
    return tuple(sorted(ips))


def validate_portal_url(
    url: str,
    *,
    require_ats_allowlist: bool = False,
    resolve_dns: bool = True,
    session_dns_pin: dict[str, tuple[str, ...]] | None = None,
    is_navigation: bool = True,
) -> str:
    """
    Validate an employer application portal URL prior to Chromium navigation or request.
    Rejects local/private/metadata network targets unless WORKER_ALLOW_LOCAL_TEST_URLS=True.
    Protects against DNS rebinding when session_dns_pin is provided.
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

    hostname = (parsed.hostname or "").rstrip(".").lower().strip()
    if not hostname:
        raise WorkerURLError("Target URL must specify a hostname.")

    allow_local = bool(worker_settings.WORKER_ALLOW_LOCAL_TEST_URLS)
    if allow_local and _is_loopback_test_host(hostname):
        if scheme not in ("http", "https"):
            raise WorkerURLError("Local test portal URL must use http or https.")
        return cleaned

    if scheme != "https":
        raise WorkerURLError("External employer portal URL must use HTTPS.")

    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise WorkerURLError("Direct IP address hostnames are prohibited.")

    if hostname in _PROHIBITED_HOSTNAMES or hostname.endswith(_PROHIBITED_SUFFIXES):
        raise WorkerURLError(f"Prohibited local or internal hostname '{hostname}'.")

    if require_ats_allowlist:
        allowed = [
            d.lower().strip() for d in worker_settings.WORKER_ALLOWED_ATS_DOMAINS if d.strip()
        ]
        if not any(hostname == d or hostname.endswith(f".{d}") for d in allowed):
            raise WorkerURLError(f"Hostname '{hostname}' is not in the permitted ATS allowlist.")

    if resolve_dns:
        port = parsed.port or 443
        resolved_ips = resolve_and_validate_host(hostname, port)
        if session_dns_pin is not None:
            pinned = session_dns_pin.get(hostname)
            if pinned is None:
                session_dns_pin[hostname] = resolved_ips
            elif is_navigation and not (set(resolved_ips) & set(pinned)):
                raise WorkerURLError(
                    f"DNS rebinding detected for '{hostname}': resolved IPs changed mid-session."
                )

    return cleaned
