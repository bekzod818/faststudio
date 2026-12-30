"""Foreign keys finer or wider than their target key are checked against it (#181).

A foreign-key column `Numeric(14, 4)` holds `12.501`, but its target key
`Numeric(10, 2)` cannot. Bound with the target's type, the existence check
rounded it onto the `12.50` row on PostgreSQL (then the insert failed at the
database's constraint), and a value with more integer digits than the target
allows overflowed in the driver. Such a value is a 422 `foreign_key`, like a
missing key, before any query on the target, and nothing is stored (SQLite
here runs with foreign keys off, so the check is the only guard). SQLite
compares without rounding, so there only the no-query test fails without the
fix; the PostgreSQL params are the regression tests for the rounding.

Runs on SQLite, and on PostgreSQL when its throwaway URL is set
(tests/_databases.py). MySQL refuses a foreign key between `DECIMAL` columns
of different precision or scale, so the schema cannot exist there.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ForeignKey, Numeric, String, event, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import POSTGRES_URL, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models/scale-entries/items"
PASSWORD = "a long test passphrase"


class ScaleBase(DeclarativeBase):
    pass


class Shelf(ScaleBase):
    """A registered target."""

    __tablename__ = "fk_scale_shelves"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Bin(ScaleBase):
    """A target that is not registered."""

    __tablename__ = "fk_scale_bins"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)


class Entry(ScaleBase):
    __tablename__ = "fk_scale_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(20))
    shelf_ref: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), ForeignKey(Shelf.ref))
    bin_ref: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), ForeignKey(Bin.ref))


class ShelfAdmin(ModelAdmin, model=Shelf):
    identity = "scale-shelves"


class EntryAdmin(ModelAdmin, model=Entry):
    identity = "scale-entries"


FIELDS = ["shelf_ref", "bin_ref"]
TARGETS = ("fk_scale_shelves", "fk_scale_bins")
#: Forms of the existing `12.50` key: they fit both columns.
VALID = ["12.50", "12.5000", "12.5", "1.25E+1"]
#: Values the foreign-key column holds and the target key cannot: finer than
#: its scale (rounded onto `12.50` on PostgreSQL), or more integer digits
#: than its precision allows (overflowed in the driver).
UNFIT = ["12.501", "12.5001", "12.4999", "123456789", "-123456789.5"]
#: The seeded entry, as stored.
STORED = {"title": "one", "shelf_ref": Decimal("99.00"), "bin_ref": Decimal("99.00")}


@pytest.fixture(params=["sqlite", postgres_param("postgres")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/scale.db")
    users = [Base.metadata.tables["admin_users"]]
    async with engine.begin() as conn:
        await conn.run_sync(ScaleBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=users)
        await conn.run_sync(ScaleBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=users)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        for ref in ("12.50", "99.00"):
            session.add(Shelf(ref=Decimal(ref), name=f"shelf {ref}"))
            session.add(Bin(ref=Decimal(ref)))
        await session.flush()
        session.add(Entry(**STORED))  # id 1
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(ScaleBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=users)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(ShelfAdmin)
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


def _refused(response: httpx.Response, field: str) -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"] == [
        {"loc": [field], "msg": "Referenced record does not exist.", "type": "foreign_key"}
    ]


@pytest.mark.parametrize("field", FIELDS)
async def test_forms_of_an_existing_target_key_are_created_and_updated(
    api: httpx.AsyncClient, db: AsyncEngine, field: str
) -> None:
    for value in VALID:
        response = await _create(api, field, value)
        assert response.status_code == 201, (value, response.text)
        assert (await _rows(db))[int(response.json()["pk"])][field] == Decimal("12.5"), value
        response = await _update(api, field, value)
        assert response.status_code == 200, (value, response.text)
        assert (await _rows(db))[1][field] == Decimal("12.5"), value


@pytest.mark.parametrize("field", FIELDS)
@pytest.mark.parametrize("value", UNFIT)
async def test_a_value_the_target_key_cannot_hold_is_a_missing_key(
    api: httpx.AsyncClient, db: AsyncEngine, field: str, value: str
) -> None:
    _refused(await _create(api, field, value), field)
    _refused(await _update(api, field, value), field)
    assert await _rows(db) == {1: STORED}


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
@pytest.mark.parametrize("field", FIELDS)
async def test_the_target_is_not_queried_for_a_value_it_cannot_hold(
    api: httpx.AsyncClient, db: AsyncEngine, field: str
) -> None:
    statements: list[str] = []

    def record(*args: Any) -> None:
        statements.append(args[2])

    event.listen(db.sync_engine, "before_cursor_execute", record)
    try:
        _refused(await _create(api, field, "12.501"), field)
        _refused(await _update(api, field, "12.501"), field)
    finally:
        event.remove(db.sync_engine, "before_cursor_execute", record)
    assert statements  # the listener saw the request's other queries
    assert not [s for s in statements if any(table in s for table in TARGETS)]


async def test_a_missing_key_that_fits_is_still_refused(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    for field in FIELDS:
        _refused(await _create(api, field, "12.51"), field)
        _refused(await _update(api, field, "12.51"), field)
    assert await _rows(db) == {1: STORED}
