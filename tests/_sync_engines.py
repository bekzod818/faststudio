"""pytest plugin: run the whole suite on synchronous engines (ADR-0027 §4, M59, M60).

Enable it with ``pytest -p tests._sync_engines``. Every ``create_async_engine``
for one of the URLs below then returns FastStudio's wrapper
(`faststudio._sync_engine.wrap_engine`) over a sync ``Engine`` built with the
same options, so the existing tests run unchanged on the sync path:

- ``sqlite+aiosqlite`` runs on ``sqlite+pysqlite``;
- ``postgresql+asyncpg`` runs on ``postgresql+psycopg2``, or on psycopg 3
  (``postgresql+psycopg``) when ``FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER=psycopg``;
- ``mysql+aiomysql`` runs on ``mysql+pymysql``.

Other URLs are left alone. So the SQLite job, which sets no server URL, and
the server jobs (``-m postgres`` / ``-m mysql`` with
``FASTSTUDIO_TEST_POSTGRES_URL`` / ``FASTSTUDIO_TEST_MYSQL_URL``, see
tests/_databases.py) use the same plugin.

An in-memory SQLite database gets ``StaticPool`` (as aiosqlite has) and
``check_same_thread=False``. Disposing the returned engine disposes the host
engine too, as a test that disposes its engine expects.

The patch is applied on import, before tests/conftest.py binds
``create_async_engine`` (a ``pytest_configure`` hook would run too late);
the plugin's own unit test undoes it. A full run (no paths given) that
wrapped fewer than `MIN_WRAPPED` engines fails: the mode must not pass
vacuously, say after the tests stop creating engines through
``create_async_engine``. A server job sets ``FASTSTUDIO_TEST_SYNC_EXPECT`` to
its sync driver (``postgresql+psycopg2``, ...): then only engines of that
driver count, so it cannot pass by wrapping SQLite engines alone.
"""

from __future__ import annotations

import collections
import os
from typing import Any

import pytest
import sqlalchemy.ext.asyncio as sa_asyncio
import sqlalchemy.ext.asyncio.engine as sa_asyncio_engine
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio._sync_engine import wrap_engine
from tests._databases import sync_drivername

_real_create_async_engine = sa_asyncio.create_async_engine
#: Engines wrapped so far, per sync driver URL scheme.
_created: collections.Counter[str] = collections.Counter()
#: A full SQLite run wraps about 2000 engines, a ``-m postgres`` or ``-m mysql``
#: run several hundred; far fewer means the patch stopped applying.
MIN_WRAPPED = 100


def create_async_engine(url: str | URL, **kw: Any) -> AsyncEngine:
    """Return a sync engine behind FastStudio's wrapper for the async URLs above."""
    parsed = make_url(url)
    drivername = sync_drivername(parsed.drivername)
    if drivername is None:
        return _real_create_async_engine(url, **kw)
    parsed = parsed.set(drivername=drivername)
    if parsed.get_backend_name() == "sqlite" and parsed.database in {None, "", ":memory:"}:
        kw.setdefault("poolclass", pool.StaticPool)
        kw["connect_args"] = {"check_same_thread": False, **kw.get("connect_args", {})}
    host = create_engine(parsed, **kw)
    wrapper = wrap_engine(host)
    sync = wrapper.sync_engine
    dispose_wrapper = sync.dispose

    def dispose(close: bool = True) -> None:
        dispose_wrapper(close)
        host.dispose(close)

    sync.dispose = dispose  # type: ignore[method-assign]
    _created[drivername] += 1
    return wrapper


sa_asyncio.create_async_engine = create_async_engine
sa_asyncio_engine.create_async_engine = create_async_engine


def pytest_report_header() -> str:
    postgres = sync_drivername("postgresql+asyncpg")
    return (
        "faststudio: sync engines (aiosqlite URLs run on pysqlite, asyncpg on "
        f"{postgres}, aiomysql on pymysql, behind the wrapper)"
    )


def _wrapped() -> int:
    """The engines that count towards `MIN_WRAPPED` (see ``FASTSTUDIO_TEST_SYNC_EXPECT``)."""
    expected = os.environ.get("FASTSTUDIO_TEST_SYNC_EXPECT")
    return _created.total() if not expected else _created[expected]


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    counts = ", ".join(f"{n} {name}" for name, n in sorted(_created.items())) or "none"
    terminalreporter.write_line(f"faststudio: sync engines wrapped: {counts}")
    if _wrapped() < MIN_WRAPPED:
        terminalreporter.write_line(
            f"faststudio: a full run must wrap at least {MIN_WRAPPED}; partial runs are exempt"
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    full_run = session.config.args_source is pytest.Config.ArgsSource.TESTPATHS
    if full_run and session.exitstatus == 0 and _wrapped() < MIN_WRAPPED:
        session.exitstatus = 1
