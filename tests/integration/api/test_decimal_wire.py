"""Decimals reach the wire in plain notation on every database (#144).

asyncpg decodes PostgreSQL's binary ``numeric`` without its trailing zero
groups, so ``1950000::numeric(14, 0)`` arrives as ``Decimal('1.95E+6')``.
Records, lists, exports and dashboard sums must still send ``"1950000"``.
An unscaled ``Numeric`` keeps whatever digits the database returns (SQLite
gives ten decimal places), so for it only the value and the notation are
checked.
"""

from __future__ import annotations

import io
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path

import httpx
import openpyxl
import pytest
from fastapi import FastAPI
from sqlalchemy import ForeignKey, Numeric, String
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio.audit import AuditEvent
from faststudio.dashboard import Metric
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class WireBase(DeclarativeBase):
    pass


class Code(WireBase):
    """A decimal primary key: keys and the values pointing at them must agree."""

    __tablename__ = "decimal_wire_codes"

    code: Mapped[Decimal] = mapped_column(Numeric(10, 0), primary_key=True)
    name: Mapped[str] = mapped_column(String(40))


class Lot(WireBase):
    """A composite key with a decimal part (ADR-0020)."""

    __tablename__ = "decimal_wire_lots"

    batch: Mapped[int] = mapped_column(primary_key=True)
    size: Mapped[Decimal] = mapped_column(Numeric(10, 0), primary_key=True)
    note: Mapped[str] = mapped_column(String(40))


class Ledger(WireBase):
    __tablename__ = "decimal_wire_ledger"

    id: Mapped[int] = mapped_column(primary_key=True)
    whole: Mapped[Decimal] = mapped_column(Numeric(14, 0))
    unscaled: Mapped[Decimal] = mapped_column(Numeric())
    code_id: Mapped[Decimal | None] = mapped_column(ForeignKey(Code.code))


class CodeAdmin(ModelAdmin, model=Code):
    identity = "codes"
    list_display = ("code", "name")


class LotAdmin(ModelAdmin, model=Lot):
    identity = "lots"
    list_display = ("batch", "size", "note")


class LedgerAdmin(ModelAdmin, model=Ledger):
    identity = "ledger"
    list_display = ("id", "whole", "unscaled", "code_id")
    can_export = True


