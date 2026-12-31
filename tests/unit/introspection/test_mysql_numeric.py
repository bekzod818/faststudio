"""An unconstrained `Numeric()` is `DECIMAL(10,0)` on MySQL and MariaDB (#179).

SQLAlchemy creates a `Numeric` without a precision as plain `NUMERIC` there,
and the server turns that into `DECIMAL(10,0)`. So at `register()` the field
spec's private stored bounds take `(10, 0)` when the model's engine is MySQL
or MariaDB, and the exact-fit check (`fits_numeric`) refuses a fraction or an
eleventh integer digit with `value_error`. The published `precision` and
`scale` (`/meta`, Pydantic's digit checks, dashboard rounding) stay as
declared. PostgreSQL and SQLite keep the column unconstrained. No database
is contacted: creating an engine does not connect. The consequences (record
keys, write refusals) run on a session maker that reports MySQL's dialect
without any driver, so they run in the lowest-dependencies CI job too.
"""

from __future__ import annotations

import logging
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import Float, ForeignKey, Integer, Numeric, String, Table, create_engine
from sqlalchemy.dialects.mysql.base import MySQLDialect
from sqlalchemy.dialects.mysql.mariadb import MariaDBDialect
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.dialects.sqlite.base import SQLiteDialect
from sqlalchemy.engine import Dialect, Engine
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateTable

from faststudio import Admin, ModelAdmin
from faststudio.api._serialize import key_fits, parse_key_string
from faststudio.introspection._fields import FieldSpec, build_field_spec
from faststudio.registry import RegisteredModel
from tests._stubs import StubAuthBackend

MYSQL_ASYNC_URL = "mysql+aiomysql://user:pass@127.0.0.1:1/never_test"
MARIADB_ASYNC_URL = "mariadb+aiomysql://user:pass@127.0.0.1:1/never_test"
POSTGRES_ASYNC_URL = "postgresql+asyncpg://user:pass@127.0.0.1:1/never_test"
SQLITE_ASYNC_URL = "sqlite+aiosqlite://"


def _driver(url: str) -> None:
    """Engines here never connect, but SQLAlchemy imports the URL's driver.

    The drivers come with the dev group, not with FastStudio, so the
    lowest-dependencies CI job has none: there these tests are skipped.
    """
    pytest.importorskip(url.split("://", 1)[0].partition("+")[2])


def _async_engine(url: str) -> AsyncEngine:
    _driver(url)
    return create_async_engine(url)


def _sync_engine(url: str) -> Engine:
    _driver(url)
    return create_engine(url)


class MnBase(DeclarativeBase):
    pass


class Peg(MnBase):
    """A model keyed by an unconstrained `Numeric`."""

    __tablename__ = "mn_pegs"

    ref: Mapped[Decimal] = mapped_column(Numeric(), primary_key=True)
    name: Mapped[str] = mapped_column(String(20))


class Hook(MnBase):
    __tablename__ = "mn_hooks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    free: Mapped[Decimal | None] = mapped_column(Numeric())
    scale_only: Mapped[Decimal | None] = mapped_column(Numeric(scale=2))
    whole: Mapped[Decimal | None] = mapped_column(Numeric(12))
    scaled: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    wide: Mapped[Decimal | None] = mapped_column(Numeric(30, 4))
    declared: Mapped[Decimal | None] = mapped_column(Numeric(10, 0))
    floating: Mapped[float | None] = mapped_column(Float())
    not_decimal: Mapped[float | None] = mapped_column(Numeric(asdecimal=False))
    peg_ref: Mapped[Decimal | None] = mapped_column(ForeignKey(Peg.ref))


HOOKS: Table = MnBase.metadata.tables["mn_hooks"]


class PegAdmin(ModelAdmin, model=Peg):
    identity = "pegs"


class HookAdmin(ModelAdmin, model=Hook):
    identity = "hooks"


#: Stored (precision, scale) of each `Hook` decimal field on MySQL and MariaDB.
ON_MYSQL = {
    "free": (10, 0),
    "scale_only": (10, 0),  # `NUMERIC` without a precision drops the scale too
    "whole": (12, None),
    "scaled": (10, 2),
    "wide": (30, 4),
    "peg_ref": (10, 0),  # the foreign key's own column type is the target's
}
#: The same fields elsewhere, and the published bounds everywhere: as declared.
AS_DECLARED = {
    "free": (None, None),
    "scale_only": (None, 2),
    "whole": (12, None),
    "scaled": (10, 2),
    "wide": (30, 4),
    "peg_ref": (None, None),
}


