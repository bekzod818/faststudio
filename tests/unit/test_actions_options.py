"""`@action`, `ModelAdmin.actions` and `max_action_keys` are validated up front (ADR-0015)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Column, DateTime, ForeignKey, String, Table, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    MappedAsDataclass,
    mapped_column,
    relationship,
)
from starlette.requests import Request

from faststudio import Admin, ConfigurationError, ModelAdmin, ModelUserBackend, hash_password
from faststudio._i18n import CATALOGS, Label, Text
from faststudio.actions import action
from faststudio.api.actions import plain_message
from faststudio.config import resolve_settings
from faststudio.query._actions import touch_rows_statement
from faststudio.registry import resolve_model_admin
from tests.factories.auth_models import AuthUser, PermBackend
from tests.factories.models import AdminUser, Base, Engineer, Team


@action(label="Rename", permission="edit")
async def rename(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    del request, session, objects


def _now() -> datetime:
    return datetime.now(UTC)


def _admin_class(model: type[Any] = Team, **options: Any) -> type[ModelAdmin]:
    return type("Admin", (ModelAdmin,), {"list_display": ("id",), **options}, model=model)


# --------------------------------------------------------------------------- @action


def test_actions_must_be_async() -> None:
    def sync(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request, session, objects

    with pytest.raises(ConfigurationError, match="must be `async def`"):
        action(label="Sync", permission="edit")(sync)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"label": "", "permission": "edit"},
        {"label": "x" * 81, "permission": "edit"},
        {"label": "Ok", "permission": "Edit!"},
        {"label": "Ok", "permission": "edit", "placement": "everywhere"},
        {"label": "Ok", "permission": "edit", "destructive": "yes"},
        {"label": "Ok", "permission": "edit", "confirm": ""},
    ],
)
def test_action_arguments_are_checked(kwargs: dict[str, Any]) -> None:
    with pytest.raises(ConfigurationError):
        action(**kwargs)


def test_the_builtin_name_is_reserved() -> None:
    async def delete_selected(request: Request, session: AsyncSession, objects: Any) -> None:
        del request, session, objects

    with pytest.raises(ConfigurationError, match="delete_selected"):
        action(label="Mine", permission="edit")(delete_selected)


# --------------------------------------------------------------------------- ModelAdmin.actions


def test_actions_resolve_in_declaration_order() -> None:
    registered = resolve_model_admin(
        _admin_class(actions=("delete_selected", rename)), max_page_size=100
    )
    assert list(registered.actions) == ["delete_selected", "rename"]
    assert registered.actions["delete_selected"].function is None
    assert registered.actions["rename"].function is rename


@pytest.mark.parametrize(
    ("actions", "message"),
    [
        ("delete_selected", "list or tuple"),
        ((rename, rename), "listed twice"),
        ((print,), "must be decorated"),
        (("delete_everything",), "must be decorated"),
    ],
)
def test_bad_actions_are_refused(actions: object, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        resolve_model_admin(_admin_class(actions=actions), max_page_size=100)


def test_action_permissions_must_exist() -> None:
    @action(label="Publish", permission="publish")
    async def publish(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request, session, objects

    with pytest.raises(ConfigurationError, match="needs permission 'publish'"):
        resolve_model_admin(_admin_class(actions=(publish,)), max_page_size=100)
    allowed = _admin_class(actions=(publish,), extra_permissions={"publish": "Publish"})
    assert "publish" in resolve_model_admin(allowed, max_page_size=100).actions


def test_custom_actions_are_refused_on_account_models(secret_key: str) -> None:
    """Host code there would bypass the account guard (ADR-0009)."""
    engine = create_async_engine("sqlite+aiosqlite://")
    admin = Admin(
        FastAPI(), engine=engine, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key
    )
    with pytest.raises(ConfigurationError, match="custom actions"):
        admin.register(_admin_class(AdminUser, exclude=("password_hash",), actions=(rename,)))
    admin.register(
        _admin_class(AdminUser, exclude=("password_hash",), actions=("delete_selected",))
    )


def test_custom_actions_are_refused_on_permission_models(secret_key: str) -> None:
    """... and the escalation rules (ADR-0011)."""
    engine = create_async_engine("sqlite+aiosqlite://")
    admin = Admin(FastAPI(), engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
    with pytest.raises(ConfigurationError, match="custom actions"):
        admin.register(_admin_class(AuthUser, exclude=("password_hash",), actions=(rename,)))
    admin.register(_admin_class(Team, actions=(rename,)))  # ordinary models are fine


# --------------------------------------------------------------------------- settings


def _settings(secret_key: str, **options: Any) -> Any:
    values: dict[str, Any] = {
        "secret_key": secret_key,
        "title": "T",
        "base_url": "/admin",
        "session_max_age": 3600,
        "secure_cookies": True,
        "max_page_size": 100,
        "max_list_offset": 10_000,
        "show_powered_by": True,
    }
    values.update(options)
    return resolve_settings(**values)


def test_max_action_keys_defaults_and_bounds(secret_key: str) -> None:
    assert _settings(secret_key).max_action_keys == 100
    assert _settings(secret_key, max_page_size=20).max_action_keys == 20  # page size caps it
    assert _settings(secret_key, max_action_keys=7).max_action_keys == 7
    for bad in (0, 101, True, "10"):
        with pytest.raises(ConfigurationError, match="max_action_keys"):
            _settings(secret_key, max_action_keys=bad)


# --------------------------------------------------------------------------- helpers

RLO, LRI, ZWSP = chr(0x202E), chr(0x2066), chr(0x200B)  # bidi override, isolate, zero width


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        (None, None),
        ("Done.", "Done."),
        ("  a" + RLO + "b" + LRI + "c\nd\x00  ", "abcd"),
        (ZWSP + RLO, None),
        ("a\udc00b", "ab"),  # a lone surrogate cannot be encoded as UTF-8
        ("x" * 600, "x" * 500),
    ],
)
def test_messages_are_plain_text(raw: str | None, shown: str | None) -> None:
    assert plain_message(raw) == shown


def test_messages_are_translated_before_they_are_cleaned(monkeypatch: pytest.MonkeyPatch) -> None:
    russian = dict.fromkeys(("one", "few", "many", "other"), f"Udaleno{RLO}: {{count}}{ZWSP}")
    monkeypatch.setitem(CATALOGS["ru"], "action.delete_selected.result", russian)
    result = Text("action.delete_selected.result", count=2)
    assert plain_message(result, "ru") == "Udaleno: 2"
    assert plain_message(result, "en") == "Deleted: 2"
    label = Label("a" + RLO + "b", {"ru": "c" + ZWSP + "d"}, "a")
    assert plain_message(label, "ru") == "cd"
    assert plain_message(label, "en") == "ab"  # not configured: the default text


@pytest.mark.parametrize("bad", [RLO, "\x00", ZWSP, "\ud800"])
@pytest.mark.parametrize(
    ("options", "option"),
    [
        ({"label": "Ship{}"}, "label"),
        ({"label": {"en": "Ship", "ru": "Otpravit{}"}}, r"label\['ru'\]"),
        ({"label": "Ship", "confirm": {"en": "Sure{}?"}}, r"confirm\['en'\]"),
        ({"label": "Ship", "confirm": "Sure{}?"}, "confirm"),
    ],
)
def test_action_texts_refuse_hidden_characters(
    options: dict[str, Any], option: str, bad: str
) -> None:
    filled: dict[str, Any] = {
        key: value.format(bad)
        if isinstance(value, str)
        else {k: v.format(bad) for k, v in value.items()}
        for key, value in options.items()
    }
    message = f"action {option} must not contain control or invisible formatting characters"
    with pytest.raises(ConfigurationError, match=message):
        action(permission="edit", **filled)


def test_clean_mappings_are_accepted() -> None:
    action(label={"en": "Ship", "ru": "Otpravit"}, permission="edit", confirm={"ru": "Tochno?"})


def test_the_sqlite_touch_targets_the_base_table_through_the_scope() -> None:
    """Joined inheritance: UPDATE the base table, with the scope in a subquery."""

    class EngineerAdmin(ModelAdmin, model=Engineer):
        list_display = ("id", "language")

    registered = resolve_model_admin(EngineerAdmin, max_page_size=100)
    sql = str(touch_rows_statement(registered, [(1,), (2,)], Engineer.language == "python"))
    assert sql.startswith("UPDATE employees SET id=employees.id")
    assert "WHERE employees.id IN (SELECT" in sql
    assert "engineers.language" in sql.split("IN (SELECT", 1)[1]


# --------------------------------------------------------------------------- the guard


@pytest.fixture
async def accounts(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/accounts.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
    async with AsyncSession(engine) as session:
        hashed = hash_password("a long test passphrase")
        session.add_all(
            AdminUser(id=i, username=name, password_hash=hashed, is_active=True, is_admin=True)
            for i, name in [(1, "alice"), (2, "bob")]
        )
        await session.commit()
    yield engine
    await engine.dispose()


async def test_delete_selected_goes_through_the_account_guard(
    accounts: AsyncEngine, secret_key: str
) -> None:
    app = FastAPI()
    admin = Admin(
        app, engine=accounts, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key
    )
    admin.register(
        _admin_class(AdminUser, exclude=("password_hash",), actions=("delete_selected",))
    )
    origin = "https://testserver"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=origin) as http:
        await http.get("/admin/api/v1/auth/me")
        headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": origin}
        login = await http.post(
            "/admin/api/v1/auth/login",
            json={"username": "alice", "password": "a long test passphrase"},
            headers=headers,
        )
        assert login.status_code == 200, login.text
        headers["x-faststudio-csrf"] = http.cookies["faststudio_csrftoken"]
        response = await http.post(
            "/admin/api/v1/models/admin_users/actions/delete_selected",
            json={"pks": ["2", "1"]},  # includes alice's own account
            headers=headers,
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "self_lockout"
        async with AsyncSession(accounts) as session:
            assert await session.get(AdminUser, 2) is not None  # nothing was deleted
        # Deleting only bob passes the guard's post-write check (an admin remains).
        ok = await http.post(
            "/admin/api/v1/models/admin_users/actions/delete_selected",
            json={"pks": ["2"]},
            headers=headers,
        )
    assert ok.status_code == 200, ok.text
    async with AsyncSession(accounts) as session:
        assert await session.get(AdminUser, 2) is None


def test_locking_selects_are_ordered_and_lock_only_the_model() -> None:
    """PostgreSQL and MySQL: `ORDER BY pk ... FOR UPDATE OF <the model's table>`."""
    from sqlalchemy.dialects import mysql, postgresql  # noqa: PLC0415

    from faststudio.query._actions import selected_rows_statement  # noqa: PLC0415

    class TeamAdmin(ModelAdmin, model=Team):
        list_display = ("id",)

    registered = resolve_model_admin(TeamAdmin, max_page_size=100)
    statement = selected_rows_statement(registered, [(2,), (1,)], Team.name != "x", lock=True)
    pg = str(statement.compile(dialect=postgresql.dialect()))  # type: ignore[no-untyped-call]
    my = str(statement.compile(dialect=mysql.dialect()))
    assert "ORDER BY teams.id ASC FOR UPDATE OF teams" in pg
    assert "ORDER BY teams.id ASC FOR UPDATE" in my
    unlocked = str(selected_rows_statement(registered, [(1,)], Team.name != "x", lock=False))
    assert "FOR UPDATE" not in unlocked


async def test_the_sqlite_touch_never_changes_rows_out_of_scope(tmp_path: Path) -> None:
    """Triggers fire only for scoped keys, and `onupdate` columns keep their value."""

    class TouchBase(DeclarativeBase):
        pass

    class Note(TouchBase):
        __tablename__ = "touch_notes"

        id: Mapped[int] = mapped_column(primary_key=True)
        owner: Mapped[str] = mapped_column(String(20))
        changed: Mapped[datetime] = mapped_column(
            DateTime, default=datetime(2000, 1, 1), onupdate=_now
        )

    class NoteAdmin(ModelAdmin, model=Note):
        list_display = ("id",)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/touch.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(TouchBase.metadata.create_all)
            await conn.execute(text("CREATE TABLE touch_log (note_id INTEGER)"))
            await conn.execute(
                text(
                    "CREATE TRIGGER touch_trigger AFTER UPDATE ON touch_notes "
                    "BEGIN INSERT INTO touch_log VALUES (NEW.id); END"
                )
            )
            await conn.execute(
                text(
                    "INSERT INTO touch_notes VALUES "
                    "(1, 'me', '2000-01-01'), (2, 'them', '2000-01-01')"
                )
            )
        registered = resolve_model_admin(NoteAdmin, max_page_size=100)
        async with engine.begin() as conn:
            await conn.execute(touch_rows_statement(registered, [(1,), (2,)], Note.owner == "me"))
        async with engine.connect() as conn:
            logged = (await conn.execute(text("SELECT note_id FROM touch_log"))).scalars().all()
            changed = (await conn.execute(text("SELECT changed FROM touch_notes"))).scalars().all()
        assert logged == [1]  # the hidden row 2 was never touched
        assert set(changed) == {"2000-01-01"}  # onupdate set to itself: unchanged
    finally:
        await engine.dispose()


async def test_delete_selected_runs_the_escalation_rules(tmp_path: Path, secret_key: str) -> None:
    """A manager without every permission may not delete an account that holds them all."""
    from sqlalchemy import insert  # noqa: PLC0415

    from tests.factories.auth_models import AuthBase, AuthPermission, user_permissions  # noqa: PLC0415

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/escalation.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(AuthBase.metadata.create_all)
        hashed = hash_password("a long test passphrase")
        async with AsyncSession(engine) as session:
            session.add_all(
                [
                    AuthUser(id=1, username="root", password_hash=hashed, is_superuser=True),
                    AuthUser(id=2, username="manager", password_hash=hashed),
                    AuthPermission(id=1, codename="t_users.view"),
                    AuthPermission(id=2, codename="t_users.delete"),
                ]
            )
            await session.flush()
            await session.execute(
                insert(user_permissions),
                [{"user_id": 2, "permission_id": 1}, {"user_id": 2, "permission_id": 2}],
            )
            await session.commit()
        app = FastAPI()
        admin = Admin(app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
        admin.register(
            _admin_class(
                AuthUser,
                identity="t_users",
                exclude=("password_hash",),
                actions=("delete_selected",),
            )
        )
        origin = "https://testserver"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=origin) as http:
            await http.get("/admin/api/v1/auth/me")
            headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": origin}
            login = await http.post(
                "/admin/api/v1/auth/login",
                json={"username": "manager", "password": "a long test passphrase"},
                headers=headers,
            )
            assert login.status_code == 200, login.text
            headers["x-faststudio-csrf"] = http.cookies["faststudio_csrftoken"]
            response = await http.post(
                "/admin/api/v1/models/t_users/actions/delete_selected",
                json={"pks": ["1"]},
                headers=headers,
            )
        assert (response.status_code, response.json()["error"]["code"]) == (403, "forbidden")
        async with AsyncSession(engine) as session:
            assert await session.get(AuthUser, 1) is not None
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- affected-row tracking


class TrackBase(DeclarativeBase):
    pass


class Writer(TrackBase):
    __tablename__ = "track_writers"

    id: Mapped[int] = mapped_column(primary_key=True)
    posts: Mapped[list[Post]] = relationship(back_populates="writer")


post_tags = Table(
    "track_post_tags",
    TrackBase.metadata,
    Column("post_id", ForeignKey("track_posts.id"), primary_key=True),
    Column("tag_id", ForeignKey("track_tags.id"), primary_key=True),
)


class Tag(TrackBase):
    __tablename__ = "track_tags"

    id: Mapped[int] = mapped_column(primary_key=True)


class Post(TrackBase):
    __tablename__ = "track_posts"

    id: Mapped[int] = mapped_column(primary_key=True)
    writer_id: Mapped[int | None] = mapped_column(ForeignKey("track_writers.id"))
    writer: Mapped[Writer | None] = relationship(back_populates="posts")
    tags: Mapped[list[Tag]] = relationship(secondary=post_tags)


async def test_backref_collections_are_not_changes_to_the_other_row(tmp_path: Path) -> None:
    """`post.writer = w2` changes the post only; the writers' collections are backrefs."""
    from faststudio.api.actions import _tracking  # noqa: PLC0415

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/track.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(TrackBase.metadata.create_all)
        async with AsyncSession(engine) as session:
            session.add_all([Writer(id=1), Writer(id=2), Post(id=1, writer_id=1)])
            await session.commit()
            post = await session.get(Post, 1)
            second = await session.get(Writer, 2)
            assert post is not None
            assert second is not None
            await session.refresh(post, ["writer"])
            await session.refresh(second, ["posts"])
            seen: dict[Any, object] = {}
            with _tracking(session, seen, frozenset(), []):
                post.writer = second
                await session.flush()
            assert [type(obj).__name__ for obj in seen.values()] == ["Post"]
    finally:
        await engine.dispose()


