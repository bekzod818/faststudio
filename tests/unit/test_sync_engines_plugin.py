"""The sync-engine test mode (`pytest -p tests._sync_engines`) cannot pass vacuously."""

from __future__ import annotations

import collections
import importlib
from types import ModuleType, SimpleNamespace

import pytest
import sqlalchemy.ext.asyncio as sa_asyncio
import sqlalchemy.ext.asyncio.engine as sa_asyncio_engine

TESTPATHS = pytest.Config.ArgsSource.TESTPATHS
ARGS = pytest.Config.ArgsSource.ARGS


@pytest.fixture
def plugin(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """The plugin module; its import-time patch is undone after the test."""
    for module in (sa_asyncio, sa_asyncio_engine):
        monkeypatch.setattr(module, "create_async_engine", module.create_async_engine)
    return importlib.import_module("tests._sync_engines")


def _session(source: pytest.Config.ArgsSource, status: int = 0) -> SimpleNamespace:
    return SimpleNamespace(config=SimpleNamespace(args_source=source), exitstatus=status)


@pytest.mark.parametrize(
    ("source", "short", "status"),
    [
        (TESTPATHS, 1, 1),  # a full run that barely used the plugin fails
        (TESTPATHS, 0, 0),
        (ARGS, 100, 0),  # explicit paths: a partial run, no floor
    ],
)
def test_a_full_run_must_wrap_enough_engines(
    plugin: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    source: pytest.Config.ArgsSource,
    short: int,
    status: int,
) -> None:
    monkeypatch.setattr(plugin, "_created", collections.Counter(sqlite=plugin.MIN_WRAPPED - short))
    session = _session(source)
    plugin.pytest_sessionfinish(session, 0)
    assert session.exitstatus == status


def test_a_failing_run_keeps_its_status(
    plugin: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "_created", collections.Counter())
    session = _session(TESTPATHS, status=2)
    plugin.pytest_sessionfinish(session, 2)
    assert session.exitstatus == 2


@pytest.mark.parametrize(
    ("async_driver", "postgres_driver", "expected"),
    [
        ("sqlite+aiosqlite", None, "sqlite+pysqlite"),
        ("postgresql+asyncpg", None, "postgresql+psycopg2"),
        ("postgresql+asyncpg", "psycopg2", "postgresql+psycopg2"),
        ("postgresql+asyncpg", "psycopg", "postgresql+psycopg"),
        ("mysql+aiomysql", None, "mysql+pymysql"),
        ("mysql+asyncmy", None, None),  # left alone
    ],
)
def test_async_urls_map_to_the_tested_sync_drivers(
    plugin: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
    async_driver: str,
    postgres_driver: str | None,
    expected: str | None,
) -> None:
    if postgres_driver is None:
        monkeypatch.delenv("FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER", raising=False)
    else:
        monkeypatch.setenv("FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER", postgres_driver)
    assert plugin.sync_drivername(async_driver) == expected


def test_an_unknown_postgres_driver_is_refused(
    plugin: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER", "pg8000")
    with pytest.raises(ValueError, match="FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER"):
        plugin.sync_drivername("postgresql+asyncpg")


@pytest.mark.parametrize(("server", "status"), [(0, 1), (100, 0)])
def test_a_server_run_counts_only_the_expected_driver(
    plugin: ModuleType, monkeypatch: pytest.MonkeyPatch, server: int, status: int
) -> None:
    """A server job must not pass by wrapping SQLite engines only."""
    monkeypatch.setenv("FASTSTUDIO_TEST_SYNC_EXPECT", "mysql+pymysql")
    counts = collections.Counter({"sqlite+pysqlite": 500, "mysql+pymysql": server})
    monkeypatch.setattr(plugin, "_created", counts)
    session = _session(TESTPATHS)
    plugin.pytest_sessionfinish(session, 0)
    assert session.exitstatus == status
