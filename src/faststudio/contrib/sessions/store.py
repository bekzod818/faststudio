"""`DatabaseSessionStore`: sessions as rows of `SessionModels` (ADR-0017 §12)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING

from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import DBAPIError, InterfaceError, OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from faststudio.exceptions import ConfigurationError
from faststudio.sessions import StoredSession, StoreUnavailable

if TYPE_CHECKING:
    from faststudio.contrib.sessions.models import SessionModels

__all__ = ["DatabaseSessionStore"]


def _missing_table(exc: OperationalError) -> bool:
    """SQLite reports a missing table as an OperationalError (others: ProgrammingError)."""
    return str(exc.orig).startswith("no such table")


class DatabaseSessionStore:
    """Keep admin sessions in the `SessionModels` table; shared by every worker.

    Each call runs in its own short transaction from `session_maker`, never in
    a request's transaction. Connection failures (the database is down or the
    pool is exhausted) raise `StoreUnavailable`, so the admin answers ``503``;
    other errors, such as a missing table, are bugs (``500``). Account ids and
    `auth_version` values must fit 255 characters.

    Args:
        models: The `SessionModels` declared on your `Base`.
        session_maker: An ``async_sessionmaker`` for the database holding the table.

    """

    def __init__(
        self,
        models: SessionModels,
        session_maker: async_sessionmaker[AsyncSession],
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        """Use `models.session` through `session_maker`."""
        maker: object = session_maker  # untyped callers
        if not isinstance(maker, async_sessionmaker):
            msg = "DatabaseSessionStore: session_maker must be an async_sessionmaker."
            raise ConfigurationError(msg)
        self.models = models
        self._maker = session_maker
        self._clock = clock

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[AsyncSession]:
        try:
            async with self._maker() as session, session.begin():
                yield session
        except OperationalError as exc:
            if _missing_table(exc):
                raise  # a missing migration is a bug, not an outage
            raise StoreUnavailable(type(exc).__name__) from None
        except (InterfaceError, PoolTimeoutError) as exc:
            raise StoreUnavailable(type(exc).__name__) from None
        except DBAPIError as exc:
            if exc.connection_invalidated:
                raise StoreUnavailable(type(exc).__name__) from None
            raise
        except (OSError, TimeoutError) as exc:
            # Some drivers (asyncpg) raise the socket error itself when the
            # database cannot be reached.
            raise StoreUnavailable(type(exc).__name__) from None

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
        """Insert the session."""
        async with self._transaction() as session:
            session.add(
                self.models.session(
                    token_hash=token_hash,
                    session_id=session_id,
                    account_id=account_id,
                    auth_version=auth_version,
                    created_at=created_at,
                    seen=created_at,
                    expires_at=expires_at,
                    idle_timeout=idle_timeout,
                )
            )

    async def get(self, token_hash: str) -> StoredSession | None:
        """Return the session, or None."""
        row = self.models.session
        async with self._transaction() as session:
            found = await session.scalar(select(row).where(row.token_hash == token_hash))
            if found is None:
                return None
            return StoredSession(
                session_id=found.session_id,
                account_id=found.account_id,
                auth_version=found.auth_version,
                created_at=found.created_at,
                seen=found.seen,
                expires_at=found.expires_at,
                idle_timeout=found.idle_timeout,
            )

    async def touch(self, token_hash: str, seen: int) -> None:
        """Record activity (never moves `seen` backwards)."""
        row = self.models.session
        async with self._transaction() as session:
            await session.execute(
                update(row).where(row.token_hash == token_hash, row.seen < seen).values(seen=seen)
            )

    async def revoke(self, token_hash: str) -> None:
        """Delete the session."""
        row = self.models.session
        async with self._transaction() as session:
            await session.execute(delete(row).where(row.token_hash == token_hash))

    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        """Delete every session of the account, except `keep`."""
        row = self.models.session
        statement = delete(row).where(row.account_id == account_id)
        if keep is not None:
            statement = statement.where(row.token_hash != keep)
        async with self._transaction() as session:
            await session.execute(statement)

    async def clear_expired(self) -> int:
        """Delete expired and idle sessions; return how many (``faststudio clearsessions``)."""
        row = self.models.session
        now = int(self._clock())
        statement = delete(row).where(
            or_(
                row.expires_at <= now,
                (row.idle_timeout.is_not(None)) & (row.seen + row.idle_timeout < now),
            )
        )
        async with self._transaction() as session:
            result = await session.execute(statement)
        return int(getattr(result, "rowcount", 0) or 0)
