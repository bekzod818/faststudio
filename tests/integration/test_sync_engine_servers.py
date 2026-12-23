"""Sync drivers on server databases behind the wrapper (ADR-0027 §2, §4; M60).

Runs on PostgreSQL with ``psycopg2`` and psycopg 3, and on MySQL with
``pymysql``, when FASTSTUDIO_TEST_POSTGRES_URL / FASTSTUDIO_TEST_MYSQL_URL point
at a throwaway ``*_test`` database (only their host and credentials are used:
each test picks its sync driver itself). The whole suite also reruns on these
drivers in CI (tests/_sync_engines.py).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextvars import ContextVar
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy import exc as sa_exc
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from faststudio._sync_engine import wrap_engine
from faststudio.api._db_errors import is_lock_conflict
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests._leaks import driver_objects_in

#: The default isolation level of each server.
DEFAULT_LEVEL = {"postgresql": "READ COMMITTED", "mysql": "REPEATABLE READ"}


def _host(driver: str) -> Iterator[Engine]:
    backend = "mysql" if driver == "pymysql" else "postgresql"
    url = make_url(throwaway(MYSQL_URL if backend == "mysql" else POSTGRES_URL))
    engine = create_engine(url.set(drivername=f"{backend}+{driver}"), pool_size=1, max_overflow=0)
    yield engine
    wrap_engine(engine).sync_engine.dispose()  # stops the wrapper's idle workers
    engine.dispose()


@pytest.fixture(
    params=[postgres_param("psycopg2"), postgres_param("psycopg"), mysql_param("pymysql")]
)
def host(request: pytest.FixtureRequest) -> Iterator[Engine]:
    yield from _host(request.param)


@pytest.fixture(params=[postgres_param("psycopg2"), postgres_param("psycopg")])
def postgres_host(request: pytest.FixtureRequest) -> Iterator[Engine]:
    yield from _host(request.param)


def _autocommit(sync: Any) -> bool:
    """The driver connection's own autocommit flag."""
    dbapi: Any = sync.connection.dbapi_connection
    return bool(dbapi.get_autocommit() if sync.dialect.driver == "pymysql" else dbapi.autocommit)


async def test_get_isolation_level_works_on_every_driver(host: Engine) -> None:
    """psycopg 3's dialect reads ``connection.info`` here (through the read-only proxy)."""
    engine = wrap_engine(host)
    expected = DEFAULT_LEVEL[host.dialect.name]
    async with engine.connect() as conn:
        assert await conn.get_isolation_level() == expected
        assert await conn.scalar(text("select 1")) == 1  # inside a transaction now
        assert await conn.get_isolation_level() == expected
        await conn.commit()
    assert host.pool.checkedout() == 0  # type: ignore[attr-defined]


async def test_connection_info_is_read_only_data(postgres_host: Engine) -> None:
    engine = wrap_engine(postgres_host)
    async with engine.connect() as conn:

        def read(sync: Any) -> list[object]:
            info = sync.connection.dbapi_connection.info
            idle = info.transaction_status
            sync.exec_driver_sql("select 1")
            in_transaction = info.transaction_status
            with pytest.raises(AttributeError, match="not exposed"):
                _ = info.backend_pid
            with pytest.raises(AttributeError, match="read-only"):
                info.transaction_status = 0
            return [idle, in_transaction]

        idle, in_transaction = await conn.run_sync(read)
    # Data only (psycopg's TransactionStatus is an IntEnum): idle, then in a transaction.
    assert isinstance(idle, int)
    assert isinstance(in_transaction, int)
    assert idle != in_transaction


async def test_autocommit_never_leaks_into_the_host_pool(host: Engine) -> None:
    autocommit = wrap_engine(host.execution_options(isolation_level="AUTOCOMMIT"))
    async with autocommit.connect() as conn:
        assert await conn.run_sync(_autocommit)
    with host.connect() as host_conn:  # the one pooled connection, given back
        assert not _autocommit(host_conn)
        assert host_conn.get_isolation_level() == DEFAULT_LEVEL[host.dialect.name]
    autocommit.sync_engine.dispose()


# --------------------------------------------------------------------------- driver errors (M60)

#: A table the error tests create and drop.
PROBE = "fs_sync_error_probe"
#: Fails on its third row: a server-side cursor fails in a fetch, not in execute.
FAILS_ON_THIRD_ROW = "select 1 / (x - 2) from generate_series(0, 3) as x"


