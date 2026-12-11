"""LocalStorage: round trips, atomic writes, permissions, traversal, symlinks (ADR-0023 §11)."""

from __future__ import annotations

import asyncio
import os
import stat
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from faststudio import ConfigurationError
from faststudio._files import new_key
from faststudio.storage import _CHUNK_SIZE, LocalStorage, Storage


@pytest.fixture(params=["dir_fd", "paths"])
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> LocalStorage:
    root = tmp_path / "uploads"
    root.mkdir()
    found = LocalStorage(root)
    found._dir_fd = request.param == "dir_fd"  # the fallback is what Windows uses
    return found


async def _chunks(*parts: bytes) -> AsyncIterator[bytes]:
    for part in parts:
        yield part


async def _read(storage: LocalStorage, key: str) -> bytes:
    return b"".join([chunk async for chunk in await storage.open(key)])


class _BoomError(Exception):
    pass


async def _failing() -> AsyncIterator[bytes]:
    yield b"partial"
    raise _BoomError


def test_root_must_be_an_existing_directory(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="not an existing directory"):
        LocalStorage(tmp_path / "missing")
    file = tmp_path / "file"
    file.write_bytes(b"")
    with pytest.raises(ConfigurationError, match="not an existing directory"):
        LocalStorage(file)


def test_local_storage_is_a_storage(storage: LocalStorage) -> None:
    assert isinstance(storage, Storage)
    assert repr(storage) == f"LocalStorage({os.fspath(storage._root)!r})"


async def test_round_trip(storage: LocalStorage) -> None:
    key = new_key("report.pdf")
    body = b"x" * (_CHUNK_SIZE * 2 + 5)
    await storage.save(key, _chunks(body[:10], body[10:]))
    assert await _read(storage, key) == body
    chunks = [chunk async for chunk in await storage.open(key)]
    assert len(chunks) == 3  # read in _CHUNK_SIZE pieces


