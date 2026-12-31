"""Build :class:`FieldSpec` descriptions of mapped columns."""

from __future__ import annotations

import enum
import math
import re
import unicodedata
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, TypeAlias, TypeGuard

from sqlalchemy import (
    BigInteger,
    Column,
    ColumnDefault,
    Computed,
    DateTime,
    DefaultClause,
    Enum,
    FetchedValue,
    Identity,
    Numeric,
    SmallInteger,
    String,
)
from sqlalchemy import Sequence as DbSequence
from sqlalchemy.types import TypeDecorator

from faststudio.exceptions import ConfigurationError
from faststudio.fields import FieldAdapter
from faststudio.introspection._columns import base_type
from faststudio.introspection._types import FieldType, foreign_key_target, value_type
from faststudio.storage import Upload

JsonValue: TypeAlias = "str | int | float | bool | list[JsonValue] | dict[str, JsonValue] | None"

_ACRONYMS = {"id": "ID", "uuid": "UUID", "url": "URL", "ip": "IP", "api": "API", "json": "JSON"}
# Whole '_'-separated name segments only, so "passenger_count" or "hashtag" do not match.
_SENSITIVE = re.compile(
    r"(?:^|_)(?:pass(?:word|wd)?|pwd|hash(?:ed)?|secret|token|api_?key|salt|otp)(?:_|$)",
    re.IGNORECASE,
)
# Portable integer ranges (the narrowest common SQL definition of each type).
_INT_RANGES: tuple[tuple[type[Any], int, int], ...] = (
    (SmallInteger, -(2**15), 2**15 - 1),
    (BigInteger, -(2**63), 2**63 - 1),
)
_INT_DEFAULT_RANGE = (-(2**31), 2**31 - 1)
#: Longest help text in `/meta`: a `ModelAdmin.help_texts` entry (refused beyond
#: it at `register()`) or a column comment (cut to it, see `comment_help_text`).
MAX_HELP_TEXT_LENGTH = 500
#: Control, invisible formatting (bidi overrides, zero-width) and lone surrogates.
_UNSAFE_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})
#: What a `Numeric` without a precision stores, by dialect name, where that is
#: not unconstrained: SQLAlchemy creates it as plain `NUMERIC` (dropping any
#: scale), and MySQL and MariaDB make that `DECIMAL(10,0)` (#179).
_UNCONSTRAINED_NUMERIC: Mapping[str, tuple[int, int]] = {"mysql": (10, 0), "mariadb": (10, 0)}


@dataclass(frozen=True, slots=True)
class Choice:
    """One allowed value of an enum field: wire ``value`` and display ``label``."""

    value: str
    label: str


