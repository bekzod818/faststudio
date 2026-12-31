"""Decimals in exponent form reach the database exactly (#144 follow-up).

1.0.1 made decimals leave FastStudio in plain notation (#144). Going the
other way, a value sent as `12345678901234567890124E+1` is a `Decimal`
with a positive exponent. Had a driver bound it through `str()`, the server
would read `1.23...E+23` as a DOUBLE and keep about 16 digits, so a write
would store another number and a key lookup could match a neighbouring
row. PyMySQL and aiomysql (which uses PyMySQL's escaping) write a `Decimal`
with `format(value, "f")`, asyncpg sends it as binary `numeric`: both
exact. These tests pin that on the servers, with keys 10 apart in 24 digits.

Runs on PostgreSQL / MySQL when their throwaway URLs are set
(tests/_databases.py); with `-p tests._sync_engines` on the sync drivers too.
Not on SQLite: SQLAlchemy stores a `Numeric` there through `float`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal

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

#: Two keys a DOUBLE cannot tell apart (24 digits).
LOW = Decimal("123456789012345678901230")
HIGH = Decimal("123456789012345678901240")
#: `HIGH` in exponent form: `Decimal(HIGH_TEXT).as_tuple().exponent` is positive.
HIGH_TEXT = "12345678901234567890124E+1"


class BindBase(DeclarativeBase):
    pass


class Lot(BindBase):
    __tablename__ = "decimal_bind_lots"

    code: Mapped[Decimal] = mapped_column(Numeric(30, 0), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Line(BindBase):
    __tablename__ = "decimal_bind_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(30, 4))
    lot_code: Mapped[Decimal | None] = mapped_column(Numeric(30, 0), ForeignKey(Lot.code))


class LotAdmin(ModelAdmin, model=Lot):
    identity = "bind-lots"


class LineAdmin(ModelAdmin, model=Line):
    identity = "bind-lines"


@pytest.fixture(params=[postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest) -> AsyncIterator[AsyncEngine]:
    url = POSTGRES_URL if request.param == "postgres" else MYSQL_URL
    engine = create_async_engine(throwaway(url))
    async with engine.begin() as conn:
        await conn.run_sync(BindBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await conn.run_sync(BindBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=USERS)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        session.add_all([Lot(code=LOW, name="low"), Lot(code=HIGH, name="high")])
        await session.flush()
        session.add(Line(amount=Decimal(1), lot_code=LOW))  # id 1
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(BindBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    admin.register(LotAdmin)
    admin.register(LineAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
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


def test_the_text_has_a_positive_exponent() -> None:
    exponent = Decimal(HIGH_TEXT).as_tuple().exponent
    assert isinstance(exponent, int)
    assert exponent > 0
    assert Decimal(HIGH_TEXT) == HIGH
    assert float(HIGH) == float(LOW)  # what a DOUBLE would compare


async def test_a_write_in_exponent_form_is_stored_exactly(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    body = {"amount": HIGH_TEXT, "lot_code": HIGH_TEXT}
    response = await api.post(f"{API}/bind-lines/items", json=body, headers=_headers(api))
    assert response.status_code == 201, response.text
    assert response.json()["data"]["amount"] == f"{HIGH}.0000"
    assert response.json()["labels"]["lot_code"] == "high"
    response = await api.patch(
        f"{API}/bind-lines/items/1", json={"lot_code": HIGH_TEXT}, headers=_headers(api)
    )
    assert response.status_code == 200, response.text
    async with AsyncSession(db) as session:
        rows = (await session.execute(select(Line.amount, Line.lot_code).order_by(Line.id))).all()
    assert [tuple(row) for row in rows] == [(Decimal(1), HIGH), (HIGH, HIGH)]


async def test_a_key_in_exponent_form_finds_its_own_row(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/bind-lots/items/{HIGH_TEXT}")
    assert response.status_code == 200, response.text
    assert response.json()["data"]["name"] == "high"
    assert response.json()["pk"] == str(HIGH)
