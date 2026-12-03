"""CLI audit events and `pruneaudit` (ADR-0016 §6, §12; B7)."""

from __future__ import annotations

import getpass
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from faststudio import hash_password
from tests.factories.contrib_models import AUDIT, AUTH, SESSIONS
from tests.integration.cli.conftest import FakeTerminal
from tests.integration.cli.test_cli import APP, GOOD, _query, _run, cli, db, url

__all__ = ["db", "url"]  # fixtures


def _events(db: str) -> list[Any]:
    return [row[0] for row in _run(_query(db, select(AUDIT.event).order_by(AUDIT.event.id)))]


async def _seed_user(db: str, username: str) -> None:
    engine = create_async_engine(db)
    async with AsyncSession(engine) as session:
        session.add(AUTH.user(username=username, password_hash=hash_password("the old one 12")))
        await session.commit()
    await engine.dispose()


def test_account_commands_record_the_os_user_and_host(terminal: FakeTerminal, db: str) -> None:
    terminal.passwords = [GOOD, GOOD, GOOD, GOOD]
    argv = ["createadmin", "--app", f"{APP}:audited", "--username", "root"]
    assert cli(terminal, *argv) == 0, terminal.text
    assert cli(terminal, "changepassword", "root", "--app", f"{APP}:audited") == 0, terminal.text
    created, changed = _events(db)
    assert (created.action, created.source, created.effect) == ("cli:createadmin", "cli", "created")
    assert (created.actor_id, created.actor_label) == (None, getpass.getuser())
    assert created.client == socket.gethostname()
    assert (created.model, created.key, created.subject_label) == ("faststudio_user", "1", "root")
    assert (changed.action, changed.key, changed.changes) == ("cli:changepassword", "1", {})
    assert GOOD not in str([e.changes for e in _events(db)])


def test_a_failing_sink_fails_the_command_and_changes_nothing(
    terminal: FakeTerminal, db: str
) -> None:
    _run(_seed_user(db, "eve"))
    before = _run(_query(db, select(AUTH.user.password_hash)))
    terminal.passwords = [GOOD, GOOD, GOOD, GOOD]
    assert cli(terminal, "changepassword", "eve", "--app", f"{APP}:audit_broken") == 1
    assert "could not record" in terminal.text
    assert "audit table is gone" not in terminal.text
    argv = ["createadmin", "--app", f"{APP}:audit_broken", "--username", "root"]
    assert cli(terminal, *argv) == 1
    assert _run(_query(db, select(AUTH.user.password_hash))) == before  # nothing changed


def test_pruneaudit_deletes_old_events_and_records_itself(terminal: FakeTerminal, db: str) -> None:
    now = datetime.now(UTC)

    async def seed() -> None:
        engine = create_async_engine(db)
        async with AsyncSession(engine) as session:
            await session.execute(
                insert(AUDIT.event),
                [
                    {
                        "occurred_at": when,
                        "source": "http",
                        "actor_label": "root",
                        "action": "update",
                        "changes": {},
                    }
                    for when in (now - timedelta(days=40), now - timedelta(days=1))
                ],
            )
            await session.commit()
        await engine.dispose()

    _run(seed())
    terminal.tty = False
    argv = ["pruneaudit", "--app", f"{APP}:audited", "--older-than", "30"]
    assert cli(terminal, *argv) == 2  # asks first: needs a terminal or --yes
    assert len(_events(db)) == 2
    assert cli(terminal, *argv, "--yes") == 0, terminal.text
    assert "Deleted 1 audit event(s)." in terminal.text
    kept, pruned = _events(db)
    assert kept.action == "update"
    assert (pruned.action, pruned.changes["deleted"]) == ("cli:pruneaudit", 1)
    assert cli(terminal, "pruneaudit", "--app", f"{APP}:audited", "--older-than", "0") == 2
    terminal.tty, terminal.lines = True, ["n"]
    assert cli(terminal, "pruneaudit", "--app", f"{APP}:audited", "--older-than", "1") == 1
    assert len(_events(db)) == 2  # declined: nothing deleted, nothing recorded


def test_pruneaudit_needs_a_sink_with_prune(terminal: FakeTerminal, db: str) -> None:
    for app in ("contrib", "audit_broken"):
        argv = ["pruneaudit", "--app", f"{APP}:{app}", "--older-than", "30", "--yes"]
        assert cli(terminal, *argv) == 2
        assert "has no `prune(session, older_than)`" in terminal.text


