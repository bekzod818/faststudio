"""Dashboard numbers, bucket arithmetic and pinned per-dialect SQL (ADR-0024 §5-7, M46).

The databases themselves run in tests/integration/api/test_dashboard.py (SQLite
always, PostgreSQL and MySQL in CI); these tests pin the expressions each
dialect gets and the Python normalization of whatever the drivers return.
"""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Select, true
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine import Dialect

from faststudio import ConfigurationError, ModelAdmin
from faststudio.api._dashboard import (
    as_bucket_date,
    bucket_key,
    bucket_window,
    mean,
    normalize,
    utc_now,
)
from faststudio.query._dashboard import (
    bucket_source,
    category_chart_statement,
    category_rest_statement,
    date_chart_statement,
    metric_statement,
    records_statement,
)
from faststudio.registry import RegisteredModel, resolve_model_admin
from tests.factories.dashboard_models import Order, Status


class OrderAdmin(ModelAdmin, model=Order):
    list_display = ("id", "title", "status")
    list_filter = ("status", "paid")
    exclude = ("secret",)


@pytest.fixture(scope="module")
def orders() -> RegisteredModel:
    return resolve_model_admin(OrderAdmin, max_page_size=100)


# --------------------------------------------------------------------------- numbers (§5)

NUMBERS: list[tuple[str, str | None, object, object]] = [
    # (aggregate, field, database value, JSON value)
    ("count", None, 5, 5),
    ("count", None, Decimal(7), 7),
    ("sum", "qty", 12, 12),
    ("sum", "qty", Decimal(12), 12),  # SUM(int) is a decimal on PostgreSQL and MySQL
    ("sum", "qty", None, 0),
    ("sum", "big", 2**53 - 1, 2**53 - 1),
    ("sum", "big", Decimal(2**53), str(2**53)),  # the safe-integer rule
    ("sum", "big", -(2**60), str(-(2**60))),
    ("min", "qty", 3, 3),
    ("max", "big", 2**60, str(2**60)),
    ("min", "qty", None, None),
    ("avg", "qty", Decimal("2.5000"), 2.5),
    ("avg", "qty", 2.5, 2.5),
    ("avg", "qty", None, None),
    ("sum", "price", Decimal("12.5"), "12.50"),
    ("sum", "price", 12.5, "12.50"),  # SQLite
    ("sum", "price", None, "0.00"),
    ("avg", "price", Decimal("1.005"), "1.00"),  # half-even
    ("avg", "price", Decimal("1.015"), "1.02"),
    ("avg", "price", 2.675, "2.68"),
    ("avg", "price", Decimal("12345678.123456789012345678901234567"), "12345678.12"),
    ("min", "price", Decimal("-3"), "-3.00"),
    ("max", "price", None, None),
    ("max", "price", Decimal("NaN"), None),
    ("sum", "weight", 3, 3.0),
    ("sum", "weight", Decimal("1.5"), 1.5),
    ("sum", "weight", None, 0.0),
    ("avg", "weight", 0.25, 0.25),
    ("max", "weight", float("nan"), None),
    ("min", "weight", None, None),
    ("min", "day", date(2026, 1, 2), "2026-01-02"),
    ("max", "placed_at", datetime(2026, 1, 2, 3, 4, 5), "2026-01-02T03:04:05"),
    ("max", "placed_tz", datetime(2026, 1, 2, 3, 4, tzinfo=UTC), "2026-01-02T03:04:00+00:00"),
    ("min", "day", None, None),
]


@pytest.mark.parametrize(("aggregate", "field", "value", "expected"), NUMBERS)
def test_numbers_are_normalized(
    orders: RegisteredModel, aggregate: Any, field: str | None, value: object, expected: object
) -> None:
    spec = None if field is None else orders.field_specs[field]
    result = normalize(aggregate, spec, value)
    assert result == expected
    assert type(result) is type(expected)


def test_a_numeric_without_scale_keeps_the_database_digits(orders: RegisteredModel) -> None:
    import dataclasses  # noqa: PLC0415

    spec = dataclasses.replace(orders.field_specs["price"], scale=None)
    assert normalize("avg", spec, Decimal("2.50")) == "2.50"
    assert normalize("sum", spec, None) == "0"
    assert normalize("sum", spec, Decimal("2E+4")) == "20000"  # asyncpg, #144
    # An average that does not divide evenly keeps 28 significant digits.
    assert normalize("avg", spec, mean(spec, Decimal(4), 3)) == "1.333333333333333333333333333"
    assert normalize("avg", spec, mean(spec, Decimal(5), 2)) == "2.5"


# --------------------------------------------------------------------------- buckets (§6)


def test_the_clock_is_utc() -> None:
    before = datetime.now(UTC)
    now = utc_now()
    assert now.tzinfo is UTC
    assert before <= now <= datetime.now(UTC)


