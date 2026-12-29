"""Strict parsing of list and choices query parameters (threat model T4)."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import get_args

from sqlalchemy import Enum

from faststudio._i18n import Text
from faststudio.api.errors import ApiError
from faststudio.introspection._columns import base_type
from faststudio.introspection._fields import FieldSpec
from faststudio.introspection._filters import RANGE_KINDS, FilterKind, filter_kind
from faststudio.query._keys import parse_key
from faststudio.registry import RegisteredModel
from faststudio.schemas.contract import ExportFormat

logger = logging.getLogger("faststudio.api")

MAX_QUERY_LENGTH = 200
MAX_ORDERING_FIELDS = 5
CHOICES_PAGE_SIZE = 20
#: The bounds of a range filter, `filter[<name>][gte]` and `filter[<name>][lte]`.
FILTER_BOUNDS = ("gte", "lte")
#: `filter[<name>]` or `filter[<name>][gte|lte]` (ADR-0032 §2); `fullmatch` only.
_FILTER_KEY = re.compile(rf"filter\[([^\[\]]+)\](?:\[({'|'.join(FILTER_BOUNDS)})\])?")
_DIGITS = re.compile(r"[0-9]{1,9}")
#: Longest number and datetime filter bounds (ADR-0032 §2).
MAX_FILTER_NUMBER_LENGTH = 40
MAX_FILTER_DATETIME_LENGTH = 40
#: Plain decimal notation: no sign but `-`, no exponent, digits on both sides of a point.
_NUMBER = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
#: ISO 8601 date and time, `T` separated, to the minute at least, at most 6
#: fraction digits, optionally `Z` or a `+hh:mm` / `-hh:mm` offset. Hours are
#: 00-23 here: Python 3.14's `fromisoformat` would read `24:00` as the next day.
_DATETIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T(?:[01][0-9]|2[0-3]):[0-5][0-9]"
    r"(?::[0-5][0-9](?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?"
)


@dataclass(frozen=True, slots=True)
class Bounds:
    """A validated range filter: inclusive bounds, `None` where a bound was not given."""

    gte: object = None
    lte: object = None


@dataclass(frozen=True, slots=True)
class ListParams:
    """Validated list parameters; every field name is from the model's allowlists."""

    page: int
    page_size: int
    q: str | None
    ordering: tuple[tuple[str, bool], ...]
    filters: Mapping[str, object]
    #: `(parent identity, relationship, raw parent key)` of a related panel
    #: (ADR-0021 §3); resolved and checked by the list route.
    related: tuple[str, str, str] | None = None


def _invalid(message: str) -> ApiError:
    # Messages name the parameter, never echo the submitted value.
    return ApiError(400, "invalid_query", message)


def _single(
    items: Sequence[tuple[str, str]], allowed: set[str], *, allow_filters: bool
) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, value in items:
        if key not in allowed and not (allow_filters and _FILTER_KEY.fullmatch(key)):
            msg = Text("query.unknown_parameter")
            raise _invalid(msg)
        if key in values:
            msg = Text("query.repeated")
            raise _invalid(msg)
        values[key] = value
    return values


