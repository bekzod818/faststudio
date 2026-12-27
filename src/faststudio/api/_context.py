"""Shared state for request handling (private)."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from faststudio._branding import Branding
from faststudio._dashboard import Dashboard
from faststudio.api._action_links import LinkTables
from faststudio.api._escalation import EscalationRules
from faststudio.audit import AuditSink
from faststudio.auth.backend import AuthBackend
from faststudio.auth.capabilities import BackendCapabilities
from faststudio.auth.csrf import CsrfTokens
from faststudio.auth.session import SessionManager, StoreTokens
from faststudio.config import Settings
from faststudio.registry import Registry
from faststudio.security.rate_limit import RateLimiter
from faststudio.sessions import SessionStore
from faststudio.storage import Storage


class AccountSlots:
    """One running task per admin account, in this process.

    Used for exports (ADR-0022 §7) and uploads (ADR-0023 §5).
    """

    def __init__(self) -> None:
        self._running: set[str] = set()

    def acquire(self, user_id: str) -> bool:
        """Take the account's slot; False when one of its exports is running."""
        if user_id in self._running:
            return False
        self._running.add(user_id)
        return True

    def release(self, user_id: str) -> None:
        """Free the account's slot (idempotent)."""
        self._running.discard(user_id)


@dataclass(frozen=True, slots=True)
class AdminContext:
    """Everything request handling needs; stored on `app.state.faststudio`."""

    settings: Settings
    registry: Registry
    session_maker: async_sessionmaker[AsyncSession]
    auth_backend: AuthBackend
    #: Validated at startup (ADR-0011); empty for backends without capabilities.
    capabilities: BackendCapabilities
    #: Compiled from the guard's `PermissionSchema` (ADR-0011 §6); None without one.
    escalation: EscalationRules | None
    static_dir: Path
    sessions: SessionManager
    csrf: CsrfTokens
    rate_limiter: RateLimiter
    #: Per-client budget across all usernames (in-process; see api/auth.py).
    client_rate_limiter: RateLimiter
    #: `Admin(write_rate_limiter=...)` (ADR-0031 §3); None keeps writes unlimited.
    write_rate_limiter: RateLimiter | None = None
    #: `Admin(export_rate_limiter=...)` (ADR-0031 §3); None keeps exports unlimited.
    export_rate_limiter: RateLimiter | None = None
    #: `Admin(audit_log=...)` (ADR-0016); None keeps the audit log off.
    audit_log: AuditSink | None = None
    #: `Admin(session_store=...)` (ADR-0017); None keeps stateless cookies.
    session_store: SessionStore | None = None
    #: Store-mode cookie signer; set exactly when `session_store` is.
    store_tokens: StoreTokens | None = None
    #: Running exports by admin account (ADR-0022 §7).
    export_slots: AccountSlots = field(default_factory=AccountSlots)
    #: `Admin(storage=...)` (ADR-0023); None without upload fields.
    storage: Storage | None = None
    #: Running uploads by admin account (ADR-0023 §5).
    upload_slots: AccountSlots = field(default_factory=AccountSlots)
    #: `Admin(dashboard=...)` (ADR-0024): widgets resolved by `register()`.
    dashboard: Dashboard = field(default_factory=lambda: Dashboard(()))
    #: `Admin(theme=...)` (ADR-0026): the served files; None registers no route.
    branding: Branding | None = None
    #: The association tables custom actions are watched on (ADR-0031 §2).
    action_links: LinkTables = field(default_factory=LinkTables)
