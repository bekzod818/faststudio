"""Audit log: events, redaction, fail-closed data events, fail-open auth events,
the read-only audit admin and B2 visibility (ADR-0016, M27).

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

import asyncio
import dataclasses
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Column, ColumnElement, ForeignKey, String, Table, Text, insert, select, text
from sqlalchemy.dialects import mysql
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio.actions import action
from faststudio.api import _audit as audit_module
from faststudio.audit import AuditEvent
from faststudio.auth.permissions import current_admin
from faststudio.contrib.audit import AuditModels, DatabaseAuditSink, audit_admin
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import AuthBase, AuthPermission, AuthUser, PermBackend
from tests.factories.auth_models import user_permissions as perm_links

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class AuBase(DeclarativeBase):
    pass


note_tags = Table(
    "au_note_tags",
    AuBase.metadata,
    Column("note_id", ForeignKey("au_notes.id"), primary_key=True),
    Column("tag_id", ForeignKey("au_tags.id"), primary_key=True),
)


class Tag(AuBase):
    __tablename__ = "au_tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40))


class Note(AuBase):
    __tablename__ = "au_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(120))
    body: Mapped[str] = mapped_column(Text, default="")
    owner: Mapped[str] = mapped_column(String(40), default="alice")
    ssn: Mapped[str] = mapped_column(String(20), default="")
    internal: Mapped[str] = mapped_column(String(40), default="never shown")
    tags: Mapped[list[Tag]] = relationship(secondary=note_tags)


class Code(AuBase):
    """String keys: B2 compares them byte for byte."""

    __tablename__ = "au_codes"

    #: Case-sensitive keys on MySQL too ("abc" and "ABC" are two rows); utf8mb4_bin
    #: still pads, which the audit comparison must not.
    code: Mapped[str] = mapped_column(
        String(20).with_variant(mysql.VARCHAR(20, collation="utf8mb4_bin"), "mysql"),
        primary_key=True,
    )
    owner: Mapped[str] = mapped_column(String(40))


class Token(AuBase):
    """UUID keys: events of a scoped model with this key type are always hidden."""

    __tablename__ = "au_tokens"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(String(40))


audit = AuditModels(AuBase)


def _scoped(column: Any) -> Callable[[Request], ColumnElement[bool] | None]:
    def rule(request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else column != "secret"

    return rule


@action(label="Touch", permission="edit")
async def touch(request: Request, session: AsyncSession, objects: Sequence[Note]) -> None:
    del request, session
    for note in objects:
        if note.title != "keep":
            note.title = f"{note.title}!"


@action(label="Flushy", permission="edit")
async def flushy(request: Request, session: AsyncSession, objects: Sequence[Note]) -> None:
    """Changes, then queries: autoflush must not hide the old values (B6)."""
    del request
    for note in objects:
        note.title = "flushed"
    await session.scalar(select(Note.id).where(Note.title == "flushed"))
    await session.flush()


class RevokingBackend(PermBackend):
    """PermBackend with "sign out everywhere" (the rotation itself is not under test)."""

    @property
    def faststudio_capabilities(self) -> Any:
        return dataclasses.replace(super().faststudio_capabilities, session_revocation=self)

    async def rotate_session_token(self, session: AsyncSession, account_id: str) -> None:
        del session, account_id


class AccountAdmin(ModelAdmin, model=AuthUser):
    identity = "accounts"
    exclude = ("password_hash",)


@action(label="Tag", permission="edit")
async def tag_it(request: Request, session: AsyncSession, objects: Sequence[Note]) -> None:
    """Adds tag 2 and removes tag 1 through the ORM (B6: links are recorded too)."""
    del request
    tag = await session.get(Tag, 2)
    for note in objects:
        await session.refresh(note, ["tags"])
        note.tags = [t for t in note.tags if t.id != 1] + ([tag] if tag else [])


class NoteAdmin(ModelAdmin, model=Note):
    identity = "notes"
    exclude = ("internal",)
    many_to_many = ("tags",)
    many_to_many_limits = {"tags": 3}  # noqa: RUF012 - a ModelAdmin option
    audit_redact = ("ssn",)
    actions = (touch, flushy, tag_it, "delete_selected")

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _scoped(Note.owner)(request)


class TagAdmin(ModelAdmin, model=Tag):
    identity = "tags"

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else Tag.id != 2


class CodeAdmin(ModelAdmin, model=Code):
    identity = "codes"

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _scoped(Code.owner)(request)


class TokenAdmin(ModelAdmin, model=Token):
    identity = "tokens"

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _scoped(Token.owner)(request)


EDIT = ("notes.view", "notes.create", "notes.edit", "notes.delete", "tags.view")
AUDIT = ("faststudio_audit_event.view",)
USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "editor": (*EDIT, *AUDIT, "codes.view", "tokens.view"),
    "auditor": (*AUDIT, "notes.view"),
    "tagger": (*AUDIT, "tags.view"),
    "plain": EDIT,
}


class FailingSink:
    record_unknown_usernames = False

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error or RuntimeError("sink down with secret value")

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        del session, event
        raise self.error


class BadRowSink(DatabaseAuditSink):
    """Adds a row the database refuses: must be a 500, never the write's 409."""

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        session.add(Tag(id=1, name="duplicate key"))