def last_reachable_page(max_list_offset: int, page_size: int) -> int:
    """Return the last page whose OFFSET, ``(page - 1) * page_size``, is below the cap.

    The SPA computes the same value (`lastReachablePage` in features/list/query.ts).
    """
    return -(-max_list_offset // page_size)


def _page(raw: str | None, *, page_size: int, max_list_offset: int) -> int:
    """Parse `page` and refuse pages past the offset cap (threat model: read cost)."""
    if raw is None:
        return 1
    if not _DIGITS.fullmatch(raw) or int(raw) < 1:
        msg = Text("query.page")
        raise _invalid(msg)
    page = int(raw)
    if page > last_reachable_page(max_list_offset, page_size):
        msg = Text("query.page_past")
        raise _invalid(msg)
    return page


def _positive(raw: str | None, *, name: str, default: int, maximum: int) -> int:
    if raw is None:
        return default
    if not _DIGITS.fullmatch(raw) or not 1 <= int(raw) <= maximum:
        msg = Text("query.integer_range", name=name, maximum=maximum)
        raise _invalid(msg)
    return int(raw)


def parse_search(raw: str | None) -> str | None:
    """Return the trimmed search text, or None when empty."""
    if raw is None:
        return None
    if len(raw) > MAX_QUERY_LENGTH:
        msg = Text("query.q_length", count=MAX_QUERY_LENGTH)
        raise _invalid(msg)
    if any(unicodedata.category(ch) == "Cc" for ch in raw):
        msg = Text("query.q_control")
        raise _invalid(msg)
    text = raw.strip()
    return text or None


def _ordering(raw: str | None, registered: RegisteredModel) -> tuple[tuple[str, bool], ...]:
    if raw is None:
        return registered.ordering
    parts = raw.split(",")
    if len(parts) > MAX_ORDERING_FIELDS:
        msg = Text("query.ordering_count", count=MAX_ORDERING_FIELDS)
        raise _invalid(msg)
    result: list[tuple[str, bool]] = []
    for part in (p.strip() for p in parts):
        descending = part.startswith("-")
        name = part[1:] if descending else part
        if name not in registered.sortable_fields or name in {f for f, _ in result}:
            msg = Text("query.ordering_field")
            raise _invalid(msg)
        result.append((name, descending))
    return tuple(result)


def _filter_value(registered: RegisteredModel, name: str, raw: str) -> object:
    """Return the value of a `filter[name]` (not a range) filter."""
    spec = registered.field_specs[name]
    if raw == "null" and spec.nullable:
        return None
    if filter_kind(spec) == "relation":
        return _relation_value(spec, raw)
    if spec.adapter is not None:
        return _adapted_filter_value(spec, raw)
    if spec.type == "boolean":
        if raw in {"true", "false"}:
            return raw == "true"
    elif spec.choices is not None and raw in {c.value for c in spec.choices}:
        type_ = base_type(spec.column.type)
        if isinstance(type_, Enum) and type_.enum_class is not None:
            return type_.enum_class[raw]
        return raw
    msg = Text("query.filter_choice")
    raise _invalid(msg)


def _relation_value(spec: FieldSpec, raw: str) -> object:
    """Parse a foreign-key value with the column's own type and range (ADR-0032 §2).

    A NUL can never be bound as PostgreSQL text, so it is refused here rather
    than failing in the driver. A decimal key takes the plain notation of
    number bounds (no exponent, at most `MAX_FILTER_NUMBER_LENGTH`
    characters), so its value always stays small enough to bind.
    """
    relation = spec.relation
    plain = relation is None or relation.value_type != "decimal" or _plain_number(raw)
    value = (
        None
        if relation is None or not plain or "\x00" in raw
        else parse_key(relation.value_type, raw, low=spec.min_value, high=spec.max_value)
    )
    if value is None:
        msg = Text("query.filter_relation")
        raise _invalid(msg)
    return value


def _plain_number(raw: str) -> bool:
    """Whether `raw` is a plain-notation number of at most 40 characters."""
    return len(raw) <= MAX_FILTER_NUMBER_LENGTH and _NUMBER.fullmatch(raw) is not None


def _number_bound(spec: FieldSpec, raw: str) -> object:
    """Parse a plain-notation number into the column's Python type and range."""
    if not _plain_number(raw):
        raise _invalid(Text("query.filter_number"))
    if spec.type == "decimal":
        return Decimal(raw)
    if spec.type == "float":
        return float(raw)  # finite: at most 40 digits, no exponent
    value = int(raw) if "." not in raw else None
    low, high = spec.min_value, spec.max_value
    if value is None or (low is not None and value < low) or (high is not None and value > high):
        raise _invalid(Text("query.filter_number"))
    return value


def _date_bound(_spec: FieldSpec, raw: str) -> object:
    """Parse an ISO `YYYY-MM-DD` date."""
    try:
        if _DATE.fullmatch(raw):
            return date.fromisoformat(raw)
    except ValueError:
        pass
    raise _invalid(Text("query.filter_date"))


def _datetime_bound(spec: FieldSpec, raw: str) -> object:
    """Parse an ISO 8601 datetime, following the write rules (docs/api-contract.md).

    Aware columns: an offset is converted to UTC, no offset is UTC. Naive
    columns compare wall-clock time and refuse an offset.
    """
    value: datetime | None = None
    if len(raw) <= MAX_FILTER_DATETIME_LENGTH and _DATETIME.fullmatch(raw):
        try:
            value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            value = None
    if value is None:
        raise _invalid(Text("query.filter_datetime"))
    if not spec.timezone:
        if value.tzinfo is not None:
            raise _invalid(Text("query.filter_offset"))
        return value
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    try:
        return value.astimezone(UTC)
    except OverflowError:
        raise _invalid(Text("query.filter_datetime")) from None


_BOUND_PARSERS: Mapping[FilterKind, Callable[[FieldSpec, str], object]] = {
    "date_range": _date_bound,
    "datetime_range": _datetime_bound,
    "number_range": _number_bound,
}


def _bounds(spec: FieldSpec, kind: FilterKind, raw: Mapping[str, str]) -> Bounds:
    """Parse a range filter's given bounds; `gte` after `lte` is refused."""
    parse = _BOUND_PARSERS[kind]
    gte = parse(spec, raw["gte"]) if "gte" in raw else None
    lte = parse(spec, raw["lte"]) if "lte" in raw else None
    if gte is not None and lte is not None and gte > lte:  # type: ignore[operator]  # same type
        raise _invalid(Text("query.filter_range_order"))
    return Bounds(gte=gte, lte=lte)


def _adapted_filter_value(spec: FieldSpec, raw: str) -> object:
    """Return the filter value of an adapted field, converted like a write (ADR-0019 §5)."""
    adapter = spec.adapter
    value: object
    if spec.type == "boolean" and raw in {"true", "false"}:
        value = raw == "true"
    elif spec.choices is not None and raw in {c.value for c in spec.choices}:
        value = raw
    else:
        msg = Text("query.filter_choice")
        raise _invalid(msg)
    try:
        return adapter.to_python(value) if adapter is not None else value
    except (ValueError, TypeError):
        msg = Text("query.filter_choice")
        raise _invalid(msg) from None
    except Exception as exc:
        logger.error(
            "Field adapter to_python failed on a filter of %s.%s: %s",
            getattr(spec.column.table, "name", "?"),
            spec.name,
            type(exc).__name__,
        )
        raise ApiError(500, "internal_error") from None


def parse_list_params(
    items: Sequence[tuple[str, str]],
    registered: RegisteredModel,
    max_page_size: int,
    *,
    max_list_offset: int,
) -> ListParams:
    """Validate list query parameters against the model's allowlists.

    Raises:
        ApiError: `400 invalid_query` for anything not explicitly allowed.

    """
    values = _single(
        items, {"page", "page_size", "q", "ordering", "related_to", "parent"}, allow_filters=True
    )
    filters = _filters(values, registered)
    page_size = _positive(
        values.get("page_size"),
        name="page_size",
        default=registered.page_size,
        maximum=max_page_size,
    )
    return ListParams(
        page=_page(values.get("page"), page_size=page_size, max_list_offset=max_list_offset),
        page_size=page_size,
        q=parse_search(values.get("q")),
        ordering=_ordering(values.get("ordering"), registered),
        filters=filters,
        related=_related(values.get("related_to"), values.get("parent")),
    )


def _filters(values: Mapping[str, str], registered: RegisteredModel) -> dict[str, object]:
    """Return validated filters by name: a value (or None), or `Bounds` for a range.

    Names come only from `list_filter`. A range kind takes only `[gte]` and
    `[lte]` keys, every other kind only the plain key (ADR-0032 §2).
    """
    filters: dict[str, object] = {}
    ranges: dict[str, tuple[FieldSpec, FilterKind, dict[str, str]]] = {}
    for key, raw in values.items():
        match = _FILTER_KEY.fullmatch(key)
        if match is None:
            continue
        name, bound = match.groups()
        if name not in registered.list_filter:
            msg = Text("query.unknown_filter")
            raise _invalid(msg)
        spec = registered.field_specs[name]
        kind = filter_kind(spec)
        range_kind = kind if kind in RANGE_KINDS else None
        if bound is None:
            if range_kind is not None:
                raise _invalid(Text("query.filter_range_bound"))
            filters[name] = _filter_value(registered, name, raw)
        elif range_kind is None:
            raise _invalid(Text("query.filter_not_range"))
        else:
            ranges.setdefault(name, (spec, range_kind, {}))[2][bound] = raw
    for name, (spec, kind, raw_bounds) in ranges.items():
        filters[name] = _bounds(spec, kind, raw_bounds)
    return filters


#: File formats of the export route (ADR-0022); availability is checked by the route.
EXPORT_FORMATS: tuple[ExportFormat, ...] = get_args(ExportFormat)


def parse_export_params(
    items: Sequence[tuple[str, str]], registered: RegisteredModel
) -> tuple[ExportFormat, ListParams]:
    """Validate export parameters: `format`, plus the list's `q`, `ordering` and filters.

    Paging and related-panel parameters are refused (ADR-0022 §4). The
    returned `ListParams` has no paging (`page` 1, `page_size` 1).

    Raises:
        ApiError: `400 invalid_query` for anything not explicitly allowed.

    """
    values = _single(items, {"format", "q", "ordering"}, allow_filters=True)
    file_format = next((f for f in EXPORT_FORMATS if f == values.get("format")), None)
    if file_format is None:
        msg = Text("query.format")
        raise _invalid(msg)
    params = ListParams(
        page=1,
        page_size=1,
        q=parse_search(values.get("q")),
        ordering=_ordering(values.get("ordering"), registered),
        filters=_filters(values, registered),
    )
    return file_format, params


def _related(related_to: str | None, parent: str | None) -> tuple[str, str, str] | None:
    """Parse the related-panel pair: both or neither, `<identity>.<relationship>`."""
    if related_to is None and parent is None:
        return None
    if related_to is None or parent is None:
        msg = Text("query.related_pair")
        raise _invalid(msg)
    identity, dot, name = related_to.partition(".")
    if not dot or not identity or not name:
        msg = Text("query.related_format")
        raise _invalid(msg)
    return identity, name, parent


def parse_choices_params(
    items: Sequence[tuple[str, str]], *, max_list_offset: int
) -> tuple[int, str | None, str | None]:
    """Validate `page`, `q` and `value` for the choices endpoint.

    `value` asks for one choice, the label of a selected key (ADR-0032 §3),
    so it stands alone: with `page` or `q` it is refused. It is returned as
    given; the route parses it with the target's key type.
    """
    values = _single(items, {"page", "q", "value"}, allow_filters=False)
    if "value" in values and ("page" in values or "q" in values):
        raise _invalid(Text("query.choices_value"))
    page = _page(values.get("page"), page_size=CHOICES_PAGE_SIZE, max_list_offset=max_list_offset)
    return page, parse_search(values.get("q")), values.get("value")
