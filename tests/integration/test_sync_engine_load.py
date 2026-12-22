"""Load test of the sync-engine wrapper (ADR-0027 §2, §5, Limits; M60). Marked ``load``.

Runs on a sync SQLite file engine, and on PostgreSQL and MySQL through their
sync drivers (tests/_databases.py) when the server URLs are set:

- many concurrent requests over a small ``QueuePool`` all succeed, while live
  worker threads and checked-out host connections never exceed the cap;
- waits are bounded: with the cap held, every other request gets
  ``sqlalchemy.exc.TimeoutError``, and only then;
- afterwards no worker thread and no host connection is left;
- the give-back's rollback is counted per checkout, against the host's own
  ``Connection`` on the same pool (driver ``rollback()`` calls, and those that
  reach the server). The numbers are printed (``-s``); the assertions count,
  they never time.
"""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy import exc as sa_exc
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from faststudio import _sync_engine
from faststudio._sync_engine import wrap_engine
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, sync_url
from tests._leaks import sync_workers

pytestmark = pytest.mark.load

POOL_SIZE, MAX_OVERFLOW = 2, 1
CAP = POOL_SIZE + MAX_OVERFLOW
REQUESTS = 60
CHECKOUTS = 40


class Rollbacks:
    """Driver ``rollback()`` calls, and those that reach the server (a round trip)."""

    def __init__(self) -> None:
        self.calls = self.sent = 0
        self._lock = threading.Lock()

    def record(self, sent: bool) -> None:
        with self._lock:
            self.calls += 1
            self.sent += sent

    def take(self) -> tuple[int, int]:
        with self._lock:
            counts = (self.calls, self.sent)
            self.calls = self.sent = 0
            return counts


def _counting_connect(url: URL, rollbacks: Rollbacks) -> Callable[[], Any]:
    """A ``creator`` opening the dialect's own connection, its ``rollback()`` counted.

    psycopg2, psycopg 3 and sqlite3 skip a rollback with no transaction open;
    pymysql always sends one.
    """
    dialect = create_engine(url).dialect
    cargs, cparams = dialect.create_connect_args(url)
    driver = url.get_driver_name()
    if driver == "pysqlite":

        class SQLite(sqlite3.Connection):
            def rollback(self) -> None:
                rollbacks.record(self.in_transaction)
                super().rollback()

        path = url.database
        assert path is not None
        return lambda: sqlite3.connect(path, check_same_thread=False, factory=SQLite)
    if driver == "psycopg2":
        extensions: Any = importlib.import_module("psycopg2.extensions")

        class Psycopg2(extensions.connection):  # type: ignore[misc]
            def rollback(self) -> None:
                rollbacks.record(self.status != extensions.STATUS_READY)
                super().rollback()

        psycopg2: Any = importlib.import_module("psycopg2")
        return lambda: psycopg2.connect(*cargs, connection_factory=Psycopg2, **cparams)
    if driver == "psycopg":
        psycopg: Any = importlib.import_module("psycopg")

        class Psycopg(psycopg.Connection):  # type: ignore[misc]
            def rollback(self) -> None:
                idle = self.info.transaction_status == psycopg.pq.TransactionStatus.IDLE
                rollbacks.record(not idle)
                super().rollback()

        return lambda: Psycopg.connect(*cargs, **cparams)
    assert driver == "pymysql", driver
    pymysql: Any = importlib.import_module("pymysql")

    class PyMySQL(pymysql.connections.Connection):  # type: ignore[misc]
        def rollback(self) -> None:
            rollbacks.record(True)
            super().rollback()

    return lambda: PyMySQL(*cargs, **cparams)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
def url(request: pytest.FixtureRequest, tmp_path: Path) -> URL:
    if request.param == "postgres":
        return sync_url(POSTGRES_URL)
    if request.param == "mysql":
        return sync_url(MYSQL_URL)
    return make_url(f"sqlite+pysqlite:///{tmp_path}/load.sqlite")


@pytest.fixture
def make_host(url: URL) -> Iterator[Callable[..., Engine]]:
    """Host engines over `url`, cap `CAP`; their wrappers and pools disposed after the test."""
    made: list[Engine] = []

    def make(**kw: Any) -> Engine:
        kw = {"pool_size": POOL_SIZE, "max_overflow": MAX_OVERFLOW, **kw}
        host = create_engine(url, **kw)
        made.append(host)
        return host

    yield make
    for host in made:
        wrap_engine(host).sync_engine.dispose()  # stops its idle workers
        host.dispose()


class _Peak:
    """Samples live workers and checked-out host connections from a separate thread."""

    def __init__(self, host: Engine) -> None:
        self.host = host
        self.workers = self.checked_out = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="peak-sampler", daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.workers = max(self.workers, len(sync_workers()))
            checked_out: int = self.host.pool.checkedout()  # type: ignore[attr-defined]
            self.checked_out = max(self.checked_out, checked_out)
            time.sleep(0.0005)

    def __enter__(self) -> _Peak:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


