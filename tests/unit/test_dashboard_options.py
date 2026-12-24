"""Dashboard widget declaration and validation (ADR-0024 §1-3, M46).

Constructor checks (everything that does not depend on a model), the
`Admin(dashboard=...)` checks, and the checks of the `register()` call that
registers a widget's model.
"""

from __future__ import annotations

import dataclasses
import logging
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import Float, Text
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio import Admin, BackendCapabilities, ConfigurationError, ModelAdmin
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.fields import FieldAdapter
from tests._stubs import StubAuthBackend
from tests.factories.dashboard_models import Order, Region, Status
from tests.factories.models import Team

# --------------------------------------------------------------------------- constructors


def test_metric_defaults_and_keyword_only_options() -> None:
    metric = Metric(Order, "Orders")
    assert (metric.model, metric.title, metric.aggregate, metric.field, metric.where) == (
        Order,
        "Orders",
        "count",
        None,
        None,
    )
    with pytest.raises(TypeError):
        Metric(Order, "Orders", "sum")  # type: ignore[call-arg]  # keyword-only after title


def test_widgets_are_frozen() -> None:
    metric = Metric(Order, "Orders")
    with pytest.raises(dataclasses.FrozenInstanceError):
        metric.title = "x"  # type: ignore[misc]


def test_titles_are_trimmed() -> None:
    assert Metric(Order, "  Orders ").title == "Orders"


@pytest.mark.parametrize(
    ("title", "match"),
    [
        ("", "title must be a non-empty str"),
        ("   ", "title must be a non-empty str"),
        ("x" * 101, "at most 100"),
        (5, "title must be a non-empty str"),
        ("a\nb", "control or invisible"),
        ("a\u200bb", "control or invisible"),
        ("a\ud800b", "control or invisible"),
    ],
)
def test_titles_are_checked(title: object, match: str) -> None:
    with pytest.raises(ConfigurationError, match=match):
        Metric(Order, title)  # type: ignore[arg-type]


@pytest.mark.parametrize("model", [Order(), "Order", None])
def test_the_model_must_be_a_class(model: object) -> None:
    with pytest.raises(ConfigurationError, match="model must be a mapped SQLAlchemy class"):
        Metric(model, "Orders")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("options", "match"),
    [
        ({"aggregate": "median"}, "aggregate must be one of"),
        ({"aggregate": "sum"}, "'sum' needs a field"),
        ({"aggregate": "avg"}, "'avg' needs a field"),
        ({"aggregate": "min"}, "'min' needs a field"),
        ({"aggregate": "max"}, "'max' needs a field"),
        ({"field": "qty"}, "'count' counts rows; leave field out"),
        ({"aggregate": "sum", "field": 3}, "field must be a field name"),
        ({"aggregate": "sum", "field": ""}, "field must be a field name"),
        ({"where": ["status"]}, "where must be a mapping"),
        ({"where": {1: "paid"}}, "where keys must be field names"),
        ({"where": {"status": 1}}, r"where\['status'\] must be a str, bool or None"),
        ({"where": {"status": ["paid"]}}, r"where\['status'\] must be a str, bool or None"),
    ],
)
def test_metric_options_are_checked(options: dict[str, Any], match: str) -> None:
    with pytest.raises(ConfigurationError, match=match):
        Metric(Order, "Orders", **options)


def test_where_is_copied_and_read_only() -> None:
    where: dict[str, str | bool | None] = {"status": "paid"}
    metric = Metric(Order, "Paid", where=where)
    where["status"] = "open"
    assert metric.where == {"status": "paid"}
    with pytest.raises(TypeError):
        metric.where["status"] = "open"  # type: ignore[index]


def test_recent_records_defaults() -> None:
    records = RecentRecords(Order, "Latest", ordering=("-id",))
    assert (records.ordering, records.fields, records.limit) == (("-id",), None, 5)
    listed = RecentRecords(Order, "Latest", ordering=["-id", "title"], fields=["id", "title"])
    assert (listed.ordering, listed.fields) == (("-id", "title"), ("id", "title"))
    with pytest.raises(TypeError):
        RecentRecords(Order, "Latest")  # type: ignore[call-arg]  # ordering is required


