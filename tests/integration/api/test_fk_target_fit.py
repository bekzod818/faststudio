"""Foreign-key values must fit the target key's type, not only their own column (#191).

#181 refused a decimal foreign-key value that the target's `Numeric(p, s)`
key cannot hold. The other type pairs could still bind a value the target
column cannot hold: on PostgreSQL, asyncpg binds it with the target's type,
so a `BigInteger` value beyond int4 against an `Integer` key (or beyond int2
against a `SmallInteger` one) overflowed in the driver (500). An integer
against a `Numeric` key and a string against a shorter `String` key were
compared exactly (SQLAlchemy binds the value's own type), so they were a 422
already, after a query. Every such value is now a 422 `foreign_key`, like a
missing key, before any query on the target, and nothing is stored. On MySQL
an unconstrained `Numeric()` key is `DECIMAL(10,0)` (#179): a fraction is
refused the same way, from the target's stored bounds.

A many-to-many key must also fit the association table's column: a key that
fits a `BigInteger` (or `String(20)`) target but not an `Integer` (or
`String(5)`) link column failed in the insert (PostgreSQL: 500; MySQL: 422
`database`; SQLite stored it). And a stored foreign-key or link value the
target key cannot hold (written outside the admin, no database constraint)
is left out of the label query, so the pages showing its row still answer
(PostgreSQL: 500 before).

The tables are created without foreign-key constraints: PostgreSQL and MySQL
refuse some of these type pairs, and the read-side tests store values no
target row has. So the admin's checks are the only guard, as on SQLite.
Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set
(tests/_databases.py).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import (
    BigInteger,
    Column,
    ForeignKey,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Table,
    event,
    insert,
    select,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.schema import CreateTable, DropTable

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models/fit-entries/items"
PASSWORD = "a long test passphrase"
USERS = [Base.metadata.tables["admin_users"]]


class FitBase(DeclarativeBase):
    pass


class Price(FitBase):
    """A `Numeric(10, 2)` key: eight integer digits."""

    __tablename__ = "fit_prices"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Slot(FitBase):
    """An int4 key."""

    __tablename__ = "fit_slots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(20))


class Tiny(FitBase):
    """An int2 key."""

    __tablename__ = "fit_tinies"

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(20))


class Code(FitBase):
    """A five-character key."""

    __tablename__ = "fit_codes"

    code: Mapped[str] = mapped_column(String(5), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Bin(FitBase):
    """An int4 key of a model that is not registered."""

    __tablename__ = "fit_bins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


class Peg(FitBase):
    """An unconstrained `Numeric()` key: `DECIMAL(10,0)` on MySQL (#179)."""

    __tablename__ = "fit_pegs"

    ref: Mapped[Decimal] = mapped_column(Numeric(), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Tag(FitBase):
    """An int8 key, linked through an int4 association column."""

    __tablename__ = "fit_tags"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(20))


class Mark(FitBase):
    """A twenty-character key, linked through a five-character association column."""

    __tablename__ = "fit_marks"

    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Unit(FitBase):
    """An `INT UNSIGNED` key on MySQL (0 to 2**32 - 1); a plain int4 elsewhere."""

    __tablename__ = "fit_units"

    id: Mapped[int] = mapped_column(
        mysql.INTEGER(unsigned=True), primary_key=True, autoincrement=False
    )
    name: Mapped[str] = mapped_column(String(20))


class Badge(FitBase):
    """An int4 key, linked through an int8 association column."""

    __tablename__ = "fit_badges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(20))


entry_tags = Table(
    "fit_entry_tags",
    FitBase.metadata,
    Column("entry_id", ForeignKey("fit_entries.id"), primary_key=True),
    Column("tag_id", Integer, ForeignKey(Tag.id), primary_key=True),
)
entry_marks = Table(
    "fit_entry_marks",
    FitBase.metadata,
    Column("entry_id", ForeignKey("fit_entries.id"), primary_key=True),
    Column("mark_code", String(5), ForeignKey(Mark.code), primary_key=True),
)
entry_badges = Table(
    "fit_entry_badges",
    FitBase.metadata,
    Column("entry_id", ForeignKey("fit_entries.id"), primary_key=True),
    Column("badge_id", BigInteger, ForeignKey(Badge.id), primary_key=True),
)


class Entry(FitBase):
    __tablename__ = "fit_entries"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(20))
    price_ref: Mapped[int | None] = mapped_column(Integer, ForeignKey(Price.ref))
    slot_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey(Slot.id))
    tiny_id: Mapped[int | None] = mapped_column(Integer, ForeignKey(Tiny.id))
    code_ref: Mapped[str | None] = mapped_column(String(20), ForeignKey(Code.code))
    bin_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey(Bin.id))
    peg_ref: Mapped[Decimal | None] = mapped_column(Numeric(14, 4), ForeignKey(Peg.ref))
    #: A decimal pointing at an int4 key: only whole numbers within int4 can match.
    share_ref: Mapped[Decimal | None] = mapped_column(Numeric(12, 1), ForeignKey(Slot.id))
    unit_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey(Unit.id))
    tags: Mapped[list[Tag]] = relationship(secondary=entry_tags)
    marks: Mapped[list[Mark]] = relationship(secondary=entry_marks)
    badges: Mapped[list[Badge]] = relationship(secondary=entry_badges)


