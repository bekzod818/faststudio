"""Create and update bodies refuse decimals their `Numeric` column cannot hold (#176).

A value the column would round (PostgreSQL and MySQL treat a missing scale as
0) could land on another value or, for a foreign key, another row; a zero
with a huge exponent fails in the driver (a 500). Both are a 422
`validation_error` before any SQL. Runs on SQLite, and on PostgreSQL / MySQL
when their throwaway URLs are set (tests/_databases.py); with
`-p tests._sync_engines` on the sync drivers too.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ForeignKey, Numeric, String, func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models/entries/items"
PASSWORD = "a long test passphrase"


class WriteBase(DeclarativeBase):
    pass


class Shelf(WriteBase):
    __tablename__ = "decimal_write_shelves"

    ref: Mapped[Decimal] = mapped_column(Numeric(5), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Entry(WriteBase):
    __tablename__ = "decimal_write_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(20))
    scaled: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    whole: Mapped[Decimal | None] = mapped_column(Numeric(5))
    free: Mapped[Decimal | None] = mapped_column(Numeric())
    shelf_ref: Mapped[Decimal | None] = mapped_column(ForeignKey(Shelf.ref))


class EntryAdmin(ModelAdmin, model=Entry):
    identity = "entries"


FIELDS = ["scaled", "whole", "free", "shelf_ref"]
#: Values every column above holds exactly, each with equal forms. An
#: unconstrained `Numeric` is `DECIMAL(10, 0)` on MySQL, so it gets whole numbers.
VALID: dict[str, list[str]] = {
    "scaled": ["12.5", "1.25E+1", "12.50", "0", "-0.000"],
    "whole": ["125", "1.25E+2", "125.000", "0", "-0.000"],
    "free": ["125", "1.25E+2", "125.0", "0", "-0.000"],
    "shelf_ref": ["125", "1.25E+2", "125.00", "0", "-0.000"],
}
#: Values Pydantic accepted before #176 that the column cannot hold exactly.
UNFIT = [
    ("whole", "12.501"),
    ("shelf_ref", "12.501"),  # PostgreSQL rounded it onto shelf 13
    ("free", "1E+999999"),
    ("free", "1" * 1001),
    *[(field, value) for field in FIELDS for value in ("0E+999999", "0E-999999")],
]
#: On MySQL an unconstrained `Numeric` is checked as the `DECIMAL(10, 0)` it
#: is (#179), so Pydantic's digit check refuses these first, as for `scaled`.
UNFIT_ON_MYSQL = {
    ("free", "1E+999999"): "decimal_max_digits",
    ("free", "1" * 1001): "decimal_max_digits",
}
#: Values Pydantic refused before #176, with its issue type (unchanged).
PYDANTIC = [
    ("scaled", "12.501", "decimal_max_places"),
    ("scaled", "123456789", "decimal_whole_digits"),
    ("scaled", "1E+999999", "decimal_max_digits"),
    ("whole", "123456", "decimal_max_digits"),
    ("shelf_ref", "1E+999999", "decimal_max_digits"),
]
#: The seeded entry, as stored.
STORED = {
    "title": "one",
    "scaled": Decimal("1.50"),
    "whole": Decimal(13),
    "free": Decimal(7),
    "shelf_ref": Decimal(13),
}
USERS = [Base.metadata.tables["admin_users"]]


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/writes.db")
    async with engine.begin() as conn:
        await conn.run_sync(WriteBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await conn.run_sync(WriteBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=USERS)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        for ref in (0, 13, 125):
            session.add(Shelf(ref=Decimal(ref), name=f"shelf {ref}"))
        await session.flush()
        session.add(Entry(**STORED))  # id 1, from the sequence on PostgreSQL
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(WriteBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(EntryAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await _login(http)
        yield http


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _login(client: httpx.AsyncClient) -> None:
    await client.get("/admin/api/v1/auth/me")
    response = await client.post(
        "/admin/api/v1/auth/login",
        json={"username": "admin", "password": PASSWORD},
        headers=_headers(client),
    )
    assert response.status_code == 200, response.text


async def _rows(db: AsyncEngine) -> dict[int, dict[str, Any]]:
    async with AsyncSession(db) as session:
        entries = (await session.scalars(select(Entry))).all()
        return {
            e.id: {"title": e.title, **{field: getattr(e, field) for field in FIELDS}}
            for e in entries
        }


async def _create(api: httpx.AsyncClient, field: str, value: str) -> httpx.Response:
    return await api.post(API, json={"title": "new", field: value}, headers=_headers(api))


async def _update(api: httpx.AsyncClient, field: str, value: str) -> httpx.Response:
    return await api.patch(f"{API}/1", json={field: value}, headers=_headers(api))


def _refused(response: httpx.Response, field: str, kind: str) -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert [(issue["loc"], issue["type"]) for issue in error["details"]] == [([field], kind)]
    assert "999999" not in response.text  # submitted values are not echoed


@pytest.mark.parametrize("field", FIELDS)
async def test_values_the_column_holds_are_created_and_updated(
    api: httpx.AsyncClient, db: AsyncEngine, field: str
) -> None:
    for value in VALID[field]:
        response = await _create(api, field, value)
        assert response.status_code == 201, (value, response.text)
        stored = (await _rows(db))[int(response.json()["pk"])]
        assert stored[field] == Decimal(value), value
        response = await _update(api, field, value)
        assert response.status_code == 200, (value, response.text)
        assert (await _rows(db))[1][field] == Decimal(value), value


@pytest.mark.parametrize(("field", "value"), UNFIT)
async def test_values_the_column_cannot_hold_are_refused(
    api: httpx.AsyncClient, db: AsyncEngine, field: str, value: str
) -> None:
    kind = "value_error"
    if db.dialect.name == "mysql":
        kind = UNFIT_ON_MYSQL.get((field, value), kind)
    _refused(await _create(api, field, value), field, kind)
    _refused(await _update(api, field, value), field, kind)
    assert await _rows(db) == {1: STORED}


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_the_refusal_message_is_translated(
    app: FastAPI, db: AsyncEngine, secret_key: str
) -> None:
    admin = Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        locales=("en", "ru"),
    )
    admin.register(EntryAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as api:
        await _login(api)
        response = await api.post(
            API,
            json={"title": "new", "whole": "12.5"},
            headers={**_headers(api), "accept-language": "ru"},
        )
    assert response.status_code == 422, response.text
    [issue] = response.json()["error"]["details"]
    assert issue["msg"].startswith("Ошибка значения: ")
    assert "столб" in issue["msg"]


@pytest.mark.parametrize(("field", "value", "kind"), PYDANTIC)
async def test_pydantic_issue_types_are_unchanged(
    api: httpx.AsyncClient, db: AsyncEngine, field: str, value: str, kind: str
) -> None:
    _refused(await _create(api, field, value), field, kind)
    _refused(await _update(api, field, value), field, kind)
    assert await _rows(db) == {1: STORED}


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_a_stored_value_that_no_longer_fits_does_not_block_edits(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    # SQLite stored a fraction in a `Numeric(5)` before #176. The SPA sends
    # only changed fields on edit, so the rest of such a row stays editable.
    async with AsyncSession(db) as session:
        entry = await session.get(Entry, 1)
        assert entry is not None
        entry.whole = Decimal("12.501")
        await session.commit()
    response = await api.patch(f"{API}/1", json={"title": "edited"}, headers=_headers(api))
    assert response.status_code == 200, response.text
    assert (await _rows(db))[1] == {**STORED, "title": "edited", "whole": Decimal("12.501")}
    _refused(await _update(api, "whole", "12.501"), "whole", "value_error")
    response = await _update(api, "whole", "12")
    assert response.status_code == 200, response.text
    assert (await _rows(db))[1]["whole"] == 12


async def test_no_entry_is_created_by_a_refused_body(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    for field, value in UNFIT:
        assert (await _create(api, field, value)).status_code == 422
    async with AsyncSession(db) as session:
        assert await session.scalar(select(func.count()).select_from(Entry)) == 1