@dataclass(frozen=True, slots=True)
class Relation:
    """Many-to-one foreign key to a primary key. ``value_type`` is the FK column's own type."""

    target: Column[Any] = field(compare=False)
    value_type: FieldType


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Everything FastStudio knows about one visible field of a model.

    ``readonly`` fields are never accepted on create or update. ``create_only``
    fields (natural primary keys) are accepted on create and never on update.
    """

    name: str
    label: str
    type: FieldType
    nullable: bool
    required: bool
    readonly: bool
    create_only: bool
    primary_key: bool
    default: JsonValue
    has_default: bool
    max_length: int | None
    min_value: int | None
    max_value: int | None
    choices: tuple[Choice, ...] | None
    relation: Relation | None
    timezone: bool | None
    precision: int | None
    scale: int | None
    help_text: str | None
    column: Column[Any] = field(repr=False, compare=False)
    #: The `faststudio.fields.FieldAdapter` that maps this column (ADR-0019), if any.
    adapter: FieldAdapter | None = field(default=None, repr=False, compare=False)
    #: `ModelAdmin.widgets` choice, validated against `type`; None is the default.
    widget: str | None = None
    #: `ModelAdmin.uploads` (ADR-0023): set exactly when `type` is `file` or `image`.
    upload: Upload | None = None
    #: What the column stores, for the exact-fit check (`query._keys.fits_numeric`)
    #: only: the declared ``precision`` and ``scale`` (the default), except
    #: `(10, 0)` for a `Numeric` without a precision on MySQL and MariaDB
    #: (`numeric_bounds`, #179). Never published: `/meta` keeps the declared ones.
    stored_precision: int | None = None
    stored_scale: int | None = None

    def __post_init__(self) -> None:
        """Default the stored bounds to the declared ones (never looser than them)."""
        if self.stored_precision is None and self.stored_scale is None:
            object.__setattr__(self, "stored_precision", self.precision)
            object.__setattr__(self, "stored_scale", self.scale)


def build_field_spec(
    key: str,
    column: Column[Any],
    *,
    label: str | None,
    readonly: bool,
    siblings: Sequence[Column[Any]] = (),
    managed: bool = False,
    adapters: Sequence[FieldAdapter] = (),
    primary_key: bool | None = None,
    dialect: Callable[[], str | None] | None = None,
) -> FieldSpec:
    """Describe ``column`` mapped at attribute ``key``.

    Args:
        key: Mapped attribute name.
        column: The table's own column object.
        label: Explicit display label (``column_labels``), else humanized.
        readonly: Listed in ``readonly_fields``.
        siblings: Other columns of the same attribute (joined-table inheritance
            maps the primary key to the subclass and parent columns; the join
            foreign key is not a relation).
        managed: The mapper maintains the value (polymorphic discriminator,
            ``version_id_col``).
        adapters: `Admin(field_adapters=...)`; never applied to key columns.
        primary_key: The column is one of the mapper's key columns. The mapper may
            declare a key the table does not flag (`__mapper_args__["primary_key"]`);
            ``None`` falls back to the column's own flag.
        dialect: Returns the dialect name of the model's engine, or None if it
            is unknown. Called only for a decimal without a precision, whose
            stored precision depends on it (`numeric_bounds`); it sets only
            the stored bounds, never the published ``precision``/``scale``.

    """
    for fk in column.foreign_keys:
        # Resolve first: an FK column without an explicit type takes its type from
        # the target, and a missing target table must fail loudly (NoReferenceError).
        _ = fk.column
    is_key = column.primary_key if primary_key is None else primary_key
    all_columns = [column, *siblings]
    generated = managed or is_generated(all_columns)
    adapter = matching_adapter(column, adapters)
    if adapter is not None:
        return _adapted_spec(
            key,
            column,
            adapter,
            label=label,
            readonly=readonly or generated,
            siblings=siblings,
            managed=managed,
        )
    own_type = value_type(column)
    target = foreign_key_target(column) if own_type != "unsupported" else None
    if target is not None and any(target is c for c in all_columns):
        target = None  # inheritance join to the parent table, not a relation
    field_type: FieldType = "foreign_key" if target is not None else own_type
    unsupported = own_type == "unsupported"
    has_default = column.default is not None or column.server_default is not None
    natural_pk = is_key and not generated and not has_default
    create_only = natural_pk and not readonly and not unsupported
    readonly = readonly or generated or unsupported or (is_key and not create_only)
    required = is_required_column(column, siblings, managed=managed) and not readonly
    type_ = base_type(column.type)
    publish_default = not unsupported and not looks_sensitive(key)
    min_value, max_value = int_range(type_) if own_type == "integer" else (None, None)
    precision, scale = (
        (type_.precision, type_.scale)
        if own_type == "decimal" and isinstance(type_, Numeric)
        else (None, None)
    )
    stored_precision, stored_scale = (
        numeric_bounds(type_, dialect)
        if own_type == "decimal" and isinstance(type_, Numeric)
        else (None, None)
    )
    return FieldSpec(
        name=key,
        label=label or humanize(key, strip_id=target is not None),
        type=field_type,
        nullable=bool(column.nullable),
        required=required,
        readonly=readonly,
        create_only=create_only,
        primary_key=is_key,
        default=_scalar_default(column.default, own_type) if publish_default else None,
        has_default=has_default,
        max_length=type_.length if own_type == "string" and isinstance(type_, String) else None,
        min_value=min_value,
        max_value=max_value,
        choices=enum_choices(type_) if field_type == "enum" else None,
        relation=Relation(target, own_type) if target is not None else None,
        timezone=bool(type_.timezone)
        if own_type == "datetime" and isinstance(type_, DateTime)
        else None,
        precision=precision,
        scale=scale,
        help_text=comment_help_text(column.comment),
        column=column,
        stored_precision=stored_precision,
        stored_scale=stored_scale,
    )


def numeric_bounds(
    type_: Numeric[Any], dialect: Callable[[], str | None] | None
) -> tuple[int | None, int | None]:
    """Return the precision and scale a `Numeric` column stores on the model's database.

    The declared ones, except for a `Numeric` without a precision on MySQL
    and MariaDB: SQLAlchemy creates it as plain `NUMERIC`, which they store
    as `DECIMAL(10,0)` (#179). Only the exact-fit check uses the result
    (`FieldSpec.stored_precision`, `FieldSpec.stored_scale`), so there a
    fraction or an eleventh integer digit is a `value_error` instead of
    being rounded or refused by the database; `/meta` and Pydantic's own
    digit checks keep the declared bounds. Elsewhere, and when the dialect
    is unknown, such a column stays unconstrained.
    """
    if type_.precision is None and dialect is not None:
        stored = _UNCONSTRAINED_NUMERIC.get(dialect() or "")
        if stored is not None:
            return stored
    return type_.precision, type_.scale


def comment_help_text(comment: str | None) -> str | None:
    """Return a column comment as help text: cleaned, at most `MAX_HELP_TEXT_LENGTH` chars.

    The comment comes from the host's schema, which may be shared with other
    tools, so it is cleaned rather than refused at startup (unlike
    ``help_texts``). Whitespace control characters (line breaks, tabs) become
    spaces; other control and formatting characters and lone surrogates are
    dropped, so `/meta` can be encoded and the text cannot reorder what the
    admin reads. An empty result is ``None``.
    """
    if not comment:
        return None
    kept: list[str] = []
    for ch in comment:
        if unicodedata.category(ch) not in _UNSAFE_CATEGORIES:
            kept.append(ch)
        elif ch.isspace():  # a line break or tab: keep the words apart
            kept.append(" ")
    text = "".join(kept).strip()[:MAX_HELP_TEXT_LENGTH].rstrip()
    return text or None


def matching_adapter(column: Column[Any], adapters: Sequence[FieldAdapter]) -> FieldAdapter | None:
    """Return the adapter for the column's type, or None (ADR-0019 §1, §3-4).

    The nearest `match` in the type's MRO decides. If its `accepts` refuses
    the column, the column keeps its built-in mapping (no less specific
    adapter is tried). Key columns (primary or foreign) always keep the
    built-in mapping: keys flow through URLs, labels and link tables that an
    adapter cannot reach.
    """
    if not adapters or column.primary_key or column.foreign_keys:
        return None
    by_class = {adapter.match: adapter for adapter in adapters}
    for cls in type(column.type).__mro__:
        found = by_class.get(cls)
        if found is not None:
            return found if _accepts(found, column) else None
    return None


def _accepts(adapter: FieldAdapter, column: Column[Any]) -> bool:
    if adapter.accepts is None:
        return True
    try:
        answer: object = adapter.accepts(column.type)
    except Exception as exc:
        msg = f"FieldAdapter.accepts failed on column {column.name!r}: {type(exc).__name__}."
        raise ConfigurationError(msg) from exc
    if not isinstance(answer, bool):
        msg = f"FieldAdapter.accepts must return a bool (column {column.name!r})."
        raise ConfigurationError(msg)
    return answer


def _adapted_spec(
    key: str,
    column: Column[Any],
    adapter: FieldAdapter,
    *,
    label: str | None,
    readonly: bool,
    siblings: Sequence[Column[Any]],
    managed: bool,
) -> FieldSpec:
    """Describe a column mapped by an adapter: never a key, so never a relation."""
    choices = (
        tuple(Choice(value, text) for value, text in adapter.choices)
        if adapter.choices is not None
        else None
    )
    return FieldSpec(
        name=key,
        label=label or humanize(key),
        type=adapter.field_type,
        nullable=bool(column.nullable),
        required=is_required_column(column, siblings, managed=managed) and not readonly,
        readonly=readonly,
        create_only=False,
        primary_key=False,
        default=None,  # a Python default would need to_wire; the server applies it
        has_default=column.default is not None or column.server_default is not None,
        max_length=_adapted_length(column, adapter),
        min_value=adapter.min_value,
        max_value=adapter.max_value,
        choices=choices,
        relation=None,
        # Adapted datetimes are naive on the wire (the strict validator refuses offsets).
        timezone=False if adapter.field_type == "datetime" else None,
        precision=None,
        scale=None,
        help_text=comment_help_text(column.comment),
        column=column,
        adapter=adapter,
    )


def _adapted_length(column: Column[Any], adapter: FieldAdapter) -> int | None:
    """Return the stricter of the adapter's and the column's own length (string, text)."""
    if adapter.field_type not in {"string", "text"}:
        return adapter.max_length
    storage: object = column.type
    while isinstance(storage, TypeDecorator):  # the stored type, also under a converting one
        storage = storage.impl_instance
    own = getattr(storage, "length", None)
    limits = [n for n in (adapter.max_length, own) if isinstance(n, int)]
    return min(limits) if limits else None


def is_generated(columns: Sequence[Column[Any]]) -> bool:
    """Return True if the database or SQLAlchemy maintains the value.

    Covers autoincrement keys, ``Identity``, ``Computed``, ``Sequence``
    defaults, trigger-filled server defaults (``FetchedValue``) and columns
    with ``onupdate``/``server_onupdate`` (e.g. ``updated_at``).
    """
    for column in columns:
        table = getattr(column, "table", None)
        if table is not None and table.autoincrement_column is column:
            return True
        if isinstance(column.identity, Identity) or isinstance(column.computed, Computed):
            return True
        if isinstance(column.default, DbSequence):
            return True
        server_default = column.server_default
        if isinstance(server_default, FetchedValue) and not isinstance(
            server_default, DefaultClause
        ):
            return True
        if column.onupdate is not None or column.server_onupdate is not None:
            return True
    return False


def is_required_column(
    column: Column[Any], siblings: Sequence[Column[Any]] = (), *, managed: bool = False
) -> bool:
    """Return True if inserts fail unless the client supplies a value for ``column``."""
    has_default = column.default is not None or column.server_default is not None
    generated = managed or is_generated([column, *siblings])
    return not column.nullable and not has_default and not generated


def looks_sensitive(name: str) -> bool:
    """Match sensitive words as whole segments of snake_case or camelCase names."""
    snake = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", name)
    return bool(_SENSITIVE.search(snake))


def humanize(name: str, *, strip_id: bool = False) -> str:
    """``created_at`` -> ``Created at``; ``team_id`` (a relation) -> ``Team``."""
    if strip_id and name.endswith("_id") and len(name) > len("_id"):
        name = name[: -len("_id")]
    words = [w for w in name.split("_") if w]
    if not words:
        return name
    out = [_ACRONYMS.get(w.lower(), w.lower()) for w in words]
    first = out[0]
    out[0] = first if first.isupper() else first[:1].upper() + first[1:]
    return " ".join(out)


#: Digits on either side of the point that `decimal_text` writes out in full
#: (PostgreSQL's largest declared numeric precision).
MAX_PLAIN_DIGITS = 1000


def decimal_text(number: Decimal) -> str:
    """Write a finite decimal in plain positional notation: ``Decimal('1E+4')`` -> ``"10000"``.

    ``str()`` keeps a positive exponent, and asyncpg returns one for
    PostgreSQL ``numeric`` values that end in zero groups (#144). The digits
    after the point are kept as given (``"1.10"``, ``"0.00"``). Past
    `MAX_PLAIN_DIGITS` on either side of the point the short ``str()`` form
    is kept, so a value like ``1E+999999999`` cannot become a gigabyte of text.
    """
    exponent = number.as_tuple().exponent
    if (
        not isinstance(exponent, int)  # NaN or infinity; callers send null instead
        or number.adjusted() >= MAX_PLAIN_DIGITS
        or exponent < -MAX_PLAIN_DIGITS
    ):
        return str(number)  # bounded: positional text grows with the exponent
    return format(number, "f")


def json_default(value: object, field_type: FieldType | None = None) -> JsonValue:
    """Convert a Python default to its wire form, or ``None`` if it has none.

    ``decimal`` fields are always strings on the wire, so numeric defaults on
    them are converted (``1.5`` -> ``"1.5"``).
    """
    is_number = isinstance(value, int | float | Decimal) and not isinstance(value, bool)
    if is_number and field_type == "float":
        number = float(value)  # type: ignore[arg-type]  # narrowed by is_number
        return number if math.isfinite(number) else None
    if is_number and (field_type == "decimal" or isinstance(value, Decimal)):
        decimal = Decimal(str(value))
        return decimal_text(decimal) if decimal.is_finite() else None
    if isinstance(value, enum.Enum):
        return value.name
    if isinstance(value, datetime | date | time | uuid.UUID):
        return str(value) if isinstance(value, uuid.UUID) else value.isoformat()
    return value if is_plain_json(value) else None


def is_plain_json(value: object) -> TypeGuard[JsonValue]:
    """Return True for values JSON can represent exactly (no NaN/inf, str keys)."""
    if value is None or isinstance(value, str | bool | int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, list):
        return all(is_plain_json(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and is_plain_json(v) for k, v in value.items())
    return False


def _scalar_default(default: object, field_type: FieldType) -> JsonValue:
    if isinstance(default, ColumnDefault) and default.is_scalar:
        return json_default(default.arg, field_type)
    return None


def int_range(type_: object) -> tuple[int, int]:
    """Return the portable range of an integer column type (the bounds of its field spec)."""
    for cls, low, high in _INT_RANGES:
        if isinstance(type_, cls):
            return low, high
    return _INT_DEFAULT_RANGE


def enum_choices(type_: object) -> tuple[Choice, ...]:
    """Return the choices of an ``Enum`` column type: member names, humanized labels.

    Also used for the write schema of an Enum-typed foreign key (#172), whose
    `FieldSpec.choices` stay ``None`` because its field type is ``foreign_key``.
    """
    if not isinstance(type_, Enum):  # pragma: no cover - guarded by the callers
        return ()
    if type_.enum_class is not None:
        names = [member.name for member in type_.enum_class]
    else:
        names = list(type_.enums)
    return tuple(Choice(name, humanize(name)) for name in names)
