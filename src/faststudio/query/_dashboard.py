"""Aggregate, bucket and recent-record statements of dashboard widgets (ADR-0024 §6-7).

Every builder takes the model's visibility `criterion` (ADR-0014) and the
widget's validated `filters`; field names come from widgets resolved against
the model's allowlists at `register()`. Aggregates read through a subquery
of the mapped entity, so inheritance joins and the criterion apply exactly
as in lists, and `GROUP BY` names a subquery column (no repeated bound
parameters). Values are bound parameters; the only SQL fragments are fixed
names (the MySQL session time zone variable and an `INTERVAL ... DAY`).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time
from typing import Any, Literal

from sqlalchemy import (
    TIMESTAMP,
    ColumnElement,
    DateTime,
    FunctionElement,
    Select,
    String,
    and_,
    cast,
    func,
    literal,
    literal_column,
    or_,
    select,
    true,
)
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import InstrumentedAttribute, load_only
from sqlalchemy.sql.compiler import SQLCompiler

from faststudio.exceptions import ConfigurationError
from faststudio.introspection._columns import base_type
from faststudio.introspection._fields import FieldSpec
from faststudio.query._list import attribute, filter_conditions, order_clauses
from faststudio.registry import RegisteredModel

Aggregate = Literal["count", "sum", "avg", "min", "max"]
Bucket = Literal["day", "week", "month"]
#: How a date column is bucketed: a `Date`, a naive or aware `DateTime`, or a
#: MySQL `TIMESTAMP` (stored in UTC, read in the session time zone).
BucketSource = Literal["date", "naive", "aware", "mysql_timestamp"]

_MYSQL = frozenset({"mysql", "mariadb"})
#: A column attribute or an expression over one.
_Expr = ColumnElement[Any] | InstrumentedAttribute[Any]


def bucket_source(spec: FieldSpec, dialect: str) -> BucketSource:
    """Classify a date or datetime column for bucketing on `dialect`."""
    if spec.type == "date":
        return "date"
    if dialect in _MYSQL and isinstance(base_type(spec.column.type), TIMESTAMP):
        return "mysql_timestamp"
    if dialect == "postgresql" and spec.timezone:
        return "aware"
    return "naive"  # MySQL DATETIME and SQLite keep no offset: taken as UTC


class _days_interval(FunctionElement[Any]):  # noqa: N801 - a SQL construct, named like func.*
    """MySQL `INTERVAL <expression> DAY`."""

    inherit_cache = True
    name = "interval"


@compiles(_days_interval)
def _compile_days_interval(element: _days_interval, compiler: SQLCompiler, **kw: Any) -> str:  # noqa: ANN401 - compiler keywords
    return f"INTERVAL {compiler.process(element.clauses, **kw)} DAY"


def _postgresql_bucket(
    column: InstrumentedAttribute[Any], source: BucketSource, bucket: Bucket
) -> tuple[_Expr, _Expr]:
    if source == "aware":
        value: _Expr = column.op("AT TIME ZONE", return_type=DateTime())(literal("UTC", String()))
    elif source == "date":  # a bare date would be truncated in the session time zone
        value = cast(column, TIMESTAMP(timezone=False))
    else:
        value = column
    return func.date_trunc(literal(bucket, String()), value), column


def _mysql_bucket(
    column: InstrumentedAttribute[Any], source: BucketSource, bucket: Bucket
) -> tuple[_Expr, _Expr]:
    compared: _Expr = column
    if source == "mysql_timestamp":
        compared = func.convert_tz(
            column, literal_column("@@session.time_zone"), literal("+00:00", String())
        )
    day = func.date(compared)
    if bucket == "day":
        start: ColumnElement[Any] = day
    elif bucket == "week":
        start = func.date_sub(day, _days_interval(func.weekday(day)))
    else:
        start = func.date_format(day, literal("%Y-%m-01", String()))
    return start, compared


def _sqlite_bucket(
    column: InstrumentedAttribute[Any], source: BucketSource, bucket: Bucket
) -> tuple[_Expr, _Expr]:
    del source  # SQLite keeps no offset: every datetime is taken as UTC
    if bucket == "day":
        start: ColumnElement[Any] = func.date(column)
    elif bucket == "week":
        start = func.date(column, literal("-6 days"), literal("weekday 1"))
    else:
        start = func.strftime(literal("%Y-%m-01"), column)
    return start, column


_BUCKETS = {
    "postgresql": _postgresql_bucket,
    "mysql": _mysql_bucket,
    "mariadb": _mysql_bucket,
    "sqlite": _sqlite_bucket,
}


def _bucket_expression(
    column: InstrumentedAttribute[Any], source: BucketSource, bucket: Bucket, dialect: str
) -> tuple[_Expr, _Expr]:
    """Return `(bucket start, the value compared with the window)` (ADR-0024 §6, pinned)."""
    build = _BUCKETS.get(dialect)
    if build is None:
        msg = f"Dashboard date buckets support PostgreSQL, MySQL and SQLite, not {dialect!r}."
        raise ConfigurationError(msg)
    return build(column, source, bucket)


def _bound(day: date, source: BucketSource) -> date | datetime:
    if source == "date":
        return day
    start = datetime.combine(day, time())
    return start.replace(tzinfo=UTC) if source == "aware" else start


def _value_column(registered: RegisteredModel, field: str | None) -> list[ColumnElement[Any]]:
    return [] if field is None else [attribute(registered, field).label("value")]


def _aggregates(aggregate: Aggregate, value: ColumnElement[Any] | None) -> list[Any]:
    """Return the selected aggregates: `avg` reads `(sum, count)` and divides in Python (§5)."""
    if aggregate == "count" or value is None:
        return [func.count()]
    if aggregate == "avg":
        return [func.sum(value), func.count(value)]
    return [_extreme_or_sum(aggregate, value)]


def _extreme_or_sum(aggregate: Aggregate, value: ColumnElement[Any]) -> ColumnElement[Any]:
    if aggregate == "sum":
        return func.sum(value)
    return func.min(value) if aggregate == "min" else func.max(value)


def metric_statement(
    registered: RegisteredModel,
    *,
    aggregate: Aggregate,
    field: str | None,
    filters: Mapping[str, object],
    criterion: ColumnElement[bool],
) -> Select[Any]:
    """One row: the aggregate of the rows within `criterion` and `filters`."""
    conditions = filter_conditions(registered, filters)
    if field is None:
        pk = attribute(registered, registered.pk_field)
        rows = select(pk).where(criterion, *conditions).subquery()
        return select(func.count()).select_from(rows)
    rows = select(*_value_column(registered, field)).where(criterion, *conditions).subquery()
    return select(*_aggregates(aggregate, rows.c.value))


def date_chart_statement(
    registered: RegisteredModel,
    *,
    group_by: str,
    source: BucketSource,
    bucket: Bucket,
    aggregate: Aggregate,
    field: str | None,
    filters: Mapping[str, object],
    start: date,
    end: date,
    dialect: str,
    criterion: ColumnElement[bool],
) -> Select[Any]:
    """`(bucket, aggregate...)` rows of the window `start <= value < end`, in UTC.

    On MySQL `TIMESTAMP` columns, rows whose conversion to UTC is NULL (a named
    session time zone without the server's time zone tables) are kept, so
    they surface as a NULL bucket, an error, rather than vanish.
    """
    column = attribute(registered, group_by)
    expression, compared = _bucket_expression(column, source, bucket, dialect)
    window: ColumnElement[bool] = and_(
        compared >= _bound(start, source), compared < _bound(end, source)
    )
    if source == "mysql_timestamp":
        window = or_(window, and_(compared.is_(None), column.is_not(None)))
    rows = (
        select(expression.label("bucket"), *_value_column(registered, field))
        .where(criterion, *filter_conditions(registered, filters), window)
        .subquery()
    )
    value = rows.c.value if field is not None else None
    return select(rows.c.bucket, *_aggregates(aggregate, value)).group_by(rows.c.bucket)


def _grouped_rows(
    registered: RegisteredModel,
    group_by: str,
    field: str | None,
    filters: Mapping[str, object],
    criterion: ColumnElement[bool],
) -> Any:  # noqa: ANN401 - a Subquery
    return (
        select(attribute(registered, group_by).label("grp"), *_value_column(registered, field))
        .where(criterion, *filter_conditions(registered, filters))
        .subquery()
    )


def category_chart_statement(
    registered: RegisteredModel,
    *,
    group_by: str,
    aggregate: Aggregate,
    field: str | None,
    filters: Mapping[str, object],
    limit: int | None,
    criterion: ColumnElement[bool],
) -> Select[Any]:
    """`(group, aggregate...)` rows, by value descending then key (nulls last), at most `limit`.

    Portable ordering: `x IS NULL` first, since MySQL has no `NULLS LAST`. A
    sum over only NULL values ranks as 0, like the number it is shown as.
    """
    rows = _grouped_rows(registered, group_by, field, filters, criterion)
    value = rows.c.value if field is not None else None
    if aggregate == "count" or value is None:
        rank: ColumnElement[Any] = func.count()
    elif aggregate == "sum":
        rank = func.coalesce(func.sum(value), 0)
    elif aggregate == "avg":
        rank = func.avg(value)
    else:
        rank = _extreme_or_sum(aggregate, value)
    statement = (
        select(rows.c.grp, *_aggregates(aggregate, value))
        .group_by(rows.c.grp)
        .order_by(rank.is_(None), rank.desc(), rows.c.grp.is_(None), rows.c.grp.asc())
    )
    return statement if limit is None else statement.limit(limit)


def category_rest_statement(
    registered: RegisteredModel,
    *,
    group_by: str,
    aggregate: Aggregate,
    field: str | None,
    filters: Mapping[str, object],
    top: Sequence[object],
    criterion: ColumnElement[bool],
) -> Select[Any]:
    """Select the count or sum of the rows outside the `top` groups (the "Other" point)."""
    rows = _grouped_rows(registered, group_by, field, filters, criterion)
    group = rows.c.grp
    keys = [key for key in top if key is not None]
    if None in top:
        rest = group.is_not(None) if not keys else and_(group.is_not(None), group.not_in(keys))
    else:
        rest = or_(group.is_(None), group.not_in(keys)) if keys else true()
    value = rows.c.value if field is not None else None
    return select(*_aggregates(aggregate, value)).select_from(rows).where(rest)


def records_statement(
    registered: RegisteredModel,
    *,
    fields: Sequence[str],
    ordering: Sequence[tuple[str, bool]],
    limit: int,
    criterion: ColumnElement[bool],
) -> Select[Any]:
    """Select the first `limit` records in `ordering`, loading the key and `fields` only."""
    loaded = {*registered.pk_fields, *fields}
    return (
        select(registered.model)
        .options(load_only(*(attribute(registered, name) for name in loaded)))
        .where(criterion)
        .order_by(*order_clauses(registered, ordering))
        .limit(limit)
    )
