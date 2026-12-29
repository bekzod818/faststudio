"""Relation and range list filters over HTTP (M79, ADR-0032).

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set
(tests/_databases.py); with `-p tests._sync_engines` on the sync drivers too.
"""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.filter_models import Code, FilterBase, Lot, Sale, Shop
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models"
INT_MAX = 2**31 - 1


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id", "name")
    search_fields = ("name",)


class CodeAdmin(ModelAdmin, model=Code):
    identity = "codes"
    list_display = ("code", "title")


class LotAdmin(ModelAdmin, model=Lot):
    identity = "lots"
    list_display = ("ref", "title")


class SaleAdmin(ModelAdmin, model=Sale):
    identity = "sales"
    list_display = ("id", "shop_id", "qty")
    list_filter = (
        "shop_id",
        "home_shop_id",
        "code",
        "day",
        "at_naive",
        "at_aware",
        "qty",
        "big",
        "price",
        "ratio",
        "ratio32",
        "lot",
        "paid",
    )
    ordering = ("id",)
    can_export = True
    export_fields = ("id", "qty")


SALES = [
    # id, shop, home shop, code, day, naive, aware (UTC), qty, price, ratio, paid
    (1, 1, 1, "AB", date(2026, 3, 1), datetime(2026, 3, 1, 9), datetime(2026, 3, 1, 4), 1,
     Decimal("9.99"), 0.1, True),
    (2, 1, 2, "CD", date(2026, 3, 2), datetime(2026, 3, 1, 23, 59, 59),
     datetime(2026, 3, 29, 0, 59, 59), 5, Decimal("10.00"), 0.5, False),
    (3, 2, 2, None, date(2026, 3, 31), datetime(2026, 3, 31), datetime(2026, 3, 29, 1), 10,
     Decimal("100.50"), 1.5, False),
    (4, None, 3, "AB", None, None, None, -3, None, None, False),
    (5, 3, 1, None, date(2026, 4, 1), datetime(2026, 4, 1), datetime(2026, 10, 25, 0, 30),
     INT_MAX, Decimal(0), -2.5, True),
]  # fmt: skip


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/filters.db")
    tables = [Base.metadata.tables["admin_users"]]
    async with engine.begin() as conn:
        await conn.run_sync(FilterBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await conn.run_sync(FilterBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password("pw-admin"), is_admin=True)
        )
        session.add_all(
            [Shop(id=1, name="North"), Shop(id=2, name="South"), Shop(id=3, name="East")]
        )
        session.add_all([Code(code="AB", title="Alpha"), Code(code="CD", title="Charlie")])
        session.add_all(
            [
                Lot(ref=Decimal("12.50"), title="Twelve"),
                Lot(ref=Decimal("99999999.99"), title="Largest"),
            ]
        )
        await session.flush()
        for row in SALES:
            sale_id, shop, home, code, day, naive, aware, qty, price, ratio, paid = row
            session.add(
                Sale(
                    id=sale_id,
                    shop_id=shop,
                    home_shop_id=home,
                    code=code,
                    day=day,
                    at_naive=naive,
                    at_aware=None if aware is None else aware.replace(tzinfo=UTC),
                    qty=qty,
                    big=qty * 2**32,
                    price=price,
                    ratio=ratio,
                    # Exactly representable in single precision.
                    ratio32=None if ratio is None else {0.1: 0.25}.get(ratio, ratio),
                    lot=Decimal("12.50") if sale_id == 1 else None,
                    paid=paid,
                )
            )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(FilterBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await engine.dispose()


@pytest.fixture
async def api(
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    admin = Admin(app, engine=db, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key)
    for admin_class in (ShopAdmin, CodeAdmin, LotAdmin, SaleAdmin):
        admin.register(admin_class)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        await client.get("/admin/api/v1/auth/me")
        response = await client.post(
            "/admin/api/v1/auth/login",
            json={"username": "admin", "password": "pw-admin"},
            headers={"x-faststudio-csrf": client.cookies["faststudio_csrftoken"]},
        )
        assert response.status_code == 200
        yield client


async def _ids(api: httpx.AsyncClient, params: dict[str, str]) -> list[int]:
    response = await api.get(f"{API}/sales/items", params=params)
    assert response.status_code == 200, response.text
    body = response.json()
    ids = [int(row["pk"]) for row in body["items"]]
    assert body["total"] == len(ids)
    return ids


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"filter[qty][gte]": "2"}, [2, 3, 5]),
        ({"filter[qty][lte]": "5"}, [1, 2, 4]),
        ({"filter[qty][gte]": "1", "filter[qty][lte]": "5"}, [1, 2]),  # inclusive
        ({"filter[qty][gte]": "5", "filter[qty][lte]": "5"}, [2]),
        ({"filter[qty][gte]": str(INT_MAX)}, [5]),
        ({"filter[big][gte]": str(5 * 2**32)}, [2, 3, 5]),
        ({"filter[big][lte]": str(-3 * 2**32)}, [4]),
        ({"filter[price][gte]": "10.00"}, [2, 3]),
        ({"filter[price][lte]": "9.99"}, [1, 5]),
        ({"filter[price][gte]": "9.991"}, [2, 3]),
        ({"filter[ratio][gte]": "0.5"}, [2, 3]),
        ({"filter[ratio][lte]": "0"}, [5]),
        # Bounds compare exactly, whatever the column's precision or range
        # (bound without the column's precision, not cast to it):
        # past Numeric(10, 2)'s range, and finer than its scale.
        ({"filter[price][gte]": "100000000"}, []),
        ({"filter[price][lte]": "100000000"}, [1, 2, 3, 5]),
        ({"filter[price][gte]": "-100000000"}, [1, 2, 3, 5]),
        ({"filter[price][lte]": "9.989"}, [5]),
        ({"filter[price][lte]": "9.99999999"}, [1, 5]),
        # Past single precision's range, and finer than it.
        ({"filter[ratio32][gte]": "0.5"}, [2, 3]),
        ({"filter[ratio32][lte]": "0.25"}, [1, 5]),
        ({"filter[ratio32][gte]": "0.2500001"}, [2, 3]),
        ({"filter[ratio32][gte]": "1" + "0" * 39}, []),
        ({"filter[ratio32][lte]": "1" + "0" * 39}, [1, 2, 3, 5]),
        ({"filter[ratio32][gte]": "-" + "1" + "0" * 38}, [1, 2, 3, 5]),
        ({"filter[ratio][gte]": "1" + "0" * 39}, []),
    ],
)
async def test_number_ranges(
    api: httpx.AsyncClient, params: dict[str, str], expected: list[int]
) -> None:
    assert await _ids(api, params) == expected


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"filter[day][gte]": "2026-03-02"}, [2, 3, 5]),
        ({"filter[day][gte]": "2026-03-02", "filter[day][lte]": "2026-03-31"}, [2, 3]),
        ({"filter[day][lte]": "2026-03-01"}, [1]),
    ],
)
async def test_date_ranges(
    api: httpx.AsyncClient, params: dict[str, str], expected: list[int]
) -> None:
    assert await _ids(api, params) == expected


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        # Naive columns compare wall-clock time.
        ({"filter[at_naive][lte]": "2026-03-01T09:00:59.999999"}, [1]),  # end of the minute
        ({"filter[at_naive][lte]": "2026-03-01T08:59:59.999999"}, []),
        ({"filter[at_naive][lte]": "2026-03-01T23:59:59.999999"}, [1, 2]),  # end of the day
        ({"filter[at_naive][gte]": "2026-03-31T00:00"}, [3, 5]),
        # Aware columns: an offset is converted to UTC; no offset is UTC.
        ({"filter[at_aware][gte]": "2026-03-01T09:00+05:00"}, [1, 2, 3, 5]),
        ({"filter[at_aware][gte]": "2026-03-01T09:00:01+05:00"}, [2, 3, 5]),
        ({"filter[at_aware][gte]": "2026-03-01T04:00"}, [1, 2, 3, 5]),
        ({"filter[at_aware][gte]": "2026-03-01T04:00Z"}, [1, 2, 3, 5]),
        ({"filter[at_aware][lte]": "2026-03-01T03:59:59Z"}, []),
        # Berlin's spring switch (2026-03-29, 02:00 +01:00 becomes 03:00 +02:00).
        ({"filter[at_aware][lte]": "2026-03-29T01:59:59+01:00"}, [1, 2]),
        ({"filter[at_aware][gte]": "2026-03-29T03:00+02:00"}, [3, 5]),
        # The autumn switch repeats 02:30: the offset tells the two apart.
        ({"filter[at_aware][gte]": "2026-10-25T02:30+02:00"}, [5]),
        ({"filter[at_aware][gte]": "2026-10-25T02:30+01:00"}, []),
    ],
)
async def test_datetime_ranges(
    api: httpx.AsyncClient, params: dict[str, str], expected: list[int]
) -> None:
    assert await _ids(api, params) == expected


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"filter[shop_id]": "1"}, [1, 2]),
        ({"filter[shop_id]": "null"}, [4]),
        ({"filter[shop_id]": "999"}, []),  # no such shop: just no rows
        ({"filter[home_shop_id]": "2"}, [2, 3]),
        ({"filter[code]": "AB"}, [1, 4]),
        ({"filter[code]": "null"}, [3, 5]),
        ({"filter[code]": "ZZ"}, []),
        ({"filter[shop_id]": "1", "filter[qty][gte]": "2", "filter[paid]": "false"}, [2]),
        # A decimal key compares exactly, past the column's range or scale too.
        ({"filter[lot]": "12.50"}, [1]),
        ({"filter[lot]": "12.5"}, [1]),
        ({"filter[lot]": "12.501"}, []),
        ({"filter[lot]": "100000000"}, []),
        ({"filter[lot]": "-" + "9" * 38}, []),
        ({"filter[lot]": "null"}, [2, 3, 4, 5]),
    ],
)
async def test_relation_filters(
    api: httpx.AsyncClient, params: dict[str, str], expected: list[int]
) -> None:
    assert await _ids(api, params) == expected