class ListSink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        del session
        self.events.append(event)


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
        session.add(Code(code=Decimal(10000), name="Ten thousand"))
        session.add(Lot(batch=1, size=Decimal(10000), note="first"))
        await session.flush()
        session.add_all(
            [
                Ledger(id=1, whole=Decimal(1950000), unscaled=Decimal(10000), code_id=10000),
                Ledger(id=2, whole=Decimal(10000), unscaled=Decimal(10000)),
                Ledger(id=3, whole=Decimal(-1950000), unscaled=Decimal(10000)),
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
def sink() -> ListSink:
    return ListSink()


@pytest.fixture
async def api(
    app: FastAPI, db: AsyncEngine, secret_key: str, sink: ListSink
) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        dashboard=[Metric(Ledger, "Total", aggregate="sum", field="unscaled")],
        audit_log=sink,
    )
    admin.register(CodeAdmin)
    admin.register(LotAdmin)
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
    assert sorted(r["data"]["whole"] for r in rows) == ["-1950000", "10000", "1950000"]
    for row in rows:
        _plain(row["data"]["unscaled"], 10000)


async def test_decimal_keys_match_the_values_pointing_at_them(api: httpx.AsyncClient) -> None:
    codes = (await api.get(f"{API}/models/codes/items")).json()["items"]
    assert [c["pk"] for c in codes] == ["10000"]
    assert (await api.get(f"{API}/models/codes/items/10000")).status_code == 200
    record = (await api.get(f"{API}/models/ledger/items/1")).json()
    assert record["data"]["code_id"] == "10000"
    assert record["labels"]["code_id"] == "Ten thousand"
    choices = (await api.get(f"{API}/models/ledger/fields/code_id/choices")).json()
    assert [c["value"] for c in choices["items"]] == ["10000"]


async def test_composite_keys_send_plain_and_accept_the_old_exponent_form(
    api: httpx.AsyncClient,
) -> None:
    rows = (await api.get(f"{API}/models/lots/items")).json()["items"]
    assert [r["pk"] for r in rows] == ["1,10000"]
    # 1.0.0 sent "1,1E+4" on asyncpg; such URLs and audit keys still resolve.
    # Any part that round-trips through str() was canonical there, as before.
    for key in ("1,10000", "1,1E+4", "1,1.0E+4", "1,10000.0"):
        response = await api.get(f"{API}/models/lots/items/{key}")
        assert response.status_code == 200, key
        assert response.json()["pk"] == "1,10000"
    # Forms 1.0.0 refused are still refused.
    for key in ("01,10000", "1,1e+4", "1,+10000", "1,010000", "1,1E4", "1,10000,"):
        response = await api.get(f"{API}/models/lots/items/{key}")
        assert response.status_code == 404, key


async def test_csv_export_uses_plain_notation(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/models/ledger/export", params={"format": "csv"})
    assert response.status_code == 200, response.text
    assert "E+" not in response.text.upper()
    lines = response.text.splitlines()
    assert any(line.startswith("1,1950000,") for line in lines)
    # A plain negative decimal is a number, not a formula: no guard prefix.
    assert any(line.startswith("3,-1950000,") for line in lines)


async def test_xlsx_export_uses_plain_notation(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/models/ledger/export", params={"format": "xlsx"})
    assert response.status_code == 200, response.text
    sheet = openpyxl.load_workbook(io.BytesIO(response.content), read_only=True).active
    assert sheet is not None
    cells = [str(c) for row in sheet.iter_rows(values_only=True) for c in row if c is not None]
    assert "1950000" in cells
    assert not [c for c in cells if "E+" in c.upper()]


async def test_audit_changes_use_plain_notation(api: httpx.AsyncClient, sink: ListSink) -> None:
    response = await api.patch(
        f"{API}/models/ledger/items/2",
        json={"whole": "20000"},
        headers={"x-faststudio-csrf": api.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    assert response.json()["data"]["whole"] == "20000"
    [event] = [e for e in sink.events if e.action == "update"]
    assert event.changes["whole"] == ["10000", "20000"]


async def test_dashboard_sums_use_plain_notation(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/dashboard/0")
    assert response.status_code == 200, response.text
    _plain(response.json()["value"], 30000)


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_a_huge_exponent_stays_short(
    api: httpx.AsyncClient, db: AsyncEngine, sink: ListSink
) -> None:
    # Writes refuse 1E+999999999 since #176 (more than 1000 digits), with a
    # short answer and no audit entry.
    response = await api.post(
        f"{API}/models/ledger/items",
        json={"whole": "1", "unscaled": "1E+999999999"},
        headers={"x-faststudio-csrf": api.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    assert response.status_code == 422, response.text
    assert len(response.content) < 4096
    assert [e for e in sink.events if e.action == "create"] == []
    # SQLite still holds such a value when it was stored before #176 or
    # outside the admin; the plain form would be a gigabyte. Responses and
    # audit entries (the old value of an update) stay small.
    async with AsyncSession(db) as session:
        session.add(Ledger(id=4, whole=Decimal(1), unscaled=Decimal("1E+999999999")))
        await session.commit()
    record = await api.get(f"{API}/models/ledger/items/4")
    assert record.status_code == 200, record.text
    assert len(record.content) < 4096
    listed = await api.get(f"{API}/models/ledger/items")
    assert len(listed.content) < 8192
    response = await api.patch(
        f"{API}/models/ledger/items/4",
        json={"unscaled": "2"},
        headers={"x-faststudio-csrf": api.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    assert response.status_code == 200, response.text
    [event] = [e for e in sink.events if e.action == "update"]
    assert "unscaled" in event.changes
    assert len(repr(event.changes)) < 4096