@pytest.mark.parametrize(
    ("bucket", "limit", "today", "starts", "end"),
    [
        ("day", 3, date(2026, 6, 17), ["2026-06-15", "2026-06-16", "2026-06-17"], "2026-06-18"),
        ("day", 1, date(2026, 12, 31), ["2026-12-31"], "2027-01-01"),
        # 2026-06-17 is a Wednesday: weeks start on Monday (ISO).
        ("week", 2, date(2026, 6, 17), ["2026-06-08", "2026-06-15"], "2026-06-22"),
        ("week", 1, date(2026, 6, 15), ["2026-06-15"], "2026-06-22"),
        ("week", 1, date(2026, 6, 21), ["2026-06-15"], "2026-06-22"),
        ("month", 3, date(2026, 1, 31), ["2025-11", "2025-12", "2026-01"], "2026-02-01"),
        ("month", 1, date(2026, 12, 1), ["2026-12"], "2027-01-01"),
        ("month", 14, date(2026, 2, 28), None, "2026-03-01"),
    ],
)
def test_bucket_windows(
    bucket: Any, limit: int, today: date, starts: list[str] | None, end: str
) -> None:
    window, window_end = bucket_window(bucket, limit, today)
    assert len(window) == limit
    if starts is not None:
        assert [bucket_key(bucket, start) for start in window] == starts
    else:
        assert window[0] == date(2025, 1, 1)
    assert window_end == date.fromisoformat(end)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (date(2026, 6, 15), date(2026, 6, 15)),
        (datetime(2026, 6, 15, 0, 0), date(2026, 6, 15)),
        ("2026-06-15", date(2026, 6, 15)),
        ("2026-06-01 00:00:00", date(2026, 6, 1)),
        (None, None),
    ],
)
def test_bucket_values_from_every_driver(value: object, expected: date | None) -> None:
    assert as_bucket_date(value) == expected


@pytest.mark.parametrize("value", ["15/06/2026", 20260615, b"2026-06-15"])
def test_unknown_bucket_values_are_errors(value: object) -> None:
    with pytest.raises(ValueError, match="bucket"):
        as_bucket_date(value)


# --------------------------------------------------------------------------- SQL (§6-7)


def _sql(statement: Select[Any], dialect: Dialect) -> str:
    return str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True}))


def _chart(
    orders: RegisteredModel, field: str, bucket: Any, dialect: Dialect, aggregate: Any = "count"
) -> str:
    source = bucket_source(orders.field_specs[field], dialect.name)
    statement = date_chart_statement(
        orders,
        group_by=field,
        source=source,
        bucket=bucket,
        aggregate=aggregate,
        field=None if aggregate == "count" else "qty",
        filters={},
        start=date(2026, 6, 1),
        end=date(2026, 6, 8),
        dialect=dialect.name,
        criterion=true(),
    )
    return " ".join(_sql(statement, dialect).split())


PG: Dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
MY: Dialect = mysql.dialect()
LITE: Dialect = sqlite.dialect()


@pytest.mark.parametrize(
    ("field", "dialect", "source"),
    [
        ("placed_tz", PG, "aware"),
        ("placed_at", PG, "naive"),
        ("stamp", PG, "naive"),  # TIMESTAMP without time zone
        ("day", PG, "date"),
        ("stamp", MY, "mysql_timestamp"),
        ("placed_tz", MY, "naive"),  # DATETIME: MySQL keeps no offset
        ("placed_at", LITE, "naive"),
        ("placed_tz", LITE, "naive"),
        ("day", LITE, "date"),
    ],
)
def test_bucket_sources(orders: RegisteredModel, field: str, dialect: Dialect, source: str) -> None:
    assert bucket_source(orders.field_specs[field], dialect.name) == source


@pytest.mark.parametrize(
    ("field", "bucket", "expected"),
    [
        ("placed_tz", "day", "date_trunc('day', d_orders.placed_tz AT TIME ZONE 'UTC')"),
        ("placed_tz", "week", "date_trunc('week', d_orders.placed_tz AT TIME ZONE 'UTC')"),
        ("placed_at", "month", "date_trunc('month', d_orders.placed_at)"),
        ("day", "week", "date_trunc('week', CAST(d_orders.day AS TIMESTAMP WITHOUT TIME ZONE))"),
    ],
)
def test_postgresql_buckets(
    orders: RegisteredModel, field: str, bucket: Any, expected: str
) -> None:
    sql = _chart(orders, field, bucket, PG)
    assert expected in sql
    assert f"d_orders.{field} >= '2026-06-01" in sql
    assert f"d_orders.{field} < '2026-06-08" in sql
    assert "GROUP BY anon_1.bucket" in sql


@pytest.mark.parametrize(
    ("field", "bucket", "expected"),
    [
        ("stamp", "day", "date(convert_tz(d_orders.stamp, @@session.time_zone, '+00:00'))"),
        ("placed_at", "day", "date(d_orders.placed_at)"),
        (
            "placed_at",
            "week",
            "date_sub(date(d_orders.placed_at), INTERVAL weekday(date(d_orders.placed_at)) DAY)",
        ),
        ("day", "month", "date_format(date(d_orders.day), '%%Y-%%m-01')"),
    ],
)
def test_mysql_buckets(orders: RegisteredModel, field: str, bucket: Any, expected: str) -> None:
    assert expected in _chart(orders, field, bucket, MY)


