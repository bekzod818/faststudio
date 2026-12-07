"""Related panels over HTTP: metadata, child lists and the parent checks (ADR-0021, M36).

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
from sqlalchemy import ColumnElement, ForeignKey, String, event, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio.auth.permissions import current_admin
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import AuthBase, AuthPermission, AuthUser, PermBackend
from tests.factories.auth_models import user_permissions as perm_links

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class RhBase(DeclarativeBase):
    pass


class Team(RhBase):
    __tablename__ = "rh_teams"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40))
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    members: Mapped[list[Member]] = relationship(back_populates="team")
    seats: Mapped[list[Seat]] = relationship()


class Member(RhBase):
    __tablename__ = "rh_members"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    team_id: Mapped[int] = mapped_column(ForeignKey("rh_teams.id"))
    name: Mapped[str] = mapped_column(String(40))
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    team: Mapped[Team] = relationship(back_populates="members")


class Seat(RhBase):
    """An association object with a composite key (ADR-0020)."""

    __tablename__ = "rh_seats"

    team_id: Mapped[int] = mapped_column(ForeignKey("rh_teams.id"), primary_key=True)
    handle: Mapped[str] = mapped_column(String(40), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), default="member")


def _hidden(column: Any, request: Request) -> ColumnElement[bool] | None:
    return None if current_admin(request).username == "root" else column != "secret"


class TeamAdmin(ModelAdmin, model=Team):
    identity = "teams"
    related = ("members", "seats")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _hidden(Team.owner, request)

    @classmethod
    async def has_view_permission(cls, request: Request, obj: object | None = None) -> bool:
        if isinstance(obj, Team) and obj.name == "hooked":
            return False
        return await super().has_view_permission(request, obj)


class MemberAdmin(ModelAdmin, model=Member):
    identity = "members"
    search_fields = ("name",)

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _hidden(Member.owner, request)


class SeatAdmin(ModelAdmin, model=Seat):
    identity = "seats"


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "scoped": ("teams.view", "members.view", "seats.view"),
    "nochild": ("teams.view",),
    "noparent": ("members.view",),
}
TEAMS = ((1, "core", "alice"), (2, "ops", "alice"), (3, "vault", "secret"), (4, "hooked", "alice"))
MEMBERS = (
    (1, 1, "ann", "alice"),
    (2, 1, "anton", "alice"),
    (3, 1, "spy", "secret"),
    (4, 2, "bob", "alice"),
    (5, 3, "hal", "alice"),
    (6, 4, "hugo", "alice"),
)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/related.db")
    async with engine.begin() as conn:
        for base in (RhBase, AuthBase):
            await conn.run_sync(base.metadata.drop_all)
            await conn.run_sync(base.metadata.create_all)
    codenames = sorted({c for granted in USERS.values() for c in granted})
    async with AsyncSession(engine) as session:
        session.add_all(AuthPermission(id=i, codename=c) for i, c in enumerate(codenames, 1))
        ids = {c: i for i, c in enumerate(codenames, 1)}
        password_hash = hash_password(PASSWORD)
        session.add_all(
            AuthUser(id=i, username=name, password_hash=password_hash, is_superuser=name == "root")
            for i, name in enumerate(USERS, 1)
        )
        session.add_all(Team(id=i, name=n, owner=o) for i, n, o in TEAMS)
        await session.flush()
        session.add_all(Member(id=i, team_id=t, name=n, owner=o) for i, t, n, o in MEMBERS)
        session.add(Seat(team_id=1, handle="x/y", role="lead"))
        names = list(USERS)
        await session.execute(
            insert(perm_links),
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
            for base in (RhBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
def admin(app: FastAPI, db: AsyncEngine, secret_key: str) -> Admin:
    instance = Admin(app, engine=db, auth_backend=PermBackend(), secret_key=secret_key)
    for model_admin in (TeamAdmin, MemberAdmin, SeatAdmin):
        instance.register(model_admin)
    return instance


SignIn = Callable[[str], Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def sign_in(app: FastAPI, admin: Admin) -> AsyncIterator[SignIn]:
    del admin
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str) -> httpx.AsyncClient:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": PASSWORD},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            return http

        yield _sign_in


async def _children(
    http: httpx.AsyncClient, child: str = "members", **params: str
) -> httpx.Response:
    return await http.get(f"{API}/models/{child}/items", params=params)


def _names(response: httpx.Response) -> list[str]:
    assert response.status_code == 200, response.text
    return [row["data"]["name"] for row in response.json()["items"]]


# --------------------------------------------------------------------------- metadata


async def test_meta_lists_panels_of_viewable_children(sign_in: SignIn) -> None:
    async def panels(username: str) -> list[dict[str, str]]:
        meta = (await (await sign_in(username)).get(f"{API}/meta")).json()
        related: list[dict[str, str]] = next(m for m in meta["models"] if m["identity"] == "teams")[
            "related"
        ]
        return related

    assert await panels("scoped") == [
        {
            "name": "members",
            "label": "Members",
            "target_identity": "members",
            "fk_field": "team_id",
        },
        {"name": "seats", "label": "Seats", "target_identity": "seats", "fk_field": "team_id"},
    ]
    assert await panels("nochild") == []  # children the admin may not view: no panel


# --------------------------------------------------------------------------- reading children


async def test_children_go_through_the_child_list(sign_in: SignIn) -> None:
    scoped = await sign_in("scoped")
    panel = {"related_to": "teams.members", "parent": "1"}
    # The child's own scope still applies: "spy" is hidden.
    assert _names(await _children(scoped, **panel, ordering="name")) == ["ann", "anton"]
    assert _names(await _children(scoped, **panel, q="anto")) == ["anton"]
    page = await _children(scoped, **panel, ordering="name", page_size="1", page="2")
    assert _names(page) == ["anton"]
    assert page.json()["total"] == 2
    assert _names(await _children(scoped, related_to="teams.members", parent="2")) == ["bob"]
    root = await sign_in("root")
    assert sorted(_names(await _children(root, **panel))) == ["ann", "anton", "spy"]


async def test_association_objects_are_listed_by_their_composite_keys(sign_in: SignIn) -> None:
    scoped = await sign_in("scoped")
    response = await _children(scoped, "seats", related_to="teams.seats", parent="1")
    assert response.status_code == 200, response.text
    assert [row["pk"] for row in response.json()["items"]] == ["1,x%2Fy"]


@pytest.mark.parametrize(
    "params",
    [
        {"related_to": "teams.members"},  # without a parent
        {"parent": "1"},  # without a relationship
        {"related_to": "teams", "parent": "1"},
        {"related_to": ".members", "parent": "1"},
        {"related_to": "teams.", "parent": "1"},
        {"related_to": "nope.members", "parent": "1"},  # unknown model
        {"related_to": "teams.team", "parent": "1"},  # not declared in `related`
        {"related_to": "teams.seats", "parent": "1"},  # the panel of another child
        {"related_to": "members.team", "parent": "1"},
    ],
)
async def test_malformed_panel_parameters_are_bad_requests(
    sign_in: SignIn, params: dict[str, str]
) -> None:
    root = await sign_in("root")
    response = await _children(root, **params)
    assert (response.status_code, response.json()["error"]["code"]) == (400, "invalid_query")
    assert "1" not in response.json()["error"]["message"]  # values are never echoed


async def test_repeated_panel_parameters_are_bad_requests(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await root.get(
        f"{API}/models/members/items?related_to=teams.members&parent=1&parent=2"
    )
    assert response.status_code == 400


@pytest.mark.parametrize("parent", ["1", "3", "99", "x"])
@pytest.mark.parametrize("relationship", ["members", "undeclared"])
async def test_a_parent_the_admin_may_not_view_is_forbidden(
    sign_in: SignIn, parent: str, relationship: str
) -> None:
    """The same 403 for every parent, and before the panel lookup (no hint of panels)."""
    noparent = await sign_in("noparent")
    assert len(_names(await _children(noparent))) == 5  # the plain list is allowed
    response = await _children(noparent, related_to=f"teams.{relationship}", parent=parent)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")


@pytest.mark.parametrize("parent", ["1", "3", "99", "x"])
async def test_a_child_the_admin_may_not_view_is_forbidden(sign_in: SignIn, parent: str) -> None:
    """The child's view permission is checked first: parents cannot be probed."""
    nochild = await sign_in("nochild")
    response = await _children(nochild, related_to="teams.members", parent=parent)
    assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")


