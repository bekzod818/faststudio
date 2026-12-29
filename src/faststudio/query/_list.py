"""Build list, count, label and choices statements from validated parameters.

Statements select through the mapped entity (`select(Model)` or its
instrumented attributes), never bare table columns, so SQLAlchemy adds the
joins and discriminator criteria of joined and single-table inheritance.

Every builder that reads rows of a registered model takes a required
`criterion`: the model's row-level visibility (ADR-0014, `api/_scope.py`),
`true()` when the admin sees every row.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from sqlalchemy import (
    ColumnElement,
    Float,
    Numeric,
    Select,
    String,
    and_,
    func,
    literal,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.orm import InstrumentedAttribute, load_only, raiseload

from faststudio.query._params import CHOICES_PAGE_SIZE, Bounds, ListParams
from faststudio.registry import RegisteredModel, label_field


def escape_like(text: str) -> str:
    """Escape LIKE wildcards so user text matches literally (escape character: backslash)."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def attribute(registered: RegisteredModel, name: str) -> InstrumentedAttribute[Any]:
    """Return the entity attribute of an allowlisted field (never called with raw input)."""
    attr: InstrumentedAttribute[Any] = getattr(registered.model, name)
    return attr


def children_criterion(
    child: RegisteredModel, fk_field: str, parent_key: object
) -> ColumnElement[bool]:
    """Select the children of one parent in a related panel (ADR-0021 §3).

    `fk_field` comes from the validated `ModelAdmin.related` declaration and
    `parent_key` from a parent row loaded within its scope.
    """
    condition: ColumnElement[bool] = attribute(child, fk_field) == parent_key
    return condition


def search_condition(
    columns: Iterable[InstrumentedAttribute[Any]], q: str | None
) -> ColumnElement[bool] | None:
    """Case-insensitive contains-match of `q` on any of `columns` (bound parameters only)."""
    targets = list(columns)
    if not q or not targets:
        return None
    # Bound as a plain string: an adapted column's TypeDecorator must never
    # convert the pattern (ADR-0019): search compares stored values.
    pattern = literal(f"%{escape_like(q)}%", String())
    return or_(*(column.ilike(pattern, escape="\\") for column in targets))


#: Bind types without a precision, for comparisons that must be exact: a
#: parameter of the column's own `NUMERIC(10, 2)` or `REAL` type would be cast
#: to it (asyncpg does), rounding `9.991` to `9.99` or overflowing in the
#: driver. Unconstrained `NUMERIC` and double precision hold every parsed
#: value (at most 40 characters, no exponent) exactly enough.
_EXACT_BIND_TYPES = {"decimal": Numeric, "float": Float}


def _bound(registered: RegisteredModel, name: str, value: object) -> object:
    """`value` as a bound parameter that compares exactly with the column."""
    spec = registered.field_specs[name]
    value_type = spec.relation.value_type if spec.relation is not None else spec.type
    exact = _EXACT_BIND_TYPES.get(value_type)
    return value if exact is None else literal(value, exact())


def filter_conditions(
    registered: RegisteredModel, filters: Mapping[str, object]
) -> list[ColumnElement[bool]]:
    """One condition per validated `list_filter` entry, combined by the caller.

    `field = value` or `IS NULL`; for `Bounds`, `field >= gte` and/or
    `field <= lte` (ADR-0032 §2). Values are bound parameters of the
    column's own type, except decimals and floats, which bind without a
    precision so the comparison is exact (`_EXACT_BIND_TYPES`).
    """
    conditions: list[ColumnElement[bool]] = []
    for name, value in filters.items():
        column = attribute(registered, name)
        if isinstance(value, Bounds):
            parts = [] if value.gte is None else [column >= _bound(registered, name, value.gte)]
            if value.lte is not None:
                parts.append(column <= _bound(registered, name, value.lte))
            conditions.append(and_(*parts))
        elif value is None:
            conditions.append(column.is_(None))
        else:
            conditions.append(column == _bound(registered, name, value))
    return conditions


def _conditions(registered: RegisteredModel, params: ListParams) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    columns = (attribute(registered, name) for name in registered.search_fields)
    search = search_condition(columns, params.q)
    if search is not None:
        conditions.append(search)
    conditions.extend(filter_conditions(registered, params.filters))
    return conditions


def list_statements(
    registered: RegisteredModel, params: ListParams, criterion: ColumnElement[bool]
) -> tuple[Select[Any], Select[Any]]:
    """Return `(page query, count query)` for one list request.

    Only the primary key and `list_display` columns are loaded, so excluded
    or large columns are never fetched for lists.
    """
    where = and_(criterion, *_conditions(registered, params))
    loaded = {*registered.pk_fields, *registered.list_display}
    page = (
        select(registered.model)
        .options(load_only(*(attribute(registered, name) for name in loaded)))
        .where(where)
        .order_by(*_order(registered, params))
        .offset((params.page - 1) * params.page_size)
        .limit(params.page_size)
    )
    return page, _count(registered, where)


