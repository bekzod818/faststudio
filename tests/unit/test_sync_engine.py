"""The sync-engine wrapper: a host's sync `Engine` behind a real `AsyncEngine` (ADR-0027 §2-§4).

These tests use SQLite files through the standard library's `sqlite3`
(`pysqlite`). A `gate()` SQL function, registered by a host `connect` event,
keeps a statement running on its worker thread until the test opens the gate,
so nothing here depends on how long anything takes. The autouse leak guard in
tests/conftest.py fails any test that leaves a worker thread running.
"""

from __future__ import annotations

import asyncio
import contextvars
import gc
import logging
import math
import os
import sqlite3
import subprocess
import sys
import threading
import time
import warnings
import weakref
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar, cast

import pytest
from sqlalchemy import Engine, create_engine, event, func, insert, select, text
from sqlalchemy import exc as sa_exc
from sqlalchemy import pool as sa_pool
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.util import concurrency, greenlet_spawn

from faststudio import ConfigurationError, _sync_engine
from faststudio._sync_engine import wrap_engine
from tests._gate import Gate
from tests._leaks import driver_objects_in, sync_workers

T = TypeVar("T")


class Base(DeclarativeBase):
    pass


class Item(Base):
    __tablename__ = "sync_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)


HostFactory = Callable[..., Engine]


@pytest.fixture
def gate() -> Iterator[Gate]:
    opened = Gate()
    yield opened
    opened.open()  # never leave a worker blocked


def _host_state(host: Engine) -> _sync_engine._PoolState | None:
    """The cap state of `host`'s pool, if a wrapper over it (or a variant of it) exists."""
    return _sync_engine._POOL_STATES.get(host.pool) or _sync_engine._ENGINE_STATES.get(host)


@pytest.fixture
def make_host(tmp_path: Path, gate: Gate) -> Iterator[HostFactory]:
    """Sync SQLite file engines with `gate()`; disposed after the test."""
    made: list[Engine] = []

    def make(name: str = "db", *, url: str | None = None, **kw: Any) -> Engine:
        host = create_engine(url or f"sqlite:///{tmp_path}/{name}.sqlite", **kw)

        @event.listens_for(host, "connect")
        def _register(dbapi_connection: Any, _record: Any) -> None:
            dbapi_connection.create_function("gate", 0, gate)

        made.append(host)
        return host

    yield make
    for host in made:
        state = _host_state(host)
        if state is not None:
            state.stop_idle()  # as disposing its wrapper does (it may be collected already)
        host.dispose()


@pytest.fixture
def fast_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cap of 1 and a 0.2 s wait wherever the cap table says "32" and "30 s"."""
    monkeypatch.setattr(_sync_engine, "DEFAULT_CAP", 1)
    monkeypatch.setattr(_sync_engine, "DEFAULT_WAIT", 0.2)


async def _setup(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def _raw(engine: AsyncEngine, fn: Callable[[Any], T]) -> T:
    """Run `fn` on the wrapper's DBAPI connection, inside SQLAlchemy's greenlet."""
    async with engine.connect() as conn:
        return await conn.run_sync(lambda sync: fn(sync.connection.dbapi_connection))


async def _settled(host: Engine) -> None:
    """Wait until every checkout is given back, stop the idle workers, and join them all.

    A worker frees its slot as the last step of a give-back, then waits idle;
    stopping idle workers is what disposing the wrapper does. A worker still
    serving a checkout (a leaked connection or slot) never exits: that fails.
    """
    state = _host_state(host)
    if state is not None:
        deadline = time.monotonic() + 10
        while state.in_use:
            assert time.monotonic() < deadline, "a checkout was never given back"
            await asyncio.sleep(0.001)
        state.stop_idle()
    for thread in sync_workers():
        await asyncio.to_thread(thread.join, 10)
    assert not sync_workers()
    assert getattr(host.pool, "checkedout", lambda: 0)() == 0  # QueuePool only


# --------------------------------------------------------------------------- basics


async def test_a_sync_engine_runs_behind_a_real_async_engine(make_host: HostFactory) -> None:
    host = make_host()
    engine = wrap_engine(host)
    assert isinstance(engine, AsyncEngine)
    assert engine.dialect.is_async
    assert (engine.dialect.name, engine.dialect.driver) == ("sqlite", "pysqlite")
    assert isinstance(engine.dialect, type(host.dialect))
    await _setup(engine)
    loop_thread = threading.current_thread()
    seen: list[threading.Thread] = []

    @event.listens_for(host, "checkout")
    def _where(*_: Any) -> None:
        seen.append(threading.current_thread())

    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        session.add_all([Item(name="a"), Item(name="b")])
    async with AsyncSession(engine) as session:
        names = (await session.scalars(select(Item.name).order_by(Item.name))).all()
        streamed = [
            name
            async for name in await session.stream_scalars(
                select(Item.name).order_by(Item.name).execution_options(yield_per=1)
            )
        ]
    assert names == streamed == ["a", "b"]
    assert seen
    assert all(thread is not loop_thread for thread in seen)
    assert all(thread.name.startswith(_sync_engine.THREAD_NAME_PREFIX) for thread in seen)
    assert host.pool.checkedin() >= 1  # type: ignore[attr-defined]  # back in the host pool
    await _settled(host)


async def test_rollback_on_integrity_error_and_savepoints(make_host: HostFactory) -> None:
    host = make_host()
    engine = wrap_engine(host)
    await _setup(engine)
    async with AsyncSession(engine) as session:
        with pytest.raises(sa_exc.IntegrityError):
            async with session.begin():
                session.add_all([Item(name="x"), Item(name="x")])
    async with AsyncSession(engine) as session, session.begin():
        session.add(Item(name="kept"))
        savepoint = await session.begin_nested()
        session.add(Item(name="nested"))
        await session.flush()
        await savepoint.rollback()
    async with AsyncSession(engine) as session:
        assert (await session.scalars(select(Item.name))).all() == ["kept"]


async def test_cursor_modes(make_host: HostFactory) -> None:
    """Rows are buffered after execute; a cursor asked for with arguments is fetched lazily."""
    engine = wrap_engine(make_host())

    def exercise(dbapi: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        cursor = dbapi.cursor()
        assert (cursor.description, cursor.rowcount, cursor.lastrowid) == (None, -1, None)
        cursor.execute("create table t (x integer)")
        cursor.executemany("insert into t values (?)", [(1,), (2,), (3,), (4,), (5,)])
        out["rowcount"] = cursor.rowcount
        cursor.execute("insert into t values (?)", (6,))
        out["lastrowid"] = cursor.lastrowid
        cursor.execute("select x from t order by x")
        out["description"] = [column[0] for column in cursor.description]
        out["buffered"] = [
            cursor.fetchone(),
            cursor.fetchmany(2),
            cursor.fetchmany(),  # arraysize 1
            cursor.fetchall(),
            cursor.fetchone(),
            cursor.fetchmany(3),
            cursor.fetchall(),
        ]
        cursor.execute("select x from t where x < 3 order by x")
        out["buffered_iter"] = list(cursor)
        cursor.close()
        server = dbapi.cursor(sqlite3.Cursor)  # arguments: a server-side cursor
        server.execute("select x from t order by x")
        server.arraysize = 2
        out["lazy"] = [
            server.fetchone(),
            server.fetchmany(1),
            server.fetchmany(),
            server.fetchall(),
        ]
        server.execute("select x from t where x < 3 order by x")
        out["lazy_iter"] = list(server)
        server.close()
        return out

    out = await _raw(engine, exercise)
    assert out["rowcount"] == 5
    assert out["lastrowid"] == 6
    assert out["description"] == ["x"]
    assert out["buffered"] == [(1,), [(2,), (3,)], [(4,)], [(5,), (6,)], None, [], []]
    assert out["buffered_iter"] == [(1,), (2,)]
    assert out["lazy"] == [(1,), [(2,)], [(3,), (4,)], [(5,), (6,)]]
    assert out["lazy_iter"] == [(1,), (2,)]


async def test_driver_attributes_are_forwarded_to_the_worker(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host())

    def exercise(dbapi: Any) -> dict[str, Any]:
        cursor = dbapi.cursor()
        dbapi.isolation_level = "IMMEDIATE"  # set on the driver connection
        dbapi.create_function("twice", 1, lambda x: 2 * x)  # a driver method
        cursor.execute("select twice(21)")
        out = {
            "isolation_level": dbapi.isolation_level,
            "in_transaction": dbapi.in_transaction,
            "row": cursor.fetchone(),
            "row_factory": cursor.row_factory,  # a cursor attribute
        }
        cursor.setinputsizes([])  # a cursor method
        dbapi.isolation_level = ""  # back to pysqlite's default
        for target in (dbapi, cursor):
            with pytest.raises(AttributeError):
                _ = target._not_a_driver_attribute
        cursor.close()
        return out

    out = await _raw(engine, exercise)
    assert out == {
        "isolation_level": "IMMEDIATE",
        "in_transaction": False,
        "row": (42,),
        "row_factory": None,
    }


async def test_cursors_close_on_the_worker_even_outside_the_greenlet(
    make_host: HostFactory,
) -> None:
    """Buffered results are consumed outside SQLAlchemy's greenlet: closing never blocks."""
    engine = wrap_engine(make_host())
    async with engine.connect() as conn:

        def open_cursor(sync: Any) -> Any:
            cursor = sync.connection.dbapi_connection.cursor()
            cursor.execute("select 1")
            return cursor

        cursor = await conn.run_sync(open_cursor)
        await cursor._async_soft_close()  # SQLAlchemy >= 2.0.44 calls this; rows stay
        assert cursor.fetchall() == [(1,)]
        cursor.close()  # outside the greenlet: queued on the worker
        assert await conn.scalar(text("select 2")) == 2
    cursor.close()  # after the connection went back: nothing left to run it on


async def test_driver_calls_outside_the_greenlet_are_refused(make_host: HostFactory) -> None:
    """As with asyncpg or aiosqlite: database IO needs SQLAlchemy's greenlet."""
    host = make_host()
    engine = wrap_engine(host)
    async with engine.connect() as conn:
        raw = await conn.get_raw_connection()
        with pytest.raises(sa_exc.MissingGreenlet):
            cast("Any", raw.driver_connection).commit()
    with pytest.raises(sa_exc.MissingGreenlet):
        engine.sync_engine.connect()  # a checkout, outside the greenlet
    state = _sync_engine._state_for(host)
    assert state.in_use == 0


async def test_a_closed_connection_refuses_further_calls(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host())

    async with engine.connect() as conn:

        def close_then_use(sync: Any) -> None:
            creator = sync.engine.pool._creator
            dbapi = creator()  # a second checkout of our own
            cursor = dbapi.cursor()
            cursor.execute("select 1")
            dbapi.close()
            dbapi.close()  # twice is harmless
            # Its DBAPI connection is back in the host pool: nothing reaches it any more.
            with pytest.raises(RuntimeError, match="closed"):
                dbapi.commit()
            with pytest.raises(RuntimeError, match="closed"):
                cursor.execute("select 2")
            with pytest.raises(RuntimeError, match="closed"):
                _ = dbapi.in_transaction
            cursor.close()  # sends nothing

        await conn.run_sync(close_then_use)


async def test_a_stopped_worker_refuses_calls() -> None:
    worker = _sync_engine._Worker()
    worker.start()
    worker.stop()
    worker.join(2)
    with pytest.raises(RuntimeError, match="closed"):
        await greenlet_spawn(worker.call, time.monotonic)


# --------------------------------------------------------------------------- engine settings


