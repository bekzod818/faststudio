"""File uploads: the ``Upload`` option, the ``Storage`` protocol and ``LocalStorage`` (ADR-0023).

Declare upload fields on a ``ModelAdmin`` and give the admin a storage::

    from faststudio.storage import LocalStorage, Upload

    admin = Admin(app, engine=engine, auth_backend=backend, storage=LocalStorage("/srv/uploads"))

    @admin.register
    class ProductAdmin(ModelAdmin, model=Product):
        uploads = {"photo": Upload(kind="image", max_bytes=5 * 2**20)}

The column stores an opaque key FastStudio generates; files are only served
back through the admin, with its permissions and row visibility.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import errno
import functools
import os
import secrets
import stat
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol, Self, TypeVar, cast, runtime_checkable

from faststudio._files import KEY_PATTERN, RASTER_TYPES, SCRIPT_TYPES, TYPES
from faststudio.exceptions import ConfigurationError, FastStudioError

__all__ = ["LocalStorage", "Storage", "StorageUnavailable", "Upload"]

#: Largest `Upload(max_bytes=...)`: 1 GiB.
_MAX_UPLOAD_BYTES = 2**30
_DEFAULT_UPLOAD_BYTES = 10 * 2**20
#: Bytes read from a stored file at a time.
_CHUNK_SIZE = 64 * 1024

_UploadKind = Literal["file", "image"]
_T = TypeVar("_T")


@dataclass(frozen=True, slots=True, kw_only=True)
class Upload:
    """One upload field of a ``ModelAdmin`` (``ModelAdmin.uploads``).

    Args:
        kind: ``"file"`` (checked by extension and, where FastStudio knows it,
            by signature) or ``"image"`` (a PNG, JPEG, GIF or WebP image, judged
            by its bytes alone).
        max_bytes: The largest file accepted, 1 byte to 1 GiB. Default 10 MiB.
        accept: Media types accepted, from FastStudio's type table; ``None``
            accepts any type in the table and files of unknown types (sent
            back as ``application/octet-stream``). Script-capable types such as
            ``text/html`` and ``image/svg+xml`` are refused. For images, a
            subset of the four raster types.

    """

    kind: _UploadKind = "file"
    max_bytes: int = _DEFAULT_UPLOAD_BYTES
    accept: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        kind: object = self.kind  # checked at runtime: the Literal is not enforced
        if kind not in ("file", "image"):
            msg = f"Upload: kind must be 'file' or 'image', got {kind!r}."
            raise ConfigurationError(msg)
        max_bytes: object = self.max_bytes
        if (
            not isinstance(max_bytes, int)
            or isinstance(max_bytes, bool)
            or not 1 <= max_bytes <= _MAX_UPLOAD_BYTES
        ):
            msg = f"Upload: max_bytes must be an integer from 1 to {_MAX_UPLOAD_BYTES} (1 GiB)."
            raise ConfigurationError(msg)
        if self.accept is not None:
            object.__setattr__(self, "accept", _accept(self.kind, self.accept))


def _accept(kind: str, accept: object) -> tuple[str, ...]:
    if isinstance(accept, str | bytes) or not isinstance(accept, Sequence) or not accept:
        msg = "Upload: accept must be a non-empty sequence of media types, or None."
        raise ConfigurationError(msg)
    known = frozenset(TYPES.values())
    seen: list[str] = []
    for entry in accept:
        if not isinstance(entry, str):
            msg = f"Upload: accept entries must be media type strings, got {entry!r}."
            raise ConfigurationError(msg)
        if entry in SCRIPT_TYPES:
            msg = f"Upload: accept: {entry!r} is a script-capable type and is never accepted."
            raise ConfigurationError(msg)
        if entry not in known:
            msg = (
                f"Upload: accept: {entry!r} is not in FastStudio's type table; "
                f"known types: {', '.join(sorted(known))}."
            )
            raise ConfigurationError(msg)
        if entry in seen:
            msg = f"Upload: accept lists {entry!r} twice."
            raise ConfigurationError(msg)
        if kind == "image" and entry not in RASTER_TYPES:
            msg = f"Upload: accept: {entry!r} is not an image type (PNG, JPEG, GIF or WebP)."
            raise ConfigurationError(msg)
        seen.append(entry)
    return tuple(seen)


class StorageUnavailable(FastStudioError):  # noqa: N818 - public name fixed by ADR-0023
    """Raised by a storage that cannot reach its backend; routes answer ``503``."""


@runtime_checkable
class Storage(Protocol):
    """Where uploaded files live (ADR-0023 §10).

    Keys are generated and validated by FastStudio
    (``<32 hex>/<ASCII name>``). A storage may also offer
    ``def keys(self) -> AsyncIterator[tuple[str, datetime]]`` (each key and
    its timezone-aware UTC modification time), used by
    ``faststudio pruneuploads``. It is used when it is callable: an async
    generator function is not a coroutine function, unlike the optional
    ``prune`` of an audit sink and ``clear_expired`` of a session store,
    which are used only when they are coroutine functions.
    """

    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None:
        """Store `chunks` under `key`; if `chunks` raises, nothing may remain at `key`."""
        ...

    async def open(self, key: str) -> AsyncIterator[bytes]:
        """Return the file's chunks; raise ``FileNotFoundError`` now, before any byte."""
        ...

    async def delete(self, key: str) -> None:
        """Delete the file; a missing key is not an error."""
        ...


