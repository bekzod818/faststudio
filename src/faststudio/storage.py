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
import importlib
import logging
import os
import re
import secrets
import stat
import threading
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Literal, Protocol, Self, TypeVar, cast, runtime_checkable

from faststudio._files import KEY_PATTERN, RASTER_TYPES, SCRIPT_TYPES, TYPES
from faststudio.exceptions import ConfigurationError, FastStudioError

__all__ = ["LocalStorage", "Storage", "StorageFull", "StorageUnavailable", "Upload"]

#: Largest `Upload(max_bytes=...)`: 1 GiB.
_MAX_UPLOAD_BYTES = 2**30
_DEFAULT_UPLOAD_BYTES = 10 * 2**20
#: Bytes read from a stored file at a time.
_CHUNK_SIZE = 64 * 1024

_UploadKind = Literal["file", "image"]
_T = TypeVar("_T")
_logger = logging.getLogger("faststudio")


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


class StorageFull(StorageUnavailable):
    """Raised by a storage whose quota an upload would pass; the upload route answers ``507``.

    ``LocalStorage(quota_bytes=...)`` raises it, and a host storage may raise it
    for its own quota (ADR-0031 §4). It subclasses `StorageUnavailable`, so an
    existing ``except StorageUnavailable`` still catches it.
    """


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


async def _run_to_end(work: Awaitable[None]) -> None:
    """Run `work` to its end, even when cancelled meanwhile; then raise the cancellation.

    Unlike ``asyncio.shield``, `work` is not detached from the caller: a
    cancelled save ends only once its give-back has run, so the ledger is
    exact when the save returns. The wait is bounded per waiter: the
    give-back queues behind the in-process lock (each waiter ahead of it
    takes up to the 2 s lock retry), then takes up to that retry itself plus
    a rescan. If the loop is torn down while the give-back still waits for
    the in-process lock, its bytes stay counted (an over-count, the safe
    direction) until a rescan. An error `work` raises after a cancellation is
    logged by type only and the cancellation is raised.
    """
    task = asyncio.ensure_future(work)
    cancelled: asyncio.CancelledError | None = None
    while not task.done():
        try:
            await asyncio.wait((task,))
        except asyncio.CancelledError as exc:  # anyio repeats it: keep waiting
            cancelled = exc
    if cancelled is not None:
        if not task.cancelled() and (error := task.exception()) is not None:
            _logger.error(
                "an upload quota give-back failed after a cancellation: %s",
                type(error).__name__,
            )
        raise cancelled
    task.result()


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


# ---------------------------------------------------------------------------- the upload quota


def _optional_module(name: str) -> ModuleType | None:
    try:
        return importlib.import_module(name)
    except ImportError:  # pragma: no cover - Windows has no fcntl
        return None


#: ``fcntl`` where the platform has it (not on Windows): the quota needs ``flock``.
_FCNTL = _optional_module("fcntl")
#: The quota's ledger and lock file, in the root (ADR-0031 §4).
_USAGE_FILE = ".faststudio-usage"
_LOCK_FILE = ".faststudio-quota.lock"
#: Root-level names starting with this are FastStudio's control files.
_CONTROL_PREFIX = ".faststudio-"
#: Seconds the quota lock is retried before the request is refused (``503``).
_LOCK_TIMEOUT = 2.0
_LOCK_FIRST_DELAY = 0.002
_LOCK_MAX_DELAY = 0.05
#: A usable ledger: a decimal count of bytes (at most 20 digits), nothing else.
_LEDGER_PATTERN = re.compile(rb"[0-9]{1,20}\n?")
_LEDGER_READ = 64
#: Tries to open or exclusively create the lock file while processes race to create it.
_CREATE_ATTEMPTS = 100
#: Deepest directory a rescan descends into; deeper trees fail closed (``503``).
_MAX_SCAN_DEPTH = 64
_CONTROL_FLAGS = os.O_NOFOLLOW | os.O_NONBLOCK if _DIR_FD else 0


