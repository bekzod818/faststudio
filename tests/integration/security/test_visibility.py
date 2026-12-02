"""Row-level visibility: `ModelAdmin.visible_rows` on every read and write (ADR-0014, M24).

Scopes for every admin except the superuser "root":
- docs: `level < 5`;
- folders: not "Notes";
- badges: "draft", or linked to doc 4 (a criterion that depends on links).

The content models are local, with both sides of the docs-badges relationship
opted in, so writes from either side are covered. Users and permissions come
from `tests/factories/auth_models.py`. Runs on SQLite, and on PostgreSQL /
MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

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
    func,
    insert,
    or_,
    select,
    text,
)
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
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

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"
HIDDEN_LEVEL = 5


class VisBase(DeclarativeBase):
    pass


doc_badges = Table(
    "v_doc_badges",
    VisBase.metadata,
    Column("doc_id", ForeignKey("v_docs.id"), primary_key=True),
    Column("badge_id", ForeignKey("v_badges.id"), primary_key=True),
)


doc_tags = Table(  # a second many-to-many field to the scoped badges
    "v_doc_tags",
    VisBase.metadata,
    Column("doc_id", ForeignKey("v_docs.id"), primary_key=True),
    Column("badge_id", ForeignKey("v_badges.id"), primary_key=True),
)


class Folder(VisBase):
    __tablename__ = "v_folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))


class Badge(VisBase):
    __tablename__ = "v_badges"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    docs: Mapped[list[Doc]] = relationship(secondary=doc_badges, back_populates="badges")


class Doc(VisBase):
    __tablename__ = "v_docs"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
    level: Mapped[int] = mapped_column(Integer, default=0)
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("v_folders.id"), nullable=True)
    badges: Mapped[list[Badge]] = relationship(secondary=doc_badges, back_populates="docs")
    tags: Mapped[list[Badge]] = relationship(secondary=doc_tags)


def _unscoped(request: Request) -> bool:
    return current_admin(request).username == "root"


class DocAdmin(ModelAdmin, model=Doc):
    identity = "docs"
    list_display = ("id", "title", "level", "folder_id")
    search_fields = ("title",)
    many_to_many = ("badges", "tags")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if _unscoped(request) else Doc.level < HIDDEN_LEVEL


class FolderAdmin(ModelAdmin, model=Folder):
    identity = "folders"
    list_display = ("id", "name")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if _unscoped(request) else Folder.name != "Notes"


class BadgeAdmin(ModelAdmin, model=Badge):
    identity = "badges"
    list_display = ("id", "name")
    many_to_many = ("docs",)

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        if _unscoped(request):
            return None
        linked_to_4 = select(doc_badges.c.badge_id).where(doc_badges.c.doc_id == 4)
        return or_(Badge.name == "draft", Badge.id.in_(linked_to_4))


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "editor": (
        "docs.view",
        "docs.edit",
        "docs.create",
        "docs.delete",
        "folders.view",
        "badges.edit",
    ),
    "creator": ("docs.create",),  # create without view (A6)
}


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/visibility.db")
    async with engine.begin() as conn:
        for base in (VisBase, AuthBase):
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
        session.add_all([Folder(id=1, name="Plans"), Folder(id=2, name="Notes")])
        session.add_all(
            [Badge(id=1, name="draft"), Badge(id=2, name="final"), Badge(id=3, name="pinned")]
        )
        session.add_all(
            [
                Doc(id=1, title="open", level=0, folder_id=1),
                Doc(id=2, title="hidden", level=HIDDEN_LEVEL, folder_id=1),
                Doc(id=3, title="secret", level=9, folder_id=2),
                Doc(id=4, title="in notes", level=0, folder_id=2),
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
        await session.execute(
            insert(doc_badges),
            [
                {"doc_id": 1, "badge_id": 1},
                {"doc_id": 1, "badge_id": 2},  # badge 2 is hidden from "editor"
                {"doc_id": 4, "badge_id": 3},  # badge 3 is visible through this link
            ],
        )
        if request.param == "postgres":  # explicit ids do not advance sequences
            for table in ("v_docs", "v_folders", "v_badges", "t_users", "t_permissions"):
                await session.execute(
                    text(
                        f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                        f"(SELECT max(id) FROM {table}))"
                    )
                )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            for base in (VisBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
def admin(app: FastAPI, db: AsyncEngine, secret_key: str) -> Admin:
    instance = Admin(app, engine=db, auth_backend=PermBackend(), secret_key=secret_key)
    for admin_class in (DocAdmin, FolderAdmin, BadgeAdmin):
        instance.register(admin_class)
    return instance


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def _headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def get(self, path: str, **params: Any) -> httpx.Response:
        return await self.http.get(f"{API}{path}", params=params)

    async def post(self, path: str, body: object) -> httpx.Response:
        return await self.http.post(f"{API}{path}", json=body, headers=self._headers())

    async def patch(self, path: str, body: object) -> httpx.Response:
        return await self.http.patch(f"{API}{path}", json=body, headers=self._headers())

    async def delete(self, path: str) -> httpx.Response:
        return await self.http.delete(f"{API}{path}", headers=self._headers())


SignIn = Callable[[str], Awaitable[Client]]


@pytest.fixture
async def sign_in(app: FastAPI, admin: Admin) -> AsyncIterator[SignIn]:
    del admin  # mounted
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


def _code(response: httpx.Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


async def _doc_level(db: AsyncEngine, pk: int) -> int | None:
    async with AsyncSession(db) as session:
        level: int | None = await session.scalar(select(Doc.level).where(Doc.id == pk))
        return level


async def _badges_of(db: AsyncEngine, pk: int) -> set[int]:
    async with AsyncSession(db) as session:
        rows = await session.scalars(select(doc_badges.c.badge_id).where(doc_badges.c.doc_id == pk))
        return set(rows.all())


# --------------------------------------------------------------------------- reads


async def test_lists_and_counts_show_only_visible_rows(sign_in: SignIn) -> None:
    editor, root = await sign_in("editor"), await sign_in("root")
    listed = (await editor.get("/models/docs/items")).json()
    assert [row["pk"] for row in listed["items"]] == ["1", "4"]
    assert listed["total"] == 2
    # Every title contains "e", hidden ones too: the scope must survive the search's OR.
    searched = (await editor.get("/models/docs/items", q="e")).json()
    assert {row["pk"] for row in searched["items"]} == {"1", "4"}
    assert searched["total"] == 2
    everything = (await root.get("/models/docs/items")).json()
    assert everything["total"] == 4


async def test_choices_use_the_target_scope(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    folders = (await editor.get("/models/docs/fields/folder_id/choices")).json()
    assert [(c["value"], c["label"]) for c in folders["items"]] == [("1", "Plans")]
    assert folders["total"] == 1
    badges = (await editor.get("/models/docs/fields/badges/choices")).json()
    assert {c["value"] for c in badges["items"]} == {"1", "3"}
    assert badges["total"] == 2


async def test_labels_of_hidden_targets_are_their_keys(sign_in: SignIn) -> None:
    editor, root = await sign_in("editor"), await sign_in("root")
    listed = (await editor.get("/models/docs/items")).json()
    by_pk = {row["pk"]: row for row in listed["items"]}
    assert by_pk["1"]["labels"] == {"folder_id": "Plans"}
    assert by_pk["4"]["labels"] == {"folder_id": "2"}  # "Notes" is hidden
    detail = (await editor.get("/models/docs/items/1")).json()
    assert detail["data"]["badges"] == [1, 2]
    assert detail["many_labels"]["badges"] == {"1": "draft", "2": "2"}
    as_root = (await root.get("/models/docs/items/1")).json()
    assert as_root["many_labels"]["badges"] == {"1": "draft", "2": "final"}


async def test_rows_outside_the_scope_are_not_found_everywhere(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    responses = [
        await editor.get("/models/docs/items/2"),
        await editor.get("/models/docs/items/2/links"),
        await editor.patch("/models/docs/items/2", {"title": "x"}),
        await editor.delete("/models/docs/items/2"),
        await editor.get("/models/folders/items/2"),
    ]
    missing = await editor.get("/models/docs/items/99")
    assert [(r.status_code, _code(r)) for r in responses] == [(404, "not_found")] * 5
    assert responses[0].json() == missing.json()  # indistinguishable from a missing row


# --------------------------------------------------------------------------- writes


async def test_hidden_targets_are_refused_like_missing_ones(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    hidden = await editor.patch("/models/docs/items/1", {"folder_id": 2})
    missing = await editor.patch("/models/docs/items/1", {"folder_id": 99})
    assert hidden.status_code == 422
    assert hidden.json() == missing.json()
    assert hidden.json()["error"]["details"][0]["type"] == "foreign_key"
    created = await editor.post("/models/docs/items", {"title": "n", "badges": [2]})
    created_missing = await editor.post("/models/docs/items", {"title": "n", "badges": [99]})
    assert created.status_code == 422
    assert created.json() == created_missing.json()


async def test_unchanged_values_are_not_rechecked(sign_in: SignIn, db: AsyncEngine) -> None:
    """Writes are checked by difference: hidden targets already set stay valid."""
    editor = await sign_in("editor")
    # Doc 4 points at the hidden folder 2; sending it back unchanged works.
    same_fk = await editor.patch("/models/docs/items/4", {"title": "renamed", "folder_id": 2})
    assert same_fk.status_code == 200, same_fk.text
    # Doc 1 is linked to the hidden badge 2; sending the keys back works.
    same_links = await editor.patch("/models/docs/items/1", {"badges": [1, 2]})
    assert same_links.status_code == 200, same_links.text
    assert await _badges_of(db, 1) == {1, 2}


async def test_links_to_hidden_targets_are_kept(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.patch("/models/docs/items/1", {"badges": []})
    assert response.status_code == 200, response.text
    assert await _badges_of(db, 1) == {2}  # the editor never saw badge 2


async def test_an_update_may_not_leave_the_scope(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.patch("/models/docs/items/1", {"level": HIDDEN_LEVEL})
    assert (response.status_code, _code(response)) == (403, "out_of_scope")
    assert await _doc_level(db, 1) == 0  # rolled back


async def test_a_create_may_not_land_outside_the_scope(sign_in: SignIn, db: AsyncEngine) -> None:
    editor, creator = await sign_in("editor"), await sign_in("creator")
    for client in (editor, creator):  # B1 also applies to create without view (A6)
        response = await client.post("/models/docs/items", {"title": "x", "level": 9})
        assert (response.status_code, _code(response)) == (403, "out_of_scope")
    async with AsyncSession(db) as session:
        assert await session.scalar(select(func.count()).select_from(Doc)) == 4
    ok = await creator.post("/models/docs/items", {"title": "fine", "level": 1})
    assert ok.status_code == 201, ok.text


async def test_link_counterparts_may_not_leave_the_scope(sign_in: SignIn, db: AsyncEngine) -> None:
    """Badge 3 is visible only through its link to doc 4: removing it is refused."""
    editor = await sign_in("editor")
    response = await editor.patch("/models/docs/items/4", {"badges": []})
    assert (response.status_code, _code(response)) == (403, "out_of_scope")
    assert await _badges_of(db, 4) == {3}  # rolled back


async def test_the_superuser_is_unscoped(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    response = await root.patch("/models/docs/items/1", {"level": 9, "folder_id": 2})
    assert response.status_code == 200, response.text
    assert await _doc_level(db, 1) == 9
    assert (await root.delete("/models/docs/items/3")).status_code == 204


async def test_a_visible_row_can_be_deleted(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    assert (await editor.delete("/models/docs/items/4")).status_code == 204


# --------------------------------------------------------------------------- the hook itself


async def test_the_hook_runs_once_per_request_and_model(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    original = DocAdmin.visible_rows.__func__  # type: ignore[attr-defined]

    async def counting(cls: type[DocAdmin], request: Request) -> ColumnElement[bool] | None:
        calls.append(cls.__name__)
        result: ColumnElement[bool] | None = await original(cls, request)
        return result

    editor = await sign_in("editor")
    monkeypatch.setattr(DocAdmin, "visible_rows", classmethod(counting))
    response = await editor.patch("/models/docs/items/1", {"title": "again"})
    assert response.status_code == 200, response.text
    assert calls == ["DocAdmin"]  # load, re-check and detail row share one answer


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(lambda: True, id="python-bool"),
        pytest.param(lambda: "level < 5", id="string"),
        pytest.param(lambda: Folder.name == "Plans", id="foreign-top-level-table"),
    ],
)
async def test_invalid_answers_fail_closed(
    app: FastAPI,
    sign_in: SignIn,
    monkeypatch: pytest.MonkeyPatch,
    answer: Callable[[], object],
) -> None:
    """A host bug is a 500 (`TypeError`), never a guess about which rows to show."""
    editor = await sign_in("editor")

    async def broken(cls: type[DocAdmin], request: Request) -> object:
        del cls, request
        return answer()

    monkeypatch.setattr(DocAdmin, "visible_rows", classmethod(broken))
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(
        transport=transport, base_url=ORIGIN, cookies=editor.http.cookies
    ) as http:
        response = await http.get(f"{API}/models/docs/items")
    assert response.status_code == 500
    assert "level" not in response.text


async def test_targets_of_unregistered_models_are_not_scoped(
    db: AsyncEngine, secret_key: str
) -> None:
    """Folders are not registered here: any existing folder key may be set."""
    sub = FastAPI()
    instance = Admin(sub, engine=db, auth_backend=PermBackend(), secret_key=secret_key)
    instance.register(DocAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(sub), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")
        login = await http.post(
            f"{API}/auth/login",
            json={"username": "editor", "password": PASSWORD},
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
        assert login.status_code == 200, login.text
        editor = Client(http)
        assert (await editor.patch("/models/docs/items/1", {"folder_id": 2})).status_code == 200
        missing = await editor.patch("/models/docs/items/1", {"folder_id": 99})
        assert missing.status_code == 422


async def test_new_hidden_keys_are_refused_on_update(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.patch("/models/docs/items/4", {"badges": [3, 2]})
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["type"] == "foreign_key"
    assert await _badges_of(db, 4) == {3}


async def test_the_reverse_side_refuses_hidden_keys(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    hidden = await editor.patch("/models/badges/items/1", {"docs": [1, 2]})
    missing = await editor.patch("/models/badges/items/1", {"docs": [1, 99]})
    assert hidden.status_code == 422
    assert hidden.json() == missing.json()
    assert await _badges_of(db, 2) == set()


async def test_the_reverse_side_may_not_leave_the_scope(sign_in: SignIn, db: AsyncEngine) -> None:
    """Badge 3 is visible only through doc 4: unlinking it from its own side is refused."""
    editor = await sign_in("editor")
    response = await editor.patch("/models/badges/items/3", {"docs": []})
    assert (response.status_code, _code(response)) == (403, "out_of_scope")
    assert await _badges_of(db, 4) == {3}  # rolled back


async def test_errors_across_fields_do_not_tell_hidden_from_missing(sign_in: SignIn) -> None:
    """With two scoped fields, the 422 details are the same for a hidden or a missing key."""
    editor = await sign_in("editor")
    hidden = await editor.patch("/models/docs/items/4", {"badges": [3, 2], "tags": [999]})
    missing = await editor.patch("/models/docs/items/4", {"badges": [3, 998], "tags": [999]})
    assert hidden.status_code == missing.status_code == 422
    assert hidden.json() == missing.json()
    locs = [issue["loc"] for issue in hidden.json()["error"]["details"]]
    assert locs == [["badges"], ["tags"]]
