"""Timezone-aware datetime columns keep the written instant on every database.

SQLite and MySQL ``DATETIME`` store no offset; FastStudio converts aware input
to UTC before writing, and a naive value read back from such a column is UTC
(docs/configuration.md, docs/api-contract.md). PostgreSQL stores the instant.
The assertions apply that convention and never ``astimezone()`` a naive value,
so they hold in any local time zone (CI runs the suite with ``TZ=UTC``; run it
with ``TZ=Asia/Tashkent`` too).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base, Note

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
TABLES = [Base.metadata.tables[name] for name in ("admin_users", "teams", "notes")]
INSTANT = datetime(2026, 1, 1, 22, 4, 5, tzinfo=UTC)


class NoteAdmin(ModelAdmin, model=Note):
    identity = "notes"


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/aware.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=TABLES)
        await conn.run_sync(Base.metadata.create_all, tables=TABLES)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all, tables=TABLES)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(NoteAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")
        response = await http.post(
            f"{API}/auth/login",
            json={"username": "admin", "password": PASSWORD},
            headers=_headers(http),
        )
        assert response.status_code == 200, response.text
        yield http


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


def _instant(value: datetime) -> datetime:
    """The documented convention: a naive value from an aware column is UTC."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _stored(db: AsyncEngine, pk: str) -> datetime:
    async with AsyncSession(db) as session:
        note = await session.get(Note, int(pk))
        assert note is not None
        assert note.stamped is not None
        return _instant(note.stamped)


async def _read(api: httpx.AsyncClient, pk: str) -> datetime:
    response = await api.get(f"{API}/models/notes/items/{pk}")
    assert response.status_code == 200, response.text
    return _instant(datetime.fromisoformat(response.json()["data"]["stamped"]))


@pytest.mark.parametrize(
    "written",
    ["2026-01-02T03:04:05+05:00", "2026-01-01T18:04:05-04:00", "2026-01-01T22:04:05Z"],
)
async def test_create_keeps_the_instant(
    api: httpx.AsyncClient, db: AsyncEngine, written: str
) -> None:
    body = {"title": "aware", "stamped": written}
    response = await api.post(f"{API}/models/notes/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
    pk = response.json()["pk"]
    assert _instant(datetime.fromisoformat(response.json()["data"]["stamped"])) == INSTANT
    assert await _stored(db, pk) == INSTANT
    assert await _read(api, pk) == INSTANT


async def test_edit_keeps_the_instant(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    body = {"title": "aware", "stamped": "2020-01-01T00:00:00"}
    response = await api.post(f"{API}/models/notes/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
    pk = response.json()["pk"]
    response = await api.patch(
        f"{API}/models/notes/items/{pk}",
        json={"stamped": "2026-01-02T03:04:05+05:00"},
        headers=_headers(api),
    )
    assert response.status_code == 200, response.text
    assert await _stored(db, pk) == INSTANT
    assert await _read(api, pk) == INSTANT


async def test_naive_input_is_utc(api: httpx.AsyncClient, db: AsyncEngine) -> None:
    body = {"title": "naive", "stamped": "2026-01-01T22:04:05"}
    response = await api.post(f"{API}/models/notes/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
    assert await _stored(db, response.json()["pk"]) == INSTANT


@pytest.mark.parametrize("written", ["0001-01-01T00:00:00+05:00", "9999-12-31T23:00:00-05:00"])
async def test_an_instant_outside_the_utc_range_is_a_validation_error(
    api: httpx.AsyncClient, written: str
) -> None:
    body = {"title": "edge", "stamped": written}
    response = await api.post(f"{API}/models/notes/items", json=body, headers=_headers(api))
    assert response.status_code == 422, response.text
    assert [issue["loc"][-1] for issue in response.json()["error"]["details"]] == ["stamped"]
