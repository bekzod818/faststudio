"""Security headers for every admin response (threat model T6), and the request locale.

The locale is negotiated here, once per request (ADR-0025 §2, threat model T13a).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from faststudio._i18n import LOCALE_KEY
from faststudio._i18n.negotiate import negotiate
from faststudio.api._paths import API_PREFIX, _is_public_static

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; "
    "form-action 'self'; frame-ancestors 'none'"
)
STATIC_HEADERS = {
    "Content-Security-Policy": CONTENT_SECURITY_POLICY,
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
}
#: Stored files (ADR-0023 §9): no script, no plugin, no form, never framed.
DOWNLOAD_CSP = (
    "sandbox; default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
DOWNLOAD_CACHE = "private, no-store"
HSTS = "max-age=63072000"
IMMUTABLE = "public, max-age=31536000, immutable"
# Full, partial and revalidated asset responses keep the immutable policy (RFC 9111 4.3.4).
_CACHEABLE_STATUSES = frozenset({200, 206, 304})
_DOWNLOAD_KEY = "faststudio.download"
_BRANDING_KEY = "faststudio.branding"
_LOCALE_FREE_KEY = "faststudio.locale_independent"
#: The export route, relative to the admin root, by exact segments (ADR-0025 §6).
_EXPORT_PATH = re.compile(rf"{re.escape(API_PREFIX)}/models/[^/]+/export")


class _Mark:
    """Put in the scope by the middleware; only the route it belongs to marks it."""

    __slots__ = ("marked",)

    def __init__(self) -> None:
        self.marked = False


def _mark(scope: Scope, key: str) -> None:
    marker = scope.get(key)
    if isinstance(marker, _Mark):
        marker.marked = True


def mark_download(scope: Scope) -> None:
    """Give this response the download CSP (ADR-0023 §9).

    The policy comes from the middleware, never from the response, so no route
    can weaken it; outside the middleware (no marker) this does nothing.
    """
    _mark(scope, _DOWNLOAD_KEY)


def mark_branding(scope: Scope) -> None:
    """Serve this response as a branding file (ADR-0026 §3).

    The middleware then sets the download CSP and, for 200, 206 and 304, the
    immutable cache policy of `/assets`; the route never sets them itself.
    Only a hit is marked, so a 404 stays `no-store`. Outside the middleware
    this does nothing.
    """
    _mark(scope, _BRANDING_KEY)


def mark_locale_independent(scope: Scope) -> None:
    """Leave `Vary: Accept-Language` and `Content-Language` off this response (ADR-0025 §2).

    For bodies that never depend on the request locale. Downloads, assets and
    the export route (matched by path) are covered already. Outside the
    middleware this does nothing.
    """
    _mark(scope, _LOCALE_FREE_KEY)


def _add_vary(headers: MutableHeaders) -> None:
    """Append `Accept-Language` to `Vary`, keeping every existing value."""
    tokens = {
        token.strip().lower() for value in headers.getlist("vary") for token in value.split(",")
    }
    if not tokens & {"accept-language", "*"}:
        headers.append("Vary", "Accept-Language")


class SecurityHeadersMiddleware:
    """Pure ASGI wrapper around the admin app.

    It sits *outside* the admin app so it also covers responses produced by
    Starlette's own error middleware (500s) and the trailing-slash redirect.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        locales: Sequence[str] = ("en",),
        default_locale: str | None = None,
    ) -> None:
        """Wrap `app`; `locales` are the admin's validated locales (`Settings`)."""
        self.app = app
        self.locales = tuple(locales)
        self.default_locale = default_locale or self.locales[0]

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Add headers to the response start message."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        relative = _relative(scope)
        is_asset = relative.startswith("/assets/")
        public_static = _is_public_static(relative)
        https = scope.get("scheme") == "https"
        download = scope[_DOWNLOAD_KEY] = _Mark()
        branding = scope[_BRANDING_KEY] = _Mark()
        locale_free = scope[_LOCALE_FREE_KEY] = _Mark()
        several = len(self.locales) > 1
        if _is_export(scope):
            # Every export response, the errors of its dependencies (401, 404, ...)
            # included, is in default_locale and never varies (ADR-0025 §6).
            locale = scope[LOCALE_KEY] = self.default_locale
            locale_free.marked = True
        else:
            # One configured locale: the header is never read (ADR-0025 §2).
            locale = scope[LOCALE_KEY] = (
                negotiate(_accept_language(scope), self.locales, self.default_locale)
                if several
                else self.locales[0]
            )

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in STATIC_HEADERS.items():
                    headers[name] = value
                if https:
                    headers["Strict-Transport-Security"] = HSTS
                # Branding paths are cacheable only when the route marked a hit.
                immutable = is_asset or branding.marked
                cacheable = immutable and message["status"] in _CACHEABLE_STATUSES
                headers["Cache-Control"] = IMMUTABLE if cacheable else "no-store"
                if branding.marked:
                    headers["Content-Security-Policy"] = DOWNLOAD_CSP
                if download.marked:
                    headers["Content-Security-Policy"] = DOWNLOAD_CSP
                    headers["Cache-Control"] = DOWNLOAD_CACHE
                if several and not (public_static or download.marked or locale_free.marked):
                    _add_vary(headers)
                    headers["Content-Language"] = locale
            await send(message)

        await self.app(scope, receive, send_with_headers)


def _relative(scope: Scope) -> str:
    """Return the request path relative to the admin root ("" outside it).

    At the mount, `root_path` is the browser-visible admin root (proxy prefix
    + base_url).
    """
    root: str = scope.get("root_path", "")
    path: str = scope["path"]
    return path[len(root) :] if path.startswith(root) else ""


def _is_export(scope: Scope) -> bool:
    """Whether the request path, relative to the admin root, is the export route."""
    return _EXPORT_PATH.fullmatch(_relative(scope)) is not None


def _accept_language(scope: Scope) -> bytes | None:
    """All `Accept-Language` field lines, joined as one list (RFC 9110 §5.3)."""
    values = [value for name, value in scope.get("headers", ()) if name == b"accept-language"]
    return b",".join(values) if values else None
