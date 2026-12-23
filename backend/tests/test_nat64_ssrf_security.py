"""
RFC 6052 NAT64 (64:ff9b::/96) SSRF Security Tests.

Verifies parity between browser_worker.app.security and backend url_validator:
- Allows NAT64 addresses embedding genuinely public IPv4s (e.g. 99.86.182.102).
- Blocks NAT64 addresses embedding loopback, private, link-local/metadata, CGNAT,
  multicast, unspecified, or reserved IPv4 addresses.
- Preserves checks for ordinary IPv4 and IPv6 addresses.
- Fails closed on mixed DNS answers containing public + prohibited addresses.
- Preserves DNS rebinding detection.
"""

from __future__ import annotations

import socket
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

from app.services.autofill.url_validator import (
    is_prohibited_ip as backend_is_prohibited_ip,
)
from app.services.autofill.url_validator import (
    validate_external_application_url,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


def _import_worker_security():
    from browser_worker.app.security import (
        WorkerURLError,
        is_prohibited_ip,
        resolve_and_validate_host,
        validate_portal_url,
    )

    return WorkerURLError, is_prohibited_ip, resolve_and_validate_host, validate_portal_url


def test_nat64_public_ipv4_allowed_in_worker_and_backend() -> None:
    _, worker_is_prohibited, _, _ = _import_worker_security()
    # 64:ff9b::6356:b666 embeds 99.86.182.102 (public CloudFront IP for Greenhouse)
    for addr in ("64:ff9b::6356:b666", "64:ff9b::99.86.182.102", "99.86.182.102"):
        assert worker_is_prohibited(addr) is False, addr
        assert backend_is_prohibited_ip(addr) is False, addr


@pytest.mark.parametrize(
    "addr",
    [
        # NAT64 embedding prohibited IPv4s
        "64:ff9b::7f00:1",  # 127.0.0.1 loopback
        "64:ff9b::127.0.0.1",
        "64:ff9b::0a00:1",  # 10.0.0.1 private
        "64:ff9b::c0a8:101",  # 192.168.1.1 private
        "64:ff9b::a9fe:a9fe",  # 169.254.169.254 metadata
        "64:ff9b::6440:1",  # 100.64.0.1 CGNAT
        "64:ff9b::0:0",  # 0.0.0.0 unspecified
        "64:ff9b::e000:1",  # 224.0.0.1 multicast
        "64:ff9b::f000:1",  # 240.0.0.1 reserved
        # Ordinary prohibited IPv4 & IPv6
        "127.0.0.1",
        "10.0.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.1",
        "::1",
        "fe80::1",
        "fc00::1",
        "fd00::1",
        "2001:db8::1",  # documentation reserved IPv6 (not NAT64)
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_prohibited_nat64_and_ordinary_ips_blocked(addr: str) -> None:
    _, worker_is_prohibited, _, _ = _import_worker_security()
    assert worker_is_prohibited(addr) is True, addr
    assert backend_is_prohibited_ip(addr) is True, addr


def test_nat64_mixed_dns_fails_closed_and_rebinding_detected() -> None:
    worker_url_err, _, resolve_host, validate_portal_url = _import_worker_security()

    # 1. Valid NAT64 + public IPv4 passes both worker and backend DNS checks.
    good_dns = [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("64:ff9b::6356:b666", 443, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("99.86.182.102", 443)),
    ]
    with patch("socket.getaddrinfo", return_value=good_dns):
        ips = resolve_host("job-boards.greenhouse.io", 443)
        assert "64:ff9b::6356:b666" in ips
        assert "99.86.182.102" in ips
        canonical, backend_ips = validate_external_application_url(
            "https://job-boards.greenhouse.io/capco/jobs/8401483",
            resolve_dns=True,
        )
        assert canonical == "https://job-boards.greenhouse.io/capco/jobs/8401483"
        assert "99.86.182.102" in backend_ips

    # 2. Mixed public + NAT64-loopback DNS MUST fail closed.
    mixed_dns = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("99.86.182.102", 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("64:ff9b::7f00:1", 443, 0, 0)),
    ]
    with patch("socket.getaddrinfo", return_value=mixed_dns):
        with pytest.raises(worker_url_err):
            resolve_host("job-boards.greenhouse.io", 443)
        with pytest.raises(Exception, match="prohibited"):
            validate_external_application_url(
                "https://job-boards.greenhouse.io/capco/jobs/8401483",
                resolve_dns=True,
            )

    # 3. DNS rebinding mid-session MUST still be rejected.
    pin: dict[str, tuple[str, ...]] = {}
    with patch("socket.getaddrinfo", return_value=good_dns):
        validate_portal_url(
            "https://job-boards.greenhouse.io/capco/jobs/8401483",
            resolve_dns=True,
            session_dns_pin=pin,
            is_navigation=True,
        )
    rebound_dns = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
    ]
    with patch("socket.getaddrinfo", return_value=rebound_dns):
        with pytest.raises(worker_url_err, match="rebinding"):
            validate_portal_url(
                "https://job-boards.greenhouse.io/capco/jobs/8401483",
                resolve_dns=True,
                session_dns_pin=pin,
                is_navigation=True,
            )