class PriceAdmin(ModelAdmin, model=Price):
    identity = "fit-prices"


class SlotAdmin(ModelAdmin, model=Slot):
    identity = "fit-slots"


class TinyAdmin(ModelAdmin, model=Tiny):
    identity = "fit-tinies"


class CodeAdmin(ModelAdmin, model=Code):
    identity = "fit-codes"


class PegAdmin(ModelAdmin, model=Peg):
    identity = "fit-pegs"


class TagAdmin(ModelAdmin, model=Tag):
    identity = "fit-tags"


class MarkAdmin(ModelAdmin, model=Mark):
    identity = "fit-marks"


class UnitAdmin(ModelAdmin, model=Unit):
    identity = "fit-units"


class BadgeAdmin(ModelAdmin, model=Badge):
    identity = "fit-badges"


RELATIONS = (
    "price_ref",
    "slot_id",
    "tiny_id",
    "code_ref",
    "bin_id",
    "peg_ref",
    "share_ref",
    "unit_id",
)


class EntryAdmin(ModelAdmin, model=Entry):
    identity = "fit-entries"
    list_display = ("id", "title", *RELATIONS)
    many_to_many = ("tags", "marks", "badges")


ADMINS = (
    PriceAdmin,
    SlotAdmin,
    TinyAdmin,
    CodeAdmin,
    PegAdmin,
    TagAdmin,
    MarkAdmin,
    UnitAdmin,
    BadgeAdmin,
    EntryAdmin,
)
TARGETS = {
    "price_ref": "fit_prices",
    "slot_id": "fit_slots",
    "tiny_id": "fit_tinies",
    "code_ref": "fit_codes",
    "bin_id": "fit_bins",
    "peg_ref": "fit_pegs",
    "share_ref": "fit_slots",
    "unit_id": "fit_units",
    "tags": "fit_tags",
    "marks": "fit_marks",
    "badges": "fit_badges",
}
#: An existing target key for each field (wire form).
VALID: dict[str, Any] = {
    "price_ref": 12,
    "slot_id": 7,
    "tiny_id": 3,
    "code_ref": "ab",
    "bin_id": 9,
    "peg_ref": "12.0000",
    "share_ref": "7.0",
    "unit_id": 6,
    "tags": [5],
    "marks": ["ab"],
    "badges": [4],
}
#: A key above int4 that MySQL's `INT UNSIGNED` holds (seeded on MySQL only).
BIG_UNIT = 3_000_000_000
#: Values each foreign-key column holds and its target key cannot.
UNFIT: list[tuple[str, Any]] = [
    ("price_ref", 1_000_000_000),  # ten integer digits; `Numeric(10, 2)` holds eight
    ("price_ref", -1_000_000_000),
    ("price_ref", 2**31 - 1),
    ("slot_id", 2**31),  # beyond int4
    ("slot_id", -(2**31) - 1),
    ("slot_id", str(2**63 - 1)),
    ("tiny_id", 2**15),  # beyond int2
    ("tiny_id", -(2**15) - 1),
    ("code_ref", "abcdef"),  # six characters; the key has five
    ("bin_id", 2**31),  # a target that is not registered
    ("share_ref", "1.5"),  # a fraction: no integer key equals it
    ("share_ref", "7.5"),
    ("share_ref", "3000000000"),  # beyond int4
    ("share_ref", "-3000000000.0"),
    ("unit_id", 2**32),  # beyond `INT UNSIGNED` (and int4 elsewhere)
]
#: Keys each many-to-many target holds and its association column cannot.
UNFIT_LINKS: list[tuple[str, Any]] = [
    ("tags", [str(2**40)]),  # an int8 key, an int4 link column
    ("tags", [5, str(2**40)]),
    ("marks", ["abcdefgh"]),  # a twenty-character key, a five-character link column
]
#: The seeded entry, as stored.
STORED: dict[str, Any] = {
    "title": "one",
    "price_ref": 99,
    "slot_id": 8,
    "tiny_id": 2,
    "code_ref": "cd",
    "bin_id": 10,
    "peg_ref": Decimal(13),
    "share_ref": Decimal("8.0"),
    "unit_id": 5,
}
#: Stored values the target keys cannot hold (written outside the admin).
WIDE: dict[str, Any] = {
    "title": "wide",
    "price_ref": 1_000_000_000,
    "slot_id": 2**40,
    "tiny_id": 2**20,
    "code_ref": "toolong",
    "bin_id": 2**40,
    "share_ref": Decimal("1.5"),
    "unit_id": 2**33,
}