def test_host_engine_settings_carry_over(make_host: HostFactory) -> None:
    host = make_host(
        hide_parameters=True,
        echo=True,
        echo_pool="debug",
        logging_name="host-engine",
        pool_logging_name="host-pool",
        insertmanyvalues_page_size=7,
        query_cache_size=123,
        enable_from_linting=False,
    )
    wrapped = wrap_engine(host).sync_engine
    assert wrapped.hide_parameters is True
    assert wrapped.echo is True
    assert wrapped.logging_name == "host-engine"
    assert wrapped.pool.echo == "debug"
    assert wrapped.pool.logging_name == "host-pool"
    assert wrapped.dialect.insertmanyvalues_page_size == 7
    assert wrapped.dialect.compiler_linting == host.dialect.compiler_linting
    assert wrapped._compiled_cache is not None
    assert wrapped._compiled_cache.capacity == 123  # type: ignore[attr-defined]
    assert isinstance(wrapped.pool, sa_pool.NullPool)
    no_cache = wrap_engine(make_host("other", query_cache_size=0)).sync_engine
    assert no_cache._compiled_cache is None
    assert no_cache.hide_parameters is False


@pytest.mark.parametrize("hide", [True, False])
async def test_hide_parameters_keeps_bound_values_out_of_errors(
    make_host: HostFactory, hide: bool
) -> None:
    engine = wrap_engine(make_host(hide_parameters=hide))
    await _setup(engine)
    secret = "pbkdf2$secret-hash-value"
    async with AsyncSession(engine) as session:
        session.add(Item(name=secret))
        await session.commit()
        with pytest.raises(sa_exc.IntegrityError) as caught:
            await session.execute(insert(Item).values(name=secret))
    assert (secret in str(caught.value)) is not hide


# --------------------------------------------------------------------------- one wrapper per engine


async def test_one_wrapper_per_engine_and_one_cap_per_pool(make_host: HostFactory) -> None:
    host = make_host()
    first = wrap_engine(host)
    assert wrap_engine(host) is first
    variant = host.execution_options(logging_token="x")
    other = wrap_engine(variant)
    assert other is not first  # settings are per engine...
    assert _sync_engine._state_for(variant) is _sync_engine._state_for(host)  # ...cap per pool
    async with first.connect() as a, other.connect() as b:
        await a.execute(text("select 1"))
        await b.execute(text("select 1"))
        assert _sync_engine._state_for(host).in_use == 2


def test_the_caches_hold_engines_only_weakly(make_host: HostFactory, tmp_path: Path) -> None:
    host = make_host()
    wrapper = wrap_engine(host)
    wrapper_ref = weakref.ref(wrapper)
    del wrapper
    gc.collect()
    assert wrapper_ref() is None  # the cache does not keep the wrapper alive...
    assert wrap_engine(host) is not None  # ...and builds a new one on demand

    lone = create_engine(f"sqlite:///{tmp_path}/lone.sqlite", poolclass=sa_pool.NullPool)
    lone_wrapper = wrap_engine(lone)
    host_ref, pool_ref = weakref.ref(lone), weakref.ref(lone.pool)
    _sync_engine._state_for(lone)
    del lone, lone_wrapper
    gc.collect()
    assert host_ref() is None  # neither cache keeps the host or its pool alive
    assert pool_ref() is None


async def test_the_wrapper_keeps_its_host_engine_alive(tmp_path: Path) -> None:
    """`Admin(engine=create_engine(...))` without another reference must keep working."""
    engine = wrap_engine(create_engine(f"sqlite:///{tmp_path}/alive.sqlite"))
    gc.collect()
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1
    creator: Any = engine.sync_engine.pool._creator
    host = creator.__closure__[0].cell_contents
    await engine.dispose()
    host.dispose()


# --------------------------------------------------------------------------- the cap table


@pytest.mark.parametrize(
    ("kw", "cap", "wait"),
    [
        ({"pool_size": 2, "max_overflow": 3, "pool_timeout": 4}, 5, 4.0),
        ({"pool_size": 2, "max_overflow": 0, "pool_timeout": 0.5}, 2, 0.5),
        ({"pool_size": 2, "max_overflow": -1}, 32, 30.0),
        ({"pool_size": 0}, 32, 30.0),  # no limit at all
        ({"poolclass": sa_pool.NullPool}, 32, 30.0),
        (
            {"poolclass": sa_pool.StaticPool, "connect_args": {"check_same_thread": False}},
            32,
            30.0,
        ),
    ],
)
def test_cap_and_wait_follow_the_pool_class(
    make_host: HostFactory, kw: dict[str, Any], cap: int, wait: float
) -> None:
    wrap_engine(make_host(**kw))  # accepted
    host = make_host("again", **kw)
    assert _sync_engine._limits(host.pool)[:2] == (cap, wait)


@pytest.mark.parametrize("timeout", [None, 0, -1, math.inf, math.nan])
def test_a_queue_pool_without_a_usable_timeout_waits_30_seconds(timeout: float | None) -> None:
    pool = sa_pool.QueuePool(lambda: None, pool_size=1, max_overflow=0, timeout=timeout)  # type: ignore[arg-type]
    assert _sync_engine._limits(pool) == (1, 30.0, False)


async def _hold_and_try(engine: AsyncEngine) -> float:
    """Hold a checkout and time a second one, which must fail with the pool's TimeoutError."""
    async with engine.connect() as held:
        await held.execute(text("select 1"))
        started = time.monotonic()
        with pytest.raises(sa_exc.TimeoutError, match="FastStudio"):
            async with engine.connect() as second:
                await second.execute(text("select 1"))
        return time.monotonic() - started


async def test_the_wait_for_a_queue_pool_slot_is_its_timeout(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=0.2)
    elapsed = await _hold_and_try(wrap_engine(host))
    assert 0.15 <= elapsed < 2
    await _settled(host)


@pytest.mark.usefixtures("fast_defaults")
@pytest.mark.parametrize(
    "kw",
    [
        {"pool_size": 1, "max_overflow": -1, "pool_timeout": 0.2},  # the default cap
        {"pool_size": 1, "max_overflow": 0, "pool_timeout": None},  # the default wait
        {"poolclass": sa_pool.NullPool},
        {"poolclass": sa_pool.StaticPool, "connect_args": {"check_same_thread": False}},
    ],
    ids=["queue-unbounded", "queue-no-timeout", "null", "static"],
)
async def test_pools_without_a_usable_timeout_still_wait_a_bounded_time(
    make_host: HostFactory, kw: dict[str, Any]
) -> None:
    host = make_host(**kw)
    elapsed = await _hold_and_try(wrap_engine(host))
    assert 0.15 <= elapsed < 2
    await _settled(host)


class OddPool(sa_pool.Pool):
    """A pool class FastStudio does not know (behaves like NullPool)."""

    def status(self) -> str:
        return "odd"

    def _do_return_conn(self, record: Any) -> None:
        record.close()

    def _do_get(self) -> Any:
        return self._create_connection()

    def recreate(self) -> OddPool:
        return OddPool(self._creator, dialect=self._dialect)

    def dispose(self) -> None:
        return None


@pytest.mark.usefixtures("fast_defaults")
async def test_an_unknown_pool_class_gets_the_default_cap_and_a_warning(
    make_host: HostFactory, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_sync_engine, "_WARNED", set())
    host = make_host(poolclass=OddPool)
    with caplog.at_level(logging.WARNING, logger="faststudio.sync_engine"):
        engine = wrap_engine(host)
        wrap_engine(make_host("second", poolclass=OddPool))
    warnings = [r.getMessage() for r in caplog.records if "OddPool" in r.getMessage()]
    assert len(warnings) == 1  # once per pool class
    assert "not been tested" in warnings[0]
    elapsed = await _hold_and_try(engine)
    assert 0.15 <= elapsed < 2


async def test_an_untested_driver_logs_a_warning_once(
    make_host: HostFactory, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_sync_engine, "_WARNED", set())
    host = make_host()
    with caplog.at_level(logging.WARNING, logger="faststudio.sync_engine"):
        wrap_engine(host)
        assert not caplog.records  # pysqlite is tested
        monkeypatch.setattr(host.dialect, "driver", "exotic")
        wrap_engine(host.execution_options(x=1))
        wrap_engine(host.execution_options(x=2))
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1
    assert "sqlite+exotic" in messages[0]
    assert "not one of FastStudio's supported sync drivers" in messages[0]


async def test_static_pool_checkouts_share_one_worker_thread(make_host: HostFactory) -> None:
    host = make_host(poolclass=sa_pool.StaticPool, connect_args={"check_same_thread": False})
    engine = wrap_engine(host)
    threads: list[threading.Thread] = []

    @event.listens_for(host, "checkout")
    def _where(*_: Any) -> None:
        threads.append(threading.current_thread())

    async with engine.connect() as a, engine.connect() as b:
        await a.execute(text("select 1"))
        await b.execute(text("select 1"))
        assert len(sync_workers()) == 1
        assert _sync_engine._state_for(host).in_use == 2
    assert len(threads) == 2
    assert threads[0] is threads[1]
    await _settled(host)
    async with engine.connect() as again:  # a fresh worker after the last one retired
        await again.execute(text("select 1"))
    assert threads[-1] is not threads[0]


# --------------------------------------------------------------------------- two checkouts


async def test_a_second_checkout_times_out_instead_of_deadlocking(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=0.2)
    engine = wrap_engine(host)
    async with AsyncSession(engine) as request_session:
        await request_session.execute(text("select 1"))
        with pytest.raises(sa_exc.TimeoutError):
            async with AsyncSession(engine) as label_session:  # an export's label session
                await label_session.execute(text("select 1"))
        await request_session.execute(text("select 1"))  # the first one is unharmed


async def test_two_checkouts_per_request_within_the_cap(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host(pool_size=2, max_overflow=0, pool_timeout=0.2))
    await _setup(engine)
    async with AsyncSession(engine) as request_session, AsyncSession(engine) as audit_session:
        await request_session.execute(select(Item))
        audit_session.add(Item(name="audited"))
        await audit_session.commit()
        assert await request_session.scalar(select(func.count(Item.id))) == 1


# --------------------------------------------------------------------------- cancellation


async def test_cancelling_a_statement_rolls_back_and_returns_the_connection(
    make_host: HostFactory, gate: Gate
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=5)
    engine = wrap_engine(host)
    await _setup(engine)
    invalidated: list[object] = []
    event.listen(host, "invalidate", lambda *args: invalidated.append(args))

    async def blocked_write() -> None:
        async with AsyncSession(engine) as session, session.begin():
            session.add(Item(name="never"))
            await session.flush()
            await session.execute(select(func.gate()))

    task = asyncio.create_task(blocked_write())
    await gate.entered()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task  # returns while the statement is still blocked: the loop is free
    state = _sync_engine._state_for(host)
    assert state.in_use == 1  # the slot is still held: the worker is still running
    gate.open()
    await _settled(host)
    assert state.in_use == 0
    assert invalidated == []  # a cancelled connection goes back to the pool, not away
    async with AsyncSession(engine) as session:  # the only slot is usable again
        assert await session.scalar(select(func.count(Item.id))) == 0


async def test_cancelling_during_checkout_returns_the_connection_later(
    make_host: HostFactory, gate: Gate
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=5)
    engine = wrap_engine(host)
    event.listen(host, "checkout", gate)

    async def query() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))

    task = asyncio.create_task(query())
    await gate.entered()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task  # while the worker is still inside the host's checkout
    state = _sync_engine._state_for(host)
    assert state.in_use == 1  # held until the worker has given the connection back
    gate.open()
    await _settled(host)
    assert state.in_use == 0
    event.remove(host, "checkout", gate)
    await query()