def _supports_dir_fd() -> bool:
    calls = (os.open, os.mkdir, os.unlink, os.rename, os.rmdir)
    return (
        all(call in os.supports_dir_fd for call in calls)
        and hasattr(os, "O_NOFOLLOW")
        and hasattr(os, "O_DIRECTORY")
    )


_DIR_FD = _supports_dir_fd()
_DIRECTORY_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
_TEMP_PREFIX = ".tmp-"
_HEX_DIR = 32


def _split(key: str) -> tuple[str, str]:
    if not isinstance(cast("object", key), str) or KEY_PATTERN.fullmatch(key) is None:
        msg = "invalid storage key"
        raise ValueError(msg)
    directory, _, name = key.partition("/")
    return directory, name


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


async def _in_thread(
    call: Callable[[], _T], *, discard: Callable[[_T], object] | None = None
) -> _T:
    """Run `call` in a worker thread; return or raise only once the thread is done.

    A system call that has started cannot be stopped: with
    ``asyncio.to_thread``, a cancelled ``await`` ends at once while the thread
    runs on, and the caller closes the descriptors the call uses, whose
    numbers the next open or accept may already reuse. So a cancellation
    waits here for the call to finish before it is raised; further
    cancellations (anyio repeats them) do not cut the wait short. The calls
    are local file system calls, which finish in bounded time, so the event
    loop never blocks and the cancellation is only delayed by one call. Under
    anyio, which cancels again on every loop iteration while its scope is
    cancelled, the wait loops until that one call returns: still bounded. A
    value the call returns after a cancellation (an opened descriptor) is
    passed to `discard`; an ``OSError`` from that clean-up is dropped so the
    cancellation always propagates. The executor future is not a task, so cancelling all
    tasks at shutdown does not detach it either.
    """
    loop = asyncio.get_running_loop()
    future = loop.run_in_executor(None, functools.partial(contextvars.copy_context().run, call))
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait((future,))
        if discard is not None and not future.cancelled() and future.exception() is None:
            with contextlib.suppress(OSError):  # cleanup: the cancellation is what matters
                discard(future.result())
        raise


class _Chunks:
    """An opened file's chunks; closes the descriptor when done, aborted or dropped.

    The descriptor is never closed while a read of it runs in a worker thread:
    an ``aclose()`` during a read closes it when the read returns.
    """

    def __init__(self, fd: int) -> None:
        self._fd: int | None = fd
        self._reads = 0
        self._close_pending = False

    def __aiter__(self) -> Self:
        return self

    async def __anext__(self) -> bytes:
        fd = self._fd
        if fd is None:
            raise StopAsyncIteration
        self._reads += 1
        try:
            chunk = await _in_thread(functools.partial(os.read, fd, _CHUNK_SIZE))
        except BaseException:
            self._reads -= 1
            self._close()
            raise
        self._reads -= 1
        if not chunk or self._close_pending:
            self._close()
            raise StopAsyncIteration
        return chunk

    async def aclose(self) -> None:
        self._close()

    def _close(self) -> None:
        if self._reads:  # a read is running: the descriptor is closed once it returns
            self._close_pending = True
            return
        fd, self._fd = self._fd, None
        if fd is not None:
            with contextlib.suppress(OSError):  # cleanup: the read error is what matters
                os.close(fd)

    def __del__(self) -> None:
        self._close()


