"""Low-level helpers to read mapped columns from a SQLAlchemy mapper."""

from __future__ import annotations

import functools
import threading
import weakref
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    Float,
    Integer,
    Interval,
    LargeBinary,
    Numeric,
    String,
    Text,
    Time,
    Uuid,
)
from sqlalchemy.engine import Dialect
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.orm import Mapper
from sqlalchemy.types import TypeDecorator, TypeEngine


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


#: Kinds of type a dialect-dependent ``TypeDecorator`` must keep on every dialect,
#: most specific first (``Enum`` and ``Text`` subclass ``String``, ``Float``
#: subclasses ``Numeric``).
_KINDS: tuple[type[TypeEngine[Any]], ...] = (
    Enum,
    Boolean,
    Text,
    String,
    Integer,
    Float,
    Numeric,
    DateTime,
    Date,
    Time,
    Interval,
    JSON,
    Uuid,
    LargeBinary,
)


def _kind(type_: TypeEngine[Any]) -> type[TypeEngine[Any]] | None:
    return next((kind for kind in _KINDS if isinstance(type_, kind)), None)


@functools.cache
def _probe_dialects() -> tuple[Dialect, ...] | None:
    """Every built-in dialect, plus a generic one standing for any other dialect.

    The driver-independent base classes: creating them imports no DBAPI. They
    are imported on first use only, because the SQL Server and Oracle
    packages also import their async drivers' modules, which need SQLAlchemy's
    greenlet support (`import faststudio` must not). None if any cannot be
    imported: every `load_dialect_impl` override then stays unsupported.
    """
    try:
        from sqlalchemy.dialects.mssql.base import MSDialect  # noqa: PLC0415
        from sqlalchemy.dialects.mysql.base import MySQLDialect  # noqa: PLC0415
        from sqlalchemy.dialects.mysql.mariadb import MariaDBDialect  # noqa: PLC0415
        from sqlalchemy.dialects.oracle.base import OracleDialect  # noqa: PLC0415
        from sqlalchemy.dialects.postgresql.base import PGDialect  # noqa: PLC0415
        from sqlalchemy.dialects.sqlite.base import SQLiteDialect  # noqa: PLC0415
    except ImportError:
        return None
    classes: tuple[type[Dialect], ...] = (
        SQLiteDialect,
        PGDialect,
        MySQLDialect,
        MariaDBDialect,
        MSDialect,
        OracleDialect,
        DefaultDialect,
    )
    return tuple(cls() for cls in classes)


#: `_same_kind_everywhere` verdicts per type instance (`base_type` also runs per request).
_VERDICTS: weakref.WeakKeyDictionary[TypeDecorator[Any], bool] = weakref.WeakKeyDictionary()
_VERDICTS_LOCK = threading.Lock()


def _same_kind_everywhere(type_: TypeDecorator[Any]) -> bool:
    """Return the cached `_probe` verdict for `type_` (uncached if it is unhashable)."""
    try:
        with _VERDICTS_LOCK:
            verdict = _VERDICTS.get(type_)
    except TypeError:  # a subclass defining __eq__ without __hash__
        return _probe(type_)
    if verdict is None:
        verdict = _probe(type_)
        with _VERDICTS_LOCK:
            _VERDICTS[type_] = verdict
    return verdict


def _probe(type_: TypeDecorator[Any]) -> bool:
    """Return True if `type_` loads the same kind of type as its ``impl`` on every dialect.

    The loaded types must be plain (no ``TypeDecorator``, no value hooks), so
    Python values have the same type everywhere; SQLModel's ``AutoString``
    (``VARCHAR(255)`` on MySQL and MariaDB, the declared ``String`` elsewhere)
    qualifies. A dialect the type does not name is covered by the generic
    dialect, so a type that special-cases only a third-party dialect is not
    detected (documented in docs/configuration.md).
    """
    declared = base_type(type_.impl_instance)
    kind = None if declared is None else _kind(declared)
    if kind is None:
        return False
    dialects = _probe_dialects()
    if dialects is None:
        return False
    for dialect in dialects:
        try:
            loaded = type_.load_dialect_impl(dialect)
        except Exception:  # any failure: cannot be classified
            return False
        if (
            isinstance(loaded, TypeDecorator)
            or getattr(loaded, "_variant_mapping", None)
            or _converts_values(loaded)
        ):
            return False
        if _kind(loaded) is not kind:
            return False
    return True


def base_type(type_: TypeEngine[Any]) -> TypeEngine[Any] | None:
    """Unwrap ``TypeDecorator`` layers; ``None`` if the type cannot be classified.

    Returns ``None`` (fail closed) for types whose implementation depends on the
    database dialect (``with_variant``, a ``TypeDecorator`` overriding
    ``load_dialect_impl`` that loads a different kind of type on some dialect)
    and for types that convert values through any of ``_VALUE_HOOKS`` (custom
    ``TypeDecorator``s or direct subclasses of built-in types): their Python
    type may differ from the storage type, e.g. JSON stored as VARCHAR or
    values encrypted in SQL. A ``load_dialect_impl`` override that keeps the
    kind of its ``impl`` on every dialect (`_same_kind_everywhere`) is
    classified by that ``impl``.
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
        overridden = type(type_).load_dialect_impl is not TypeDecorator.load_dialect_impl
        if overridden and not _same_kind_everywhere(type_):
            return None
        type_ = type_.impl_instance


def is_text(column: Column[Any]) -> bool:
    """Return True for string/text columns (not ``Enum``, which subclasses ``String``)."""
    type_ = base_type(column.type)
    return isinstance(type_, String) and not isinstance(type_, Enum)


def is_filterable(column: Column[Any]) -> bool:
    """Return True for column types ``list_filter`` supports in v0.1: boolean and enum."""
    return isinstance(base_type(column.type), Boolean | Enum)