async def _create_tables(conn: AsyncConnection) -> None:
    """Every table, without foreign-key constraints (see the module docstring)."""
    await conn.run_sync(FitBase.metadata.drop_all)
    for table in FitBase.metadata.sorted_tables:
        await conn.execute(CreateTable(table, include_foreign_key_constraints=[]))


async def _drop_tables(conn: AsyncConnection) -> None:
    for table in reversed(FitBase.metadata.sorted_tables):
        await conn.execute(DropTable(table, if_exists=True))


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/fit.db")
    async with engine.begin() as conn:
        await _drop_tables(conn)
        await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await _create_tables(conn)
        await conn.run_sync(Base.metadata.create_all, tables=USERS)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password(PASSWORD), is_admin=True)
        )
        for ref in ("12.00", "99.00"):
            session.add(Price(ref=Decimal(ref), name=f"price {ref}"))
        session.add_all([Slot(id=7, name="slot 7"), Slot(id=8, name="slot 8")])
        session.add_all([Tiny(id=3, name="tiny 3"), Tiny(id=2, name="tiny 2")])
        session.add_all([Code(code="ab", name="code ab"), Code(code="cd", name="code cd")])
        session.add_all([Bin(id=9), Bin(id=10)])
        session.add_all([Peg(ref=Decimal(12), name="peg 12"), Peg(ref=Decimal(13), name="peg 13")])
        session.add_all([Tag(id=5, name="tag 5"), Tag(id=2**40, name="tag 2**40")])
        session.add_all([Mark(code="ab", name="mark ab"), Mark(code="abcdefgh", name="mark 8")])
        session.add_all([Unit(id=5, name="unit 5"), Unit(id=6, name="unit 6")])
        if engine.dialect.name == "mysql":
            session.add(Unit(id=BIG_UNIT, name="unit big"))
        session.add_all([Badge(id=4, name="badge 4")])
        await session.flush()
        session.add(Entry(**STORED))  # id 1
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await _drop_tables(conn)
            await conn.run_sync(Base.metadata.drop_all, tables=USERS)
        await engine.dispose()