class LocalStorage:
    """Files in a local directory (ADR-0023 §11), for single-host deployments.

    `root` must exist and be a directory; it must not be inside any directory
    a web server serves. Files are written to a temporary name and renamed
    into place, with ``0700`` directories and ``0600`` files. Paths are opened
    relative to directory descriptors with ``O_NOFOLLOW`` where the platform
    supports it, so a symlink planted in the root is never followed; elsewhere
    (Windows) every resolved path is checked to stay under the root.
    """

    def __init__(self, root: str | os.PathLike[str]) -> None:
        path = Path(root)
        if not path.is_dir():
            msg = f"LocalStorage: {os.fspath(root)!r} is not an existing directory."
            raise ConfigurationError(msg)
        self._root = path.resolve()
        self._dir_fd = _DIR_FD

    def __repr__(self) -> str:
        return f"LocalStorage({os.fspath(self._root)!r})"

    # ------------------------------------------------------------------ public
    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None:
        """Write `chunks` to a temporary file, then rename it to `key`."""
        directory, name = _split(key)
        if not self._dir_fd:
            await self._save_by_path(directory, name, chunks)
            return
        open_dir = functools.partial(self._open_dir, directory, create=True)
        dir_fd = await _in_thread(open_dir, discard=os.close)
        temp = f"{_TEMP_PREFIX}{secrets.token_hex(8)}"
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            open_temp = functools.partial(os.open, temp, flags, 0o600, dir_fd=dir_fd)

            def discard_temp(opened: int) -> None:  # opened after a cancellation
                try:
                    os.close(opened)
                finally:
                    _unlink_quietly(temp, dir_fd)

            fd = await _in_thread(open_temp, discard=discard_temp)
            try:
                try:
                    async for chunk in chunks:
                        await _in_thread(functools.partial(_write_all, fd, chunk))
                    await _in_thread(functools.partial(os.fsync, fd))
                finally:
                    os.close(fd)
                rename = functools.partial(
                    os.rename, temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd
                )
                await _in_thread(rename)
            except BaseException:  # nothing may remain: not even the temporary file
                _unlink_quietly(temp, dir_fd)
                raise
        finally:
            os.close(dir_fd)

    async def open(self, key: str) -> AsyncIterator[bytes]:
        """Open `key` for reading; ``FileNotFoundError`` if it is missing or not a file."""
        directory, name = _split(key)
        open_file = functools.partial(self._open_file, directory, name)
        return _Chunks(await _in_thread(open_file, discard=os.close))

    async def delete(self, key: str) -> None:
        """Delete `key` (missing is fine) and its directory once empty."""
        directory, name = _split(key)
        await asyncio.to_thread(self._delete, directory, name)

    async def keys(self) -> AsyncIterator[tuple[str, datetime]]:
        """Yield every stored key with its modification time (UTC); skips temporary files."""
        for found in await asyncio.to_thread(self._list):
            yield found

    # ----------------------------------------------------------------- helpers
    def _open_root(self) -> int:
        """Open the root itself; resolved at startup, so it is never a link."""
        return os.open(self._root, _DIRECTORY_FLAGS)

    def _open_dir(self, directory: str, *, create: bool) -> int:
        root_fd = self._open_root()
        try:
            if create:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(directory, 0o700, dir_fd=root_fd)
            try:
                return os.open(directory, _DIRECTORY_FLAGS, dir_fd=root_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):  # a planted symlink or file
                    raise FileNotFoundError(errno.ENOENT, "not a storage directory") from None
                raise
        finally:
            os.close(root_fd)

    def _open_file(self, directory: str, name: str) -> int:
        if not self._dir_fd:
            return self._open_file_by_path(directory, name)
        dir_fd = self._open_dir(directory, create=False)
        try:
            try:
                # O_NONBLOCK: a planted FIFO must not block the thread before the check.
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                fd = os.open(name, flags, dir_fd=dir_fd)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise FileNotFoundError(errno.ENOENT, "not a stored file") from None
                raise
        finally:
            os.close(dir_fd)
        return _regular(fd)

    def _delete(self, directory: str, name: str) -> None:
        if not self._dir_fd:
            self._delete_by_path(directory, name)
            return
        root_fd = self._open_root()
        try:
            try:
                dir_fd = os.open(directory, _DIRECTORY_FLAGS, dir_fd=root_fd)
            except OSError:  # missing, or a planted link or file: nothing of ours
                return
            try:
                _unlink_quietly(name, dir_fd)
            finally:
                os.close(dir_fd)
            with contextlib.suppress(OSError):  # not empty (another file), or already gone
                os.rmdir(directory, dir_fd=root_fd)
        finally:
            os.close(root_fd)

    def _list(self) -> list[tuple[str, datetime]]:
        found: list[tuple[str, datetime]] = []
        with os.scandir(self._root) as directories:
            for directory in directories:
                if len(directory.name) != _HEX_DIR or not directory.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(directory.path) as files:
                    for file in files:
                        key = f"{directory.name}/{file.name}"
                        if KEY_PATTERN.fullmatch(key) is None:
                            continue  # temporary files start with "."
                        if not file.is_file(follow_symlinks=False):
                            continue
                        modified = file.stat(follow_symlinks=False).st_mtime
                        found.append((key, datetime.fromtimestamp(modified, UTC)))
        return found

    # ------------------------------------------- platforms without dir_fd calls
    def _checked(self, *parts: str) -> Path:
        """Return root/parts after checking nothing on the way is a link out of the root."""
        path = self._root.joinpath(*parts)
        current = self._root
        for part in parts:
            current = current / part
            if current.is_symlink():
                raise FileNotFoundError(errno.ENOENT, "not a stored file")
        if not path.resolve().is_relative_to(self._root):
            raise FileNotFoundError(errno.ENOENT, "not a stored file")
        return path

    async def _save_by_path(self, directory: str, name: str, chunks: AsyncIterator[bytes]) -> None:
        folder = self._checked(directory)
        await asyncio.to_thread(folder.mkdir, mode=0o700, exist_ok=True)
        folder = self._checked(directory)
        temp = folder / f"{_TEMP_PREFIX}{secrets.token_hex(8)}"
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)

        def discard_temp(opened: int) -> None:  # opened after a cancellation
            try:
                os.close(opened)
            finally:
                temp.unlink(missing_ok=True)

        fd = await _in_thread(functools.partial(os.open, temp, flags, 0o600), discard=discard_temp)
        try:
            try:
                async for chunk in chunks:
                    await _in_thread(functools.partial(_write_all, fd, chunk))
                await _in_thread(functools.partial(os.fsync, fd))
            finally:
                os.close(fd)
            await asyncio.to_thread(os.replace, temp, self._checked(directory, name))
        except BaseException:  # nothing may remain: not even the temporary file
            temp.unlink(missing_ok=True)
            raise

    def _open_file_by_path(self, directory: str, name: str) -> int:
        path = self._checked(directory, name)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NONBLOCK", 0)
        return _regular(os.open(path, flags))

    def _delete_by_path(self, directory: str, name: str) -> None:
        try:
            self._checked(directory, name).unlink(missing_ok=True)
            self._checked(directory).rmdir()
        except OSError:
            pass


def _regular(fd: int) -> int:
    """Keep `fd` only if it is a regular file."""
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise FileNotFoundError(errno.ENOENT, "not a stored file")
    if hasattr(os, "set_blocking"):
        os.set_blocking(fd, True)  # opened non-blocking; regular files read normally
    return fd


def _unlink_quietly(name: str, dir_fd: int) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=dir_fd)
