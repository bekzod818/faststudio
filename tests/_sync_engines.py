"""pytest plugin: run the whole suite on synchronous SQLite engines (ADR-0027 §4, M59).

Enable it with ``pytest -p tests._sync_engines``. Every
``create_async_engine("sqlite+aiosqlite://...")`` then returns FastStudio's
wrapper (`faststudio._sync_engine.wrap_engine`) over a sync ``sqlite+pysqlite``
``Engine`` built with the same options, so the existing tests run unchanged on
the sync path. Other URLs (PostgreSQL, MySQL) are left alone.

An in-memory database gets ``StaticPool`` (as aiosqlite has) and
``check_same_thread=False``. Disposing the returned engine disposes the host
engine too, as a test that disposes its engine expects.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy.ext.asyncio as sa_asyncio
import sqlalchemy.ext.asyncio.engine as sa_asyncio_engine
from sqlalchemy import create_engine, pool
from sqlalchemy.engine import URL, make_url
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio._sync_engine import wrap_engine

_real_create_async_engine = sa_asyncio.create_async_engine
_created = [0]


def create_async_engine(url: str | URL, **kw: Any) -> AsyncEngine:
    """Return a sync pysqlite engine behind FastStudio's wrapper for aiosqlite URLs."""
    parsed = make_url(url)
    if parsed.drivername != "sqlite+aiosqlite":
        return _real_create_async_engine(url, **kw)
    parsed = parsed.set(drivername="sqlite+pysqlite")
    if parsed.database in {None, "", ":memory:"}:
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
    _created[0] += 1
    return wrapper


sa_asyncio.create_async_engine = create_async_engine
sa_asyncio_engine.create_async_engine = create_async_engine


def pytest_report_header() -> str:
    return "faststudio: sync engines (aiosqlite URLs run on pysqlite behind the wrapper)"


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter) -> None:
    terminalreporter.write_line(f"faststudio: {_created[0]} sync SQLite engine(s) wrapped")