@pytest.mark.parametrize(
    ("options", "match"),
    [
        ({"ordering": "-id"}, "ordering must be a non-empty list or tuple"),
        ({"ordering": ()}, "ordering must be a non-empty list or tuple"),
        ({"ordering": ("",)}, "invalid entry"),
        ({"ordering": ("-",)}, "invalid entry"),
        ({"ordering": (1,)}, "invalid entry"),
        ({"ordering": ("id", "-id")}, "ordering: duplicate field 'id'"),
        ({"ordering": ("id",), "fields": "id"}, "fields must be a non-empty list or tuple"),
        ({"ordering": ("id",), "fields": ()}, "fields must be a non-empty list or tuple"),
        ({"ordering": ("id",), "fields": ("id", 2)}, "fields: entries must be field names"),
        ({"ordering": ("id",), "fields": ("id", "id")}, "fields: duplicate field 'id'"),
        ({"ordering": ("id",), "limit": 0}, "limit must be an int from 1 to 20"),
        ({"ordering": ("id",), "limit": 21}, "limit must be an int from 1 to 20"),
        ({"ordering": ("id",), "limit": True}, "limit must be an int from 1 to 20"),
        ({"ordering": ("id",), "limit": "5"}, "limit must be an int from 1 to 20"),
    ],
)
def test_recent_records_options_are_checked(options: dict[str, Any], match: str) -> None:
    with pytest.raises(ConfigurationError, match=match):
        RecentRecords(Order, "Latest", **options)


def test_chart_defaults() -> None:
    chart = Chart(Order, "By status", group_by="status")
    assert (chart.bucket, chart.aggregate, chart.field, chart.where, chart.kind, chart.limit) == (
        None,
        "count",
        None,
        None,
        "bar",
        12,
    )
    line = Chart(Order, "Per day", group_by="placed_at", bucket="day", kind="line", limit=60)
    assert (line.bucket, line.kind, line.limit) == ("day", "line", 60)
    with pytest.raises(TypeError):
        Chart(Order, "By status", "status")  # type: ignore[call-arg]  # keyword-only after title


@pytest.mark.parametrize(
    ("options", "match"),
    [
        ({"group_by": 1}, "group_by must be a field name"),
        ({"group_by": ""}, "group_by must be a field name"),
        ({"group_by": "day", "bucket": "year"}, "bucket must be 'day', 'week', 'month' or None"),
        ({"group_by": "status", "kind": "pie"}, "kind must be 'bar' or 'line'"),
        ({"group_by": "status", "kind": "line"}, "'line' needs a date group_by with a bucket"),
        ({"group_by": "status", "limit": 0}, "limit must be an int from 1 to 60"),
        ({"group_by": "status", "limit": 61}, "limit must be an int from 1 to 60"),
        ({"group_by": "status", "limit": 2.0}, "limit must be an int from 1 to 60"),
        ({"group_by": "status", "aggregate": "sum"}, "'sum' needs a field"),
        ({"group_by": "status", "aggregate": "x", "field": "qty"}, "aggregate must be one of"),
        ({"group_by": "status", "field": "qty"}, "'count' counts rows; leave field out"),
        ({"group_by": "status", "where": "paid"}, "where must be a mapping"),
    ],
)
def test_chart_options_are_checked(options: dict[str, Any], match: str) -> None:
    with pytest.raises(ConfigurationError, match=match):
        Chart(Order, "Chart", **options)


# --------------------------------------------------------------------------- Admin(dashboard=...)


@pytest.fixture
def make(app: FastAPI, engine: AsyncEngine, secret_key: str) -> Any:
    def factory(dashboard: object = (), **options: Any) -> Admin:
        return Admin(
            app,
            engine=engine,
            auth_backend=options.pop("auth_backend", StubAuthBackend()),
            secret_key=secret_key,
            dashboard=dashboard,  # type: ignore[arg-type]  # untyped callers
            **options,
        )

    return factory


def test_the_dashboard_defaults_to_no_widgets(make: Any) -> None:
    admin = make()
    assert admin._dashboard.widgets == ()


def test_up_to_24_widgets(make: Any) -> None:
    widgets = [Metric(Order, f"W{i}") for i in range(24)]
    assert make(widgets)._dashboard.widgets == tuple(widgets)
    with pytest.raises(ConfigurationError, match="at most 24 widgets"):
        make([*widgets, Metric(Order, "One too many")])


@pytest.mark.parametrize(
    ("dashboard", "match"),
    [
        (Metric(Order, "Alone"), "dashboard must be a list or tuple"),
        ("metric", "dashboard must be a list or tuple"),
        ([object()], r"dashboard\[0\] must be a faststudio.dashboard widget"),
        ([Metric(Order, "ok"), Metric], r"dashboard\[1\] must be a faststudio.dashboard widget"),
    ],
)
def test_the_dashboard_argument_is_checked(make: Any, dashboard: object, match: str) -> None:
    with pytest.raises(ConfigurationError, match=match):
        make(dashboard)