@pytest.fixture
async def api(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    for model_admin in ADMINS:
        admin.register(model_admin)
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
        return {e.id: {field: getattr(e, field) for field in STORED} for e in entries}


async def _links(db: AsyncEngine) -> list[tuple[Any, ...]]:
    async with AsyncSession(db) as session:
        found: list[tuple[Any, ...]] = []
        for table in (entry_tags, entry_marks, entry_badges):
            found.extend(tuple(row) for row in (await session.execute(select(table))).all())
        return found


async def _create(api: httpx.AsyncClient, field: str, value: Any) -> httpx.Response:
    return await api.post(API, json={"title": "new", field: value}, headers=_headers(api))


async def _update(api: httpx.AsyncClient, field: str, value: Any) -> httpx.Response:
    return await api.patch(f"{API}/1", json={field: value}, headers=_headers(api))


def _refused(response: httpx.Response, field: str) -> None:
    assert response.status_code == 422, response.text
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"] == [
        {"loc": [field], "msg": "Referenced record does not exist.", "type": "foreign_key"}
    ]


class _Statements:
    """SQL the engine runs while recording."""

    def __init__(self, db: AsyncEngine) -> None:
        self.db = db
        self.seen: list[str] = []

    def __enter__(self) -> list[str]:
        event.listen(self.db.sync_engine, "before_cursor_execute", self._record)
        return self.seen

    def __exit__(self, *exc: object) -> None:
        event.remove(self.db.sync_engine, "before_cursor_execute", self._record)

    def _record(self, *args: Any) -> None:
        self.seen.append(args[2])


def _querying(statements: list[str], table: str) -> list[str]:
    return [s for s in statements if f"FROM {table}" in s or f"FROM `{table}`" in s]


# --------------------------------------------------------------------------- many-to-one


@pytest.mark.parametrize("field", RELATIONS)
async def test_existing_target_keys_are_created_and_updated(
    api: httpx.AsyncClient, db: AsyncEngine, field: str
) -> None:
    response = await _create(api, field, VALID[field])
    assert response.status_code == 201, response.text
    assert response.json()["data"][field] == VALID[field]
    response = await _update(api, field, VALID[field])
    assert response.status_code == 200, response.text
    assert response.json()["data"][field] == VALID[field]


@pytest.mark.parametrize(("field", "value"), UNFIT)
async def test_a_value_the_target_key_cannot_hold_is_a_missing_key(
    api: httpx.AsyncClient, db: AsyncEngine, field: str, value: Any
) -> None:
    with _Statements(db) as statements:
        _refused(await _create(api, field, value), field)
        _refused(await _update(api, field, value), field)
    assert statements  # the listener saw the request's other queries
    assert _querying(statements, TARGETS[field]) == []
    assert await _rows(db) == {1: STORED}