def test_mysql_timestamp_windows_compare_in_utc_and_keep_failed_conversions(
    orders: RegisteredModel,
) -> None:
    sql = _chart(orders, "stamp", "day", MY)
    converted = "convert_tz(d_orders.stamp, @@session.time_zone, '+00:00')"
    assert f"{converted} >= '2026-06-01" in sql
    assert f"{converted} < '2026-06-08" in sql
    # A NULL conversion of a non-NULL value must reach the result (an error, not an empty chart).
    assert f"{converted} IS NULL AND d_orders.stamp IS NOT NULL" in sql


@pytest.mark.parametrize(
    ("field", "bucket", "expected"),
    [
        ("placed_at", "day", "date(d_orders.placed_at)"),
        ("placed_at", "week", "date(d_orders.placed_at, '-6 days', 'weekday 1')"),
        ("day", "month", "strftime('%Y-%m-01', d_orders.day)"),
    ],
)
def test_sqlite_buckets(orders: RegisteredModel, field: str, bucket: Any, expected: str) -> None:
    assert expected in _chart(orders, field, bucket, LITE)


def test_unknown_dialects_are_refused(orders: RegisteredModel) -> None:
    spec = orders.field_specs["placed_at"]
    with pytest.raises(ConfigurationError, match="mssql"):
        date_chart_statement(
            orders,
            group_by="placed_at",
            source=bucket_source(spec, "mssql"),
            bucket="day",
            aggregate="count",
            field=None,
            filters={},
            start=date(2026, 6, 1),
            end=date(2026, 6, 8),
            dialect="mssql",
            criterion=true(),
        )


def test_aggregates_read_through_a_scoped_subquery(orders: RegisteredModel) -> None:
    scope = Order.level < 5
    statement = metric_statement(
        orders, aggregate="sum", field="price", filters={"status": Status.PAID}, criterion=scope
    )
    sql = " ".join(_sql(statement, LITE).split())
    assert sql.startswith("SELECT sum(anon_1.value) AS sum_1 FROM (SELECT d_orders.price AS value")
    assert "WHERE d_orders.level < 5 AND d_orders.status = 'PAID'" in sql
    counted = " ".join(
        _sql(
            metric_statement(
                orders, aggregate="count", field=None, filters={"status": None}, criterion=scope
            ),
            LITE,
        ).split()
    )
    assert counted.startswith("SELECT count(*) AS count_1 FROM (SELECT d_orders.id")
    assert "d_orders.status IS NULL" in counted


def test_category_ranking_is_portable(orders: RegisteredModel) -> None:
    statement = category_chart_statement(
        orders,
        group_by="region_id",
        aggregate="avg",
        field="weight",
        filters={},
        limit=4,
        criterion=true(),
    )
    for dialect in (PG, MY, LITE):
        sql = " ".join(_sql(statement, dialect).split())
        assert "NULLS" not in sql  # MySQL has no NULLS FIRST/LAST
        assert (
            "ORDER BY avg(anon_1.value) IS NULL, avg(anon_1.value) DESC, "
            "anon_1.grp IS NULL, anon_1.grp" in sql
        )
        assert sql.endswith(("LIMIT 4", "LIMIT 4 OFFSET 0"))


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ([1, 2], "anon_1.grp IS NULL OR (anon_1.grp NOT IN (1, 2))"),
        ([1, None], "anon_1.grp IS NOT NULL AND (anon_1.grp NOT IN (1))"),
        ([None], "anon_1.grp IS NOT NULL"),
        ([], "FROM d_orders WHERE 1 = 1) AS anon_1 WHERE 1 = 1"),
    ],
)
def test_the_rest_of_the_categories(
    orders: RegisteredModel, keys: list[object], expected: str
) -> None:
    statement = category_rest_statement(
        orders,
        group_by="region_id",
        aggregate="count",
        field=None,
        filters={},
        top=keys,
        criterion=true(),
    )
    assert expected in " ".join(_sql(statement, LITE).split())


def test_the_rest_of_the_categories_is_scoped(orders: RegisteredModel) -> None:
    statement = category_rest_statement(
        orders,
        group_by="region_id",
        aggregate="count",
        field=None,
        filters={},
        top=[1],
        criterion=Order.level < 5,
    )
    assert "d_orders.level < 5" in " ".join(_sql(statement, LITE).split())


def test_recent_records_load_only_their_fields(orders: RegisteredModel) -> None:
    statement = records_statement(
        orders, fields=("title",), ordering=(("title", True),), limit=3, criterion=Order.level < 5
    )
    sql = " ".join(_sql(statement, LITE).split())
    assert sql == (
        "SELECT d_orders.id, d_orders.title FROM d_orders WHERE d_orders.level < 5 "
        "ORDER BY d_orders.title DESC, d_orders.id ASC LIMIT 3 OFFSET 0"
    )