def test_widgets_on_backend_models_are_checked_too(make: Any) -> None:
    """The widgets are stored before the backend registers its own admins."""

    def register_admins(admin: Admin) -> None:
        admin.register(type("RegionAdmin", (ModelAdmin,), {}, model=Region))

    backend = StubAuthBackend()
    backend.faststudio_capabilities = BackendCapabilities(  # type: ignore[attr-defined]
        register_admins=register_admins
    )
    with pytest.raises(ConfigurationError, match=r"RegionAdmin: dashboard\[0\]"):
        make([Metric(Region, "Total", aggregate="sum", field="name")], auth_backend=backend)
    admin = make([Metric(Region, "Total", aggregate="sum", field="level")], auth_backend=backend)
    assert admin._dashboard.resolved(0) is not None


# --------------------------------------------------------------------------- register()


class OrderAdmin(ModelAdmin, model=Order):
    list_display = ("id", "title", "status", "region_id")
    list_filter = ("status", "paid")
    ordering = ("-placed_at",)
    exclude = ("secret",)


def _register(make: Any, *widgets: object, admin_class: type[ModelAdmin] = OrderAdmin) -> Admin:
    admin: Admin = make(list(widgets))
    admin.register(admin_class)
    return admin


@pytest.mark.parametrize(
    ("widget", "match"),
    [
        (Metric(Order, "W", aggregate="sum", field="nope"), "field: unknown field 'nope'"),
        (Metric(Order, "W", aggregate="max", field="secret"), "field: 'secret' is excluded"),
        (Metric(Order, "W", aggregate="sum", field="title"), "'title' is not a numeric field"),
        (Metric(Order, "W", aggregate="avg", field="placed_at"), "is not a numeric field"),
        (Metric(Order, "W", aggregate="sum", field="region_id"), "is not a numeric field"),
        (Metric(Order, "W", aggregate="min", field="status"), "is not a numeric, date or"),
        (Metric(Order, "W", aggregate="max", field="paid"), "is not a numeric, date or"),
        (Metric(Order, "W", where={"level": "1"}), r"where: 'level' is not in list_filter"),
        (Metric(Order, "W", where={"status": "gone"}), r"where\['status'\]: the value is not"),
        (Metric(Order, "W", where={"paid": "yes"}), r"where\['paid'\]: the value is not"),
        (Metric(Order, "W", where={"paid": None}), r"where\['paid'\]: the value is not"),
        (Chart(Order, "W", group_by="title"), "group_by: 'title' must be an enum, boolean"),
        (Chart(Order, "W", group_by="qty"), "group_by: 'qty' must be an enum, boolean"),
        (Chart(Order, "W", group_by="day"), "group_by: 'day' is a date; set bucket"),
        (Chart(Order, "W", group_by="status", bucket="day"), "bucket needs a date or datetime"),
        (Chart(Order, "W", group_by="secret"), "group_by: 'secret' is excluded"),
        (Chart(Order, "W", group_by="nope"), "group_by: unknown field 'nope'"),
        (
            Chart(Order, "W", group_by="status", aggregate="sum", field="title"),
            "is not a numeric field",
        ),
        (
            Chart(Order, "W", group_by="status", where={"region_id": "1"}),
            "'region_id' is not in list_filter",
        ),
        (RecentRecords(Order, "W", ordering=("level",)), "ordering: 'level' is not sortable"),
        (RecentRecords(Order, "W", ordering=("-nope",)), "ordering: 'nope' is not sortable"),
        (RecentRecords(Order, "W", ordering=("id",), fields=("secret",)), "'secret' is excluded"),
        (RecentRecords(Order, "W", ordering=("id",), fields=("nope",)), "unknown field 'nope'"),
    ],
)
def test_register_checks_widgets_of_its_model(make: Any, widget: object, match: str) -> None:
    admin: Admin = make([Metric(Order, "fine"), widget])
    with pytest.raises(ConfigurationError, match=rf"OrderAdmin: dashboard\[1\] .*{match}"):
        admin.register(OrderAdmin)
    with pytest.raises(KeyError):
        admin._registry.get("d_orders")  # nothing registered
    assert admin._dashboard.resolved(0) is None


def test_widgets_of_other_models_are_not_checked_by_register(make: Any) -> None:
    admin = _register(make, Metric(Region, "W", aggregate="sum", field="nope"))
    assert admin._dashboard.resolved(0) is None
    team = type("TeamAdmin", (ModelAdmin,), {}, model=Team)
    admin.register(team)  # still nothing to check
    with pytest.raises(ConfigurationError, match="RegionAdmin: dashboard"):
        admin.register(type("RegionAdmin", (ModelAdmin,), {}, model=Region))


