"""The upload quota's ledger, lock and processes (ADR-0031 §4, #138; threat model T15).

- the ledger and the lock file are never followed through a planted link,
  and a ledger that is not a regular file fails closed;
- a missing, unparseable, negative or non-integer ledger is rebuilt by a
  rescan, never read as 0; the rescan uses `lstat`, follows no link and
  skips the root-level control files;
- a busy lock is retried for a bounded time, then refused;
- several processes never pass the quota without a rescan, and after a
  rescan the usage is under by at most one 64 KiB piece per upload in
  flight in another process.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import stat
import subprocess
import sys
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import faststudio.storage as storage_module
from faststudio._files import new_key
from faststudio.storage import _CHUNK_SIZE, LocalStorage, StorageFull, StorageUnavailable
from tests.unit.security._quota_worker import HELD_PIECE

LEDGER = ".faststudio-usage"
LOCK = ".faststudio-quota.lock"
REPO = Path(__file__).resolve().parents[3]


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "files"
    folder.mkdir()
    return folder


def ledger(root: Path) -> int:
    return int((root / LEDGER).read_text(encoding="ascii"))


def on_disk(root: Path) -> int:
    total = 0
    for path in root.rglob("*"):
        if path.parent == root and path.name.startswith(".faststudio-"):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def stored_bytes(root: Path) -> int:
    """Bytes of the stored files only: no temporary file, so a rename is never counted twice."""
    total = 0
    for path in root.glob("*/*"):
        if path.name.startswith("."):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def temp_files(root: Path) -> list[Path]:
    return list(root.glob("*/.tmp-*"))


def root_files(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.is_file())


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


@contextlib.contextmanager
def held_lock(root: Path) -> Iterator[None]:
    fcntl = storage_module._FCNTL
    assert fcntl is not None
    fd = os.open(root / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


class BoomError(Exception):
    pass


# --------------------------------------------------------------------------- links and file types


async def test_a_planted_ledger_link_is_never_followed(root: Path, tmp_path: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x" * 900))
    outside = tmp_path / "outside"
    outside.write_text("0\n", encoding="ascii")  # would reset the usage if read
    (root / LEDGER).unlink()
    (root / LEDGER).symlink_to(outside)
    with pytest.raises(StorageUnavailable) as caught:
        await storage.save(new_key("b.txt"), chunks(b"y" * 500))
    assert not isinstance(caught.value, StorageFull)
    assert outside.read_text(encoding="ascii") == "0\n"  # neither read nor written
    assert (root / LEDGER).is_symlink()
    assert on_disk(root) == 900
    assert temp_files(root) == []


async def test_a_dangling_ledger_link_is_never_followed(root: Path, tmp_path: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    target = tmp_path / "created"
    (root / LEDGER).symlink_to(target)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert not target.exists()


async def test_a_planted_lock_link_is_never_followed(root: Path, tmp_path: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    outside = tmp_path / "outside"
    outside.write_bytes(b"keep")
    (root / LOCK).symlink_to(outside)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    dangling = tmp_path / "never-created"
    (root / LOCK).unlink()
    (root / LOCK).symlink_to(dangling)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("b.txt"), chunks(b"x"))
    assert outside.read_bytes() == b"keep"
    assert not dangling.exists()
    assert on_disk(root) == 0
    assert not (root / LEDGER).exists()


@pytest.mark.parametrize("name", [LEDGER, LOCK])
async def test_a_control_file_that_is_a_directory_fails_closed(root: Path, name: str) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    (root / name).mkdir()
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert on_disk(root) == 0


@pytest.mark.parametrize("name", [LEDGER, LOCK])
async def test_a_control_file_that_is_a_fifo_never_blocks(root: Path, name: str) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    os.mkfifo(root / name)
    with pytest.raises(StorageUnavailable):
        await asyncio.wait_for(storage.save(new_key("a.txt"), chunks(b"x")), timeout=10)


async def test_the_ledger_is_written_atomically(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x" * 10))
    rename = os.rename
    renames: list[tuple[str, str]] = []
    fsyncs: list[int] = []
    fsync = os.fsync

    def recording_rename(src: str, dst: str, **kwargs: int) -> None:
        renames.append((src, dst))
        rename(src, dst, **kwargs)

    def recording_fsync(fd: int) -> None:
        fsyncs.append(fd)
        fsync(fd)

    monkeypatch.setattr(os, "rename", recording_rename)
    monkeypatch.setattr(os, "fsync", recording_fsync)
    await storage.save(new_key("b.txt"), chunks(b"y" * 5))
    ledger_renames = [(s, d) for s, d in renames if d == LEDGER]
    assert len(ledger_renames) == 1
    assert ledger_renames[0][0].startswith(f"{LEDGER}.tmp-")
    assert len(fsyncs) >= 2  # the ledger's temporary file and the stored file
    assert ledger(root) == 15


async def test_a_ledger_that_cannot_be_written_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    rename = os.rename

    def refuse_ledger(src: str, dst: str, **kwargs: int) -> None:
        if dst == LEDGER:
            raise OSError("no space left")
        rename(src, dst, **kwargs)

    monkeypatch.setattr(os, "rename", refuse_ledger)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert root_files(root) == [LOCK]  # temp removed
    assert on_disk(root) == 0


async def test_racing_to_create_the_lock_file_is_retried(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """macOS may fail `O_CREAT | O_NOFOLLOW` with ENOENT while another process creates it."""
    storage = LocalStorage(root, quota_bytes=1000)
    real_open = os.open
    failures = [
        FileNotFoundError(2, "racing"),  # not there yet
        FileExistsError(17, "racing"),  # created by another process meanwhile
        FileNotFoundError(2, "racing"),  # and again, the macOS way
    ]

    def racing(path: str, flags: int, *args: object, **kwargs: object) -> int:
        if path == LOCK and failures:
            raise failures.pop(0)
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", racing)
    await storage.save(new_key("a.txt"), chunks(b"x"))
    assert failures == []
    assert ledger(root) == 1


async def test_a_lock_file_that_never_appears_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    real_open = os.open
    attempts = [0]

    def vanishing(path: str, flags: int, *args: object, **kwargs: object) -> int:
        if path == LOCK:
            attempts[0] += 1
            raise FileNotFoundError(2, "always gone")
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", vanishing)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert attempts[0] == 2 * storage_module._CREATE_ATTEMPTS  # bounded
    assert on_disk(root) == 0


# --------------------------------------------------------------------------- rescans


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\n",
        b"abc",
        b"-5\n",
        b"-0",
        b"1.5\n",
        b"1e3",
        b"12 34",
        b"+5",
        b" 5",
        b"\xff\xfe",
        b"9" * 30,
        b"\x00",
        "\uff15".encode(),
    ],
)
async def test_an_unusable_ledger_is_rebuilt_never_read_as_zero(root: Path, content: bytes) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x" * 600))
    (root / LEDGER).write_bytes(content)
    with pytest.raises(StorageFull):  # 600 + 500 > 1000: the usage was not taken as 0
        await storage.save(new_key("b.txt"), chunks(b"y" * 500))
    assert ledger(root) == 600
    await storage.save(new_key("c.txt"), chunks(b"z" * 400))
    assert ledger(root) == 1000 == on_disk(root)


async def test_a_deleted_ledger_forces_a_rescan(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x" * 600))
    (root / LEDGER).unlink()
    with pytest.raises(StorageFull):
        await storage.save(new_key("b.txt"), chunks(b"y" * 500))
    assert ledger(root) == 600


async def test_a_large_valid_ledger_is_believed(root: Path) -> None:
    """Over-counting is the safe direction: only a rescan lowers it."""
    storage = LocalStorage(root, quota_bytes=1000)
    (root / LEDGER).write_text("1000\n", encoding="ascii")
    with pytest.raises(StorageFull):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    (root / LEDGER).unlink()
    await storage.save(new_key("a.txt"), chunks(b"x"))
    assert ledger(root) == 1


async def test_the_rescan_counts_files_by_lstat_and_skips_control_files(
    root: Path, tmp_path: Path
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x" * 100))
    folder = root / key.partition("/")[0]
    outside = tmp_path / "big"
    outside.write_bytes(b"o" * 50_000)
    (folder / "link.txt").symlink_to(outside)  # a link: not followed, not counted
    (root / "linked-dir").symlink_to(tmp_path, target_is_directory=True)
    (folder / ".tmp-crashed").write_bytes(b"c" * 7)  # left by a crash: counted
    (root / "stray.bin").write_bytes(b"s" * 11)  # not FastStudio's, but under the root
    (root / "nested" / "deeper").mkdir(parents=True)
    (root / "nested" / "deeper" / "f").write_bytes(b"n" * 13)
    (root / f"{LEDGER}.tmp-0011223344556677").write_bytes(b"9" * 40_000)  # control files
    (root / ".faststudio-other").write_bytes(b"q" * 40_000)
    (root / LEDGER).unlink()
    await storage.save(new_key("b.txt"), chunks(b"b"))
    assert ledger(root) == 100 + 7 + 11 + 13 + 1


class _Listed:
    """What `os.scandir` returns, with the entries listed before anything vanished."""

    def __init__(self, entries: list[os.DirEntry[str]]) -> None:
        self.entries = entries

    def __enter__(self) -> Iterator[os.DirEntry[str]]:
        return iter(self.entries)

    def __exit__(self, *exc: object) -> None:
        return None


async def test_entries_vanishing_during_a_rescan_are_skipped(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    gone = new_key("gone.txt")
    await storage.save(gone, chunks(b"g" * 10))
    (root / "stray.bin").write_bytes(b"s" * 20)
    (root / LEDGER).unlink()
    real_scandir = os.scandir

    def vanishing(fd: int) -> _Listed:
        with real_scandir(fd) as found:
            entries = list(found)
        if (root / "stray.bin").exists():  # the root: listed, then two entries vanish
            (root / "stray.bin").unlink()
            (root / gone).unlink()
            (root / gone).parent.rmdir()
        return _Listed(entries)

    monkeypatch.setattr(os, "scandir", vanishing)
    await storage.save(new_key("b.txt"), chunks(b"b"))
    assert ledger(root) == 1


# --------------------------------------------------------------------------- the lock


async def test_a_busy_lock_is_refused_after_the_bounded_retry(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 0.3)
    key = new_key("a.txt")
    with held_lock(root):
        started = time.monotonic()
        with pytest.raises(StorageUnavailable) as caught:
            await storage.save(key, chunks(b"x" * 10))
        elapsed = time.monotonic() - started
    assert not isinstance(caught.value, StorageFull)
    assert 0.3 <= elapsed < 5
    assert not (root / key).exists()
    assert temp_files(root) == []
    await storage.save(key, chunks(b"x" * 10))  # free again
    assert ledger(root) == 10


async def test_a_lock_freed_within_the_retry_is_taken(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 10.0)
    with contextlib.ExitStack() as stack:
        stack.enter_context(held_lock(root))
        task = asyncio.create_task(storage.save(new_key("a.txt"), chunks(b"x" * 10)))
        await asyncio.sleep(0.2)
        assert not task.done()
        stack.close()
        await asyncio.wait_for(task, timeout=10)
    assert ledger(root) == 10


async def test_cancelled_while_waiting_for_the_lock_reserves_nothing(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    quota = storage._quota
    assert quota is not None
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 10.0)
    finished = threading.Event()
    reserve = quota._reserve

    def tracked(reservation: object, size: int) -> None:
        try:
            reserve(reservation, size)  # type: ignore[arg-type]
        finally:
            finished.set()

    monkeypatch.setattr(quota, "_reserve", tracked)
    with contextlib.ExitStack() as stack:
        stack.enter_context(held_lock(root))
        task = asyncio.create_task(storage.save(new_key("a.txt"), chunks(b"x" * 10)))
        await asyncio.sleep(0.2)  # its reservation is retrying the lock in a thread
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert await asyncio.to_thread(finished.wait, 10)  # the thread ran after the lock was freed
    assert on_disk(root) == 0
    assert not (root / LEDGER).exists()  # the late reservation saw it was given back
    await storage.save(new_key("b.txt"), chunks(b"y" * 3))
    assert ledger(root) == 3


async def test_giving_back_under_a_busy_lock_keeps_the_original_error(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 0.2)
    stack = contextlib.ExitStack()

    async def failing() -> AsyncIterator[bytes]:
        yield b"x" * 100
        stack.enter_context(held_lock(root))  # another process takes the lock meanwhile
        raise BoomError

    with stack, pytest.raises(BoomError):
        await storage.save(new_key("a.txt"), failing())
    assert ledger(root) == 100  # left over-counted: the safe direction
    assert on_disk(root) == 0
    (root / LEDGER).unlink()  # a rescan corrects it
    await storage.save(new_key("b.txt"), chunks(b"y"))
    assert ledger(root) == 1


async def test_a_lock_that_flock_cannot_take_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    quota = storage._quota
    assert quota is not None

    class NoFlock:
        LOCK_EX, LOCK_NB = 2, 4

        @staticmethod
        def flock(fd: int, operation: int) -> None:
            raise OSError(45, "Operation not supported")

    monkeypatch.setattr(quota, "_fcntl", NoFlock)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert on_disk(root) == 0


async def test_a_ledger_that_cannot_be_read_fails_closed(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x"))

    def failing_read(fd: int, size: int) -> bytes:
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(os, "read", failing_read)
    with pytest.raises(StorageUnavailable):
        await storage.save(new_key("b.txt"), chunks(b"y"))
    monkeypatch.undo()
    assert ledger(root) == 1 == on_disk(root)


# The races between a cancelled save's commit and its give-back, one order at a time.


def test_a_commit_after_the_give_back_renames_nothing(root: Path) -> None:
    quota = LocalStorage(root, quota_bytes=1000)._quota
    assert quota is not None
    reservation = quota.begin("d", "t")
    quota._release(reservation)  # nothing reserved: closed without the lock
    renamed: list[bool] = []
    quota.commit(reservation, lambda: renamed.append(True))
    assert renamed == []


def test_a_give_back_after_the_commit_changes_nothing(root: Path) -> None:
    quota = LocalStorage(root, quota_bytes=1000)._quota
    assert quota is not None
    reservation = quota.begin("d", "t")
    quota._reserve(reservation, 10)
    quota.commit(reservation, lambda: None)
    quota._release(reservation)
    assert ledger(root) == 10  # the committed file stays counted


def test_a_commit_while_the_give_back_waits_for_the_lock(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quota = LocalStorage(root, quota_bytes=1000)._quota
    assert quota is not None
    reservation = quota.begin("d", "t")
    quota._reserve(reservation, 10)
    flock = quota._flock
    first = [True]

    def commit_meanwhile(fd: int) -> None:
        if first[0]:  # the give-back's lock: the cancelled save's rename finishes first
            first[0] = False
            quota.commit(reservation, lambda: None)
        flock(fd)

    monkeypatch.setattr(quota, "_flock", commit_meanwhile)
    quota._release(reservation)
    assert ledger(root) == 10  # not given back: the file was renamed into place


async def test_a_too_deep_tree_fails_the_rescan_closed(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    deep = root
    for _ in range(storage_module._MAX_SCAN_DEPTH + 1):
        deep /= "d"
    deep.mkdir(parents=True)
    with pytest.raises(StorageUnavailable) as caught:
        await storage.save(new_key("a.txt"), chunks(b"x"))
    assert not isinstance(caught.value, StorageFull)
    assert temp_files(root) == []


async def test_a_tree_at_the_depth_cap_is_counted(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    deep = root
    for _ in range(storage_module._MAX_SCAN_DEPTH):
        deep /= "d"
    deep.mkdir(parents=True)
    (deep / "f").write_bytes(b"f" * 9)
    await storage.save(new_key("a.txt"), chunks(b"x"))
    assert ledger(root) == 10


# The event loop never waits for a lock that a worker thread holds across I/O.


async def _max_tick_gap(work: Callable[[], Awaitable[object]]) -> float:
    """The longest the loop went without running a 5 ms ticker while `work` ran."""
    gaps: list[float] = []
    stop = asyncio.Event()

    async def ticker() -> None:
        last = time.monotonic()
        while not stop.is_set():
            await asyncio.sleep(0.005)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    task = asyncio.create_task(ticker())
    try:
        await work()
    finally:
        stop.set()
        await task
    return max(gaps)


async def test_the_loop_keeps_running_during_a_slow_rescan(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    await storage.save(new_key("a.txt"), chunks(b"x"))
    tree_size = storage_module._tree_size
    scanning = threading.Event()

    def slow_tree_size(*args: Any) -> int:
        scanning.set()
        time.sleep(0.5)  # a large root: the lock is held all along
        return tree_size(*args)

    monkeypatch.setattr(storage_module, "_tree_size", slow_tree_size)
    (root / LEDGER).unlink()

    async def two_saves() -> None:
        first = asyncio.create_task(storage.save(new_key("b.txt"), chunks(b"y")))
        await asyncio.to_thread(scanning.wait, 10)
        # Starting another save (its reservation is registered on the loop) and
        # failing one (its give-back error path runs on the loop) must not wait.
        second = asyncio.create_task(storage.save(new_key("c.txt"), chunks(b"z")))
        await asyncio.gather(first, second)

    # A loop blocked on the rescan's lock would miss its ticks for the 0.5 s sleep.
    assert await _max_tick_gap(two_saves) < 0.4
    assert ledger(root) == 3


async def test_the_give_back_error_path_never_waits_for_the_io_lock(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    quota = LocalStorage(root, quota_bytes=10**6)._quota
    assert quota is not None
    reservation = quota.begin("d", "t")

    def failing(reservation: object) -> None:
        raise StorageUnavailable

    monkeypatch.setattr(quota, "_release", failing)
    held, done = threading.Event(), threading.Event()

    def hold() -> None:
        with quota._state:  # a worker in the middle of an fsync or a rescan
            held.set()
            done.wait(10)  # released only after the measurement below

    holder = threading.Thread(target=hold)
    holder.start()
    try:
        held.wait(10)
        started = time.monotonic()
        await quota.release(reservation)
        other = quota.begin("d", "u")
        elapsed = time.monotonic() - started
    finally:
        done.set()
        holder.join()
    assert elapsed < 5.0  # waiting for `_state` would last the holder's whole 10 s
    assert reservation.closed
    assert quota._open == {other}


async def test_a_save_cancelled_while_opening_its_file_is_given_back(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    quota = storage._quota
    assert quota is not None
    real_open = os.open
    opening, go = threading.Event(), threading.Event()

    def slow_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if isinstance(path, str) and path.startswith(".tmp-"):
            opening.set()
            go.wait(10)
            raise OSError(5, "never opened")  # creates nothing
        return real_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", slow_open)
    task = asyncio.create_task(storage.save(new_key("a.txt"), chunks(b"x")))
    await asyncio.to_thread(opening.wait, 10)
    task.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    assert not task.done()  # the cancellation waits for the open in flight
    go.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert quota._open == set()
    assert on_disk(root) == 0


async def test_a_rename_is_never_missed_by_another_process_rescanning(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rename into place runs under the cross-process lock, like a reservation."""
    storage = LocalStorage(root, quota_bytes=10**6)
    quota = storage._quota
    assert quota is not None
    seen: list[bool] = []
    commit = quota.commit

    def checking(reservation: Any, rename: Callable[[], None]) -> None:
        def locked_rename() -> None:
            fcntl = storage_module._FCNTL
            assert fcntl is not None
            fd = os.open(root / LOCK, os.O_RDWR)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    seen.append(True)  # held by the commit: a rescan would wait
                else:
                    seen.append(False)
            finally:
                os.close(fd)
            rename()

        commit(reservation, locked_rename)

    monkeypatch.setattr(quota, "commit", checking)
    await storage.save(new_key("a.txt"), chunks(b"x"))
    assert seen == [True]


