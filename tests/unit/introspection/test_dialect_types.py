"""`TypeDecorator`s that override `load_dialect_impl` (M61, threat model T5).

Such a type is classified by its declared ``impl`` only if, on every probed
dialect (each driver of each built-in backend, at an unknown, the oldest and
the newest server version, plus a generic dialect), it loads a plain type of
exactly the ``impl``'s class with the same parameters FastStudio reads. Only a
string's length may differ, and the published ``max_length`` is then the
smallest length any dialect stores. That is the shape of SQLModel's
``AutoString`` (a ``VARCHAR(255)`` on MySQL and MariaDB, the declared
``String`` elsewhere), reproduced here without SQLModel. Anything else stays
fail-closed: ``unsupported`` and read-only.
"""

from __future__ import annotations

import enum
import importlib
import logging
import pkgutil
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import (
    ARRAY,
    JSON,
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    Time,
    Unicode,
    Uuid,
)
from sqlalchemy.dialects import registry
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine

from faststudio.introspection import _columns
from faststudio.introspection._columns import base_type, is_text
from faststudio.introspection._fields import build_field_spec

_BUILT_IN = {"sqlite", "postgresql", "mysql", "mariadb", "mssql", "oracle"}


class C(enum.Enum):
    a = 1
    b = 2


class D(enum.Enum):
    x = 1
    y = 2


Loaded = Callable[[Dialect], "TypeEngine[Any] | None"]


def switching(impl: TypeEngine[Any], per_dialect: Loaded) -> TypeDecorator[Any]:
    """A decorator over `impl` that loads ``per_dialect(dialect)`` where it is not None."""

    class Switching(TypeDecorator[Any]):
        cache_ok = True

        def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
            loaded = per_dialect(dialect)
            return self.impl_instance if loaded is None else loaded

    Switching.impl = impl
    return Switching()


def on(name: str, loaded: TypeEngine[Any]) -> Loaded:
    return lambda dialect: loaded if dialect.name == name else None


class PortableString(TypeDecorator[str]):
    """A ``VARCHAR(255)`` on MySQL and MariaDB when no length is given (SQLModel's AutoString)."""

    impl = String
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        impl = self.impl_instance
        assert isinstance(impl, String)
        if impl.length is None and dialect.name in {"mysql", "mariadb"}:
            return dialect.type_descriptor(String(255))
        return super().load_dialect_impl(dialect)


class FailsOnOracle(TypeDecorator[str]):
    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "oracle":
            msg = "not on Oracle"
            raise NotImplementedError(msg)
        return super().load_dialect_impl(dialect)


class Inner(TypeDecorator[str]):
    impl = String(20)
    cache_ok = True


class _Converting(String):
    def bind_processor(self, dialect: Dialect) -> Any:
        return lambda value: value


def _spec(type_: TypeEngine[Any]) -> Any:
    return build_field_spec("value", Column("value", type_), label=None, readonly=False)


# --------------------------------------------------------------------------- accepted


@pytest.mark.parametrize(
    ("type_", "max_length"),
    [
        (PortableString(), 255),  # the VARCHAR(255) of MySQL/MariaDB, published everywhere
        (PortableString(40), 40),
        (switching(String(1000), on("mysql", String(5))), 5),  # the smallest length stored
        (switching(String(40), on("postgresql", String())), 40),  # unbounded on one: still 40
        (switching(Unicode(40), on("mssql", Unicode(30))), 30),
    ],
    ids=["autostring", "autostring-40", "shorter-on-mysql", "unbounded-on-pg", "unicode"],
)
def test_a_string_publishes_the_smallest_stored_length(
    type_: TypeEngine[Any], max_length: int
) -> None:
    spec = _spec(type_)
    assert (spec.readonly, spec.max_length) == (False, max_length)
    assert spec.type in {"string", "text"}
    assert is_text(Column("value", type_))  # searchable


