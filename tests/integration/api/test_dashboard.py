"""Dashboard widgets over HTTP (ADR-0024, M46).

`/meta` lists the widgets an admin may see; `GET /dashboard/{id}` computes one
widget through the scoped query builders. Runs on SQLite, and on PostgreSQL
and MySQL when their throwaway URLs are set (the dialect-specific time zone
tests run only there).

Users (from `tests/factories/auth_models.py`):
- "root": a superuser, unscoped;
- "editor": views orders and regions, scoped to `level < 5` on both;
- "blind": views orders only (region labels are keys);
- "nobody": no permissions.

The clock is fixed at Wednesday 2026-06-17 12:00 UTC.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ColumnElement, event, insert, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio._i18n import CATALOGS
from faststudio.auth.permissions import current_admin
from faststudio.dashboard import Chart, Metric, RecentRecords
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import (
    AuthBase,
    AuthPermission,
    AuthUser,
    PermBackend,
    user_permissions,
)
from tests.factories.dashboard_models import DashBase, Order, Region, Status
from tests.factories.models import Team

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
NOW = datetime(2026, 6, 17, 12, 0, tzinfo=UTC)  # a Wednesday
HIDDEN = 9

USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "editor": ("d_orders.view", "d_regions.view"),
    "blind": ("d_orders.view",),
    "nobody": (),
}


def _unscoped(request: Request) -> bool:
    return current_admin(request).username == "root"


class OrderAdmin(ModelAdmin, model=Order):
    list_display = ("id", "title", "status", "region_id")
    list_filter = ("status", "paid")
    ordering = ("-placed_at",)
    exclude = ("secret",)

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if _unscoped(request) else Order.level < HIDDEN


class RegionAdmin(ModelAdmin, model=Region):
    list_display = ("id", "name")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if _unscoped(request) else Region.level < HIDDEN


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/dashboard.db")
    async with engine.begin() as conn:
        for base in (DashBase, AuthBase):
            await conn.run_sync(base.metadata.drop_all)
            await conn.run_sync(base.metadata.create_all)
    password_hash = hash_password(PASSWORD)
    codenames = sorted({c for granted in USERS.values() for c in granted})
    async with AsyncSession(engine) as session:
        session.add_all(AuthPermission(id=i, codename=c) for i, c in enumerate(codenames, 1))
        ids = {c: i for i, c in enumerate(codenames, 1)}
        session.add_all(
            AuthUser(id=i, username=name, password_hash=password_hash, is_superuser=name == "root")
            for i, name in enumerate(USERS, 1)
        )
        session.add_all(
            [
                Region(id=1, name="North"),
                Region(id=2, name="South"),
                Region(id=3, name="Hidden", level=HIDDEN),
                Region(id=4, name="Other"),
            ]
        )
        await session.flush()
        names = list(USERS)
        await session.execute(
            insert(user_permissions),
            [
                {"user_id": names.index(user) + 1, "permission_id": ids[c]}
                for user, granted in USERS.items()
                for c in granted
            ],
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            for base in (DashBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture(autouse=True)
def _fixed_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("faststudio.api._dashboard.utc_now", lambda: NOW)


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.http.get(f"{API}{path}", params=params)

    async def widget(self, index: int) -> Any:
        response = await self.get(f"/dashboard/{index}")
        assert response.status_code == 200, response.text
        return response.json()

    async def widgets(self) -> list[dict[str, Any]]:
        response = await self.get("/meta")
        assert response.status_code == 200, response.text
        found: list[dict[str, Any]] = response.json()["dashboard"]
        return found


class Dash:
    """Mount an admin with the given widgets, add rows and sign in."""

    def __init__(self, app: FastAPI, db: AsyncEngine, secret_key: str, stack: AsyncExitStack):
        self.app, self.db, self.secret_key, self.stack = app, db, secret_key, stack

    def start(
        self,
        *widgets: object,
        admins: Sequence[type[ModelAdmin]] = (OrderAdmin, RegionAdmin),
        **options: Any,
    ) -> Admin:
        admin = Admin(
            self.app,
            engine=self.db,
            auth_backend=PermBackend(),
            secret_key=self.secret_key,
            dashboard=widgets,  # type: ignore[arg-type]  # some tests pass invalid widgets
            **options,
        )
        for admin_class in admins:
            admin.register(admin_class)
        return admin

    async def add(self, *rows: object) -> None:
        async with AsyncSession(self.db) as session:
            session.add_all(rows)
            await session.commit()

    async def sign_in(self, username: str) -> Client:
        transport = httpx.ASGITransport(self.app, raise_app_exceptions=False)
        http = await self.stack.enter_async_context(
            httpx.AsyncClient(transport=transport, base_url=ORIGIN)
        )
        await http.get(f"{API}/auth/me")
        response = await http.post(
            f"{API}/auth/login",
            json={"username": username, "password": PASSWORD},
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
        assert response.status_code == 200, response.text
        return Client(http)


@pytest.fixture
async def dash(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[Dash]:
    async with AsyncExitStack() as stack:
        yield Dash(app, db, secret_key, stack)


def _order(pk: int, **values: Any) -> Order:
    values.setdefault("title", f"order {pk}")
    return Order(id=pk, **values)


def _points(data: dict[str, Any]) -> list[tuple[Any, str, Any, bool]]:
    assert data["kind"] == "chart"
    return [(p["key"], p["label"], p["value"], p["other"]) for p in data["points"]]


# --------------------------------------------------------------------------- /meta


async def test_meta_lists_the_widgets_each_admin_may_see(dash: Dash) -> None:
    dash.start(
        Metric(Order, "Orders"),
        RecentRecords(Order, "Latest", ordering=("-placed_at",)),
        Chart(Order, "By status", group_by="status"),
        Chart(
            Order,
            "Revenue",
            group_by="placed_at",
            bucket="month",
            aggregate="sum",
            field="price",
            kind="line",
        ),
        Metric(Region, "Regions"),
        Metric(Team, "Never registered"),
        RecentRecords(Order, "Picked", ordering=("id",), fields=("title", "price"), limit=3),
    )
    root = await (await dash.sign_in("root")).widgets()
    assert root == [
        {
            "id": "0",
            "kind": "metric",
            "title": "Orders",
            "identity": "d_orders",
            "fields": None,
            "chart_kind": None,
            "bucket": None,
            "aggregate": None,
            "group_label": None,
            "value_label": None,
        },
        {
            "id": "1",
            "kind": "records",
            "title": "Latest",
            "identity": "d_orders",
            "fields": ["id", "title", "status", "region_id"],
            "chart_kind": None,
            "bucket": None,
            "aggregate": None,
            "group_label": None,
            "value_label": None,
        },
        {
            "id": "2",
            "kind": "chart",
            "title": "By status",
            "identity": "d_orders",
            "fields": None,
            "chart_kind": "bar",
            "bucket": None,
            "aggregate": "count",
            "group_label": "Status",
            "value_label": "Count",
        },
        {
            "id": "3",
            "kind": "chart",
            "title": "Revenue",
            "identity": "d_orders",
            "fields": None,
            "chart_kind": "line",
            "bucket": "month",
            "aggregate": "sum",
            "group_label": "Placed at",
            "value_label": "Price",
        },
        {
            "id": "4",
            "kind": "metric",
            "title": "Regions",
            "identity": "d_regions",
            "fields": None,
            "chart_kind": None,
            "bucket": None,
            "aggregate": None,
            "group_label": None,
            "value_label": None,
        },
        {
            "id": "6",
            "kind": "records",
            "title": "Picked",
            "identity": "d_orders",
            "fields": ["title", "price"],
            "chart_kind": None,
            "bucket": None,
            "aggregate": None,
            "group_label": None,
            "value_label": None,
        },
    ]
    blind = await (await dash.sign_in("blind")).widgets()
    assert [w["id"] for w in blind] == ["0", "1", "2", "3", "6"]
    assert await (await dash.sign_in("nobody")).widgets() == []


async def test_without_widgets_meta_has_an_empty_dashboard(dash: Dash) -> None:
    dash.start()
    assert await (await dash.sign_in("root")).widgets() == []


async def test_unregistered_models_are_warned_about_once(
    dash: Dash, caplog: pytest.LogCaptureFixture
) -> None:
    dash.start(Metric(Order, "Orders"), Metric(Team, "Teams"), Chart(Team, "x", group_by="id"))
    root = await dash.sign_in("root")
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        assert [w["id"] for w in await root.widgets()] == ["0"]
        await root.widgets()
        assert (await root.get("/dashboard/1")).status_code == 404
    warnings = [r.getMessage() for r in caplog.records if "dashboard" in r.getMessage()]
    assert len(warnings) == 1
    assert "dashboard[1] (Metric 'Teams')" in warnings[0]
    assert "dashboard[2] (Chart 'x')" in warnings[0]
    assert "Team is not registered" in warnings[0]


# --------------------------------------------------------------------------- permissions


@pytest.mark.parametrize(
    ("username", "path", "status"),
    [
        ("root", "/dashboard/0", 200),
        ("root", "/dashboard/1", 200),
        ("root", "/dashboard/2", 404),  # never registered
        ("root", "/dashboard/3", 404),  # unknown id
        ("root", "/dashboard/x", 404),
        ("root", "/dashboard/-1", 404),
        ("root", "/dashboard/00", 404),  # one spelling per widget
        ("root", "/dashboard/１", 404),  # noqa: RUF001 - a non-ASCII digit
        ("root", "/dashboard/99999999999999999999", 404),
        ("editor", "/dashboard/1", 200),
        ("blind", "/dashboard/0", 200),
        ("blind", "/dashboard/1", 404),  # regions are hidden from "blind"
        ("nobody", "/dashboard/0", 404),
        ("nobody", "/dashboard/1", 404),
    ],
)
async def test_widget_routes(dash: Dash, username: str, path: str, status: int) -> None:
    dash.start(Metric(Order, "Orders"), Metric(Region, "Regions"), Metric(Team, "Teams"))
    client = await dash.sign_in(username)
    response = await client.get(path)
    assert response.status_code == status, response.text
    if status == 404:
        assert response.json()["error"]["code"] == "not_found"


async def test_the_model_level_view_hook_hides_widgets(
    dash: Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    dash.start(Metric(Order, "Orders"), Metric(Region, "Regions"))

    async def no_view(cls: type[ModelAdmin], request: Request, obj: object | None = None) -> bool:
        del cls, request, obj
        return False

    root = await dash.sign_in("root")
    monkeypatch.setattr(OrderAdmin, "has_view_permission", classmethod(no_view))
    assert [w["id"] for w in await root.widgets()] == ["1"]
    assert (await root.get("/dashboard/0")).status_code == 404


async def test_numbers_do_not_apply_the_per_object_view_hook(
    dash: Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Like list totals (documented): only model-level view and the scope apply."""
    dash.start(Metric(Order, "Orders"))
    await dash.add(_order(1), _order(2, level=1))

    async def not_level_one(
        cls: type[ModelAdmin], request: Request, obj: object | None = None
    ) -> bool:
        del cls, request
        return not (isinstance(obj, Order) and obj.level == 1)

    root = await dash.sign_in("root")
    monkeypatch.setattr(OrderAdmin, "has_view_permission", classmethod(not_level_one))
    assert (await root.widget(0))["value"] == 2


