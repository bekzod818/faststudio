"""Which list filter a field supports (`FilterMeta.kind`, ADR-0032 §1).

One function decides, so `register()`, `/meta`, the query parser and the
dashboard's `where` always agree.
"""

from __future__ import annotations

from typing import Literal, get_args

from faststudio.introspection._columns import is_filterable
from faststudio.introspection._fields import FieldSpec

FilterKind = Literal[
    "boolean", "choice", "relation", "date_range", "datetime_range", "number_range"
]
FILTER_KINDS: tuple[FilterKind, ...] = get_args(FilterKind)
#: Kinds that take `filter[f][gte]` / `filter[f][lte]` instead of `filter[f]`.
RANGE_KINDS: frozenset[FilterKind] = frozenset({"date_range", "datetime_range", "number_range"})
#: Range kind by field type (`introspection/_types.py`).
_RANGES: dict[str, FilterKind] = {
    "date": "date_range",
    "datetime": "datetime_range",
    "integer": "number_range",
    "float": "number_range",
    "decimal": "number_range",
}


def is_composite_key_part(spec: FieldSpec) -> bool:
    """Return True if the column is part of a composite foreign key (ADR-0020)."""
    return any(
        len(fk.constraint.columns) > 1  # type: ignore[union-attr]  # set once bound
        for fk in spec.column.foreign_keys
    )


def filter_kind(spec: FieldSpec) -> FilterKind | None:
    """Return the filter kind of a visible field, or None if it cannot be a filter.

    The 1.0 kinds come first and are unchanged: an adapter's filter (boolean,
    else its choices) and boolean or enum columns. Then a many-to-one foreign
    key to a single-column key is a `relation`; a composite foreign key is
    never a filter; `Date`, `DateTime` and number columns are ranges.
    """
    if spec.adapter is not None:
        legacy = "filter" in spec.adapter.supports
    else:
        legacy = is_filterable(spec.column)
    if legacy:
        return "boolean" if spec.type == "boolean" else "choice"
    if spec.adapter is not None or is_composite_key_part(spec):
        return None
    if spec.relation is not None:
        return "relation"
    return _RANGES.get(spec.type)