@pytest.fixture
def seen_by_listeners(host: Engine) -> Iterator[list[list[str]]]:
    """Driver objects a host ``handle_error`` listener could reach, per error."""
    seen: list[list[str]] = []

    def record(context: Any) -> None:
        seen.append(driver_objects_in(context.original_exception))

    event.listen(host, "handle_error", record)
    yield seen
    event.remove(host, "handle_error", record)


def _assert_no_driver_objects(error: sa_exc.DBAPIError) -> None:
    assert driver_objects_in(error) == []
    assert getattr(error.orig, "cursor", None) is None  # psycopg2's Error.cursor


async def test_driver_errors_keep_their_class_and_codes_but_no_driver_objects(
    host: Engine, seen_by_listeners: list[list[str]]
) -> None:
    engine = wrap_engine(host)
    async with engine.begin() as conn:
        await conn.execute(text(f"drop table if exists {PROBE}"))
        await conn.execute(text(f"create table {PROBE} (id integer primary key)"))
        await conn.execute(text(f"insert into {PROBE} values (1)"))
    try:
        async with engine.connect() as conn:
            with pytest.raises(sa_exc.IntegrityError) as caught:  # SQLAlchemy's mapping holds
                await conn.execute(text(f"insert into {PROBE} values (1)"))
        orig: Any = caught.value.orig
        assert type(orig).__module__.split(".")[0] == host.dialect.driver  # the driver's class
        if host.dialect.name == "postgresql":
            assert (getattr(orig, "pgcode", None) or orig.sqlstate) == "23505"
        else:
            assert orig.args[0] == 1062
        _assert_no_driver_objects(caught.value)
        assert seen_by_listeners == [[]]
    finally:
        async with engine.begin() as conn:
            await conn.execute(text(f"drop table {PROBE}"))


async def test_lock_conflicts_keep_their_codes(host: Engine) -> None:
    """FastStudio's driver-neutral codes (``_db_errors``) read sanitized errors as before."""
    engine = wrap_engine(host)
    holder = create_engine(host.url)
    async with engine.begin() as conn:
        await conn.execute(text(f"drop table if exists {PROBE}"))
        await conn.execute(text(f"create table {PROBE} (id integer primary key)"))
        await conn.execute(text(f"insert into {PROBE} values (1)"))
    try:
        with holder.begin() as locking:
            locking.execute(text(f"select id from {PROBE} where id = 1 for update"))
            async with engine.connect() as conn:
                if host.dialect.name == "postgresql":
                    await conn.execute(text("set lock_timeout = '100ms'"))
                else:
                    await conn.execute(text("set innodb_lock_wait_timeout = 1"))
                with pytest.raises(sa_exc.DBAPIError) as caught:
                    await conn.execute(text(f"select id from {PROBE} where id = 1 for update"))
                await conn.rollback()
        orig: Any = caught.value.orig
        assert is_lock_conflict(caught.value)  # read from the sanitized error
        if host.dialect.name == "mysql":
            # The errno and SQLSTATE survive as the driver set them (pymysql reports a
            # lock-wait timeout as 1205 with the generic SQLSTATE HY000).
            assert (orig.args[0], orig.sqlstate) == (1205, "HY000")
        _assert_no_driver_objects(caught.value)
    finally:
        holder.dispose()
        async with engine.begin() as conn:
            await conn.execute(text(f"drop table {PROBE}"))


@pytest.mark.parametrize("stream", [False, True])
async def test_postgres_errors_from_execute_and_server_side_fetches_hold_no_cursor(
    postgres_host: Engine, stream: bool
) -> None:
    """A ``psycopg2`` error's ``cursor`` is the raw cursor; it never reaches the caller."""
    engine = wrap_engine(postgres_host)
    seen: list[list[str]] = []

    @event.listens_for(postgres_host, "handle_error")
    def record(context: Any) -> None:
        seen.append(driver_objects_in(context.original_exception))

    async def run() -> None:
        async with engine.connect() as conn:
            if stream:  # a named cursor: the error comes from a fetch
                result = await conn.stream(text(FAILS_ON_THIRD_ROW))
                await result.all()
            else:
                await conn.execute(text(FAILS_ON_THIRD_ROW))

    try:
        with pytest.raises(sa_exc.DataError) as caught:
            await run()
        orig: Any = caught.value.orig
        assert (getattr(orig, "pgcode", None) or orig.sqlstate) == "22012"  # division_by_zero
        assert "division by zero" in str(orig)
        _assert_no_driver_objects(caught.value)
        assert seen == [[]]
    finally:
        event.remove(postgres_host, "handle_error", record)


