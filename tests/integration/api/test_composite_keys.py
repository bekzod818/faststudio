"""Composite primary keys over HTTP: CRUD, lists, scope, actions and audit (ADR-0020, M34).

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

import csv
import io
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import (
    Column,
    ColumnElement,
    ForeignKey,
    Integer,
    String,
    Table,
    insert,
    select,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio.actions import action
from faststudio.api._serialize import encode_key
from faststudio.audit import _record_key
from faststudio.auth.permissions import current_admin
from faststudio.contrib.audit import AuditModels, DatabaseAuditSink, audit_admin
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import AuthBase, AuthPermission, AuthUser, PermBackend
from tests.factories.auth_models import user_permissions as perm_links

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class CkBase(DeclarativeBase):
    pass


class Team(CkBase):
    __tablename__ = "ckh_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40))


class Member(CkBase):
    """An association object: (team, handle) plus extra columns."""

    __tablename__ = "ckh_members"

    team_id: Mapped[int] = mapped_column(ForeignKey("ckh_teams.id"), primary_key=True)
    handle: Mapped[str] = mapped_column(String(40), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), default="member")
    owner: Mapped[str] = mapped_column(String(20), default="alice")


_slots = Table(
    "ckh_slots",
    CkBase.metadata,
    Column("room", Integer, nullable=False, autoincrement=False),
    Column("hour", Integer, nullable=False, autoincrement=False),
    Column("title", String(40), nullable=False),
)


class Slot(CkBase):
    """The mapper declares a composite key the table does not flag."""

    __table__ = _slots
    __mapper_args__ = {"primary_key": [_slots.c.room, _slots.c.hour]}  # noqa: RUF012


audit = AuditModels(CkBase)


@action(label="Promote", permission="edit")
async def promote(request: Request, session: AsyncSession, objects: Sequence[Member]) -> str:
    del request, session
    for member in objects:
        member.role = "lead"
    return "Promoted."


@action(label="Hide", permission="edit")
async def hide(request: Request, session: AsyncSession, objects: Sequence[Member]) -> str:
    del request, session
    for member in objects:
        member.owner = "secret"
    return "Hidden."


class MemberAdmin(ModelAdmin, model=Member):
    identity = "members"
    actions = (promote, hide, "delete_selected")
    can_export = True
    export_fields = ("team_id", "handle", "role")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else Member.owner != "secret"


class TeamAdmin(ModelAdmin, model=Team):
    identity = "teams"


class SlotAdmin(ModelAdmin, model=Slot):
    identity = "slots"


MEMBER_PERMS = (
    "members.view",
    "members.create",
    "members.edit",
    "members.delete",
    "members.export",
)
USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "scoped": (*MEMBER_PERMS, "teams.view", "faststudio_audit_event.view"),
}
#: (team_id, handle, owner): separators, escapes, unicode and an empty part.
SEED = (
    (1, "alice", "alice"),
    (1, "x%,/y", "alice"),
    (1, "a%2C", "alice"),
    (1, "a,", "alice"),
    (1, "hidden", "secret"),
    (2, "é", "alice"),
    (2, "", "alice"),
)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/composite.db")
    async with engine.begin() as conn:
        for base in (CkBase, AuthBase):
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
        session.add_all([Team(id=1, name="core"), Team(id=2, name="ops")])
        await session.flush()
        session.add_all(Member(team_id=t, handle=h, owner=o) for t, h, o in SEED)
        session.add(Slot(room=1, hour=9, title="standup"))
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
            for base in (CkBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
def admin(app: FastAPI, db: AsyncEngine, secret_key: str) -> Admin:
    instance = Admin(
        app,
        engine=db,
        auth_backend=PermBackend(),
        secret_key=secret_key,
        audit_log=DatabaseAuditSink(audit),
    )
    for model_admin in (MemberAdmin, TeamAdmin, SlotAdmin, audit_admin(audit)):
        instance.register(model_admin)
    return instance


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def send(self, method: str, path: str, body: object = None) -> httpx.Response:
        return await self.http.request(method, f"{API}{path}", json=body, headers=self.headers())


SignIn = Callable[[str], Awaitable[Client]]


@pytest.fixture
async def sign_in(app: FastAPI, admin: Admin) -> AsyncIterator[SignIn]:
    del admin
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str) -> Client:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            client = Client(http)
            response = await client.send(
                "POST", "/auth/login", {"username": username, "password": PASSWORD}
            )
            assert response.status_code == 200, response.text
            return client

        yield _sign_in


def _item(key: tuple[object, ...]) -> str:
    """A record URL: the wire key, URL-encoded as one path segment (like the SPA)."""
    return f"/models/members/items/{quote(encode_key(key), safe='')}"


async def _all_pks(client: Client, **params: Any) -> list[str]:
    response = await client.http.get(f"{API}/models/members/items", params=params)
    assert response.status_code == 200, response.text
    return [row["pk"] for row in response.json()["items"]]


# --------------------------------------------------------------------------- reads


async def test_meta_lists_every_key_field(sign_in: SignIn) -> None:
    root = await sign_in("root")
    meta = (await root.http.get(f"{API}/meta")).json()
    members = next(m for m in meta["models"] if m["identity"] == "members")
    assert members["pk_field"] == "team_id"
    assert members["pk_fields"] == ["team_id", "handle"]
    assert members["list_display"][:2] == ["team_id", "handle"]
    teams = next(m for m in meta["models"] if m["identity"] == "teams")
    assert teams["pk_fields"] == ["id"]


async def test_lists_carry_wire_keys_and_paginate_stably(sign_in: SignIn) -> None:
    root = await sign_in("root")
    expected = sorted((team, handle) for team, handle, _ in SEED)
    # Every row has the same role: the key tuple is the tie-breaker.
    pages = [
        pk
        for page in (1, 2, 3, 4)
        for pk in await _all_pks(root, ordering="role", page=page, page_size=2)
    ]
    assert len(pages) == len(SEED)
    assert set(pages) == {encode_key(key) for key in expected}
    by_key = await _all_pks(root, page_size=100)
    assert [pk.split(",", 1)[0] for pk in by_key] == ["1"] * 5 + ["2"] * 2  # team_id first


async def test_records_open_by_their_escaped_keys(sign_in: SignIn) -> None:
    root = await sign_in("root")
    for team, handle, _ in SEED:
        response = await root.http.get(f"{API}{_item((team, handle))}")
        assert response.status_code == 200, (handle, response.text)
        assert response.json()["data"]["handle"] == handle
        assert response.json()["pk"] == encode_key((team, handle))


@pytest.mark.parametrize(
    "raw",
    [
        "1",  # one part of two
        "1,alice,x",
        "01,alice",  # not canonical
        "1,x%25%2c%2Fy",  # a lowercase escape of an existing row
        "1,a%41",
        "1,a%",
        "3,alice",  # well-formed, missing
    ],
)
async def test_unparseable_or_non_canonical_keys_are_not_found(sign_in: SignIn, raw: str) -> None:
    root = await sign_in("root")
    response = await root.http.get(f"{API}/models/members/items/{quote(raw, safe='')}")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "not_found")


# --------------------------------------------------------------------------- writes


async def test_create_update_delete_with_a_composite_key(sign_in: SignIn) -> None:
    root = await sign_in("root")
    created = await root.send(
        "POST", "/models/members/items", {"team_id": 2, "handle": "a/b,c%", "role": "guest"}
    )
    assert created.status_code == 201, created.text
    assert created.json()["pk"] == "2,a%2Fb%2Cc%25"
    path = _item((2, "a/b,c%"))
    updated = await root.send("PATCH", path, {"role": "lead"})
    assert updated.status_code == 200, updated.text
    assert updated.json()["data"]["role"] == "lead"
    links = await root.http.get(f"{API}{path}/links")
    assert links.status_code == 200, links.text
    assert (await root.send("DELETE", path)).status_code == 204
    assert (await root.http.get(f"{API}{path}")).status_code == 404
    duplicate = await root.send("POST", "/models/members/items", {"team_id": 1, "handle": "alice"})
    assert duplicate.status_code == 409
    events = (await root.http.get(f"{API}/models/faststudio_audit_event/items")).json()["items"]
    actions = {e["data"]["action"] for e in events if e["data"]["key"] == "2,a%2Fb%2Cc%25"}
    assert {"create", "update", "delete"} <= actions


async def test_key_columns_cannot_change_on_update(sign_in: SignIn) -> None:
    root = await sign_in("root")
    for path, body in (
        (_item((1, "alice")), {"handle": "bob"}),
        (_item((1, "alice")), {"team_id": 2}),
        # Key columns declared only on the mapper are keys too.
        (f"/models/slots/items/{quote(encode_key((1, 9)), safe='')}", {"hour": 10}),
    ):
        response = await root.send("PATCH", path, body)
        assert response.status_code == 422, (path, body, response.text)
    created = await root.send("POST", "/models/slots/items", {"room": 2, "hour": 8, "title": "x"})
    assert created.status_code == 201, created.text
    assert created.json()["pk"] == "2,8"


async def test_rows_outside_the_scope_stay_hidden(sign_in: SignIn) -> None:
    scoped = await sign_in("scoped")
    hidden = encode_key((1, "hidden"))
    assert hidden not in await _all_pks(scoped, page_size=100)
    for method in ("GET", "PATCH", "DELETE"):
        response = await scoped.send(
            method, _item((1, "hidden")), {} if method == "PATCH" else None
        )
        assert response.status_code == 404, (method, response.text)
    escaped = await scoped.send("PATCH", _item((1, "alice")), {"owner": "secret"})
    assert (escaped.status_code, escaped.json()["error"]["code"]) == (403, "out_of_scope")
    root = await sign_in("root")
    row = (await root.http.get(f"{API}{_item((1, 'alice'))}")).json()
    assert row["data"]["owner"] == "alice"  # rolled back
    outside = await scoped.send(
        "POST", "/models/members/items", {"team_id": 2, "handle": "new", "owner": "secret"}
    )
    assert (outside.status_code, outside.json()["error"]["code"]) == (403, "out_of_scope")
    assert (await root.http.get(f"{API}{_item((2, 'new'))}")).status_code == 404


# --------------------------------------------------------------------------- export


async def _export_rows(client: Client) -> tuple[list[str], list[list[str]]]:
    response = await client.http.get(f"{API}/models/members/export", params={"format": "csv"})
    assert response.status_code == 200, response.text
    header, *rows = csv.reader(io.StringIO(response.content.decode("utf-8-sig")))
    return header, rows


async def test_export_of_a_composite_key_model(sign_in: SignIn, db: AsyncEngine) -> None:
    """Scoped rows, in the list's order (every key column), string key parts guarded."""
    async with AsyncSession(db) as session:
        session.add(Member(team_id=2, handle="=cmd", owner="alice"))
        await session.commit()
    scoped = await sign_in("scoped")
    header, rows = await _export_rows(scoped)
    assert header == ["Team", "Team (label)", "Handle", "Role"]
    handles = [row[2] for row in rows]
    assert "'=cmd" in handles  # a key part that starts a formula is escaped
    assert "=cmd" not in handles
    exported = [encode_key((int(row[0]), row[2].removeprefix("'"))) for row in rows]
    assert exported == await _all_pks(scoped, page_size=100)  # same rows, same order
    assert encode_key((1, "hidden")) not in exported
    assert len(exported) == len(set(exported)) == len(SEED)  # six seeded rows plus "=cmd"
    _, every = await _export_rows(await sign_in("root"))
    assert [encode_key((int(r[0]), r[2].removeprefix("'"))) for r in every] == await _all_pks(
        await sign_in("root"), page_size=100
    )
    assert len(every) == len(SEED) + 1