async def test_scoped_admins_see_their_own_numbers(dash: Dash) -> None:
    dash.start(
        Metric(Order, "Orders"),
        Metric(Order, "Paid", where={"status": "PAID"}),
        Chart(Order, "By region", group_by="region_id"),
        RecentRecords(Order, "Latest", ordering=("-id",), limit=3),
        Metric(Region, "Regions"),
    )
    await dash.add(
        _order(1, status=Status.PAID, region_id=1),
        _order(2, status=Status.PAID, region_id=3, level=HIDDEN),
        _order(3, status=Status.OPEN, region_id=3),
        _order(4, status=Status.PAID, region_id=2),
    )
    root_c, editor_c = await dash.sign_in("root"), await dash.sign_in("editor")
    blind_c = await dash.sign_in("blind")
    assert [(await c.widget(0))["value"] for c in (root_c, editor_c)] == [4, 3]
    assert [(await c.widget(1))["value"] for c in (root_c, editor_c)] == [3, 2]
    assert [(await c.widget(4))["value"] for c in (root_c, editor_c)] == [4, 3]
    # Labels follow list rules: the key when the target row is hidden or not viewable.
    assert _points(await root_c.widget(2)) == [
        (3, "Hidden", 2, False),
        (1, "North", 1, False),
        (2, "South", 1, False),
    ]
    assert _points(await editor_c.widget(2)) == [
        (1, "North", 1, False),
        (2, "South", 1, False),
        (3, "3", 1, False),
    ]
    assert _points(await blind_c.widget(2)) == [
        (1, "1", 1, False),
        (2, "2", 1, False),
        (3, "3", 1, False),
    ]