# --------------------------------------------- per-request database state (docs/sync-engines.md)

#: The request's tenant, as a host middleware would set it.
tenant: ContextVar[int | None] = ContextVar("tenant", default=None)
_TENANT_SETTING = text("select current_setting('app.tenant_id', true)")


# The two listeners exactly as docs/sync-engines.md shows them.
def _begin_listener(conn: Any) -> None:
    tenant_id = tenant.get(None)
    # true: transaction-local, so the setting ends with the transaction.
    conn.exec_driver_sql(
        "SELECT set_config('app.tenant_id', %s, true)",
        ("" if tenant_id is None else str(tenant_id),),
    )


def _checkout_listener(dbapi_connection: Any, _record: Any, _proxy: Any) -> None:
    tenant_id = tenant.get(None)
    dbapi_connection.rollback()  # start clean: never commit anything left open
    with dbapi_connection.cursor() as cursor:
        if tenant_id is None:  # outside a request (CLI, startup): clear, never inherit
            cursor.execute("RESET app.tenant_id")
        else:
            cursor.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    dbapi_connection.commit()  # keep the setting even if the request rolls back


_LISTENERS: dict[str, Callable[..., None]] = {
    "begin": _begin_listener,
    "checkout": _checkout_listener,
}


async def _request(engine: AsyncEngine, value: int | None, *, rollback_first: bool) -> list[str]:
    """One request for tenant ``value``: what each of its transactions sees.

    With ``rollback_first``, its first transaction rolls back and a second
    one runs on the same connection.
    """
    token = tenant.set(value)
    try:
        async with engine.connect() as conn:
            seen = [await conn.scalar(_TENANT_SETTING)]
            if rollback_first:
                await conn.rollback()
                seen.append(await conn.scalar(_TENANT_SETTING))
            await conn.commit()
    finally:
        tenant.reset(token)
    return ["" if setting is None else setting for setting in seen]


@pytest.mark.parametrize("event_name", ["begin", "checkout"])
async def test_the_documented_tenant_listeners_never_show_another_requests_tenant(
    postgres_host: Engine, event_name: str
) -> None:
    """docs/sync-engines.md and docs/configuration.md ("Per-request database state").

    The host pool holds one connection, so every request reuses it.
    """
    event.listen(postgres_host, event_name, _LISTENERS[event_name])
    engine = wrap_engine(postgres_host)
    assert await _request(engine, 1, rollback_first=False) == ["1"]
    assert await _request(engine, None, rollback_first=False) == [""]
    assert await _request(engine, 2, rollback_first=False) == ["2"]
    # A rolled-back first transaction must not bring back request 2's tenant.
    assert await _request(engine, 3, rollback_first=True) == ["3", "3"]
    assert await _request(engine, None, rollback_first=True) == ["", ""]
    # Through an admin-style session too: savepoints, run_sync, a rollback.
    token = tenant.set(4)
    try:
        async with AsyncSession(engine) as session:
            assert await session.scalar(_TENANT_SETTING) == "4"
            savepoint = await session.begin_nested()
            await savepoint.rollback()
            assert await session.scalar(_TENANT_SETTING) == "4"
            assert await session.run_sync(lambda sync: sync.scalar(_TENANT_SETTING)) == "4"
            await session.rollback()
            assert await session.scalar(_TENANT_SETTING) == "4"
            assert await session.run_sync(lambda sync: sync.scalar(_TENANT_SETTING)) == "4"
    finally:
        tenant.reset(token)


async def test_the_begin_listener_leaves_nothing_on_the_connection(postgres_host: Engine) -> None:
    event.listen(postgres_host, "begin", _begin_listener)
    assert await _request(wrap_engine(postgres_host), 2, rollback_first=False) == ["2"]
    event.remove(postgres_host, "begin", _begin_listener)
    with postgres_host.connect() as conn:  # the one pooled connection, given back
        assert conn.scalar(_TENANT_SETTING) in {None, ""}  # nothing left from tenant 2