def _register(admin: Admin) -> tuple[RegisteredModel, RegisteredModel]:
    admin.register(PegAdmin)
    admin.register(HookAdmin)
    return admin._registry.get("pegs"), admin._registry.get("hooks")


def _admin(app: FastAPI, secret_key: str, **options: Any) -> Admin:
    return Admin(app, auth_backend=StubAuthBackend(), secret_key=secret_key, **options)


def _bounds(spec: FieldSpec) -> tuple[int | None, int | None]:
    """The stored bounds, which the exact-fit check uses."""
    return spec.stored_precision, spec.stored_scale


def _published(spec: FieldSpec) -> tuple[int | None, int | None]:
    """The declared bounds: `/meta`, Pydantic's digit checks, dashboard rounding."""
    return spec.precision, spec.scale


def _fits(registered: RegisteredModel, raw: str) -> bool:
    key = parse_key_string(registered, raw)
    assert key is not None, raw
    return key_fits(registered, key)


# --------------------------------------------------------------------------- build_field_spec


@pytest.mark.parametrize("dialect", ["mysql", "mariadb"])
@pytest.mark.parametrize("field", sorted(ON_MYSQL))
def test_mysql_specs_take_the_stored_precision(dialect: str, field: str) -> None:
    column = HOOKS.c[field]
    spec = build_field_spec(field, column, label=None, readonly=False, dialect=lambda: dialect)
    assert _bounds(spec) == ON_MYSQL[field]
    assert _published(spec) == AS_DECLARED[field]


@pytest.mark.parametrize("dialect", [None, "postgresql", "sqlite", "mssql", "oracle"])
@pytest.mark.parametrize("field", sorted(AS_DECLARED))
def test_other_dialects_keep_the_declared_precision(dialect: str | None, field: str) -> None:
    column = HOOKS.c[field]
    spec = build_field_spec(field, column, label=None, readonly=False, dialect=lambda: dialect)
    assert _bounds(spec) == AS_DECLARED[field]
    assert _published(spec) == AS_DECLARED[field]


@pytest.mark.parametrize("field", ["floating", "not_decimal"])
def test_floats_never_get_a_precision(field: str) -> None:
    column = HOOKS.c[field]
    spec = build_field_spec(field, column, label=None, readonly=False, dialect=lambda: "mysql")
    assert spec.type == "float"
    assert _bounds(spec) == _published(spec) == (None, None)


def test_stored_bounds_default_to_the_declared_ones() -> None:
    """A spec built without stored bounds is never checked looser than it declares."""
    spec = build_field_spec("scaled", HOOKS.c.scaled, label=None, readonly=False)
    rebuilt = FieldSpec(
        **{
            name: getattr(spec, name)
            for name in FieldSpec.__dataclass_fields__
            if name not in {"stored_precision", "stored_scale"}
        }
    )
    assert _bounds(rebuilt) == (10, 2)


@pytest.mark.parametrize("dialect", [MySQLDialect, MariaDBDialect, PGDialect, SQLiteDialect])
def test_sqlalchemy_emits_numeric_without_a_precision(dialect: type[Dialect]) -> None:
    """The DDL the rule relies on: MySQL and MariaDB then make it `DECIMAL(10,0)`.

    Driver-free dialects, so this runs on the SQLAlchemy floor too.
    """
    ddl = str(CreateTable(HOOKS).compile(dialect=dialect()))
    for field in ("free", "scale_only", "peg_ref"):
        assert f"{field} NUMERIC," in ddl, ddl
    assert "whole NUMERIC(12)," in ddl
    assert "scaled NUMERIC(10, 2)," in ddl


# --------------------------------------------------------------------------- register()


@pytest.mark.parametrize("url", [MYSQL_ASYNC_URL, MARIADB_ASYNC_URL])
async def test_register_reads_the_dialect_of_an_async_engine(
    app: FastAPI, secret_key: str, url: str
) -> None:
    engine = _async_engine(url)
    try:
        pegs, hooks = _register(_admin(app, secret_key, engine=engine))
    finally:
        await engine.dispose()
    assert _bounds(pegs.field_specs["ref"]) == (10, 0)
    assert {f: _bounds(hooks.field_specs[f]) for f in ON_MYSQL} == ON_MYSQL
    assert {f: _published(hooks.field_specs[f]) for f in AS_DECLARED} == AS_DECLARED


