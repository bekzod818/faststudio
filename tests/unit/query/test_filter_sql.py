"""Filter SQL is built in `query/` from the allowlist, with bound parameters only (ADR-0032 §2)."""

from __future__ import annotations

import ast
import re
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi import FastAPI
from sqlalchemy import ClauseElement, true
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncEngine

import faststudio
from faststudio import Admin, ModelAdmin
from faststudio.query._list import export_statements, filter_conditions, list_statements
from faststudio.query._params import Bounds, parse_list_params
from faststudio.registry import RegisteredModel
from tests._stubs import StubAuthBackend
from tests.factories.filter_models import Sale, Shop

SQLITE: Dialect = sqlite.dialect()
DIALECTS: list[Dialect] = [SQLITE, postgresql.dialect(), mysql.dialect()]  # type: ignore[no-untyped-call]
#: Text that must never reach the SQL text: every value is a bound parameter.
MARKERS = ("98765", "4321.75", "2031-07-09", "2032", "13579", "O'Brien;--")


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id", "name")


class SaleAdmin(ModelAdmin, model=Sale):
    identity = "sales"
    list_display = ("id", "shop_id")
    list_filter = ("shop_id", "day", "at_naive", "at_aware", "qty", "price", "ratio", "paid")


@pytest.fixture
def sales(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> RegisteredModel:
    admin = Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)
    admin.register(ShopAdmin)
    admin.register(SaleAdmin)
    return admin._registry.get("sales")


ITEMS = [
    ("filter[shop_id]", "98765"),
    ("filter[qty][gte]", "13579"),
    ("filter[price][lte]", "4321.75"),
    ("filter[day][gte]", "2031-07-09"),
    ("filter[at_naive][lte]", "2032-01-02T03:04"),
    ("filter[at_aware][gte]", "2032-01-02T03:04+05:00"),
    ("filter[ratio][gte]", "0.5"),
]


@pytest.mark.parametrize("dialect", DIALECTS, ids=lambda d: d.name)
def test_values_are_bound_parameters(sales: RegisteredModel, dialect: Dialect) -> None:
    params = parse_list_params(ITEMS, sales, 100, max_list_offset=10_000)
    page, count = list_statements(sales, params, true())
    rows, _ = export_statements(sales, params, true(), 10)
    for statement in (page, count, rows):
        compiled = statement.compile(dialect=dialect)
        sql = str(compiled)
        for marker in MARKERS:
            assert marker not in sql
        bound = list(compiled.params.values())
        assert 98765 in bound
        assert 13579 in bound
        assert Decimal("4321.75") in bound
        assert date(2031, 7, 9) in bound
        assert datetime(2032, 1, 2, 3, 4) in bound
        assert datetime(2032, 1, 1, 22, 4, tzinfo=UTC) in bound


def test_a_string_key_is_bound_too(sales: RegisteredModel) -> None:
    conditions = filter_conditions(sales, {"shop_id": "O'Brien;--"})
    compiled = conditions[0].compile(dialect=DIALECTS[1])
    assert "O'Brien" not in str(compiled)
    assert list(compiled.params.values()) == ["O'Brien;--"]


def _sql(clause: ClauseElement) -> str:
    return str(clause.compile(dialect=SQLITE))


def test_conditions_per_filter(sales: RegisteredModel) -> None:
    both, only_low, only_high, null, equal = filter_conditions(
        sales,
        {
            "qty": Bounds(gte=1, lte=2),
            "price": Bounds(gte=Decimal(1)),
            "day": Bounds(lte=date(2026, 1, 1)),
            "shop_id": None,
            "paid": True,
        },
    )
    assert _sql(both) == "f_sales.qty >= ? AND f_sales.qty <= ?"
    assert _sql(only_low) == "f_sales.price >= ?"
    assert _sql(only_high) == "f_sales.day <= ?"
    assert _sql(null) == "f_sales.shop_id IS NULL"
    assert _sql(equal) == "f_sales.paid = 1"  # `== True` is SQLAlchemy's own constant


def test_only_allowlisted_columns_reach_the_where_clause(sales: RegisteredModel) -> None:
    params = parse_list_params(ITEMS, sales, 100, max_list_offset=10_000)
    page, _ = list_statements(sales, params, true())
    assert page.whereclause is not None
    where = _sql(page.whereclause)
    columns = set(re.findall(r"f_sales\.(\w+)", where))
    assert columns == {"shop_id", "qty", "price", "day", "at_naive", "at_aware", "ratio"}
    assert columns <= set(sales.list_filter)


def test_comparisons_are_built_only_in_query() -> None:
    """`>=` / `<=` on a filter's column appear only in `query/` (the list SQL owner)."""
    package = Path(faststudio.__file__).parent
    for path in sorted(package.rglob("*.py")):
        if path.parent.name == "query":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in {"gte", "lte"}:
                pytest.fail(f"{path.relative_to(package)} reads filter bounds outside query/")