class SlowSink(DatabaseAuditSink):
    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        await asyncio.sleep(10)


class CommittingSink(DatabaseAuditSink):
    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        await super().record(session, event)
        await session.commit()


class RollingBackSink(DatabaseAuditSink):
    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        await session.rollback()


class ListSink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        del session
        self.events.append(event)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/audit.db")
    async with engine.begin() as conn:
        for base in (AuBase, AuthBase):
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
        session.add_all([Tag(id=1, name="news"), Tag(id=2, name="tech"), Tag(id=3, name="misc")])
        session.add_all(
            [
                Note(id=1, title="mine", ssn="123-45", owner="alice"),
                Note(id=2, title="hidden", owner="secret"),
                Note(id=3, title="keep", owner="alice"),
            ]
        )
        session.add_all(
            [
                Code(code="abc", owner="alice"),
                Code(code="ABC", owner="secret"),
                Token(id=uuid.UUID(int=1), owner="alice"),
            ]
        )
        await session.flush()
        names = list(USERS)
        await session.execute(
            insert(perm_links),
            [
                {"user_id": names.index(user) + 1, "permission_id": ids[c]}
                for user, granted in USERS.items()
                for c in granted
            ],
        )
        if request.param == "postgres":  # explicit ids do not advance sequences
            for table in ("au_notes", "au_tags", "t_users", "t_permissions"):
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
            for base in (AuBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


Factory = Callable[..., Admin]


@pytest.fixture
def make_admin(app: FastAPI, db: AsyncEngine, secret_key: str) -> Factory:
    def build(
        sink: object | None = None,
        *,
        accounts: bool = False,
        revoking: bool = False,
        **backend: Any,
    ) -> Admin:
        instance = Admin(
            app,
            engine=db,
            auth_backend=(RevokingBackend if revoking else PermBackend)(**backend),
            secret_key=secret_key,
            audit_log=DatabaseAuditSink(audit) if sink is None else sink,  # type: ignore[arg-type]
        )
        for model_admin in (NoteAdmin, TagAdmin, CodeAdmin, TokenAdmin, audit_admin(audit)):
            instance.register(model_admin)
        if accounts:
            instance.register(AccountAdmin)
        return instance

    return build


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def send(self, method: str, path: str, body: object = None) -> httpx.Response:
        return await self.http.request(method, f"{API}{path}", json=body, headers=self.headers())


SignIn = Callable[..., Awaitable[Client]]


@pytest.fixture
async def sign_in(app: FastAPI) -> AsyncIterator[SignIn]:
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str, password: str = PASSWORD, status: int = 200) -> Client:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": password},
                headers={
                    "x-faststudio-csrf": http.cookies["faststudio_csrftoken"],
                    "origin": ORIGIN,
                },
            )
            assert response.status_code == status, response.text
            return Client(http)

        yield _sign_in


async def _events(db: AsyncEngine) -> list[Any]:
    async with AsyncSession(db) as session:
        rows = await session.scalars(select(audit.event).order_by(audit.event.id))
        return list(rows.all())


async def _data_events(db: AsyncEngine) -> list[Any]:
    return [e for e in await _events(db) if e.action not in {"login", "logout", "login_failed"}]


async def _titles(db: AsyncEngine) -> dict[int, str]:
    async with AsyncSession(db) as session:
        rows = await session.execute(select(Note.id, Note.title))
        return {row.id: row.title for row in rows.all()}


