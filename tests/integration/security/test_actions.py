"""Bulk and row actions: permissions, all-or-nothing, locking (ADR-0015, M25).

Articles are scoped for everyone but "root" (owner "secret" is hidden), the
view hook hides "private" and the edit hook refuses "locked". Runs on SQLite,
and on PostgreSQL / MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ColumnElement, ForeignKey, String, insert, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, selectinload
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio.actions import ActionRefused, action
from faststudio.api import actions as actions_module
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


class ActBase(DeclarativeBase):
    pass


class Article(ActBase):
    __tablename__ = "a_articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(String(200), default="")
    owner: Mapped[str] = mapped_column(String(40), default="alice")
    published: Mapped[bool] = mapped_column(default=False)
    comments: Mapped[list[Comment]] = relationship(back_populates="article")


class Comment(ActBase):
    __tablename__ = "a_comments"

    id: Mapped[int] = mapped_column(primary_key=True)
    article_id: Mapped[int] = mapped_column(ForeignKey("a_articles.id"))
    article: Mapped[Article] = relationship(back_populates="comments")


class PermissionLink(ActBase):
    """A host class mapped onto the permission association table (never registered)."""

    __table__ = user_permissions


class AccountView(ActBase):
    """A second mapping of the account table, e.g. a read model (never registered)."""

    __table__ = AuthUser.__table__


class _LockLostError(Exception):
    sqlite_errorcode = 5  # SQLITE_BUSY: a lost lock race (api/_db_errors.py)


@action(label="Publish", permission="publish", confirm="Publish them?")
async def publish(request: Request, session: AsyncSession, objects: Sequence[Article]) -> str:
    del request, session
    if any(not article.body for article in objects):
        raise ActionRefused("Empty" + chr(0x202E) + " articles\ncannot be published." + chr(7))
    for article in objects:
        article.published = True
    return f"{len(objects)} published."


@action(label="Archive", permission="edit", placement="row")
async def archive(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, session
    for article in objects:
        article.title = f"{article.title} (archived)"


@action(label="Give away", permission="edit")
async def give_away(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, session
    for article in objects:
        article.owner = "secret"  # leaves the editor's scope: refused (B1)


@action(label="Explode", permission="edit")
async def explode(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, session
    objects[0].title = "half done"
    message = "boom with secret data"
    raise RuntimeError(message)


@action(label="Weird", permission="edit")
async def weird(request: Request, session: AsyncSession, objects: Sequence[Article]) -> Any:
    del request, session, objects
    return 42


@action(label="Blank", permission="edit")
async def blank(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    """NOT NULL violation: an IntegrityError on SQLite, PostgreSQL and MySQL's default
    STRICT_TRANS_TABLES mode (since 5.7)."""
    del request
    objects[0].title = None  # type: ignore[assignment]  # NOT NULL: the database refuses
    await session.flush()


@action(label="Commit", permission="edit")
async def committer(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request
    objects[0].owner = "secret"
    await session.commit()  # forbidden: the visibility re-check must run first


@action(label="Add hidden", permission="edit")
async def adder(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    session.add(Article(id=50, title="sneaky", body="x", owner="secret"))


@action(label="Change another", permission="edit")
async def other_row(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    spare = await session.get(Article, 7)
    assert spare is not None
    spare.owner = "secret"  # not selected, still re-checked


@action(label="Promote", permission="edit")
async def promote(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    account = await session.get(AuthUser, 3)
    assert account is not None
    account.is_superuser = True  # bypasses the guard and the escalation rules: refused


@action(label="Comment", permission="edit")
async def commenter(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request
    session.add(Comment(id=50, article_id=objects[0].id))  # Comment is not registered


@action(label="Trash", permission="edit")
async def trash(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request
    for article in objects:
        await session.delete(article)


@action(label="Remove account", permission="edit")
async def remove_account(
    request: Request, session: AsyncSession, objects: Sequence[Article]
) -> None:
    del request, objects
    account = await session.get(AuthUser, 1)  # the root superuser
    assert account is not None
    await session.delete(account)  # bypasses self_lockout and last_admin: refused


@action(label="Grant", permission="edit")
async def grant(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    permission = await session.scalar(
        select(AuthPermission)
        .where(AuthPermission.codename == "articles.delete")
        .options(selectinload(AuthPermission.users))
    )
    editor = await session.get(AuthUser, 3)
    assert permission is not None
    assert editor is not None
    permission.users.append(editor)  # a grant through the association table: refused


@action(label="Grant to me", permission="edit")
async def grant_reverse(
    request: Request, session: AsyncSession, objects: Sequence[Article]
) -> None:
    del request, objects
    permission = await session.scalar(
        select(AuthPermission).where(AuthPermission.codename == "articles.delete")
    )
    editor = await session.scalar(
        select(AuthUser).where(AuthUser.id == 3).options(selectinload(AuthUser.permissions))
    )
    assert permission is not None
    assert editor is not None
    editor.permissions.append(permission)  # the same grant from the user's side


@action(label="Link", permission="edit")
async def link_grant(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    permission_id = await session.scalar(
        select(AuthPermission.id).where(AuthPermission.codename == "articles.delete")
    )
    session.add(PermissionLink(user_id=3, permission_id=permission_id))


@action(label="Flip", permission="edit")
async def account_flip(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, objects
    account = await session.get(AccountView, 3)
    assert account is not None
    account.is_superuser = True  # type: ignore[attr-defined]


class _BareRefusal(ActionRefused):
    """A host subclass that never calls `ActionRefused.__init__`: it has no `message`."""

    def __init__(self) -> None:  # deliberately skips ActionRefused.__init__
        Exception.__init__(self, "secret host data")


def _list_refusal() -> ActionRefused:
    return ActionRefused(["secret", "host data"])  # type: ignore[arg-type]  # host misuse


#: What `refuse_oddly` raises; a test may swap it.
ODD_REFUSAL: dict[str, Callable[[], ActionRefused]] = {"raise": _list_refusal}


@action(label="Refuse oddly", permission="edit")
async def refuse_oddly(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, session
    objects[0].title = "half done"
    raise ODD_REFUSAL["raise"]()


BUSY_CALLS: list[int] = []


@action(label="Busy", permission="edit")
async def busy(request: Request, session: AsyncSession, objects: Sequence[Article]) -> None:
    del request, session, objects
    BUSY_CALLS.append(1)
    raise OperationalError("UPDATE ...", {}, _LockLostError())  # after the host started


class ArticleAdmin(ModelAdmin, model=Article):
    identity = "articles"
    list_display = ("id", "title", "owner", "published")
    extra_permissions = {"publish": "Publish articles"}  # noqa: RUF012 - a ModelAdmin option
    actions = (
        publish,
        archive,
        give_away,
        explode,
        weird,
        blank,
        committer,
        adder,
        other_row,
        promote,
        busy,
        commenter,
        trash,
        remove_account,
        grant,
        grant_reverse,
        link_grant,
        account_flip,
        refuse_oddly,
        "delete_selected",
    )

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else Article.owner != "secret"

    @classmethod
    async def has_view_permission(cls, request: Request, obj: object | None = None) -> bool:
        if isinstance(obj, Article) and obj.title == "private":
            return False
        return await super().has_view_permission(request, obj)

    @classmethod
    async def has_edit_permission(cls, request: Request, obj: object | None = None) -> bool:
        if isinstance(obj, Article) and obj.title == "locked":
            return False
        return await super().has_edit_permission(request, obj)


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "publisher": ("articles.view", "articles.publish"),
    "editor": ("articles.view", "articles.edit"),
    "deleter": ("articles.view", "articles.delete"),
    "viewer": ("articles.view",),
    "blind": ("articles.publish",),  # a codename without view
}
ARTICLES = [
    (1, "draft", "text", "alice"),
    (2, "empty", "", "alice"),
    (3, "locked", "text", "alice"),
    (4, "private", "text", "alice"),
    (5, "theirs", "text", "secret"),
    (6, "commented", "text", "alice"),
    (7, "spare", "text", "alice"),
]


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/actions.db")
    async with engine.begin() as conn:
        for base in (ActBase, AuthBase):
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
            Article(id=pk, title=title, body=body, owner=owner)
            for pk, title, body, owner in ARTICLES
        )
        await session.flush()
        session.add(Comment(id=1, article_id=6))
        names = list(USERS)
        await session.execute(
            insert(user_permissions),
            [
                {"user_id": names.index(user) + 1, "permission_id": ids[c]}
                for user, granted in USERS.items()
                for c in granted
            ],
        )
        if request.param == "postgres":  # explicit ids do not advance sequences
            for table in ("a_articles", "a_comments", "t_users", "t_permissions"):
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
            for base in (ActBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


@pytest.fixture
def admin(app: FastAPI, db: AsyncEngine, secret_key: str) -> Admin:
    instance = Admin(
        app, engine=db, auth_backend=PermBackend(), secret_key=secret_key, max_action_keys=5
    )
    instance.register(ArticleAdmin)
    return instance


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def run(self, name: str, pks: object) -> httpx.Response:
        return await self.http.post(
            f"{API}/models/articles/actions/{name}", json={"pks": pks}, headers=self.headers()
        )

    async def meta_actions(self) -> list[str]:
        meta = (await self.http.get(f"{API}/meta")).json()
        found = [m for m in meta["models"] if m["identity"] == "articles"]
        return [a["name"] for a in found[0]["actions"]] if found else []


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


async def _articles(db: AsyncEngine) -> dict[int, tuple[str, str, bool]]:
    async with AsyncSession(db) as session:
        rows = await session.execute(
            select(Article.id, Article.title, Article.owner, Article.published)
        )
        return {pk: (title, owner, published) for pk, title, owner, published in rows.all()}


# --------------------------------------------------------------------------- meta


async def test_meta_lists_the_actions_each_admin_may_run(sign_in: SignIn) -> None:
    expected = {
        "root": [
            "publish",
            "archive",
            "give_away",
            "explode",
            "weird",
            "blank",
            "committer",
            "adder",
            "other_row",
            "promote",
            "busy",
            "commenter",
            "trash",
            "remove_account",
            "grant",
            "grant_reverse",
            "link_grant",
            "account_flip",
            "refuse_oddly",
            "delete_selected",
        ],
        "publisher": ["publish"],
        "editor": [
            "archive",
            "give_away",
            "explode",
            "weird",
            "blank",
            "committer",
            "adder",
            "other_row",
            "promote",
            "busy",
            "commenter",
            "trash",
            "remove_account",
            "grant",
            "grant_reverse",
            "link_grant",
            "account_flip",
            "refuse_oddly",
        ],
        "deleter": ["delete_selected"],
        "viewer": [],
        "blind": [],  # the model is not even listed
    }
    for username, names in expected.items():
        assert await (await sign_in(username)).meta_actions() == names, username
    root = await sign_in("root")
    meta = (await root.http.get(f"{API}/meta")).json()
    by_name = {a["name"]: a for a in meta["models"][0]["actions"]}
    assert by_name["publish"] == {
        "name": "publish",
        "label": "Publish",
        "placement": "both",
        "confirm": "Publish them?",
        "destructive": False,
    }
    assert by_name["archive"]["placement"] == "row"
    assert by_name["delete_selected"]["destructive"] is True
    assert meta["max_action_keys"] == 5  # the SPA caps its selection to this


# --------------------------------------------------------------------------- running


async def test_an_action_runs_on_every_selected_record(sign_in: SignIn, db: AsyncEngine) -> None:
    publisher = await sign_in("publisher")
    response = await publisher.run("publish", ["7", "1"])
    assert response.status_code == 200, response.text
    assert response.json() == {"message": "2 published.", "count": 2}
    rows = await _articles(db)
    assert rows[1][2] is True
    assert rows[7][2] is True
    assert rows[6][2] is False


async def test_permissions_are_checked_first(sign_in: SignIn) -> None:
    viewer, blind, editor = await sign_in("viewer"), await sign_in("blind"), await sign_in("editor")
    assert (await viewer.run("publish", ["1"])).status_code == 403
    assert (await blind.run("publish", ["1"])).status_code == 403  # a codename needs view too
    assert (await editor.run("delete_selected", ["1"])).status_code == 403
    unknown = await editor.run("nope", ["1"])
    assert (unknown.status_code, _code(unknown)) == (404, "not_found")
    # Without model view, real and unknown names look the same (no name oracle).
    assert (await blind.run("nope", ["1"])).status_code == 403


async def test_hidden_or_missing_records_are_not_found(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    before = await _articles(db)
    responses = [
        await editor.run("archive", ["1", "99"]),  # missing
        await editor.run("archive", ["1", "5"]),  # outside visible_rows
        await editor.run("archive", ["1", "4"]),  # refused by the view hook
    ]
    assert [(r.status_code, _code(r)) for r in responses] == [(404, "not_found")] * 3
    assert responses[1].json() == responses[0].json()
    assert await _articles(db) == before  # nothing ran


async def test_one_refused_record_refuses_the_whole_action(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    editor = await sign_in("editor")
    before = await _articles(db)
    response = await editor.run("archive", ["1", "3"])  # 3 is "locked" for edit
    assert (response.status_code, _code(response)) == (403, "forbidden")
    assert await _articles(db) == before


async def test_action_refused_rolls_back_with_a_plain_message(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    publisher = await sign_in("publisher")
    response = await publisher.run("publish", ["1", "2"])  # 2 has no body
    assert (response.status_code, _code(response)) == (409, "action_refused")
    assert response.json()["error"]["message"] == "Empty articlescannot be published."
    assert (await _articles(db))[1][2] is False


async def test_a_string_refusal_logs_nothing(
    sign_in: SignIn, caplog: pytest.LogCaptureFixture
) -> None:
    publisher = await sign_in("publisher")
    with caplog.at_level("WARNING", logger="faststudio"):
        response = await publisher.run("publish", ["2"])
    assert (response.status_code, _code(response)) == (409, "action_refused")
    assert not [r for r in caplog.records if r.name.startswith("faststudio")]


@pytest.mark.parametrize(
    ("refusal", "kind"),
    [(_list_refusal, "list"), (_BareRefusal, "NoneType")],
    ids=["list-message", "subclass-without-message"],
)
async def test_a_refusal_with_a_non_string_message_is_generic_and_logged(
    sign_in: SignIn,
    db: AsyncEngine,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    *,
    refusal: Callable[[], ActionRefused],
    kind: str,
) -> None:
    """H6 (ADR-0030 §2): the client keeps the generic text; the host is told why. A
    subclass that skipped `__init__` (no `message` at all) takes the same path."""
    monkeypatch.setitem(ODD_REFUSAL, "raise", refusal)
    editor = await sign_in("editor")
    before = await _articles(db)
    with caplog.at_level("WARNING", logger="faststudio"):
        response = await editor.run("refuse_oddly", ["1"])
    assert (response.status_code, _code(response)) == (409, "action_refused")
    assert response.json()["error"]["message"] == "The action was refused."
    assert "secret" not in response.text
    assert "host data" not in response.text
    assert await _articles(db) == before
    records = [r for r in caplog.records if r.name == "faststudio.api"]
    assert [(r.levelname, r.getMessage()) for r in records] == [
        (
            "WARNING",
            f"Action refuse_oddly on articles raised ActionRefused with a {kind} message, "
            "not a str; the admin sees the generic text.",
        )
    ]
    assert "secret" not in caplog.text


async def test_host_errors_roll_back_and_leak_nothing(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    before = await _articles(db)
    for name in ("explode", "weird"):
        response = await editor.run(name, ["1"])
        assert (response.status_code, _code(response)) == (500, "internal_error"), name
        assert "secret" not in response.text
    assert await _articles(db) == before


async def test_database_errors_in_actions_are_conflicts(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.run("blank", ["1"])
    assert (response.status_code, _code(response)) == (409, "conflict")
    assert (await _articles(db))[1][0] == "draft"


async def test_an_action_may_not_move_records_out_of_scope(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    editor, root = await sign_in("editor"), await sign_in("root")
    response = await editor.run("give_away", ["1"])
    assert (response.status_code, _code(response)) == (403, "out_of_scope")
    assert (await _articles(db))[1][1] == "alice"
    assert (await root.run("give_away", ["1"])).status_code == 200  # unscoped


@pytest.mark.parametrize(
    ("pks", "expected"),
    [
        ([], "too_short"),
        (["1", "1"], "value_error"),
        (["1", "01"], "value_error"),  # the same key once parsed
        (["1", "2", "3", "6", "7", "1x"], "too_long"),  # max_action_keys=5
        (["not-a-key"], "value_error"),
        ("1", "list_type"),
    ],
)
async def test_bodies_are_validated(sign_in: SignIn, pks: object, expected: str) -> None:
    editor = await sign_in("editor")
    response = await editor.run("archive", pks)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"][0]["type"] == expected


async def test_actions_need_csrf(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    response = await editor.http.post(
        f"{API}/models/articles/actions/archive", json={"pks": ["1"]}, headers={"origin": ORIGIN}
    )
    assert (response.status_code, _code(response)) == (403, "csrf_failed")


# --------------------------------------------------------------------------- delete_selected


async def test_delete_selected(sign_in: SignIn, db: AsyncEngine) -> None:
    deleter = await sign_in("deleter")
    response = await deleter.run("delete_selected", ["1", "7"])
    assert response.status_code == 200, response.text
    assert response.json() == {"message": "Deleted: 2", "count": 2}
    assert set(await _articles(db)) == {2, 3, 4, 5, 6}


async def test_delete_selected_is_all_or_nothing(sign_in: SignIn, db: AsyncEngine) -> None:
    """Article 6 still has a comment: nothing is deleted."""
    deleter = await sign_in("deleter")
    response = await deleter.run("delete_selected", ["1", "6"])
    assert (response.status_code, _code(response)) == (409, "conflict")
    assert {1, 6} <= set(await _articles(db))


# --------------------------------------------------------------------------- locking


class _DeadlockError(Exception):
    sqlstate = "40P01"  # PostgreSQL deadlock_detected


class _MySQLDeadlockError(Exception):
    def __init__(self) -> None:
        super().__init__(1213, "Deadlock found")  # ER_LOCK_DEADLOCK


@pytest.mark.parametrize("lost", [_LockLostError, _DeadlockError, _MySQLDeadlockError])
async def test_lost_lock_races_are_retried(
    sign_in: SignIn, db: AsyncEngine, monkeypatch: pytest.MonkeyPatch, lost: type[Exception]
) -> None:
    editor = await sign_in("editor")
    real = actions_module._load_locked
    calls: list[int] = []

    async def flaky(*args: Any, **kwargs: Any) -> list[object]:
        calls.append(1)
        if len(calls) < 3:
            raise OperationalError("SELECT ...", {}, lost())
        return await real(*args, **kwargs)

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr(actions_module, "_load_locked", flaky)
    monkeypatch.setattr(actions_module, "_sleep", no_wait)
    response = await editor.run("archive", ["1"])
    assert response.status_code == 200, response.text
    assert len(calls) == 3
    assert (await _articles(db))[1][0] == "draft (archived)"


async def test_lock_retries_are_bounded(
    sign_in: SignIn, db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    editor = await sign_in("editor")
    calls: list[int] = []

    async def always_lost(*args: Any, **kwargs: Any) -> list[object]:
        del args, kwargs
        calls.append(1)
        raise OperationalError("SELECT ...", {}, _LockLostError())

    async def no_wait(_: float) -> None:
        return None

    monkeypatch.setattr(actions_module, "_load_locked", always_lost)
    monkeypatch.setattr(actions_module, "_sleep", no_wait)
    response = await editor.run("archive", ["1"])
    assert (response.status_code, _code(response)) == (409, "conflict")
    assert len(calls) == actions_module.LOCK_ATTEMPTS
    assert (await _articles(db))[1][0] == "draft"


async def test_concurrent_actions_on_overlapping_rows(sign_in: SignIn, db: AsyncEngine) -> None:
    """Rows are locked in key order: overlapping selections never deadlock into a 500."""
    first, second = await sign_in("editor"), await sign_in("editor")
    responses = await asyncio.gather(
        first.run("archive", ["7", "1"]), second.run("archive", ["1", "7"])
    )
    # Locks are taken in key order, so the second request waits instead of deadlocking.
    assert [r.status_code for r in responses] == [200, 200], [r.text for r in responses]
    titles = await _articles(db)
    assert titles[1][0] == "draft (archived) (archived)"
    assert titles[7][0] == "spare (archived) (archived)"


async def test_host_code_is_never_retried(sign_in: SignIn, db: AsyncEngine) -> None:
    """A lock conflict after the action started is a 409, with exactly one run."""
    editor = await sign_in("editor")
    BUSY_CALLS.clear()
    response = await editor.run("busy", ["1"])
    assert (response.status_code, _code(response)) == (409, "conflict")
    assert BUSY_CALLS == [1]


# --------------------------------------------------------------------------- what host code may do


async def test_host_code_may_not_commit(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.run("committer", ["1"])
    assert (response.status_code, _code(response)) == (500, "internal_error")
    assert (await _articles(db))[1][1] == "alice"  # nothing was saved


@pytest.mark.parametrize("name", ["adder", "other_row"])
async def test_every_affected_row_is_rechecked(sign_in: SignIn, db: AsyncEngine, name: str) -> None:
    """Rows the action adds or changes besides the selection must stay in scope too."""
    editor = await sign_in("editor")
    response = await editor.run(name, ["1"])
    assert (response.status_code, _code(response)) == (403, "out_of_scope")
    rows = await _articles(db)
    assert 50 not in rows
    assert rows[7][1] == "alice"


async def test_host_code_may_not_change_account_rows(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.run("promote", ["1"])
    assert (response.status_code, _code(response)) == (500, "internal_error")
    async with AsyncSession(db) as session:
        account = await session.get(AuthUser, 3)
        assert account is not None
        assert account.is_superuser is False


async def test_host_code_may_not_delete_account_rows(sign_in: SignIn, db: AsyncEngine) -> None:
    editor = await sign_in("editor")
    response = await editor.run("remove_account", ["1"])
    assert (response.status_code, _code(response)) == (500, "internal_error")
    async with AsyncSession(db) as session:
        assert await session.get(AuthUser, 1) is not None


async def test_unregistered_and_deleted_rows_need_no_scope(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    editor = await sign_in("editor")
    assert (await editor.run("commenter", ["1"])).status_code == 200
    trashed = await editor.run("trash", ["7"])
    assert trashed.status_code == 200, trashed.text
    async with AsyncSession(db) as session:
        assert await session.get(Comment, 50) is not None
    assert 7 not in await _articles(db)


@pytest.mark.parametrize("name", ["grant", "grant_reverse", "link_grant"])
async def test_host_code_may_not_grant_permissions(
    sign_in: SignIn, db: AsyncEngine, name: str
) -> None:
    """Links through a permission association table bypass the escalation rules: refused."""
    editor = await sign_in("editor")
    response = await editor.run(name, ["1"])
    assert (response.status_code, _code(response)) == (500, "internal_error")
    async with AsyncSession(db) as session:
        links = await session.scalars(
            select(user_permissions.c.permission_id).where(user_permissions.c.user_id == 3)
        )
        granted = set(links.all())
        codes = await session.scalars(
            select(AuthPermission.codename).where(AuthPermission.id.in_(granted))
        )
        assert "articles.delete" not in set(codes.all())


async def test_other_mappings_of_account_tables_are_refused(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    """Checked by mapped table, not by class: a read model of the users table is refused."""
    editor = await sign_in("editor")
    response = await editor.run("account_flip", ["1"])
    assert (response.status_code, _code(response)) == (500, "internal_error")
    async with AsyncSession(db) as session:
        account = await session.get(AuthUser, 3)
        assert account is not None
        assert account.is_superuser is False