@pytest.mark.parametrize(
    "params",
    [
        {"filter[qty]": "1"},
        {"filter[qty][gte]": "1.5"},
        {"filter[qty][gte]": str(INT_MAX + 1)},
        {"filter[price][gte]": "1e3"},
        {"filter[qty][gte]": "5", "filter[qty][lte]": "4"},
        {"filter[at_naive][gte]": "2026-03-01T09:00+05:00"},
        {"filter[at_aware][gte]": "2026-03-01"},
        {"filter[day][gte]": "2026-02-30"},
        {"filter[shop_id]": "x"},
        {"filter[shop_id][gte]": "1"},
        {"filter[home_shop_id]": "null"},
        {"filter[qty][gt]": "1"},
        {"filter[note][gte]": "1"},
        # Decimal keys: plain notation of at most 40 characters, like numbers.
        {"filter[lot]": "1E+999999"},
        {"filter[lot]": "1e2"},
        {"filter[lot]": "NaN"},
        {"filter[lot]": "Infinity"},
        {"filter[lot]": "1" * 41},
        {"filter[lot]": " 1"},
    ],
)
async def test_invalid_filters_are_400(api: httpx.AsyncClient, params: dict[str, str]) -> None:
    response = await api.get(f"{API}/sales/items", params=params)
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["code"] == "invalid_query"
    assert error["details"] is None
    for value in params.values():
        if len(value) > 3:
            assert value not in error["message"]