def _pieces(chunk: bytes) -> Iterator[bytes]:
    """`chunk` cut into pieces of at most `_CHUNK_SIZE` bytes, whatever the server sent."""
    if len(chunk) <= _CHUNK_SIZE:
        if chunk:
            yield chunk
        return
    for start in range(0, len(chunk), _CHUNK_SIZE):
        yield chunk[start : start + _CHUNK_SIZE]


@dataclass(eq=False, slots=True)
class _Reservation:
    """What one save reserved; its temporary file is skipped by this process's rescans."""

    quota: _Quota
    directory: str
    temp: str
    amount: int = 0
    #: Given back or committed: no reservation is added any more.
    closed: bool = field(default=False)


class _Quota:
    """The usage ledger of one `LocalStorage` root, shared by every process on the host.

    Reservations, give-backs and deletes run under an `asyncio.Lock` in the
    process plus ``flock`` on the lock file across processes, retried for a
    bounded time; a commit (the rename into place) takes ``flock`` only.
    The lock is held for one read, add and write only, never while bytes move
    over the network. ``_state`` is taken after ``flock`` (or alone) by worker
    threads only, and may be held across file I/O; the event loop never takes
    it. ``_registry`` guards the set of open reservations and is never held
    across I/O, so the loop may take it.
    """

    def __init__(self, root: Path, limit: int, fcntl: ModuleType) -> None:
        self._root = root
        self._limit = limit
        self._fcntl = fcntl
        self._open: set[_Reservation] = set()
        self._state = threading.Lock()
        self._registry = threading.Lock()
        self._lock = asyncio.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None

    def _async_lock(self) -> asyncio.Lock:
        """Return the in-process lock of the running loop (a storage may outlive a loop)."""
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop, self._lock = loop, asyncio.Lock()
        return self._lock

    # ------------------------------------------------------------- reservations
    def begin(self, directory: str, temp: str) -> _Reservation:
        """Register a save's reservation (on the loop: takes only `_registry`)."""
        reservation = _Reservation(self, directory, temp)
        with self._registry:
            self._open.add(reservation)
        return reservation

    async def reserve(self, reservation: _Reservation, size: int) -> None:
        """Add `size` bytes before they are written; `StorageFull` past the quota.

        A cancellation is not held up by the bounded wait for a busy lock: the
        call uses no descriptor of the caller's, and a reservation that ends
        after its save gave up adds nothing (it is ``closed``) or is taken back
        by the give-back, which waits for it on ``_state``.
        """
        async with self._async_lock():
            await asyncio.to_thread(self._reserve, reservation, size)

    def _reserve(self, reservation: _Reservation, size: int) -> None:
        with self._locked() as root_fd:
            if reservation.closed:  # given back while this call waited for the lock
                return
            usage, _ = self._usage(root_fd)
            if usage + size > self._limit:
                raise StorageFull
            self._write(root_fd, usage + size)
            reservation.amount += size

    def commit(self, reservation: _Reservation, rename: Callable[[], None]) -> None:
        """Rename the written file into place; its bytes stay counted (in a thread).

        Under the cross-process lock, so a rescan in another process never lists
        the directory halfway through the rename.
        """
        with self._locked():
            if reservation.closed:  # given back after a cancelled save: keep nothing
                return
            rename()
            self._close(reservation)

    async def release(self, reservation: _Reservation) -> None:
        """Give back what a failed or cancelled save reserved; never raises."""
        try:
            async with self._async_lock():
                # Defensive: `_release` uses no descriptor of the caller's; this keeps
                # the give-back running to its end in this task, like the save.
                await _in_thread(functools.partial(self._release, reservation))
        except (OSError, StorageUnavailable):
            # Left counted until the next rescan: over-counting is the safe direction.
            self._close(reservation)

    def _release(self, reservation: _Reservation) -> None:
        with self._state:
            if reservation.closed:  # committed already (the save was cancelled after it)
                return
            if not reservation.amount:  # nothing in the ledger: no lock needed
                self._close(reservation)
                return
        with self._locked() as root_fd:
            if _closed(reservation):  # committed while this call waited for the lock
                return
            usage, _ = self._usage(root_fd)  # a rescan here still counts the reservation
            self._close(reservation)
            self._write(root_fd, max(0, usage - reservation.amount))

    def _close(self, reservation: _Reservation) -> None:
        with self._registry:
            reservation.closed = True
            self._open.discard(reservation)

    async def deleting(self, delete: Callable[[int], int | None]) -> None:
        """Run `delete(root_fd)` under the lock; lower the usage by the size it returns."""
        async with self._async_lock():
            await _in_thread(functools.partial(self._deleting, delete))

    def _deleting(self, delete: Callable[[int], int | None]) -> None:
        with self._locked() as root_fd:
            removed = delete(root_fd)
            if removed is None:
                return
            usage, rescanned = self._usage(root_fd)  # a rescan no longer sees the file
            if not rescanned:
                self._write(root_fd, max(0, usage - removed))

    # --------------------------------------------------------------- the lock
    @contextlib.contextmanager
    def _locked(self) -> Iterator[int]:
        """Hold ``flock`` on the lock file, then ``_state``; yield the root's descriptor."""
        root_fd = os.open(self._root, _DIRECTORY_FLAGS)
        try:
            lock_fd = _open_control(root_fd, _LOCK_FILE, os.O_RDWR, create=True)
            try:
                self._flock(lock_fd)
                with self._state:
                    yield root_fd
            finally:
                os.close(lock_fd)  # closing releases the lock
        finally:
            os.close(root_fd)

    def _flock(self, fd: int) -> None:
        fcntl = self._fcntl
        deadline = time.monotonic() + _LOCK_TIMEOUT
        delay = _LOCK_FIRST_DELAY
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    msg = "the upload quota lock is busy"
                    raise StorageUnavailable(msg) from None
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, _LOCK_MAX_DELAY)
            except OSError as exc:  # flock not supported here (some network filesystems)
                msg = "the upload quota lock failed"
                raise StorageUnavailable(msg) from exc
            else:
                return

    # ------------------------------------------------------------- the ledger
    def _usage(self, root_fd: int) -> tuple[int, bool]:
        """Return the usage, and whether a rescan rebuilt it (then it is already written)."""
        usage = self._read(root_fd)
        if usage is not None:
            return usage, False
        usage = self._rescan(root_fd)
        self._write(root_fd, usage)
        return usage, True

    def _read(self, root_fd: int) -> int | None:
        """Return the ledger's count; ``None`` when it is missing or unusable (never 0 then)."""
        try:
            fd = _open_control(root_fd, _USAGE_FILE, os.O_RDONLY)
        except FileNotFoundError:
            return None
        try:
            data = os.read(fd, _LEDGER_READ)
        except OSError as exc:  # a failing disk
            msg = "the upload quota ledger cannot be read"
            raise StorageUnavailable(msg) from exc
        finally:
            os.close(fd)
        if _LEDGER_PATTERN.fullmatch(data) is None:
            return None
        return int(data)

    def _write(self, root_fd: int, usage: int) -> None:
        """Replace the ledger atomically: a temporary file, ``fsync``, then ``rename``."""
        temp = f"{_USAGE_FILE}.tmp-{secrets.token_hex(8)}"
        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            fd = os.open(temp, flags, 0o600, dir_fd=root_fd)
            try:
                data = f"{usage}\n".encode("ascii")
                while data:  # not `_write_all`: that one writes stored files only
                    data = data[os.write(fd, data) :]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.rename(temp, _USAGE_FILE, src_dir_fd=root_fd, dst_dir_fd=root_fd)
        except OSError as exc:
            _unlink_quietly(temp, root_fd)
            msg = "the upload quota ledger cannot be written"
            raise StorageUnavailable(msg) from exc

    def _rescan(self, root_fd: int) -> int:
        """Bytes of the regular files under the root, by ``lstat``, plus our reservations.

        Links are never followed; the root-level control files are skipped, and
        so are this process's temporary files, counted by their reservations.
        Another process's upload counts by its bytes on disk.
        """
        with self._registry:  # a snapshot: never held across the walk
            skip = {(r.directory, r.temp) for r in self._open}
            reserved = sum(r.amount for r in self._open)
        return _tree_size(root_fd, (), skip) + reserved


