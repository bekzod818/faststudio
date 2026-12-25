"""Decimals reach the wire in plain notation on every database (#144).

asyncpg decodes PostgreSQL's binary ``numeric`` without its trailing zero
groups, so ``1950000::numeric(14, 0)`` arrives as ``Decimal('1.95E+6')``.
Records, lists, exports and dashboard sums must still send ``"1950000"``.
An unscaled ``Numeric`` keeps whatever digits the database returns (SQLite
gives ten decimal places), so for it only the value and the notation are
checked.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Numeric
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio.dashboard import Metric
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class WireBase(DeclarativeBase):
    pass


class Ledger(WireBase):
    __tablename__ = "decimal_wire_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    whole: Mapped[Decimal] = mapped_column(Numeric(14, 0))
    unscaled: Mapped[Decimal] = mapped_column(Numeric())


class LedgerAdmin(ModelAdmin, model=Ledger):
    identity = "ledger"
    list_display = ("id", "whole", "unscaled")
    can_export = True


USERS = [Base.metadata.tables["admin_users"]]


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/decimal.db")
    async with engine.begin() as conn:
        await conn.run_sync(WireBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await conn.run_sync(WireBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=USERS)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        session.add_all(
            [
                Ledger(id=1, whole=Decimal(1950000), unscaled=Decimal(10000)),
                Ledger(id=2, whole=Decimal(10000), unscaled=Decimal(10000)),
            ]
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(WireBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        dashboard=[Metric(Ledger, "Total", aggregate="sum", field="unscaled")],
    )
    admin.register(LedgerAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")
        response = await http.post(
            f"{API}/auth/login",
            json={"username": "admin", "password": PASSWORD},
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
        assert response.status_code == 200, response.text
        yield http


def _plain(text: str, expected: int) -> None:
    assert "E" not in text.upper(), text
    assert Decimal(text) == expected


async def test_records_and_lists_use_plain_notation(api: httpx.AsyncClient) -> None:
    record = (await api.get(f"{API}/models/ledger/items/1")).json()["data"]
    assert record["whole"] == "1950000"
    _plain(record["unscaled"], 10000)
    rows = (await api.get(f"{API}/models/ledger/items")).json()["items"]
    assert sorted(r["data"]["whole"] for r in rows) == ["10000", "1950000"]
    for row in rows:
        _plain(row["data"]["unscaled"], 10000)


async def test_exports_use_plain_notation(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/models/ledger/export", params={"format": "csv"})
    assert response.status_code == 200, response.text
    assert "1950000" in response.text
    assert "E+" not in response.text.upper()


async def test_dashboard_sums_use_plain_notation(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/dashboard/0")
    assert response.status_code == 200, response.text
    _plain(response.json()["value"], 20000)