def test_register_reads_the_dialect_of_a_sync_engine(app: FastAPI, secret_key: str) -> None:
    """A sync engine runs behind a wrapper that keeps the host dialect's name (ADR-0027)."""
    engine = _sync_engine("mysql+pymysql://user:pass@127.0.0.1:1/never_test")
    try:
        pegs, hooks = _register(_admin(app, secret_key, engine=engine))
    finally:
        engine.dispose()
    assert _bounds(pegs.field_specs["ref"]) == (10, 0)
    assert {f: _bounds(hooks.field_specs[f]) for f in ON_MYSQL} == ON_MYSQL
    assert {f: _published(hooks.field_specs[f]) for f in AS_DECLARED} == AS_DECLARED


@pytest.mark.parametrize("url", [POSTGRES_ASYNC_URL, SQLITE_ASYNC_URL])
async def test_register_keeps_other_dialects_unconstrained(
    app: FastAPI, secret_key: str, url: str
) -> None:
    engine = _async_engine(url)
    try:
        pegs, hooks = _register(_admin(app, secret_key, engine=engine))
    finally:
        await engine.dispose()
    assert _bounds(pegs.field_specs["ref"]) == (None, None)
    assert {f: _bounds(hooks.field_specs[f]) for f in AS_DECLARED} == AS_DECLARED


async def test_register_follows_a_session_makers_binds(app: FastAPI, secret_key: str) -> None:
    """Each model takes the dialect its sessions use: `binds` before `bind`."""
    on_mysql = _async_engine(MYSQL_ASYNC_URL)
    on_sqlite = create_async_engine(SQLITE_ASYNC_URL)
    maker = async_sessionmaker(bind=on_sqlite, binds={Peg: on_mysql})
    try:
        pegs, hooks = _register(_admin(app, secret_key, session_maker=maker))
    finally:
        await on_mysql.dispose()
        await on_sqlite.dispose()
    assert _bounds(pegs.field_specs["ref"]) == (10, 0)
    assert _bounds(hooks.field_specs["free"]) == (None, None)


