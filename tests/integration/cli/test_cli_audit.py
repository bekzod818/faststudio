"""CLI audit events and `pruneaudit` (ADR-0016 §6, §12; B7)."""

from __future__ import annotations

import getpass
import socket
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from faststudio import hash_password
from tests.factories.contrib_models import AUDIT, AUTH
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
