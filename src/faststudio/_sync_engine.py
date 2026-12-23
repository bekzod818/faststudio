"""A host's synchronous SQLAlchemy ``Engine`` behind a real ``AsyncEngine`` (ADR-0027).

FastStudio's core stays async. When the host gives a sync ``Engine`` (or a
``sessionmaker`` bound to one), FastStudio builds an ``AsyncEngine`` whose
"DBAPI connections" are checkouts from the host engine's own pool, each pinned
to a worker thread. Every DBAPI call runs on that thread and is awaited through
SQLAlchemy's greenlet bridge, as with ``aiosqlite``, so the event loop never
blocks.

Resource bounds (ADR-0027 §2, §5):

- checkouts are capped per host pool (the cap table in `_limits`);
- waiting for a slot always has a finite bound, then raises
  ``sqlalchemy.exc.TimeoutError``;
- a slot is released only on the worker thread, after the connection is back
  in the host pool, never when the awaiting request is cancelled; so live
  worker threads and checked-out host connections never exceed the cap;
- a worker then waits idle for the next checkout, holding no slot, and exits
  after `WORKER_IDLE_TIMEOUT` unused; a new thread starts only when none is
  idle, so idle workers stay within the cap too.

Everything that depends on SQLAlchemy internals lives here, behind
feature-detected shims (§4). This module is private.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import contextvars
import copy
import datetime
import decimal
import functools
import inspect
import itertools
import logging
import math
import os
import queue
import sys
import threading
import traceback
import types
import uuid
import weakref
from collections.abc import Callable, Iterator, Mapping
from typing import TYPE_CHECKING, Any, TypeVar, cast

from sqlalchemy import event as sa_event
from sqlalchemy import exc as sa_exc
from sqlalchemy import pool as sa_pool
from sqlalchemy import util as sa_util
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.engine import base as _engine_base
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.util import concurrency as _concurrency

from faststudio.exceptions import ConfigurationError

if TYPE_CHECKING:
    from sqlalchemy.engine.characteristics import ConnectionCharacteristic
    from sqlalchemy.engine.default import DefaultExecutionContext
    from sqlalchemy.engine.interfaces import DBAPIConnection, DBAPICursor, Dialect
    from sqlalchemy.pool import PoolProxiedConnection

__all__ = ["coerce_sessionmaker", "wrap_engine"]

logger = logging.getLogger("faststudio.sync_engine")

_T = TypeVar("_T")

# --------------------------------------------------------------------------- shims (§4)

# Resolved with getattr: a SQLAlchemy without them must not break ``import faststudio``
# or async engines; only wrapping a sync engine is then refused (`_check_engine`).
#: SQLAlchemy 2.1 renamed ``await_only`` to ``await_`` (the old name goes in 2.2).
_AWAIT: Callable[[Any], Any] | None = getattr(_concurrency, "await_", None) or getattr(
    _concurrency, "await_only", None
)
_IN_GREENLET: Callable[[], bool] | None = getattr(_concurrency, "in_greenlet", None)


def _await(awaitable: object) -> object:
    return cast("Callable[[Any], Any]", _AWAIT)(awaitable)


def _in_greenlet() -> bool:
    return cast("Callable[[], bool]", _IN_GREENLET)()


#: The engine class behind ``Engine.execution_options()``. Its instances share the
#: parent engine's event listeners (also those added later), which is how the host's
#: ``ConnectionEvents`` reach admin queries; without it, sync engines are refused.
_OPTION_ENGINE: type[Engine] | None = getattr(_engine_base, "OptionEngine", None)


# --------------------------------------------------------------------------- limits

#: The cap for pools without a usable size (``NullPool``, ``StaticPool``, ...).
DEFAULT_CAP = 32
#: The wait, in seconds, for pools without a usable positive finite ``timeout``.
DEFAULT_WAIT = 30.0
#: Worker thread names start with this (the test suite's leak guard relies on it).
THREAD_NAME_PREFIX = "faststudio-sync-db"
#: Seconds an idle worker waits for its next checkout before it exits (read at each wait).
WORKER_IDLE_TIMEOUT = 30.0
#: The supported sync drivers (ADR-0027 §4): CI runs the whole suite on each.
#: Others work but log a warning.
TESTED_DRIVERS = frozenset({"pysqlite", "psycopg2", "psycopg", "pymysql"})
_KNOWN_POOLS = (sa_pool.QueuePool, sa_pool.NullPool, sa_pool.StaticPool)
_REFUSED_POOLS = (sa_pool.SingletonThreadPool, sa_pool.AssertionPool)

_LOCK = threading.RLock()
#: One-time warnings already logged (driver and pool class names).
_WARNED: set[str] = set()
#: Cap state per host pool, and the last state each host engine used (so a pool that
#: ``host.dispose()`` replaced keeps the old one's checkouts counted); wrapper engines
#: per host engine. Values never hold the key.
_POOL_STATES: weakref.WeakKeyDictionary[sa_pool.Pool, _PoolState] = weakref.WeakKeyDictionary()
_ENGINE_STATES: weakref.WeakKeyDictionary[Engine, _PoolState] = weakref.WeakKeyDictionary()
_WRAPPERS: weakref.WeakKeyDictionary[Engine, weakref.ref[AsyncEngine]] = weakref.WeakKeyDictionary()
#: Every worker created in this process (for the fork reset, `_after_fork_in_child`).
_WORKERS: weakref.WeakSet[_Worker] = weakref.WeakSet()
#: The process whose cap states and workers these are: set again by the fork reset.
_PID = os.getpid()
_DIALECT_CLASSES: dict[type[Dialect], type[Dialect]] = {}
_ENGINE_CLASSES: dict[type[Engine], type[Engine]] = {}


def _limits(pool: sa_pool.Pool) -> tuple[int, float, bool]:
    """Return (cap, wait in seconds, one shared worker thread) for a host pool."""
    timeout: object = None
    cap = DEFAULT_CAP
    if isinstance(pool, sa_pool.QueuePool):
        overflow: int = getattr(pool, "_max_overflow", -1)
        cap = pool.size() + overflow if overflow >= 0 else DEFAULT_CAP
        timeout = pool.timeout()
    usable = isinstance(timeout, int | float) and math.isfinite(timeout) and timeout > 0
    wait = float(cast("float", timeout)) if usable else DEFAULT_WAIT
    return cap, wait, isinstance(pool, sa_pool.StaticPool)


def _state_for(host: Engine) -> _PoolState:
    """Return the cap state shared by every wrapper over `host`'s pool.

    ``host.dispose()`` swaps in a new pool while checkouts from the old one may
    still be out; the new pool inherits the engine's state, so they still count
    (its limits are those the state was created with). ``execution_options()``
    variants share their root engine's pool, so they inherit the root's state
    too, and the root always maps to the state of its current pool: the one
    `_stop_idle_workers` stops.
    """
    with _LOCK:
        pool = host.pool
        root = _root_engine(host)
        state = _POOL_STATES.get(pool)
        if state is None:
            state = (
                _ENGINE_STATES.get(host) or _ENGINE_STATES.get(root) or _PoolState(*_limits(pool))
            )
            _POOL_STATES[pool] = state
        _ENGINE_STATES[host] = state
        _ENGINE_STATES[root] = state
        return state


# --------------------------------------------------------------------------- worker threads


class _WorkerStoppedError(RuntimeError):
    """A call reached a connection whose worker has already been given back.

    Not a `FastStudioError`: it surfaces where a driver error would (inside
    SQLAlchemy, like a call on a closed DBAPI connection), not as a FastStudio
    configuration or API error; the API maps it like any other database error.
    """


def _settle(waiter: asyncio.Future[object], result: object, error: BaseException | None) -> None:
    if waiter.done():  # the caller stopped waiting (cancelled); the work still ran
        return
    if error is None:
        waiter.set_result(result)
    else:
        waiter.set_exception(error)


class _Worker(threading.Thread):
    """One daemon thread running queued calls in order; it never drops a queued call.

    Between checkouts it waits idle; `retire_idle`, asked after each
    `WORKER_IDLE_TIMEOUT` without a call, decides whether it exits then.
    """

    _ids = itertools.count(1)

    def __init__(self, retire_idle: Callable[[_Worker], bool] | None = None) -> None:
        super().__init__(name=f"{THREAD_NAME_PREFIX}-{next(self._ids)}", daemon=True)
        self._calls: queue.SimpleQueue[Callable[[], None] | None] = queue.SimpleQueue()
        self._guard = threading.Lock()
        self._stopped = False
        self._retire_idle = retire_idle
        _WORKERS.add(self)

    def run(self) -> None:
        """Run queued calls until `stop`, or until retired while idle.

        Each call is dropped once run: one kept while the thread waits for the
        next would keep its objects alive (a dropped connection's last cursor
        call would pin it, and its finalizer would never give it back).
        """
        while True:
            try:
                item = self._calls.get(timeout=WORKER_IDLE_TIMEOUT)
            except queue.Empty:
                if self._retire_idle is not None and self._retire_idle(self):
                    return
                continue
            if item is None:
                return
            item()
            del item

    def _put(self, item: Callable[[], None]) -> bool:
        with self._guard:
            if not self._stopped:
                self._calls.put(item)
            return not self._stopped

    def forget_after_fork(self) -> None:
        """In a forked child, where this thread does not exist: refuse every later call.

        A call queued here would never run, and its caller would wait forever.
        """
        self._guard = threading.Lock()  # another thread may have held it at the fork
        self._stopped = True

    def stop(self) -> None:
        """Exit after the calls queued so far; later calls are refused."""
        with self._guard:
            self._stopped = True
            self._calls.put(None)

    def post(self, fn: Callable[[], object], context: contextvars.Context | None = None) -> None:
        """Run `fn` on this thread, in `context` (default: the caller's); don't wait.

        Any error, even a `BaseException`, is logged and dropped: the worker
        must keep running the calls queued after it (a ``StaticPool`` shares it).
        """
        run_in = contextvars.copy_context() if context is None else context.copy()

        def item() -> None:
            try:
                run_in.run(fn)
            except BaseException:  # the thread must outlive any posted call
                _log_failure("A background database call failed")

        self._put(item)

    def call(self, fn: Callable[..., _T], *args: object) -> _T:
        """Run ``fn(*args)`` here and await it from SQLAlchemy's greenlet.

        The call runs in a copy of the awaiting task's context, so host pool
        events see the request's context variables. Cancelling the awaiting
        task never cancels the call: it still runs, in order.
        """
        if not _in_greenlet():
            msg = (
                "FastStudio's sync engine wrapper was called outside SQLAlchemy's greenlet; "
                "use the AsyncEngine / AsyncSession API."
            )
            raise sa_exc.MissingGreenlet(msg)
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[object] = loop.create_future()
        context = contextvars.copy_context()

        def item() -> None:
            result: _Boxed | None = None
            error: BaseException | None = None
            try:
                result = _Boxed(context.run(fn, *args))
            except BaseException as exc:  # handed to the awaiting greenlet, sanitized
                error = _handed_back(exc)
            with contextlib.suppress(RuntimeError):  # the loop is closed: nobody waits
                loop.call_soon_threadsafe(_settle, waiter, result, error)

        if not self._put(item):
            msg = "The database connection is closed."
            raise _WorkerStoppedError(msg)
        return cast("_T", cast("_Boxed", _await(waiter))._value)


class _Boxed:
    """A worker call's result on its way to the greenlet.

    SQLAlchemy's ``greenlet_spawn`` keeps the last value it passed on in a
    local; boxed, a traceback through that frame holds no driver object.
    """

    __slots__ = ("_value",)

    def __init__(self, value: object) -> None:
        self._value = value


def _log_failure(what: str) -> None:
    """Log the exception being handled at debug level, as its type and code lines only.

    Never the exception object (``exc_info``): a handler that keeps records
    would keep its worker traceback, whose frames hold driver objects, alive.
    Never its message: a driver message can carry bound values.
    """
    if logger.isEnabledFor(logging.DEBUG):
        error = sys.exc_info()[1]
        frames = "".join(traceback.format_tb(error.__traceback__ if error else None))
        logger.debug("%s (%s):\n%s", what, type(error).__name__, frames)


def _handed_back(error: BaseException) -> BaseException:
    """Return `error`, raised on the worker, as the event loop may see it.

    Its traceback (worker frames whose locals hold the driver cursor and
    connection) is logged at debug level, as text without values, and cut;
    driver objects in it or its chain are stripped (`_sanitized`).
    """
    if logger.isEnabledFor(logging.DEBUG):
        frames = "".join(traceback.format_tb(error.__traceback__))
        logger.debug("A database call failed on the worker (%s):\n%s", type(error).__name__, frames)
    try:
        return _sanitized(error)
    except Exception:  # never let the worker die, nor hand back the unsanitized error
        _log_failure("Sanitizing a database error failed")
        msg = f"A database call failed ({type(error).__name__}); its error could not be passed on."
        return RuntimeError(msg)


def _instance_dict(error: BaseException) -> dict[str, object]:
    """Return a copy of `error`'s instance attributes, without creating its ``__dict__``.

    Reading ``error.__dict__`` creates an empty one, and ``psycopg2`` then
    pickles (and copies) its errors without ``pgcode`` and ``pgerror``.
    """
    reduced = BaseException.__reduce__(error)
    return dict(cast("dict[str, object]", reduced[2])) if len(reduced) > 2 else {}  # noqa: PLR2004


def _error_fields(error: BaseException) -> dict[str, object]:
    """Return what an exception carries: ``args``, instance and slot/C-member attributes."""
    fields = _instance_dict(error)
    for cls in type(error).__mro__:
        for name, attr in vars(cls).items():
            if isinstance(attr, types.MemberDescriptorType) and not name.startswith("__"):
                fields[name] = getattr(error, name, None)  # psycopg2's Error.cursor
    fields["args"] = error.args
    return fields


def _is_clean(error: BaseException) -> bool:
    """Whether every field of `error` is data or an exception (sanitized on its own)."""
    return all(
        isinstance(value, BaseException) or _is_plain(value)
        for value in _error_fields(error).values()
    )


def _message(error: BaseException) -> str:
    try:
        return str(error)
    except Exception:  # a broken __str__
        return type(error).__name__


def _sanitized(error: BaseException, seen: dict[int, BaseException] | None = None) -> BaseException:
    """Return `error` with no driver object reachable from it (ADR-0027 §2, T14).

    An exception holding only data is kept; one holding a driver object (a
    ``psycopg2`` error's ``cursor``, a ``psycopg`` error's result and
    connection) is replaced by a copy without it (`_stripped`). Its cause and
    context are sanitized the same way, and every traceback is cut.
    """
    seen = {} if seen is None else seen
    if id(error) in seen:
        return seen[id(error)]
    clean = error if _is_clean(error) else _stripped(error)
    seen[id(error)] = clean
    clean.with_traceback(None)
    for name, value in _error_fields(clean).items():
        if isinstance(value, BaseException):
            _set_field(clean, name, _sanitized(value, seen))
    # The exception's own __setattr__ may refuse writes: these are BaseException's.
    chain = {"__cause__": error.__cause__, "__context__": error.__context__}
    for name, linked in chain.items():
        if linked is not None:
            object.__setattr__(clean, name, _sanitized(linked, seen))
    object.__setattr__(clean, "__suppress_context__", error.__suppress_context__)
    return clean


def _set_field(error: BaseException, name: str, value: object) -> None:
    if name in _instance_dict(error):
        error.__dict__[name] = value
    else:
        setattr(error, name, value)


def _stripped(error: BaseException) -> BaseException:
    """Copy `error` without its driver objects; else a plain error of its class, with its message.

    The copy (by pickling protocol, as drivers support it) keeps the class,
    ``args`` and data fields, so SQLAlchemy and FastStudio still map it
    (SQLSTATE, error numbers); fields holding driver objects become None.
    """
    message = _message(error)
    try:
        duplicate: BaseException | None = copy.copy(error)
    except Exception:  # not copyable
        duplicate = None
    if duplicate is not None:
        try:
            for name, value in _error_fields(duplicate).items():
                if name == "args" and not _is_plain(value):
                    duplicate.args = (message,)
                elif not isinstance(value, BaseException) and not _is_plain(value):
                    _set_field(duplicate, name, None)
        except Exception:  # a read-only field
            duplicate = None
    if duplicate is not None and _is_clean(duplicate):
        return duplicate
    return _plain_error(error, message)


def _plain_error(error: BaseException, message: str) -> BaseException:
    """Return the nearest class of `error` (the driver's DBAPI class first) built from `message`."""
    classes = [cls for cls in type(error).__mro__ if issubclass(cls, BaseException)]
    for cls in classes[:-1]:
        candidate = _built(cls, message)
        if candidate is not None and _is_clean(candidate):
            return candidate
    return BaseException(message)


def _built(cls: type[BaseException], message: str) -> BaseException | None:
    """Return ``cls(message)``, or None if its constructor wants more."""
    try:
        return cls(message)
    except Exception:  # a constructor wanting other arguments: the caller tries the base
        return None


# --------------------------------------------------------------------------- the cap


class _PoolState:
    """The concurrency cap of one host pool, shared by every wrapper over it.

    A slot is taken before a checkout gets its worker and released by that
    worker after the connection is back in the host pool. Waiters are served in
    order; the hand-off survives a waiter that stops waiting at the same time.

    A worker whose checkout ended waits idle, holding no slot, and serves a
    later checkout; it exits after `WORKER_IDLE_TIMEOUT` unused, or when a
    wrapper over the pool is disposed. A new thread starts only when no worker
    is idle, after exited ones are joined, so live threads (busy, idle or
    exiting) never outnumber the cap.
    """

    def __init__(self, cap: int, wait: float, shared_thread: bool) -> None:
        self.cap = cap
        self.wait = wait
        self.shared_thread = shared_thread
        self.in_use = 0
        self._lock = threading.Lock()
        self._waiters: collections.deque[tuple[asyncio.AbstractEventLoop, asyncio.Future[None]]]
        self._waiters = collections.deque()
        #: Hand-offs scheduled on a waiter's loop but not yet run there.
        self._handoffs: dict[asyncio.Future[None], asyncio.AbstractEventLoop] = {}
        self._exiting: list[threading.Thread] = []
        #: Idle workers, the most recently used last (taken first: the others can time out).
        self._idle: list[_Worker] = []
        self._shared: _Worker | None = None
        self._shared_users = 0

    async def acquire(self) -> None:
        """Take a slot, waiting at most `wait` seconds (then ``sqlalchemy.exc.TimeoutError``)."""
        loop = asyncio.get_running_loop()
        with self._lock:
            self._reclaim_locked()
            if self.in_use < self.cap and not self._waiters:
                self.in_use += 1
                return
            waiter: asyncio.Future[None] = loop.create_future()
            entry = (loop, waiter)
            self._waiters.append(entry)
        try:
            async with asyncio.timeout(self.wait):
                await waiter
        except BaseException as exc:
            with self._lock:
                queued = entry in self._waiters
                if queued:
                    self._waiters.remove(entry)
            if not queued and waiter.done() and not waiter.cancelled():
                self.release()  # granted just as the wait ended: pass it on
            if isinstance(exc, TimeoutError):
                msg = (
                    f"FastStudio's sync engine wrapper: all {self.cap} connection slot(s) of the "
                    f"host pool are in use; waited {self.wait:g} s."
                )
                raise sa_exc.TimeoutError(msg) from None
            raise

    def release(self) -> None:
        """Free one slot (from any thread): hand it to the oldest live waiter, if any."""
        with self._lock:
            self._release_locked()

    def _release_locked(self) -> None:
        self._reclaim_locked()
        self._hand_on_locked()

    def _reclaim_locked(self) -> None:
        """Take back slots handed to a loop that closed before running the hand-off.

        (Sequential ``asyncio.run()`` calls over one host pool.) A loop that
        stops without closing keeps its slot until it is closed.
        """
        lost = [waiter for waiter, loop in self._handoffs.items() if loop.is_closed()]
        for waiter in lost:
            del self._handoffs[waiter]
            self._hand_on_locked()

    def _hand_on_locked(self) -> None:
        while self._waiters:
            loop, waiter = self._waiters.popleft()
            try:
                loop.call_soon_threadsafe(self._grant, waiter)
            except RuntimeError:  # that waiter's event loop is closed
                continue
            self._handoffs[waiter] = loop
            return
        self.in_use -= 1

    def _grant(self, waiter: asyncio.Future[None]) -> None:
        with self._lock:  # running here means this loop isn't closed: never reclaimed
            self._handoffs.pop(waiter, None)
        if waiter.done():  # it stopped waiting meanwhile: pass the slot on
            self.release()
        else:
            waiter.set_result(None)

    def lease(self) -> _Worker:
        """Return the worker thread of a new checkout; call while holding a slot.

        An idle worker is reused. Threads listed as exiting are joined first
        (they have nothing left to run), so live workers never outnumber the
        cap. The join is bounded: such a thread has only to return, but until
        then this checkout (on the event loop) waits for it.
        """
        with self._lock:
            for thread in self._exiting:
                thread.join()
            self._exiting.clear()
            if self._shared is not None and self._shared.is_alive():
                self._shared_users += 1
                return self._shared
            self._shared = None  # gone (a forked child has none of its parent's threads)
            worker = None
            while worker is None and self._idle:
                worker = self._idle.pop()
                if not worker.is_alive():  # never reuse a thread that is gone
                    worker = None
            if worker is None:
                worker = _Worker(self._retire_idle)
                worker.start()
            if self.shared_thread:
                self._shared, self._shared_users = worker, 1
            return worker

    def finish(self, worker: _Worker) -> None:
        """End a checkout, on its worker thread: the worker goes idle if unused; free the slot."""
        with self._lock:
            idle = True
            if worker is self._shared:
                self._shared_users -= 1
                idle = self._shared_users == 0
                if idle:
                    self._shared = None
            if idle:
                self._idle.append(worker)
            self._release_locked()

    def _retire_idle(self, worker: _Worker) -> bool:
        """On an idle worker's timeout: list it as exiting if it is still idle.

        It only tries the lock: `lease` holds it while joining exiting
        threads, and `stop_idle_locked` may have listed this one meanwhile.
        If the lock is taken it stays idle and asks again after the next
        timeout. Once listed, it returns without taking the lock again.
        """
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if worker not in self._idle:
                return False  # leased, or already stopped
            self._idle.remove(worker)
            worker.stop()
            self._exiting.append(worker)
            return True
        finally:
            self._lock.release()

    def reset_after_fork(self) -> None:
        """In a forked child: forget the parent's checkouts, waiters and threads.

        None of the parent's worker threads exist here, so its checkouts can
        never be given back: their slots are freed now (their wrapper
        connections refuse every call, see `_Worker.forget_after_fork`).
        Their driver connections belong to the parent: SQLAlchemy's recipe,
        ``host.dispose(close=False)`` in the child, keeps the host pool from
        handing them out again.
        """
        self._lock = threading.Lock()  # another thread may have held it at the fork
        self.in_use = 0
        self._waiters.clear()
        self._handoffs.clear()
        self._exiting.clear()
        self._idle.clear()
        self._shared, self._shared_users = None, 0

    def stop_idle(self) -> None:
        """Stop the idle workers (a wrapper over this pool was disposed)."""
        with self._lock:
            self.stop_idle_locked()

    def stop_idle_locked(self) -> None:
        """`stop_idle`, with the lock held; they exit without needing it."""
        for worker in self._idle:
            worker.stop()
            self._exiting.append(worker)
        self._idle.clear()


def _after_fork_in_child() -> None:
    """Reset the cap states and workers a forked child inherited.

    (gunicorn ``--preload``, Celery prefork, ``multiprocessing`` with fork.)
    The child has none of the parent's threads.
    """
    global _LOCK, _PID  # noqa: PLW0603 - another thread may have held it at the fork
    _LOCK = threading.RLock()
    for worker in list(_WORKERS):
        worker.forget_after_fork()
    states = {id(state): state for state in [*_POOL_STATES.values(), *_ENGINE_STATES.values()]}
    for state in states.values():
        state.reset_after_fork()
    _PID = os.getpid()  # last: the states and workers are this process's now


# Where there is no fork (Windows), nothing to register.
getattr(os, "register_at_fork", lambda **_: None)(after_in_child=_after_fork_in_child)


def _characteristics(dialect: Dialect) -> Mapping[str, ConnectionCharacteristic]:
    """Return the per-connection settings ``execution_options`` can change (``DefaultDialect``)."""
    found: Mapping[str, ConnectionCharacteristic] = getattr(
        dialect, "connection_characteristics", {}
    )
    return found


def _restore(
    proxied: PoolProxiedConnection,
    changed: set[str] | None,
    originals: dict[str, object] | None,
    dialect: Dialect | None,
) -> None:
    """Put the host connection back as it was checked out, on the worker.

    1. Roll back, always: SQLAlchemy skips its rollback when it terminates a
       connection (cancellation, garbage collection), and the host pool may
       not reset returned connections (``pool_reset_on_return=None``). A
       cancelled admin write, flushed but never committed, must not reach
       the host's next ``commit()``, nor keep its locks.
    2. Put back driver attributes written through the wrapper, to their
       values before the first write (in reverse order).
    3. Reset the connection characteristics the wrapper set (isolation
       level, ...) with the host's dialect, to its defaults: SQLAlchemy
       skips that on terminate too.
    """
    dbapi_connection = cast("DBAPIConnection", proxied.dbapi_connection)
    dbapi_connection.rollback()
    for name, value in reversed(list((originals or {}).items())):
        setattr(dbapi_connection, name, value)
    if changed and dialect is not None:
        for name in sorted(changed):
            _characteristics(dialect)[name].reset_characteristic(dialect, dbapi_connection)


def _give_back(
    state: _PoolState,
    worker: _Worker,
    proxied: PoolProxiedConnection | None,
    *,
    invalidated: list[BaseException | None] | None = None,
    changed: set[str] | None = None,
    originals: dict[str, object] | None = None,
    dialect: Dialect | None = None,
) -> None:
    """On the worker: return the host connection to the host pool, then end the checkout.

    A connection the wrapper pool invalidated (a disconnect, an explicit
    ``invalidate()``) is invalidated in the host pool too, so it is never
    reused; one invalidated by an exit exception (cancellation) is returned.
    Every connection returned is first rolled back and restored (`_restore`);
    if that fails in any way, it is invalidated instead of returned.
    """
    try:
        if proxied is None:
            return
        error = invalidated[0] if invalidated else None
        if invalidated and not (error is not None and sa_util.is_exit_exception(error)):
            proxied.invalidate(error)
            return
        try:
            _restore(proxied, changed, originals, dialect)
        except BaseException as exc:  # never hand the host a connection in an unknown state
            _log_failure("Rolling back or restoring a connection failed")
            proxied.invalidate(exc)
            return
        proxied.close()
    finally:
        state.finish(worker)


# --------------------------------------------------------------------------- DBAPI adapters


#: Driver methods known to return driver objects (cursors, blobs, generators bound
#: to the driver connection); refused before they run. `_plain` catches the rest.
_DRIVER_OBJECT_METHODS = frozenset(
    {
        "backup",
        "blobopen",
        "copy",
        "executescript",
        "iterdump",
        "lobject",
        "notifies",
        "pipeline",
        "stream",
        "transaction",
        "xid",
    }
)
_PLAIN_SCALARS = (
    type(None),
    bool,
    int,
    float,
    complex,
    str,
    bytes,
    decimal.Decimal,
    datetime.date,
    datetime.time,
    datetime.timedelta,
    uuid.UUID,
)
_PLAIN_DEPTH = 4


def _is_plain(value: object, depth: int = 0) -> bool:
    """Whether `value` is data, holding nothing bound to the driver connection."""
    if isinstance(value, _PLAIN_SCALARS):
        return True
    if depth >= _PLAIN_DEPTH:
        return False
    if isinstance(value, tuple | list | set | frozenset):
        return all(_is_plain(item, depth + 1) for item in value)
    if isinstance(value, dict):
        return all(_is_plain(k, depth + 1) and _is_plain(v, depth + 1) for k, v in value.items())
    return False


def _refuse(name: str, error: type[Exception]) -> Exception:
    msg = (
        f"{name} gives a driver object, which FastStudio's sync engine wrapper keeps on its "
        "worker thread (used elsewhere, or after the connection went back to the host pool, "
        "it would reach a connection serving another checkout). Use the wrapped connection's "
        "cursor() or execute() instead."
    )
    return error(msg)


def _plain(value: object, name: str, error: type[Exception]) -> object:
    """Return `value` if it is data; refuse a driver object.

    Called on the worker, so a refused object never leaves it (the refusal
    is sanitized like any error raised there).
    """
    if _is_plain(value):
        return value
    raise _refuse(name, error)


#: What `_attribute` returns for a driver method (the method itself stays on the worker).
_METHOD = object()


def _attribute(target: Callable[[], object], name: str) -> object:
    """On the worker: a driver attribute's value if data, `_METHOD` for a method."""
    value = getattr(target(), name)
    if inspect.isroutine(value):  # not callable(): sqlite3.Connection is callable
        return _METHOD
    return _plain(value, name, AttributeError)


def _forward(connection: _Connection, target: Callable[[], object], name: str) -> object:
    """Read a driver attribute, or wrap a driver method, on the worker; data only.

    `target` returns the driver object, on the worker: nothing on the event
    loop (locals, closures, a ``functools.partial``) holds it.
    """
    if name in _DRIVER_OBJECT_METHODS:
        raise _refuse(name, AttributeError)
    value = connection._call(_attribute, target, name)
    if value is _METHOD:
        return _DriverMethod(connection, target, name)
    return value


class _DriverMethod:
    """A driver method, called on the worker; its result must be data."""

    __slots__ = ("_connection", "_name", "_target")

    def __init__(self, connection: _Connection, target: Callable[[], object], name: str) -> None:
        self._connection = connection
        self._target = target
        self._name = name

    def __call__(self, *args: object, **kw: object) -> object:
        target, name = self._target, self._name

        def call() -> object:
            result = getattr(target(), name)(*args, **kw)
            return _plain(result, f"{name}()", TypeError)

        return self._connection._call(call)

    def __repr__(self) -> str:
        return f"<driver method {self._name!r} (FastStudio sync engine wrapper)>"


#: What `_ConnectionInfo` reads from the driver connection's ``info``: only what
#: SQLAlchemy's psycopg dialect reads (``get_isolation_level`` and two-phase).
_INFO_ATTRIBUTES = frozenset({"transaction_status"})


class _ConnectionInfo:
    """A read-only view of a driver connection's ``info`` (psycopg 3's ``ConnectionInfo``).

    ``info`` itself is a driver object, so the data-only check refuses it.
    This view reads only `_INFO_ATTRIBUTES`, on the worker, each checked to
    be data; every other name, and every write, is refused.
    """

    __slots__ = ("_connection",)

    _connection: _Connection

    def __init__(self, connection: _Connection) -> None:
        object.__setattr__(self, "_connection", connection)

    def __getattr__(self, name: str) -> object:
        if name not in _INFO_ATTRIBUTES:
            msg = f"info.{name} is not exposed by FastStudio's sync engine wrapper."
            raise AttributeError(msg)
        connection = self._connection
        return connection._call(
            lambda: _plain(getattr(connection._dbapi.info, name), f"info.{name}", AttributeError)
        )

    def __setattr__(self, name: str, value: object) -> None:
        msg = "The connection's info is read-only through FastStudio's sync engine wrapper."
        raise AttributeError(msg)


#: Asks `_Connection.cursor` for a lazily fetched cursor of the driver's default class.
_LAZY = object()


class _Cursor:
    """A DBAPI cursor on the worker; rows are buffered after each execute.

    A cursor asked for with arguments (a ``psycopg2`` named cursor, a
    ``pymysql`` ``SSCursor``) is server-side: its rows are fetched lazily, as
    are those of SQLite's streamed results (`_LAZY`).
    """

    __slots__ = (
        "_connection",
        "_cursor",
        "_rows",
        "_server_side",
        "arraysize",
        "description",
        "lastrowid",
        "rowcount",
    )

    _connection: _Connection
    _cursor: DBAPICursor
    _rows: collections.deque[object]
    _server_side: bool
    arraysize: int
    description: object
    lastrowid: object
    rowcount: int

    def __init__(
        self,
        connection: _Connection,
        args: tuple[object, ...],
        kw: dict[str, object],
        *,
        server_side: bool = False,
    ) -> None:
        self._connection = connection
        self._server_side = server_side or bool(args or kw)
        self._cursor = connection._call(lambda: connection._dbapi.cursor(*args, **kw))
        self._rows = collections.deque()
        self.description = None
        self.rowcount = -1
        self.lastrowid = None
        self.arraysize = 1

    def _run(self, method: str, *args: object) -> None:
        def run() -> tuple[object, int, object, list[object]]:
            cursor = self._cursor
            getattr(cursor, method)(*args)
            description: object = cursor.description  # None without a result set
            buffer = description is not None and not self._server_side
            rows = list(cursor.fetchall()) if buffer else []
            return description, cursor.rowcount, getattr(cursor, "lastrowid", None), rows

        self.description, self.rowcount, self.lastrowid, rows = self._connection._call(run)
        self._rows = collections.deque(rows)

    def execute(self, operation: object, parameters: object = None) -> None:
        """Run a statement; buffer its rows unless server-side."""
        if parameters is None:
            self._run("execute", operation)
        else:
            self._run("execute", operation, parameters)

    def executemany(self, operation: object, seq_of_parameters: object) -> None:
        """Run a statement once per parameter set."""
        self._run("executemany", operation, seq_of_parameters)

    def _fetch(self, method: str, *args: object) -> object:
        """Fetch from a server-side cursor on the worker.

        Its ``description`` and ``rowcount`` are read again: a ``psycopg2``
        named cursor has them only after the first fetch.
        """

        def fetch() -> tuple[object, object, int]:
            cursor = self._cursor
            rows = getattr(cursor, method)(*args)
            return rows, cursor.description, cursor.rowcount

        rows, self.description, self.rowcount = self._connection._call(fetch)
        return rows

    def fetchone(self) -> object:
        """Return the next row, or None."""
        if self._server_side:
            return self._fetch("fetchone")
        return self._rows.popleft() if self._rows else None

    def fetchmany(self, size: int | None = None) -> list[object]:
        """Return up to `size` rows (default `arraysize`)."""
        size = self.arraysize if size is None else size
        if self._server_side:
            return list(cast("list[object]", self._fetch("fetchmany", size)))
        rows = self._rows
        return [rows.popleft() for _ in range(min(size, len(rows)))]

    def fetchall(self) -> list[object]:
        """Return the remaining rows."""
        if self._server_side:
            return list(cast("list[object]", self._fetch("fetchall")))
        rows = list(self._rows)
        self._rows.clear()
        return rows

    def __iter__(self) -> Iterator[object]:
        while (row := self.fetchone()) is not None:
            yield row

    @property
    def connection(self) -> _Connection:
        """The wrapped connection (the DBAPI extension; psycopg2's dialect reads its notices)."""
        return self._connection

    async def _async_soft_close(self) -> None:
        """Do nothing: SQLAlchemy >= 2.0.44 calls this, and the rows are already buffered."""

    def close(self) -> None:
        """Close on the worker, after the calls queued before.

        Never blocks: SQLAlchemy closes a buffered result's cursor outside its
        greenlet, when the result is consumed. Once the connection is closed
        its DBAPI connection may serve another checkout, so nothing more is
        sent: the driver cursor goes with the connection.
        """
        self._rows.clear()
        if not self._connection._closed:
            self._connection._worker.post(self._cursor.close)

    def __getattr__(self, name: str) -> object:  # nextset, setinputsizes, driver extras
        if name.startswith("_"):
            raise AttributeError(name)
        return _forward(self._connection, lambda: self._cursor, name)


class _Connection:
    """The wrapper pool's DBAPI connection: one host-pool checkout pinned to one worker."""

    __slots__ = (
        "__weakref__",
        "_changed",
        "_closed",
        "_dbapi",
        "_dialect",
        "_finalizer",
        "_invalidated",
        "_originals",
        "_proxied",
        "_state",
        "_worker",
    )

    _closed: bool
    _dbapi: DBAPIConnection
    _finalizer: weakref.finalize[Any, Any]
    _changed: set[str]
    _dialect: Dialect
    _invalidated: list[BaseException | None]
    _originals: dict[str, object]
    _proxied: PoolProxiedConnection
    _state: _PoolState
    _worker: _Worker

    def __init__(
        self,
        state: _PoolState,
        worker: _Worker,
        proxied: PoolProxiedConnection,
        dialect: Dialect,
        changed_by_default: set[str],
    ) -> None:
        init = object.__setattr__
        init(self, "_state", state)
        init(self, "_worker", worker)
        init(self, "_proxied", proxied)
        init(self, "_dbapi", proxied.dbapi_connection)
        init(self, "_closed", False)
        init(self, "_invalidated", [])
        #: Connection characteristics the wrapper sets, restored at give-back. Those of
        #: the engine's options are known now: SQLAlchemy sets them as it connects.
        init(self, "_changed", set(changed_by_default))
        init(self, "_dialect", dialect)
        #: Driver attributes written through the wrapper: their values before the first write.
        init(self, "_originals", {})
        # A connection dropped without close() still goes back (and frees its slot),
        # in the checkout's context, not that of whatever triggered the collection.
        give_back = functools.partial(
            _give_back,
            state,
            worker,
            proxied,
            invalidated=self._invalidated,
            changed=self._changed,
            originals=self._originals,
            dialect=dialect,
        )
        finalizer = weakref.finalize(self, worker.post, give_back, contextvars.copy_context())
        finalizer.atexit = False  # at exit the daemon workers are gone: nothing would run it
        init(self, "_finalizer", finalizer)

    def _call(self, fn: Callable[..., _T], *args: object) -> _T:
        """Run a driver call on the worker; refused once the connection is closed.

        A closed connection is (or soon is) back in the host pool, possibly
        serving another checkout, and a ``StaticPool`` shares one worker.
        """
        if self._closed:
            msg = "The database connection is closed."
            raise _WorkerStoppedError(msg)
        return self._worker.call(fn, *args)

    def cursor(self, *args: object, **kw: object) -> _Cursor:
        """Open a cursor on the worker.

        Arguments make it server-side (fetched lazily); `_LAZY` alone gives a
        lazily fetched cursor of the driver's default class (SQLite streams).
        """
        if args == (_LAZY,) and not kw:
            return _Cursor(self, (), {}, server_side=True)
        return _Cursor(self, args, kw)

    @property
    def info(self) -> _ConnectionInfo:
        """A read-only data view of the driver connection's ``info`` (psycopg); else no such."""

        def check() -> None:  # one worker call; no driver object on the event loop
            if not hasattr(self._dbapi, "info"):
                msg = f"{type(self._dbapi).__name__} has no attribute 'info'"
                raise AttributeError(msg)

        self._call(check)
        return _ConnectionInfo(self)

    def execute(self, operation: object, parameters: object = None) -> _Cursor:
        """Run a statement on a new cursor (the ``sqlite3`` shortcut); return the cursor."""
        cursor = _Cursor(self, (), {})
        cursor.execute(operation, parameters)
        return cursor

    def executemany(self, operation: object, seq_of_parameters: object) -> _Cursor:
        """Run a statement per parameter set on a new cursor; return the cursor."""
        cursor = _Cursor(self, (), {})
        cursor.executemany(operation, seq_of_parameters)
        return cursor

    def commit(self) -> None:
        """Commit on the worker."""
        self._call(self._driver_call, "commit")

    def rollback(self) -> None:
        """Roll back on the worker."""
        self._call(self._driver_call, "rollback")

    def _driver_call(self, name: str) -> object:
        """On the worker: call a driver connection method (none is bound on the event loop)."""
        return getattr(self._dbapi, name)()

    def _shutdown(self, *, wait: bool) -> None:
        if self._closed:
            return
        object.__setattr__(self, "_closed", True)
        self._finalizer.detach()
        give_back = functools.partial(
            _give_back,
            self._state,
            self._worker,
            self._proxied,
            invalidated=self._invalidated,
            changed=self._changed,
            originals=self._originals,
            dialect=self._dialect,
        )
        if wait:
            self._worker.call(give_back)
        else:
            self._worker.post(give_back)

    def close(self) -> None:
        """Return the host connection, queued behind any running statement."""
        self._shutdown(wait=_in_greenlet())

    def terminate(self) -> None:
        """Close without waiting (cancellation, invalidation, garbage collection)."""
        self._shutdown(wait=False)

    def __getattr__(self, name: str) -> object:  # isolation_level, create_function, ...
        if name.startswith("_"):
            raise AttributeError(name)
        return _forward(self, lambda: self._dbapi, name)

    def __setattr__(self, name: str, value: object) -> None:  # isolation_level, autocommit
        """Write a driver attribute on the worker; the give-back puts its old value back.

        SQLAlchemy's dialects set isolation and autocommit this way, so writes
        can't be refused; host code doing the same is undone like they are.
        """

        def write() -> None:  # the driver connection is only read on the worker
            dbapi_connection, originals = self._dbapi, self._originals
            if name not in originals:
                originals[name] = getattr(dbapi_connection, name)
            setattr(dbapi_connection, name, value)

        self._call(write)


def _checkout(host: Engine) -> _Connection:
    """Check out for the wrapper pool: a slot, a worker, then a host-pool checkout on it."""
    state = _state_for(host)
    _await(state.acquire())
    try:
        worker = state.lease()
    except BaseException:
        state.release()
        raise
    received = _Boxed(None)  # a private slot: a traceback through here reaches no connection

    def check_out() -> PoolProxiedConnection:
        received._value = host.raw_connection()  # the host's pool, events and connect_args
        return received._value

    try:
        proxied = worker.call(check_out)
    except BaseException:
        # Failed, or cancelled while the worker was checking out: give the
        # connection back once it arrives (same thread, in order), then free the slot.
        worker.post(
            lambda: _give_back(state, worker, cast("PoolProxiedConnection | None", received._value))
        )
        raise
    dialect = host.dialect
    engine_wide = set(_characteristics(dialect)).intersection(host.get_execution_options())
    return _Connection(state, worker, proxied, dialect, engine_wide)


# --------------------------------------------------------------------------- dialect and engine


def _record_invalidation(
    dbapi_connection: object, _record: object, exception: BaseException | None
) -> None:
    """Remember a wrapper-pool invalidation, so the give-back invalidates the host's too."""
    # The wrapper pool only ever holds `_Connection`s (its creator is `_checkout`).
    cast("_Connection", dbapi_connection)._invalidated.append(exception)


def _do_terminate(self: Dialect, dbapi_connection: _Connection) -> None:
    dbapi_connection.terminate()


def _tracking_execution_options(base: type[Dialect]) -> Callable[..., None]:
    set_options = base.set_connection_execution_options

    def set_connection_execution_options(
        self: Dialect, connection: Connection, opts: Mapping[str, Any]
    ) -> None:
        """Record characteristics set per connection, so every give-back restores them.

        (``conn.execution_options(isolation_level=...)``; the engine's own are
        recorded at checkout.) Recorded before they are set: a set cancelled
        half-way is still undone.
        """
        names = set(_characteristics(self)).intersection(opts)
        if names:
            dbapi_connection = connection.connection.dbapi_connection
            cast("_Connection", dbapi_connection)._changed.update(names)
        set_options(self, connection, opts)

    return set_connection_execution_options


def _create_lazy_cursor(self: DefaultExecutionContext) -> DBAPICursor:
    """``ExecutionContext.create_server_side_cursor`` for SQLite: a lazily fetched cursor."""
    return self._dbapi_connection.cursor(_LAZY)


def _streaming(base: type[Dialect]) -> dict[str, object]:
    """Let SQLite stream (``yield_per``, ``stream_results``) through lazily fetched cursors.

    pysqlite has no server-side cursors, so SQLAlchemy would fetch every row at
    once and the wrapper buffer them all; its ``sqlite3`` cursor fetches lazily
    anyway, as aiosqlite's does. Server dialects keep their own.
    """
    if base.name != "sqlite" or base.supports_server_side_cursors:
        return {}
    context = base.execution_ctx_cls
    streaming_context = type(
        f"FastStudioThreaded{context.__name__}",
        (context,),
        {"__module__": __name__, "create_server_side_cursor": _create_lazy_cursor},
    )
    return {"supports_server_side_cursors": True, "execution_ctx_cls": streaming_context}


def _threaded_dialect_class(base: type[Dialect]) -> type[Dialect]:
    with _LOCK:
        cls = _DIALECT_CLASSES.get(base)
        if cls is None:
            namespace = {
                **_streaming(base),
                "__module__": __name__,
                "is_async": True,
                "has_terminate": True,
                "do_terminate": _do_terminate,
                "set_connection_execution_options": _tracking_execution_options(base),
                # Read from the class itself by SQLAlchemy; keep the host's answer.
                "supports_statement_cache": base.__dict__.get("supports_statement_cache"),
            }
            name = f"FastStudioThreaded{base.__name__}"
            cls = _DIALECT_CLASSES[base] = type(name, (base,), namespace)
        return cls


def _connect_params(host: Engine) -> Mapping[str, object]:
    """Return the DBAPI connect keywords of an engine from ``create_engine`` (else empty).

    They live in the closure of the pool's default creator; a host ``creator=``
    hides them.
    """
    creator = getattr(host.pool, "_creator", None)
    names = getattr(getattr(creator, "__code__", None), "co_freevars", ())
    cells = dict(zip(names, getattr(creator, "__closure__", None) or (), strict=False))
    params = getattr(cells.get("cparams"), "cell_contents", None)
    return params if isinstance(params, Mapping) else {}


def _warn_once(key: str, message: str, *args: object) -> None:
    with _LOCK:
        if key in _WARNED:
            return
        _WARNED.add(key)
    logger.warning(message, *args)


def _check_engine(host: object, role: str) -> Engine:
    """Refuse the configurations of ADR-0027 §3; warn about untested ones."""
    if isinstance(host, Connection):
        msg = (
            f"{role} is a sync Connection; FastStudio opens its own connections: "
            "pass the Engine instead."
        )
        raise ConfigurationError(msg)
    if not isinstance(host, Engine):
        msg = f"{role} must be an sqlalchemy Engine, got {type(host).__name__}."
        raise ConfigurationError(msg)
    if _AWAIT is None or _IN_GREENLET is None:
        msg = (
            f"{role} is a sync Engine, which needs SQLAlchemy's greenlet bridge (await_only, "
            "in_greenlet); this SQLAlchemy has none. FastStudio supports SQLAlchemy >= 2.0.30 "
            "with greenlet installed."
        )
        raise ConfigurationError(msg)
    if _OPTION_ENGINE is None:
        msg = (
            f"{role} is a sync Engine; FastStudio forwards its connection events with "
            "SQLAlchemy's OptionEngine, which this SQLAlchemy lacks. FastStudio supports "
            "SQLAlchemy >= 2.0.30."
        )
        raise ConfigurationError(msg)
    dialect = host.dialect
    if dialect.is_async:
        retrieve = getattr(AsyncEngine, "_retrieve_proxy_for_target", None)
        owner = retrieve(host, regenerate=False) if retrieve is not None else None
        msg = (
            f"{role} is the .sync_engine of an AsyncEngine: pass the AsyncEngine itself."
            if owner is not None
            else f"{role} uses the async driver {dialect.name}+{dialect.driver}: create it "
            "with create_async_engine(), or use a sync driver."
        )
        raise ConfigurationError(msg)
    pool = host.pool
    if isinstance(pool, _REFUSED_POOLS):
        msg = (
            f"{role} uses {type(pool).__name__}, which ties connections to one thread or one "
            "checkout; FastStudio runs each checkout on its own worker thread. Use the default "
            "QueuePool or a file database; for an in-memory SQLite database use "
            "poolclass=StaticPool with connect_args={'check_same_thread': False}."
        )
        raise ConfigurationError(msg)
    if _connect_params(host).get("check_same_thread"):
        msg = (
            f"{role} opens SQLite connections with check_same_thread=True (explicitly, or as "
            "SQLite's default for an in-memory database), but FastStudio's checkouts move "
            "between worker threads: pass connect_args={'check_same_thread': False}."
        )
        raise ConfigurationError(msg)
    if dialect.driver not in TESTED_DRIVERS:
        _warn_once(
            f"driver:{dialect.name}+{dialect.driver}",
            "The sync driver %s+%s is not one of FastStudio's supported sync drivers (%s); "
            "it may work, but it is untested.",
            dialect.name,
            dialect.driver,
            ", ".join(sorted(TESTED_DRIVERS)),
        )
    if not isinstance(pool, _KNOWN_POOLS):
        _warn_once(
            f"pool:{type(pool).__qualname__}",
            "FastStudio has not been tested with the pool class %s; it caps its checkouts "
            "at %d and waits at most %g s.",
            type(pool).__qualname__,
            DEFAULT_CAP,
            DEFAULT_WAIT,
        )
    return host


def _own_pool(self: Engine) -> sa_pool.Pool:
    return cast("sa_pool.Pool", self.__dict__["_faststudio_pool"])


def _set_own_pool(self: Engine, pool: sa_pool.Pool) -> None:
    self.__dict__["_faststudio_pool"] = pool


def _update_execution_options(self: Engine, **opt: object) -> None:
    """Apply options given later; the host's are inherited, none are applied at creation."""
    if opt:
        Engine.update_execution_options(self, **opt)


def _dispose(self: Engine, close: bool = True) -> None:
    """Replace the wrapper pool and stop idle workers; the host is not told it was disposed.

    (``Engine.dispose`` would fire ``engine_disposed`` on the joined events,
    so the host's own listeners would think the host was disposed.)
    """
    if close:
        self.pool.dispose()
    self.pool = self.pool.recreate()
    _state_for(cast("Engine", self.__dict__["_faststudio_host"])).stop_idle()


def _wrapper_engine_class() -> type[Engine]:
    """Return an ``OptionEngine`` class (the host's events, options, settings) with our pool."""
    base = cast("type[Engine]", _OPTION_ENGINE)
    with _LOCK:
        cls = _ENGINE_CLASSES.get(base)
        if cls is None:
            namespace = {
                "__module__": __name__,
                "pool": property(_own_pool, _set_own_pool),
                "update_execution_options": _update_execution_options,
                "dispose": _dispose,
            }
            cls = _ENGINE_CLASSES[base] = type("FastStudioThreadedEngine", (base,), namespace)
        return cls


def _forwards_events(engine: Engine, host: Engine) -> bool:
    """Whether `engine` dispatches to the host's listeners, also to those added later."""
    joined = getattr(engine.dispatch, "parent", None) is host.dispatch
    flag = inspect.getattr_static(type(engine), "_has_events", None)
    return joined and isinstance(flag, property)


def _build(host: Engine) -> AsyncEngine:
    base = type(host.dialect)
    _ = host.dialect.dispatch  # bind the dialect's event dispatcher to the host's dialect
    dialect: Dialect = object.__new__(_threaded_dialect_class(base))
    # Share the host dialect's state, so its initialization (server version,
    # type processors, isolation level, JSON serializers) is ours too.
    dialect.__dict__ = host.dialect.__dict__

    def creator() -> _Connection:
        return _checkout(host)

    host_pool = host.pool
    pool = sa_pool.NullPool(
        cast("Callable[[], DBAPIConnection]", creator),
        echo=host_pool.echo,
        logging_name=getattr(host_pool, "logging_name", None),
        dialect=dialect,
    )
    sa_event.listen(pool, "invalidate", _record_invalidation)
    # Built as ``host.execution_options()`` builds its variants: the host's
    # ConnectionEvents (also those added later) fire for admin queries, once,
    # and its URL, echo, logging name, hide_parameters, compiled cache and
    # execution options (schema_translate_map, isolation_level, ...) apply.
    cls = _wrapper_engine_class()
    engine: Engine = cls.__new__(cls)
    engine.__dict__["_faststudio_pool"] = pool
    engine.__dict__["_faststudio_host"] = host
    option_engine_init: Callable[[Engine, Engine, Mapping[str, Any]], None]
    option_engine_init = cast("Any", _OPTION_ENGINE).__init__
    option_engine_init(engine, host, {})
    engine.dialect = dialect
    if not _forwards_events(engine, host):
        msg = (
            "FastStudio cannot forward the sync engine's connection events with this "
            "SQLAlchemy's OptionEngine; refusing rather than dropping them."
        )
        raise ConfigurationError(msg)
    return AsyncEngine(engine)


def _root_engine(engine: Engine) -> Engine:
    """Return the engine an ``execution_options()`` variant (of a variant ...) came from.

    Variants share their root's pool, and their events include the root's
    listeners (``OptionEngine._proxied``, §4 of ADR-0027).
    """
    while _OPTION_ENGINE is not None and isinstance(engine, _OPTION_ENGINE):
        parent = getattr(engine, "_proxied", None)
        if not isinstance(parent, Engine):
            msg = (
                "this SQLAlchemy's OptionEngine has no _proxied parent engine, which "
                "FastStudio needs to stop its idle workers when the engine is disposed. "
                "FastStudio supports SQLAlchemy >= 2.0.30."
            )
            raise ConfigurationError(msg)
        engine = parent
    return engine


def _stop_idle_workers(engine: Engine) -> None:
    """``engine_disposed`` listener on each wrapped host's root: stop the idle workers.

    So disposing your engine, or any ``execution_options()`` variant of it
    (they share one pool), stops FastStudio's idle threads too. Workers
    serving a checkout finish it and then exit after `WORKER_IDLE_TIMEOUT`.
    Module-level, so it holds no wrapper.

    In a forked child whose fork reset has not run yet (a host's own at-fork
    hook registered before FastStudio's, calling ``dispose(close=False)``),
    the states and locks are still the parent's, possibly held by a parent
    thread: nothing is touched; the reset clears them right after.
    """
    if os.getpid() != _PID:
        return
    state = _ENGINE_STATES.get(_root_engine(engine))
    if state is not None:
        state.stop_idle()


def wrap_engine(host: Engine | Connection, *, role: str = "engine") -> AsyncEngine:
    """Return FastStudio's ``AsyncEngine`` over the host's sync engine (one per engine)."""
    host = _check_engine(host, role)
    root = _root_engine(host)  # before anything is cached: it may refuse the engine
    with _LOCK:
        ref = _WRAPPERS.get(host)
        wrapper = ref() if ref is not None else None
        if wrapper is None:
            wrapper = _build(host)
            _WRAPPERS[host] = weakref.ref(wrapper)
            _state_for(host)  # the root maps to the cap state of the pool they share
            # On the root: its listeners also run when any variant is disposed.
            sa_event.listen(root, "engine_disposed", _stop_idle_workers)  # once per root
        return wrapper


def coerce_sessionmaker(
    maker: sessionmaker[Any], *, role: str = "session_maker"
) -> async_sessionmaker[Any]:
    """Return an ``async_sessionmaker`` over FastStudio's wrappers of `maker`'s engines.

    It keeps `maker`'s Session class (and so its listeners) and options, but
    forces ``expire_on_commit=False``; `maker` itself is left unchanged.
    """
    session_class: type[Session] = maker.class_
    if session_class.get_bind is not Session.get_bind:
        msg = (
            f"{role}: its Session class overrides get_bind(), which could hand FastStudio the "
            "host's sync engine directly. Route with sessionmaker(binds={Model: engine}) or "
            "pass engine= instead."
        )
        raise ConfigurationError(msg)
    options = dict(maker.kw)
    bind = options.pop("bind", None)
    binds: dict[object, object] = dict(options.pop("binds", None) or {})
    targets = [*binds.values()] if bind is None else [bind, *binds.values()]
    if not targets:
        msg = (
            f"{role} has neither bind nor binds: create it with sessionmaker(engine) or "
            "sessionmaker(binds={Model: engine}). A get_bind() override is not supported."
        )
        raise ConfigurationError(msg)
    async_targets = sum(isinstance(target, AsyncEngine) for target in targets)
    if async_targets:
        msg = (
            f"{role} mixes Engine and AsyncEngine binds; bind it to sync engines only."
            if async_targets < len(targets)
            else f"{role} is a sync sessionmaker bound to an AsyncEngine: use async_sessionmaker."
        )
        raise ConfigurationError(msg)
    bind_role = f"a bind of {role}"
    options["expire_on_commit"] = False
    if binds:
        options["binds"] = {
            key: wrap_engine(cast("Engine", value), role=bind_role) for key, value in binds.items()
        }
    return async_sessionmaker(
        None if bind is None else wrap_engine(bind, role=bind_role),
        class_=AsyncSession,
        sync_session_class=session_class,
        **options,
    )
