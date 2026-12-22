"""Detect aiosqlite connections a test leaves open (v0.1.1, A2).

An open aiosqlite connection keeps a worker thread alive. If its event loop
closes first, the thread later fails with "Event loop is closed", and pytest
reports that (``filterwarnings = error``) in whichever test happens to run
next. The autouse fixture in tests/conftest.py joins new worker threads at
the end of each test, so a leak fails the test that caused it.

The threads are recognised by their target's name, a private detail of
aiosqlite. ``check_identifiable()`` runs once per session and fails loudly if
that stops working, instead of letting the guard pass silently. aiosqlite is
pinned to 0.22.x in the dev group and the test-lowest CI job for the same reason.

TODO(omnilib/aiosqlite#397): when a release awaits the worker shutdown after a
failed connect, drop the workaround in
tests/integration/test_example_app.py (corrupt file instead of a missing
directory) and revisit the pin.
"""

from __future__ import annotations

import asyncio
import threading

import aiosqlite
import pytest

from faststudio._sync_engine import THREAD_NAME_PREFIX, WORKER_IDLE_TIMEOUT

#: Thread target of aiosqlite's per-connection worker (`aiosqlite.core`). Python >= 3.10
#: appends the target's name to default thread names: `Thread-N (_connection_worker_thread)`
#: (aiosqlite 0.22+; 0.21 used a different target).
WORKER_TARGET = "_connection_worker_thread"


def aiosqlite_workers() -> set[threading.Thread]:
    """Return the live aiosqlite worker threads."""
    return {t for t in threading.enumerate() if t.is_alive() and WORKER_TARGET in t.name}


def assert_no_leaked_workers(before: set[threading.Thread], *, timeout: float = 2.0) -> None:
    """Fail if worker threads started since `before` are still alive after `timeout`.

    Joining also lets a closing connection's thread finish now, so any error it
    raises is attributed to the current test.
    """
    leaked = []
    for thread in aiosqlite_workers() - before:
        thread.join(timeout)
        if thread.is_alive():
            leaked.append(thread.name)
    if leaked:
        pytest.fail(
            f"Test left {len(leaked)} aiosqlite connection(s) open: dispose the engine "
            f"(`await engine.dispose()`) or close the connection. Threads: {sorted(leaked)}",
            pytrace=False,
        )


#: Name prefix of the worker threads of FastStudio's sync-engine wrapper (ADR-0027 §2).
SYNC_WORKER_PREFIX = THREAD_NAME_PREFIX


def sync_workers() -> set[threading.Thread]:
    """Return the live worker threads of FastStudio's sync-engine wrapper."""
    return {
        t for t in threading.enumerate() if t.is_alive() and t.name.startswith(SYNC_WORKER_PREFIX)
    }


def assert_no_leaked_sync_workers(before: set[threading.Thread], *, timeout: float = 2.0) -> None:
    """Fail if sync-engine worker threads started since `before` outlive `timeout`.

    Workers wait idle for later checkouts (`WORKER_IDLE_TIMEOUT`, 30 s) unless
    the wrapper engine is disposed, so a live one means a session or connection
    was left open, a slot leaked, or the engine/wrapper was not disposed.
    """
    leaked = []
    for thread in sync_workers() - before:
        thread.join(timeout)
        if thread.is_alive():
            leaked.append(thread.name)
    if leaked:
        pytest.fail(
            f"Test left {len(leaked)} sync-engine worker thread(s) running: close every "
            f"session and connection, or dispose the engine/wrapper (idle workers live "
            f"{WORKER_IDLE_TIMEOUT:g} s). Threads: {sorted(leaked)}",
            pytrace=False,
        )


def check_identifiable() -> None:
    """Fail loudly if aiosqlite worker threads can no longer be recognised."""

    async def open_and_look() -> bool:
        async with aiosqlite.connect(":memory:") as connection:
            await connection.execute("SELECT 1")
            return bool(aiosqlite_workers())

    if not asyncio.run(open_and_look()):
        pytest.fail(
            f"The leak guard cannot identify aiosqlite worker threads (no live thread "
            f"named after {WORKER_TARGET!r} while a connection is open). aiosqlite's "
            "internals changed: update tests/_leaks.py.",
            pytrace=False,
        )


#: Top-level modules of the drivers whose objects must never reach the event loop.
DRIVER_MODULES = frozenset({"sqlite3", "psycopg2", "psycopg", "psycopg_binary", "pymysql"})


def _is_driver_object(value: object) -> bool:
    if isinstance(value, BaseException):
        return False  # exceptions are walked themselves
    return any(
        cls.__module__.split(".")[0].lstrip("_") in DRIVER_MODULES for cls in type(value).__mro__
    )


def driver_objects_in(error: BaseException) -> list[str]:
    """Describe every driver object reachable from `error` (ADR-0027 §2, M60 review).

    Walks the exception's fields (instance attributes, C-level members,
    `args`), its cause and context chain, and the local variables of every
    frame in each traceback: where a host `handle_error` listener or the
    caller could reach a cursor or connection.
    """
    found: list[str] = []
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        exc = pending.pop()
        if id(exc) in seen:
            continue
        seen.add(id(exc))
        fields: dict[str, object] = dict(getattr(exc, "__dict__", {}))
        for cls in type(exc).__mro__:
            for name, attr in vars(cls).items():
                if type(attr).__name__ == "member_descriptor" and not name.startswith("__"):
                    fields[name] = getattr(exc, name, None)
        fields.update({f"args[{i}]": arg for i, arg in enumerate(exc.args)})
        for name, value in fields.items():
            if isinstance(value, BaseException):
                pending.append(value)
            elif _is_driver_object(value):
                found.append(f"{type(exc).__name__}.{name}: {type(value).__name__}")
        tb = exc.__traceback__
        while tb is not None:
            frame = tb.tb_frame
            for name, value in frame.f_locals.items():
                if _is_driver_object(value):
                    found.append(f"frame {frame.f_code.co_name}.{name}: {type(value).__name__}")
            tb = tb.tb_next
        pending.extend(e for e in (exc.__cause__, exc.__context__) if e is not None)
    return found