async def _nothing_left(host: Engine, engine: AsyncEngine) -> None:
    """Every slot and host connection back; after disposing the wrapper, no worker left."""
    state = _sync_engine._state_for(host)
    deadline = time.monotonic() + 10
    while state.in_use or host.pool.checkedout():  # type: ignore[attr-defined]
        assert time.monotonic() < deadline, (state.in_use, host.pool.status())
        await asyncio.sleep(0.005)
    await engine.dispose()
    while sync_workers():
        assert time.monotonic() < deadline, sync_workers()
        await asyncio.sleep(0.005)
    assert host.pool.checkedout() == 0  # type: ignore[attr-defined]
    assert not [t for t in threading.enumerate() if t.name.startswith("faststudio-sync-db")]


async def test_concurrent_requests_stay_within_the_cap(make_host: Callable[..., Engine]) -> None:
    host = make_host(pool_timeout=30)
    engine = wrap_engine(host)

    async def request(i: int) -> int:
        async with AsyncSession(engine) as session, session.begin():
            return int(await session.scalar(text(f"select {i}")) or 0)

    with _Peak(host) as peak:
        async with asyncio.timeout(60):
            for _ in range(3):  # bursts: reuse, idle workers and new threads interleave
                results = await asyncio.gather(*(request(i) for i in range(REQUESTS)))
                assert results == list(range(REQUESTS))
    assert 1 <= peak.workers <= CAP
    assert 1 <= peak.checked_out <= CAP
    await _nothing_left(host, engine)


async def test_waits_are_bounded_and_time_out_only_when_the_cap_is_held(
    make_host: Callable[..., Engine],
) -> None:
    host = make_host(pool_timeout=0.3)
    engine = wrap_engine(host)

    async def request() -> object:
        async with engine.connect() as conn:
            return await conn.scalar(text("select 1"))

    with _Peak(host) as peak:
        held = [await engine.connect() for _ in range(CAP)]
        for conn in held:
            await conn.execute(text("select 1"))
        async with asyncio.timeout(30):  # a hang fails the test, not the run
            refused = await asyncio.gather(
                *(request() for _ in range(2 * CAP)), return_exceptions=True
            )
        assert all(isinstance(r, sa_exc.TimeoutError) for r in refused), refused
        for conn in held:
            await conn.close()
        # Served: at most CAP at a time, so none waits for a slot (the 0.3 s wait
        # is meant for the refused phase only; a loaded runner must not time it).
        bound = asyncio.Semaphore(CAP)

        async def bounded() -> object:
            async with bound:
                return await request()

        async with asyncio.timeout(30):
            served = await asyncio.gather(*(bounded() for _ in range(4 * CAP)))
        assert served == [1] * (4 * CAP)
    assert peak.workers <= CAP
    assert peak.checked_out <= CAP
    await _nothing_left(host, engine)


async def test_the_give_back_rollback_per_checkout(
    url: URL, make_host: Callable[..., Engine]
) -> None:
    """ADR-0027 Limits: count the rollbacks a wrapper checkout costs over the host's own."""
    rollbacks = Rollbacks()
    host = make_host(creator=_counting_connect(url, rollbacks), pool_timeout=30)
    engine = wrap_engine(host)

    def plain() -> None:
        for _ in range(CHECKOUTS):
            with host.connect() as conn:
                conn.execute(text("select 1"))

    async def wrapped() -> None:
        for _ in range(CHECKOUTS):
            async with engine.connect() as conn:
                await conn.execute(text("select 1"))

    await asyncio.to_thread(plain)  # warm up: open the pool's connection, initialize
    await wrapped()
    rollbacks.take()
    started = time.perf_counter()
    await asyncio.to_thread(plain)
    plain_seconds = time.perf_counter() - started
    plain_calls, plain_sent = rollbacks.take()
    started = time.perf_counter()
    await wrapped()
    wrapped_seconds = time.perf_counter() - started
    wrapped_calls, wrapped_sent = rollbacks.take()
    print(
        f"\n[{url.get_backend_name()}+{url.get_driver_name()}] per checkout: "
        f"rollback() calls {plain_calls / CHECKOUTS:g} (host) vs "
        f"{wrapped_calls / CHECKOUTS:g} (wrapper); "
        f"sent to the server {plain_sent / CHECKOUTS:g} vs {wrapped_sent / CHECKOUTS:g}; "
        f"{plain_seconds / CHECKOUTS * 1e6:.0f} us vs {wrapped_seconds / CHECKOUTS * 1e6:.0f} us"
    )
    # The host's Connection rolls back once and its pool skips the reset. The
    # wrapper adds the give-back's rollback, then the host pool's reset (the
    # returned connection was not reset by a host Connection).
    assert plain_calls == CHECKOUTS
    assert wrapped_calls == 3 * CHECKOUTS
    # The two extra calls find no transaction open: only pymysql sends them.
    extra_sent = 2 * CHECKOUTS if url.get_driver_name() == "pymysql" else 0
    assert wrapped_sent == plain_sent + extra_sent
    await _nothing_left(host, engine)