# --------------------------------------------------------------------------- actions


async def test_actions_select_rows_by_composite_keys(sign_in: SignIn) -> None:
    root = await sign_in("root")
    keys = [encode_key((1, "x%,/y")), encode_key((2, ""))]
    response = await root.send("POST", "/models/members/actions/promote", {"pks": keys})
    assert response.status_code == 200, response.text
    assert response.json() == {"message": "Promoted.", "count": 2}
    for team, handle in ((1, "x%,/y"), (2, "")):
        row = (await root.http.get(f"{API}{_item((team, handle))}")).json()
        assert row["data"]["role"] == "lead"

    twice = await root.send("POST", "/models/members/actions/promote", {"pks": [keys[0], keys[0]]})
    assert twice.status_code == 422
    bad = await root.send("POST", "/models/members/actions/promote", {"pks": ["01,alice"]})
    assert bad.status_code == 422

    scoped = await sign_in("scoped")
    hidden = await scoped.send(
        "POST", "/models/members/actions/promote", {"pks": [encode_key((1, "hidden"))]}
    )
    assert hidden.status_code == 404

    moved = await scoped.send("POST", "/models/members/actions/hide", {"pks": [keys[0]]})
    assert (moved.status_code, moved.json()["error"]["code"]) == (403, "out_of_scope")
    row = (await root.http.get(f"{API}{_item((1, 'x%,/y'))}")).json()
    assert row["data"]["owner"] == "alice"  # rolled back

    deleted = await root.send("POST", "/models/members/actions/delete_selected", {"pks": [keys[1]]})
    assert deleted.status_code == 200, deleted.text
    assert keys[1] not in await _all_pks(root, page_size=100)


