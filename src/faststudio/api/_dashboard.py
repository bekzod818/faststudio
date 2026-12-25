"""Dashboard numbers and date buckets in Python (ADR-0024 §5-6; private).

The dialects return different types for the same aggregate (`SUM(int)` is a
decimal on PostgreSQL and MySQL, an int on SQLite; date buckets are dates,
timestamps or strings), so every value is normalized here into one JSON
form. `avg` is computed from `SUM` and `COUNT`, since MySQL rounds `AVG` of
integers to four decimal places.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_EVEN, Context, Decimal, localcontext
from typing import Literal

from faststudio.api._serialize import encode_value
from faststudio.introspection._fields import FieldSpec, decimal_text

Aggregate = Literal["count", "sum", "avg", "min", "max"]
Bucket = Literal["day", "week", "month"]
Number = int | float | str | None

#: Decimal arithmetic never rounds before the final quantize.
_EXACT = Context(prec=200)
#: Significant digits of an `avg` over a `Numeric` column without a scale.
_UNSCALED_DIGITS = Context(prec=28)
_WEEK = 7


def utc_now() -> datetime:
    """Return the current time in UTC (the window ends with its bucket)."""
    return datetime.now(UTC)


def mean(spec: FieldSpec, total: object, count: object) -> Decimal | float | None:
    """`SUM / COUNT` of the non-null values: exact for integers and decimals."""
    if not isinstance(count, int | Decimal) or not count:
        return None
    if total is None:  # pragma: no cover - SUM is not NULL while COUNT is positive
        return None
    if spec.type == "float":
        return float(_decimal(total)) / int(count)
    with localcontext(_EXACT):
        return _decimal(total) / Decimal(int(count))


def _decimal(value: object) -> Decimal:
    return value if isinstance(value, Decimal) else Decimal(str(value))


def normalize(aggregate: Aggregate, spec: FieldSpec | None, value: object) -> Number:  # noqa: PLR0911
    """Return the JSON form of an aggregate (the table in ADR-0024 §5).

    `value` is what the database returned (for `avg`, the result of `mean`);
    None stands for no rows, which sums to zero.
    """
    if aggregate == "count" or spec is None:
        return int(_decimal(value or 0))
    if value is None:
        if aggregate != "sum":
            return None
        value = 0
    if spec.type == "integer":
        if aggregate == "avg":
            return float(_decimal(value))
        wire = encode_value("integer", int(_decimal(value)))  # the safe-integer rule
        return wire if isinstance(wire, int | str) else None
    if spec.type == "float":
        number = float(_decimal(value)) if not isinstance(value, float) else value
        return number if math.isfinite(number) else None
    if spec.type == "decimal":
        exact = _decimal(value)
        if not exact.is_finite():
            return None
        if spec.scale is not None:
            exact = exact.quantize(
                Decimal(1).scaleb(-spec.scale), rounding=ROUND_HALF_EVEN, context=_EXACT
            )
        elif aggregate == "avg":  # no scale to round to: 28 significant digits, half-even
            exact = _UNSCALED_DIGITS.plus(exact)
        return decimal_text(exact)
    wire = encode_value(spec.type, value)  # min/max of a date or datetime
    return wire if isinstance(wire, str) else None


def _month_index(day: date) -> int:
    return day.year * 12 + day.month - 1


def _from_month_index(index: int) -> date:
    return date(index // 12, index % 12 + 1, 1)


def bucket_start(bucket: Bucket, day: date) -> date:
    """Return the start of the bucket holding `day` (weeks start on Monday)."""
    if bucket == "day":
        return day
    if bucket == "week":
        return day - timedelta(days=day.weekday())
    return day.replace(day=1)


def bucket_window(bucket: Bucket, limit: int, today: date) -> tuple[list[date], date]:
    """Return the starts of the last `limit` buckets up to today's, and the end of today's."""
    current = bucket_start(bucket, today)
    if bucket == "month":
        last = _month_index(current)
        starts = [_from_month_index(i) for i in range(last - limit + 1, last + 1)]
        return starts, _from_month_index(last + 1)
    step = timedelta(days=_WEEK if bucket == "week" else 1)
    starts = [current - step * i for i in range(limit - 1, -1, -1)]
    return starts, current + step


def bucket_key(bucket: Bucket, start: date) -> str:
    """Return the ISO key and label of a bucket: `YYYY-MM-DD`, or `YYYY-MM` for months."""
    return start.strftime("%Y-%m") if bucket == "month" else start.isoformat()


def as_bucket_date(value: object) -> date | None:
    """Read a bucket start as the driver returned it: a date, a timestamp or ISO text.

    Raises:
        ValueError: for anything else (never the value itself in the message).

    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            pass
    msg = f"unexpected date bucket value of type {type(value).__name__}"
    raise ValueError(msg)
