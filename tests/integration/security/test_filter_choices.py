"""Choices for list filters: who may ask, and what they see (ADR-0032 §3, threat model T4, T9).

- View permission on the model is enough for a field in `list_filter`; view
  on the target is still required; a field outside `list_filter` stays `403`
  for a view-only user (no oracle on field names).
- The list applies the target's `visible_rows` and not the object-level view
  hook, like the target's own list.
- `value` returns one choice, after the scope and the object-level view hook;
  missing, out-of-scope and hidden rows are one `404`.

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ColumnElement, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio.auth.permissions import current_admin
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import (
    AuthBase,
    AuthPermission,
    AuthUser,
    PermBackend,
    user_permissions,
)
from tests.factories.filter_models import FilterBase, Grade, Pick, Sale, Shop, Tier, Toggle

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
#: Shops at this level are hidden by the object-level view hook (except from root).
SECRET = 9


def _root(request: Request) -> bool:
    return current_admin(request).username == "root"


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id", "name")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if _root(request) else Shop.name != "East"

    @classmethod
    async def has_view_permission(cls, request: Request, obj: object | None = None) -> bool:
        if isinstance(obj, Shop) and obj.level >= SECRET and not _root(request):
            return False
        return await super().has_view_permission(request, obj)


class TierAdmin(ModelAdmin, model=Tier):
    identity = "tiers"
    list_display = ("grade", "title")


class ToggleAdmin(ModelAdmin, model=Toggle):
    identity = "toggles"
    list_display = ("on", "title")


class SaleAdmin(ModelAdmin, model=Sale):
    identity = "sales"
    list_display = ("id", "shop_id")
    list_filter = ("shop_id", "qty")


class PickAdmin(ModelAdmin, model=Pick):
    identity = "picks"
    list_display = ("id", "tier", "toggle")
    # `tier` and `toggle` are foreign keys of Enum and Boolean type: they keep
    # their 1.0 kind (`choice`, as 1.0 reports them), so they are not relation
    # filters. `shop_id` is one.
    list_filter = ("tier", "toggle", "shop_id")
    # An Enum-typed foreign key cannot be written today (its write schema has
    # no choices), so it is read-only here; filters do not need writes.
    readonly_fields = ("tier",)


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "viewer": ("sales.view", "shops.view", "picks.view", "tiers.view", "toggles.view"),
    "blind_viewer": ("sales.view",),  # cannot view shops
    "shop_viewer": ("shops.view",),  # cannot view sales
    "editor": ("sales.edit", "shops.view", "picks.edit", "tiers.view", "toggles.view"),
    "creator": ("sales.create", "shops.view"),  # create without view (API only)
    "nobody": (),
}


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/filter_choices.db")
    async with engine.begin() as conn:
        for base in (FilterBase, AuthBase):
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
                Shop(id=1, name="North", level=0),
                Shop(id=2, name="South", level=SECRET),  # in scope, hidden by the hook
                Shop(id=3, name="East", level=0),  # out of scope
            ]
        )
        session.add_all([Tier(grade=Grade.GOLD, title="Gold"), Toggle(on=True, title="On")])
        await session.flush()
        session.add_all(
            [
                Sale(id=1, shop_id=1, home_shop_id=1, qty=1),
                Sale(id=2, shop_id=2, home_shop_id=1, qty=2),
                Sale(id=3, shop_id=3, home_shop_id=3, qty=3),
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
            for base in (FilterBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.http.get(f"{API}{path}", params=params)


SignIn = Callable[[str], Awaitable[Client]]


@pytest.fixture
async def sign_in(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[SignIn]:
    admin = Admin(app, engine=db, auth_backend=PermBackend(), secret_key=secret_key)
    for admin_class in (ShopAdmin, TierAdmin, ToggleAdmin, SaleAdmin, PickAdmin):
        admin.register(admin_class)
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str) -> Client:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": PASSWORD},
                headers={
                    "x-faststudio-csrf": http.cookies["faststudio_csrftoken"],
                    "origin": ORIGIN,
                },
            )
            assert response.status_code == 200, response.text
            return Client(http)

        yield _sign_in


def _choices(response: httpx.Response) -> list[tuple[str, str]]:
    assert response.status_code == 200, response.text
    return [(c["value"], c["label"]) for c in response.json()["items"]]


def _forbidden(response: httpx.Response) -> None:
    assert response.status_code == 403, response.text
    assert response.json()["error"]["code"] == "forbidden"


# --------------------------------------------------------------------------- who may ask


async def test_view_is_enough_for_a_filter_field(sign_in: SignIn) -> None:
    viewer = await sign_in("viewer")
    response = await viewer.get("/models/sales/fields/shop_id/choices")
    # Scoped (East is out), and the object-level hook is not applied to the list,
    # as on the target's own list: South is listed.
    assert _choices(response) == [("1", "North"), ("2", "South")]
    assert response.json()["total"] == 2
    own_list = (await viewer.get("/models/shops/items")).json()
    assert [row["pk"] for row in own_list["items"]] == ["1", "2"]


@pytest.mark.parametrize("field", ["home_shop_id", "code", "nope", "id", "shop"])
async def test_view_only_users_get_403_outside_list_filter(sign_in: SignIn, field: str) -> None:
    """Not an oracle on field names: a field outside `list_filter` is 403, as in 1.0."""
    viewer = await sign_in("viewer")
    _forbidden(await viewer.get(f"/models/sales/fields/{field}/choices"))
    _forbidden(await viewer.get(f"/models/sales/fields/{field}/choices", value="1"))


@pytest.mark.parametrize(
    ("model", "field"), [("sales", "qty"), ("picks", "tier"), ("picks", "toggle")]
)
async def test_view_only_users_get_403_for_filters_that_are_not_relations(
    sign_in: SignIn, model: str, field: str
) -> None:
    """Least privilege: view opens the choices of `relation` filters only.

    `tier` (an Enum foreign key) and `toggle` (a Boolean one) keep their 1.0
    kind, so their choices stay a form feature (create or edit).
    """
    viewer = await sign_in("viewer")
    _forbidden(await viewer.get(f"/models/{model}/fields/{field}/choices"))
    _forbidden(await viewer.get(f"/models/{model}/fields/{field}/choices", value="1"))
    # A relation filter on the same model stays open to the viewer.
    assert (await viewer.get("/models/picks/fields/shop_id/choices")).status_code == 200
    editor = await sign_in("editor")
    if model == "picks":
        response = await editor.get(f"/models/picks/fields/{field}/choices")
        assert response.status_code == 200, response.text


async def test_the_target_view_permission_is_still_required(sign_in: SignIn) -> None:
    blind = await sign_in("blind_viewer")
    _forbidden(await blind.get("/models/sales/fields/shop_id/choices"))
    _forbidden(await blind.get("/models/sales/fields/shop_id/choices", value="1"))
    # The filter itself needs no permission on the target (an equality on a visible key).
    listed = (await blind.get("/models/sales/items", **{"filter[shop_id]": "1"})).json()
    assert [row["pk"] for row in listed["items"]] == ["1"]
    assert listed["items"][0]["labels"] == {"shop_id": "1"}  # hidden target: its key


@pytest.mark.parametrize("username", ["shop_viewer", "nobody"])
async def test_no_view_on_the_model_is_403(sign_in: SignIn, username: str) -> None:
    client = await sign_in(username)
    for field in ("shop_id", "home_shop_id", "nope"):
        _forbidden(await client.get(f"/models/sales/fields/{field}/choices"))


async def test_editors_keep_every_relation_field(sign_in: SignIn) -> None:
    for username in ("editor", "creator"):
        client = await sign_in(username)
        response = await client.get("/models/sales/fields/home_shop_id/choices")
        assert _choices(response) == [("1", "North"), ("2", "South")], username


# --------------------------------------------------------------------------- `value`


async def test_value_returns_the_selected_label(sign_in: SignIn) -> None:
    viewer = await sign_in("viewer")
    response = await viewer.get("/models/sales/fields/shop_id/choices", value="1")
    assert response.json() == {"items": [{"value": "1", "label": "North"}], "total": 1}


@pytest.mark.parametrize(
    "value",
    [
        "3",  # out of scope
        "2",  # in scope, hidden by the object-level view hook
        "999",  # missing
        "abc",  # not a key
        "",
    ],
)
@pytest.mark.parametrize("username", ["viewer", "editor"])
async def test_value_is_one_404(sign_in: SignIn, username: str, value: str) -> None:
    client = await sign_in(username)
    field = "shop_id" if username == "viewer" else "home_shop_id"
    response = await client.get(f"/models/sales/fields/{field}/choices", value=value)
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "not_found", "message": "Not found.", "details": None}
    }


async def test_root_sees_every_value(sign_in: SignIn) -> None:
    root = await sign_in("root")
    for value, label in (("2", "South"), ("3", "East")):
        response = await root.get("/models/sales/fields/shop_id/choices", value=value)
        assert _choices(response) == [(value, label)]


async def test_filtering_on_an_out_of_scope_target_shows_only_visible_rows(
    sign_in: SignIn,
) -> None:
    """The filter compares a key the user already sees; the target row is not checked."""
    viewer = await sign_in("viewer")
    listed = (await viewer.get("/models/sales/items", **{"filter[shop_id]": "3"})).json()
    assert [row["pk"] for row in listed["items"]] == ["3"]
    assert listed["items"][0]["labels"] == {"shop_id": "3"}  # out of scope: its key


async def test_meta_lists_the_filter_for_viewers(sign_in: SignIn) -> None:
    viewer = await sign_in("viewer")
    meta = (await viewer.get("/meta")).json()
    sales = next(m for m in meta["models"] if m["identity"] == "sales")
    assert [(f["field"], f["kind"]) for f in sales["list_filter"]] == [
        ("shop_id", "relation"),
        ("qty", "number_range"),
    ]
    picks = next(m for m in meta["models"] if m["identity"] == "picks")
    assert [(f["field"], f["kind"]) for f in picks["list_filter"]] == [
        ("tier", "choice"),
        ("toggle", "choice"),  # as 1.0 reports a Boolean-typed foreign key
        ("shop_id", "relation"),
    ]
    shop = next(f for f in sales["fields"] if f["name"] == "shop_id")
    assert shop["relation"]["target_identity"] == "shops"
    blind = await sign_in("blind_viewer")
    meta = (await blind.get("/meta")).json()
    sales = next(m for m in meta["models"] if m["identity"] == "sales")
    shop = next(f for f in sales["fields"] if f["name"] == "shop_id")
    assert shop["relation"]["target_identity"] is None  # no picker for a hidden target
