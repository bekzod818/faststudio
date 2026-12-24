"""Optional server-side sessions (ADR-0017).

Pass a store as ``Admin(session_store=store)``. The session cookie then
carries only a random token; the store keeps the session under the token's
SHA-256, so logout, "sign out everywhere" and password changes end sessions
on the server, also copies of a cookie.

`InMemorySessionStore` suits one process (development, tests, a single
worker). Use `faststudio.contrib.sessions.DatabaseSessionStore` (or a Redis
store) when several workers or servers share sessions.

FastStudio generates every token and session id; a store only keeps what it
is given. A store raises `StoreUnavailable` when its backend cannot be
reached (the admin answers ``503``); any other exception is a bug (``500``).
"""

from __future__ import annotations

import logging
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from faststudio.exceptions import FastStudioError

__all__ = ["InMemorySessionStore", "SessionStore", "StoreUnavailable", "StoredSession"]

logger = logging.getLogger("faststudio.auth")
#: Seconds between sweeps of expired sessions when the store is full.
_SWEEP_INTERVAL = 60


class StoreUnavailable(FastStudioError):  # noqa: N818 - names the condition, like ActionRefused
    """The session store's backend cannot be reached: the admin answers ``503``."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredSession:
    """One server-side session. Times are epoch seconds."""

    session_id: str = field(repr=False)
    account_id: str
    auth_version: str = field(repr=False)
    created_at: int
    seen: int
    expires_at: int
    idle_timeout: int | None


@runtime_checkable
class SessionStore(Protocol):
    """Keeps server-side sessions by token hash (ADR-0017).

    `token_hash` is the hex SHA-256 of the cookie's token; the token itself
    never reaches the store.

    Optional member: ``async def clear_expired(self) -> int`` deletes expired
    and idle sessions and returns how many, for ``faststudio clearsessions``.
    It is used only when it is a coroutine function.
    """

    async def create(
        self,
        token_hash: str,
        *,
        session_id: str,
        account_id: str,
        auth_version: str,
        created_at: int,
        expires_at: int,
        idle_timeout: int | None,
    ) -> None:
        """Store a new session."""

    async def get(self, token_hash: str) -> StoredSession | None:
        """Return the session, or None (unknown, revoked or expired)."""

    async def touch(self, token_hash: str, seen: int) -> None:
        """Record activity (at most once per refresh window)."""

    async def revoke(self, token_hash: str) -> None:
        """End one session (unknown hashes are ignored)."""

    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        """End every session of an account, except the one hashed `keep`."""


@dataclass(slots=True)
class _Entry:
    session: StoredSession


class InMemorySessionStore:
    """Sessions in this process's memory: one worker only (ADR-0017 §11).

    Every worker has its own store, so with several workers an admin is
    signed out whenever a request reaches another one; FastStudio logs a
    warning when it detects several workers. Sessions are lost on restart.

    Args:
        max_sessions: Sessions kept in all; beyond it the least recently
            used session is ended.
        max_sessions_per_account: Sessions per account; a new sign-in ends
            that account's oldest session first.

    Invalid settings raise `ValueError` (as `InMemoryRateLimiter` does).

    """

    def __init__(
        self,
        *,
        max_sessions: int = 10_000,
        max_sessions_per_account: int = 20,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Create an empty store."""
        for name, value in (
            ("max_sessions", max_sessions),
            ("max_sessions_per_account", max_sessions_per_account),
        ):
            raw: object = value  # untyped callers
            if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
                msg = f"InMemorySessionStore: {name} must be a positive int."
                raise ValueError(msg)
        if max_sessions < max_sessions_per_account:
            msg = "InMemorySessionStore: max_sessions must be at least max_sessions_per_account."
            raise ValueError(msg)
        self._max_sessions = max_sessions
        self._max_sessions_per_account = max_sessions_per_account
        self._clock = clock
        self._swept = float("-inf")
        self._lock = threading.Lock()
        #: token hash -> entry, least recently used first.
        self._sessions: OrderedDict[str, _Entry] = OrderedDict()
        #: account id -> its token hashes, oldest first.
        self._accounts: dict[str, OrderedDict[str, None]] = {}

    def __len__(self) -> int:
        """Return the number of sessions held (expired ones included until swept)."""
        return len(self._sessions)

    def _expired(self, session: StoredSession, now: float) -> bool:
        idle = session.idle_timeout
        return now >= session.expires_at or (idle is not None and now - session.seen > idle)

    def _drop(self, token_hash: str) -> None:
        entry = self._sessions.pop(token_hash, None)
        if entry is None:
            return
        account = entry.session.account_id
        hashes = self._accounts.get(account)
        if hashes is not None:
            hashes.pop(token_hash, None)
            if not hashes:
                del self._accounts[account]

    def _sweep(self, now: float) -> None:
        for token_hash in [h for h, e in self._sessions.items() if self._expired(e.session, now)]:
            self._drop(token_hash)

    async def create(
        self,
        token_hash: str,
        *,
        session_id: str,
        account_id: str,
        auth_version: str,
        created_at: int,
        expires_at: int,
        idle_timeout: int | None,
    ) -> None:
        """Store a session, evicting the account's oldest and then the least recently used."""
        session = StoredSession(
            session_id=session_id,
            account_id=account_id,
            auth_version=auth_version,
            created_at=created_at,
            seen=created_at,
            expires_at=expires_at,
            idle_timeout=idle_timeout,
        )
        with self._lock:
            self._drop(token_hash)
            hashes = self._accounts.setdefault(account_id, OrderedDict())
            while len(hashes) >= self._max_sessions_per_account:
                self._drop(next(iter(hashes)))
                hashes = self._accounts.setdefault(account_id, OrderedDict())
            now = self._clock()
            if len(self._sessions) >= self._max_sessions and now - self._swept >= _SWEEP_INTERVAL:
                self._sweep(now)  # at most once a minute: a full store of live sessions
                self._swept = now
            while len(self._sessions) >= self._max_sessions:
                self._drop(next(iter(self._sessions)))
                logger.warning("InMemorySessionStore is full: ended the least used session")
            self._sessions[token_hash] = _Entry(session)
            self._accounts.setdefault(account_id, OrderedDict())[token_hash] = None

    async def get(self, token_hash: str) -> StoredSession | None:
        """Return the session if it exists and has not expired."""
        with self._lock:
            entry = self._sessions.get(token_hash)
            if entry is None:
                return None
            if self._expired(entry.session, self._clock()):
                self._drop(token_hash)
                return None
            self._sessions.move_to_end(token_hash)
            return entry.session

    async def touch(self, token_hash: str, seen: int) -> None:
        """Record activity."""
        with self._lock:
            entry = self._sessions.get(token_hash)
            if entry is not None:
                entry.session = replace(entry.session, seen=max(seen, entry.session.seen))
                self._sessions.move_to_end(token_hash)

    async def revoke(self, token_hash: str) -> None:
        """End one session."""
        with self._lock:
            self._drop(token_hash)

    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        """End every session of an account except `keep`."""
        with self._lock:
            for token_hash in list(self._accounts.get(account_id, ())):
                if token_hash != keep:
                    self._drop(token_hash)