def test_a_text_keeps_the_smallest_stored_length() -> None:
    """``text`` fields publish no ``max_length`` (as any ``Text`` column); the type has it."""
    type_ = switching(Text(), on("oracle", Text(4000)))
    effective = base_type(type_)
    assert isinstance(effective, Text)
    assert effective.length == 4000
    assert _spec(type_).type == "text"


@pytest.mark.parametrize(
    ("impl", "field_type"),
    [
        (Enum(C), "enum"),
        (Enum("a", "b", name="letters"), "enum"),
        (DateTime(timezone=True), "datetime"),
        (BigInteger(), "integer"),
        (Numeric(10, 2), "decimal"),
        (Uuid(), "uuid"),
        (JSON(), "json"),
        (Boolean(), "boolean"),
        (Date(), "date"),
    ],
    ids=repr,
)
def test_an_override_loading_its_impl_everywhere_is_classified(
    impl: TypeEngine[Any], field_type: str
) -> None:
    type_ = switching(impl, lambda _dialect: None)
    spec = _spec(type_)
    assert (spec.type, spec.readonly) == (field_type, False)
    assert type(base_type(type_)) is type(impl)


# --------------------------------------------------------------------------- rejected


def _on_driver(driver: str, loaded: TypeEngine[Any]) -> Loaded:
    return lambda dialect: loaded if dialect.driver == driver else None


REJECTED: dict[str, TypeEngine[Any]] = {
    # The security review's probe (M61), one case each.
    "enum-class-swap": switching(Enum(C), on("sqlite", Enum(D))),
    "enum-values-swap": switching(
        Enum("a", "b", name="e"), on("postgresql", Enum("x", "y", name="e"))
    ),
    "enum-native-flip": switching(Enum(C), on("mysql", Enum(C, native_enum=False))),
    "timezone-flip": switching(DateTime(timezone=True), on("postgresql", DateTime())),
    "time-timezone-flip": switching(Time(), on("postgresql", Time(timezone=True))),
    "bigint-to-smallint": switching(BigInteger(), on("postgresql", SmallInteger())),
    "int-to-bigint": switching(Integer(), on("postgresql", BigInteger())),  # was accepted
    "numeric-to-float": switching(
        Numeric(10, 2), on("postgresql", Numeric(10, 2, asdecimal=False))
    ),
    "numeric-precision": switching(Numeric(10, 2), on("postgresql", Numeric(3, 0))),
    "uuid-as-string": switching(Uuid(), on("sqlite", Uuid(as_uuid=False))),
    "uuid-not-native": switching(Uuid(), on("postgresql", Uuid(native_uuid=False))),
    "json-none-as-null": switching(JSON(), on("sqlite", JSON(none_as_null=True))),
    "string-to-unicode": switching(String(10), lambda _dialect: Unicode(10)),
    "string-to-binary": switching(String(10), on("mysql", LargeBinary())),
    "string-collation": switching(String(10), on("mysql", String(10, collation="utf8mb4_bin"))),
    "string-to-text": switching(String(20), on("mariadb", Text())),  # MariaDB is probed
    "driver-dependent": switching(String(10), _on_driver("asyncpg", LargeBinary())),
    "server-version-dependent": switching(
        String(10),
        lambda d: LargeBinary() if (d.server_version_info or (0,)) >= (8,) else None,
    ),
    "async-dependent": switching(
        String(10), lambda d: LargeBinary() if getattr(d, "is_async", False) else None
    ),
    "mariadb-flag-dependent": switching(
        String(10), lambda d: Text() if getattr(d, "is_mariadb", False) else None
    ),
    # Other ways to fail.
    "integer-elsewhere": switching(
        String(20), lambda d: None if d.name in _BUILT_IN else Integer()
    ),
    "fails-on-oracle": FailsOnOracle(),
    "loads-a-decorator": switching(String(20), lambda _dialect: Inner()),
    "loads-a-converter": switching(String(20), lambda _dialect: _Converting(20)),
    "loads-a-variant": switching(
        String(20), lambda _dialect: String(20).with_variant(Text(), "postgresql")
    ),
    "unknown-kind": switching(ARRAY(Integer), lambda _dialect: None),
    "declared-converter": switching(_Converting(20), lambda _dialect: None),
}