# --------------------------------------------------------------------------- processes


def _spawn(*argv: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-m", "tests.unit.security._quota_worker", *argv],
        cwd=REPO,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _wait_for_files(
    barrier: Path, pattern: str, count: int, workers: list[subprocess.Popen[str]]
) -> None:
    deadline = time.monotonic() + 120
    while len(list(barrier.glob(pattern))) < count:
        if time.monotonic() > deadline:
            pytest.fail(f"the workers did not reach {pattern!r} in time")
        for worker in workers:
            if worker.poll() is not None:
                pytest.fail(f"a worker exited early: {worker.communicate()[1]}")
        time.sleep(0.01)


def _finish(workers: list[subprocess.Popen[str]]) -> list[dict[str, int]]:
    reports: list[dict[str, int]] = []
    try:
        for worker in workers:
            out, err = worker.communicate(timeout=120)
            assert worker.returncode == 0, err
            reports.append(json.loads(out.strip().splitlines()[-1]))
    finally:
        for worker in workers:
            if worker.poll() is None:
                worker.kill()
            worker.communicate()  # reap, close the pipes
    return reports


def test_several_processes_never_pass_the_quota(tmp_path: Path) -> None:
    root = tmp_path / "files"
    root.mkdir()
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    processes, uploads, size = 4, 4, 3 * _CHUNK_SIZE + 4321
    quota = 7 * size + 12_345  # room for 7 of the 16 uploads
    (root / LEDGER).write_text("0\n", encoding="ascii")  # no rescan is needed
    workers = [
        _spawn("race", str(root), str(quota), str(barrier), str(uploads), str(size))
        for _ in range(processes)
    ]
    peak = [0]
    stop = threading.Event()

    def watch() -> None:  # the bytes on disk, sampled while the uploads run
        while not stop.is_set():
            with contextlib.suppress(OSError):  # files come and go while scanning
                peak[0] = max(peak[0], stored_bytes(root))
            time.sleep(0.002)

    watcher = threading.Thread(target=watch)
    try:
        _wait_for_files(barrier, "ready-*", processes, workers)
        watcher.start()
        (barrier / "start").touch()
        reports = _finish(workers)
    finally:
        stop.set()
        if watcher.is_alive():
            watcher.join()
        for worker in workers:
            if worker.poll() is None:  # pragma: no cover - only on a failed wait
                worker.kill()
                worker.communicate()
    saved = sum(r["saved"] for r in reports)
    full = sum(r["full"] for r in reports)
    assert saved + full == processes * uploads
    assert full > 0  # the quota was really reached
    assert peak[0] <= quota
    assert on_disk(root) == saved * size == ledger(root) <= quota  # exact: no rescan
    assert temp_files(root) == []


def test_after_a_rescan_the_usage_is_under_by_at_most_one_piece_per_upload(
    tmp_path: Path,
) -> None:
    root = tmp_path / "files"
    root.mkdir()
    barrier = tmp_path / "barrier"
    barrier.mkdir()
    processes, uploads, pieces = 2, 2, 5
    in_flight = processes * uploads
    quota = 10**9
    workers = [
        _spawn("hold", str(root), str(quota), str(barrier), str(uploads), str(pieces))
        for _ in range(processes)
    ]
    try:
        _wait_for_files(barrier, "ready-*", processes, workers)
        (barrier / "start").touch()
        _wait_for_files(barrier, "held-*", in_flight, workers)
        # Each upload reserved HELD_PIECE pieces and wrote one fewer.
        assert ledger(root) == in_flight * HELD_PIECE * _CHUNK_SIZE
        assert on_disk(root) == in_flight * (HELD_PIECE - 1) * _CHUNK_SIZE
        (root / LEDGER).unlink()
        asyncio.run(LocalStorage(root, quota_bytes=quota).save(new_key("a.txt"), chunks(b"a")))
        rescanned = ledger(root)
        true_usage = in_flight * HELD_PIECE * _CHUNK_SIZE + 1  # reserved by all, plus ours
        assert 0 <= true_usage - rescanned <= in_flight * _CHUNK_SIZE
        (barrier / "go").touch()
        reports = _finish(workers)
    finally:
        (barrier / "go").touch()
        for worker in workers:
            if worker.poll() is None:  # pragma: no cover - only on a failed wait
                worker.kill()
                worker.communicate()
    assert sum(r["saved"] for r in reports) == in_flight
    final = on_disk(root)
    assert final == in_flight * pieces * _CHUNK_SIZE + 1
    # Until the next rescan: under by the held pieces, one per upload in flight.
    assert 0 <= final - ledger(root) <= in_flight * _CHUNK_SIZE