def export_statements(
    registered: RegisteredModel, params: ListParams, criterion: ColumnElement[bool], limit: int
) -> tuple[Select[Any], Select[Any]]:
    """Return `(rows query, count query)` of an export (ADR-0022 §6).

    The list's search, filters and ordering, the key columns as the final sort
    keys, and at most `limit` rows. Only the key and `export_fields` columns
    are loaded. Relationships are never loaded: an eager loader would run
    another query on the cursor's connection, or refuse `yield_per` outright.
    """
    where = and_(criterion, *_conditions(registered, params))
    loaded = {*registered.pk_fields, *registered.export_fields}
    rows = (
        select(registered.model)
        .options(
            load_only(*(attribute(registered, name) for name in loaded)),
            raiseload("*"),
        )
        .where(where)
        .order_by(*_order(registered, params))
        .limit(limit)
    )
    return rows, _count(registered, where)


def _order(registered: RegisteredModel, params: ListParams) -> list[ColumnElement[Any]]:
    return order_clauses(registered, params.ordering)


def order_clauses(
    registered: RegisteredModel, ordering: Sequence[tuple[str, bool]]
) -> list[ColumnElement[Any]]:
    """`ORDER BY` terms for validated `(field, descending)` pairs, then the key columns."""
    order: list[ColumnElement[Any]] = [
        attribute(registered, name).desc() if descending else attribute(registered, name).asc()
        for name, descending in ordering
    ]
    ordered = {name for name, _ in ordering}
    order.extend(  # a stable order: every key column not already ordered on
        attribute(registered, name).asc() for name in registered.pk_fields if name not in ordered
    )
    return order


def _count(registered: RegisteredModel, where: ColumnElement[bool]) -> Select[Any]:
    pk = attribute(registered, registered.pk_field)
    return select(func.count()).select_from(select(pk).where(where).subquery())


def record_statement(
    registered: RegisteredModel, key: tuple[object, ...], criterion: ColumnElement[bool]
) -> Select[Any]:
    """Select the record of `registered` with primary key `key`, if within `criterion`.

    `key` holds one value per `pk_fields` entry (ADR-0020).
    """
    matches = [
        attribute(registered, name) == value
        for name, value in zip(registered.pk_fields, key, strict=True)
    ]
    return select(registered.model).where(*matches, criterion)


def key_in(registered: RegisteredModel, keys: Iterable[tuple[object, ...]]) -> ColumnElement[bool]:
    """Return "the primary key is one of `keys`" (a row-value IN for composite keys)."""
    columns = [attribute(registered, name) for name in registered.pk_fields]
    if len(columns) == 1:
        return columns[0].in_([key[0] for key in keys])
    return tuple_(*columns).in_(list(keys))


def keys_in_scope_statement(
    registered: RegisteredModel, keys: Iterable[tuple[object, ...]], criterion: ColumnElement[bool]
) -> Select[Any]:
    """Which of `keys` are primary keys of `registered` rows within `criterion` (one chunk).

    Rows are key tuples: read them with `execute`, not `scalars`.
    """
    columns = [attribute(registered, name) for name in registered.pk_fields]
    return select(*columns).where(key_in(registered, keys), criterion)


def label_statement(
    target: RegisteredModel, values: Iterable[object], criterion: ColumnElement[bool]
) -> Select[Any, Any]:
    """`(pk, label)` rows of `target` for the given primary keys, within `criterion`."""
    pk = attribute(target, target.pk_field)
    label = attribute(target, label_field(target))
    return select(pk, label).where(pk.in_(list(values)), criterion)


def choices_statements(
    target: RegisteredModel, q: str | None, page: int, criterion: ColumnElement[bool]
) -> tuple[Select[Any, Any], Select[Any]]:
    """Return `(page query, count query)` of `(pk, label)` options for a relation."""
    pk = attribute(target, target.pk_field)
    label_name = label_field(target)
    label = attribute(target, label_name)
    names = list(target.search_fields)
    if not names and target.field_specs[label_name].type in {"string", "text"}:
        names = [label_name]
    condition = search_condition((attribute(target, n) for n in names), q)
    base = select(pk, label).where(criterion, condition if condition is not None else true())
    count = select(func.count()).select_from(base.subquery())
    page_query = (
        base.order_by(label.asc(), pk.asc())
        .offset((page - 1) * CHOICES_PAGE_SIZE)
        .limit(CHOICES_PAGE_SIZE)
    )
    return page_query, count