async def test_files_and_directories_are_private(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    await storage.save(key, _chunks(b"secret"))
    path = storage._root / key
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700


async def test_a_failed_save_leaves_nothing(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    with pytest.raises(_BoomError):
        await storage.save(key, _failing())
    folder = storage._root / key.partition("/")[0]
    assert not (storage._root / key).exists()
    assert list(folder.iterdir()) == []  # no temporary file either
    with pytest.raises(FileNotFoundError):
        await storage.open(key)


async def test_open_raises_before_any_byte(storage: LocalStorage) -> None:
    with pytest.raises(FileNotFoundError):
        await storage.open(new_key("missing.txt"))  # awaiting raises, not iterating


async def test_delete(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    await storage.save(key, _chunks(b"1"))
    await storage.delete(key)
    await storage.delete(key)  # missing: fine
    assert list(storage._root.iterdir()) == []  # the key's directory went too
    await storage.delete(new_key("never.txt"))


@pytest.mark.parametrize(
    "key",
    ["../x", "0" * 32 + "/../../etc/passwd", "0" * 32 + "/.tmp-1", "/etc/passwd", ""],
)
async def test_invalid_keys_are_refused(storage: LocalStorage, key: str) -> None:
    with pytest.raises(ValueError, match="invalid storage key"):
        await storage.save(key, _chunks(b"x"))
    with pytest.raises(ValueError, match="invalid storage key"):
        await storage.open(key)
    with pytest.raises(ValueError, match="invalid storage key"):
        await storage.delete(key)


async def test_keys(storage: LocalStorage) -> None:
    first, second = new_key("a.txt"), new_key("b.png")
    await storage.save(first, _chunks(b"1"))
    await storage.save(second, _chunks(b"2"))
    folder = storage._root / first.partition("/")[0]
    (folder / ".tmp-abandoned").write_bytes(b"")  # a crashed save
    (storage._root / "notes").mkdir()  # not FastStudio's
    (storage._root / "README").write_bytes(b"")
    found = {key: modified async for key, modified in storage.keys()}  # noqa: SIM118
    assert set(found) == {first, second}
    for modified in found.values():
        assert modified.tzinfo is UTC
        assert abs((datetime.now(UTC) - modified).total_seconds()) < 60


async def test_a_planted_directory_symlink_is_never_followed(
    storage: LocalStorage, tmp_path: Path
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "a.txt").write_bytes(b"outside")
    key = new_key("a.txt").partition("/")[0] + "/a.txt"
    (storage._root / key.partition("/")[0]).symlink_to(outside, target_is_directory=True)
    with pytest.raises(FileNotFoundError):
        await storage.open(key)
    with pytest.raises(FileNotFoundError):
        await storage.save(key, _chunks(b"written"))
    await storage.delete(key)
    assert (outside / "a.txt").read_bytes() == b"outside"
    assert sorted(p.name for p in outside.iterdir()) == ["a.txt"]


async def test_a_planted_file_symlink_is_never_followed(
    storage: LocalStorage, tmp_path: Path
) -> None:
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"secret")
    key = new_key("a.txt")
    folder = storage._root / key.partition("/")[0]
    folder.mkdir()
    (folder / "a.txt").symlink_to(secret)
    with pytest.raises(FileNotFoundError):
        await storage.open(key)
    await storage.delete(key)
    assert secret.read_bytes() == b"secret"


async def test_a_directory_is_not_a_file(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    (storage._root / key).mkdir(parents=True)
    with pytest.raises(FileNotFoundError):
        await storage.open(key)


async def test_chunks_close_when_aborted(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    await storage.save(key, _chunks(b"x" * (_CHUNK_SIZE + 1)))
    chunks = await storage.open(key)
    first = await anext(chunks)
    assert len(first) == _CHUNK_SIZE
    await chunks.aclose()  # type: ignore[attr-defined]
    assert [chunk async for chunk in chunks] == []
    dropped = await storage.open(key)
    del dropped  # the descriptor is closed when the iterator is dropped


async def test_a_directory_with_another_file_is_kept(storage: LocalStorage) -> None:
    first = new_key("a.txt")
    second = first.partition("/")[0] + "/b.txt"  # the same directory
    await storage.save(first, _chunks(b"1"))
    await storage.save(second, _chunks(b"2"))
    await storage.delete(first)
    assert await _read(storage, second) == b"2"


async def test_keys_skip_links_and_directories_with_key_names(
    storage: LocalStorage, tmp_path: Path
) -> None:
    key = new_key("a.txt")
    folder = storage._root / key.partition("/")[0]
    folder.mkdir()
    (folder / "link.txt").symlink_to(tmp_path)
    (folder / "dir.txt").mkdir()
    assert [found async for found, _ in storage.keys()] == []  # noqa: SIM118


async def test_a_root_replaced_by_a_link_is_never_followed(
    storage: LocalStorage, tmp_path: Path
) -> None:
    key = new_key("a.txt")
    await storage.save(key, _chunks(b"1"))
    elsewhere = tmp_path / "elsewhere"
    storage._root.rename(elsewhere)
    storage._root.symlink_to(elsewhere, target_is_directory=True)
    with pytest.raises(OSError):  # noqa: PT011 - ELOOP or "not a stored file"
        await storage.open(key)


async def test_read_errors_close_the_file(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    await storage.save(key, _chunks(b"1"))
    chunks = await storage.open(key)
    os.close(chunks._fd)  # type: ignore[attr-defined]
    with pytest.raises(OSError):  # noqa: PT011 - EBADF
        await anext(chunks)
    assert chunks._fd is None  # type: ignore[attr-defined]


async def test_a_failed_rename_leaves_nothing(
    storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: object, **__: object) -> None:
        raise OSError("rename failed")

    monkeypatch.setattr(os, "rename", refuse)
    monkeypatch.setattr(os, "replace", refuse)
    key = new_key("a.txt")
    with pytest.raises(OSError, match="rename failed"):
        await storage.save(key, _chunks(b"1"))
    assert [p for p in storage._root.rglob("*") if p.is_file()] == []


async def test_a_planted_fifo_never_blocks(storage: LocalStorage) -> None:
    key = new_key("a.txt")
    folder = storage._root / key.partition("/")[0]
    folder.mkdir()
    os.mkfifo(folder / "a.txt")
    with pytest.raises(FileNotFoundError):
        await asyncio.wait_for(storage.open(key), timeout=5)