async def test_the_other_point_stays_in_scope(dash: Dash) -> None:
    dash.start(Chart(Order, "By region", group_by="region_id", limit=1))
    await dash.add(
        _order(1, region_id=1),
        _order(2, region_id=1),
        _order(3, region_id=2),
        _order(4, region_id=3, level=HIDDEN),
    )
    root_c, editor_c = await dash.sign_in("root"), await dash.sign_in("editor")
    assert _points(await root_c.widget(0)) == [(1, "North", 2, False), (None, "Other", 2, True)]
    # The hidden order is not in the editor's remainder either.
    assert _points(await editor_c.widget(0)) == [
        (1, "North", 2, False),
        (None, "Other", 1, True),
    ]


async def test_recent_records_are_list_rows(dash: Dash) -> None:
    dash.start(
        RecentRecords(Order, "Latest", ordering=("-placed_at",), limit=2),
        RecentRecords(
            Order, "By region", ordering=("region_id", "-id"), fields=("price", "region_id")
        ),
    )
    base = datetime(2026, 6, 1, 12, 0)
    await dash.add(
        _order(1, placed_at=base, price=Decimal("3.00"), region_id=1, status=Status.OPEN),
        _order(2, placed_at=base + timedelta(days=2), price=Decimal("1.00"), region_id=3),
        _order(3, placed_at=base + timedelta(days=3), price=Decimal("1.00"), level=HIDDEN),
        _order(4, placed_at=base + timedelta(days=1), price=Decimal("2.00"), region_id=2),
    )
    for username, pks in (("root", ["3", "2"]), ("editor", ["2", "4"]), ("blind", ["2", "4"])):
        client = await dash.sign_in(username)
        data = await client.widget(0)
        assert data["kind"] == "records"
        listed = (await client.get("/models/d_orders/items")).json()["items"]
        by_pk = {row["pk"]: row for row in listed}
        assert data["rows"] == [by_pk[pk] for pk in pks], username
    editor = await dash.sign_in("editor")
    cheap = await editor.widget(1)
    assert [(r["pk"], r["data"], r["labels"]) for r in cheap["rows"]] == [
        ("1", {"price": "3.00", "region_id": 1}, {"region_id": "North"}),
        ("4", {"price": "2.00", "region_id": 2}, {"region_id": "South"}),
        ("2", {"price": "1.00", "region_id": 3}, {"region_id": "3"}),  # a hidden region
    ]


