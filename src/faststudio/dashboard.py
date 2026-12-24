"""Dashboard widgets: numbers, recent records and charts on the admin's home page (ADR-0024).

Pass widgets to ``Admin(dashboard=[...])``; FastStudio computes their data
with each admin's permissions and row visibility::

    from faststudio.dashboard import Chart, Metric, RecentRecords

    admin = Admin(
        app,
        engine=engine,
        auth_backend=backend,
        dashboard=[
            Metric(Order, "Paid orders", where={"status": "PAID"}),
            Metric(Order, "Revenue", aggregate="sum", field="total"),
            RecentRecords(User, "New users", ordering=["-created_at"]),
            Chart(Order, "Orders per day", group_by="created_at", bucket="day", kind="line"),
        ],
    )

Each widget's own options are checked when it is created; the fields it
names are checked by the ``register()`` call that registers its model. A
widget whose model is never registered is left out (with a warning).
"""

from __future__ import annotations

import dataclasses
import unicodedata
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, Literal

from faststudio._i18n.labels import check_localized
from faststudio.exceptions import ConfigurationError
from faststudio.i18n import LocalizedText

__all__ = ["Chart", "Metric", "RecentRecords"]

_Aggregate = Literal["count", "sum", "avg", "min", "max"]
_Bucket = Literal["day", "week", "month"]
_ChartKind = Literal["bar", "line"]
_WhereValue = str | bool | None

_AGGREGATES: tuple[str, ...] = ("count", "sum", "avg", "min", "max")
_BUCKETS: tuple[str, ...] = ("day", "week", "month")
_MAX_TITLE_LENGTH = 100
_MAX_RECORDS = 20
_MAX_POINTS = 60


def _fail(widget: object, message: str) -> ConfigurationError:
    return ConfigurationError(f"{type(widget).__name__}: {message}")


def _check_model(widget: object, model: object) -> None:
    if not isinstance(model, type):
        raise _fail(widget, f"model must be a mapped SQLAlchemy class, got {model!r}.")


def _title(widget: object, value: object) -> LocalizedText:
    """Check a title: a str, or a read-only mapping of locale to str (ADR-0025 §5)."""

    def fail(message: str) -> ConfigurationError:
        return _fail(widget, message)

    def check(option: str, text: object) -> str:
        if not isinstance(text, str) or not text.strip():
            raise fail(f"{option} must be a non-empty str.")
        if len(text.strip()) > _MAX_TITLE_LENGTH:
            raise fail(f"{option} must be at most {_MAX_TITLE_LENGTH} characters.")
        if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in text):
            raise fail(f"{option} must not contain control or invisible formatting characters.")
        return text.strip()

    return check_localized(value, "title", check, fail)


def _name(widget: object, option: str, value: object) -> str:
    if not isinstance(value, str) or not value:
        raise _fail(widget, f"{option} must be a field name (str), got {value!r}.")
    return value


def _aggregate(widget: object, aggregate: object, field: object) -> None:
    if aggregate not in _AGGREGATES:
        raise _fail(widget, f"aggregate must be one of {', '.join(map(repr, _AGGREGATES))}.")
    if aggregate == "count":
        if field is not None:
            raise _fail(widget, "aggregate 'count' counts rows; leave field out.")
        return
    if field is None:
        raise _fail(widget, f"aggregate {aggregate!r} needs a field.")
    _name(widget, "field", field)


def _where(widget: object, where: object) -> Mapping[str, _WhereValue] | None:
    if where is None:
        return None
    if not isinstance(where, Mapping):
        raise _fail(widget, "where must be a mapping of field name to value, or None.")
    result: dict[str, _WhereValue] = {}
    for key, value in where.items():
        if not isinstance(key, str) or not key:
            raise _fail(widget, f"where keys must be field names (str), got {key!r}.")
        if value is not None and not isinstance(value, str | bool):
            raise _fail(
                widget,
                f"where[{key!r}] must be a str, bool or None (a list filter value), "
                f"got {type(value).__name__}.",
            )
        result[key] = value
    return MappingProxyType(result)