def test_permission_and_username_repairs_fail_closed(terminal: FakeTerminal, db: str) -> None:
    async def seed() -> None:
        engine = create_async_engine(db)
        async with engine.begin() as conn:
            await conn.execute(
                insert(AUTH.permission.__table__),  # type: ignore[attr-defined]
                [{"id": 900, "codename": "gone.edit"}],
            )
            await conn.execute(  # Core insert: a stale sign-in key on purpose
                insert(AUTH.user.__table__),  # type: ignore[attr-defined]
                [
                    {
                        "id": 1,
                        "username": "Bob",
                        "username_normalized": "stale",
                        "password_hash": "!",
                        "session_token": "b" * 43,
                    }
                ],
            )
        await engine.dispose()

    _run(seed())
    argv = ["syncpermissions", "--app", f"{APP}:audit_broken", "--prune", "--yes"]
    assert cli(terminal, *argv) == 1
    codenames = [row[0] for row in _run(_query(db, select(AUTH.permission.codename)))]
    assert "gone.edit" in codenames  # nothing pruned, nothing created
    assert codenames == ["gone.edit"]
    assert cli(terminal, "checkusers", "--app", f"{APP}:audit_broken", "--fix", "--yes") == 1
    assert _run(_query(db, select(AUTH.user.username_normalized))) == [("stale",)]
    assert "could not record" in terminal.text


def test_pruneaudit_is_rolled_back_when_it_cannot_record_itself(
    terminal: FakeTerminal, db: str
) -> None:
    async def seed() -> None:
        engine = create_async_engine(db)
        async with AsyncSession(engine) as session:
            await session.execute(
                insert(AUDIT.event),
                [
                    {
                        "occurred_at": datetime.now(UTC) - timedelta(days=90),
                        "source": "http",
                        "actor_label": "root",
                        "action": "update",
                        "changes": {},
                    }
                ],
            )
            await session.commit()
        await engine.dispose()

    _run(seed())
    argv = ["pruneaudit", "--app", f"{APP}:audit_prune_broken", "--older-than", "30", "--yes"]
    assert cli(terminal, *argv) == 1
    assert len(_events(db)) == 1


def test_pruneaudit_bounds_its_argument(terminal: FakeTerminal, db: str) -> None:
    argv = ["pruneaudit", "--app", f"{APP}:audited", "--yes", "--older-than"]
    assert cli(terminal, *argv, "99999999999") == 2
    assert "between 1 and 36500" in terminal.text


def test_commands_build_no_event_without_an_audit_log(
    terminal: FakeTerminal, db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> str:
        raise OSError

    monkeypatch.setattr(socket, "gethostname", broken)
    monkeypatch.setattr(getpass, "getuser", broken)
    terminal.passwords = [GOOD, GOOD]
    argv = ["createadmin", "--app", f"{APP}:contrib", "--username", "root"]
    assert cli(terminal, *argv) == 0, terminal.text


def test_events_survive_a_missing_hostname_and_os_user(
    terminal: FakeTerminal, db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> str:
        raise OSError

    monkeypatch.setattr(socket, "gethostname", broken)
    monkeypatch.setattr(getpass, "getuser", broken)
    terminal.passwords = [GOOD, GOOD]
    argv = ["createadmin", "--app", f"{APP}:audited", "--username", "root"]
    assert cli(terminal, *argv) == 0, terminal.text
    (event,) = _events(db)
    assert (event.actor_label, event.client) == ("unknown", "unknown")


def test_clearsessions_deletes_expired_sessions_and_records_itself(
    terminal: FakeTerminal, db: str
) -> None:
    now = int(datetime.now(UTC).timestamp())

    async def seed() -> None:
        engine = create_async_engine(db)
        async with AsyncSession(engine) as session:
            await session.execute(
                insert(SESSIONS.session),
                [
                    {
                        "token_hash": name * 64,
                        "session_id": name,
                        "account_id": "1",
                        "auth_version": "v",
                        "created_at": now - 7200,
                        "seen": now - 7200,
                        "expires_at": expires,
                        "idle_timeout": None,
                    }
                    for name, expires in (("a", now - 3600), ("b", now + 3600))
                ],
            )
            await session.commit()
        await engine.dispose()

    _run(seed())
    assert cli(terminal, "clearsessions", "--app", f"{APP}:with_sessions") == 0, terminal.text
    assert "Deleted 1 expired session(s)." in terminal.text
    left = _run(_query(db, select(SESSIONS.session.token_hash)))
    assert left == [("b" * 64,)]
    (event,) = _events(db)
    assert (event.action, event.changes) == ("cli:clearsessions", {"deleted": 1})
    for app in ("memory_sessions", "contrib"):
        assert cli(terminal, "clearsessions", "--app", f"{APP}:{app}") == 2
        assert "has no `clear_expired()`" in terminal.text


def test_clearsessions_during_an_outage(terminal: FakeTerminal, db: str) -> None:
    assert cli(terminal, "clearsessions", "--app", f"{APP}:sessions_down") == 1
    assert "unavailable; nothing was changed" in terminal.text
