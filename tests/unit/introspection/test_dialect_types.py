"""`TypeDecorator`s that override `load_dialect_impl` (M61).

Such a type is classified by its declared ``impl`` only when it loads the same
kind of type on every built-in dialect (and on a dialect it does not know).
That is the shape of SQLModel's ``AutoString`` (a ``VARCHAR(255)`` on MySQL and
MariaDB, the declared ``String`` elsewhere), reproduced here without SQLModel.
Anything else stays fail-closed: ``unsupported`` and read-only.
"""

from __future__ import annotations

import builtins
from typing import Any

import pytest
from sqlalchemy import ARRAY, BigInteger, Column, Integer, String, Text
from sqlalchemy.engine import Dialect
from sqlalchemy.types import TypeDecorator, TypeEngine

from faststudio.introspection import _columns
from faststudio.introspection._columns import base_type, is_text
from faststudio.introspection._fields import build_field_spec

_BUILT_IN = {"sqlite", "postgresql", "mysql", "mariadb", "mssql", "oracle"}


class PortableString(TypeDecorator[str]):
    """A longer ``VARCHAR`` on MySQL and MariaDB when no length is given."""

    impl = String
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        impl = self.impl_instance
        if (
            isinstance(impl, String)
            and impl.length is None
            and dialect.name
            in {
                "mysql",
                "mariadb",
            }
        ):
            return dialect.type_descriptor(String(255))
        return super().load_dialect_impl(dialect)


class WideInteger(TypeDecorator[int]):
    """A ``BIGINT`` on PostgreSQL: still an integer everywhere."""

    impl = Integer
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "postgresql":
            return dialect.type_descriptor(BigInteger())
        return super().load_dialect_impl(dialect)


class TextOnMariaDB(TypeDecorator[str]):
    """A different kind of type on one dialect only: MariaDB must be probed too."""

    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "mariadb":
            return dialect.type_descriptor(Text())
        return super().load_dialect_impl(dialect)


class IntegerElsewhere(TypeDecorator[str]):
    """A string on the built-in dialects, an integer on any other one."""

    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name in _BUILT_IN:
            return super().load_dialect_impl(dialect)
        return dialect.type_descriptor(Integer())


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


class LoadsADecorator(TypeDecorator[str]):
    """Loads another `TypeDecorator`: never followed (SQLAlchemy expects a plain type)."""

    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        return Inner()


class LoadsAConverter(TypeDecorator[str]):
    """Loads a built-in subclass that converts values: fail closed."""

    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        return _Converting(20)


class LoadsAVariant(TypeDecorator[str]):
    """Loads a type that is itself dialect-dependent (``with_variant``): fail closed."""

    impl = String(20)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        return String(20).with_variant(Text(), "postgresql")


class ArrayOnPostgres(TypeDecorator[list[int]]):
    """Declares a kind FastStudio does not classify: never relaxed."""

    impl = ARRAY(Integer)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        return super().load_dialect_impl(dialect)


class _Converting(String):
    def bind_processor(self, dialect: Dialect) -> Any:
        return lambda value: value


def _spec(type_: TypeEngine[Any]) -> Any:
    return build_field_spec("value", Column("value", type_), label=None, readonly=False)


@pytest.mark.parametrize(
    ("type_", "max_length"), [(PortableString(), None), (PortableString(40), 40)]
)
def test_a_string_on_every_dialect_is_a_string(type_: TypeEngine[Any], max_length: int) -> None:
    spec = _spec(type_)
    assert (spec.type, spec.readonly, spec.max_length) == ("string", False, max_length)
    assert is_text(Column("value", type_))  # searchable


def test_the_declared_impl_decides_within_one_kind() -> None:
    spec = _spec(WideInteger())
    assert (spec.type, spec.readonly) == ("integer", False)
    assert spec.max_value == 2**31 - 1  # the declared Integer, the narrower range
    assert type(base_type(WideInteger())) is Integer


@pytest.mark.parametrize(
    "type_",
    [
        TextOnMariaDB(),
        IntegerElsewhere(),
        FailsOnOracle(),
        LoadsADecorator(),
        LoadsAConverter(),
        LoadsAVariant(),
        ArrayOnPostgres(),
    ],
    ids=lambda t: type(t).__name__,
)
def test_anything_else_stays_unsupported(type_: TypeEngine[Any]) -> None:
    spec = _spec(type_)
    assert (spec.type, spec.readonly) == ("unsupported", True)
    assert base_type(type_) is None
    assert not is_text(Column("value", type_))


def test_without_the_probe_dialects_every_override_stays_unsupported(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If a dialect cannot be imported (e.g. SQLAlchemy without greenlet), fail closed."""
    real_import = builtins.__import__

    def no_mssql(name: str, *args: Any, **kwargs: Any) -> Any:
        if name.startswith("sqlalchemy.dialects.mssql"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    _columns._probe_dialects.cache_clear()
    monkeypatch.setattr(builtins, "__import__", no_mssql)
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