def _limit(widget: object, value: object, maximum: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
        raise _fail(widget, f"limit must be an int from 1 to {maximum}.")


def _names(widget: object, option: str, value: object) -> tuple[object, ...]:
    if isinstance(value, str) or not isinstance(value, list | tuple) or not value:
        raise _fail(widget, f"{option} must be a non-empty list or tuple of field names.")
    return tuple(value)


@dataclasses.dataclass(frozen=True, slots=True, eq=False)
class Metric:
    """One number: the count of rows, or an aggregate of a field.

    Args:
        model: The SQLAlchemy model; its ``ModelAdmin`` must be registered.
        title: Shown on the widget; a str or a mapping of locale to text.
        aggregate: ``"count"`` (rows), ``"sum"`` or ``"avg"`` of a numeric field,
            or ``"min"`` or ``"max"`` of a numeric, date or datetime field.
        field: The aggregated field (not for ``"count"``).
        where: A fixed filter, ``{field: value}``, combined with AND. Each field
            must be in the model's ``list_filter`` and each value a value that
            filter accepts: an enum member name (the list filter's wire value,
            e.g. ``"PAID"``), ``True``/``False`` (or ``"true"``/``"false"``), or
            ``None`` (``"null"``) for a nullable field.

    """

    model: type[Any]
    title: LocalizedText
    _: dataclasses.KW_ONLY
    aggregate: _Aggregate = "count"
    field: str | None = None
    where: Mapping[str, _WhereValue] | None = None

    def __post_init__(self) -> None:
        _check_model(self, self.model)
        object.__setattr__(self, "title", _title(self, self.title))
        _aggregate(self, self.aggregate, self.field)
        object.__setattr__(self, "where", _where(self, self.where))


@dataclasses.dataclass(frozen=True, slots=True, eq=False)
class RecentRecords:
    """The first ``limit`` records in ``ordering``, each linking to its record.

    Args:
        model: The SQLAlchemy model; its ``ModelAdmin`` must be registered.
        title: Shown on the widget; a str or a mapping of locale to text.
        ordering: Sort fields, ``"field"`` or ``"-field"`` (descending); each one
            sortable in the model's list (``list_display`` and ``ordering``).
        fields: The columns shown; defaults to the model's ``list_display``.
        limit: How many records, 1 to 20.

    """

    model: type[Any]
    title: LocalizedText
    _: dataclasses.KW_ONLY
    ordering: Sequence[str]
    fields: Sequence[str] | None = None
    limit: int = 5

    def __post_init__(self) -> None:
        _check_model(self, self.model)
        object.__setattr__(self, "title", _title(self, self.title))
        ordering = _names(self, "ordering", self.ordering)
        seen: set[str] = set()
        for entry in ordering:
            name = entry[1:] if isinstance(entry, str) and entry.startswith("-") else entry
            if not isinstance(name, str) or not name:
                raise _fail(self, f"ordering: invalid entry {entry!r}; use 'field' or '-field'.")
            if name in seen:
                raise _fail(self, f"ordering: duplicate field {name!r}.")
            seen.add(name)
        object.__setattr__(self, "ordering", ordering)
        if self.fields is not None:
            fields = _names(self, "fields", self.fields)
            for entry in fields:
                if not isinstance(entry, str) or not entry:
                    raise _fail(self, f"fields: entries must be field names (str), got {entry!r}.")
            duplicate = next((f for i, f in enumerate(fields) if f in fields[:i]), None)
            if duplicate is not None:
                raise _fail(self, f"fields: duplicate field {duplicate!r}.")
            object.__setattr__(self, "fields", fields)
        _limit(self, self.limit, _MAX_RECORDS)


@dataclasses.dataclass(frozen=True, slots=True, eq=False)
class Chart:
    """One series: an aggregate per category or per date bucket.

    Args:
        model: The SQLAlchemy model; its ``ModelAdmin`` must be registered.
        title: Shown on the widget; a str or a mapping of locale to text.
        group_by: An enum, boolean or foreign-key field (categories: the top
            ``limit`` by value, the rest as "Other" for counts and sums), or a
            date or datetime field with ``bucket``.
        bucket: ``"day"``, ``"week"`` (starting on Monday) or ``"month"``, in
            UTC, for a date ``group_by``: the last ``limit`` buckets up to the
            current one, empty buckets included.
        aggregate: As for `Metric`.
        field: As for `Metric`.
        where: As for `Metric`.
        kind: ``"bar"`` or ``"line"`` (``"line"`` needs a date ``group_by``).
        limit: The number of buckets or categories, 1 to 60.

    """

    model: type[Any]
    title: LocalizedText
    _: dataclasses.KW_ONLY
    group_by: str
    bucket: _Bucket | None = None
    aggregate: _Aggregate = "count"
    field: str | None = None
    where: Mapping[str, _WhereValue] | None = None
    kind: _ChartKind = "bar"
    limit: int = 12

    def __post_init__(self) -> None:
        _check_model(self, self.model)
        object.__setattr__(self, "title", _title(self, self.title))
        _name(self, "group_by", self.group_by)
        if self.bucket is not None and self.bucket not in _BUCKETS:
            raise _fail(self, "bucket must be 'day', 'week', 'month' or None.")
        _aggregate(self, self.aggregate, self.field)
        object.__setattr__(self, "where", _where(self, self.where))
        if self.kind not in ("bar", "line"):
            raise _fail(self, "kind must be 'bar' or 'line'.")
        if self.kind == "line" and self.bucket is None:
            raise _fail(self, "kind 'line' needs a date group_by with a bucket.")
        _limit(self, self.limit, _MAX_POINTS)