@pytest.mark.parametrize("type_", list(REJECTED.values()), ids=list(REJECTED))
def test_anything_else_stays_unsupported(type_: TypeEngine[Any]) -> None:
    spec = _spec(type_)
    assert (spec.type, spec.readonly) == ("unsupported", True)
    assert base_type(type_) is None
    assert not is_text(Column("value", type_))


def test_a_failing_probe_is_logged_without_the_exception(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        assert base_type(FailsOnOracle()) is None
    [record] = [r for r in caplog.records if "load_dialect_impl" in r.getMessage()]
    assert record.levelno == logging.DEBUG
    assert record.name.startswith("faststudio")
    message = record.getMessage()
    assert "FailsOnOracle" in message
    assert "oracle" in message
    assert "NotImplementedError" in message
    assert "not on Oracle" not in message  # never the exception's text
    assert record.exc_info is None
    assert record.args is not None
    assert not any(isinstance(arg, BaseException) for arg in record.args)


def test_the_probe_covers_drivers_versions_and_flags() -> None:
    dialects = _columns._probe_dialects()
    assert dialects is not None
    assert {d.name for d in dialects} >= _BUILT_IN | {"default"}
    assert {"asyncpg", "psycopg2", "aiomysql", "pymysql", "aiosqlite", "pysqlite"} <= {
        d.driver for d in dialects
    }
    assert {True, False} <= {bool(d.is_async) for d in dialects}
    assert {True, False} <= {bool(getattr(d, "is_mariadb", False)) for d in dialects}
    assert {None, (0,), (999,)} <= {d.server_version_info for d in dialects}


def test_without_a_backend_every_override_stays_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a backend's dialects cannot be loaded (e.g. SQLAlchemy without greenlet), fail closed."""
    real_load = registry.load

    def no_mssql(name: str) -> Any:
        if name.startswith("mssql"):
            raise ImportError(name)
        return real_load(name)

    _columns._probe_dialects.cache_clear()
    monkeypatch.setattr(registry, "load", no_mssql)
    try:
        type_ = PortableString(40)
        assert base_type(type_) is None
        assert _spec(type_).type == "unsupported"
    finally:
        monkeypatch.undo()
        _columns._probe_dialects.cache_clear()
    assert _spec(PortableString(40)).type == "string"


def test_a_driver_that_cannot_be_loaded_is_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    real_load = registry.load

    def no_asyncpg(name: str) -> Any:
        if name == "postgresql.asyncpg":
            raise ImportError(name)
        return real_load(name)

    _columns._probe_dialects.cache_clear()
    monkeypatch.setattr(registry, "load", no_asyncpg)
    try:
        dialects = _columns._probe_dialects()
        assert dialects is not None
        assert "asyncpg" not in {d.driver for d in dialects}
        assert "psycopg2" in {d.driver for d in dialects}
    finally:
        monkeypatch.undo()
        _columns._probe_dialects.cache_clear()


def _shipped_drivers(backend: str) -> set[str]:
    """Registry names of the drivers this SQLAlchemy ships for `backend`.

    A module of ``sqlalchemy.dialects.<backend>`` with a ``dialect`` is the
    driver of that name; one with a ``dialect_async`` also ships
    ``<name>_async`` (psycopg, oracledb). ``base.dialect`` is the backend's
    default driver, set by the package, so ``base`` is not a driver.
    """
    package = importlib.import_module(f"sqlalchemy.dialects.{backend}")
    names: set[str] = set()
    for info in pkgutil.iter_modules(package.__path__):
        if info.name == "base":
            continue
        module = importlib.import_module(f"{package.__name__}.{info.name}")
        for attribute, name in (("dialect", info.name), ("dialect_async", f"{info.name}_async")):
            value = getattr(module, attribute, None)
            if isinstance(value, type) and issubclass(value, Dialect):
                names.add(name)
    return names


@pytest.mark.parametrize("backend", ["sqlite", "postgresql", "mysql", "mssql", "oracle"])
def test_every_driver_sqlalchemy_ships_is_probed(backend: str) -> None:
    """A new driver (2.1's ``mssql.mssqlpython``) must not be missed by the probe."""
    shipped = _shipped_drivers(backend)
    listed = set(_columns._DRIVERS[backend])
    assert shipped <= listed, f"add {sorted(shipped - listed)} to _columns._DRIVERS"
    for name in listed - shipped:  # listed for another SQLAlchemy version: not loadable here
        assert _columns._dialect_class(f"{backend}.{name}") is None, name


def test_mariadb_uses_the_mysql_drivers() -> None:
    assert _columns._DRIVERS["mariadb"] == _columns._DRIVERS["mysql"]


def test_a_skipped_driver_is_logged_without_the_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    real_load = registry.load

    def no_asyncpg(name: str) -> Any:
        if name == "postgresql.asyncpg":
            msg = "secret detail"
            raise ImportError(msg)
        return real_load(name)

    monkeypatch.setattr(registry, "load", no_asyncpg)
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        assert _columns._dialect_class("postgresql.asyncpg") is None
    [record] = [r for r in caplog.records if "postgresql.asyncpg" in r.getMessage()]
    assert record.levelno == logging.DEBUG
    assert "ImportError" in record.getMessage()
    assert "secret detail" not in record.getMessage()
    assert record.exc_info is None


def _refusing_construction(monkeypatch: pytest.MonkeyPatch, refused: str) -> None:
    """Make every dialect class whose ``backend.driver`` starts with `refused` raise on init."""
    real_load = registry.load

    def load(name: str) -> Any:
        cls = real_load(name)
        if not name.startswith(refused):
            return cls

        class Broken(cls):  # type: ignore[misc,valid-type]
            def __init__(self, *args: Any, **kw: Any) -> None:
                msg = "cannot create this dialect here"
                raise RuntimeError(msg)

        return Broken

    monkeypatch.setattr(registry, "load", load)


def test_a_driver_whose_dialect_cannot_be_created_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _columns._probe_dialects.cache_clear()
    _refusing_construction(monkeypatch, "postgresql.asyncpg")
    try:
        dialects = _columns._probe_dialects()
        assert dialects is not None
        assert "asyncpg" not in {d.driver for d in dialects}
        assert "psycopg2" in {d.driver for d in dialects}
    finally:
        monkeypatch.undo()
        _columns._probe_dialects.cache_clear()


def test_a_dialect_that_cannot_be_created_is_logged_without_the_exception(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _refusing_construction(monkeypatch, "postgresql.asyncpg")
    cls = _columns._dialect_class("postgresql.asyncpg")
    assert cls is not None
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        assert not _columns._constructible(cls)
    [record] = [r for r in caplog.records if "cannot be created" in r.getMessage()]
    assert record.levelno == logging.DEBUG
    assert "RuntimeError" in record.getMessage()
    assert "cannot create this dialect here" not in record.getMessage()
    assert record.exc_info is None


def test_a_backend_whose_dialects_cannot_be_created_fails_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``register()`` never crashes on it: the column is read-only instead."""
    _columns._probe_dialects.cache_clear()
    _refusing_construction(monkeypatch, "oracle")
    try:
        type_ = PortableString(40)
        assert base_type(type_) is None
        assert _spec(type_).type == "unsupported"
    finally:
        monkeypatch.undo()
        _columns._probe_dialects.cache_clear()
    assert _spec(PortableString(40)).type == "string"


class UnhashableString(PortableString):
    """Defines ``__eq__`` without ``__hash__``: cannot be a cache key."""

    def __eq__(self, other: object) -> bool:
        return isinstance(other, UnhashableString) and other.length == self.length

    __hash__ = None  # type: ignore[assignment]


def test_an_unhashable_type_is_still_classified() -> None:
    spec = _spec(UnhashableString(30))
    assert (spec.type, spec.max_length) == ("string", 30)