async def test_a_failed_checkout_releases_its_slot(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    engine = wrap_engine(host)

    @event.listens_for(host, "checkout")
    def _refuse(*_: Any) -> None:
        msg = "host refuses"
        raise RuntimeError(msg)

    with pytest.raises(RuntimeError, match="host refuses"):
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
    await _settled(host)
    assert _sync_engine._state_for(host).in_use == 0


async def test_a_worker_that_cannot_start_releases_its_slot(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    engine = wrap_engine(host)

    def no_threads(self: threading.Thread) -> None:
        msg = "can't start new thread"
        raise RuntimeError(msg)

    with monkeypatch.context() as patch:
        patch.setattr(_sync_engine._Worker, "start", no_threads)
        with pytest.raises(RuntimeError, match="can't start"):
            async with engine.connect() as conn:
                await conn.execute(text("select 1"))
    assert _sync_engine._state_for(host).in_use == 0
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1


async def test_a_dropped_connection_is_given_back_by_the_garbage_collector(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    state = _sync_engine._state_for(host)
    async with engine.connect() as conn:
        await conn.run_sync(lambda sync: cast("Any", sync.engine.pool)._creator())  # never closed
        assert state.in_use == 2  # this connection and the dropped one
    gc.collect()
    await _settled(host)
    assert state.in_use == 0


# --------------------------------------------------------------------------- context


async def test_worker_calls_run_in_the_callers_context(make_host: HostFactory) -> None:
    """A host `checkout` event sees the context variables of the awaiting task."""
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant")
    seen: dict[str, list[str]] = {"checkout": [], "execute": []}

    @event.listens_for(host, "checkout")
    def _checkout(*_: Any) -> None:
        seen["checkout"].append(tenant.get("<unset>"))

    @event.listens_for(host, "connect")
    def _connect(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.create_function("tenant", 0, lambda: tenant.get("<unset>"))

    async def request(name: str) -> str | None:
        tenant.set(name)
        async with engine.connect() as conn:
            return str(await conn.scalar(text("select tenant()")))

    results = await asyncio.gather(request("acme"), request("globex"))
    assert list(results) == ["acme", "globex"]
    assert sorted(seen["checkout"]) == ["acme", "globex"]


# --------------------------------------------------------------------------- the pool state


def test_await_shim_prefers_the_new_name() -> None:
    expected = getattr(concurrency, "await_", None) or concurrency.await_only
    assert _sync_engine._AWAIT is expected
    assert _sync_engine._IN_GREENLET is concurrency.in_greenlet


def test_missing_shims_refuse_sync_engines_only(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_sync_engine, "_AWAIT", None)
    with pytest.raises(ConfigurationError, match=r"SQLAlchemy >= 2\.0\.30"):
        wrap_engine(make_host())


def test_import_and_async_admins_never_need_the_wrapper(tmp_path: Path) -> None:
    """`import faststudio` and async admins work without SQLAlchemy's greenlet internals."""
    code = f"""
import secrets, sys
# SQLAlchemy's own async dialects bind these names at import; FastStudio must not need them.
import sqlalchemy.dialects.mysql, sqlalchemy.dialects.postgresql, sqlalchemy.dialects.sqlite
import sqlalchemy.ext.asyncio
import sqlalchemy.util.concurrency as concurrency
for name in ("await_", "await_only", "in_greenlet"):
    if hasattr(concurrency, name):
        delattr(concurrency, name)
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.ext.asyncio import create_async_engine
from faststudio import Admin, ConfigurationError
from tests._stubs import StubAuthBackend

def admin(engine):
    return Admin(FastAPI(), engine=engine, auth_backend=StubAuthBackend(),
                 secret_key=secrets.token_urlsafe(48))

admin(create_async_engine("sqlite+aiosqlite://"))
assert "faststudio._sync_engine" not in sys.modules
try:
    admin(create_engine("sqlite:///{tmp_path}/shims.db"))
except ConfigurationError as exc:
    print("refused:", exc)
"""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "refused:" in result.stdout
    assert "2.0.30" in result.stdout


async def test_a_slot_granted_to_a_cancelled_waiter_is_passed_on() -> None:
    state = _sync_engine._PoolState(cap=1, wait=5.0, shared_thread=False)
    await state.acquire()
    waiter = asyncio.create_task(state.acquire())
    second = asyncio.create_task(state.acquire())
    await asyncio.sleep(0)
    waiter.cancel()  # cancelled before the slot reaches it...
    state.release()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    await second  # ...so the next waiter gets it
    assert state.in_use == 1
    state.release()
    assert state.in_use == 0


async def test_a_slot_granted_just_before_cancellation_is_released() -> None:
    state = _sync_engine._PoolState(cap=1, wait=5.0, shared_thread=False)
    await state.acquire()
    waiter = asyncio.create_task(state.acquire())
    await asyncio.sleep(0)
    state.release()  # schedules the grant
    await asyncio.sleep(0)  # the grant runs: the waiter owns the slot but has not resumed
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert state.in_use == 0  # it gave the slot back


def test_a_retiring_worker_never_needs_the_lock_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`lease` joins retiring workers while holding the lock: they must never wait for it."""
    monkeypatch.setattr(_sync_engine, "WORKER_IDLE_TIMEOUT", 0.01)
    state = _sync_engine._PoolState(cap=2, wait=1.0, shared_thread=False)
    state.in_use = 1
    listed = threading.Event()
    late: list[str] = []
    workers: list[threading.Thread] = []

    class Exiting(list[threading.Thread]):
        def append(self, thread: threading.Thread) -> None:
            super().append(thread)
            listed.set()

    class WatchedLock:
        def __init__(self) -> None:
            self._lock = threading.Lock()

        def acquire(self, blocking: bool = True) -> bool:
            if listed.is_set() and threading.current_thread() in workers:
                late.append("acquired after listing itself as exiting")
            return self._lock.acquire(blocking)

        def release(self) -> None:
            self._lock.release()

        def __enter__(self) -> None:
            self.acquire()

        def __exit__(self, *_: object) -> None:
            self.release()

    state._exiting = Exiting()
    state._lock = WatchedLock()  # type: ignore[assignment]
    worker = state.lease()
    workers.append(worker)
    worker.post(lambda: state.finish(worker))  # the give-back: idle, then the timeout
    worker.join(10)
    assert listed.is_set()
    assert not worker.is_alive()
    assert late == []
    assert state.in_use == 0


async def test_waiters_of_a_closed_event_loop_are_skipped() -> None:
    state = _sync_engine._PoolState(cap=1, wait=5.0, shared_thread=False)
    await state.acquire()
    dead = asyncio.new_event_loop()
    dead.close()
    state._waiters.append((dead, asyncio.get_running_loop().create_future()))
    state.release()
    assert state.in_use == 0
    assert not state._waiters


def _assert_logged_without_the_error(
    caplog: pytest.LogCaptureFixture, type_name: str, message: str
) -> None:
    """A failure is logged by type and code lines only: no exception object, no message.

    A host handler that keeps records would otherwise keep the worker traceback
    (whose frames hold driver objects) alive, and a driver message can carry
    bound values that ``hide_parameters`` is meant to hide.
    """
    records = [r for r in caplog.records if r.name == "faststudio.sync_engine"]
    logged = [r for r in records if type_name in r.getMessage()]
    assert logged, [r.getMessage() for r in records]
    for record in records:
        assert record.exc_info is None
        assert record.exc_text is None
        assert message not in record.getMessage()


def test_worker_errors_in_posted_calls_are_logged_not_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    worker = _sync_engine._Worker()
    worker.start()
    done = threading.Event()

    def boom() -> None:
        msg = "secret 4711"
        raise ValueError(msg)

    with caplog.at_level(logging.DEBUG, logger="faststudio.sync_engine"):
        worker.post(boom)
        worker.post(done.set)
        assert done.wait(2)
    _assert_logged_without_the_error(caplog, "ValueError", "4711")
    worker.stop()
    worker.join()
    worker.post(done.set)  # dropped: the worker has stopped


def test_giving_back_always_finishes_the_checkout() -> None:
    finished: list[object] = []

    class State:
        def finish(self, worker: object) -> None:
            finished.append(worker)

    class Driver:
        def rollback(self) -> None:
            pass

    class Broken:
        dbapi_connection = Driver()

        def close(self) -> None:
            msg = "close failed"
            raise OSError(msg)

    worker = object()
    with pytest.raises(OSError, match="close failed"):
        _sync_engine._give_back(State(), worker, Broken())  # type: ignore[arg-type]
    _sync_engine._give_back(State(), worker, None)  # type: ignore[arg-type]
    assert finished == [worker, worker]


# --------------------------------------------------------------------------- refusals (§3)

#: Keeps an AsyncEngine alive while its .sync_engine is checked (as a host would).
ASYNC_ENGINES: dict[str, AsyncEngine] = {}


@pytest.mark.parametrize(
    ("make", "match"),
    [
        (lambda p: create_engine("sqlite://"), "SingletonThreadPool"),
        (
            lambda p: create_engine(f"sqlite:///{p}/a.db", poolclass=sa_pool.AssertionPool),
            "AssertionPool",
        ),
        (
            lambda p: create_engine(
                f"sqlite:///{p}/a.db", connect_args={"check_same_thread": True}
            ),
            "check_same_thread",
        ),
        (
            lambda p: create_engine(f"sqlite:///{p}/a.db?check_same_thread=true"),
            "check_same_thread",
        ),
        (lambda p: create_engine("sqlite://", poolclass=sa_pool.StaticPool), "check_same_thread"),
        (lambda p: create_engine("sqlite+aiosqlite://"), "create_async_engine"),
        (
            lambda p: (
                ASYNC_ENGINES.setdefault(
                    "held", create_async_engine("sqlite+aiosqlite://")
                ).sync_engine
            ),
            "AsyncEngine itself",
        ),
    ],
    ids=[
        "singleton-thread-pool",
        "assertion-pool",
        "check-same-thread",
        "check-same-thread-url",
        "memory-static-pool-default",
        "async-dialect",
        "sync-engine-of-async-engine",
    ],
)
def test_refused_engines(tmp_path: Path, make: Callable[[Path], Engine], match: str) -> None:
    ASYNC_ENGINES.clear()
    host = make(tmp_path)
    try:
        with pytest.raises(ConfigurationError, match=match):
            wrap_engine(host)
    finally:
        host.dispose()


async def test_without_the_proxy_lookup_a_sync_engine_of_an_async_engine_is_still_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`AsyncEngine._retrieve_proxy_for_target` is internal: only the hint depends on it."""
    monkeypatch.setattr(AsyncEngine, "_retrieve_proxy_for_target", None)
    owner = create_async_engine("sqlite+aiosqlite://")
    try:
        with pytest.raises(ConfigurationError, match="create_async_engine"):
            wrap_engine(owner.sync_engine)
    finally:
        await owner.dispose()


def test_custom_creators_are_accepted(tmp_path: Path) -> None:
    """A host `creator` hides its connect arguments; FastStudio cannot check them."""
    path = tmp_path / "creator.db"
    host = create_engine(f"sqlite:///{path}", creator=lambda: sqlite3.connect(path))
    try:
        assert isinstance(wrap_engine(host), AsyncEngine)
    finally:
        host.dispose()


def test_a_connection_is_refused(make_host: HostFactory) -> None:
    host = make_host()
    with host.connect() as conn, pytest.raises(ConfigurationError, match="Connection"):
        wrap_engine(conn)
    with pytest.raises(ConfigurationError, match="Engine"):
        wrap_engine(object())  # type: ignore[arg-type]  # deliberately wrong type


# --------------------------------------------------------------------------- execution options


async def test_engine_execution_options_carry_over(make_host: HostFactory, tmp_path: Path) -> None:
    """`schema_translate_map` and friends apply to admin queries; variants keep theirs."""
    host = make_host()

    @event.listens_for(host, "connect")
    def _attach(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.execute(f"attach database '{tmp_path}/tenant.sqlite' as tenant")

    with host.begin() as conn:
        conn.exec_driver_sql("create table main.sync_items (id integer primary key, name text)")
        conn.exec_driver_sql("create table tenant.sync_items (id integer primary key, name text)")
        conn.exec_driver_sql("insert into tenant.sync_items (name) values ('tenant row')")
    variant = host.execution_options(schema_translate_map={None: "tenant"})
    assert wrap_engine(variant).sync_engine.get_execution_options() == {
        "schema_translate_map": {None: "tenant"}
    }
    assert wrap_engine(host).sync_engine.get_execution_options() == {}
    for engine, names in ((wrap_engine(variant), ["tenant row"]), (wrap_engine(host), [])):
        async with AsyncSession(engine) as session:
            assert (await session.scalars(select(Item.name))).all() == names


async def test_engine_isolation_level_carries_over_and_never_leaks(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    autocommit = wrap_engine(host.execution_options(isolation_level="AUTOCOMMIT"))
    async with autocommit.connect() as conn:
        await conn.execute(text("create table t (x integer)"))
        await conn.execute(text("insert into t values (1)"))
        level = await conn.run_sync(
            lambda sync: cast("Any", sync.connection.dbapi_connection).isolation_level
        )
        assert level is None  # pysqlite's autocommit
    await _settled(host)
    with host.connect() as host_conn:  # committed without a commit: autocommit applied...
        assert host_conn.exec_driver_sql("select x from t").scalar() == 1
        dbapi = cast("Any", host_conn.connection.dbapi_connection)
        assert dbapi.isolation_level == ""  # ...and reset when it went back
    assert await _raw(wrap_engine(host), lambda dbapi: dbapi.isolation_level) == ""


# --------------------------------------------------------------------------- driver objects (S1)


class HandleConnection(sqlite3.Connection):
    """A driver connection with an extra method returning a driver object."""

    def handle(self) -> sqlite3.Connection:
        return self

    def settings(self) -> dict[str, object]:
        return {"limits": [1, 2.5, None], "name": ("x", b"y")}


async def test_driver_objects_never_escape(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0, connect_args={"factory": HandleConnection})
    engine = wrap_engine(host)
    async with engine.connect() as conn:

        def use(sync: Any) -> Any:
            dbapi = sync.connection.driver_connection
            cursor = dbapi.execute("select ?", (1,))  # a wrapped cursor, on the worker
            assert isinstance(cursor, _sync_engine._Cursor)
            assert cursor.fetchall() == [(1,)]
            assert dbapi.execute("select 2").fetchone() == (2,)
            dbapi.execute("create temp table t (x integer)")
            many = dbapi.executemany("insert into t values (?)", [(1,), (2,)])
            assert many.rowcount == 2
            assert dbapi.settings() == {"limits": [1, 2.5, None], "name": ("x", b"y")}
            # The wrapped connection, not the driver's.
            assert cursor.connection is sync.connection.driver_connection
            for name in ("executescript", "iterdump", "backup", "blobopen"):
                with pytest.raises(AttributeError, match="driver object"):
                    getattr(dbapi, name)  # refused before anything runs
            with pytest.raises(TypeError, match=r"handle\(\) gives a driver object"):
                dbapi.handle()  # an unknown method: its result is checked
            return cursor

        cursor = await conn.run_sync(use)
    with pytest.raises(RuntimeError, match="closed"):
        cursor.execute("create table leaked (x)")  # its connection is back in the host pool
    with host.connect() as host_conn:
        tables = host_conn.exec_driver_sql("select name from sqlite_master").scalars().all()
    assert "leaked" not in tables


def test_only_data_counts_as_plain() -> None:
    assert _sync_engine._is_plain([[[[1]]]])
    assert not _sync_engine._is_plain([[[[[1]]]]])  # too deep to check
    assert not _sync_engine._is_plain({"k": object()})


# --------------------------------------------------------------------------- host.dispose() (S2)


async def test_the_cap_survives_host_dispose(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=0.2)
    engine = wrap_engine(host)
    state = _sync_engine._state_for(host)
    held = await engine.connect()
    await held.execute(text("select 1"))
    old_pool = host.pool
    host.dispose()  # a new host pool; the checkout above still counts
    assert _sync_engine._state_for(host) is state
    with pytest.raises(sa_exc.TimeoutError):
        async with engine.connect() as second:
            await second.execute(text("select 1"))
    await held.close()
    async with engine.connect() as second:
        assert await second.scalar(text("select 1")) == 1
    await _settled(host)
    assert state.in_use == 0
    # `held` went back to the pool that `host.dispose()` replaced, as with plain
    # SQLAlchemy; close it there, or it is only closed by the garbage collector
    # (an unclosed-connection ResourceWarning on Python 3.13).
    old_pool.dispose()


async def test_the_cap_survives_host_dispose_for_a_variant_wrapped_after_it(
    make_host: HostFactory,
) -> None:
    """A variant wrapped after ``host.dispose()`` shares the host's cap, held checkouts included."""
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=0.2)  # cap 1
    engine = wrap_engine(host)
    state = _sync_engine._state_for(host)
    held = await engine.connect()
    await held.execute(text("select 1"))
    old_pool = host.pool
    host.dispose()  # a new host pool, first reached through a new variant
    variant = host.execution_options(foo=1)
    late = wrap_engine(variant)
    assert _sync_engine._state_for(variant) is state
    with pytest.raises(sa_exc.TimeoutError):
        async with late.connect() as second:
            await second.execute(text("select 1"))
    await held.close()
    async with late.connect() as second:
        assert await second.scalar(text("select 1")) == 1
    await _settled(host)
    assert state.in_use == 0
    old_pool.dispose()  # as above: `held` went back to the replaced pool


# --------------------------------------------------------------------------- posted calls (S3)


async def test_a_base_exception_in_a_posted_call_never_stops_the_worker(
    make_host: HostFactory,
) -> None:
    host = make_host(poolclass=sa_pool.StaticPool, connect_args={"check_same_thread": False})
    engine = wrap_engine(host)

    class Interrupt(BaseException):
        pass

    def interrupt() -> None:
        raise Interrupt

    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        shared = _sync_engine._state_for(host)._shared
        assert shared is not None
        shared.post(interrupt)
        async with asyncio.timeout(10):  # a dead worker would never answer
            assert await conn.scalar(text("select 2")) == 2


# --------------------------------------------------------------------------- hand-offs (S4)


async def test_a_hand_off_to_a_closed_loop_is_reclaimed() -> None:
    """Sequential event loops on one pool: a grant that never ran frees its slot."""
    state = _sync_engine._PoolState(cap=1, wait=1.0, shared_thread=False)
    await state.acquire()
    old = asyncio.new_event_loop()
    state._waiters.append((old, old.create_future()))
    state.release()  # the grant is queued on `old`, which never runs it...
    old.close()
    async with asyncio.timeout(5):
        await state.acquire()  # ...so the slot is reclaimed, not lost
    assert state.in_use == 1
    state.release()
    assert state.in_use == 0


async def test_a_reclaimed_slot_goes_to_the_oldest_waiter() -> None:
    state = _sync_engine._PoolState(cap=1, wait=5.0, shared_thread=False)
    await state.acquire()
    old = asyncio.new_event_loop()
    state._waiters.append((old, old.create_future()))
    first = asyncio.create_task(state.acquire())
    await asyncio.sleep(0)
    state.release()  # handed to the waiter on `old`, which never runs the grant
    old.close()
    second = asyncio.create_task(state.acquire())  # the next acquire reclaims it...
    async with asyncio.timeout(5):
        await first  # ...and passes it to the oldest live waiter
    assert not second.done()
    state.release()
    async with asyncio.timeout(5):
        await second
    state.release()
    assert state.in_use == 0


# --------------------------------------------------------------------------- finalizer context (S5)


async def test_a_dropped_connection_goes_back_in_its_checkout_context(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant", default="<unset>")
    checkins: list[str] = []
    event.listen(host, "checkin", lambda *_: checkins.append(tenant.get()))
    dropped: list[object] = []

    async def request() -> None:
        tenant.set("request")
        async with engine.connect() as conn:
            # A raw wrapper checkout that nobody closes (a leaked DBAPI connection).
            pool = cast("Any", conn.sync_engine.pool)
            dropped.append(await conn.run_sync(lambda _sync: pool._creator()))

    await asyncio.create_task(request())
    tenant.set("collector")
    dropped.clear()
    gc.collect()  # the finalizer runs here, in the collector's context
    await _settled(host)
    assert checkins == ["request", "request"]


# --------------------------------------------------------------------------- invalidation (A4)


async def test_an_invalidated_connection_is_invalidated_in_the_host_pool(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    engine = wrap_engine(host)
    invalidated: list[BaseException | None] = []
    event.listen(host, "invalidate", lambda _dbapi, _record, exc: invalidated.append(exc))
    connects: list[object] = []
    event.listen(host, "connect", lambda dbapi, _record: connects.append(dbapi))
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        await conn.invalidate()  # explicit
    await _settled(host)
    assert invalidated == [None]
    async with engine.connect() as conn:  # the host pool opens a fresh DBAPI connection
        assert await conn.scalar(text("select 1")) == 1
    assert len(connects) == 2
    assert connects[0] is not connects[1]


async def test_a_disconnect_invalidates_the_host_connection(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    engine = wrap_engine(host)
    invalidated: list[BaseException | None] = []
    event.listen(host, "invalidate", lambda _dbapi, _record, exc: invalidated.append(exc))
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        # The driver connection dies under the wrapper (a server restart, say).
        await conn.run_sync(
            lambda sync: cast("Any", sync.connection.dbapi_connection)._dbapi.close()
        )
        with pytest.raises(sa_exc.DBAPIError) as caught:
            await conn.execute(text("select 1"))
        assert caught.value.connection_invalidated
        disconnect = caught.value.orig
    await _settled(host)
    assert invalidated == [disconnect]  # the wrapper's own error, not a failed reset
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1


# --------------------------------------------------------------------------- isolation reset


def _gated_isolation_factory(gate: Gate) -> type[sqlite3.Connection]:
    """A driver connection whose switch to autocommit blocks on `gate`."""
    level = cast("Any", sqlite3.Connection.isolation_level)

    def get_level(self: sqlite3.Connection) -> object:
        return level.__get__(self)

    def set_level(self: sqlite3.Connection, value: object) -> None:
        if value is None:
            gate()
        level.__set__(self, value)

    return type(
        "GatedConnection",
        (sqlite3.Connection,),
        {"isolation_level": property(get_level, set_level)},
    )


def _host_level_and_rows(host: Engine) -> tuple[object, int]:
    """The host's own view: its connection's level, and whether its rollback undoes."""
    with host.connect() as conn:
        level = cast("Any", conn.connection.dbapi_connection).isolation_level
        conn.exec_driver_sql("insert into t values (1)")
        conn.rollback()
        return level, conn.exec_driver_sql("select count(*) from t").scalar_one()


@pytest.mark.parametrize("phase", ["checkout", "setting the level", "statement"])
async def test_a_cancelled_request_never_leaks_its_isolation_level(
    make_host: HostFactory, gate: Gate, phase: str
) -> None:
    kw: dict[str, Any] = {"pool_size": 1, "max_overflow": 0, "pool_timeout": 5}
    if phase == "setting the level":
        kw["connect_args"] = {"factory": _gated_isolation_factory(gate)}
    host = make_host(**kw)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x integer)")
    if phase == "checkout":
        event.listen(host, "checkout", gate)
    autocommit = wrap_engine(host.execution_options(isolation_level="AUTOCOMMIT"))

    async def request() -> None:
        async with autocommit.connect() as conn:
            await conn.execute(select(func.gate()))

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        task = asyncio.create_task(request())
        await gate.entered()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.open()
        gc.collect()
        await _settled(host)
    dropped = [w for w in caught if "garbage collector" in str(w.message)]
    # Cancelled inside `engine_connect`, SQLAlchemy drops the connection unclosed;
    # the wrapper's finalizer gives it back (and resets it) instead.
    assert len(dropped) == (phase == "setting the level"), [str(w.message) for w in caught]
    if phase == "checkout":
        event.remove(host, "checkout", gate)
    assert _host_level_and_rows(host) == ("", 0)  # the host's default, and its rollback works


async def test_a_cancelled_per_connection_isolation_level_is_restored(
    make_host: HostFactory, gate: Gate
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=5)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x integer)")
    engine = wrap_engine(host)

    async def request() -> None:
        async with engine.connect() as conn:
            autocommit = await conn.execution_options(isolation_level="AUTOCOMMIT")
            await autocommit.execute(select(func.gate()))

    task = asyncio.create_task(request())
    await gate.entered()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.open()
    await _settled(host)
    assert _host_level_and_rows(host) == ("", 0)


async def test_a_failed_isolation_reset_invalidates_the_host_connection(
    make_host: HostFactory, gate: Gate, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=5)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x integer)")
    autocommit = wrap_engine(host.execution_options(isolation_level="AUTOCOMMIT"))
    invalidated: list[BaseException | None] = []
    event.listen(host, "invalidate", lambda _dbapi, _record, exc: invalidated.append(exc))
    broken = RuntimeError("cannot reset")

    def refuse(_dbapi_connection: object) -> None:
        raise broken

    async def request() -> None:
        async with autocommit.connect() as conn:
            await conn.execute(select(func.gate()))

    task = asyncio.create_task(request())
    await gate.entered()
    monkeypatch.setattr(host.dialect, "reset_isolation_level", refuse)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.open()
    await _settled(host)
    monkeypatch.undo()
    assert invalidated == [broken]  # discarded, never returned in autocommit
    assert _host_level_and_rows(host) == ("", 0)  # a fresh connection


async def test_a_normal_close_restores_the_level_once_more_harmlessly(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=1, max_overflow=0)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x integer)")
    # AUTOCOMMIT changes pysqlite's `isolation_level` (to None), so the
    # assertion fails unless a give-back restores it; SERIALIZABLE would not.
    autocommit = wrap_engine(host.execution_options(isolation_level="AUTOCOMMIT"))
    async with autocommit.connect() as conn:
        await conn.execute(text("select 1"))
    await _settled(host)
    assert _host_level_and_rows(host) == ("", 0)


# --------------------------------------------------------------------------- rollback at give-back


def _no_reset_host(make_host: HostFactory, **kw: Any) -> Engine:
    """A host pool that never rolls back returned connections itself."""
    options = {"pool_size": 1, "max_overflow": 0, "pool_timeout": 5, **kw}
    host = make_host(pool_reset_on_return=None, **options)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x text)")
    return host


def _host_commits_on_the_returned_connection(host: Engine) -> tuple[bool, list[str]]:
    """Whether the returned connection is mid-transaction, and what a host commit persists."""
    with host.connect() as conn:
        in_transaction = cast("Any", conn.connection.dbapi_connection).in_transaction
        conn.exec_driver_sql("insert into t values ('host')")
        conn.commit()
    with host.connect() as conn:
        return in_transaction, list(conn.exec_driver_sql("select x from t").scalars())


async def test_a_cancelled_write_never_reaches_a_host_pool_without_reset(
    make_host: HostFactory, gate: Gate
) -> None:
    host = _no_reset_host(make_host)
    engine = wrap_engine(host)

    async def request() -> None:
        async with AsyncSession(engine) as session:
            await session.execute(text("insert into t values ('admin-uncommitted')"))
            await session.execute(select(func.gate()))

    task = asyncio.create_task(request())
    await gate.entered()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.open()
    await _settled(host)
    assert _host_commits_on_the_returned_connection(host) == (False, ["host"])


async def test_a_dropped_connection_is_rolled_back_without_host_reset(
    make_host: HostFactory,
) -> None:
    host = _no_reset_host(make_host, pool_size=2)  # one held, one dropped
    engine = wrap_engine(host)
    dropped: list[object] = []
    async with engine.connect() as conn:
        pool = cast("Any", conn.sync_engine.pool)

        def write(_sync: object) -> None:
            raw = pool._creator()  # a wrapper checkout nobody closes
            raw.cursor().execute("insert into t values ('admin-uncommitted')")
            dropped.append(raw)

        await conn.run_sync(write)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ResourceWarning)
        dropped.clear()
        gc.collect()  # the finalizer gives it back
    await _settled(host)
    assert _host_commits_on_the_returned_connection(host) == (False, ["host"])


async def test_a_cancelled_checkout_is_rolled_back_without_host_reset(
    make_host: HostFactory, gate: Gate
) -> None:
    host = _no_reset_host(make_host)
    engine = wrap_engine(host)

    def checkout(dbapi_connection: Any, *_: object) -> None:
        dbapi_connection.execute("insert into t values ('checkout-uncommitted')")
        gate()

    event.listen(host, "checkout", checkout)

    async def request() -> None:
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))

    task = asyncio.create_task(request())
    await gate.entered()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.open()
    await _settled(host)
    event.remove(host, "checkout", checkout)
    assert _host_commits_on_the_returned_connection(host) == (False, ["host"])


