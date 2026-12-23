"""Low-level helpers to read mapped columns from a SQLAlchemy mapper."""

from __future__ import annotations

import functools
import logging
import threading
import weakref
from collections.abc import Mapping
from typing import Any, cast

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    Integer,
    Numeric,
    String,
    Time,
    Uuid,
)
from sqlalchemy.dialects import registry
from sqlalchemy.engine import Dialect
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.orm import Mapper
from sqlalchemy.types import TypeDecorator, TypeEngine

logger = logging.getLogger("faststudio.introspection")


def mapped_columns(mapper: Mapper[Any]) -> dict[str, Column[Any]]:
    """Return ``{attribute key: Column}`` for the mapper's own column attributes.

    For each column attribute, the column on the mapper's local table is used
    (joined-table inheritance maps the primary key to several columns), falling
    back to any column of the mapper's tables. Attributes backed only by
    SQL expressions or by columns of unrelated tables are not fields.
    Declaration order is preserved.
    """
    own_tables = {id(table) for table in mapper.tables}
    result: dict[str, Column[Any]] = {}
    for prop in mapper.column_attrs:
        columns = [canonical_column(c) for c in prop.columns if isinstance(c, Column)]
        local = [c for c in columns if c.table is mapper.local_table]
        own = [c for c in columns if id(c.table) in own_tables]
        chosen = next(iter(local or own), None)
        if chosen is not None:
            result[prop.key] = chosen
    return result


def canonical_column(column: Column[Any]) -> Column[Any]:
    """Return the table's own ``Column`` object.

    ``column_property(Model.attr)`` stores an *annotated copy* of the column, a
    different object from ``Model.__table__.c.attr``. Identity comparisons (for
    example "is this attribute an alias of an excluded column?") are only sound
    on the canonical object.
    """
    table_columns = getattr(column.table, "c", None)
    canonical = table_columns.get(column.key) if table_columns is not None else None
    return canonical if isinstance(canonical, Column) else column


# Hooks through which a type can transform values on the way to or from the
# database. Overriding any of them means the Python type may differ from the
# storage type, so the column cannot be classified by its base type.
_VALUE_HOOKS = (
    "process_bind_param",
    "process_result_value",
    "bind_processor",
    "result_processor",
    "bind_expression",
    "column_expression",
)


def _builtin_base(cls: type[Any]) -> type[Any]:
    """Return the nearest SQLAlchemy-defined class in ``cls``'s MRO."""
    return next(k for k in cls.__mro__ if k.__module__.startswith("sqlalchemy."))


def _converts_values(type_: TypeEngine[Any]) -> bool:
    cls = type(type_)
    base = TypeDecorator if isinstance(type_, TypeDecorator) else _builtin_base(cls)
    return any(getattr(cls, hook, None) is not getattr(base, hook, None) for hook in _VALUE_HOOKS)


#: What a ``load_dialect_impl`` override must keep on every probed dialect, per
#: declared class (subclasses first): the loaded type must be exactly the declared
#: class, with these parameters equal. They are the parameters FastStudio reads
#: for validation, choices, conversion and the published flags. A string's length
#: alone may differ (`_narrowed`). Classes not listed fail closed.
_KEPT: tuple[tuple[type[TypeEngine[Any]], tuple[str, ...]], ...] = (
    (Enum, ("enums", "enum_class", "native_enum", "values_callable", "length")),
    (String, ("collation",)),
    (DateTime, ("timezone",)),
    (Time, ("timezone",)),
    (Numeric, ("asdecimal", "precision", "scale", "decimal_return_scale")),
    (Uuid, ("as_uuid", "native_uuid")),
    (JSON, ("none_as_null",)),
    (Integer, ()),
    (Boolean, ()),
    (Date, ()),
)