# --------------------------------------------------------------------------- data events


async def test_create_update_delete_record_who_what_and_values(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    editor = await sign_in("editor")
    created = await editor.send(
        "POST", "/models/notes/items", {"title": "new", "ssn": "999-99", "tags": [1]}
    )
    assert created.status_code == 201, created.text
    pk = created.json()["pk"]
    updated = await editor.send(
        "PATCH", f"/models/notes/items/{pk}", {"title": "renamed", "tags": [3]}
    )
    assert updated.status_code == 200, updated.text
    assert (await editor.send("DELETE", f"/models/notes/items/{pk}")).status_code == 204

    create, update, delete = await _data_events(db)
    assert (create.action, create.effect, create.model, create.key) == (
        "create",
        "created",
        "notes",
        pk,
    )
    assert (create.source, create.actor_id, create.actor_label) == ("http", "2", "editor")
    assert create.client
    assert create.changes["title"] == [None, "new"]
    assert create.changes["ssn"] == [None, "[redacted]"]  # ModelAdmin.audit_redact
    assert "internal" not in create.changes  # excluded: never recorded
    assert create.changes["tags"] == {"added": [1], "removed": []}
    assert (update.action, update.effect) == ("update", "updated")
    assert update.changes == {
        "title": ["new", "renamed"],
        "tags": {"added": [3], "removed": [1]},
    }
    assert (delete.action, delete.effect, delete.key) == ("delete", "deleted", pk)
    assert delete.changes["title"] == ["renamed", None]
    assert delete.changes["ssn"] == ["[redacted]", None]
    assert "internal" not in delete.changes


async def test_actions_record_one_event_per_selected_object(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    root = await sign_in("root")
    response = await root.send("POST", "/models/notes/actions/touch", {"pks": ["1", "3"]})
    assert response.status_code == 200, response.text
    response = await root.send("POST", "/models/notes/actions/delete_selected", {"pks": ["2"]})
    assert response.status_code == 200, response.text
    touched, kept, removed = await _data_events(db)
    assert (touched.action, touched.key, touched.effect) == ("action:touch", "1", "updated")
    assert touched.changes == {"title": ["mine", "mine!"]}
    assert (kept.key, kept.effect, kept.changes) == ("3", None, {})
    assert (removed.action, removed.key, removed.effect) == (
        "action:delete_selected",
        "2",
        "deleted",
    )
    assert removed.changes["title"] == ["hidden", None]


async def test_password_changes_record_events_without_values(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin(password_endpoints=True)
    root = await sign_in("root")
    response = await root.send(
        "POST", "/auth/password", {"current_password": PASSWORD, "new_password": "x" * 20 + "q1!"}
    )
    assert response.status_code == 204, response.text
    events = [e for e in await _events(db) if e.action == "change_password"]
    assert [(e.actor_label, e.key, e.changes) for e in events] == [("root", "1", {})]
    assert PASSWORD not in str([e.changes for e in await _events(db)])


async def test_actions_capture_values_from_before_an_autoflush(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    root = await sign_in("root")
    response = await root.send("POST", "/models/notes/actions/flushy", {"pks": ["1"]})
    assert response.status_code == 200, response.text
    (event,) = await _data_events(db)
    assert event.changes == {"title": ["mine", "flushed"]}


async def test_set_password_and_sign_out_everywhere_record_account_events(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin(accounts=True, revoking=True, password_endpoints=True)
    root = await sign_in("root")
    response = await root.send(
        "POST", "/models/accounts/items/2/password", {"new_password": "x" * 20 + "q1!"}
    )
    assert response.status_code == 204, response.text
    assert (await root.send("POST", "/auth/sign-out-everywhere")).status_code == 204
    events = [e for e in await _events(db) if e.action in {"set_password", "sign_out_everywhere"}]
    assert [(e.action, e.model, e.key, e.actor_label, e.changes) for e in events] == [
        ("set_password", "accounts", "2", "root", {}),
        ("sign_out_everywhere", "accounts", "1", "root", {}),
    ]
    login = next(e for e in await _events(db) if e.action == "login")
    assert (login.model, login.key) == ("accounts", "1")  # under the account model


async def test_sign_out_everywhere_fails_open(
    make_admin: Factory, sign_in: SignIn, caplog: pytest.LogCaptureFixture
) -> None:
    make_admin(FailingSink(), revoking=True)
    root = await sign_in("root")
    assert (await root.send("POST", "/auth/sign-out-everywhere")).status_code == 204
    assert "failed on sign_out_everywhere" in caplog.text


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("POST", "/models/notes/items", {"title": "new"}),
        ("PATCH", "/models/notes/items/1", {"title": "changed"}),
        ("DELETE", "/models/notes/items/3", None),
        ("POST", "/models/notes/actions/touch", {"pks": ["1"]}),
        ("POST", "/models/notes/actions/delete_selected", {"pks": ["3"]}),
    ],
)
async def test_a_failing_sink_rolls_every_data_change_back(  # noqa: PLR0917 - fixtures
    make_admin: Factory,
    sign_in: SignIn,
    db: AsyncEngine,
    method: str,
    path: str,
    body: object,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_admin(FailingSink())
    before = await _titles(db)
    root = await sign_in("root")  # sign-ins fail open
    response = await root.send(method, path, body)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert await _titles(db) == before
    assert "Audit sink FailingSink failed" in caplog.text
    assert "secret value" not in caplog.text


async def test_a_failing_sink_rolls_a_password_change_back(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin(FailingSink(), password_endpoints=True)
    root = await sign_in("root")
    response = await root.send(
        "POST", "/auth/password", {"current_password": PASSWORD, "new_password": "x" * 20 + "q1!"}
    )
    assert response.status_code == 500
    await sign_in("root")  # the old password still works


async def test_a_sink_database_error_is_a_500_not_a_conflict(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin(BadRowSink(audit))
    root = await sign_in("root")
    response = await root.send("PATCH", "/models/notes/items/1", {"title": "changed"})
    assert response.status_code == 500
    assert (await _titles(db))[1] == "mine"


# --------------------------------------------------------------------------- auth events


async def test_sign_in_events_never_blame_the_targeted_account(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    await sign_in("editor", "wrong password", status=401)
    await sign_in("nobody", "hunter2-typed-as-a-name", status=401)
    editor = await sign_in("editor")
    assert (await editor.send("POST", "/auth/logout")).status_code == 204
    failed, unknown, login, logout = await _events(db)
    assert (failed.action, failed.actor_id, failed.actor_label) == (
        "login_failed",
        None,
        "[anonymous]",
    )
    assert (failed.subject_id, failed.subject_label, failed.model) == ("2", "editor", None)
    assert (unknown.subject_id, unknown.subject_label) == (None, "[unknown]")
    assert unknown.submitted_username is None  # not stored unless the sink opts in
    assert (login.action, login.actor_label, login.key) == ("login", "editor", "2")
    assert (logout.action, logout.actor_label) == ("logout", "editor")


async def test_unknown_usernames_are_stored_only_when_the_sink_opts_in(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin(DatabaseAuditSink(audit, record_unknown_usernames=True))
    await sign_in("nobody", "x", status=401)
    (event,) = await _events(db)
    assert event.submitted_username == "nobody"


async def test_auth_events_fail_open(
    make_admin: Factory, sign_in: SignIn, caplog: pytest.LogCaptureFixture
) -> None:
    make_admin(FailingSink())
    await sign_in("editor", "wrong password", status=401)
    editor = await sign_in("editor")
    assert (await editor.send("POST", "/auth/logout")).status_code == 204
    assert caplog.text.count("the event was not recorded") == 3


# --------------------------------------------------------------------------- audit admin


async def test_the_audit_admin_is_read_only(make_admin: Factory, sign_in: SignIn) -> None:
    make_admin()
    root = await sign_in("root")
    await root.send("PATCH", "/models/notes/items/1", {"title": "x"})
    meta = (await root.http.get(f"{API}/meta")).json()
    found = next(m for m in meta["models"] if m["identity"] == "faststudio_audit_event")
    assert found["permissions"] == {"view": True, "create": False, "edit": False, "delete": False}
    assert found["actions"] == []
    path = "/models/faststudio_audit_event/items"
    first = (await root.http.get(f"{API}{path}")).json()["items"][0]["pk"]
    refused = [
        await root.send("POST", path, {"action": "forged"}),
        await root.send("PATCH", f"{path}/{first}", {"action": "forged"}),
        await root.send("DELETE", f"{path}/{first}"),
    ]
    assert [r.status_code for r in refused] == [403, 403, 403]


async def _seen(client: Client) -> list[tuple[str | None, str | None, str]]:
    response = await client.http.get(
        f"{API}/models/faststudio_audit_event/items", params={"page_size": 100}
    )
    assert response.status_code == 200, response.text
    return sorted(
        (
            (row["data"]["model"], row["data"]["key"], row["data"]["action"])
            for row in response.json()["items"]
        ),
        key=repr,
    )


async def test_viewers_see_only_events_of_rows_they_may_see(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    sink = DatabaseAuditSink(audit)
    make_admin(sink)
    await sign_in("nobody", "x", status=401)  # login_failed: root only
    async with AsyncSession(db) as session, session.begin():
        for model, key in [
            ("notes", "1"),
            ("notes", "2"),  # owner "secret": hidden from scoped admins
            ("tags", "1"),
            ("codes", "abc"),
            ("codes", "ABC"),  # secret; must not match "abc"
            ("codes", "abc "),  # a trailing space must not match "abc" either
            ("tokens", str(uuid.UUID(int=1))),  # UUID keys of a scoped model: hidden
        ]:
            event = AuditEvent(
                occurred_at=datetime.now(UTC),
                source="http",
                actor_id="1",
                actor_label="root",
                client="test",
                action="update",
                model=model,
                key=key,
            )
            await sink.record(session, event)

    root = await sign_in("root")
    assert len(await _seen(root)) == 7 + 1 + 1  # seeded, login_failed, root's own login
    editor = await sign_in("editor")
    assert [(m, k) for m, k, _ in await _seen(editor)] == [
        ("codes", "abc"),
        ("notes", "1"),
        ("tags", "1"),
    ]
    auditor = await sign_in("auditor")
    assert [(m, k) for m, k, _ in await _seen(auditor)] == [("notes", "1")]
    tagger = await sign_in("tagger")
    assert [(m, k) for m, k, _ in await _seen(tagger)] == [("tags", "1")]
    plain = await sign_in("plain")  # no faststudio_audit_event.view
    response = await plain.http.get(f"{API}/models/faststudio_audit_event/items")
    assert response.status_code == 403
    hidden = (await root.http.get(f"{API}/models/faststudio_audit_event/items")).json()
    pk = next(r["pk"] for r in hidden["items"] if r["data"]["key"] == "2")
    assert (
        await editor.http.get(f"{API}/models/faststudio_audit_event/items/{pk}")
    ).status_code == 404


# --------------------------------------------------------------------------- configuration


def test_audit_log_must_be_a_sink(app: FastAPI, secret_key: str, tmp_path: Path) -> None:
    from faststudio import ConfigurationError  # noqa: PLC0415

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/x.db")
    bad_sinks: list[Any] = [object(), ListSink, "sink"]
    for bad in bad_sinks:
        with pytest.raises(ConfigurationError, match="audit_log"):
            Admin(
                app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key, audit_log=bad
            )


def test_audit_redact_names_admin_fields(app: FastAPI, secret_key: str, tmp_path: Path) -> None:
    from faststudio import ConfigurationError  # noqa: PLC0415

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/x.db")
    admin = Admin(app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
    for bad in (("internal",), ("nope",), "ssn"):

        class Bad(ModelAdmin, model=Note):
            identity = "bad"
            exclude = ("internal",)
            audit_redact = bad

        with pytest.raises(ConfigurationError, match="audit_redact"):
            admin.register(Bad)


# --------------------------------------------------------------------------- review fixes


async def test_changes_to_redacted_fields_are_recorded_without_values(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    root = await sign_in("root")
    assert (await root.send("PATCH", "/models/notes/items/1", {"ssn": "000-00"})).status_code == 200
    assert (await root.send("PATCH", "/models/notes/items/1", {"ssn": "000-00"})).status_code == 200
    changed, unchanged = await _data_events(db)
    assert changed.changes == {"ssn": ["[redacted]", "[redacted]"]}
    assert unchanged.changes == {}
    assert "000-00" not in str(changed.changes)


async def test_link_changes_of_actions_and_deletes_are_recorded(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    root = await sign_in("root")
    assert (await root.send("PATCH", "/models/notes/items/1", {"tags": [1]})).status_code == 200
    response = await root.send("POST", "/models/notes/actions/tag_it", {"pks": ["1"]})
    assert response.status_code == 200, response.text
    assert (await root.send("DELETE", "/models/notes/items/1")).status_code == 204
    _, tagged, deleted = await _data_events(db)
    assert tagged.changes == {"tags": {"added": [2], "removed": [1]}}
    assert deleted.changes["tags"] == {"added": [], "removed": [2]}


async def test_deletes_list_only_links_the_actor_may_see(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    root = await sign_in("root")
    assert (await root.send("PATCH", "/models/notes/items/3", {"tags": [1, 2]})).status_code == 200
    editor = await sign_in("editor")  # tag 2 is outside the editor's scope
    response = await editor.send("POST", "/models/notes/actions/delete_selected", {"pks": ["3"]})
    assert response.status_code == 200, response.text
    deleted = (await _data_events(db))[-1]
    assert deleted.changes["tags"] == {"added": [], "removed": [1]}


async def test_the_change_cap_applies_to_http_writes(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    make_admin()
    async with AsyncSession(db) as session, session.begin():
        note = await session.get(Note, 1)
        assert note is not None
        note.body = "o" * 40_000
    root = await sign_in("root")
    new = "n" * 40_000 + "!"  # old and new together exceed 64 KiB
    response = await root.send("PATCH", "/models/notes/items/1", {"body": new, "title": "t"})
    assert response.status_code == 200, response.text
    (event,) = await _data_events(db)
    assert event.changes == {"title": ["mine", "t"], "body": ["o" * 40_000, "[truncated]"]}


async def test_long_keys_are_never_cut_into_another_records_key(db: AsyncEngine) -> None:
    sink = DatabaseAuditSink(audit)
    async with AsyncSession(db) as session, session.begin():
        for key in ("A" * 255 + "Z", "A" * 255):
            await sink.record(
                session,
                AuditEvent(
                    occurred_at=datetime.now(UTC),
                    source="http",
                    actor_id="1",
                    actor_label="root",
                    client=None,
                    action="update",
                    model="codes",
                    key=key,
                ),
            )
    assert [e.key for e in await _events(db)] == [None, "A" * 255]


async def test_a_slow_sink_never_blocks_signing_in_or_out(
    make_admin: Factory,
    sign_in: SignIn,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(audit_module, "AUTH_EVENT_TIMEOUT", 0.05)
    make_admin(SlowSink(audit), revoking=True)
    root = await asyncio.wait_for(sign_in("root"), 2)
    response = await asyncio.wait_for(root.send("POST", "/auth/sign-out-everywhere"), 2)
    assert response.status_code == 204
    other = await asyncio.wait_for(sign_in("editor"), 2)
    assert (await asyncio.wait_for(other.send("POST", "/auth/logout"), 2)).status_code == 204
    assert "TimeoutError" in caplog.text


@pytest.mark.parametrize("sink_class", [CommittingSink, RollingBackSink])
async def test_a_sink_may_not_end_the_changes_transaction(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine, sink_class: type[DatabaseAuditSink]
) -> None:
    make_admin(sink_class(audit))
    root = await sign_in("root")
    response = await root.send("PATCH", "/models/notes/items/1", {"title": "changed"})
    assert response.status_code == 500
    assert (await _titles(db))[1] == "mine"


async def test_fields_with_more_links_than_max_items_are_marked_truncated(
    make_admin: Factory, sign_in: SignIn, db: AsyncEngine
) -> None:
    async with AsyncSession(db) as session, session.begin():
        session.add_all(Tag(id=i, name=f"t{i}") for i in range(4, 8))
        await session.flush()
        await session.execute(
            insert(note_tags), [{"note_id": 1, "tag_id": i} for i in (1, 4, 5, 6, 7)]
        )
    make_admin()
    root = await sign_in("root")
    response = await root.send("POST", "/models/notes/actions/tag_it", {"pks": ["1"]})
    assert response.status_code == 200, response.text
    assert (await root.send("DELETE", "/models/notes/items/1")).status_code == 204
    tagged, deleted = await _data_events(db)
    # A partial list (max_items + 1 keys) would name wrong keys: never recorded.
    assert tagged.changes == {"tags": "[truncated]"}
    assert deleted.changes["tags"] == "[truncated]"