@pytest.mark.parametrize(
    ("parent", "why"),
    [("3", "outside the parent's visible_rows"), ("4", "refused by the view hook"),
     ("99", "missing"), ("x", "not a key")],
)  # fmt: skip
async def test_hidden_or_missing_parents_are_all_not_found(
    sign_in: SignIn, parent: str, why: str
) -> None:
    scoped = await sign_in("scoped")
    response = await _children(scoped, related_to="teams.members", parent=parent)
    assert response.status_code == 404, why
    assert response.json() == {
        "error": {"code": "not_found", "message": "Not found.", "details": None}
    }, why


async def test_root_sees_children_of_every_parent(sign_in: SignIn) -> None:
    root = await sign_in("root")
    assert _names(await _children(root, related_to="teams.members", parent="3")) == ["hal"]


async def test_a_panel_costs_one_query_more_than_the_list(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    statements: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *args: object) -> None:
        del args
        statements.append(statement)

    event.listen(db.sync_engine, "before_cursor_execute", record)
    try:
        assert (await _children(root)).status_code == 200
        plain = len(statements)
        statements.clear()
        assert (await _children(root, related_to="teams.members", parent="1")).status_code == 200
        assert len(statements) == plain + 1  # the parent load
    finally:
        event.remove(db.sync_engine, "before_cursor_execute", record)