async def test_a_missing_key_that_fits_is_still_refused(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    missing = {"price_ref": 98, "slot_id": 2**31 - 1, "tiny_id": 2**15 - 1, "code_ref": "zz"}
    for field, value in missing.items():
        _refused(await _create(api, field, value), field)
        _refused(await _update(api, field, value), field)
    assert await _rows(db) == {1: STORED}


@pytest.mark.parametrize("db", [mysql_param("mysql")], indirect=True)
@pytest.mark.parametrize("value", ["12.5", "12.0001", "-0.5"])
async def test_an_unconstrained_numeric_key_on_mysql_is_decimal_10_0(
    api: httpx.AsyncClient, db: AsyncEngine, value: str
) -> None:
    """The target's stored bounds (#179): refused before the target is queried."""
    with _Statements(db) as statements:
        _refused(await _create(api, "peg_ref", value), "peg_ref")
        _refused(await _update(api, "peg_ref", value), "peg_ref")
    assert statements
    assert _querying(statements, "fit_pegs") == []
    assert await _rows(db) == {1: STORED}


@pytest.mark.parametrize("db", ["sqlite", postgres_param("postgres")], indirect=True)
async def test_an_unconstrained_numeric_key_elsewhere_is_queried(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """PostgreSQL and SQLite store it unconstrained: `12.5` fits, and is missing."""
    with _Statements(db) as statements:
        _refused(await _create(api, "peg_ref", "12.5"), "peg_ref")
    assert _querying(statements, "fit_pegs") != []


# --------------------------------------------------------------------------- many-to-many


@pytest.mark.parametrize("field", ["tags", "marks", "badges"])
async def test_existing_link_keys_are_created_and_updated(
    api: httpx.AsyncClient, db: AsyncEngine, field: str
) -> None:
    response = await _create(api, field, VALID[field])
    assert response.status_code == 201, response.text
    assert response.json()["data"][field] == VALID[field]
    response = await _update(api, field, VALID[field])
    assert response.status_code == 200, response.text
    assert response.json()["data"][field] == VALID[field]


@pytest.mark.parametrize(("field", "keys"), UNFIT_LINKS)
async def test_a_key_the_link_column_cannot_hold_is_a_missing_key(
    api: httpx.AsyncClient, db: AsyncEngine, field: str, keys: list[Any]
) -> None:
    _refused(await _create(api, field, keys), field)
    _refused(await _update(api, field, keys), field)
    assert await _rows(db) == {1: STORED}
    assert await _links(db) == []


# --------------------------------------------------------------------------- labels


async def _store_wide(db: AsyncEngine, *, peg: bool) -> None:
    async with db.begin() as conn:
        values = {**WIDE, "peg_ref": Decimal("12.5")} if peg else WIDE
        await conn.execute(insert(Entry.__table__).values(id=2, **values))  # type: ignore[arg-type]  # a Table


async def test_stored_values_the_target_cannot_hold_are_listed_without_a_label(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    await _store_wide(db, peg=db.dialect.name == "mysql")
    response = await api.get(API)
    assert response.status_code == 200, response.text
    rows = {row["pk"]: row for row in response.json()["items"]}
    assert set(rows["1"]["labels"]) == {
        "price_ref",
        "slot_id",
        "tiny_id",
        "code_ref",
        "peg_ref",
        "share_ref",
        "unit_id",
    }
    assert rows["2"]["labels"] == {}
    response = await api.get(f"{API}/2")
    assert response.status_code == 200, response.text
    assert response.json()["labels"] == {}
    assert response.json()["data"]["slot_id"] == 2**40


async def test_stored_link_keys_the_target_cannot_hold_are_their_own_labels(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """An int8 association column may hold keys the int4 target never has."""
    async with db.begin() as conn:
        await conn.execute(insert(entry_badges).values(entry_id=1, badge_id=2**40))
        await conn.execute(insert(entry_badges).values(entry_id=1, badge_id=4))
    response = await api.get(f"{API}/1")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["data"]["badges"] == [4, 2**40]
    assert body["many_labels"]["badges"] == {"4": "badge 4", str(2**40): str(2**40)}


@pytest.mark.parametrize("value", ["7", "7.0", "70E-1"])
async def test_a_whole_decimal_finds_its_integer_key(
    api: httpx.AsyncClient, db: AsyncEngine, value: str
) -> None:
    """A `Numeric(12, 1)` foreign key pointing at an `Integer` key (#191)."""
    response = await _create(api, "share_ref", value)
    assert response.status_code == 201, response.text
    assert response.json()["data"]["share_ref"] == "7.0"
    assert response.json()["labels"]["share_ref"] == "slot 7"


@pytest.mark.parametrize("db", [mysql_param("mysql")], indirect=True)
async def test_an_unsigned_key_above_int4_is_written_and_labelled_on_mysql(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """MySQL's `INT UNSIGNED` holds up to 2**32 - 1: such keys keep working as in 1.1.1."""
    response = await _create(api, "unit_id", BIG_UNIT)
    assert response.status_code == 201, response.text
    assert response.json()["labels"]["unit_id"] == "unit big"
    response = await _update(api, "unit_id", BIG_UNIT)
    assert response.status_code == 200, response.text
    assert response.json()["labels"]["unit_id"] == "unit big"
    response = await api.get(API)
    assert response.status_code == 200, response.text
    labels = {row["pk"]: row["labels"].get("unit_id") for row in response.json()["items"]}
    assert labels == {"1": "unit big", "2": "unit big"}