# --------------------------------------------------------------------------- numbers (§5)

NUMBERS: list[tuple[Metric, object, object]] = [
    # (widget, value over the three rows, value over no rows)
    (Metric(Order, "count"), 3, 0),
    (Metric(Order, "sum int", aggregate="sum", field="qty"), 5, 0),
    (Metric(Order, "sum big", aggregate="sum", field="big"), str(2**53 + 1), 0),
    (Metric(Order, "min int", aggregate="min", field="qty"), 2, None),
    (Metric(Order, "max big", aggregate="max", field="big"), str(2**53), None),
    (Metric(Order, "avg int", aggregate="avg", field="qty"), 2.5, None),
    (Metric(Order, "sum numeric", aggregate="sum", field="price"), "12.25", "0.00"),
    (Metric(Order, "avg numeric", aggregate="avg", field="price"), "6.12", None),  # 6.125
    (Metric(Order, "min numeric", aggregate="min", field="price"), "2.25", None),
    (Metric(Order, "max numeric", aggregate="max", field="price"), "10.00", None),
    (Metric(Order, "sum float", aggregate="sum", field="weight"), 1.75, 0.0),
    (Metric(Order, "avg float", aggregate="avg", field="weight"), 0.875, None),
    (Metric(Order, "min float", aggregate="min", field="weight"), 0.25, None),
    (Metric(Order, "max float", aggregate="max", field="weight"), 1.5, None),
    (Metric(Order, "min date", aggregate="min", field="day"), "2026-01-02", None),
    (
        Metric(Order, "max datetime", aggregate="max", field="placed_at"),
        "2026-03-04T05:06:07",
        None,
    ),
]


@pytest.mark.parametrize("rows", ["three rows", "no rows"])
async def test_every_row_of_the_number_table(dash: Dash, rows: str) -> None:
    where = {"paid": True} if rows == "no rows" else None  # no row is paid
    dash.start(
        *(
            Metric(Order, m.title, aggregate=m.aggregate, field=m.field, where=where)
            for m, _, _ in NUMBERS
        )
    )
    await dash.add(
        _order(
            1,
            qty=2,
            big=2**53,
            price=Decimal("10.00"),
            weight=1.5,
            day=date(2026, 1, 2),
            placed_at=datetime(2026, 1, 2, 3, 4, 5),
        ),
        _order(
            2,
            qty=3,
            big=1,
            price=Decimal("2.25"),
            weight=0.25,
            day=date(2026, 3, 4),
            placed_at=datetime(2026, 3, 4, 5, 6, 7),
        ),
        _order(3),
    )
    root = await dash.sign_in("root")
    for index, (metric, full, none) in enumerate(NUMBERS):
        expected = none if where else full
        value = (await root.widget(index))["value"]
        assert (value, type(value)) == (expected, type(expected)), metric.title


async def test_datetime_extremes_are_wire_strings(dash: Dash) -> None:
    """`min`/`max` of an aware datetime read like the record itself."""
    dash.start(Metric(Order, "First", aggregate="min", field="placed_tz"))
    await dash.add(
        _order(1, placed_tz=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)),
        _order(2, placed_tz=datetime(2026, 2, 2, 3, 4, 5, tzinfo=UTC)),
    )
    root = await dash.sign_in("root")
    record = (await root.get("/models/d_orders/items/1")).json()
    assert (await root.widget(0))["value"] == record["data"]["placed_tz"]


# --------------------------------------------------------------------------- date buckets (§6)