# --------------------------------------------------------------------------- audit


async def test_audit_keys_and_their_visibility(sign_in: SignIn) -> None:
    root = await sign_in("root")
    promoted = [(1, "x%,/y"), (1, "hidden"), (2, "é")]
    response = await root.send(
        "POST",
        "/models/members/actions/promote",
        {"pks": [encode_key(key) for key in promoted]},
    )
    assert response.status_code == 200, response.text

    def member_keys(rows: list[dict[str, Any]]) -> set[str]:
        return {r["data"]["key"] for r in rows if r["data"]["model"] == "members"}

    everything = (await root.http.get(f"{API}/models/faststudio_audit_event/items")).json()
    assert member_keys(everything["items"]) == {encode_key(key) for key in promoted}

    scoped = await sign_in("scoped")
    seen = (await scoped.http.get(f"{API}/models/faststudio_audit_event/items")).json()
    # The SQL key (escaped, joined) must equal the codec's, or visible rows vanish too.
    assert member_keys(seen["items"]) == {encode_key((1, "x%,/y")), encode_key((2, "é"))}


async def test_the_sql_wire_key_matches_the_codec(db: AsyncEngine) -> None:
    columns = [Member.__table__.c.team_id, Member.__table__.c.handle]
    wire = _record_key(columns)
    assert wire is not None
    async with AsyncSession(db) as session:
        rows = (await session.execute(select(Member.team_id, Member.handle, wire))).all()
    assert len(rows) == len(SEED)
    for team, handle, sql_key in rows:
        # MySQL returns the BINARY-cast expression as bytes; the bytes must be the UTF-8 key.
        raw: object = sql_key
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        assert text == encode_key((team, handle))