class _Interrupt(BaseException):
    pass


@pytest.mark.parametrize("error", [sqlite3.OperationalError("rollback failed"), _Interrupt()])
async def test_a_failed_give_back_rollback_invalidates(
    make_host: HostFactory, gate: Gate, error: BaseException, caplog: pytest.LogCaptureFixture
) -> None:
    failing: list[BaseException] = []

    class FailingRollback(sqlite3.Connection):
        def rollback(self) -> None:
            if failing:
                raise failing[0]
            super().rollback()

    host = _no_reset_host(make_host, connect_args={"factory": FailingRollback})
    engine = wrap_engine(host)
    invalidated: list[BaseException | None] = []
    event.listen(host, "invalidate", lambda _dbapi, _record, exc: invalidated.append(exc))

    async def request() -> None:
        async with AsyncSession(engine) as session:
            await session.execute(text("insert into t values ('admin-uncommitted')"))
            await session.execute(select(func.gate()))

    task = asyncio.create_task(request())
    await gate.entered()
    failing.append(error)
    with caplog.at_level(logging.DEBUG, logger="faststudio.sync_engine"):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.open()
        await _settled(host)
    failing.clear()
    assert invalidated == [error]  # discarded with its transaction, never returned
    _assert_logged_without_the_error(caplog, type(error).__name__, "rollback failed")
    assert _host_commits_on_the_returned_connection(host) == (False, ["host"])


