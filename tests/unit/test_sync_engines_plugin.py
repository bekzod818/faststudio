"""The sync-engine test mode (`pytest -p tests._sync_engines`) cannot pass vacuously."""

from __future__ import annotations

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
    monkeypatch.setattr(plugin, "_created", [plugin.MIN_WRAPPED - short])
    session = _session(source)
    plugin.pytest_sessionfinish(session, 0)
    assert session.exitstatus == status


def test_a_failing_run_keeps_its_status(
    plugin: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(plugin, "_created", [0])
    session = _session(TESTPATHS, status=2)
    plugin.pytest_sessionfinish(session, 2)
    assert session.exitstatus == 2
