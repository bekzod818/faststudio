"""`LocalStorage(quota_bytes=)`: options, reservations, delete, keys (ADR-0031 §4, #138).

The ledger's integrity, the lock and several processes are tested in
`tests/unit/security/test_upload_quota_integrity.py`.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import stat
import threading
from collections.abc import AsyncIterator, Iterator
from pathlib import Path

import pytest

import faststudio.storage as storage_module
from faststudio import ConfigurationError
from faststudio._files import new_key
from faststudio.exceptions import FastStudioError
from faststudio.storage import (
    _CHUNK_SIZE,
    LocalStorage,
    StorageFull,
    StorageUnavailable,
)

LEDGER = ".faststudio-usage"
LOCK = ".faststudio-quota.lock"


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "files"
    folder.mkdir()
    return folder


def ledger(root: Path) -> int:
    return int((root / LEDGER).read_text(encoding="ascii"))


def on_disk(root: Path) -> int:
    """Bytes of the regular files under `root`, without the root-level control files."""
    total = 0
    for path in root.rglob("*"):
        if path.parent == root and path.name.startswith(".faststudio-"):
            continue
        info = path.lstat()
        if stat.S_ISREG(info.st_mode):
            total += info.st_size
    return total


def dot_files(root: Path) -> list[str]:
    return sorted(p.name for p in root.iterdir() if p.name.startswith("."))


def temp_files(root: Path) -> list[Path]:
    return list(root.glob("*/.tmp-*"))


async def chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


class BoomError(Exception):
    pass


# --------------------------------------------------------------------------- options


@pytest.mark.parametrize("value", [0, -1, True, False, 1.5, "10", b"10", 2.0])
def test_quota_must_be_a_positive_integer(root: Path, value: object) -> None:
    with pytest.raises(ConfigurationError, match="quota_bytes must be a positive integer"):
        LocalStorage(root, quota_bytes=value)  # type: ignore[arg-type]


def test_quota_is_optional_and_keyword_only(root: Path) -> None:
    assert LocalStorage(root)._quota is None
    assert LocalStorage(root, quota_bytes=None)._quota is None
    assert LocalStorage(root, quota_bytes=1)._quota is not None
    with pytest.raises(TypeError):
        LocalStorage(root, 10)  # type: ignore[call-arg]


def test_repr_names_the_quota_only_when_set(root: Path) -> None:
    assert repr(LocalStorage(root)) == f"LocalStorage({os.fspath(root.resolve())!r})"
    assert repr(LocalStorage(root, quota_bytes=5)) == (
        f"LocalStorage({os.fspath(root.resolve())!r}, quota_bytes=5)"
    )


def test_creating_a_storage_with_a_quota_touches_nothing(root: Path) -> None:
    LocalStorage(root, quota_bytes=10)
    assert list(root.iterdir()) == []


def test_storage_full_is_a_storage_unavailable() -> None:
    assert issubclass(StorageFull, StorageUnavailable)
    assert issubclass(StorageFull, FastStudioError)
    assert "StorageFull" in storage_module.__all__
    with pytest.raises(StorageUnavailable) as caught:  # an existing handler still catches it
        raise StorageFull
    assert isinstance(caught.value, StorageFull)


def test_without_fcntl_a_quota_is_a_configuration_error(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_module, "_FCNTL", None)
    with pytest.raises(ConfigurationError, match="quota_bytes needs"):
        LocalStorage(root, quota_bytes=10)
    LocalStorage(root)  # no quota: fine, as in 1.0


def test_without_dir_fd_calls_a_quota_is_a_configuration_error(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(storage_module, "_DIR_FD", False)
    with pytest.raises(ConfigurationError, match="quota_bytes needs"):
        LocalStorage(root, quota_bytes=10)
    LocalStorage(root)


def test_the_lock_is_tried_for_two_seconds() -> None:
    assert storage_module._LOCK_TIMEOUT == 2.0


# --------------------------------------------------------------------------- without a quota


async def test_without_a_quota_no_control_file_is_created(root: Path) -> None:
    storage = LocalStorage(root)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x" * (_CHUNK_SIZE * 3)))
    await storage.delete(key)
    await storage.save(new_key("b.txt"), chunks(b"y"))
    assert dot_files(root) == []


# --------------------------------------------------------------------------- reservations


async def test_saves_are_counted(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    await storage.save(new_key("a.txt"), chunks(b"x" * 100))
    assert ledger(root) == 100
    await storage.save(new_key("b.txt"), chunks(b"y" * 30, b"y" * 20))
    assert ledger(root) == 150 == on_disk(root)
    for name in (LEDGER, LOCK):
        assert stat.S_IMODE((root / name).stat().st_mode) == 0o600


async def test_an_empty_file_reserves_nothing(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10)
    await storage.save(new_key("a.txt"), chunks())
    await storage.save(new_key("b.txt"), chunks(b""))
    assert not (root / LEDGER).exists()  # nothing was reserved


async def test_a_file_that_fits_exactly_is_kept(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=100)
    await storage.save(new_key("a.txt"), chunks(b"x" * 100))
    assert ledger(root) == 100
    with pytest.raises(StorageFull):
        await storage.save(new_key("b.txt"), chunks(b"y"))
    assert ledger(root) == 100 == on_disk(root)


async def test_over_the_quota_the_save_stops_and_leaves_nothing(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=_CHUNK_SIZE * 3)
    await storage.save(new_key("a.txt"), chunks(b"x" * _CHUNK_SIZE))
    pulled: list[int] = []

    async def body() -> AsyncIterator[bytes]:
        for index in range(10):
            pulled.append(index)
            yield b"y" * _CHUNK_SIZE

    key = new_key("b.txt")
    with pytest.raises(StorageFull):
        await storage.save(key, body())
    assert pulled == [0, 1, 2]  # stopped at the first piece over the quota
    assert not (root / key).exists()
    assert temp_files(root) == []
    assert ledger(root) == _CHUNK_SIZE == on_disk(root)  # its reservations were given back


async def test_incoming_chunks_are_cut_into_64_kib_pieces(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=2**30)
    quota = storage._quota
    assert quota is not None
    written: list[int] = []
    reserved: list[int] = []
    write_all = storage_module._write_all
    reserve = quota.reserve

    def recording_write(fd: int, data: bytes) -> None:
        written.append(len(data))
        write_all(fd, data)

    async def recording_reserve(reservation: object, size: int) -> None:
        reserved.append(size)
        await reserve(reservation, size)  # type: ignore[arg-type]

    monkeypatch.setattr(storage_module, "_write_all", recording_write)
    monkeypatch.setattr(quota, "reserve", recording_reserve)
    body = os.urandom(_CHUNK_SIZE * 5 + 3)
    key = new_key("a.bin")
    await storage.save(key, chunks(body[:7], body[7:]))  # one huge chunk, as a server may send
    assert max(written) <= _CHUNK_SIZE
    assert (
        written
        == reserved
        == [7, _CHUNK_SIZE, _CHUNK_SIZE, _CHUNK_SIZE, _CHUNK_SIZE, _CHUNK_SIZE - 4]
    )
    assert (root / key).read_bytes() == body
    assert ledger(root) == len(body)


async def test_without_a_quota_chunks_are_cut_too(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[int] = []
    write_all = storage_module._write_all

    def recording_write(fd: int, data: bytes) -> None:
        written.append(len(data))
        write_all(fd, data)

    monkeypatch.setattr(storage_module, "_write_all", recording_write)
    await LocalStorage(root).save(new_key("a.bin"), chunks(b"x" * (_CHUNK_SIZE * 2 + 1)))
    assert written == [_CHUNK_SIZE, _CHUNK_SIZE, 1]


async def test_a_failed_save_gives_its_reservations_back(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    await storage.save(new_key("a.txt"), chunks(b"x" * 10))

    async def failing() -> AsyncIterator[bytes]:
        yield b"y" * _CHUNK_SIZE
        yield b"y" * 5
        raise BoomError

    with pytest.raises(BoomError):
        await storage.save(new_key("b.txt"), failing())
    assert temp_files(root) == []
    assert ledger(root) == 10 == on_disk(root)


async def test_a_failed_rename_gives_its_reservations_back(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    await storage.save(new_key("a.txt"), chunks(b"x" * 10))
    rename = os.rename

    def refuse_files(src: str, dst: str, **kwargs: int) -> None:
        if src.startswith(".tmp-"):
            raise OSError("rename failed")
        rename(src, dst, **kwargs)  # the ledger's own rename

    monkeypatch.setattr(os, "rename", refuse_files)
    with pytest.raises(OSError, match="rename failed"):
        await storage.save(new_key("b.txt"), chunks(b"y" * 100))
    assert temp_files(root) == []
    assert ledger(root) == 10 == on_disk(root)


async def test_a_cancelled_save_gives_its_reservations_back(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    sent = asyncio.Event()

    async def stalled() -> AsyncIterator[bytes]:
        yield b"x" * 100
        sent.set()
        await asyncio.Event().wait()  # never
        yield b""  # pragma: no cover

    task = asyncio.create_task(storage.save(new_key("a.txt"), stalled()))
    await sent.wait()
    await asyncio.sleep(0.05)  # the first piece is reserved and written
    assert ledger(root) == 100
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert temp_files(root) == []
    assert ledger(root) == 0


async def test_a_stalled_upload_does_not_block_others(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    sent = asyncio.Event()
    release = asyncio.Event()

    async def stalled() -> AsyncIterator[bytes]:
        yield b"x" * 100
        sent.set()
        await release.wait()
        yield b"x" * 100

    slow_key = new_key("slow.txt")
    slow = asyncio.create_task(storage.save(slow_key, stalled()))
    await sent.wait()
    await asyncio.sleep(0.05)
    # Nobody holds the lock while the stalled upload waits for its next chunk.
    lock_fd = os.open(root / LOCK, os.O_RDWR)
    try:
        assert storage_module._FCNTL is not None
        fcntl = storage_module._FCNTL
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
    finally:
        os.close(lock_fd)
    others = [storage.save(new_key(f"{n}.txt"), chunks(b"y" * 10)) for n in range(5)]
    await asyncio.wait_for(asyncio.gather(*others), timeout=10)
    assert ledger(root) == 150
    release.set()
    await asyncio.wait_for(slow, timeout=10)
    assert ledger(root) == 250 == on_disk(root)
    assert (root / slow_key).read_bytes() == b"x" * 200


async def test_concurrent_saves_in_one_process_never_pass_the_quota(root: Path) -> None:
    quota = _CHUNK_SIZE * 4 + 100
    storage = LocalStorage(root, quota_bytes=quota)

    async def save(n: int) -> bool:
        body = [b"z" * 1000] * 70  # 70 000 bytes in small chunks
        try:
            await storage.save(new_key(f"{n}.bin"), chunks(*body))
        except StorageFull:
            return False
        return True

    results = await asyncio.gather(*(save(n) for n in range(12)))
    assert sum(results) < 12  # interleaved, several may run out together
    assert on_disk(root) == ledger(root) <= quota
    assert temp_files(root) == []
    assert await save(99) is (on_disk(root) + 70_000 <= quota)  # what failed was given back


# --------------------------------------------------------------------------- delete


async def test_delete_lowers_the_usage(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    first, second = new_key("a.txt"), new_key("b.txt")
    await storage.save(first, chunks(b"x" * 100))
    await storage.save(second, chunks(b"y" * 50))
    await storage.delete(first)
    assert ledger(root) == 50
    await storage.delete(first)  # missing: nothing changes
    await storage.delete(new_key("never.txt"))
    assert ledger(root) == 50 == on_disk(root)
    await storage.save(first, chunks(b"x" * 950))  # the space is free again
    assert ledger(root) == 1000


async def test_delete_never_lowers_below_zero(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x" * 100))
    (root / LEDGER).write_text("30\n", encoding="ascii")  # under-counted somehow
    await storage.delete(key)
    assert ledger(root) == 0


async def test_delete_of_a_missing_file_writes_nothing(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x"))
    (root / LEDGER).unlink()
    await storage.delete(key.partition("/")[0] + "/other.txt")
    assert not (root / LEDGER).exists()


async def test_delete_with_a_missing_ledger_rescans(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    first, second = new_key("a.txt"), new_key("b.txt")
    await storage.save(first, chunks(b"x" * 100))
    await storage.save(second, chunks(b"y" * 50))
    (root / LEDGER).unlink()
    await storage.delete(first)
    assert ledger(root) == 50


async def test_delete_of_a_planted_link_lowers_nothing(root: Path, tmp_path: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x" * 100))
    other = key.partition("/")[0] + "/link.txt"
    big = tmp_path / "big"
    big.write_bytes(b"b" * 500)
    (root / other).symlink_to(big)
    await storage.delete(other)
    assert ledger(root) == 100  # a link is not counted, so removing it frees nothing
    assert big.read_bytes() == b"b" * 500


async def test_delete_refuses_a_busy_lock(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x" * 100))
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 0.2)
    with held_lock(root), pytest.raises(StorageUnavailable):
        await storage.delete(key)
    assert (root / key).exists()  # nothing removed without the lock
    assert ledger(root) == 100


# --------------------------------------------------------------------------- keys and rescans


async def test_keys_skip_the_control_files(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=1000)
    key = new_key("a.txt")
    await storage.save(key, chunks(b"x"))
    (root / f"{LEDGER}.tmp-0123456789abcdef").write_bytes(b"5\n")
    (root / (".faststudio-" + "0" * 20)).mkdir()  # 32 characters, like a key directory
    assert dot_files(root) == sorted(
        [LEDGER, LOCK, f"{LEDGER}.tmp-0123456789abcdef", ".faststudio-" + "0" * 20]
    )
    assert [found async for found, _ in storage.keys()] == [key]  # noqa: SIM118


async def test_a_rescan_counts_the_open_reservations_of_its_own_process(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)
    await storage.save(new_key("a.txt"), chunks(b"a" * 10))
    write_all = storage_module._write_all
    stalled, go = threading.Event(), threading.Event()
    first = [True]

    def stalling_write(fd: int, data: bytes) -> None:
        if first[0]:
            first[0] = False
            stalled.set()
            go.wait(10)  # reserved, not yet written
        write_all(fd, data)

    monkeypatch.setattr(storage_module, "_write_all", stalling_write)
    slow = asyncio.create_task(storage.save(new_key("slow.txt"), chunks(b"s" * 1000)))
    await asyncio.to_thread(stalled.wait, 10)
    assert ledger(root) == 1010
    (root / LEDGER).unlink()  # forces a rescan
    await storage.save(new_key("b.txt"), chunks(b"b" * 5))
    # 10 + 5 on disk, plus the 1000 bytes reserved (its temporary file is still empty).
    assert ledger(root) == 1015
    go.set()
    await slow
    assert ledger(root) == 1015 == on_disk(root)


async def test_storage_full_after_a_rescan_keeps_the_rebuilt_ledger(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=100)
    await storage.save(new_key("a.txt"), chunks(b"x" * 90))
    (root / LEDGER).unlink()
    with pytest.raises(StorageFull):
        await storage.save(new_key("b.txt"), chunks(b"y" * 20))
    assert ledger(root) == 90


async def test_one_storage_works_across_event_loops(root: Path) -> None:
    storage = LocalStorage(root, quota_bytes=10**6)

    async def two_at_once(tag: str) -> None:
        await asyncio.gather(
            storage.save(new_key(f"{tag}1.txt"), chunks(b"x" * 10, b"x" * 10)),
            storage.save(new_key(f"{tag}2.txt"), chunks(b"y" * 10, b"y" * 10)),
        )

    def run(tag: str) -> None:
        asyncio.run(two_at_once(tag))

    await asyncio.to_thread(run, "a")  # each run has its own loop
    await asyncio.to_thread(run, "b")
    await two_at_once("c")
    assert ledger(root) == 120


# --------------------------------------------------------------------------- helpers


@contextlib.contextmanager
def held_lock(root: Path) -> Iterator[None]:
    """Hold the quota lock from another open file description, as another process would."""
    fcntl = storage_module._FCNTL
    assert fcntl is not None
    fd = os.open(root / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)  # closing releases the lock


async def test_without_a_quota_a_failed_open_is_raised_as_before(
    root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_open = os.open

    def refusing(path: object, flags: int, *args: object, **kwargs: object) -> int:
        if isinstance(path, str) and path.startswith(".tmp-"):
            raise PermissionError(13, "refused")
        return real_open(path, flags, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(os, "open", refusing)
    with pytest.raises(PermissionError):
        await LocalStorage(root).save(new_key("a.txt"), chunks(b"x"))
    monkeypatch.undo()
    assert on_disk(root) == 0
    assert dot_files(root) == []
