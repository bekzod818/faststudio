"""`pruneuploads` (ADR-0023 §8, M44)."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import insert, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from faststudio._files import new_key
from faststudio.storage import LocalStorage
from tests.factories.contrib_models import AUDIT
from tests.integration.cli import apps
from tests.integration.cli.conftest import FakeTerminal
from tests.integration.cli.test_cli import APP, _query, _run, cli, db, url

__all__ = ["db", "url"]  # fixtures


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "files"
    folder.mkdir()
    monkeypatch.setattr(apps, "STORAGE_ROOT", str(folder))
    return folder


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


def _store(root: Path, name: str, *, days: float) -> str:
    """Save a file under a new key, `days` old."""
    key = new_key(name)
    _run(LocalStorage(root).save(key, _chunks(b"data")))
    when = (datetime.now(UTC) - timedelta(days=days)).timestamp()
    os.utime(root / key, (when, when))
    return key


def _keys(root: Path) -> set[str]:
    return {f"{p.parent.name}/{p.name}" for p in root.glob("*/*")}


def _hold(db: str, **columns: str) -> None:
    """Store each key in its column, one row per column."""

    async def insert_doc() -> None:
        engine = create_async_engine(db)
        async with AsyncSession(engine) as session:
            await session.execute(
                insert(apps.Doc), [{"id": i, c: k} for i, (c, k) in enumerate(columns.items(), 1)]
            )
            await session.commit()
        await engine.dispose()

    _run(insert_doc())


def test_deletes_only_old_unreferenced_files(terminal: FakeTerminal, db: str, root: Path) -> None:
    old = _store(root, "old.txt", days=3)
    recent = _store(root, "recent.txt", days=0.5)
    photo = _store(root, "photo.png", days=3)
    manual = _store(root, "manual.pdf", days=3)
    _hold(db, photo=photo, manual=manual)
    argv = ["pruneuploads", "--app", f"{APP}:uploads", "--older-than", "1"]
    assert cli(terminal, *argv, "--yes") == 0, terminal.text
    assert "1 unreferenced file(s) older than 1 day(s)." in terminal.text
    assert "Deleted 1 file(s)." in terminal.text
    assert _keys(root) == {recent, photo, manual}
    assert old not in _keys(root)
    (event,) = (row[0] for row in _run(_query(db, select(AUDIT.event))))
    assert event.action == "cli:pruneuploads"
    assert event.changes["deleted"] == 1


def test_pruning_lowers_the_quota_usage(terminal: FakeTerminal, db: str, root: Path) -> None:
    """`pruneuploads` deletes through `Storage.delete`, so the quota's ledger follows."""
    quota = LocalStorage(root, quota_bytes=10**6)

    def store(name: str, *, days: float, size: int) -> str:
        key = new_key(name)
        _run(quota.save(key, _chunks(b"q" * size)))
        when = (datetime.now(UTC) - timedelta(days=days)).timestamp()
        os.utime(root / key, (when, when))
        return key

    old = store("old.txt", days=3, size=300)
    recent = store("recent.txt", days=0.5, size=40)
    held = store("held.png", days=3, size=5)
    _hold(db, photo=held)
    ledger = root / ".faststudio-usage"
    assert ledger.read_text(encoding="ascii") == "345\n"
    argv = ["pruneuploads", "--app", f"{APP}:uploads_quota", "--older-than", "1"]
    assert cli(terminal, *argv, "--yes") == 0, terminal.text
    assert _keys(root) == {recent, held}
    assert old not in _keys(root)
    assert ledger.read_text(encoding="ascii") == "45\n"


def test_dry_run_lists_and_deletes_nothing(terminal: FakeTerminal, db: str, root: Path) -> None:
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads", "--older-than", "1", "--dry-run"]
    assert cli(terminal, *argv) == 0, terminal.text
    assert old in terminal.text
    assert _keys(root) == {old}
    assert _run(_query(db, select(AUDIT.event))) == []


def test_asks_first(terminal: FakeTerminal, db: str, root: Path) -> None:
    del db
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads", "--older-than", "1"]
    terminal.lines = ["n"]
    assert cli(terminal, *argv) == 1
    assert "Aborted" in terminal.text
    assert _keys(root) == {old}