# --------------------------------------------------------------------------- raw driver writes


@pytest.mark.parametrize("cancel", [False, True])
async def test_raw_driver_attribute_writes_are_undone_at_give_back(
    make_host: HostFactory, gate: Gate, cancel: bool
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=5)
    with host.begin() as conn:
        conn.exec_driver_sql("create table t (x text)")
    engine = wrap_engine(host)

    async def request() -> None:
        async with engine.connect() as conn:

            def write(sync: Any) -> None:
                dbapi = sync.connection.dbapi_connection
                dbapi.isolation_level = None  # pysqlite autocommit, behind SQLAlchemy's back
                dbapi.isolation_level = "IMMEDIATE"
                assert dbapi.isolation_level == "IMMEDIATE"

            await conn.run_sync(write)
            if cancel:
                await conn.execute(select(func.gate()))

    if cancel:
        task = asyncio.create_task(request())
        await gate.entered()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        gate.open()
    else:
        await request()
    await _settled(host)
    with host.connect() as conn:  # back to the value before the first write
        assert cast("Any", conn.connection.dbapi_connection).isolation_level == ""


# --------------------------------------------------------------------------- worker reuse (M60)


@pytest.fixture
def idle_timeout(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    """Set the idle timeout of workers started from now on."""

    def set_timeout(seconds: float) -> None:
        monkeypatch.setattr(_sync_engine, "WORKER_IDLE_TIMEOUT", seconds)

    return set_timeout


async def test_idle_workers_are_reused(make_host: HostFactory) -> None:
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    threads: list[threading.Thread] = []

    @event.listens_for(host, "checkout")
    def _where(*_: Any) -> None:
        threads.append(threading.current_thread())

    for _ in range(3):
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
    assert len(threads) == 3
    assert len(set(threads)) == 1  # one thread served every checkout
    assert sync_workers() == {threads[0]}  # idle, still alive
    state = _sync_engine._state_for(host)
    assert state.in_use == 0  # an idle worker holds no slot
    await _settled(host)


async def test_idle_workers_exit_after_the_idle_timeout(
    make_host: HostFactory, idle_timeout: Callable[[float], None]
) -> None:
    idle_timeout(0.05)
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        (worker,) = sync_workers()  # captured while busy: no timing assumption
    await asyncio.to_thread(worker.join, 10)
    assert not worker.is_alive()
    state = _sync_engine._state_for(host)
    assert state._idle == []
    async with engine.connect() as conn:  # a new worker; the exited one is joined
        assert await conn.scalar(text("select 1")) == 1
    assert worker not in sync_workers()
    assert state._exiting == []
    await _settled(host)


async def test_a_busy_worker_never_exits_on_the_idle_timeout(
    make_host: HostFactory, idle_timeout: Callable[[float], None]
) -> None:
    """The timeout only ends idle workers: a checkout keeps its thread however long it idles."""
    idle_timeout(0.01)
    engine = wrap_engine(make_host())
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        (worker,) = sync_workers()
        await asyncio.sleep(0.2)  # many timeouts, while the checkout is open
        assert worker.is_alive()
        assert await conn.scalar(text("select 2")) == 2
    await _settled(engine.sync_engine)


async def test_disposing_the_wrapper_stops_its_idle_workers(make_host: HostFactory) -> None:
    host = make_host(pool_size=3, max_overflow=0)
    engine = wrap_engine(host)
    async with engine.connect() as a, engine.connect() as b:
        await a.execute(text("select 1"))
        await b.execute(text("select 1"))
    workers = sync_workers()
    assert len(workers) == 2
    await engine.dispose()
    for worker in workers:
        await asyncio.to_thread(worker.join, 10)
        assert not worker.is_alive()
    async with engine.connect() as conn:  # still usable: a new worker
        assert await conn.scalar(text("select 1")) == 1
    await engine.dispose()
    assert host.pool.checkedout() == 0  # type: ignore[attr-defined]


async def test_live_threads_never_outnumber_the_cap_under_churn(
    make_host: HostFactory, idle_timeout: Callable[[float], None]
) -> None:
    """Reuse, idle exits and new threads interleave; live threads stay within the cap."""
    idle_timeout(0.005)  # workers exit between bursts, while others start
    host = make_host(pool_size=2, max_overflow=1, pool_timeout=30)  # cap 3
    engine = wrap_engine(host)
    peak = [0]

    @event.listens_for(host, "checkout")
    def _count(*_: Any) -> None:
        peak[0] = max(peak[0], len(sync_workers()))

    async def request(i: int) -> int:
        if i % 3 == 0:
            await asyncio.sleep(0.01 * (i % 5))  # let some workers go idle and exit
        async with engine.connect() as conn:
            return cast("int", await conn.scalar(text("select 1")))

    for _ in range(5):
        assert sum(await asyncio.gather(*(request(i) for i in range(30)))) == 30
        peak[0] = max(peak[0], len(sync_workers()))
    assert 1 <= peak[0] <= 3
    await _settled(host)


def test_an_idle_worker_never_waits_for_the_lock(idle_timeout: Callable[[float], None]) -> None:
    """`lease` joins exiting workers while holding the lock, so an idle worker only tries it."""
    idle_timeout(0.01)
    state = _sync_engine._PoolState(cap=1, wait=1.0, shared_thread=False)
    state.in_use = 1
    worker = state.lease()  # a fresh thread for this "checkout"
    worker.post(lambda: state.finish(worker))  # the give-back: it goes idle
    deadline = time.monotonic() + 10
    while state.in_use and time.monotonic() < deadline:
        time.sleep(0.001)
    assert state._idle == [worker]
    with state._lock:  # as `lease` does while joining: the worker must not block on it
        time.sleep(0.1)  # several idle timeouts, each finding the lock taken
        assert worker.is_alive()
        assert state._idle == [worker]  # it kept waiting, idle and reusable
    worker.join(10)  # the next timeout finds the lock free: it exits
    assert not worker.is_alive()
    assert state._idle == []
    assert state._exiting == [worker]


def test_a_stopped_idle_worker_never_takes_the_lock_again(
    idle_timeout: Callable[[float], None],
) -> None:
    """Once `stop_idle` lists it as exiting, a worker exits without the lock (`lease` joins it)."""
    idle_timeout(0.01)
    state = _sync_engine._PoolState(cap=1, wait=1.0, shared_thread=False)
    state.in_use = 1
    worker = state.lease()
    worker.post(lambda: state.finish(worker))
    deadline = time.monotonic() + 10
    while state.in_use and time.monotonic() < deadline:
        time.sleep(0.001)
    with state._lock:
        state.stop_idle_locked()
        worker.join(10)  # it exits while the lock is held: it never needed it
        assert not worker.is_alive()
    assert state._idle == []


async def test_a_static_pool_keeps_one_shared_worker_across_checkouts(
    make_host: HostFactory,
) -> None:
    host = make_host(poolclass=sa_pool.StaticPool, connect_args={"check_same_thread": False})
    engine = wrap_engine(host)
    threads: list[threading.Thread] = []

    @event.listens_for(host, "checkout")
    def _where(*_: Any) -> None:
        threads.append(threading.current_thread())

    for _ in range(2):
        async with engine.connect() as a, engine.connect() as b:
            await a.execute(text("select 1"))
            await b.execute(text("select 1"))
            assert len(sync_workers()) == 1
    assert len(set(threads)) == 1  # shared, then idle, then shared again
    await _settled(host)


# --------------------------------------------------------------------------- connection.info (M60)


class _Info:
    """Shaped like psycopg's `ConnectionInfo`: plain data and driver objects."""

    transaction_status: object = 0

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.pgconn = connection  # a driver object

    def parameter_status(self, name: str) -> str:
        return name


class InfoConnection(sqlite3.Connection):
    @property
    def info(self) -> _Info:
        return _Info(self)


async def test_connection_info_is_a_read_only_data_proxy(make_host: HostFactory) -> None:
    host = make_host(pool_size=1, max_overflow=0, connect_args={"factory": InfoConnection})
    engine = wrap_engine(host)
    async with engine.connect() as conn:

        def use(sync: Any) -> None:
            info = sync.connection.dbapi_connection.info
            assert info.transaction_status == 0  # what SQLAlchemy's psycopg dialect reads
            for name in ("pgconn", "parameter_status", "_private"):
                with pytest.raises(AttributeError, match="not exposed"):
                    getattr(info, name)
            with pytest.raises(AttributeError, match="read-only"):
                info.transaction_status = 1

        await conn.run_sync(use)


async def test_connection_info_refuses_a_driver_object(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = make_host(pool_size=1, max_overflow=0, connect_args={"factory": InfoConnection})
    engine = wrap_engine(host)
    monkeypatch.setattr(_Info, "transaction_status", property(lambda self: self.pgconn))
    async with engine.connect() as conn:

        def use(sync: Any) -> None:
            with pytest.raises(AttributeError, match="driver object"):
                _ = sync.connection.dbapi_connection.info.transaction_status

        await conn.run_sync(use)


async def test_a_driver_without_connection_info_has_none(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host())
    async with engine.connect() as conn:

        def use(sync: Any) -> None:
            with pytest.raises(AttributeError, match="info"):
                _ = sync.connection.dbapi_connection.info

        await conn.run_sync(use)


# --------------------------------------------------------------------------- SQLite cursors (M60)


async def test_sqlite_streams_results_through_a_lazy_cursor(make_host: HostFactory) -> None:
    """`yield_per` / `stream_results` fetch lazily on SQLite, as on server databases."""
    host = make_host()
    engine = wrap_engine(host)
    await _setup(engine)
    async with AsyncSession(engine) as session, session.begin():
        session.add_all(Item(name=f"n{i}") for i in range(5))
    fetches: list[int] = []
    real_fetch = _sync_engine._Cursor._fetch

    def fetch(self: Any, method: str, *args: object) -> object:
        fetches.append(len(args))
        return real_fetch(self, method, *args)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_sync_engine._Cursor, "_fetch", fetch)
        async with AsyncSession(engine) as session:
            result = await session.stream_scalars(
                select(Item.name).order_by(Item.id).execution_options(yield_per=2)
            )
            names = [name async for name in result]
            buffered = (await session.scalars(select(Item.name).order_by(Item.id))).all()
    assert names == buffered == [f"n{i}" for i in range(5)]
    assert len(fetches) >= 3  # 2 + 2 + 1 rows, each fetched on demand
    assert host.dialect.supports_server_side_cursors is False  # the host's own is unchanged
    await _settled(host)


def test_only_sqlite_without_server_side_cursors_streams_lazily() -> None:
    """Server dialects (and aiosqlite) keep their own server-side cursors."""
    from sqlalchemy.dialects.mysql.pymysql import MySQLDialect_pymysql  # noqa: PLC0415
    from sqlalchemy.dialects.postgresql.psycopg2 import PGDialect_psycopg2  # noqa: PLC0415
    from sqlalchemy.dialects.sqlite.aiosqlite import SQLiteDialect_aiosqlite  # noqa: PLC0415
    from sqlalchemy.dialects.sqlite.pysqlite import SQLiteDialect_pysqlite  # noqa: PLC0415

    for base in (PGDialect_psycopg2, MySQLDialect_pymysql, SQLiteDialect_aiosqlite):
        assert _sync_engine._streaming(base) == {}
    streaming = _sync_engine._streaming(SQLiteDialect_pysqlite)
    assert streaming["supports_server_side_cursors"] is True
    context = cast("type[Any]", streaming["execution_ctx_cls"])
    assert issubclass(context, SQLiteDialect_pysqlite.execution_ctx_cls)


# --------------------------------------------------------------------------- engine events (M60)


async def test_host_connection_events_fire_once_per_admin_query(make_host: HostFactory) -> None:
    host = make_host()
    engine = wrap_engine(host)
    seen: list[str] = []
    for name in ("begin", "commit", "rollback", "after_cursor_execute", "before_cursor_execute"):
        event.listen(host, name, lambda *_, n=name: seen.append(n))
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        await conn.commit()
        await conn.execute(text("select 2"))
        await conn.rollback()
    assert seen == [
        "begin",
        "before_cursor_execute",
        "after_cursor_execute",
        "commit",
        "begin",
        "before_cursor_execute",
        "after_cursor_execute",
        "rollback",
    ]


async def test_a_listener_added_later_fires_until_removed(make_host: HostFactory) -> None:
    host = make_host()
    engine = wrap_engine(host)  # built before the listener exists
    seen: list[str] = []

    def listener(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        seen.append(statement)

    event.listen(host, "before_cursor_execute", listener)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        event.remove(host, "before_cursor_execute", listener)
        await conn.execute(text("select 2"))
    assert seen == ["select 1"]


async def test_retval_listeners_rewrite_statements_and_parameters(make_host: HostFactory) -> None:
    host = make_host()
    engine = wrap_engine(host)

    @event.listens_for(host, "before_cursor_execute", retval=True)
    def rewrite(
        _conn: Any, _cursor: Any, statement: str, parameters: Any, *_: Any
    ) -> tuple[str, Any]:
        return statement.replace("/* tag */", "/* traced */"), (41,)

    async with engine.connect() as conn:
        assert await conn.scalar(text("select :x + 1 /* tag */"), {"x": 1}) == 42


async def test_engine_class_listeners_fire_exactly_once(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host())
    seen: list[str] = []

    def listener(*_: Any) -> None:
        seen.append("class")

    event.listen(Engine, "before_cursor_execute", listener)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
    finally:
        event.remove(Engine, "before_cursor_execute", listener)
    assert seen == ["class"]


async def test_variants_keep_their_options_and_the_hosts_listeners(
    make_host: HostFactory,
) -> None:
    host = make_host()
    variant = host.execution_options(tag="variant")
    seen: list[str] = []
    event.listen(host, "before_cursor_execute", lambda *_: seen.append("host"))
    event.listen(variant, "before_cursor_execute", lambda *_: seen.append("variant"))
    async with wrap_engine(variant).connect() as conn:
        assert cast("Any", conn.sync_connection).get_execution_options()["tag"] == "variant"
        await conn.execute(text("select 1"))
    async with wrap_engine(host).connect() as conn:
        assert "tag" not in cast("Any", conn.sync_connection).get_execution_options()
        await conn.execute(text("select 1"))
    assert sorted(seen) == ["host", "host", "variant"]  # each once per query, in SQLAlchemy's order


async def test_listeners_see_the_request_context_and_only_wrapped_objects(
    make_host: HostFactory,
) -> None:
    """Listeners run where SQLAlchemy runs (the request's greenlet), never with driver objects."""
    host = make_host()
    engine = wrap_engine(host)
    tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant")
    seen: list[tuple[str, type, type]] = []

    @event.listens_for(host, "before_cursor_execute")
    def listener(conn: Any, cursor: Any, *_: Any) -> None:
        dbapi = conn.connection.dbapi_connection
        seen.append((tenant.get("<unset>"), type(cursor), type(dbapi)))

    async def request(name: str) -> None:
        tenant.set(name)
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))

    await asyncio.gather(request("acme"), request("globex"))
    assert sorted(seen) == [
        ("acme", _sync_engine._Cursor, _sync_engine._Connection),
        ("globex", _sync_engine._Cursor, _sync_engine._Connection),
    ]