def _closed(reservation: _Reservation) -> bool:
    """Read `closed` afresh: another thread may have set it since the last check."""
    return reservation.closed


def _open_control(root_fd: int, name: str, flags: int, *, create: bool = False) -> int:
    """Open a control file in the root: never through a link, and only a regular file.

    With `create`, a missing file is created exclusively. Several processes may
    race to create it, and macOS can then fail a plain ``O_CREAT | O_NOFOLLOW``
    open with ``ENOENT``; so it is opened, else created with ``O_EXCL``, and
    tried again a bounded number of times.
    """
    try:
        fd = _open_or_create(root_fd, name, flags | _CONTROL_FLAGS, create=create)
    except FileNotFoundError:
        if not create:
            raise
        msg = "an upload quota control file cannot be created"
        raise StorageUnavailable(msg) from None
    except OSError as exc:  # a planted link (ELOOP), a directory, ...
        msg = "an upload quota control file is not a regular file"
        raise StorageUnavailable(msg) from exc
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        msg = "an upload quota control file is not a regular file"
        raise StorageUnavailable(msg)
    return fd


def _open_or_create(root_fd: int, name: str, flags: int, *, create: bool) -> int:
    for _ in range(_CREATE_ATTEMPTS):
        try:
            return os.open(name, flags, dir_fd=root_fd)
        except FileNotFoundError:
            if not create:
                raise
        try:
            return os.open(name, flags | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=root_fd)
        except (FileExistsError, FileNotFoundError):  # created or racing meanwhile
            continue
    raise FileNotFoundError(errno.ENOENT, "cannot create", name)


