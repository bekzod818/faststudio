"""Rate limits for writes and exports (ADR-0031 §3; threat model T2, T15).

`Admin(write_rate_limiter=, export_rate_limiter=)` are off by default. When
set, `write_limit` and `export_limit` are route dependencies, never path
matching, placed right after `current_user` and before the permissions are
resolved: one hit per authenticated request (the CSRF middleware has already
run), before any of the route's own database work. A route test checks that
every unsafe model route carries `write_limit`.
"""

from __future__ import annotations

import ipaddress
import logging

from fastapi import Request

from faststudio.api.auth import CurrentUser, get_context
from faststudio.api.errors import ApiError
from faststudio.security.rate_limit import RateLimiter

logger = logging.getLogger("faststudio.api")

#: The shared bucket of requests without a client address.
UNKNOWN_CLIENT = "unknown"
#: One IPv6 host usually holds a whole /64.
_IPV6_PREFIX = 64


def normalize_client(host: str | None) -> str:
    """Return the limiter's client part for `host` (`request.client.host`).

    An IPv4-mapped IPv6 address is unwrapped to IPv4 and a zone id is
    dropped; IPv4 is keyed as its /32 and IPv6 as its /64. A value that is
    not an IP address is used as it is, and no client at all is `unknown`.
    """
    if host is None:
        return UNKNOWN_CLIENT
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address):
        mapped = address.ipv4_mapped
        if mapped is None:
            # `int()` drops the zone id; strict=False keeps the /64 the host is in.
            return str(ipaddress.IPv6Network((int(address), _IPV6_PREFIX), strict=False))
        address = mapped
    return str(ipaddress.IPv4Network(address))


def limit_client(request: Request) -> str:
    """Return the normalized client of `request` (`unknown` without `request.client`)."""
    return normalize_client(request.client.host if request.client else None)


async def _count(request: Request, limiter: RateLimiter | None, kind: str) -> None:
    """One hit on `<kind>:<client>`; 429 with `Retry-After` once the budget is spent.

    A limiter whose backend is down raises `RateLimiterUnavailable`, which
    the error handlers answer with 503: the check fails closed.
    """
    if limiter is None:
        return
    client = limit_client(request)
    decision = await limiter.hit(f"{kind}:{client}")
    if not decision.allowed:
        logger.warning("%s rate limit reached for client %s", kind.capitalize(), client)
        raise ApiError(429, "rate_limited", headers={"Retry-After": str(decision.retry_after)})


async def write_limit(request: Request, user: CurrentUser) -> None:
    """Count a write (create, update, delete, actions, upload, set password)."""
    del user  # declared so that authentication always runs first
    await _count(request, get_context(request).write_rate_limiter, "write")


async def export_limit(request: Request, user: CurrentUser) -> None:
    """Count an export."""
    del user  # declared so that authentication always runs first
    await _count(request, get_context(request).export_rate_limiter, "export")
