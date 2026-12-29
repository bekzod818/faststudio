"""Item routes on a `Numeric(10, 2)` primary key (#173).

A key the column cannot hold exactly is a 404 before any SQL, like a missing
one: bound with the column's own type it would be rounded onto another row
(PostgreSQL) or fail in the driver (a 500). Runs on SQLite, and on PostgreSQL /
MySQL when their throwaway URLs are set (tests/_databases.py); with
`-p tests._sync_engines` on the sync drivers too.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.filter_models import FilterBase, Lot
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models/lots"

#: Keys `Numeric(10, 2)` cannot hold, or that are no number at all.
BAD_KEYS = ["12.501", "123456789", "1E+999999", "0E+999999", "NaN"]


class LotAdmin(ModelAdmin, model=Lot):
    identity = "lots"
    list_display = ("ref", "title")
    actions = ("delete_selected",)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/keys.db")
    tables = [Base.metadata.tables["admin_users"]]
    async with engine.begin() as conn:
        await conn.run_sync(FilterBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await conn.run_sync(FilterBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password("pw-admin"), is_admin=True)
        )
        session.add_all(
            [Lot(ref=Decimal("12.50"), title="Twelve"), Lot(ref=Decimal("0.00"), title="Zero")]
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(FilterBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await engine.dispose()


@pytest.fixture
async def api(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(LotAdmin)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        await client.get("/admin/api/v1/auth/me")
        response = await client.post(
            "/admin/api/v1/auth/login",
            json={"username": "admin", "password": "pw-admin"},
            headers=_headers(client),
        )
        assert response.status_code == 200
        yield client


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _titles(db: AsyncEngine) -> dict[Decimal, str]:
    async with AsyncSession(db) as session:
        return {lot.ref: lot.title for lot in (await session.scalars(select(Lot))).all()}


def _not_found(response: httpx.Response) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("key", ["12.50", "12.5", "1.25E+1"])
async def test_canonical_and_equal_keys_reach_the_row(api: httpx.AsyncClient, key: str) -> None:
    response = await api.get(f"{API}/items/{key}")
    assert response.status_code == 200, response.text
    assert response.json()["pk"] == "12.50"


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_get_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, key: str
) -> None:
    _not_found(await api.get(f"{API}/items/{key}"))
    _not_found(await api.get(f"{API}/items/{key}/links"))


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_patch_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    response = await api.patch(f"{API}/items/{key}", json={"title": "x"}, headers=_headers(api))
    _not_found(response)
    assert await _titles(db) == {Decimal("12.50"): "Twelve", Decimal("0.00"): "Zero"}


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_delete_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    _not_found(await api.delete(f"{API}/items/{key}", headers=_headers(api)))
    assert len(await _titles(db)) == 2


@pytest.mark.parametrize("key", ["12.501", "123456789", "1E+999999", "0E+999999"])
async def test_actions_with_a_key_the_column_cannot_hold_are_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    response = await api.post(
        f"{API}/actions/delete_selected", json={"pks": [key]}, headers=_headers(api)
    )
    _not_found(response)
    assert len(await _titles(db)) == 2


async def test_patch_and_delete_with_an_equal_key_reach_the_row(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    response = await api.patch(f"{API}/items/12.5", json={"title": "New"}, headers=_headers(api))
    assert response.status_code == 200, response.text
    assert (await _titles(db))[Decimal("12.50")] == "New"
    response = await api.delete(f"{API}/items/0", headers=_headers(api))
    assert response.status_code == 204, response.text
    assert list(await _titles(db)) == [Decimal("12.50")]