async def test_day_buckets_fill_and_bound_the_window(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Count", group_by="placed_at", bucket="day", limit=5),
        Chart(Order, "Qty", group_by="placed_at", bucket="day", aggregate="sum", field="qty"),
        Chart(Order, "Avg", group_by="placed_at", bucket="day", aggregate="avg", field="qty"),
        Chart(Order, "Price", group_by="stamp", bucket="day", aggregate="sum", field="price"),
    )
    await dash.add(
        _order(
            1,
            placed_at=datetime(2026, 6, 17, 8, 0),
            stamp=datetime(2026, 6, 17, 8),
            qty=1,
            price=Decimal("0.75"),
        ),
        _order(2, placed_at=datetime(2026, 6, 17, 23, 59, 59), qty=2, price=Decimal("1.50")),
        _order(3, placed_at=datetime(2026, 6, 16, 23, 30), stamp=datetime(2026, 6, 16), qty=4),
        _order(4, placed_at=datetime(2026, 6, 14, 0, 0), qty=None, price=Decimal("2.00")),
        _order(5, placed_at=datetime(2026, 6, 13), stamp=datetime(2026, 6, 13), qty=8),
        _order(6, placed_at=datetime(2026, 6, 12, 23, 59), qty=16),  # before the window
        _order(7, placed_at=datetime(2026, 6, 18, 0, 0), qty=32),  # after it (future)
        _order(8, placed_at=None, qty=64),
    )
    root = await dash.sign_in("root")
    count = await root.widget(0)
    assert count["truncated"] is False
    assert _points(count) == [
        ("2026-06-13", "2026-06-13", 1, False),
        ("2026-06-14", "2026-06-14", 1, False),
        ("2026-06-15", "2026-06-15", 0, False),
        ("2026-06-16", "2026-06-16", 1, False),
        ("2026-06-17", "2026-06-17", 2, False),
    ]
    qty = _points(await root.widget(1))
    assert len(qty) == 12  # the default limit
    assert qty[-5:] == [
        ("2026-06-13", "2026-06-13", 8, False),
        ("2026-06-14", "2026-06-14", 0, False),  # a row without qty: sum 0
        ("2026-06-15", "2026-06-15", 0, False),  # no rows: 0
        ("2026-06-16", "2026-06-16", 4, False),
        ("2026-06-17", "2026-06-17", 3, False),
    ]
    assert qty[0][0] == "2026-06-06"
    avg = _points(await root.widget(2))
    assert [value for _, _, value, _ in avg[-5:]] == [8.0, None, None, 4.0, 1.5]
    price = _points(await root.widget(3))
    assert [(key, value) for key, _, value, _ in price[-5:]] == [
        ("2026-06-13", "0.00"),
        ("2026-06-14", "0.00"),
        ("2026-06-15", "0.00"),
        ("2026-06-16", "0.00"),
        ("2026-06-17", "0.75"),
    ]


async def test_week_buckets_start_on_monday(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Weeks", group_by="day", bucket="week", limit=3, kind="line"),
        Chart(Order, "Weeks (datetime)", group_by="placed_at", bucket="week", limit=2),
    )
    await dash.add(
        _order(1, day=date(2026, 6, 15), placed_at=datetime(2026, 6, 15, 0, 0)),  # Monday
        _order(2, day=date(2026, 6, 14), placed_at=datetime(2026, 6, 14, 23, 59)),  # Sunday
        _order(3, day=date(2026, 6, 8), placed_at=datetime(2026, 6, 8, 12)),
        _order(4, day=date(2026, 6, 1)),
        _order(5, day=date(2026, 5, 31)),  # before the window
        _order(6, day=date(2026, 6, 21), placed_at=datetime(2026, 6, 21, 23)),  # this week
        _order(7, day=date(2026, 6, 22), placed_at=datetime(2026, 6, 22)),  # next week
    )
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        ("2026-06-01", "2026-06-01", 1, False),
        ("2026-06-08", "2026-06-08", 2, False),
        ("2026-06-15", "2026-06-15", 2, False),
    ]
    assert _points(await root.widget(1)) == [
        ("2026-06-08", "2026-06-08", 2, False),
        ("2026-06-15", "2026-06-15", 2, False),
    ]


async def test_month_buckets(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Months", group_by="placed_tz", bucket="month", limit=3),
        Chart(Order, "Revenue", group_by="day", bucket="month", aggregate="sum", field="price"),
        Chart(Order, "Heaviest", group_by="day", bucket="month", aggregate="max", field="weight"),
    )
    utc = UTC
    await dash.add(
        _order(1, placed_tz=datetime(2026, 6, 17, 11, tzinfo=utc), day=date(2026, 6, 1)),
        _order(2, placed_tz=datetime(2026, 5, 31, 23, 30, tzinfo=utc), day=date(2026, 5, 31)),
        _order(3, placed_tz=datetime(2026, 4, 1, tzinfo=utc), day=date(2025, 7, 1)),
        _order(4, placed_tz=datetime(2026, 3, 31, 23, 59, tzinfo=utc), day=date(2025, 6, 30)),
        _order(5, placed_tz=datetime(2026, 7, 1, tzinfo=utc), day=date(2026, 7, 1)),
    )
    async with AsyncSession(dash.db) as session:
        for pk, price, weight in ((1, "1.25", 2.5), (2, "2.50", 0.5), (3, "4.00", None)):
            order = await session.get(Order, pk)
            assert order is not None
            order.price, order.weight = Decimal(price), weight
        await session.commit()
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        ("2026-04", "2026-04", 1, False),
        ("2026-05", "2026-05", 1, False),
        ("2026-06", "2026-06", 1, False),
    ]
    revenue = _points(await root.widget(1))
    assert len(revenue) == 12
    assert (revenue[0][0], revenue[0][2]) == ("2025-07", "4.00")
    assert [(key, value) for key, _, value, _ in revenue[-2:]] == [
        ("2026-05", "2.50"),
        ("2026-06", "1.25"),
    ]
    assert all(value == "0.00" for _, _, value, _ in revenue[1:-2])
    heaviest = _points(await root.widget(2))
    assert [value for _, _, value, _ in heaviest] == [None] * 10 + [0.5, 2.5]