async def test_the_plus_of_an_offset_must_be_encoded(api: httpx.AsyncClient) -> None:
    """A raw `+` in a query string is a space: the value is refused, never misread."""
    raw = f"{API}/sales/items?filter[at_aware][gte]=2026-03-01T09:00+05:00"
    assert (await api.get(raw)).status_code == 400
    encoded = f"{API}/sales/items?filter%5Bat_aware%5D%5Bgte%5D=2026-03-01T09%3A00%2B05%3A00"
    assert (await api.get(encoded)).status_code == 200


async def test_exports_take_the_same_filters(api: httpx.AsyncClient) -> None:
    response = await api.get(
        f"{API}/sales/export",
        params={
            "format": "csv",
            "filter[qty][gte]": "2",
            "filter[at_aware][lte]": "2026-03-29T03:00+02:00",
            "filter[shop_id]": "2",
        },
    )
    assert response.status_code == 200, response.text
    rows = list(csv.reader(io.StringIO(response.text.lstrip("\ufeff"))))
    assert [row[0] for row in rows[1:]] == ["3"]
    refused = await api.get(f"{API}/sales/export", params={"format": "csv", "filter[qty]": "1"})
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "invalid_query"


async def test_meta_describes_the_filters(api: httpx.AsyncClient) -> None:
    meta = (await api.get("/admin/api/v1/meta")).json()
    sales = next(m for m in meta["models"] if m["identity"] == "sales")
    assert {f["field"]: f["kind"] for f in sales["list_filter"]} == {
        "shop_id": "relation",
        "home_shop_id": "relation",
        "code": "relation",
        "day": "date_range",
        "at_naive": "datetime_range",
        "at_aware": "datetime_range",
        "qty": "number_range",
        "big": "number_range",
        "price": "number_range",
        "ratio": "number_range",
        "ratio32": "number_range",
        "lot": "relation",
        "paid": "boolean",
    }
    assert all(f["choices"] == [] for f in sales["list_filter"])