_MYSQL_DRIVERS = (
    "mysqldb",
    "pymysql",
    "aiomysql",
    "asyncmy",
    "mysqlconnector",
    "mariadbconnector",
    "cymysql",
    "pyodbc",
)
#: Every driver SQLAlchemy 2.0 and 2.1 register for the built-in backends.
_DRIVERS: Mapping[str, tuple[str, ...]] = {
    "sqlite": ("pysqlite", "aiosqlite", "pysqlcipher"),
    "postgresql": ("psycopg2", "psycopg", "psycopg_async", "asyncpg", "pg8000", "psycopg2cffi"),
    "mysql": _MYSQL_DRIVERS,
    "mariadb": _MYSQL_DRIVERS,
    "mssql": ("pyodbc", "pymssql", "aioodbc", "mssqlpython"),
    "oracle": ("cx_oracle", "oracledb", "oracledb_async"),
}
#: Server versions each dialect is probed at: unknown, the oldest and the newest.
_SERVER_VERSIONS: tuple[tuple[int, ...] | None, ...] = (None, (0,), (999,))
_ABSENT = object()


def _kept(type_: TypeEngine[Any]) -> tuple[str, ...] | None:
    return next((names for cls, names in _KEPT if isinstance(type_, cls)), None)


def _dialect_class(name: str) -> type[Dialect] | None:
    """Return the registered dialect class ``backend.driver``, or None if it cannot load."""
    try:
        loaded: object = registry.load(name)
    except Exception as exc:  # missing module or its imports (e.g. without greenlet)
        # The driver and the exception's class only, never its message.
        logger.debug("dialect %s cannot be loaded (%s); not probed", name, type(exc).__name__)
        return None
    cls = loaded if isinstance(loaded, type) else type(loaded)
    return cls if issubclass(cls, DefaultDialect) else None


def _constructible(cls: type[Dialect]) -> bool:
    """Whether `cls()` works here; a dialect that cannot be created is skipped."""
    try:
        cls()
    except Exception as exc:  # any failure: skip it, never crash `register()`
        logger.debug(
            "dialect %s.%s cannot be created (%s); not probed",
            getattr(cls, "name", "?"),
            getattr(cls, "driver", "?"),
            type(exc).__name__,
        )
        return False
    return True


@functools.cache
def _probe_dialects() -> tuple[Dialect, ...] | None:
    """Every driver's dialect of each built-in backend, plus a generic dialect.

    Each at every `_SERVER_VERSIONS` entry, so an override branching on the
    backend, the driver, ``is_async``, ``is_mariadb`` or a server version
    threshold is seen. Creating a dialect imports no DBAPI; dialect modules are
    loaded on first use only, because some import their async driver's
    greenlet support (`import faststudio` must not). A driver whose dialect
    cannot be loaded is skipped; a backend with none fails closed (None).
    """
    classes: list[type[Dialect]] = []
    for backend, drivers in _DRIVERS.items():
        found = [
            c
            for c in (_dialect_class(f"{backend}.{d}") for d in drivers)
            if c is not None and _constructible(c)
        ]
        if not found:
            return None
        classes.extend(found)
    dialects: list[Dialect] = []
    for version in _SERVER_VERSIONS:
        for cls in classes:
            dialect = cls()
            dialect.server_version_info = version
            dialects.append(dialect)
        generic = DefaultDialect()
        generic.driver = "default"
        generic.server_version_info = version
        dialects.append(generic)
    return tuple(dialects)


#: `_effective_impl` results per type instance (`base_type` also runs per request).
_VERDICTS: weakref.WeakKeyDictionary[TypeDecorator[Any], TypeEngine[Any] | None] = (
    weakref.WeakKeyDictionary()
)
_VERDICTS_LOCK = threading.Lock()


def _effective_impl(type_: TypeDecorator[Any]) -> TypeEngine[Any] | None:
    """Return the cached `_probe` result for `type_` (uncached if it is unhashable)."""
    try:
        with _VERDICTS_LOCK:
            verdict = _VERDICTS.get(type_, _ABSENT)
    except TypeError:  # a subclass defining __eq__ without __hash__
        return _probe(type_)
    if verdict is _ABSENT:
        verdict = _probe(type_)
        with _VERDICTS_LOCK:
            _VERDICTS[type_] = verdict
    return cast("TypeEngine[Any] | None", verdict)  # _ABSENT replaced above


