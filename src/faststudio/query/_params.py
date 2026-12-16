"""Strict parsing of list and choices query parameters (threat model T4)."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import get_args

from sqlalchemy import Enum

from faststudio._i18n import Text
from faststudio.api.errors import ApiError
from faststudio.introspection._columns import base_type
from faststudio.introspection._fields import FieldSpec
from faststudio.registry import RegisteredModel
from faststudio.schemas.contract import ExportFormat

logger = logging.getLogger("faststudio.api")

MAX_QUERY_LENGTH = 200
MAX_ORDERING_FIELDS = 5
CHOICES_PAGE_SIZE = 20
_FILTER_KEY = re.compile(r"filter\[(.+)\]")
_DIGITS = re.compile(r"[0-9]{1,9}")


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
    spec = registered.field_specs[name]
    if raw == "null" and spec.nullable:
        return None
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
    filters: dict[str, object] = {}
    for key, raw in values.items():
        match = _FILTER_KEY.fullmatch(key)
        if match is None:
            continue
        name = match.group(1)
        if name not in registered.list_filter:
            msg = Text("query.unknown_filter")
            raise _invalid(msg)
        filters[name] = _filter_value(registered, name, raw)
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
) -> tuple[int, str | None]:
    """Validate `page` and `q` for the choices endpoint."""
    values = _single(items, {"page", "q"}, allow_filters=False)
    page = _page(values.get("page"), page_size=CHOICES_PAGE_SIZE, max_list_offset=max_list_offset)
    return page, parse_search(values.get("q"))
