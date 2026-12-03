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

import secrets
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from faststudio.auth.cookies import single_cookie
from faststudio.auth.session import SESSION_COOKIE, SessionData, token_hash

if TYPE_CHECKING:
    from starlette.types import Scope

    from faststudio.api._context import AdminContext
    from faststudio.sessions import StoredSession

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
        data = context.sessions.load(raw)
        if data is None:
            return None
        return Resolved(data.user_id, data.auth_version, data.session_id, data=data)
    token = tokens.load(raw)
    if token is None:
        return None
    hashed = token_hash(token)
    stored = await store.get(hashed)
    if stored is None:
        return None
    now = context.sessions.now()
    idle = stored.idle_timeout
    if now >= stored.expires_at or (idle is not None and now - stored.seen > idle):
        await store.revoke(hashed)  # the store may not expire it itself
        return None
    return Resolved(
        stored.account_id,
        stored.auth_version,
        stored.session_id,
        token_hash=hashed,
        stored=stored,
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