def _probe(type_: TypeDecorator[Any]) -> TypeEngine[Any] | None:
    """Return what `type_` stores on every probed dialect, or None if that differs.

    Not None only if, on every `_probe_dialects` dialect, ``load_dialect_impl``
    returns without raising a type of exactly the declared ``impl``'s class
    (so no ``TypeDecorator`` and no converting subclass), without variants, and
    with the `_KEPT` parameters of that class equal. The result is the
    declared ``impl``; for strings, with the smallest length any dialect
    stores (`_narrowed`). SQLModel's ``AutoString`` (a ``VARCHAR(255)`` on
    MySQL and MariaDB, the declared ``String`` elsewhere) qualifies, with
    ``max_length`` 255. The probe dialects are not connected: an override that
    reads other dialect state (connection settings, ``sql_mode``, options
    given to ``create_engine``) is not seen.
    """
    declared = base_type(type_.impl_instance)
    kept = None if declared is None else _kept(declared)
    dialects = _probe_dialects()
    if declared is None or kept is None or dialects is None:
        return None
    lengths: list[int | None] = []
    for dialect in dialects:
        try:
            loaded = type_.load_dialect_impl(dialect)
        except Exception as exc:  # any failure: cannot be classified
            # The type and dialect names only, never the exception or its message.
            logger.debug(
                "load_dialect_impl of %s failed on dialect %s.%s (%s); the column is unsupported",
                type(type_).__qualname__,
                dialect.name,
                getattr(dialect, "driver", None),
                type(exc).__name__,
            )
            return None
        if type(loaded) is not type(declared) or getattr(loaded, "_variant_mapping", None):
            return None
        if any(getattr(loaded, name, _ABSENT) != getattr(declared, name, _ABSENT) for name in kept):
            return None
        lengths.append(getattr(loaded, "length", None))
    return _narrowed(declared, lengths)


def _narrowed(declared: TypeEngine[Any], lengths: list[int | None]) -> TypeEngine[Any]:
    """Return `declared`, with a string's length the smallest one stored anywhere."""
    if not isinstance(declared, String) or isinstance(declared, Enum):
        return declared
    known = [n for n in (declared.length, *lengths) if n is not None]
    length = min(known, default=None)
    if length == declared.length:
        return declared
    narrowed = declared.copy()
    narrowed.length = length
    return narrowed


def base_type(type_: TypeEngine[Any]) -> TypeEngine[Any] | None:
    """Unwrap ``TypeDecorator`` layers; ``None`` if the type cannot be classified.

    Returns ``None`` (fail closed) for types whose implementation depends on the
    database dialect (``with_variant``, a ``TypeDecorator`` overriding
    ``load_dialect_impl`` that loads a different type on some dialect)
    and for types that convert values through any of ``_VALUE_HOOKS`` (custom
    ``TypeDecorator``s or direct subclasses of built-in types): their Python
    type may differ from the storage type, e.g. JSON stored as VARCHAR or
    values encrypted in SQL. A ``load_dialect_impl`` override that stores the
    same type as its ``impl`` on every probed dialect is classified by that
    ``impl`` (`_probe`), a string with the smallest length stored anywhere.
    """
    while True:
        # `_variant_mapping` is private SQLAlchemy API (checked against 2.0 and 2.1);
        # tests with `with_variant()` columns catch any change in behaviour.
        if getattr(type_, "_variant_mapping", None):
            return None
        if _converts_values(type_):
            return None
        if not isinstance(type_, TypeDecorator):
            return type_
        if type(type_).load_dialect_impl is not TypeDecorator.load_dialect_impl:
            return _effective_impl(type_)
        type_ = type_.impl_instance


def is_text(column: Column[Any]) -> bool:
    """Return True for string/text columns (not ``Enum``, which subclasses ``String``)."""
    type_ = base_type(column.type)
    return isinstance(type_, String) and not isinstance(type_, Enum)


def is_filterable(column: Column[Any]) -> bool:
    """Return True for column types ``list_filter`` supports in v0.1: boolean and enum."""
    return isinstance(base_type(column.type), Boolean | Enum)