def test_nothing_to_delete(terminal: FakeTerminal, db: str, root: Path) -> None:
    del db
    recent = _store(root, "recent.txt", days=0)
    argv = ["pruneuploads", "--app", f"{APP}:uploads", "--older-than", "1"]
    assert cli(terminal, *argv) == 0, terminal.text  # no question: nothing to delete
    assert "0 unreferenced file(s)" in terminal.text
    assert _keys(root) == {recent}


@pytest.mark.parametrize("days", ["0", "-1", "36501"])
def test_the_age_is_bounded(terminal: FakeTerminal, db: str, root: Path, days: str) -> None:
    del db
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads", "--older-than", days, "--yes"]
    assert cli(terminal, *argv) == 2
    assert "--older-than must be between 1" in terminal.text
    assert _keys(root) == {old}


def test_a_storage_without_keys_is_refused(terminal: FakeTerminal, db: str) -> None:
    del db
    argv = ["pruneuploads", "--app", f"{APP}:uploads_without_keys", "--older-than", "1"]
    assert cli(terminal, *argv, "--yes") == 2
    assert "no `keys()` method" in terminal.text


def test_an_unavailable_storage_changes_nothing(terminal: FakeTerminal, db: str) -> None:
    del db
    argv = ["pruneuploads", "--app", f"{APP}:uploads_down", "--older-than", "1"]
    assert cli(terminal, *argv, "--yes") == 1
    assert "The storage is unavailable; nothing was changed." in terminal.text


def test_a_failed_delete_is_reported_and_the_rest_go(
    terminal: FakeTerminal, db: str, root: Path
) -> None:
    stuck = _store(root, "stuck.txt", days=3)
    _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads_stuck", "--older-than", "1", "--yes"]
    assert cli(terminal, *argv) == 1
    assert f"Could not delete {stuck}: PermissionError" in terminal.text
    assert "Deleted 1 file(s)." in terminal.text
    assert _keys(root) == {stuck}
    (event,) = (row[0] for row in _run(_query(db, select(AUDIT.event))))
    assert event.changes["deleted"] == 1


def test_names_that_are_not_keys_are_never_deleted(
    terminal: FakeTerminal, db: str, root: Path
) -> None:
    del db
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads_bad_keys", "--older-than", "1", "--yes"]
    assert cli(terminal, *argv) == 0, terminal.text
    assert "outside" not in terminal.text
    assert old not in _keys(root)


def test_no_storage_is_refused(terminal: FakeTerminal, db: str) -> None:
    del db
    argv = ["pruneuploads", "--app", f"{APP}:audited", "--older-than", "1", "--yes"]
    assert cli(terminal, *argv) == 2
    assert "No storage is configured" in terminal.text


def test_an_audit_failure_after_deleting_says_so(
    terminal: FakeTerminal, db: str, root: Path
) -> None:
    del db
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads_audit_broken", "--older-than", "1", "--yes"]
    assert cli(terminal, *argv) == 1
    assert "1 file(s) were deleted, but the audit log could not record it." in terminal.text
    assert "nothing was changed" not in terminal.text
    assert old not in _keys(root)


def test_the_files_are_listed_before_the_question(
    terminal: FakeTerminal, db: str, root: Path
) -> None:
    del db
    old = _store(root, "old.txt", days=3)
    terminal.lines = ["n"]
    assert cli(terminal, "pruneuploads", "--app", f"{APP}:uploads", "--older-than", "1") == 1
    assert old in terminal.text


def test_a_database_error_after_deleting_says_so(
    terminal: FakeTerminal, db: str, root: Path
) -> None:
    _hold(db, photo="not a key")  # row 1: the sink's duplicate makes the commit fail
    old = _store(root, "old.txt", days=3)
    argv = ["pruneuploads", "--app", f"{APP}:uploads_commit_fails", "--older-than", "1", "--yes"]
    assert cli(terminal, *argv) == 1
    assert "1 file(s) were deleted, but the audit log could not record it." in terminal.text
    assert "othing was changed" not in terminal.text
    assert old not in _keys(root)