def _tree_size(dir_fd: int, path: tuple[str, ...], skip: set[tuple[str, str]]) -> int:
    if len(path) > _MAX_SCAN_DEPTH:
        msg = "the upload root is nested too deeply to count"
        raise StorageUnavailable(msg)
    total = 0
    with os.scandir(dir_fd) as entries:
        for entry in entries:
            if not path and entry.name.startswith(_CONTROL_PREFIX):
                continue
            if len(path) == 1 and (path[0], entry.name) in skip:
                continue
            try:
                mode, size = _lstat(entry)
                if stat.S_ISDIR(mode):
                    child = os.open(entry.name, _DIRECTORY_FLAGS, dir_fd=dir_fd)
                    try:
                        total += _tree_size(child, (*path, entry.name), skip)
                    finally:
                        os.close(child)
                elif stat.S_ISREG(mode):
                    total += size
            except OSError:  # gone meanwhile, or replaced by a link: not counted
                continue
    return total


def _lstat(entry: os.DirEntry[str]) -> tuple[int, int]:
    info = entry.stat(follow_symlinks=False)
    return info.st_mode, info.st_size


def _check_quota(quota_bytes: object) -> int | None:
    if quota_bytes is None:
        return None
    if not isinstance(quota_bytes, int) or isinstance(quota_bytes, bool) or quota_bytes < 1:
        msg = "LocalStorage: quota_bytes must be a positive integer or None."
        raise ConfigurationError(msg)
    if _FCNTL is None or not _DIR_FD:
        msg = (
            "LocalStorage: quota_bytes needs fcntl.flock and directory-relative opens, "
            "which this platform (Windows) does not have."
        )
        raise ConfigurationError(msg)
    return quota_bytes


