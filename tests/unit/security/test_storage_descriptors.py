"""LocalStorage closes a descriptor only after the worker thread using it is done.

Cancelling an ``await`` on a worker thread does not stop a system call that
has started. These tests hold one worker call on an event, cancel the caller,
and check that no descriptor the call uses is closed until the call is done,
that each is closed exactly once, and that a descriptor returned after the
cancellation is closed rather than left open. With an upload quota on, a
cancelled save also ends only once its reservation is given back: no
reservation, temporary file or ledger difference is left behind.
"""

from __future__ import annotations

import asyncio
import errno
import gc
import logging
import os
import threading
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any, TypeVar

import pytest

import faststudio.storage as storage_module
from faststudio._files import new_key
from faststudio.storage import LocalStorage

_T = TypeVar("_T")


_QUOTA = 10**6
_LEDGER = ".faststudio-usage"


@pytest.fixture(params=["dir_fd", "dir_fd+quota", "paths"])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    found = LocalStorage(root, quota_bytes=_QUOTA if request.param == "dir_fd+quota" else None)
    found._dir_fd = request.param != "paths"  # the fallback is what Windows uses
    return found


@pytest.fixture(params=["plain", "quota"])
def dir_fd_storage(request: pytest.FixtureRequest, tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    found = LocalStorage(root, quota_bytes=_QUOTA if request.param == "quota" else None)
    found._dir_fd = True
    return found


@pytest.fixture
def quota_storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    return LocalStorage(root, quota_bytes=_QUOTA)


class _Held:
    """Holds the first matching worker call until released; records descriptor closes."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.started = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()
        self.running = False
        self.worker: int | None = None
        self.args: tuple[Any, ...] = ()
        self.kwargs: dict[str, Any] = {}
        self.result: object = None
        self.closes: list[tuple[int, bool]] = []
        self.loop_thread = threading.get_ident()
        real_close = os.close

        def close(fd: int) -> None:
            # Numbers are reused: count closes from the start, made outside the held call;
            # once it is done, only the caller's (the quota's own threads reuse numbers too).
            thread = threading.get_ident()
            outside = self.started.is_set() and thread != self.worker
            if outside and (self.running or thread == self.loop_thread):
                self.closes.append((fd, self.running))
            real_close(fd)

        monkeypatch.setattr(os, "close", close)

    def wrap(
        self, func: Callable[..., _T], match: Callable[..., bool] = lambda *_, **__: True
    ) -> Callable[..., _T]:
        def held(*args: Any, **kwargs: Any) -> _T:
            if self.started.is_set() or not match(*args, **kwargs):
                return func(*args, **kwargs)
            self.args, self.kwargs, self.running = args, kwargs, True
            self.worker = threading.get_ident()
            self.started.set()
            try:
                assert self.release.wait(10), "never released"
                result = func(*args, **kwargs)
                self.result = result
                return result
            finally:
                self.running = False
                self.finished.set()

        return held

    async def wait_started(self) -> None:
        assert await asyncio.to_thread(self.started.wait, 10), "the worker call never started"

    async def wait_finished(self) -> None:
        assert await asyncio.to_thread(self.finished.wait, 10), "the worker call never finished"

    def closes_of(self, fd: object) -> list[bool]:
        """Whether the held call was still running, for each close of `fd`."""
        return [running for closed, running in self.closes if closed == fd]


async def _cancel(task: asyncio.Task[Any]) -> None:
    """Cancel `task` twice (anyio re-sends cancellations) and let it react."""
    task.cancel()
    for _ in range(10):
        await asyncio.sleep(0)
    task.cancel()
    for _ in range(10):
        await asyncio.sleep(0)


async def _one_then_wait(data: bytes) -> AsyncIterator[bytes]:
    yield data
    await asyncio.Event().wait()


async def _one(data: bytes) -> AsyncIterator[bytes]:
    yield data


async def _next(chunks: AsyncIterator[bytes]) -> bytes:
    return await anext(chunks)


def _files(storage: LocalStorage) -> list[Path]:
    """Files under the root, without the quota's root-level control files."""
    root = storage._root
    return [
        path
        for path in root.rglob("*")
        if path.is_file() and not (path.parent == root and path.name.startswith(".faststudio-"))
    ]


def _ledger(storage: LocalStorage) -> int:
    ledger = storage._root / _LEDGER
    return int(ledger.read_text(encoding="ascii")) if ledger.exists() else 0


def _assert_accounted(storage: LocalStorage) -> None:
    """No temporary file remains; with a quota, no reservation and an exact ledger."""
    files = _files(storage)
    assert [path for path in files if path.name.startswith(".")] == []
    quota = storage._quota
    if quota is None or not storage._dir_fd:
        return
    assert quota._open == set()
    assert _ledger(storage) == sum(path.lstat().st_size for path in files)


@pytest.mark.parametrize("step", ["write", "fsync"])
async def test_a_cancelled_save_closes_the_file_only_after_the_worker_is_done(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    held = _Held(monkeypatch)
    if step == "write":
        monkeypatch.setattr(storage_module, "_write_all", held.wrap(storage_module._write_all))
        chunks = _one_then_wait(b"late bytes")
    else:
        data = b"late bytes"  # the quota's ledger fsyncs too: match the stored file by size
        stored = held.wrap(os.fsync, lambda fd: os.fstat(fd).st_size == len(data))
        monkeypatch.setattr(os, "fsync", stored)
        chunks = _one(data)
    task = asyncio.create_task(storage.save(new_key("a.txt"), chunks))
    await held.wait_started()
    fd = held.args[0]
    await _cancel(task)
    other = tmp_path / "other.txt"
    other_fd = os.open(other, os.O_WRONLY | os.O_CREAT, 0o600)  # takes the lowest free number
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    os.close(other_fd)
    assert held.closes_of(fd) == [False]  # once, after the call was done
    assert other.read_bytes() == b""
    assert _files(storage) == []
    _assert_accounted(storage)


async def test_a_cancelled_rename_keeps_the_directory_open_until_the_worker_is_done(
    dir_fd_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = dir_fd_storage
    held = _Held(monkeypatch)
    # The quota's ledger is renamed into place too: hold the stored file's rename.
    stored = held.wrap(os.rename, lambda _src, dst, **_: dst != _LEDGER)
    monkeypatch.setattr(os, "rename", stored)
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
    await held.wait_started()
    dir_fd = held.kwargs["src_dir_fd"]
    await _cancel(task)
    assert not task.done()  # with a quota, the rename runs in its commit
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    assert held.closes_of(dir_fd) == [False]
    assert len(_files(storage)) == 1  # renamed before the cancellation took effect: kept
    _assert_accounted(storage)  # and counted


async def test_a_cancelled_temporary_open_closes_what_it_opened(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _Held(monkeypatch)
    temporary = held.wrap(os.open, lambda _path, flags, *_, **__: bool(flags & os.O_EXCL))
    monkeypatch.setattr(os, "open", temporary)
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
    await held.wait_started()
    dir_fd = held.kwargs.get("dir_fd")
    await _cancel(task)
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    if dir_fd is not None:
        assert held.closes_of(dir_fd) == [False]
    assert isinstance(held.result, int)
    assert held.closes_of(held.result) == [False]
    assert _files(storage) == []  # the temporary file is removed once it exists
    _assert_accounted(storage)  # and its reservation is given back


async def test_a_failing_close_of_a_late_temporary_file_still_removes_it(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    held = _Held(monkeypatch)
    temporary = held.wrap(os.open, lambda _path, flags, *_, **__: bool(flags & os.O_EXCL))
    monkeypatch.setattr(os, "open", temporary)
    recorded_close = os.close

    def failing_close(fd: int) -> None:
        recorded_close(fd)
        if fd == held.result:
            raise OSError(errno.EIO, "close failed")

    monkeypatch.setattr(os, "close", failing_close)
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
    await held.wait_started()
    await _cancel(task)
    held.release.set()
    with pytest.raises(asyncio.CancelledError):  # the cleanup error never replaces it
        await task
    await held.wait_finished()
    assert task.cancelled()
    assert held.closes_of(held.result) == [False]
    assert _files(storage) == []
    _assert_accounted(storage)


@pytest.mark.parametrize("ending", ["cancel", "timeout"])
async def test_a_failing_cleanup_never_replaces_the_cancellation(ending: str) -> None:
    started, release = threading.Event(), threading.Event()
    discarded: list[int] = []
    scopes: list[asyncio.Timeout] = []

    def call() -> int:
        started.set()
        assert release.wait(10), "never released"
        return 7

    def discard(value: int) -> None:
        discarded.append(value)
        raise PermissionError(errno.EACCES, "cleanup refused")

    async def run() -> int:
        async with asyncio.timeout(None) as scope:
            scopes.append(scope)
            return await storage_module._in_thread(call, discard=discard)

    task = asyncio.create_task(run())
    assert await asyncio.to_thread(started.wait, 10), "the worker call never started"
    if ending == "cancel":
        await _cancel(task)
    else:
        scopes[0].reschedule(asyncio.get_running_loop().time())
        for _ in range(10):
            await asyncio.sleep(0)
    release.set()
    if ending == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await task
        assert task.cancelled()
    else:
        with pytest.raises(TimeoutError):
            await task
    assert discarded == [7]


async def test_a_cancelled_directory_open_closes_what_it_opened(
    dir_fd_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = dir_fd_storage
    held = _Held(monkeypatch)
    monkeypatch.setattr(storage, "_open_dir", held.wrap(storage._open_dir))
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
    await held.wait_started()
    await _cancel(task)
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    assert isinstance(held.result, int)
    assert held.closes_of(held.result) == [False]
    _assert_accounted(storage)


@pytest.mark.parametrize("outcome", ["opened", "missing"])
async def test_a_cancelled_open_closes_what_it_opened(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    key = new_key("a.txt")
    if outcome == "opened":
        await storage.save(key, _one(b"1"))
    held = _Held(monkeypatch)
    monkeypatch.setattr(storage, "_open_file", held.wrap(storage._open_file))
    task = asyncio.create_task(storage.open(key))
    await held.wait_started()
    await _cancel(task)
    held.release.set()
    with pytest.raises(asyncio.CancelledError):  # a missing file is not reported after a cancel
        await task
    await held.wait_finished()
    if outcome == "opened":
        assert isinstance(held.result, int)
        assert held.closes_of(held.result) == [False]
    else:
        assert held.result is None


async def test_a_cancelled_read_closes_the_file_only_after_the_worker_is_done(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    key = new_key("a.txt")
    await storage.save(key, _one(b"stored"))
    chunks = await storage.open(key)
    assert isinstance(chunks, storage_module._Chunks)
    fd = chunks._fd
    held = _Held(monkeypatch)
    monkeypatch.setattr(os, "read", held.wrap(os.read, lambda read_fd, _size: read_fd == fd))
    task = asyncio.create_task(_next(chunks))
    await held.wait_started()
    await _cancel(task)
    other = tmp_path / "other.txt"
    other.write_bytes(b"0123456789")
    other_fd = os.open(other, os.O_RDONLY)  # takes the lowest free number
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    try:
        assert os.read(other_fd, 100) == b"0123456789"  # nothing was read from it
    finally:
        os.close(other_fd)
    assert held.closes_of(fd) == [False]
    assert chunks._fd is None
    assert [chunk async for chunk in chunks] == []


async def test_closing_the_chunks_during_a_read_waits_for_the_read(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = new_key("a.txt")
    await storage.save(key, _one(b"stored"))
    chunks = await storage.open(key)
    assert isinstance(chunks, storage_module._Chunks)
    fd = chunks._fd
    held = _Held(monkeypatch)
    monkeypatch.setattr(os, "read", held.wrap(os.read, lambda read_fd, _size: read_fd == fd))
    task = asyncio.create_task(_next(chunks))
    await held.wait_started()
    await chunks.aclose()
    assert held.closes_of(fd) == []  # still being read
    held.release.set()
    with pytest.raises(StopAsyncIteration):  # closed: the chunk read meanwhile is dropped
        await task
    await held.wait_finished()
    assert held.closes_of(fd) == [False]
    assert chunks._fd is None


# ----------------------------------------------------------------------------- the upload quota


async def test_a_save_cancelled_during_its_reservation_ends_after_the_give_back(
    quota_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = quota_storage
    quota = storage._quota
    assert quota is not None
    held = _Held(monkeypatch)
    monkeypatch.setattr(quota, "_write", held.wrap(quota._write))  # the reservation's ledger
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one_then_wait(b"x" * 10)))
    await held.wait_started()
    await _cancel(task)
    assert not task.done()  # the give-back waits for the reservation in flight
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    await held.wait_finished()
    assert _files(storage) == []
    assert _ledger(storage) == 0
    _assert_accounted(storage)


async def test_a_give_back_is_finished_before_a_cancelled_save_ends(
    quota_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = quota_storage
    quota = storage._quota
    assert quota is not None

    async def failing() -> AsyncIterator[bytes]:
        yield b"x" * 10
        raise ValueError

    held = _Held(monkeypatch)
    give_back = held.wrap(quota._write, lambda _root_fd, usage: usage == 0)
    monkeypatch.setattr(quota, "_write", give_back)
    task = asyncio.create_task(storage.save(new_key("a.txt"), failing()))
    await held.wait_started()
    await _cancel(task)
    assert not task.done()  # never detached: the save ends with its reservation given back
    held.release.set()
    with pytest.raises(asyncio.CancelledError):  # the cancellation still propagates
        await task
    assert task.cancelled()
    await held.wait_finished()
    assert _ledger(storage) == 0
    _assert_accounted(storage)


async def test_a_cancelled_delete_ends_after_the_ledger_is_lowered(
    quota_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = quota_storage
    quota = storage._quota
    assert quota is not None
    key = new_key("a.txt")
    await storage.save(key, _one(b"x" * 10))
    assert _ledger(storage) == 10
    held = _Held(monkeypatch)
    lowered = held.wrap(quota._write, lambda _root_fd, usage: usage == 0)
    monkeypatch.setattr(quota, "_write", lowered)
    task = asyncio.create_task(storage.delete(key))
    await held.wait_started()
    await _cancel(task)
    assert not task.done()
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    assert _files(storage) == []
    assert _ledger(storage) == 0
    _assert_accounted(storage)


async def test_a_save_cancelled_during_its_temporary_open_waits_for_the_give_back(
    quota_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = quota_storage
    quota = storage._quota
    assert quota is not None
    locked, unlock = threading.Event(), threading.Event()

    def hold_state() -> None:  # a worker in the middle of a rescan or an fsync
        with quota._state:
            locked.set()
            assert unlock.wait(10), "never unlocked"

    holder = threading.Thread(target=hold_state)
    holder.start()
    try:
        assert await asyncio.to_thread(locked.wait, 10)
        held = _Held(monkeypatch)
        temporary = held.wrap(os.open, lambda _path, flags, *_, **__: bool(flags & os.O_EXCL))
        monkeypatch.setattr(os, "open", temporary)
        task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
        await held.wait_started()
        task.cancel()
        held.release.set()
        await held.wait_finished()
        await _cancel(task)  # cancelled again while the give-back waits for `_state`
        assert not task.done()  # never detached: the save waits for its give-back
    finally:
        unlock.set()
        await asyncio.to_thread(holder.join, 10)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert task.cancelled()
    assert _files(storage) == []
    _assert_accounted(storage)


async def test_a_give_back_error_after_a_cancellation_is_logged_not_lost(
    caplog: pytest.LogCaptureFixture,
) -> None:
    loop = asyncio.get_running_loop()
    unhandled: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
    started, go = asyncio.Event(), asyncio.Event()

    async def give_back() -> None:
        started.set()
        await go.wait()
        raise RuntimeError("/srv/host/secret-path")  # host text: never logged

    try:
        task = asyncio.create_task(storage_module._run_to_end(give_back()))
        await started.wait()
        await _cancel(task)
        assert not task.done()
        with caplog.at_level(logging.ERROR, logger="faststudio"):
            go.set()
            with pytest.raises(asyncio.CancelledError):  # the cancellation still wins
                await task
        del task
        gc.collect()
        for _ in range(3):
            await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert unhandled == []  # retrieved: no "Task exception was never retrieved"
    records = [r for r in caplog.records if r.name == "faststudio"]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "RuntimeError" in message
    assert "secret" not in message
    assert records[0].exc_info is None
