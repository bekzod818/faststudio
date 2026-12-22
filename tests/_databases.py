"""Server databases for the integration tests (PostgreSQL and MySQL; not a test module).

Tests run on SQLite always, and on a server when its URL points at a
throwaway database whose name ends in ``_test`` (tables there are dropped):

- ``FASTSTUDIO_TEST_POSTGRES_URL``, e.g. ``postgresql+asyncpg://u:p@localhost/faststudio_test``
- ``FASTSTUDIO_TEST_MYSQL_URL``, e.g. ``mysql+aiomysql://u:p@localhost/faststudio_test``
  (MySQL 8.4; the driver is ``aiomysql[rsa]``, see CONTRIBUTING.md)

- ``FASTSTUDIO_TEST_REDIS_URL``, e.g. ``redis://localhost:6379/15``: a
  throwaway database number other than 0 (it is flushed).

The CI jobs select them with ``-m postgres`` / ``-m mysql`` / ``-m redis`` and
fail on skips.

Sync engines (ADR-0027) run on the same servers through the sync driver
`sync_drivername` maps each async one to: ``psycopg2`` for PostgreSQL (psycopg 3
with ``FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER=psycopg``) and ``pymysql`` for MySQL.
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from sqlalchemy.engine import URL, make_url

POSTGRES_URL = os.environ.get("FASTSTUDIO_TEST_POSTGRES_URL", "")
MYSQL_URL = os.environ.get("FASTSTUDIO_TEST_MYSQL_URL", "")
REDIS_URL = os.environ.get("FASTSTUDIO_TEST_REDIS_URL", "")

#: Marks for tests that need Redis or Valkey.
redis_marks = [
    pytest.mark.redis,
    pytest.mark.skipif(not REDIS_URL, reason="set FASTSTUDIO_TEST_REDIS_URL"),
]


def postgres_param(value: str) -> Any:
    """A fixture parameter that needs PostgreSQL."""
    return pytest.param(
        value,
        marks=[
            pytest.mark.postgres,
            pytest.mark.skipif(not POSTGRES_URL, reason="set FASTSTUDIO_TEST_POSTGRES_URL"),
        ],
    )


def mysql_param(value: str) -> Any:
    """A fixture parameter that needs MySQL."""
    return pytest.param(
        value,
        marks=[
            pytest.mark.mysql,
            pytest.mark.skipif(not MYSQL_URL, reason="set FASTSTUDIO_TEST_MYSQL_URL"),
        ],
    )


#: ``FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER`` values: the sync PostgreSQL drivers tested.
POSTGRES_DRIVERS = frozenset({"psycopg2", "psycopg"})


def sync_drivername(drivername: str) -> str | None:
    """Return the sync driver URL scheme for an async one, or None if there is none."""
    if drivername == "sqlite+aiosqlite":
        return "sqlite+pysqlite"
    if drivername == "postgresql+asyncpg":
        driver = os.environ.get("FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER", "psycopg2")
        if driver not in POSTGRES_DRIVERS:
            msg = f"FASTSTUDIO_TEST_SYNC_POSTGRES_DRIVER must be one of {sorted(POSTGRES_DRIVERS)}"
            raise ValueError(msg)
        return f"postgresql+{driver}"
    if drivername == "mysql+aiomysql":
        return "mysql+pymysql"
    return None


def sync_url(url: str) -> URL:
    """Return `url` with its async driver swapped for the sync one (see `sync_drivername`)."""
    parsed = make_url(url)
    drivername = sync_drivername(parsed.drivername)
    assert drivername is not None, f"no sync driver for {parsed.drivername}"
    return parsed.set(drivername=drivername)


def throwaway(url: str) -> str:
    """Return `url` if its database is a ``*_test`` one, else fail the test."""
    name = make_url(url).database or ""
    if not name.endswith("_test"):
        pytest.fail(f"Refusing to drop tables in {name!r}: use a database named *_test.")
    return url