async def test_buckets_use_the_scope_and_where(dash: Dash) -> None:
    dash.start(Chart(Order, "Paid", group_by="day", bucket="day", limit=2, where={"paid": True}))
    await dash.add(
        _order(1, day=date(2026, 6, 17), paid=True),
        _order(2, day=date(2026, 6, 17), paid=True, level=HIDDEN),
        _order(3, day=date(2026, 6, 16), paid=False),
    )
    root, editor = await dash.sign_in("root"), await dash.sign_in("editor")
    assert [p[2] for p in _points(await root.widget(0))] == [0, 2]
    assert [p[2] for p in _points(await editor.widget(0))] == [0, 1]


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_a_null_bucket_from_a_value_is_an_error(
    dash: Dash, caplog: pytest.LogCaptureFixture
) -> None:
    """An unconvertible stored value never becomes an empty or partial chart."""
    dash.start(Chart(Order, "Days", group_by="placed_at", bucket="day", limit=3))
    async with dash.db.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO d_orders (id, title, paid, level, placed_at) VALUES (1, 't', 0, 0, :v)"
            ),
            {"v": "2026-06-16 not a time"},
        )
    root = await dash.sign_in("root")
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await root.get("/dashboard/0")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert any("NULL date bucket" in r.getMessage() for r in caplog.records)
    assert "not a time" not in caplog.text


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_buckets_outside_the_window_are_errors(
    dash: Dash, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A driver or SQL change that moved buckets is a logged 500, not a wrong chart."""
    dash.start(Chart(Order, "Days", group_by="day", bucket="day", limit=3))
    await dash.add(_order(1, day=date(2026, 6, 17)))
    monkeypatch.setattr("faststudio.api._dashboard.as_bucket_date", lambda _: date(2026, 6, 1))
    root = await dash.sign_in("root")
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await root.get("/dashboard/0")
    assert response.status_code == 500
    assert "date bucket outside the window" in caplog.text


@pytest.mark.parametrize("db", ["sqlite"], indirect=True)
async def test_unreadable_buckets_are_errors(
    dash: Dash, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    dash.start(Chart(Order, "Days", group_by="day", bucket="day", limit=3))
    await dash.add(_order(1, day=date(2026, 6, 17)))

    def unreadable(value: object) -> date:
        raise ValueError("unexpected date bucket value of type bytes")

    monkeypatch.setattr("faststudio.api._dashboard.as_bucket_date", unreadable)
    root = await dash.sign_in("root")
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await root.get("/dashboard/0")
    assert response.status_code == 500
    assert "unexpected date bucket value of type bytes" in caplog.text


# --------------------------------------------------------------------------- categories (§6)


async def _seed_statuses(dash: Dash) -> None:
    """PAID x3, OPEN x2, VOID x2, no status x2, LATE x1."""
    rows = [
        (Status.PAID, 1),
        (Status.PAID, 2),
        (Status.PAID, 3),
        (Status.OPEN, 10),
        (Status.OPEN, 20),
        (Status.VOID, 5),
        (Status.VOID, None),
        (None, 7),
        (None, 9),
        (Status.LATE, 100),
    ]
    await dash.add(
        *(
            _order(pk, status=status, qty=qty, paid=pk % 2 == 0, region_id=(pk % 3) or None)
            for pk, (status, qty) in enumerate(rows, 1)
        )
    )


async def test_top_categories_with_other_for_counts(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Top 2", group_by="status", limit=2),
        Chart(Order, "Top 4", group_by="status", limit=4),
        Chart(Order, "All", group_by="status"),
    )
    await _seed_statuses(dash)
    root = await dash.sign_in("root")
    top2 = await root.widget(0)
    assert top2["truncated"] is False
    assert _points(top2) == [
        ("PAID", "Paid", 3, False),
        ("OPEN", "Open", 2, False),  # ties by key: OPEN < VOID < none
        (None, "Other", 5, True),
    ]
    assert _points(await root.widget(1)) == [
        ("PAID", "Paid", 3, False),
        ("OPEN", "Open", 2, False),
        ("VOID", "Void", 2, False),
        (None, "(none)", 2, False),  # the null group competes like any other
        (None, "Other", 1, True),
    ]
    assert _points(await root.widget(2)) == [
        ("PAID", "Paid", 3, False),
        ("OPEN", "Open", 2, False),
        ("VOID", "Void", 2, False),
        (None, "(none)", 2, False),
        ("LATE", "Late", 1, False),
    ]


async def test_other_sums_the_rest(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Qty", group_by="status", aggregate="sum", field="qty", limit=2),
        Chart(Order, "Qty top 3", group_by="status", aggregate="sum", field="qty", limit=3),
    )
    await _seed_statuses(dash)
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        ("LATE", "Late", 100, False),
        ("OPEN", "Open", 30, False),
        (None, "Other", 27, True),  # 6 + 5 + 16
    ]
    assert _points(await root.widget(1)) == [
        ("LATE", "Late", 100, False),
        ("OPEN", "Open", 30, False),
        (None, "(none)", 16, False),
        (None, "Other", 11, True),
    ]


@pytest.mark.parametrize(
    ("aggregate", "points"),
    [
        ("avg", [("LATE", "Late", 100.0, False), ("OPEN", "Open", 15.0, False)]),
        ("max", [("LATE", "Late", 100, False), ("OPEN", "Open", 20, False)]),
        ("min", [("LATE", "Late", 100, False), ("OPEN", "Open", 10, False)]),
    ],
)
async def test_other_is_dropped_for_averages_and_extremes(
    dash: Dash, aggregate: Any, points: list[tuple[Any, ...]]
) -> None:
    dash.start(
        Chart(Order, "Qty", group_by="status", aggregate=aggregate, field="qty", limit=2),
        Chart(Order, "All", group_by="status", aggregate=aggregate, field="qty"),
    )
    await _seed_statuses(dash)
    root = await dash.sign_in("root")
    top = await root.widget(0)
    assert top["truncated"] is True
    assert _points(top) == points
    everything = await root.widget(1)
    assert everything["truncated"] is False
    assert len(everything["points"]) == 5


async def test_null_values_rank_last(dash: Dash) -> None:
    dash.start(Chart(Order, "Qty", group_by="status", aggregate="max", field="big", limit=5))
    await _seed_statuses(dash)
    root = await dash.sign_in("root")
    async with AsyncSession(dash.db) as session:
        order = await session.get(Order, 10)
        assert order is not None
        order.big = 2**60
        await session.commit()
    assert _points(await root.widget(0)) == [
        ("LATE", "Late", str(2**60), False),
        ("OPEN", "Open", None, False),  # null values last, then ties by key, null key last
        ("PAID", "Paid", None, False),
        ("VOID", "Void", None, False),
        (None, "(none)", None, False),
    ]


async def test_boolean_groups(dash: Dash) -> None:
    dash.start(Chart(Order, "Paid", group_by="paid"))
    await _seed_statuses(dash)
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [(False, "No", 5, False), (True, "Yes", 5, False)]


async def test_foreign_key_groups_and_a_value_labelled_other(dash: Dash) -> None:
    dash.start(
        Chart(Order, "Regions", group_by="region_id", limit=2),
        Chart(Order, "Regions", group_by="region_id", aggregate="sum", field="qty", limit=1),
        Chart(Order, "All regions", group_by="region_id", aggregate="sum", field="qty", limit=4),
    )
    await dash.add(
        _order(1, region_id=4, qty=1),
        _order(2, region_id=4, qty=1),
        _order(3, region_id=4, qty=1),
        _order(4, region_id=1, qty=5),
        _order(5, region_id=2, qty=None),
        _order(6, region_id=None, qty=2),
    )
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        (4, "Other", 3, False),  # a real region called "Other": its key tells them apart
        (1, "North", 1, False),  # 1 row each for 1, 2 and none: ties by key, null last
        (None, "Other", 2, True),
    ]
    assert _points(await root.widget(1)) == [
        (1, "North", 5, False),
        (None, "Other", 5, True),  # 3 + 2 + no qty
    ]
    assert _points(await root.widget(2)) == [
        (1, "North", 5, False),
        (4, "Other", 3, False),
        (None, "(none)", 2, False),
        (2, "South", 0, False),  # only empty values: a sum of 0, ranked as 0
    ]


async def test_foreign_key_ties_break_by_key(dash: Dash) -> None:
    dash.start(Chart(Order, "Regions", group_by="region_id", limit=2))
    await dash.add(
        _order(1, region_id=2),
        _order(2, region_id=1),
        _order(3, region_id=None),
        _order(4, region_id=4),
    )
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        (1, "North", 1, False),
        (2, "South", 1, False),
        (None, "Other", 2, True),
    ]


# --------------------------------------------------------------------------- time zones


def _session_time_zone(engine: AsyncEngine, statement: str) -> None:
    @event.listens_for(engine.sync_engine, "connect")
    def _set_zone(dbapi_connection: Any, _record: Any) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute(statement)
        cursor.close()


@pytest.mark.parametrize("db", [postgres_param("postgres")], indirect=True)
async def test_postgresql_buckets_are_utc_in_any_session_time_zone(dash: Dash) -> None:
    await dash.db.dispose()  # new connections get the session time zone
    _session_time_zone(dash.db, "SET TIME ZONE 'Asia/Tokyo'")
    dash.start(
        Chart(Order, "Aware", group_by="placed_tz", bucket="day", limit=3),
        Chart(Order, "Dates", group_by="day", bucket="day", limit=3),
        Chart(Order, "Naive", group_by="placed_at", bucket="day", limit=3),
    )
    tokyo = timezone(timedelta(hours=9))
    await dash.add(
        # 2026-06-17 08:00 in Tokyo is 2026-06-16 23:00 UTC.
        _order(1, placed_tz=datetime(2026, 6, 17, 8, tzinfo=tokyo), day=date(2026, 6, 17)),
        _order(2, placed_tz=datetime(2026, 6, 16, 1, tzinfo=UTC), day=date(2026, 6, 16)),
        _order(
            3,
            placed_tz=datetime(2026, 6, 17, 23, 30, tzinfo=UTC),
            placed_at=NOW.replace(tzinfo=None),
        ),
    )
    root = await dash.sign_in("root")
    assert [p[2] for p in _points(await root.widget(0))] == [0, 2, 1]
    assert [p[2] for p in _points(await root.widget(1))] == [0, 1, 1]
    assert [p[2] for p in _points(await root.widget(2))] == [0, 0, 1]


@pytest.mark.parametrize("db", [mysql_param("mysql")], indirect=True)
async def test_mysql_timestamp_buckets_are_utc_in_a_named_session_zone(dash: Dash) -> None:
    """Needs the server's time zone tables (loaded in the official image)."""
    await dash.db.dispose()
    _session_time_zone(dash.db, "SET time_zone = 'Asia/Tokyo'")
    dash.start(Chart(Order, "Stamps", group_by="stamp", bucket="day", limit=3))
    # TIMESTAMP literals are read in the session zone: 08:00 Tokyo is 23:00 UTC the day before.
    await dash.add(
        _order(1, stamp=datetime(2026, 6, 17, 8, 0)),
        _order(2, stamp=datetime(2026, 6, 17, 20, 0)),  # 11:00 UTC on the 17th
        _order(3, stamp=datetime(2026, 6, 18, 8, 59)),  # 23:59 UTC on the 17th
        _order(4, stamp=datetime(2026, 6, 18, 9, 0)),  # 00:00 UTC on the 18th: the future
    )
    root = await dash.sign_in("root")
    assert _points(await root.widget(0)) == [
        ("2026-06-15", "2026-06-15", 0, False),
        ("2026-06-16", "2026-06-16", 1, False),
        ("2026-06-17", "2026-06-17", 2, False),
    ]


# --------------------------------------------------------------------------- locales (ADR-0025)


async def test_widgets_follow_the_request_locale(
    dash: Dash, monkeypatch: pytest.MonkeyPatch
) -> None:
    russian = {
        "dashboard.none": "(net)",
        "dashboard.other": "Drugoe",
        "dashboard.count": "Kolichestvo",
        "dashboard.yes": "Da",
        "dashboard.no": "Net",
    }
    for message_id, value in russian.items():
        monkeypatch.setitem(CATALOGS["ru"], message_id, value)
    dash.start(
        Chart(Order, {"en": "By status", "ru": "Po statusu"}, group_by="status", limit=1),
        Chart(Order, "Paid", group_by="paid"),
        locales=("en", "ru"),
    )
    await dash.add(
        _order(1, status=Status.PAID, paid=True),
        _order(2, status=Status.PAID),
        _order(3),
        _order(4),
        _order(5, status=Status.OPEN),
        _order(6),
    )
    root = await dash.sign_in("root")
    root.http.headers["accept-language"] = "ru"
    meta = await root.widgets()
    assert [(w["title"], w["value_label"]) for w in meta] == [
        ("Po statusu", "Kolichestvo"),
        ("Paid", "Kolichestvo"),
    ]
    assert [label for _, label, _, _ in _points(await root.widget(0))] == ["(net)", "Drugoe"]
    assert sorted(label for _, label, _, _ in _points(await root.widget(1))) == ["Da", "Net"]
    root.http.headers["accept-language"] = "en"
    meta = await root.widgets()
    assert [(w["title"], w["value_label"]) for w in meta] == [
        ("By status", "Count"),
        ("Paid", "Count"),
    ]
    assert sorted(label for _, label, _, _ in _points(await root.widget(1))) == ["No", "Yes"]