def test_valid_widgets_are_resolved(make: Any) -> None:
    admin = _register(
        make,
        Metric(Order, "Count"),
        Metric(Order, "Paid", where={"status": "PAID", "paid": True}),
        Metric(Order, "Open or none", where={"status": None}),
        Metric(Order, "Unpaid", where={"paid": "false"}),
        Metric(Order, "Revenue", aggregate="sum", field="price"),
        Metric(Order, "First", aggregate="min", field="day"),
        Metric(Order, "Last", aggregate="max", field="placed_tz"),
        RecentRecords(Order, "Latest", ordering=("-placed_at", "title")),
        RecentRecords(Order, "Picked", ordering=("id",), fields=("title", "note", "price")),
        Chart(Order, "By status", group_by="status"),
        Chart(Order, "By region", group_by="region_id", aggregate="avg", field="weight"),
        Chart(Order, "Paid", group_by="paid", aggregate="max", field="big"),
        Chart(Order, "Per week", group_by="day", bucket="week", kind="line"),
        Chart(Order, "Per month", group_by="stamp", bucket="month", aggregate="sum", field="qty"),
    )
    resolved = [admin._dashboard.resolved(i) for i in range(14)]
    assert all(r is not None and r.registered.identity == "d_orders" for r in resolved)
    paid, open_, unpaid = resolved[1], resolved[2], resolved[3]
    assert paid is not None
    assert open_ is not None
    assert unpaid is not None
    assert dict(paid.filters) == {"status": Status.PAID, "paid": True}
    assert dict(open_.filters) == {"status": None}
    assert dict(unpaid.filters) == {"paid": False}
    latest, picked = resolved[7], resolved[8]
    assert latest is not None
    assert picked is not None
    assert latest.ordering == (("placed_at", True), ("title", False))
    assert latest.fields == ("id", "title", "status", "region_id")  # list_display
    assert picked.fields == ("title", "note", "price")


def test_adapted_fields_cannot_be_aggregated_or_grouped(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    adapter = FieldAdapter(match=Float, field_type="float", to_python=float, to_wire=float)
    admin = Admin(
        app,
        engine=engine,
        auth_backend=StubAuthBackend(),
        secret_key=secret_key,
        field_adapters=[adapter],
        dashboard=[Metric(Order, "Weight", aggregate="sum", field="weight")],
    )
    with pytest.raises(ConfigurationError, match="field: 'weight' uses a field adapter"):
        admin.register(OrderAdmin)


def _note_adapter(to_python: Any) -> FieldAdapter:
    return FieldAdapter(
        match=Text,
        field_type="enum",
        to_python=to_python,
        to_wire=str,
        choices=(("a", "A"), ("b", "B")),
        supports=frozenset({"filter"}),
    )


def _broken(value: object) -> object:
    raise RuntimeError(value)


def _refuse(value: object) -> object:
    raise ValueError(value)


@pytest.mark.parametrize(
    ("to_python", "where", "result"),
    [
        (str.upper, {"note": "a"}, {"note": "A"}),
        (str.upper, {"note": "c"}, r"where\['note'\]: the value is not"),
        (_refuse, {"note": "a"}, r"where\['note'\]: the value is not"),
        (_broken, {"note": "a"}, r"where\['note'\]: the value is not"),
    ],
)
def test_where_on_adapted_fields_is_converted_like_a_filter(  # noqa: PLR0917 - pytest params
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    to_python: Any,
    where: dict[str, str],
    result: dict[str, str] | str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    admin = Admin(
        app,
        engine=engine,
        auth_backend=StubAuthBackend(),
        secret_key=secret_key,
        field_adapters=[_note_adapter(to_python)],
        dashboard=[Metric(Order, "Notes", where=where)],
    )
    options = {"list_filter": ("note",), "exclude": ("secret",)}
    admin_class = type("NoteOrderAdmin", (ModelAdmin,), options, model=Order)
    if isinstance(result, str):
        with caplog.at_level(logging.ERROR), pytest.raises(ConfigurationError, match=result):
            admin.register(admin_class)
        return
    admin.register(admin_class)
    resolved = admin._dashboard.resolved(0)
    assert resolved is not None
    assert dict(resolved.filters) == result


def test_widgets_compare_and_hash_by_identity() -> None:
    """Widgets are identified by position, never by value (ADR-0024 §1)."""
    widgets: list[Metric | Chart | RecentRecords] = [
        Metric(Order, "Paid", where={"status": "PAID"}),
        Chart(Order, "By status", group_by="status", where={"status": "PAID"}),
        RecentRecords(Order, "Latest", ordering=("-id",)),
    ]
    for widget in widgets:
        twin = dataclasses.replace(widget)
        assert widget in {widget}
        assert widget != twin
        assert hash(widget) != hash(twin)
        assert len({widget, twin}) == 2


def test_a_padded_title_is_measured_after_stripping() -> None:
    title = "x" * 100
    assert Metric(Order, f"  {title}  ").title == title
    with pytest.raises(ConfigurationError, match="at most 100"):
        Metric(Order, "x" * 101)