async def test_a_failing_listener_never_leaks_the_slot_or_connection(
    make_host: HostFactory,
) -> None:
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=0.5)
    engine = wrap_engine(host)
    await _setup(engine)

    @event.listens_for(host, "before_cursor_execute")
    def refuse(_conn: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if "boom" in statement:
            msg = "listener refused"
            raise RuntimeError(msg)

    async def write() -> None:
        async with AsyncSession(engine) as session, session.begin():
            session.add(Item(name="written"))
            await session.flush()
            await session.execute(text("select 'boom'"))

    with pytest.raises(RuntimeError, match="listener refused"):
        await write()
    state = _sync_engine._state_for(host)
    assert state.in_use == 0
    assert host.pool.checkedout() == 0  # type: ignore[attr-defined]
    async with AsyncSession(engine) as session:  # rolled back; the one slot is free again
        assert (await session.scalars(select(Item.name))).all() == []
    await _settled(host)


async def test_disposing_the_wrapper_never_tells_the_host_it_was_disposed(
    make_host: HostFactory,
) -> None:
    host = make_host()
    engine = wrap_engine(host)
    disposed: list[object] = []
    event.listen(host, "engine_disposed", disposed.append)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    await engine.dispose()
    assert disposed == []
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1


async def test_disposing_the_host_stops_the_idle_workers(make_host: HostFactory) -> None:
    """``host.dispose()`` (your lifespan's shutdown) stops FastStudio's idle workers too."""
    host = make_host()
    engine = wrap_engine(host)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    state = _sync_engine._state_for(host)
    deadline = time.monotonic() + 10
    while state.in_use or not state._idle:
        assert time.monotonic() < deadline, "the worker never went idle"
        await asyncio.sleep(0.001)
    idle = list(state._idle)
    host.dispose()
    assert state._idle == []
    for worker in idle:
        await asyncio.to_thread(worker.join, 10)
        assert not worker.is_alive()
    async with engine.connect() as conn:  # the wrapper still works: a new worker starts
        assert await conn.scalar(text("select 1")) == 1
    await _settled(host)


async def test_the_host_dispose_listener_is_added_once_and_holds_no_wrapper(
    make_host: HostFactory,
) -> None:
    host = make_host()
    engine = wrap_engine(host)
    wrapper = weakref.ref(engine)
    assert event.contains(host, "engine_disposed", _sync_engine._stop_idle_workers)
    assert wrap_engine(host) is engine
    del engine
    gc.collect()
    assert wrapper() is None  # the listener keeps no wrapper alive
    wrap_engine(host)  # a new wrapper over the same host
    listeners = host.dispatch.engine_disposed
    assert list(listeners).count(_sync_engine._stop_idle_workers) == 1
    await _settled(host)


def test_disposing_an_engine_with_no_wrapper_state_is_a_no_op(make_host: HostFactory) -> None:
    host = make_host()
    _sync_engine._stop_idle_workers(host)  # never wrapped: nothing to stop
    assert _host_state(host) is None


async def test_a_dispose_before_the_fork_reset_touches_nothing(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Seen from another process (a child before the reset), the parent's state is left alone."""
    host = make_host()
    engine = wrap_engine(host)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    state = _sync_engine._state_for(host)
    deadline = time.monotonic() + 10
    while state.in_use or not state._idle:
        assert time.monotonic() < deadline, "the worker never went idle"
        await asyncio.sleep(0.001)
    monkeypatch.setattr(_sync_engine, "_PID", -1)  # as in a child before the reset
    host.dispose()  # (the subprocess test below holds the lock at a real fork)
    assert len(state._idle) == 1  # not stopped: its lock was not even taken
    monkeypatch.undo()
    await _settled(host)


async def _idle_after_dispose(
    make_host: HostFactory, *, wrap_variant: bool, dispose_variant: bool
) -> int:
    host = make_host()
    variant = host.execution_options(isolation_level="SERIALIZABLE").execution_options(foo=1)
    wrapped = variant if wrap_variant else host
    engine = wrap_engine(wrapped)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    state = _sync_engine._state_for(wrapped)
    deadline = time.monotonic() + 10
    while state.in_use or not state._idle:
        assert time.monotonic() < deadline, "the worker never went idle"
        await asyncio.sleep(0.001)
    (variant if dispose_variant else host).dispose()
    idle = len(state._idle)
    await _settled(host)
    return idle


@pytest.mark.parametrize(
    ("wrap_variant", "dispose_variant"), [(False, True), (True, False), (True, True)]
)
async def test_disposing_any_variant_of_the_host_stops_the_idle_workers(
    make_host: HostFactory, *, wrap_variant: bool, dispose_variant: bool
) -> None:
    """An ``execution_options()`` variant shares the host's pool: either one's dispose counts."""
    assert (
        await _idle_after_dispose(
            make_host, wrap_variant=wrap_variant, dispose_variant=dispose_variant
        )
        == 0
    )


@pytest.mark.parametrize("first_is_root", [True, False])
async def test_a_variant_wrapped_after_a_dispose_shares_the_roots_state(
    make_host: HostFactory, *, first_is_root: bool
) -> None:
    """Wrap the root (or a variant), dispose the root, wrap a new variant: one cap state.

    Its idle workers, the first wrapper's included, stop at the next dispose.
    """
    host = make_host()
    first = host if first_is_root else host.execution_options(foo=1)
    await _settle_one(wrap_engine(first), first)
    first_state = _sync_engine._ENGINE_STATES[first]
    host.dispose()  # a new pool, not yet used by `first`
    second = host.execution_options(bar=2)
    await _settle_one(wrap_engine(second), second)
    assert _sync_engine._ENGINE_STATES[second] is first_state
    assert _sync_engine._ENGINE_STATES[host] is first_state
    assert len(first_state._idle) == 1
    host.dispose()
    assert first_state._idle == []
    await _settled(host)


async def _settle_one(engine: AsyncEngine, host: Engine) -> None:
    """Check out once through `engine` (over `host`) and wait until its worker is idle."""
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    deadline = time.monotonic() + 10
    while True:
        state = _host_state(host)
        if state is not None and not state.in_use and state._idle:
            return
        assert time.monotonic() < deadline, "the worker never went idle"
        await asyncio.sleep(0.001)


def test_a_variant_without_its_parent_link_is_refused(make_host: HostFactory) -> None:
    """``OptionEngine._proxied`` is checked, like the other internals (§4).

    (SQLAlchemy's own ``OptionEngine.pool`` reads it too, so `wrap_engine`
    could not get this far; `_root_engine` runs before anything is cached.)
    """
    variant = make_host().execution_options(foo=1)
    del variant.__dict__["_proxied"]
    with pytest.raises(ConfigurationError, match="_proxied"):
        _sync_engine._root_engine(variant)


async def test_disposing_the_host_during_checkouts_keeps_the_cap(
    make_host: HostFactory,
    idle_timeout: Callable[[float], None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Host disposals from other threads while checkouts run: the cap holds, nothing leaks.

    A `NullPool` host, so only FastStudio's cap makes requests wait: a
    `QueuePool` swapped out under a thread waiting on it can hold that
    thread for its whole ``pool_timeout`` (SQLAlchemy's pool, with or
    without FastStudio), which would make this test slow at random.
    """
    idle_timeout(0.02)
    monkeypatch.setattr(_sync_engine, "DEFAULT_CAP", 3)
    monkeypatch.setattr(_sync_engine, "DEFAULT_WAIT", 30.0)
    host = make_host(poolclass=sa_pool.NullPool)  # cap 3 (DEFAULT_CAP)
    engine = wrap_engine(host)
    peak = [0]
    stop = threading.Event()

    @event.listens_for(host, "checkout")
    def _count(*_: Any) -> None:
        peak[0] = max(peak[0], len(sync_workers()))

    def dispose_repeatedly() -> None:
        while not stop.is_set():
            host.dispose()
            time.sleep(0.001)

    disposers = [threading.Thread(target=dispose_repeatedly) for _ in range(2)]
    for thread in disposers:
        thread.start()
    try:

        async def request() -> int:
            async with engine.connect() as conn:
                return cast("int", await conn.scalar(text("select 1")))

        for _ in range(20):
            assert sum(await asyncio.gather(*(request() for _ in range(9)))) == 9
    finally:
        stop.set()
        for thread in disposers:
            thread.join(10)
    assert 1 <= peak[0] <= 3
    await _settled(host)


def test_without_option_engines_sync_engines_are_refused(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events must never be dropped silently: no forwarding, no wrapper."""
    monkeypatch.setattr(_sync_engine, "_OPTION_ENGINE", None)
    with pytest.raises(ConfigurationError, match="OptionEngine"):
        wrap_engine(make_host())


def test_an_option_engine_that_stops_joining_events_is_refused(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy.engine.base import OptionEngine  # noqa: PLC0415

    class Unjoined(OptionEngine):
        def __init__(self, proxied: Engine, execution_options: Any) -> None:
            super().__init__(proxied, execution_options)
            del self.dispatch  # a fresh dispatcher: the host's listeners are not joined

    monkeypatch.setattr(_sync_engine, "_OPTION_ENGINE", Unjoined)
    monkeypatch.setattr(_sync_engine, "_ENGINE_CLASSES", {})
    with pytest.raises(ConfigurationError, match="events"):
        wrap_engine(make_host())


async def test_async_engines_fire_their_listeners_as_before(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/async.sqlite")
    seen: list[str] = []
    event.listen(engine.sync_engine, "before_cursor_execute", lambda *_: seen.append("x"))
    try:
        async with engine.connect() as conn:
            await conn.execute(text("select 1"))
    finally:
        await engine.dispose()
    assert seen == ["x"]


async def test_the_wrapper_engine_takes_later_options_and_dispose_without_close(
    make_host: HostFactory,
) -> None:
    host = make_host()
    engine = wrap_engine(host)
    engine.sync_engine.update_execution_options(tag="later")
    assert engine.sync_engine.get_execution_options()["tag"] == "later"
    assert "tag" not in host.get_execution_options()  # the host is unchanged
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
    await engine.dispose(close=False)  # a new wrapper pool; the old one is left alone
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1


# --------------------------------------------------------------------------- driver errors (M60)


class LeakyCursor(sqlite3.Cursor):
    """Raises errors that hold driver objects, as ``psycopg2.Error.cursor`` does."""

    def execute(self, sql: str, parameters: Any = (), /) -> LeakyCursor:
        try:
            return super().execute(sql, parameters)
        except sqlite3.Error as exc:
            error = sqlite3.OperationalError(*exc.args)
            error.sqlite_errorcode = exc.sqlite_errorcode
            error.cursor = self  # type: ignore[attr-defined]
            error.handles = [self.connection]  # type: ignore[attr-defined]
            raise error from exc


class LeakyConnection(sqlite3.Connection):
    def cursor(self, factory: Any = LeakyCursor) -> Any:
        return super().cursor(factory)


async def test_driver_errors_reach_the_caller_without_driver_objects(
    make_host: HostFactory,
) -> None:
    host = make_host(connect_args={"factory": LeakyConnection})
    engine = wrap_engine(host)
    listener_saw: list[list[str]] = []

    @event.listens_for(host, "handle_error")
    def _seen(context: Any) -> None:
        listener_saw.append(driver_objects_in(context.original_exception))

    async with engine.connect() as conn:
        with pytest.raises(sa_exc.OperationalError) as caught:
            await conn.execute(text("select * from missing_table"))
    orig = cast("Any", caught.value.orig)
    assert type(orig) is sqlite3.OperationalError  # the driver's class...
    assert "missing_table" in str(orig)  # ...message...
    assert orig.sqlite_errorcode == 1  # ...and error code survive
    assert getattr(orig, "cursor", "missing") is None  # the driver objects do not
    assert getattr(orig, "handles", "missing") is None
    assert driver_objects_in(caught.value) == []
    assert listener_saw == [[]]


#: Fails on its third row, so a lazily fetched cursor fails in a fetch, not in execute.
FAILS_ON_THIRD_ROW = (
    "select abs(x) from (select 1 as x union all select 2 union all select -9223372036854775808)"
)


@pytest.mark.parametrize("stream", [False, True])
async def test_tracebacks_of_driver_errors_hold_no_driver_objects(
    make_host: HostFactory, stream: bool
) -> None:
    """The worker's frames (its cursor, its error) are cut off the traceback."""
    engine = wrap_engine(make_host(connect_args={"factory": LeakyConnection}))

    async def run() -> None:
        async with engine.connect() as conn:
            if stream:  # a lazily fetched cursor: the error comes from a fetch
                result = await conn.stream(text(FAILS_ON_THIRD_ROW))
                await result.all()
            else:
                await conn.execute(text("select * from missing_table"))

    with pytest.raises(sa_exc.DBAPIError) as caught:
        await run()
    assert driver_objects_in(caught.value) == []


async def test_a_refused_driver_object_never_reaches_the_event_loop(
    make_host: HostFactory,
) -> None:
    """Driver objects are refused on the worker: not even the refusal's traceback holds one."""
    host = make_host(pool_size=1, max_overflow=0, connect_args={"factory": HandleConnection})
    engine = wrap_engine(host)
    async with engine.connect() as conn:

        def use(sync: Any) -> BaseException:
            with pytest.raises(TypeError, match="driver object") as returned:
                sync.connection.dbapi_connection.handle()
            return returned.value

        error = await conn.run_sync(use)
    assert driver_objects_in(error) == []


def test_sanitizing_keeps_plain_errors_and_cuts_unsafe_ones() -> None:
    class OpaqueError(Exception):
        def __init__(self, handle: object) -> None:
            super().__init__(handle)  # driver object in args

        def __reduce__(self) -> Any:
            msg = "cannot copy"
            raise TypeError(msg)

    plain = ValueError("plain")
    assert _sync_engine._sanitized(plain) is plain  # nothing to strip
    handle = sqlite3.connect(":memory:")
    try:
        opaque = _sync_engine._sanitized(OpaqueError(handle))
        assert driver_objects_in(opaque) == []
        assert isinstance(opaque, Exception)
        assert "sqlite3.Connection" in str(opaque)  # the message survives, as text
        chained = ValueError("outer")
        chained.__cause__ = OpaqueError(handle)
        chained.__context__ = chained  # a cycle: walked once
        clean = _sync_engine._sanitized(chained)
        assert driver_objects_in(clean) == []
        assert clean.__context__ is clean
    finally:
        handle.close()


class SlottedError(Exception):
    """Holds a driver object in a slot that refuses writes."""

    __slots__ = ("handle",)

    def __init__(self, handle: object) -> None:
        object.__setattr__(self, "handle", handle)
        super().__init__(handle)  # a copy holds it again; clearing it is refused

    def __setattr__(self, name: str, value: object) -> None:
        msg = "read-only"
        raise AttributeError(msg)


class SlotStickyError(Exception):
    """A slot that every copy fills with a driver object again, but that can be cleared."""

    __slots__ = ("handle",)
    default: object = None

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.handle = SlotStickyError.default


class NeedsTwoError(BaseException):
    def __init__(self, first: object, second: object) -> None:
        super().__init__(first, second)

    def __reduce__(self) -> Any:
        msg = "cannot copy"
        raise TypeError(msg)


class StickyError(Exception):
    """Picks up a driver object whatever it is built from."""

    handle: object = None

    def __init__(self, *args: object) -> None:
        super().__init__(*args)
        self.handle = StickyError.handle

    def __reduce__(self) -> Any:
        msg = "cannot copy"
        raise TypeError(msg)


class BrokenStrError(Exception):
    def __str__(self) -> str:
        msg = "no message"
        raise ValueError(msg)


def test_sanitizing_falls_back_to_plain_errors() -> None:
    handle = sqlite3.connect(":memory:")
    try:
        copyable = _sync_engine._sanitized(ValueError(handle))  # copied, args made text
        assert type(copyable) is ValueError
        assert copyable.args == (str(ValueError(handle)),)
        read_only = _sync_engine._sanitized(SlottedError(handle))  # can't clear: rebuilt
        assert type(read_only) is SlottedError
        assert read_only.args == (str(SlottedError(handle)),)
        assert isinstance(getattr(read_only, "handle", None), str)
        SlotStickyError.default = handle
        cleared = _sync_engine._sanitized(SlotStickyError("data"))  # copied, slot cleared
        assert type(cleared) is SlotStickyError
        assert (cleared.args, getattr(cleared, "handle", "missing")) == (("data",), None)
        outer = ValueError("outer")
        outer.inner = ValueError(handle)  # type: ignore[attr-defined]
        nested = _sync_engine._sanitized(outer)  # an exception field is sanitized too
        assert nested is outer
        base = _sync_engine._sanitized(NeedsTwoError(handle, 2))  # no constructor fits
        assert type(base) is BaseException
        StickyError.handle = handle
        sticky = _sync_engine._sanitized(StickyError(handle))  # every rebuild holds it
        assert type(sticky) is Exception
        broken = BrokenStrError(handle)
        assert _sync_engine._message(broken) == "BrokenStrError"
        for error in (
            copyable,
            read_only,
            cleared,
            nested,
            base,
            sticky,
            _sync_engine._sanitized(broken),
        ):
            assert driver_objects_in(error) == []
    finally:
        StickyError.handle = SlotStickyError.default = None
        handle.close()


async def test_worker_tracebacks_are_logged_at_debug_level_without_values(
    make_host: HostFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="faststudio.sync_engine")
    engine = wrap_engine(make_host())
    async with engine.connect() as conn:
        with pytest.raises(sa_exc.OperationalError):
            await conn.execute(text("select * from missing_table where x = :x"), {"x": "s3cr3t"})
    logged = [r.getMessage() for r in caplog.records if "failed on the worker" in r.getMessage()]
    assert logged
    assert "OperationalError" in logged[0]
    assert "s3cr3t" not in "".join(logged)  # frames only: no parameters, no message


async def test_driver_methods_stay_on_the_worker(make_host: HostFactory) -> None:
    engine = wrap_engine(make_host())
    async with engine.connect() as conn:

        def read(sync: Any) -> tuple[str, object]:
            method = sync.connection.dbapi_connection.getlimit
            return repr(method), method(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER)

        shown, returned = await conn.run_sync(read)
    assert shown == "<driver method 'getlimit' (FastStudio sync engine wrapper)>"
    assert isinstance(returned, int)


# --------------------------------------------------------------------------- fork (M60)


async def _scalar(engine: AsyncEngine) -> object:
    async with engine.connect() as conn:
        return await conn.scalar(text("select 1"))


def _in_forked_child(work: Callable[[], object], timeout: float = 20.0) -> str:
    """Run `work` in a forked child, on a new thread there; return what it gave, as text.

    The child reports "HANG" if `work` doesn't finish within `timeout`.
    """
    read_end, write_end = os.pipe()
    with warnings.catch_warnings():  # "This process is multi-threaded, use of fork() ..."
        warnings.simplefilter("ignore", DeprecationWarning)
        pid = os.fork()
    if pid == 0:  # pragma: no cover - the child (coverage isn't saved there)
        outcome = "HANG"
        try:
            os.close(read_end)
            box: list[str] = []

            def run() -> None:
                try:
                    box.append(repr(work()))
                except BaseException as exc:
                    box.append(f"error {type(exc).__name__}: {exc}")

            thread = threading.Thread(target=run, daemon=True)
            thread.start()
            thread.join(timeout)
            outcome = box[0] if box else outcome
        finally:
            os.write(write_end, outcome.encode())
            os._exit(0)
    os.close(write_end)
    deadline = time.monotonic() + timeout + 10
    while os.waitpid(pid, os.WNOHANG) == (0, 0):
        if time.monotonic() > deadline:
            os.kill(pid, 9)
            os.waitpid(pid, 0)
            pytest.fail("the forked child never exited")
        time.sleep(0.01)
    with os.fdopen(read_end, "rb") as reader:
        return reader.read().decode()


needs_fork = pytest.mark.skipif(not hasattr(os, "fork"), reason="no fork on this platform")


@needs_fork
def test_a_host_dispose_hook_running_before_the_fork_reset_never_hangs(tmp_path: Path) -> None:
    """A host's own at-fork hook, registered before FastStudio's, runs first in the child.

    Its ``host.dispose(close=False)`` fires FastStudio's listener before the
    fork reset: a cap-state lock held by a parent thread at the fork must not
    be waited on there.
    """
    code = f"""
import asyncio, os, sys, threading, time
from sqlalchemy import create_engine, text
host = create_engine("sqlite:///{tmp_path}/fork.db")
os.register_at_fork(after_in_child=lambda: host.dispose(close=False))  # before FastStudio's
from faststudio import _sync_engine as se
engine = se.wrap_engine(host)
async def one():
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
asyncio.run(one())
state = se._state_for(host)
held, release = threading.Event(), threading.Event()
def holder():
    with state._lock:
        held.set()
        release.wait()
threading.Thread(target=holder, daemon=True).start()
held.wait()
pid = os.fork()
if pid == 0:
    os._exit(0)
release.set()
deadline = time.monotonic() + 10
while time.monotonic() < deadline:
    done, status = os.waitpid(pid, os.WNOHANG)
    if done:
        print("child exited", os.waitstatus_to_exitcode(status))
        sys.exit(0)
    time.sleep(0.01)
os.kill(pid, 9)
os.waitpid(pid, 0)
print("child hung")
"""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=root, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert "child exited 0" in result.stdout, result.stdout


@needs_fork
@pytest.mark.parametrize("static", [False, True], ids=["queue-pool", "static-pool"])
def test_a_forked_child_checks_out_on_its_own_threads(make_host: HostFactory, static: bool) -> None:
    """The parent's idle (or StaticPool shared) workers don't exist in the child."""
    kw: dict[str, Any] = {}
    if static:
        kw = {
            "url": "sqlite://",
            "poolclass": sa_pool.StaticPool,
            "connect_args": {"check_same_thread": False},
        }
    host = make_host(**kw)
    engine = wrap_engine(host)
    assert asyncio.run(_scalar(engine)) == 1
    state = _sync_engine._state_for(host)
    assert len(state._idle) == 1  # the parent's worker waits idle

    def child() -> object:
        host.dispose(close=False)  # SQLAlchemy's fork recipe
        reset = (state.in_use, list(state._idle), state._shared)
        return reset, asyncio.run(_scalar(engine))

    assert _in_forked_child(child) == repr(((0, [], None), 1))
    assert asyncio.run(_scalar(engine)) == 1  # the parent is untouched
    state.stop_idle()


@needs_fork
async def test_checkouts_in_flight_at_a_fork_free_their_slots_in_the_child(
    make_host: HostFactory,
) -> None:
    """With a cap of 1 held by a checkout at the fork, the child still checks out."""
    host = make_host(pool_size=1, max_overflow=0, pool_timeout=2)
    engine = wrap_engine(host)
    async with engine.connect() as conn:
        await conn.execute(text("select 1"))
        raw = await conn.get_raw_connection()
        stale = cast("Any", raw.dbapi_connection)  # the wrapper's connection

        def child() -> object:
            host.dispose(close=False)  # the parent's driver connection stays the parent's
            refused = not stale._worker._put(lambda: None)  # its worker is gone here
            return refused, asyncio.run(_scalar(engine))

        assert _in_forked_child(child) == repr((True, 1))
        assert await conn.scalar(text("select 2")) == 2  # the parent's checkout goes on
    await _settled(host)


async def test_dead_idle_workers_are_never_reused(make_host: HostFactory) -> None:
    host = make_host(pool_size=2, max_overflow=0)
    engine = wrap_engine(host)
    assert await _scalar(engine) == 1
    state = _sync_engine._state_for(host)
    (alive,) = state._idle
    dead = _sync_engine._Worker()  # never started: as a parent's thread in a forked child
    state._idle.append(dead)  # taken first (LIFO)
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1
        assert state._idle == []  # the dead one dropped, the live one leased
    assert state._idle == [alive]
    await _settled(host)


async def test_a_dead_shared_worker_is_replaced(make_host: HostFactory) -> None:
    host = make_host(
        url="sqlite://",
        poolclass=sa_pool.StaticPool,
        connect_args={"check_same_thread": False},
    )
    engine = wrap_engine(host)
    state: Any = _sync_engine._state_for(host)
    dead = _sync_engine._Worker()
    state._shared, state._shared_users = dead, 1  # a checkout's worker that is gone
    async with engine.connect() as conn:
        assert await conn.scalar(text("select 1")) == 1
        assert state._shared is not None
        assert state._shared is not dead
        assert state._shared_users == 1
    assert state._shared is None
    await _settled(host)


def test_the_fork_reset_forgets_the_parents_threads_and_checkouts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What `os.register_at_fork` runs in the child, on states and workers of its own."""
    state: Any = _sync_engine._PoolState(cap=2, wait=1.0, shared_thread=False)
    worker = _sync_engine._Worker()
    loop = asyncio.new_event_loop()
    try:
        state.in_use = 2
        state._waiters.append((loop, loop.create_future()))
        state._handoffs[loop.create_future()] = loop
        state._idle.append(worker)
        state._exiting.append(worker)
        state._shared, state._shared_users = worker, 3
        old_lock, old_state_lock = _sync_engine._LOCK, state._lock
        pool_states: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()
        holder = sa_pool.NullPool(lambda: cast("Any", None))
        pool_states[holder] = state
        monkeypatch.setattr(_sync_engine, "_POOL_STATES", pool_states)
        monkeypatch.setattr(_sync_engine, "_ENGINE_STATES", weakref.WeakKeyDictionary())
        monkeypatch.setattr(_sync_engine, "_WORKERS", weakref.WeakSet([worker]))
        monkeypatch.setattr(_sync_engine, "_LOCK", old_lock)
        _sync_engine._after_fork_in_child()
        assert _sync_engine._LOCK is not old_lock
        assert state._lock is not old_state_lock
        assert state.in_use == 0
        assert not state._waiters
        assert not state._handoffs
        assert (state._idle, state._exiting) == ([], [])
        assert (state._shared, state._shared_users) == (None, 0)
        assert worker._put(lambda: None) is False  # every later call is refused
    finally:
        loop.close()


async def test_an_error_that_cannot_be_sanitized_is_replaced(
    make_host: HostFactory, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The worker survives, and the caller gets a plain error, never the original."""

    def broken(error: BaseException, seen: object = None) -> BaseException:
        msg = "sanitizer bug"
        raise ValueError(msg)

    engine = wrap_engine(make_host())
    async with engine.connect() as conn:
        monkeypatch.setattr(_sync_engine, "_sanitized", broken)
        with (
            caplog.at_level(logging.DEBUG, logger="faststudio.sync_engine"),
            pytest.raises(RuntimeError, match="could not be passed on") as caught,
        ):
            await conn.execute(text("select * from missing_table"))
        monkeypatch.undo()
        _assert_logged_without_the_error(caplog, "ValueError", "sanitizer bug")
        await conn.rollback()
        assert await conn.scalar(text("select 1")) == 1  # the same worker goes on
    assert driver_objects_in(caught.value) == []
