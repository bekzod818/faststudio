"""LocalStorage closes a descriptor only after the worker thread using it is done.

Cancelling an ``await`` on a worker thread does not stop a system call that
has started. These tests hold one worker call on an event, cancel the caller,
and check that no descriptor the call uses is closed until the call is done,
that each is closed exactly once, and that a descriptor returned after the
cancellation is closed rather than left open.
"""

from __future__ import annotations

import asyncio
import errno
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


@pytest.fixture(params=["dir_fd", "paths"])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    found = LocalStorage(root)
    found._dir_fd = request.param == "dir_fd"  # the fallback is what Windows uses
    return found


@pytest.fixture
def dir_fd_storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    found = LocalStorage(root)
    found._dir_fd = True
    return found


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
        real_close = os.close

        def close(fd: int) -> None:
            # Numbers are reused: count closes from the start, made outside the held call.
            if self.started.is_set() and threading.get_ident() != self.worker:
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
    return [path for path in storage._root.rglob("*") if path.is_file()]


@pytest.mark.parametrize("step", ["write", "fsync"])
async def test_a_cancelled_save_closes_the_file_only_after_the_worker_is_done(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str
) -> None:
    held = _Held(monkeypatch)
    if step == "write":
        monkeypatch.setattr(storage_module, "_write_all", held.wrap(storage_module._write_all))
        chunks = _one_then_wait(b"late bytes")
    else:
        monkeypatch.setattr(os, "fsync", held.wrap(os.fsync))
        chunks = _one(b"late bytes")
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


async def test_a_cancelled_rename_keeps_the_directory_open_until_the_worker_is_done(
    dir_fd_storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = dir_fd_storage
    held = _Held(monkeypatch)
    monkeypatch.setattr(os, "rename", held.wrap(os.rename))
    task = asyncio.create_task(storage.save(new_key("a.txt"), _one(b"1")))
    await held.wait_started()
    dir_fd = held.kwargs["src_dir_fd"]
    await _cancel(task)
    held.release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    await held.wait_finished()
    assert held.closes_of(dir_fd) == [False]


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