class LocalStorage:
    """Files in a local directory (ADR-0023 §11), for single-host deployments.

    `root` must exist and be a directory; it must not be inside any directory
    a web server serves. Files are written to a temporary name and renamed
    into place, with ``0700`` directories and ``0600`` files. Paths are opened
    relative to directory descriptors with ``O_NOFOLLOW`` where the platform
    supports it, so a symlink planted in the root is never followed; elsewhere
    (Windows) every resolved path is checked to stay under the root.
    """

    def __init__(self, root: str | os.PathLike[str], *, quota_bytes: int | None = None) -> None:
        path = Path(root)
        if not path.is_dir():
            msg = f"LocalStorage: {os.fspath(root)!r} is not an existing directory."
            raise ConfigurationError(msg)
        limit = _check_quota(quota_bytes)
        self._quota_bytes = limit
        self._root = path.resolve()
        self._dir_fd = _DIR_FD
        self._quota = (
            None if limit is None else _Quota(self._root, limit, cast("ModuleType", _FCNTL))
        )

    def __repr__(self) -> str:
        if self._quota_bytes is None:
            return f"LocalStorage({os.fspath(self._root)!r})"
        return f"LocalStorage({os.fspath(self._root)!r}, quota_bytes={self._quota_bytes})"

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
        reservation = None if self._quota is None else self._quota.begin(directory, temp)

        def rename() -> None:
            os.rename(temp, name, src_dir_fd=dir_fd, dst_dir_fd=dir_fd)

        try:
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
            open_temp = functools.partial(os.open, temp, flags, 0o600, dir_fd=dir_fd)

            def discard_temp(opened: int) -> None:  # opened after a cancellation
                try:
                    os.close(opened)
                finally:
                    _unlink_quietly(temp, dir_fd)

            try:
                fd = await _in_thread(open_temp, discard=discard_temp)
            except BaseException:  # failed or cancelled: the reservation is given back
                if reservation is not None:
                    await _run_to_end(reservation.quota.release(reservation))
                raise
            try:
                try:
                    async for chunk in chunks:
                        for piece in _pieces(chunk):  # reserved before it is written
                            if reservation is not None:
                                await reservation.quota.reserve(reservation, len(piece))
                            await _in_thread(functools.partial(_write_all, fd, piece))
                    await _in_thread(functools.partial(os.fsync, fd))
                finally:
                    os.close(fd)
                if reservation is not None:
                    commit = functools.partial(reservation.quota.commit, reservation, rename)
                    await _in_thread(commit)  # renames on `dir_fd`: closed only after it
                else:
                    await _in_thread(rename)
            except BaseException:  # nothing may remain: not even the temporary file
                _unlink_quietly(temp, dir_fd)
                if reservation is not None:
                    await _run_to_end(reservation.quota.release(reservation))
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
        if self._quota is None:
            await asyncio.to_thread(self._delete, directory, name)
            return

        def delete(root_fd: int) -> int | None:
            return _remove(root_fd, directory, name)

        await self._quota.deleting(delete)  # lowers the usage by what it removed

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
            _remove(root_fd, directory, name)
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


def _remove(root_fd: int, directory: str, name: str) -> int | None:
    """Unlink `directory/name` (and the directory once empty).

    Return the ``lstat`` size of a regular file it removed (what the quota
    counted), 0 for anything else it removed, ``None`` when nothing was there.
    """
    try:
        dir_fd = os.open(directory, _DIRECTORY_FLAGS, dir_fd=root_fd)
    except OSError:  # missing, or a planted link or file: nothing of ours
        return None
    try:
        try:
            info = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            return None
    finally:
        os.close(dir_fd)
        with contextlib.suppress(OSError):  # not empty (another file), or already gone
            os.rmdir(directory, dir_fd=root_fd)
    return info.st_size if stat.S_ISREG(info.st_mode) else 0


def _unlink_quietly(name: str, dir_fd: int) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(name, dir_fd=dir_fd)
