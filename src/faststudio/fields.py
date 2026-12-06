"""Field type adapters (ADR-0019).

An adapter makes a column type FastStudio does not know, such as an encrypted
string or a money type, editable as one of the built-in field types::

    from faststudio.fields import TIME, FieldAdapter

    MONEY = FieldAdapter(
        match=Money,                  # a TypeDecorator class
        field_type="decimal",
        to_python=lambda value: Money.from_decimal(value),
        to_wire=lambda money: str(money.amount),
    )
    admin = Admin(app, engine=engine, auth_backend=backend, field_adapters=[MONEY, TIME])

`to_python` receives the value already validated as `field_type` (a `str`,
`int`, `float`, `Decimal`, `bool`, `date`, `datetime`, `time`, `UUID`, JSON
value, or the choice's value for `enum`) and returns what the column stores;
raise `ValueError` or `TypeError` to refuse it (``422``). `to_wire` turns a
stored value into its API form (JSON). Adapters never apply to primary-key or
foreign-key columns.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import time
from typing import Any, Literal, get_args

from sqlalchemy import Time
from sqlalchemy.types import TypeEngine

from faststudio.exceptions import ConfigurationError

__all__ = ["TIME", "FieldAdapter"]

AdaptedType = Literal[
    "string",
    "text",
    "integer",
    "float",
    "decimal",
    "boolean",
    "date",
    "datetime",
    "time",
    "enum",
    "json",
    "uuid",
]
Operation = Literal["search", "filter", "order"]
_TYPES = frozenset(get_args(AdaptedType))
_OPERATIONS = frozenset(get_args(Operation))


def _positive(name: str, value: object) -> None:
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or value < 1):
        msg = f"FieldAdapter: {name} must be a positive int or None."
        raise ConfigurationError(msg)


@dataclass(frozen=True, slots=True, kw_only=True)
class FieldAdapter:
    """Map a column type to a built-in field type (ADR-0019 §1).

    Attributes:
        match: The column type class (a `TypeEngine` or `TypeDecorator`
            subclass). The most specific adapter wins.
        field_type: The wire type: ``string``, ``text``, ``integer``, ``float``,
            ``decimal``, ``boolean``, ``date``, ``datetime``, ``time``, ``enum``,
            ``json`` or ``uuid``.
        to_python: Validated wire value -> stored value.
        to_wire: Stored value -> wire value.
        max_length: Published to the UI (string/text).
        min_value: Published to the UI (integer).
        max_value: Published to the UI (integer).
        choices: ``(value, label)`` pairs; required for ``enum``.
        supports: Operations allowed in `search_fields` (string/text),
            `list_filter` (boolean or with choices) and ordering.
        accepts: Optional per-column predicate; when it returns False the
            adapter does not apply to that column.

    """

    match: type[TypeEngine[Any]]
    field_type: AdaptedType
    to_python: Callable[[Any], Any]
    to_wire: Callable[[Any], Any]
    max_length: int | None = None
    min_value: int | None = None
    max_value: int | None = None
    choices: tuple[tuple[str, str], ...] | None = None
    supports: frozenset[Operation] = field(default_factory=frozenset)
    accepts: Callable[[TypeEngine[Any]], bool] | None = None

    def __post_init__(self) -> None:
        """Validate every option up front (ConfigurationError)."""
        match: object = self.match
        if not isinstance(match, type) or not issubclass(match, TypeEngine):
            msg = "FieldAdapter: match must be a SQLAlchemy TypeEngine or TypeDecorator class."
            raise ConfigurationError(msg)
        if self.field_type not in _TYPES:
            msg = f"FieldAdapter: field_type must be one of {sorted(_TYPES)}."
            raise ConfigurationError(msg)
        for name in ("to_python", "to_wire"):
            if not callable(getattr(self, name)):
                msg = f"FieldAdapter: {name} must be callable."
                raise ConfigurationError(msg)
        accepts: object = self.accepts  # untyped callers
        if accepts is not None and not callable(accepts):
            msg = "FieldAdapter: accepts must be callable or None."
            raise ConfigurationError(msg)
        for name in ("max_length", "min_value", "max_value"):
            value: object = getattr(self, name)
            if name == "max_length":
                _positive(name, value)
            elif value is not None and (not isinstance(value, int) or isinstance(value, bool)):
                msg = f"FieldAdapter: {name} must be an int or None."
                raise ConfigurationError(msg)
        _check_applicable(self)
        object.__setattr__(self, "choices", _checked_choices(self.choices, self.field_type))
        supports: object = self.supports
        if not isinstance(supports, frozenset | set) or not supports <= _OPERATIONS:
            msg = f"FieldAdapter: supports must be a set of {sorted(_OPERATIONS)}."
            raise ConfigurationError(msg)
        object.__setattr__(self, "supports", frozenset(supports))
        if "search" in self.supports and self.field_type not in {"string", "text"}:
            msg = "FieldAdapter: search needs field_type 'string' or 'text'."
            raise ConfigurationError(msg)
        if "filter" in self.supports and self.field_type != "boolean" and self.choices is None:
            msg = "FieldAdapter: filter needs field_type 'boolean' or choices."
            raise ConfigurationError(msg)


def _check_applicable(adapter: FieldAdapter) -> None:
    """Refuse options the field type would publish but never enforce."""
    kind = adapter.field_type
    if adapter.max_length is not None and kind not in {"string", "text"}:
        msg = "FieldAdapter: max_length applies to string and text only."
        raise ConfigurationError(msg)
    if (adapter.min_value is not None or adapter.max_value is not None) and kind != "integer":
        msg = "FieldAdapter: min_value and max_value apply to integer only."
        raise ConfigurationError(msg)
    if adapter.choices is not None and kind not in {"enum", "string", "text"}:
        msg = "FieldAdapter: choices apply to enum, string and text only."
        raise ConfigurationError(msg)


def _checked_choices(choices: object, field_type: str) -> tuple[tuple[str, str], ...] | None:
    if choices is None:
        if field_type == "enum":
            msg = "FieldAdapter: field_type 'enum' needs choices."
            raise ConfigurationError(msg)
        return None
    if isinstance(choices, str) or not isinstance(choices, Sequence) or not choices:
        msg = "FieldAdapter: choices must be a non-empty sequence of (value, label) pairs."
        raise ConfigurationError(msg)
    pairs: list[tuple[str, str]] = []
    for item in choices:
        if (
            not isinstance(item, tuple | list)
            or len(item) != 2  # noqa: PLR2004 - a pair
            or not all(isinstance(part, str) and part for part in item)
        ):
            msg = "FieldAdapter: choices must be (value, label) pairs of non-empty strings."
            raise ConfigurationError(msg)
        pairs.append((item[0], item[1]))
    if len({value for value, _ in pairs}) != len(pairs):
        msg = "FieldAdapter: choice values must be unique."
        raise ConfigurationError(msg)
    return tuple(pairs)


def _time_to_wire(value: time) -> str:
    return value.isoformat()


def _naive_time_column(column_type: TypeEngine[Any]) -> bool:
    return not getattr(column_type, "timezone", False)


#: SQLAlchemy `Time` columns as the built-in ``time`` field (opt-in, ADR-0019 §8).
#: ``Time(timezone=True)`` columns stay read-only.
TIME = FieldAdapter(
    match=Time,
    field_type="time",
    to_python=lambda value: value,
    to_wire=_time_to_wire,
    supports=frozenset({"order"}),
    accepts=_naive_time_column,
)
