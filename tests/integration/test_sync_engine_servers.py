"""Sync drivers on server databases behind the wrapper (ADR-0027 §2, §4; M60).

Runs on PostgreSQL with ``psycopg2`` and psycopg 3, and on MySQL with
``pymysql``, when FASTSTUDIO_TEST_POSTGRES_URL / FASTSTUDIO_TEST_MYSQL_URL point
at a throwaway ``*_test`` database (only their host and credentials are used:
each test picks its sync driver itself). The whole suite also reruns on these
drivers in CI (tests/_sync_engines.py).
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url

from faststudio._sync_engine import wrap_engine
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway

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
