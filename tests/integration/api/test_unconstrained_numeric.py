"""An unconstrained `Numeric()` holds what its database stores (#179).

MySQL creates it as `DECIMAL(10,0)`: a fraction was rounded (`12.5` stored
as `13`) and an eleventh integer digit failed in the database. There, both
are now a 422 `validation_error` (issue type `value_error`) on writes and a
404 for a record key, before any SQL; `/meta` is unchanged. PostgreSQL and
SQLite store such a column unconstrained, and keep accepting both. Runs on
SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set
(tests/_databases.py); with `-p tests._sync_engines` on the sync drivers too.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ForeignKey, Numeric, String, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models"
PASSWORD = "a long test passphrase"
USERS = [Base.metadata.tables["admin_users"]]


class UnBase(DeclarativeBase):
    pass


class Peg(UnBase):
    __tablename__ = "un_pegs"

    ref: Mapped[Decimal] = mapped_column(Numeric(), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Hook(UnBase):
    __tablename__ = "un_hooks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(20))
    free: Mapped[Decimal | None] = mapped_column(Numeric())
    peg_ref: Mapped[Decimal | None] = mapped_column(ForeignKey(Peg.ref))


class PegAdmin(ModelAdmin, model=Peg):
    identity = "pegs"
    actions = ("delete_selected",)


class HookAdmin(ModelAdmin, model=Hook):
    identity = "hooks"
    list_filter = ("peg_ref", "free")


#: The seeded hook, as stored.
STORED = {"title": "one", "free": Decimal(7), "peg_ref": Decimal(13)}
#: Values `DECIMAL(10,0)` cannot hold: a `value_error` on MySQL and MariaDB,
#: like the other fit failures (#176); PostgreSQL and SQLite store them as sent.
UNFIT_ON_MYSQL = ["12.5", "0.001", "10000000000", "-10000000000", "13.4"]


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/unconstrained.db")
    async with engine.begin() as conn:
        await conn.run_sync(UnBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await conn.run_sync(UnBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=USERS)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        for ref in (12, 13, 9999999999):
            session.add(Peg(ref=Decimal(ref), name=f"peg {ref}"))
        await session.flush()
        session.add(Hook(**STORED))  # id 1
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(UnBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await engine.dispose()


def _on_mysql(db: AsyncEngine) -> bool:
    return db.dialect.name in {"mysql", "mariadb"}


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(PegAdmin)
    admin.register(HookAdmin)
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
        await http.get("/admin/api/v1/auth/me")
        response = await http.post(
            "/admin/api/v1/auth/login",
            json={"username": "admin", "password": PASSWORD},
            headers=_headers(http),
        )
        assert response.status_code == 200, response.text
        yield http


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _hooks(db: AsyncEngine) -> dict[int, dict[str, Any]]:
    async with AsyncSession(db) as session:
        hooks = (await session.scalars(select(Hook))).all()
        return {h.id: {"title": h.title, "free": h.free, "peg_ref": h.peg_ref} for h in hooks}


def _refused(response: httpx.Response, field: str, kind: str) -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert [(issue["loc"], issue["type"]) for issue in error["details"]] == [([field], kind)]


@pytest.mark.parametrize("value", UNFIT_ON_MYSQL)
async def test_a_plain_field_holds_what_the_database_stores(
    api: httpx.AsyncClient, db: AsyncEngine, value: str
) -> None:
    created = await api.post(
        f"{API}/hooks/items", json={"title": "new", "free": value}, headers=_headers(api)
    )
    updated = await api.patch(f"{API}/hooks/items/1", json={"free": value}, headers=_headers(api))
    if _on_mysql(db):
        _refused(created, "free", "value_error")
        _refused(updated, "free", "value_error")
        assert await _hooks(db) == {1: STORED}
    else:
        assert created.status_code == 201, created.text
        assert updated.status_code == 200, updated.text
        rows = await _hooks(db)
        assert rows[1]["free"] == Decimal(value)
        assert rows[int(created.json()["pk"])]["free"] == Decimal(value)


@pytest.mark.parametrize("value", ["12.5", "13.4", "10000000000"])
async def test_a_foreign_key_never_lands_on_another_row(
    api: httpx.AsyncClient, db: AsyncEngine, value: str
) -> None:
    """`12.5` must never be rounded onto the `13` peg on MySQL."""
    created = await api.post(
        f"{API}/hooks/items", json={"title": "new", "peg_ref": value}, headers=_headers(api)
    )
    updated = await api.patch(
        f"{API}/hooks/items/1", json={"peg_ref": value}, headers=_headers(api)
    )
    # No such peg on PostgreSQL and SQLite; MySQL could never store the value.
    kind = "value_error" if _on_mysql(db) else "foreign_key"
    _refused(created, "peg_ref", kind)
    _refused(updated, "peg_ref", kind)
    assert await _hooks(db) == {1: STORED}


@pytest.mark.parametrize("value", ["9999999999", "-9999999999", "12.000", "1.3E+1", "0"])
async def test_values_decimal_10_0_holds_are_written_everywhere(
    api: httpx.AsyncClient, db: AsyncEngine, value: str
) -> None:
    response = await api.patch(f"{API}/hooks/items/1", json={"free": value}, headers=_headers(api))
    assert response.status_code == 200, response.text
    assert (await _hooks(db))[1]["free"] == Decimal(value)
    response = await api.patch(
        f"{API}/hooks/items/1", json={"peg_ref": "12.0"}, headers=_headers(api)
    )
    assert response.status_code == 200, response.text
    assert (await _hooks(db))[1]["peg_ref"] == 12


@pytest.mark.parametrize("key", ["12.5", "12.000001", "10000000000", "12.5E+0"])
async def test_a_record_key_the_column_cannot_hold_is_not_found(
    api: httpx.AsyncClient, key: str
) -> None:
    """A plain 404 on every database: no such row, and on MySQL no such value either."""
    response = await api.get(f"{API}/pegs/items/{key}")
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"
    response = await api.get(f"{API}/hooks/fields/peg_ref/choices", params={"value": key})
    assert response.status_code == 404, response.text


@pytest.mark.parametrize("key", ["12", "12.0", "9999999999"])
async def test_keys_decimal_10_0_holds_are_found_everywhere(
    api: httpx.AsyncClient, key: str
) -> None:
    response = await api.get(f"{API}/pegs/items/{key}")
    assert response.status_code == 200, response.text


async def test_meta_publishes_the_declared_precision(api: httpx.AsyncClient) -> None:
    """`/meta` is the same on every database: no precision, no scale (#179 changes neither)."""
    meta = (await api.get("/admin/api/v1/meta")).json()
    hooks = next(m for m in meta["models"] if m["identity"] == "hooks")
    fields = {f["name"]: f for f in hooks["fields"]}
    for name in ("free", "peg_ref"):
        assert [fields[name]["precision"], fields[name]["scale"]] == [None, None]


@pytest.mark.parametrize(
    ("params", "ids"),
    [
        ({"filter[peg_ref]": "13"}, [1]),
        ({"filter[peg_ref]": "12.5"}, []),  # compared exactly, never rounded onto 13
        ({"filter[peg_ref]": "13.0"}, [1]),
        ({"filter[free][gte]": "6.5", "filter[free][lte]": "7.5"}, [1]),
        ({"filter[free][gte]": "7.000001"}, []),
        ({"filter[free][lte]": "99999999999"}, [1]),  # past the column's range: still a bound
    ],
)
async def test_filters_compare_exactly(
    api: httpx.AsyncClient, params: dict[str, str], ids: list[int]
) -> None:
    response = await api.get(f"{API}/hooks/items", params=params)
    assert response.status_code == 200, response.text
    assert [int(row["pk"]) for row in response.json()["items"]] == ids


async def _pegs(db: AsyncEngine) -> list[Decimal]:
    async with AsyncSession(db) as session:
        return sorted((await session.scalars(select(Peg.ref))).all())


@pytest.mark.parametrize("key", ["12.5", "12.000001", "10000000000"])
async def test_an_action_key_the_column_cannot_hold_is_a_missing_record(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    """On MySQL `12.5` is refused before any SQL; elsewhere no such peg exists."""
    response = await api.post(
        f"{API}/pegs/actions/delete_selected", json={"pks": [key]}, headers=_headers(api)
    )
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"
    response = await api.post(
        f"{API}/pegs/actions/delete_selected", json={"pks": ["12", key]}, headers=_headers(api)
    )
    assert response.status_code == 404, response.text  # all or nothing
    assert await _pegs(db) == [12, 13, 9999999999]
    response = await api.post(
        f"{API}/pegs/actions/delete_selected", json={"pks": ["12.0"]}, headers=_headers(api)
    )
    assert response.status_code == 200, response.text
    assert await _pegs(db) == [13, 9999999999]
