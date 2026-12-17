"""Admin API paths, relative to the admin mount (single source of truth)."""

API_PREFIX = "/api/v1"
LOGIN_PATH = f"{API_PREFIX}/auth/login"
LOGOUT_PATH = f"{API_PREFIX}/auth/logout"
#: Public, content-hashed files under the admin root: the SPA bundle and branding.
_PUBLIC_STATIC_PREFIXES = ("/assets/", "/branding/")


def _is_public_static(relative: str) -> bool:
    """Return whether a path, relative to the admin root, is a public static file (ADR-0026 §3).

    Such responses are publicly cacheable, so they never carry a per-user
    cookie (CSRF) and never vary by locale. One predicate for `csrf.py` and
    `headers.py`.
    """
    return relative.startswith(_PUBLIC_STATIC_PREFIXES)