# --------------------------------------------------------------------------- choices `value`


async def test_choices_value_returns_one_choice(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/sales/fields/shop_id/choices", params={"value": "2"})
    assert response.status_code == 200
    assert response.json() == {"items": [{"value": "2", "label": "South"}], "total": 1}
    code = await api.get(f"{API}/sales/fields/code/choices", params={"value": "CD"})
    assert code.json() == {"items": [{"value": "CD", "label": "Charlie"}], "total": 1}


@pytest.mark.parametrize("value", ["999", "abc", "", "1.0", str(INT_MAX + 1)])
async def test_choices_value_unknown_is_404(api: httpx.AsyncClient, value: str) -> None:
    response = await api.get(f"{API}/sales/fields/shop_id/choices", params={"value": value})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize(
    "value",
    [
        "1E+999999",
        "100000000",
        "1" * 41,
        "NaN",
        "12.501",
        "12.500000000000000000000000000001",
        "0E+999999",
        "0E-999999",
    ],
)
async def test_choices_value_of_a_decimal_key_never_fails(
    api: httpx.AsyncClient, value: str
) -> None:
    """A key the target column cannot hold is just not found, never a 500."""
    response = await api.get(f"{API}/sales/fields/lot/choices", params={"value": value})
    assert response.status_code == 404, response.text


async def test_choices_value_of_a_decimal_key(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/sales/fields/lot/choices", params={"value": "12.5"})
    assert response.status_code == 200, response.text
    assert response.json()["items"][0]["label"] == "Twelve"


@pytest.mark.parametrize(
    "params",
    [
        {"value": "1", "page": "1"},
        {"value": "1", "q": "n"},
        {"value": "1", "filter[x]": "1"},
    ],
)
async def test_choices_value_stands_alone(api: httpx.AsyncClient, params: dict[str, Any]) -> None:
    response = await api.get(f"{API}/sales/fields/shop_id/choices", params=params)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_query"


async def test_choices_value_twice_is_400(api: httpx.AsyncClient) -> None:
    response = await api.get(f"{API}/sales/fields/shop_id/choices?value=1&value=2")
    assert response.status_code == 400