class DataclassBase(MappedAsDataclass, DeclarativeBase):
    pass


class Memo(DataclassBase):
    """Dataclass models are unhashable (`eq=True` sets `__hash__ = None`)."""

    __tablename__ = "dc_memos"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(40))


@action(label="Shout", permission="edit")
async def shout(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    del request, session
    for memo in objects:
        memo.title = memo.title.upper()


async def test_actions_work_on_unhashable_models(accounts: AsyncEngine, secret_key: str) -> None:
    async with accounts.begin() as conn:
        await conn.run_sync(DataclassBase.metadata.create_all)
    async with AsyncSession(accounts) as session:
        session.add(Memo(id=1, title="hello"))
        await session.commit()
    app = FastAPI()
    admin = Admin(
        app, engine=accounts, auth_backend=ModelUserBackend(AdminUser), secret_key=secret_key
    )
    admin.register(_admin_class(Memo, identity="memos", actions=(shout,)))
    origin = "https://testserver"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=origin) as http:
        await http.get("/admin/api/v1/auth/me")
        headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": origin}
        login = await http.post(
            "/admin/api/v1/auth/login",
            json={"username": "alice", "password": "a long test passphrase"},
            headers=headers,
        )
        assert login.status_code == 200, login.text
        headers["x-faststudio-csrf"] = http.cookies["faststudio_csrftoken"]
        response = await http.post(
            "/admin/api/v1/models/memos/actions/shout", json={"pks": ["1"]}, headers=headers
        )
    assert response.status_code == 200, response.text
    async with AsyncSession(accounts) as session:
        memo = await session.get(Memo, 1)
        assert memo is not None
        assert memo.title == "HELLO"


