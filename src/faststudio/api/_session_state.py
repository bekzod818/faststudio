"""The request's session, resolved lazily and at most once (ADR-0017 §8; private).

Without a store this is the stateless cookie (ADR-0004), parsed exactly as
before. With a store the cookie's token is looked up in the store, and the
absolute and idle expiry are re-checked here; `auth_version` is checked by
`current_user`, which knows the backend's current value.

The result (a session or None) is memoized in the ASGI scope, so the CSRF
layer and `current_user` share one store lookup, and requests that never
need the session (assets, the SPA's HTML) make none.
"""

from __future__ import annotations

import hmac
import logging
import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from faststudio.auth.cookies import single_cookie
from faststudio.auth.session import SESSION_COOKIE, SessionData, token_hash
from faststudio.sessions import StoreUnavailable

if TYPE_CHECKING:
    from starlette.requests import Request
    from starlette.types import Scope

    from faststudio.api._context import AdminContext
    from faststudio.sessions import StoredSession

logger = logging.getLogger("faststudio.auth")

#: Scope key memoizing the resolved session (a `Resolved` or None).
SCOPE_KEY = "faststudio.session"
_UNSET: Any = object()


@dataclass(frozen=True, slots=True)
class Resolved:
    """The verified session of a request, in either mode."""

    user_id: str
    auth_version: str = field(repr=False)
    session_id: str = field(repr=False)
    #: Stateless mode: the cookie's data (for the sliding refresh).
    data: SessionData | None = None
    #: Store mode: the token's hash and the stored session.
    token_hash: str | None = field(default=None, repr=False)
    stored: StoredSession | None = None
    #: When the session was validated; its activity is recorded at this time.
    checked_at: float = field(kw_only=True)


def is_resolved(scope: Scope) -> bool:
    """Return whether this request's session was already resolved."""
    return scope.get(SCOPE_KEY, _UNSET) is not _UNSET


def resolved_now(scope: Scope) -> Resolved | None:
    """Return the memoized session (None if absent or not resolved)."""
    value = scope.get(SCOPE_KEY)
    return value if isinstance(value, Resolved) else None


def forget(scope: Scope) -> None:
    """Drop the memo (the session was ended or replaced in this request)."""
    scope[SCOPE_KEY] = None


async def resolve(scope: Scope, context: AdminContext) -> Resolved | None:
    """Return the request's valid session, or None; looked up at most once.

    Raises:
        StoreUnavailable: the store cannot be reached (not memoized).

    """
    cached = scope.get(SCOPE_KEY, _UNSET)
    if cached is not _UNSET:
        result: Resolved | None = cached
        return result
    raw = single_cookie(scope, SESSION_COOKIE)
    result = await _lookup(raw, context)
    scope[SCOPE_KEY] = result
    return result


async def _lookup(raw: str | None, context: AdminContext) -> Resolved | None:
    store, tokens = context.session_store, context.store_tokens
    if store is None or tokens is None:
        checked_at = context.sessions.instant()
        data = context.sessions.load(raw, now=checked_at)
        if data is None:
            return None
        return Resolved(
            data.user_id, data.auth_version, data.session_id, data=data, checked_at=checked_at
        )
    token = tokens.load(raw)
    if token is None:
        return None
    hashed = token_hash(token)
    stored = await store.get(hashed)
    if stored is None:
        return None
    checked_at = context.sessions.instant()
    now = int(checked_at)
    idle = effective_idle(stored.idle_timeout, context.sessions.idle_timeout)
    expired = (
        now >= stored.expires_at
        # A lowered session_max_age applies to existing sessions too.
        or now - stored.created_at >= context.sessions.max_age
        or (idle is not None and now - stored.seen > idle)
    )
    if expired:
        await store.revoke(hashed)  # the store may not expire it itself
        return None
    return Resolved(
        stored.account_id,
        stored.auth_version,
        stored.session_id,
        token_hash=hashed,
        stored=stored,
        checked_at=checked_at,
    )


def effective_idle(stored: int | None, configured: int | None) -> int | None:
    """Return the stricter of the idle timeout stored at sign-in and the configured one.

    Tightening the configuration (or turning an idle timeout on) then covers
    existing sessions at once, as it does for stateless cookies.
    """
    limits = [limit for limit in (stored, configured) if limit is not None]
    return min(limits) if limits else None


async def revoke_after_commit(
    context: AdminContext, account_id: str, *, keep: str | None = None
) -> None:
    """End an account's sessions after a committed change; an outage is only logged.

    The change (a new password, a rotated session token) already changed the
    account's `auth_version`, so its sessions are refused at their next
    request even when the store cannot be reached now.
    """
    store = context.session_store
    if store is None:
        return
    try:
        await store.revoke_account(account_id, keep=keep)
    except StoreUnavailable:
        logger.error(
            "Session store unavailable after a committed change: the account's sessions "
            "end at their next request instead"
        )


async def auth_version_of(context: AdminContext, request: Request, account_id: str) -> str | None:
    """Return the account's `auth_version` for the H1 check, or None.

    None when the account may not sign in (there is nothing to compare) or the
    lookup fails: the check is a diagnostic and never fails the request, which
    may already be committed. Only the error's type is logged.
    """
    try:
        user = await context.auth_backend.get_user(request, account_id)
    except Exception as exc:
        logger.error("Could not load the account to check its auth_version: %s", type(exc).__name__)
        return None
    return None if user is None else user.auth_version


def check_auth_version_changed(before: str | None, after: str | None, change: str) -> None:
    """Log a backend whose `auth_version` did not change with a committed change (H1).

    Sessions ended by a password change or "sign out everywhere" are refused
    at their next request only because `auth_version` changed: that is what
    ends them when the session store is unreachable, and the only thing that
    ends them without a store.
    """
    if before is None or after is None:
        return
    # A diagnostic, not an authentication check; compared in constant time
    # like every other `auth_version` comparison, so no one "simplifies" one.
    if hmac.compare_digest(before.encode(), after.encode()):
        logger.error(
            "Auth backend contract violation: auth_version did not change after %s. A "
            "custom backend must change auth_version on a password change and on "
            "rotate_session_token; otherwise the account's other sessions are not ended "
            "while the session store is unreachable, nor ever without a store",
            change,
        )


async def start_store_session(
    context: AdminContext, scope: Scope, *, account_id: str, auth_version: str
) -> tuple[str, str]:
    """Create a store session; return (cookie value, session id).

    Login always issues a new token (B8): a session presented with the
    request is revoked first, never reused or upgraded.
    """
    store, tokens = context.session_store, context.store_tokens
    if store is None or tokens is None:  # pragma: no cover - callers check the mode
        msg = "store mode only"
        raise RuntimeError(msg)
    presented = tokens.load(single_cookie(scope, SESSION_COOKIE))
    if presented is not None:
        await store.revoke(token_hash(presented))
    value, token = tokens.new()
    session_id = secrets.token_urlsafe(16)
    now = context.sessions.now()
    await store.create(
        token_hash(token),
        session_id=session_id,
        account_id=account_id,
        auth_version=auth_version,
        created_at=now,
        expires_at=now + context.sessions.max_age,
        idle_timeout=context.sessions.idle_timeout,
    )
    forget(scope)
    return value, session_id
