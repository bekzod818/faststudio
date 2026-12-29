"""`list_filter` kinds at `register()` and in `/meta` (M79, ADR-0032 §1)."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio import Admin, ConfigurationError, ModelAdmin
from faststudio.dashboard import Chart, Metric
from faststudio.introspection._filters import FILTER_KINDS, RANGE_KINDS
from faststudio.schemas._meta import build_model_meta
from faststudio.schemas.contract import FilterMeta
from tests._stubs import StubAuthBackend
from tests.factories.filter_models import Code, Pick, Sale, Shop
from tests.factories.models import Gadget, User

KINDS = {
    "shop_id": "relation",
    "home_shop_id": "relation",
    "code": "relation",
    "day": "date_range",
    "at_naive": "datetime_range",
    "at_aware": "datetime_range",
    "qty": "number_range",
    "small": "number_range",
    "big": "number_range",
    "price": "number_range",
    "ratio": "number_range",
    "id": "number_range",
    "paid": "boolean",
}


@pytest.fixture
def make(app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str) -> Any:
    def factory(dashboard: Any = ()) -> Admin:
        return Admin(
            app,
            engine=engine,
            auth_backend=auth_backend,
            secret_key=secret_key,
            dashboard=dashboard,
        )

    return factory


def _sale_admin(**options: Any) -> type[ModelAdmin]:
    base = {"identity": "sales", "list_display": ("id",)}
    return type("SaleAdmin", (ModelAdmin,), {**base, **options}, model=Sale)


def test_new_kinds_in_meta(make: Any) -> None:
    admin: Admin = make()
    admin.register(type("ShopAdmin", (ModelAdmin,), {"identity": "shops"}, model=Shop))
    admin.register(_sale_admin(list_filter=tuple(KINDS)))
    registry = admin._registry
    meta = build_model_meta(registry.get("sales"), registry)
    assert [(f.field, f.kind, f.choices) for f in meta.list_filter] == [
        (field, kind, []) for field, kind in KINDS.items()
    ]
    fields = {f.name: f for f in meta.fields}
    # The SPA finds a relation's target in the field's own metadata.
    shop = fields["shop_id"].relation
    assert shop is not None
    assert (shop.target_identity, shop.target_field) == ("shops", "id")
    code = fields["code"].relation  # target not registered: no picker
    assert code is not None
    assert (code.target_identity, code.target_field) == (None, None)
    assert fields["at_aware"].timezone is True
    assert fields["at_naive"].timezone is False


def test_the_relation_target_may_be_registered_later(make: Any) -> None:
    admin: Admin = make()
    admin.register(_sale_admin(list_filter=("code",)))
    admin.register(type("CodeAdmin", (ModelAdmin,), {"identity": "codes"}, model=Code))
    registry = admin._registry
    code = {f.name: f for f in build_model_meta(registry.get("sales"), registry).fields}["code"]
    assert code.relation is not None
    assert code.relation.target_identity == "codes"


def test_boolean_and_enum_filters_are_unchanged(make: Any) -> None:
    admin: Admin = make()
    admin.register(
        type("UserAdmin", (ModelAdmin,), {"list_filter": ("is_active", "role")}, model=User)
    )
    admin.register(
        type("GadgetAdmin", (ModelAdmin,), {"list_filter": ("flag", "kind")}, model=Gadget)
    )
    registry = admin._registry
    users = build_model_meta(registry.get("users"), registry).list_filter
    assert [(f.field, f.kind) for f in users] == [("is_active", "boolean"), ("role", "choice")]
    gadgets = build_model_meta(registry.get("gadgets"), registry).list_filter
    assert [(f.field, f.kind) for f in gadgets] == [("flag", "boolean"), ("kind", "choice")]


def test_foreign_keys_that_are_not_relations_keep_their_column_kind(make: Any) -> None:
    """ADR-0032 erratum: only a foreign key to a single-column primary key is a relation.

    `shop_number` points at the unique non-key column `f_shops.number`, so it
    has no relation and filters by its own type. Enum- and Boolean-typed
    foreign keys keep their 1.0 kind (§1 precedence).
    """
    admin: Admin = make()
    admin.register(type("ShopAdmin", (ModelAdmin,), {"identity": "shops"}, model=Shop))
    picks = {
        "identity": "picks",
        "list_filter": ("shop_number", "shop_id", "tier", "toggle"),
        "readonly_fields": ("tier",),  # as 1.0 needed (#172); filters do not need writes
    }
    admin.register(type("PickAdmin", (ModelAdmin,), picks, model=Pick))
    registry = admin._registry
    meta = build_model_meta(registry.get("picks"), registry)
    assert [(f.field, f.kind) for f in meta.list_filter] == [
        ("shop_number", "number_range"),
        ("shop_id", "relation"),
        ("tier", "choice"),
        ("toggle", "choice"),
    ]
    fields = {f.name: f for f in meta.fields}
    assert fields["shop_number"].relation is None
    assert fields["shop_id"].relation is not None


@pytest.mark.parametrize(
    ("field", "match"),
    [
        ("note", r"list_filter: 'note' must be a boolean or enum column"),
        ("pair_a", r"list_filter: 'pair_a' is part of a composite foreign key"),
        ("pair_b", r"list_filter: 'pair_b' is part of a composite foreign key"),
    ],
)
def test_other_columns_are_refused(make: Any, field: str, match: str) -> None:
    admin: Admin = make()
    with pytest.raises(ConfigurationError, match=match):
        admin.register(_sale_admin(list_filter=(field,)))


def test_an_excluded_foreign_key_cannot_be_a_filter(make: Any) -> None:
    """Never an oracle on an excluded key (the same `visible_only` check)."""
    admin: Admin = make()
    with pytest.raises(ConfigurationError, match="excluded"):
        admin.register(_sale_admin(list_filter=("shop_id",), exclude=("shop_id",)))


def test_the_relationship_name_is_not_accepted(make: Any) -> None:
    admin: Admin = make()
    with pytest.raises(ConfigurationError, match="list_filter"):
        admin.register(_sale_admin(list_filter=("shop",)))


# --------------------------------------------------------------------------- dashboard `where`


@pytest.mark.parametrize("field", ["day", "at_naive", "at_aware", "qty", "price", "ratio"])
def test_where_refuses_range_filters(make: Any, field: str) -> None:
    admin: Admin = make([Metric(Sale, "W", where={field: "1"})])
    with pytest.raises(
        ConfigurationError, match=rf"where: {field!r} is a range filter; where takes"
    ):
        admin.register(_sale_admin(list_filter=(field,)))


def test_where_accepts_relation_values(make: Any) -> None:
    admin: Admin = make(
        [
            Metric(Sale, "Shop 1", where={"shop_id": "1"}),
            Chart(Sale, "No shop", group_by="paid", where={"shop_id": None, "code": "AB"}),
        ]
    )
    admin.register(_sale_admin(list_filter=("shop_id", "code")))
    first, second = admin._dashboard.resolved(0), admin._dashboard.resolved(1)
    assert first is not None
    assert second is not None
    assert dict(first.filters) == {"shop_id": 1}
    assert dict(second.filters) == {"shop_id": None, "code": "AB"}


@pytest.mark.parametrize("value", ["x", "1.5", "null"])  # True: see the next test
def test_where_refuses_bad_relation_values(make: Any, value: str | bool) -> None:
    field = "home_shop_id"  # not nullable: "null" is refused too
    admin: Admin = make([Metric(Sale, "W", where={field: value})])
    with pytest.raises(ConfigurationError, match=r"the value is not one of the filter's"):
        admin.register(_sale_admin(list_filter=(field,)))


@pytest.mark.parametrize(
    ("field", "value"), [("code", True), ("code", False), ("shop_id", True), ("home_shop_id", True)]
)
def test_where_takes_relation_keys_as_strings(make: Any, field: str, value: bool) -> None:
    """`True` is not the key "true": refused at startup (a non-str value is, already)."""
    admin: Admin = make([Metric(Sale, "W", where={field: value})])
    with pytest.raises(ConfigurationError, match=r"a relation filter takes its key as a string"):
        admin.register(_sale_admin(list_filter=(field,)))


def test_the_contract_lists_every_kind() -> None:
    """`FilterMeta.kind` and the classifier name the same set, in the same order."""
    annotation = FilterMeta.model_fields["kind"].annotation
    assert get_args(annotation) == FILTER_KINDS
    assert {"date_range", "datetime_range", "number_range"} == RANGE_KINDS