async def test_link_changes_count_and_forbidden_links_are_reported(tmp_path: Path) -> None:
    """A many-to-many link writes association rows: the owner counts as changed."""
    from faststudio.api.actions import _tracking  # noqa: PLC0415

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/links.db")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(TrackBase.metadata.create_all)
        async with AsyncSession(engine) as session:
            session.add_all([Post(id=1), Tag(id=1)])
            await session.commit()
            post, tag = await session.get(Post, 1), await session.get(Tag, 1)
            assert post is not None
            assert tag is not None
            await session.refresh(post, ["tags"])
            seen: dict[Any, object] = {}
            refused: list[str] = []
            with _tracking(session, seen, frozenset({post_tags}), refused):
                post.tags.append(tag)
                await session.flush()
            assert [type(obj).__name__ for obj in seen.values()] == ["Post"]
            assert refused == ["tags"]  # post_tags plays a permission table here
    finally:
        await engine.dispose()


class _Guard:
    """A stub account guard: `guards` and `check_model` as configured."""

    def __init__(self, *, guards: bool = False, refuse: bool = False) -> None:
        self._guards, self._refuse = guards, refuse

    def guards(self, model: type[Any]) -> bool:
        del model
        return self._guards

    def check_model(self, model: type[Any]) -> None:
        if self._refuse:
            msg = f"{model.__name__} maps the account table"
            raise ConfigurationError(msg)


class _Rules:
    def __init__(self, side: str | None) -> None:
        self._side = side

    def side_of(self, model: type[Any]) -> str | None:
        del model
        return self._side


@pytest.mark.parametrize(
    ("guard", "rules", "protected", "expected"),
    [
        (None, None, set(), False),
        (_Guard(), None, set(), False),
        (_Guard(guards=True), None, set(), True),
        (_Guard(refuse=True), None, set(), True),  # another mapping of the account table
        (None, _Rules("user"), set(), True),
        (None, _Rules(None), {Team.__table__}, True),  # mapped onto a protected table
    ],
)
def test_protected_rows_are_recognized(
    guard: Any,
    rules: Any,
    protected: set[Any],
    expected: bool,
) -> None:
    from sqlalchemy import inspect as sa_inspect  # noqa: PLC0415

    from faststudio.api.actions import _protected_row  # noqa: PLC0415

    state = sa_inspect(Team(id=1, name="core"))
    assert _protected_row(state, guard, rules, protected) is expected
