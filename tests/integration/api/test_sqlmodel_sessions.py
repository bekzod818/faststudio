"""SQLModel session classes given to `Admin(session_maker=...)` (M61, docs/sqlmodel.md).

SQLModel deprecates ``execute()`` in favour of ``exec()``:

- ``sqlmodel.ext.asyncio.session.AsyncSession.execute`` warns at runtime
  (``DeprecationWarning``) on every call, and FastStudio's own queries call
  it. A host ``async_sessionmaker`` is used as it is (ADR-0027, plan v0.7 §9
  item 4), so FastStudio logs one warning when the admin is built and
  recommends ``engine=``.
- ``sqlmodel.Session.execute`` is deprecated for type checkers only
  (``category=None``): a sync ``sessionmaker(class_=sqlmodel.Session)``
  (wrapped per ADR-0027) runs without a warning, and keeps its class.

SQLModel classes are recognised by module and name, without importing SQLModel.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

sqlmodel = pytest.importorskip("sqlmodel")

from fastapi import FastAPI  # noqa: E402
from sqlalchemy import Engine, create_engine  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker  # noqa: E402
from sqlmodel.ext.asyncio.session import AsyncSession as SQLModelAsyncSession  # noqa: E402

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password  # noqa: E402
from faststudio._sync_engine import wrap_engine  # noqa: E402
from tests.factories.models import AdminUser, Base  # noqa: E402
from tests.factories.sqlmodel_models import TABLES, SmTeam  # noqa: E402

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
ADMIN_TABLES = [Base.metadata.tables["admin_users"]]
WARNING = "SQLModel's AsyncSession"


class TeamAdmin(ModelAdmin, model=SmTeam):
    identity = "teams"
    search_fields = ("name",)


class HostAsyncSession(SQLModelAsyncSession):
    """A host's own subclass of SQLModel's AsyncSession."""


class AsyncSessionLookalike(AsyncSession):
    """Named like SQLModel's class, but from another module: not SQLModel's."""


AsyncSessionLookalike.__name__ = AsyncSessionLookalike.__qualname__ = "AsyncSession"


def _create(connection: Any) -> None:
    for table in (*ADMIN_TABLES, *TABLES):
        table.create(connection)


def _seed(session: Session) -> None:
    session.add(AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True))
    session.add(SmTeam(id=1, name="Core", headquarters="Tashkent"))
    session.commit()


@pytest.fixture
async def aio(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/aio.db")
    async with engine.begin() as conn:
        await conn.run_sync(_create)
    async with AsyncSession(engine) as session:
        await session.run_sync(_seed)
    yield engine
    await engine.dispose()


@pytest.fixture
def sync(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(f"sqlite:///{tmp_path}/sync.db")
    with engine.begin() as conn:
        _create(conn)
    with Session(engine) as session:
        _seed(session)
    yield engine
    wrap_engine(engine).sync_engine.dispose()  # stops the wrapper's idle workers
    engine.dispose()


def _admin(app: FastAPI, secret_key: str, maker: Any) -> Admin:
    admin = Admin(
        app,
        session_maker=maker,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
    )
    admin.register(TeamAdmin)
    return admin


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _round_trip(app: FastAPI) -> None:
    """Sign in, list, search, create, edit and delete."""
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")
        login = {"username": "admin", "password": PASSWORD}
        response = await http.post(f"{API}/auth/login", json=login, headers=_headers(http))
        assert response.status_code == 200, response.text
        listed = await http.get(f"{API}/models/teams/items", params={"q": "cor"})
        assert [row["data"]["name"] for row in listed.json()["items"]] == ["Core"]
        body = {"name": "Ops", "headquarters": "Samarkand"}
        created = await http.post(f"{API}/models/teams/items", json=body, headers=_headers(http))
        assert created.status_code == 201, created.text
        url = f"{API}/models/teams/items/{created.json()['pk']}"
        edited = await http.patch(url, json={"name": "Ops 2"}, headers=_headers(http))
        assert edited.status_code == 200, edited.text
        assert (await http.delete(url, headers=_headers(http))).status_code == 204


def _startup_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if WARNING in r.getMessage()]


# --------------------------------------------------------------------------- async makers


@pytest.mark.parametrize("session_class", [SQLModelAsyncSession, HostAsyncSession])
async def test_an_async_sqlmodel_session_is_used_as_it_is_with_one_warning(
    app: FastAPI,
    secret_key: str,
    aio: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
    session_class: type[AsyncSession],
) -> None:
    maker = async_sessionmaker(aio, class_=session_class, expire_on_commit=False)
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        admin = _admin(app, secret_key, maker)
    assert admin._session_maker is maker  # the host's maker, used as it is
    [message] = _startup_warnings(caplog)
    assert "execute()" in message
    assert "engine=" in message
    # What the warning is about: every core query goes through the deprecated execute().
    with pytest.warns(DeprecationWarning, match=r"session\.exec\(\)"):
        await _round_trip(app)


@pytest.mark.parametrize("session_class", [AsyncSession, AsyncSessionLookalike])
async def test_other_async_sessions_log_nothing(
    app: FastAPI,
    secret_key: str,
    aio: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
    session_class: type[AsyncSession],
) -> None:
    maker = async_sessionmaker(aio, class_=session_class, expire_on_commit=False)
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        _admin(app, secret_key, maker)
    assert _startup_warnings(caplog) == []
    await _round_trip(app)


async def test_engine_is_the_recommended_setup(
    app: FastAPI, secret_key: str, aio: AsyncEngine, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        admin = Admin(
            app, engine=aio, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key
        )
        admin.register(TeamAdmin)
    assert _startup_warnings(caplog) == []
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await _round_trip(app)
    assert [w for w in caught if issubclass(w.category, DeprecationWarning)] == []


# --------------------------------------------------------------------------- sync makers


async def test_a_sync_sqlmodel_session_runs_without_warnings(
    app: FastAPI, secret_key: str, sync: Engine, caplog: pytest.LogCaptureFixture
) -> None:
    maker = sessionmaker(sync, class_=sqlmodel.Session)
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        admin = _admin(app, secret_key, maker)
    assert _startup_warnings(caplog) == []
    # Wrapped per ADR-0027: FastStudio's AsyncSession over the host's own sync class.
    assert admin._session_maker.class_ is AsyncSession
    assert admin._session_maker.kw["sync_session_class"] is maker.class_
    assert issubclass(maker.class_, sqlmodel.Session)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        await _round_trip(app)
    assert [w for w in caught if issubclass(w.category, DeprecationWarning)] == []