async def test_an_unknown_dialect_keeps_the_declared_precision_and_warns(
    app: FastAPI, secret_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A session maker without a bind: the engine is chosen per query, unknown here."""
    caplog.set_level(logging.WARNING, logger="faststudio")
    admin = _admin(app, secret_key, session_maker=async_sessionmaker())
    pegs, hooks = _register(admin)
    assert _bounds(pegs.field_specs["ref"]) == (None, None)
    assert {f: _bounds(hooks.field_specs[f]) for f in AS_DECLARED} == AS_DECLARED
    warnings = [r.getMessage() for r in caplog.records if "DECIMAL(10,0)" in r.getMessage()]
    assert len(warnings) == 2, warnings  # once per model with an unconstrained Numeric
    assert "PegAdmin" in warnings[0]
    assert "HookAdmin" in warnings[1]


async def test_the_dialect_is_not_looked_up_without_an_unconstrained_numeric(
    app: FastAPI, secret_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    class Plain(MnBase):
        __tablename__ = "mn_plain"

        id: Mapped[int] = mapped_column(Integer, primary_key=True)
        amount: Mapped[Decimal] = mapped_column(Numeric(10, 2))

    calls: list[object] = []

    class Counting(async_sessionmaker[Any]):
        def __call__(self, **local_kw: Any) -> Any:
            calls.append(local_kw)
            return super().__call__(**local_kw)

    caplog.set_level(logging.WARNING, logger="faststudio")
    admin = _admin(app, secret_key, session_maker=Counting())
    admin.register(type("PlainAdmin", (ModelAdmin,), {}, model=Plain))
    assert calls == []
    assert not [r for r in caplog.records if "DECIMAL(10,0)" in r.getMessage()]


async def test_a_failing_bind_lookup_is_an_unknown_dialect(
    app: FastAPI, secret_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A host `get_bind` that needs a request, say, fails at `register()`: not fatal."""

    class Routing(AsyncSession):
        def get_bind(self, *args: Any, **kwargs: Any) -> Any:
            msg = "no request"
            raise LookupError(msg)

    caplog.set_level(logging.WARNING, logger="faststudio")
    admin = _admin(app, secret_key, session_maker=async_sessionmaker(class_=Routing))
    pegs, _hooks = _register(admin)
    assert _bounds(pegs.field_specs["ref"]) == (None, None)
    assert [r for r in caplog.records if "DECIMAL(10,0)" in r.getMessage()]


# --------------------------------------------------------------------------- consequences


class _MySQLBind:
    """What `register()` reads of a bind: its dialect. No driver, no engine."""

    dialect = MySQLDialect()


class _OnMySQL(AsyncSession):
    """Sessions that resolve every bind to MySQL's dialect (never used for SQL)."""

    def get_bind(self, *args: Any, **kwargs: Any) -> Any:
        return _MySQLBind()


@pytest.fixture
def on_mysql() -> async_sessionmaker[AsyncSession]:
    """A session maker on MySQL's dialect that needs no driver.

    So the consequences below also run where no MySQL driver is installed
    (the lowest-dependencies CI job); `test_register_reads_the_dialect_*`
    cover real engines.
    """
    return async_sessionmaker(class_=_OnMySQL)


def test_the_driver_free_maker_reads_as_mysql(
    app: FastAPI, secret_key: str, on_mysql: async_sessionmaker[AsyncSession]
) -> None:
    pegs, hooks = _register(_admin(app, secret_key, session_maker=on_mysql))
    assert _bounds(pegs.field_specs["ref"]) == (10, 0)
    assert {f: _bounds(hooks.field_specs[f]) for f in ON_MYSQL} == ON_MYSQL


@pytest.mark.parametrize(
    ("raw", "fits"),
    [
        ("12", True),
        ("12.0", True),
        ("1.2E+1", True),
        ("9999999999", True),
        ("-9999999999", True),
        ("12.5", False),  # MySQL would round it onto 13
        ("12.000001", False),
        ("10000000000", False),  # an eleventh integer digit overflows
    ],
)
async def test_mysql_route_keys_must_fit_decimal_10_0(
    app: FastAPI,
    secret_key: str,
    on_mysql: async_sessionmaker[AsyncSession],
    raw: str,
    fits: bool,
) -> None:
    pegs, _hooks = _register(_admin(app, secret_key, session_maker=on_mysql))
    assert _fits(pegs, raw) is fits


@pytest.mark.parametrize("field", ["free", "peg_ref"])
@pytest.mark.parametrize(
    "value",
    [
        "12.5",  # MySQL would round it (a foreign key onto another row)
        "0.001",
        "10000000000",  # an eleventh integer digit overflows
        "-10000000000",
        "0E+999999",
        "1E+999999",
        "1" * 1001,
    ],
)
async def test_mysql_writes_refuse_what_decimal_10_0_cannot_hold(
    app: FastAPI,
    secret_key: str,
    on_mysql: async_sessionmaker[AsyncSession],
    field: str,
    value: str,
) -> None:
    """Every refusal is a `value_error`, as for the other fit failures (#176)."""
    _pegs, hooks = _register(_admin(app, secret_key, session_maker=on_mysql))
    with pytest.raises(ValidationError) as caught:
        hooks.create_schema.model_validate({field: value})
    assert [(e["loc"], e["type"]) for e in caught.value.errors()] == [((field,), "value_error")]
    assert hooks.create_schema.model_validate({field: "9999999999"}) is not None


@pytest.mark.parametrize("value", ["12.5", "10000000000"])
async def test_a_declared_scale_without_a_precision_is_whole_on_mysql(
    app: FastAPI, secret_key: str, on_mysql: async_sessionmaker[AsyncSession], value: str
) -> None:
    """`Numeric(scale=2)` is plain `NUMERIC` too: `DECIMAL(10,0)` takes no fraction."""
    _pegs, hooks = _register(_admin(app, secret_key, session_maker=on_mysql))
    with pytest.raises(ValidationError) as caught:
        hooks.create_schema.model_validate({"scale_only": value})
    assert [e["type"] for e in caught.value.errors()] == ["value_error"]


@pytest.mark.parametrize("value", ["12.5", "10000000000"])
async def test_other_dialects_still_take_what_mysql_refuses(
    app: FastAPI, secret_key: str, value: str
) -> None:
    engine = create_async_engine(SQLITE_ASYNC_URL)
    try:
        _pegs, hooks = _register(_admin(app, secret_key, engine=engine))
    finally:
        await engine.dispose()
    assert hooks.create_schema.model_validate({"free": value}) is not None
