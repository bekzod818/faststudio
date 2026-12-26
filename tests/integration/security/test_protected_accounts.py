"""Protected accounts over HTTP (ADR-0031 §2, #136; threat model T15).

Every route ADR-0031 §2 lists gets an allowed and a refused case, with both
sides of a many-to-many link to the account model registered (the account's
own field and another model's field pointing at it).
"""

from __future__ import annotations

import dataclasses
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, ClassVar, cast

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy import (
    Alias,
    Boolean,
    Column,
    Connection,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Table,
    Uuid,
    delete,
    event,
    insert,
    select,
    update,
)
from sqlalchemy.event.registry import _EventKey
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    load_only,
    mapped_column,
    registry,
    relationship,
)

from faststudio import Admin, FlagAccountGuard, ModelAdmin, ModelUserBackend, hash_password
from faststudio.actions import action
from faststudio.api import _action_links
from faststudio.api import actions as actions_module
from faststudio.auth.backend import AuthBackend, AuthenticatedUser

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long shared passphrase"
NEW = "a brand new passphrase 2"
HASH = hash_password(PASSWORD)
ROOT, KIOSK, STAFF, TEMP = 1, 2, 3, 4
ALPHA, BETA, GAMMA = 1, 2, 3


class PBase(DeclarativeBase):
    pass


squad_members = Table(
    "p_squad_members",
    PBase.metadata,
    Column("member_id", ForeignKey("p_members.id"), primary_key=True),
    Column("squad_id", ForeignKey("p_squads.id"), primary_key=True),
)


class Member(PBase):
    __tablename__ = "p_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    session_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    squads: Mapped[list[Squad]] = relationship(secondary=squad_members, back_populates="members")


class Squad(PBase):
    __tablename__ = "p_squads"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    members: Mapped[list[Member]] = relationship(secondary=squad_members, back_populates="squads")


class Operator(PBase):
    """An account model keyed by UUID (ids reach the guard in any spelling)."""

    __tablename__ = "p_operators"

    uid: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    session_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


OPERATORS = {"Kiosk": uuid.UUID(int=0xA2), "staff": uuid.UUID(int=0xB3)}


project_members = Table(
    "p_project_members",
    PBase.metadata,
    Column("project_id", ForeignKey("p_projects.id"), primary_key=True),
    Column("member_id", ForeignKey("p_members.id"), primary_key=True),
)


class Badge(PBase):
    """A composite-key model a custom guard may cover (it cannot be named by one id)."""

    __tablename__ = "p_badges"

    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    level: Mapped[int] = mapped_column(primary_key=True)


project_badges = Table(
    "p_project_badges",
    PBase.metadata,
    Column("project_id", ForeignKey("p_projects.id"), primary_key=True),
    Column("badge_code", String(20), primary_key=True),
    Column("badge_level", Integer, primary_key=True),
    ForeignKeyConstraint(["badge_code", "badge_level"], ["p_badges.code", "p_badges.level"]),
)


watchers = Table(
    "p_watchers",
    PBase.metadata,
    Column("project_id", ForeignKey("p_projects.id", ondelete="CASCADE"), primary_key=True),
    Column("member_id", ForeignKey("p_members.id"), primary_key=True),
)

#: The project watched by KIOSK, and the one watched by STAFF (their rows cascade).
WATCHED = {KIOSK: ALPHA, STAFF: GAMMA}

assignments = Table(
    "p_assignments",
    PBase.metadata,
    Column("id", Integer, primary_key=True),
    Column("project_id", ForeignKey("p_projects.id")),
    Column("member_id", ForeignKey("p_members.id")),
)


class Project(PBase):
    """A host model linked to the accounts without a backref."""

    __tablename__ = "p_projects"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    members: Mapped[list[Member]] = relationship(secondary=project_members)
    badges: Mapped[list[Badge]] = relationship(secondary=project_badges)
    #: Link rows the database removes with the project (`ON DELETE CASCADE`).
    watchers: Mapped[list[Member]] = relationship(secondary=watchers, viewonly=True)
    #: A link table with a surrogate key; also written through `Assignment`.
    assignees: Mapped[list[Member]] = relationship(secondary=assignments, viewonly=True)
    assignment_rows: Mapped[list[Assignment]] = relationship(
        back_populates="project", cascade="all, delete-orphan"
    )


class Assignment(PBase):
    """An association class with many-to-one relationships on both sides."""

    __table__ = assignments

    id: Mapped[int]
    project_id: Mapped[int]
    member_id: Mapped[int]
    member: Mapped[Member] = relationship()
    project: Mapped[Project] = relationship(back_populates="assignment_rows")


class ForeignMembership:
    """A class mapped onto `Project.members`' link table in another registry."""

    project_id: int
    member_id: int


registry().map_imperatively(ForeignMembership, project_members)


class ProjectMembership(PBase):
    """An association class mapped onto the `Project.members` link table."""

    __table__ = project_members

    project_id: Mapped[int]
    member_id: Mapped[int]


@action(label="Drop", permission="edit")
async def drop(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    """A custom action deleting the selected records (their link rows go with them)."""
    del request
    for obj in objects:
        await session.delete(obj)


def _membership_action(
    name: str, *, add: int | None = None, remove: int | None = None
) -> Callable[..., Awaitable[None]]:
    """A custom action writing `ProjectMembership` rows: add, delete or repoint one."""

    async def run(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request
        for obj in objects:
            if remove is None:
                session.add(ProjectMembership(project_id=obj.id, member_id=add))
                continue
            row = await session.get(ProjectMembership, (obj.id, remove))
            assert row is not None
            if add is None:
                await session.delete(row)
            else:
                row.member_id = add

    run.__name__ = run.__qualname__ = name
    return action(label=name, permission="edit")(run)


projects_table = cast("Table", Project.__table__)

#: The assignment row of (ALPHA, KIOSK), (ALPHA, STAFF) and (GAMMA, TEMP).
ASSIGNED = {KIOSK: 1, STAFF: 2, TEMP: 3}

LinkWrite = Callable[[AsyncSession, int], Awaitable[object]]


async def _assignment(session: AsyncSession, member: int) -> Assignment:
    row = await session.get(Assignment, ASSIGNED[member])
    assert row is not None
    return row


async def _expired_repoint(session: AsyncSession, member: int) -> None:
    """Repoint a row whose old value was never loaded (no attribute history)."""
    query = select(Assignment).options(load_only(Assignment.id))
    row = (await session.scalars(query.where(Assignment.id == ASSIGNED[member]))).one()
    row.member_id = TEMP


async def _rel_add(session: AsyncSession, member: int) -> None:
    project, account = await session.get(Project, BETA), await session.get(Member, member)
    session.add(Assignment(project=project, member=account))


async def _rel_repoint(session: AsyncSession, member: int) -> None:
    account = await session.get(Member, member)
    assert account is not None
    (await _assignment(session, TEMP)).member = account


async def _other_side_id(session: AsyncSession, member: int) -> None:
    (await _assignment(session, member)).project_id = BETA


async def _other_side_rel(session: AsyncSession, member: int) -> None:
    project = await session.get(Project, BETA)
    assert project is not None
    (await _assignment(session, member)).project = project


async def _orphan(session: AsyncSession, member: int) -> None:
    project = await session.get(Project, ALPHA)
    assert project is not None
    await session.refresh(project, ["assignment_rows"])
    project.assignment_rows.remove(await _assignment(session, member))


async def _nested(session: AsyncSession, member: int) -> None:
    """Link inside savepoints: releasing one is refused as a commit (as on 1.0)."""
    async with session.begin_nested():
        project = await session.get(Project, BETA)
        assert project is not None
    async with session.begin_nested():
        session.add(ProjectMembership(project_id=BETA, member_id=member))


async def _foreign_registry(session: AsyncSession, member: int) -> None:
    row = ForeignMembership()
    row.project_id, row.member_id = BETA, member
    session.add(row)


def _bulk_update(sync: object) -> LinkWrite:
    async def run(session: AsyncSession, member: int) -> object:
        statement = (
            update(Assignment)
            .where(Assignment.id == ASSIGNED[member])
            .values(member_id=TEMP)
            .execution_options(synchronize_session=sync)
        )
        return await session.execute(statement)

    return run


def _legacy(method: str, mapper: type[Any], rows: Callable[[int], list[Any]]) -> LinkWrite:
    async def run(session: AsyncSession, member: int) -> object:
        return await session.run_sync(lambda sync: getattr(sync, method)(mapper, rows(member)))

    return run


#: Writes to link tables a custom action can make; each runs for KIOSK and STAFF.
LINK_WRITES: dict[str, LinkWrite] = {
    "expired_repoint": _expired_repoint,
    "rel_add": _rel_add,
    "rel_repoint": _rel_repoint,
    "other_side_id": _other_side_id,
    "other_side_rel": _other_side_rel,
    "orphan": _orphan,
    "foreign_registry": _foreign_registry,
    "cascade_core": lambda session, member: session.execute(
        delete(projects_table).where(projects_table.c.id == WATCHED[member])
    ),
    "cascade_bulk": lambda session, member: session.execute(
        delete(Project).where(Project.id == WATCHED[member])
    ),
    "bulk_insert": lambda session, member: session.execute(
        insert(ProjectMembership), [{"project_id": BETA, "member_id": member}]
    ),
    "bulk_delete": lambda session, member: session.execute(
        delete(ProjectMembership).where(
            ProjectMembership.project_id == ALPHA, ProjectMembership.member_id == member
        )
    ),
    "bulk_update_auto": _bulk_update("auto"),
    "bulk_update_fetch": _bulk_update("fetch"),
    "bulk_update_none": _bulk_update(False),
    "legacy_save": lambda session, member: session.run_sync(
        lambda sync: sync.bulk_save_objects([ProjectMembership(project_id=BETA, member_id=member)])
    ),
    "legacy_insert": _legacy(
        "bulk_insert_mappings",
        ProjectMembership,
        lambda member: [{"project_id": BETA, "member_id": member}],
    ),
    "legacy_update": _legacy(
        "bulk_update_mappings",
        Assignment,
        lambda member: [{"id": ASSIGNED[member], "member_id": TEMP}],
    ),
    "core_insert": lambda session, member: session.execute(
        insert(project_members).values(project_id=BETA, member_id=member)
    ),
    "core_insert_many": lambda session, member: session.execute(
        insert(project_members), [{"project_id": BETA, "member_id": member}]
    ),
    "core_delete": lambda session, member: session.execute(
        delete(project_members).where(
            project_members.c.project_id == ALPHA, project_members.c.member_id == member
        )
    ),
    "core_update": lambda session, member: session.execute(
        update(project_members)
        .where(project_members.c.project_id == ALPHA, project_members.c.member_id == member)
        .values(project_id=BETA)
    ),
}


_member_rows = cast("Alias", project_members.alias("m"))
_project_rows = cast("Alias", projects_table.alias("p"))

#: Writes the statement watch cannot analyse (ADR-0031 §2): refused whoever they touch.
OPAQUE_WRITES: dict[str, LinkWrite] = {
    "alias_delete": lambda session, member: session.execute(
        delete(_member_rows).where(_member_rows.c.member_id == member)
    ),
    "alias_update": lambda session, member: session.execute(
        update(_member_rows)
        .where(_member_rows.c.project_id == ALPHA, _member_rows.c.member_id == member)
        .values(project_id=99)
    ),
    "alias_cascade": lambda session, member: session.execute(
        delete(_project_rows).where(_project_rows.c.id == WATCHED[member])
    ),
    "replace_owner": lambda session, member: session.execute(
        insert(projects_table).prefix_with("OR REPLACE").values(id=WATCHED[member], name="new")
    ),
}


def _link_write(name: str, write: LinkWrite, member: int) -> Callable[..., Awaitable[None]]:
    async def run(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request, objects
        await write(session, member)

    run.__name__ = run.__qualname__ = name
    return action(label=name, permission="edit")(run)


def _link_writes() -> tuple[Callable[..., Awaitable[None]], ...]:
    return tuple(
        _link_write(f"{name}_{who}", write, member)
        for name, write in LINK_WRITES.items()
        for who, member in (("kiosk", KIOSK), ("staff", STAFF))
    )


class SquadMembership(PBase):
    """An association class mapped onto the squad link table (both sides are relationships)."""

    __table__ = squad_members

    member_id: Mapped[int]
    squad_id: Mapped[int]


class BadgeAward(PBase):
    """An association class whose account side has a composite key."""

    __table__ = project_badges

    project_id: Mapped[int]
    badge_code: Mapped[str]
    badge_level: Mapped[int]


def _squad_join(name: str, member: int) -> Callable[..., Awaitable[None]]:
    async def run(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request
        session.add_all(SquadMembership(member_id=member, squad_id=obj.id) for obj in objects)

    run.__name__ = run.__qualname__ = name
    return action(label=name, permission="edit")(run)


@action(label="Award", permission="edit")
async def award_row(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    """A custom action writing an association row of a composite-key model."""
    del request
    session.add_all(
        BadgeAward(project_id=obj.id, badge_code="gold", badge_level=1) for obj in objects
    )


@action(label="Recruit", permission="edit")
async def recruit(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    """A custom action linking an account it creates."""
    del request
    for obj in objects:
        await session.refresh(obj, ["members"])
        obj.members.append(Member(id=99, username="recruit"))


@action(label="Badge", permission="edit")
async def award_badge(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
    """A custom action linking a composite-key row."""
    del request
    badge = await session.get(Badge, ("gold", 1))
    for obj in objects:
        await session.refresh(obj, ["badges"])
        obj.badges.append(badge)


def _link_action(name: str, member: int, *, add: bool) -> Callable[..., Awaitable[None]]:
    """A custom action adding `member` to (or removing it from) each record's `members`."""

    async def run(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request
        account = await session.get(Member, member)
        for obj in objects:
            await session.refresh(obj, ["members"])
            if add:
                obj.members.append(account)
            else:
                obj.members.remove(account)

    run.__name__ = run.__qualname__ = name
    return action(label=name, permission="edit")(run)


def _link_actions() -> tuple[Callable[..., Awaitable[None]], ...]:
    return (
        _link_action("enlist_kiosk", KIOSK, add=True),
        _link_action("discharge_kiosk", KIOSK, add=False),
        _link_action("enlist_staff", STAFF, add=True),
        _link_action("discharge_staff", STAFF, add=False),
    )


def _leave_squads(name: str, member: int) -> Callable[..., Awaitable[None]]:
    """A custom action that changes an account's own links (the account's side)."""

    async def run(request: Request, session: AsyncSession, objects: Sequence[Any]) -> None:
        del request, objects
        account = await session.get(Member, member)
        await session.refresh(account, ["squads"])
        assert account is not None
        account.squads.clear()

    run.__name__ = run.__qualname__ = name
    return action(label=name, permission="edit")(run)


class ProjectAdmin(ModelAdmin, model=Project):
    identity = "projects"
    list_display = ("id", "name")
    actions: ClassVar = (
        *_link_actions(),
        _leave_squads("kiosk_leaves_squads", KIOSK),
        _leave_squads("staff_leaves_squads", STAFF),
        drop,
        _membership_action("join_kiosk", add=KIOSK),
        _membership_action("join_staff", add=STAFF),
        _membership_action("quit_kiosk", remove=KIOSK),
        _membership_action("quit_staff", remove=STAFF),
        _membership_action("staff_to_kiosk", remove=STAFF, add=KIOSK),
        _membership_action("kiosk_to_temp", remove=KIOSK, add=TEMP),
        _membership_action("staff_to_temp", remove=STAFF, add=TEMP),
        award_badge,
        award_row,
        recruit,
        *_link_writes(),
        _link_write("nested_kiosk", _nested, KIOSK),
        *(_link_write(name, write, STAFF) for name, write in OPAQUE_WRITES.items()),
    )


class MemberAdmin(ModelAdmin, model=Member):
    identity = "members"
    list_display = ("id", "username", "is_active", "is_admin")
    exclude = ("password_hash", "session_token")
    many_to_many: ClassVar[tuple[str, ...]] = ("squads",)
    actions: ClassVar = ("delete_selected",)


class PlainMemberAdmin(MemberAdmin, model=Member):
    many_to_many: ClassVar[tuple[str, ...]] = ()


class SquadAdmin(ModelAdmin, model=Squad):
    identity = "squads"
    list_display = ("id", "name")
    many_to_many: ClassVar[tuple[str, ...]] = ("members",)
    actions: ClassVar = (
        "delete_selected",
        *_link_actions(),
        drop,
        _squad_join("squad_join_kiosk", KIOSK),
        _squad_join("squad_join_staff", STAFF),
    )


class PlainSquadAdmin(SquadAdmin, model=Squad):
    many_to_many: ClassVar[tuple[str, ...]] = ()


#: Which side of the squad link is registered: both, the account's own field, the other's.
SIDES: dict[str, tuple[type[ModelAdmin], type[ModelAdmin]]] = {
    "both": (MemberAdmin, SquadAdmin),
    "owner": (MemberAdmin, PlainSquadAdmin),
    "target": (PlainMemberAdmin, SquadAdmin),
}


def _backend(**options: Any) -> ModelUserBackend:
    settings: dict[str, Any] = {
        "protected_usernames": ("KIOSK", "spare"),
        "password_endpoints": True,
        "session_token_field": "session_token",
    }
    settings.update(options)
    return ModelUserBackend(Member, **settings)


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/protected.db")
    async with engine.begin() as conn:
        await conn.run_sync(PBase.metadata.create_all)
    async with AsyncSession(engine) as session:
        members = {
            pk: Member(id=pk, username=name, password_hash=HASH, session_token="t" * 43)
            for pk, name in [(ROOT, "root"), (KIOSK, "Kiosk"), (STAFF, "staff"), (TEMP, "temp")]
        }
        session.add_all(members.values())
        session.add_all(
            Operator(uid=uid, username=name, password_hash=HASH, session_token="t" * 43)
            for name, uid in OPERATORS.items()
        )
        session.add_all(
            [
                Squad(id=ALPHA, name="alpha", members=[members[KIOSK]]),
                Squad(id=BETA, name="beta", members=[members[STAFF]]),
                Squad(id=GAMMA, name="gamma"),
                Project(id=ALPHA, name="alpha", members=[members[KIOSK], members[STAFF]]),
                Project(id=BETA, name="beta"),
                Project(id=GAMMA, name="gamma", members=[members[STAFF]]),
                Badge(code="gold", level=1),
            ]
        )
        await session.flush()
        session.add_all(
            Assignment(id=ASSIGNED[member], project_id=project, member_id=member)
            for member, project in ((KIOSK, ALPHA), (STAFF, ALPHA), (TEMP, GAMMA))
        )
        await session.execute(
            insert(watchers),
            [{"project_id": project, "member_id": member} for member, project in WATCHED.items()],
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
def sides() -> str:
    return "both"


@pytest.fixture
def backend() -> AuthBackend:
    return _backend()


@pytest.fixture
def admin(
    app: FastAPI, db: AsyncEngine, secret_key: str, backend: AuthBackend, sides: str
) -> Admin:
    instance = Admin(app, engine=db, auth_backend=backend, secret_key=secret_key)
    for model_admin in (*SIDES[sides], ProjectAdmin):
        instance.register(model_admin)
    return instance


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.http.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def get(self, path: str) -> httpx.Response:
        return await self.http.get(f"{API}{path}")

    async def send(self, method: str, path: str, body: object = None) -> httpx.Response:
        return await self.http.request(method, f"{API}{path}", json=body, headers=self.headers())

    async def me(self) -> int:
        return (await self.get("/auth/me")).status_code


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


async def _state(db: AsyncEngine) -> tuple[object, ...]:
    """Everything a refused request must leave unchanged."""
    async with AsyncSession(db) as session:
        members = (await session.execute(select(Member.__table__))).all()
        squads = (await session.execute(select(Squad.__table__))).all()
        links = (await session.execute(select(squad_members))).all()
    return (sorted(map(tuple, members)), sorted(map(tuple, squads)), sorted(map(tuple, links)))


def _code(response: httpx.Response) -> str:
    value: str = response.json()["error"]["code"]
    return value


def _refused(response: httpx.Response) -> None:
    assert response.status_code == 409, response.text
    assert _code(response) == "protected_account"


# --------------------------------------------------------------------------- reads


async def test_list_rows_flag_protected_accounts(sign_in: SignIn) -> None:
    root = await sign_in("root")
    items = (await root.get("/models/members/items")).json()["items"]
    assert {row["pk"]: row["account_protected"] for row in items} == {
        "1": False,
        "2": True,
        "3": False,
        "4": False,
    }


async def test_item_rows_flag_protected_accounts(sign_in: SignIn) -> None:
    root = await sign_in("root")
    assert (await root.get(f"/models/members/items/{KIOSK}")).json()["account_protected"] is True
    assert (await root.get(f"/models/members/items/{STAFF}")).json()["account_protected"] is False


async def test_rows_of_models_the_guard_does_not_cover_are_never_flagged(sign_in: SignIn) -> None:
    root = await sign_in("root")
    items = (await root.get("/models/squads/items")).json()["items"]
    assert [row["account_protected"] for row in items] == [False, False, False]
    alpha = (await root.get(f"/models/squads/items/{ALPHA}")).json()
    assert alpha["account_protected"] is False


async def test_meta_capabilities_are_off_for_a_protected_signed_in_account(
    sign_in: SignIn,
) -> None:
    kiosk = await sign_in("Kiosk")
    capabilities = (await kiosk.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": False, "sign_out_everywhere": False}
    staff = await sign_in("staff")
    capabilities = (await staff.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": True, "sign_out_everywhere": True}


async def test_a_protected_account_signs_in_and_out(sign_in: SignIn) -> None:
    kiosk = await sign_in("Kiosk")
    assert await kiosk.me() == 200
    assert (await kiosk.send("POST", "/auth/logout")).status_code == 204
    assert await kiosk.me() == 401


# --------------------------------------------------------------------------- its own row

ROW_CHANGES = [
    {"username": "renamed"},  # renaming it out of the list is itself refused
    {"is_active": False},
    {"is_admin": False},
    {"squads": [ALPHA, BETA]},
    {"squads": []},
]


@pytest.mark.parametrize("body", ROW_CHANGES)
async def test_updating_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine, body: dict[str, object]
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("PATCH", f"/models/members/items/{KIOSK}", body))
    assert await _state(db) == before


@pytest.mark.parametrize("body", ROW_CHANGES)
async def test_updating_another_account_is_allowed(
    sign_in: SignIn, body: dict[str, object]
) -> None:
    root = await sign_in("root")
    response = await root.send("PATCH", f"/models/members/items/{STAFF}", body)
    assert response.status_code == 200, response.text
    assert response.json()["account_protected"] is False


async def test_a_protected_account_may_still_edit_others(sign_in: SignIn) -> None:
    kiosk = await sign_in("Kiosk")
    response = await kiosk.send("PATCH", f"/models/members/items/{STAFF}", {"is_admin": False})
    assert response.status_code == 200, response.text


async def test_an_account_named_in_the_list_is_protected_once_it_exists(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    renamed = await root.send("PATCH", f"/models/members/items/{TEMP}", {"username": "Spare"})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["account_protected"] is True
    before = await _state(db)
    _refused(await root.send("PATCH", f"/models/members/items/{TEMP}", {"username": "temp"}))
    assert await _state(db) == before


async def test_creating_an_account_with_a_protected_name_is_allowed(sign_in: SignIn) -> None:
    root = await sign_in("root")
    body = {"username": "SPARE", "is_active": True, "is_admin": False}
    created = await root.send("POST", "/models/members/items", body)
    assert created.status_code == 201, created.text
    assert created.json()["account_protected"] is True
    pk = created.json()["pk"]
    _refused(await root.send("PATCH", f"/models/members/items/{pk}", {"is_admin": True}))


async def test_deleting_a_protected_account_is_refused(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("DELETE", f"/models/members/items/{KIOSK}"))
    assert await _state(db) == before
    assert (await root.send("DELETE", f"/models/members/items/{TEMP}")).status_code == 204


async def test_delete_selected_refuses_the_whole_request(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    before = await _state(db)
    body = {"pks": [str(TEMP), str(STAFF), str(KIOSK)]}
    _refused(await root.send("POST", "/models/members/actions/delete_selected", body))
    assert await _state(db) == before  # not even the unprotected rows
    body = {"pks": [str(TEMP), str(STAFF)]}
    response = await root.send("POST", "/models/members/actions/delete_selected", body)
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 2


# --------------------------------------------------------------------------- other models' links


@pytest.mark.parametrize(
    ("squad", "members"),
    [(BETA, [STAFF, KIOSK]), (ALPHA, []), (GAMMA, [KIOSK])],
    ids=["add-to-a-squad", "remove-from-a-squad", "add-to-an-empty-squad"],
)
async def test_changing_links_to_a_protected_account_from_another_model_is_refused(
    sign_in: SignIn, db: AsyncEngine, squad: int, members: list[int]
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("PATCH", f"/models/squads/items/{squad}", {"members": members}))
    assert await _state(db) == before


@pytest.mark.parametrize(
    ("squad", "body"),
    [
        (ALPHA, {"name": "alpha 2"}),  # linked to it, links untouched
        (ALPHA, {"members": [KIOSK]}),  # the same links sent back
        (ALPHA, {"members": [KIOSK, STAFF]}),  # only another account added
        (BETA, {"members": []}),
        (GAMMA, {"members": [STAFF, TEMP]}),
    ],
)
async def test_other_link_changes_from_another_model_are_allowed(
    sign_in: SignIn, squad: int, body: dict[str, object]
) -> None:
    root = await sign_in("root")
    response = await root.send("PATCH", f"/models/squads/items/{squad}", body)
    assert response.status_code == 200, response.text


async def test_creating_a_record_linked_to_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    body = {"name": "delta", "members": [STAFF, KIOSK]}
    _refused(await root.send("POST", "/models/squads/items", body))
    assert await _state(db) == before
    body = {"name": "delta", "members": [STAFF]}
    assert (await root.send("POST", "/models/squads/items", body)).status_code == 201


@pytest.mark.parametrize("sides", ["both", "owner", "target"])
async def test_deleting_a_record_linked_to_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine, sides: str
) -> None:
    del sides  # the fixture registers that side of the link
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("DELETE", f"/models/squads/items/{ALPHA}"))
    assert await _state(db) == before
    assert (await root.send("DELETE", f"/models/squads/items/{BETA}")).status_code == 204
    assert (await root.send("DELETE", f"/models/squads/items/{GAMMA}")).status_code == 204


@pytest.mark.parametrize("sides", ["both", "owner", "target"])
async def test_delete_selected_of_linked_records_refuses_the_whole_request(
    sign_in: SignIn, db: AsyncEngine, sides: str
) -> None:
    del sides
    root = await sign_in("root")
    before = await _state(db)
    body = {"pks": [str(GAMMA), str(BETA), str(ALPHA)]}
    _refused(await root.send("POST", "/models/squads/actions/delete_selected", body))
    assert await _state(db) == before
    body = {"pks": [str(GAMMA), str(BETA)]}
    response = await root.send("POST", "/models/squads/actions/delete_selected", body)
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("sides", ["target"])
async def test_deleting_an_unlinked_account_with_only_the_other_side_registered(
    sign_in: SignIn, sides: str
) -> None:
    del sides
    root = await sign_in("root")
    assert (await root.send("DELETE", f"/models/members/items/{TEMP}")).status_code == 204
    _refused(await root.send("DELETE", f"/models/members/items/{KIOSK}"))


# --------------------------------------------------------------------------- passwords, sessions


async def test_setting_the_password_of_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    body = {"new_password": NEW}
    _refused(await root.send("POST", f"/models/members/items/{KIOSK}/password", body))
    assert await _state(db) == before
    response = await root.send("POST", f"/models/members/items/{STAFF}/password", body)
    assert response.status_code == 204, response.text


async def test_set_password_checks_run_before_the_protection(sign_in: SignIn) -> None:
    kiosk = await sign_in("Kiosk")
    body = {"new_password": NEW}
    missing = await kiosk.send("POST", "/models/members/items/99/password", body)
    assert missing.status_code == 404
    own = await kiosk.send("POST", f"/models/members/items/{KIOSK}/password", body)
    assert own.status_code == 403  # use POST /auth/password: checked first
    assert _code(own) == "forbidden"


async def test_changing_its_own_password_is_refused(sign_in: SignIn, db: AsyncEngine) -> None:
    kiosk = await sign_in("Kiosk")
    before = await _state(db)
    body = {"current_password": PASSWORD, "new_password": NEW}
    _refused(await kiosk.send("POST", "/auth/password", body))
    assert await _state(db) == before
    assert await kiosk.me() == 200
    staff = await sign_in("staff")
    assert (await staff.send("POST", "/auth/password", body)).status_code == 204


async def test_signing_out_everywhere_is_refused(sign_in: SignIn, db: AsyncEngine) -> None:
    kiosk = await sign_in("Kiosk")
    other = await sign_in("Kiosk")
    before = await _state(db)
    _refused(await kiosk.send("POST", "/auth/sign-out-everywhere"))
    assert await _state(db) == before
    assert await kiosk.me() == 200
    assert await other.me() == 200
    staff = await sign_in("staff")
    assert (await staff.send("POST", "/auth/sign-out-everywhere")).status_code == 204
    assert await staff.me() == 401


@pytest.mark.parametrize("backend", [_backend(password_endpoints=False, session_token_field=None)])
async def test_routes_that_are_off_answer_404_before_the_protection(sign_in: SignIn) -> None:
    kiosk = await sign_in("Kiosk")
    body = {"current_password": PASSWORD, "new_password": NEW}
    assert (await kiosk.send("POST", "/auth/password", body)).status_code == 404
    assert (await kiosk.send("POST", "/auth/sign-out-everywhere")).status_code == 404
    capabilities = (await kiosk.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": False, "sign_out_everywhere": False}


class _UpperCaseIds:
    """`ModelUserBackend(Operator)` whose session ids are upper-case UUIDs (still valid keys)."""

    def __init__(self) -> None:
        self._inner = ModelUserBackend(
            Operator,
            protected_usernames=("kiosk",),
            password_endpoints=True,
            session_token_field="session_token",
        )
        self.faststudio_capabilities = self._inner.faststudio_capabilities

    @staticmethod
    def _upper(user: AuthenticatedUser | None) -> AuthenticatedUser | None:
        return None if user is None else dataclasses.replace(user, id=user.id.upper())

    async def authenticate(self, request: Any, username: str, password: str) -> Any:
        return self._upper(await self._inner.authenticate(request, username, password))

    async def get_user(self, request: Any, user_id: str) -> Any:
        return self._upper(await self._inner.get_user(request, user_id))


async def _operators(db: AsyncEngine) -> list[tuple[object, ...]]:
    async with AsyncSession(db) as session:
        return [tuple(row) for row in (await session.execute(select(Operator.__table__))).all()]


@pytest.mark.parametrize("backend", [_UpperCaseIds()])
async def test_an_account_id_in_another_spelling_is_still_protected(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    kiosk = await sign_in("Kiosk")
    before = await _operators(db)
    body = {"current_password": PASSWORD, "new_password": NEW}
    _refused(await kiosk.send("POST", "/auth/password", body))
    _refused(await kiosk.send("POST", "/auth/sign-out-everywhere"))
    assert await _operators(db) == before
    assert await kiosk.me() == 200
    capabilities = (await kiosk.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": False, "sign_out_everywhere": False}
    staff = await sign_in("staff")
    assert (await staff.send("POST", "/auth/password", body)).status_code == 204
    assert (await staff.send("POST", "/auth/sign-out-everywhere")).status_code == 204


# --------------------------------------------------------------------------- custom actions


Links = tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]


async def _links(db: AsyncEngine) -> Links:
    """The squad and project link rows, sorted."""
    async with AsyncSession(db) as session:
        squads = (await session.execute(select(squad_members))).all()
        projects = (await session.execute(select(project_members))).all()
    return sorted(map(tuple, squads)), sorted(map(tuple, projects))


#: (model, record) where `enlist_*` adds the account and `discharge_*` removes it.
LINKED = {"projects": (BETA, ALPHA), "squads": (GAMMA, ALPHA)}


@pytest.mark.parametrize("identity", ["projects", "squads"])  # without and with a backref
@pytest.mark.parametrize("verb", ["enlist", "discharge"])
async def test_a_custom_action_changing_a_link_to_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine, identity: str, verb: str
) -> None:
    root = await sign_in("root")
    record = LINKED[identity][verb == "discharge"]
    before = await _state(db), await _links(db)
    path = f"/models/{identity}/actions/{verb}_kiosk"
    _refused(await root.send("POST", path, {"pks": [str(record)]}))
    assert (await _state(db), await _links(db)) == before


@pytest.mark.parametrize("verb", ["enlist", "discharge"])
async def test_a_custom_action_changing_a_link_to_another_account_is_allowed(
    sign_in: SignIn, db: AsyncEngine, verb: str
) -> None:
    root = await sign_in("root")
    record = LINKED["projects"][verb == "discharge"]
    response = await root.send(
        "POST", f"/models/projects/actions/{verb}_staff", {"pks": [str(record)]}
    )
    assert response.status_code == 200, response.text
    linked = (record, STAFF) in (await _links(db))[1]
    assert linked is (verb == "enlist")


@pytest.mark.parametrize("backend", [_backend(protected_usernames=())])
@pytest.mark.parametrize("verb", ["enlist", "discharge"])
async def test_custom_actions_are_not_checked_without_protection(
    sign_in: SignIn, db: AsyncEngine, verb: str
) -> None:
    root = await sign_in("root")
    record = LINKED["projects"][verb == "discharge"]
    response = await root.send(
        "POST", f"/models/projects/actions/{verb}_kiosk", {"pks": [str(record)]}
    )
    assert response.status_code == 200, response.text
    assert ((record, KIOSK) in (await _links(db))[1]) is (verb == "enlist")


async def test_a_custom_action_changing_a_protected_accounts_own_links_is_refused(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _state(db), await _links(db)
    path = "/models/projects/actions/{}_leaves_squads"
    _refused(await root.send("POST", path.format("kiosk"), {"pks": [str(ALPHA)]}))
    assert (await _state(db), await _links(db)) == before
    # Other accounts' rows still change only through the account guard (500, a host bug).
    response = await root.send("POST", path.format("staff"), {"pks": [str(ALPHA)]})
    assert response.status_code == 500, response.text
    assert (await _state(db), await _links(db)) == before


# --------------------------------------------------------------------------- custom guards


class _Wrapped:
    """`ModelUserBackend(Member)` with its account guard replaced."""

    def __init__(self, guard: object, **options: Any) -> None:
        self._inner = _backend(**options)
        self.faststudio_capabilities = dataclasses.replace(
            self._inner.faststudio_capabilities,
            account_guard=guard,  # type: ignore[arg-type]
        )

    async def authenticate(self, request: Any, username: str, password: str) -> Any:
        return await self._inner.authenticate(request, username, password)

    async def get_user(self, request: Any, user_id: str) -> Any:
        return await self._inner.get_user(request, user_id)


class RuleGuard(FlagAccountGuard):
    """A host guard with its own rule: every id in `protected` (no predicate)."""

    def __init__(self, protected: Collection[str], result: object = None) -> None:
        super().__init__(Member, "id", ("is_active", "is_admin"), admin_flag="is_admin")
        self.ids = set(protected)
        self.result = result
        self.calls: list[set[str]] = []

    async def protected_accounts(
        self, session: AsyncSession, account_ids: Collection[str]
    ) -> Collection[str]:
        del session
        self.calls.append(set(account_ids))
        if self.result is not None:
            if isinstance(self.result, BaseException):
                raise self.result
            return self.result  # type: ignore[return-value]
        return [account for account in account_ids if account in self.ids]


def _guarded(guard: object) -> _Wrapped:
    return _Wrapped(guard, protected_usernames=())


@pytest.mark.parametrize("backend", [_guarded(RuleGuard({str(STAFF)}))])
async def test_a_custom_guard_rule_protects_the_ids_it_returns(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _state(db)
    _refused(await root.send("PATCH", f"/models/members/items/{STAFF}", {"is_admin": False}))
    _refused(await root.send("PATCH", f"/models/squads/items/{BETA}", {"members": []}))
    assert await _state(db) == before
    # The usernames list is not consulted: the custom rule decides.
    response = await root.send("PATCH", f"/models/members/items/{KIOSK}", {"is_admin": False})
    assert response.status_code == 200, response.text
    staff = await sign_in("staff")
    capabilities = (await staff.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": False, "sign_out_everywhere": False}


@pytest.mark.parametrize("backend", [_guarded(RuleGuard((), result=["999", "1000"]))])
async def test_only_requested_ids_count_as_protected(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await root.send("PATCH", f"/models/members/items/{STAFF}", {"is_admin": False})
    assert response.status_code == 200, response.text


class _MinimalGuard:
    """An AccountGuard without `protected_accounts`: no account is protected."""

    def __init__(self) -> None:
        self._flags = FlagAccountGuard(Member, "id", ("is_active", "is_admin"))

    def guards(self, model: type[Any]) -> bool:
        return self._flags.guards(model)

    def check_model(self, model: type[Any]) -> None:
        self._flags.check_model(model)

    def protected_fields(self, model: type[Any]) -> tuple[str, ...]:
        return self._flags.protected_fields(model)

    def admin_flag(self, model: type[Any]) -> str | None:
        return self._flags.admin_flag(model)

    def secret_fields(self, model: type[Any]) -> tuple[str, ...]:
        return ("session_token",)

    async def before_write(self, session: Any, user: Any, intent: Any) -> Any:
        return await self._flags.before_write(session, user, intent)


@pytest.mark.parametrize("backend", [_Wrapped(_MinimalGuard())])
async def test_without_the_member_no_account_is_protected(sign_in: SignIn) -> None:
    root = await sign_in("root")
    items = (await root.get("/models/members/items")).json()["items"]
    assert not any(row["account_protected"] for row in items)
    response = await root.send("PATCH", f"/models/members/items/{KIOSK}", {"squads": []})
    assert response.status_code == 200, response.text
    kiosk = await sign_in("Kiosk")
    capabilities = (await kiosk.get("/meta")).json()["capabilities"]
    assert capabilities == {"change_password": True, "sign_out_everywhere": True}


# --------------------------------------------------------------------------- failing closed

BROKEN_RESULTS: list[object] = [
    RuntimeError("guard down"),
    ValueError("bad id"),
    False,
    0,
    str(STAFF),  # a str is a collection of characters, never read as ids
    b"3",
    [STAFF],
    [str(STAFF), None],
    (account for account in [str(STAFF)]),  # an iterator, not a collection
]


def _broken() -> list[Any]:
    return [
        pytest.param(_guarded(RuleGuard((), result=result)), id=type(result).__name__ + str(i))
        for i, result in enumerate(BROKEN_RESULTS)
    ]


@pytest.mark.parametrize("backend", _broken())
async def test_a_failing_guard_member_fails_writes_closed(sign_in: SignIn, db: AsyncEngine) -> None:
    root = await sign_in("root")
    before = await _state(db)
    requests: list[tuple[str, str, object]] = [
        ("PATCH", f"/models/members/items/{STAFF}", {"is_admin": False}),
        ("DELETE", f"/models/members/items/{TEMP}", None),
        ("POST", "/models/members/actions/delete_selected", {"pks": [str(TEMP)]}),
        ("PATCH", f"/models/squads/items/{BETA}", {"members": []}),
        ("POST", "/models/squads/items", {"name": "delta", "members": [STAFF]}),
        ("DELETE", f"/models/squads/items/{BETA}", None),
        ("POST", f"/models/members/items/{STAFF}/password", {"new_password": NEW}),
    ]
    for method, path, body in requests:
        response = await root.send(method, path, body)
        assert response.status_code == 500, (method, path, response.text)
        assert _code(response) == "internal_error"
        assert "guard down" not in response.text
    assert await _state(db) == before


@pytest.mark.parametrize("backend", _broken())
async def test_a_failing_guard_member_fails_own_account_routes_closed(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    staff = await sign_in("staff")
    before = await _state(db)
    body = {"current_password": PASSWORD, "new_password": NEW}
    for path, sent in [("/auth/password", body), ("/auth/sign-out-everywhere", None)]:
        response = await staff.send("POST", path, sent)
        assert response.status_code == 500, (path, response.text)
    assert await _state(db) == before
    assert await staff.me() == 200


@pytest.mark.parametrize("backend", _broken()[:1])
async def test_a_failing_guard_member_fails_flagged_reads_closed(sign_in: SignIn) -> None:
    root = await sign_in("root")
    assert (await root.get("/models/members/items")).status_code == 500
    assert (await root.get(f"/models/members/items/{STAFF}")).status_code == 500
    assert (await root.get("/meta")).status_code == 500
    # Rows the guard does not cover need no answer from it.
    assert (await root.get("/models/squads/items")).status_code == 200


@pytest.mark.parametrize(
    "backend", [_guarded(RuleGuard((), result={str(STAFF): "a mapping's keys are its items"}))]
)
async def test_any_collection_of_str_is_a_valid_answer(sign_in: SignIn) -> None:
    root = await sign_in("root")
    _refused(await root.send("PATCH", f"/models/members/items/{STAFF}", {"is_admin": False}))


# --------------------------------------------------------------------------- one call per request

COUNTED = RuleGuard({str(KIOSK)})


@pytest.fixture
def counted() -> RuleGuard:
    COUNTED.calls.clear()
    return COUNTED


@pytest.mark.parametrize("backend", [_guarded(COUNTED)])
async def test_one_batch_call_per_request(sign_in: SignIn, counted: RuleGuard) -> None:
    root = await sign_in("root")
    counted.calls.clear()

    async def calls(method: str, path: str, body: object = None) -> list[set[str]]:
        counted.calls.clear()
        if method == "GET":
            await root.get(path)
        else:
            await root.send(method, path, body)
        return list(counted.calls)

    assert await calls("GET", "/models/members/items") == [{"1", "2", "3", "4"}]
    assert await calls("GET", "/models/squads/items") == []
    assert await calls("GET", "/meta") == [{"1"}]
    keys = {"pks": [str(TEMP), str(STAFF), str(KIOSK)]}
    assert await calls("POST", "/models/members/actions/delete_selected", keys) == [{"2", "3", "4"}]
    keys = {"pks": [str(GAMMA), str(BETA), str(ALPHA)]}
    assert await calls("POST", "/models/squads/actions/delete_selected", keys) == [{"2", "3"}]
    assert await calls("DELETE", f"/models/squads/items/{ALPHA}") == [{"2"}]
    body: dict[str, object] = {"members": [STAFF, TEMP, KIOSK]}
    assert await calls("PATCH", f"/models/squads/items/{BETA}", body) == [{"2", "4"}]
    body = {"name": "delta", "members": [STAFF, TEMP]}
    assert await calls("POST", "/models/squads/items", body) == [{"3", "4"}]
    # A guarded row: the refusal check, then the response row's flag (both batches).
    body = {"squads": [ALPHA, BETA]}
    assert await calls("PATCH", f"/models/members/items/{STAFF}", body) == [{"3"}, {"3"}]
    # A change that touches no account asks nothing.
    assert await calls("PATCH", f"/models/squads/items/{GAMMA}", {"name": "g"}) == []


# --------------------------------------------------------------------------- custom action writes


async def _rows(db: AsyncEngine) -> tuple[object, ...]:
    """Everything a refused action must leave unchanged."""
    async with AsyncSession(db) as session:
        projects = (await session.execute(select(Project.__table__))).all()
        badges = (await session.execute(select(project_badges))).all()
        assigned = (await session.execute(select(assignments))).all()
        watching = (await session.execute(select(watchers))).all()
    return (
        await _state(db),
        await _links(db),
        sorted(map(tuple, projects)),
        sorted(badges),
        sorted(assigned),
        sorted(watching),
    )


@pytest.mark.parametrize("identity", ["projects", "squads"])  # without and with a backref
async def test_a_custom_action_deleting_a_record_linked_to_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine, identity: str
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    _refused(await root.send("POST", f"/models/{identity}/actions/drop", {"pks": [str(ALPHA)]}))
    assert await _rows(db) == before
    # Linked only to other accounts (or to none): allowed.
    for record in (BETA, GAMMA):
        path = f"/models/{identity}/actions/drop"
        response = await root.send("POST", path, {"pks": [str(record)]})
        assert response.status_code == 200, response.text
    squads, projects = await _links(db)
    if identity == "projects":
        assert projects == [(ALPHA, KIOSK), (ALPHA, STAFF)]
    else:
        assert squads == [(KIOSK, ALPHA)]  # (member_id, squad_id)


@pytest.mark.parametrize("backend", [_backend(protected_usernames=())])
async def test_custom_action_deletes_are_not_checked_without_protection(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    response = await root.send("POST", "/models/projects/actions/drop", {"pks": [str(ALPHA)]})
    assert response.status_code == 200, response.text
    assert all(row[0] != ALPHA for row in (await _links(db))[1])


@pytest.mark.parametrize(
    ("name", "record"),
    [
        ("join_kiosk", BETA),  # a new association row
        ("quit_kiosk", ALPHA),  # a deleted one
        ("staff_to_kiosk", GAMMA),  # repointed to the protected account
        ("kiosk_to_temp", ALPHA),  # repointed away from it
    ],
)
async def test_a_custom_action_writing_association_rows_of_a_protected_account_is_refused(
    sign_in: SignIn, db: AsyncEngine, name: str, record: int
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    _refused(await root.send("POST", f"/models/projects/actions/{name}", {"pks": [str(record)]}))
    assert await _rows(db) == before


@pytest.mark.parametrize(
    ("name", "record", "after"),
    [
        ("join_staff", BETA, [(BETA, STAFF)]),
        ("quit_staff", GAMMA, []),
        ("staff_to_temp", GAMMA, [(GAMMA, TEMP)]),
    ],
)
async def test_a_custom_action_writing_association_rows_of_other_accounts_is_allowed(
    sign_in: SignIn, db: AsyncEngine, name: str, record: int, after: list[tuple[int, int]]
) -> None:
    root = await sign_in("root")
    response = await root.send("POST", f"/models/projects/actions/{name}", {"pks": [str(record)]})
    assert response.status_code == 200, response.text
    assert [row for row in (await _links(db))[1] if row[0] == record] == after


class CompositeGuard(RuleGuard):
    """A custom guard that also covers `Badge`, whose rows have no single id."""

    def guards(self, model: type[Any]) -> bool:
        return model is Badge or super().guards(model)


@pytest.mark.parametrize("backend", [_guarded(CompositeGuard(()))])
async def test_a_link_to_an_account_without_a_single_key_fails_closed(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    response = await root.send("POST", "/models/projects/actions/award_badge", {"pks": [str(BETA)]})
    assert response.status_code == 500, response.text
    assert _code(response) == "internal_error"
    assert await _rows(db) == before


@pytest.mark.parametrize("backend", [_guarded(RuleGuard(()))])
async def test_a_link_to_a_model_the_guard_does_not_cover_is_not_checked(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    response = await root.send("POST", "/models/projects/actions/award_badge", {"pks": [str(BETA)]})
    assert response.status_code == 200, response.text


async def test_association_rows_of_a_table_both_sides_link_are_checked(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    path = "/models/squads/actions/squad_join_{}"
    _refused(await root.send("POST", path.format("kiosk"), {"pks": [str(GAMMA)]}))
    assert await _rows(db) == before
    response = await root.send("POST", path.format("staff"), {"pks": [str(GAMMA)]})
    assert response.status_code == 200, response.text
    assert (STAFF, GAMMA) in (await _links(db))[0]


@pytest.mark.parametrize("backend", [_guarded(CompositeGuard(()))])
async def test_an_association_row_of_an_account_without_a_single_key_fails_closed(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    response = await root.send("POST", "/models/projects/actions/award_row", {"pks": [str(BETA)]})
    assert response.status_code == 500, response.text
    assert await _rows(db) == before


async def test_linking_an_account_the_action_creates_is_refused(
    sign_in: SignIn, db: AsyncEngine
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    response = await root.send("POST", "/models/projects/actions/recruit", {"pks": [str(BETA)]})
    assert response.status_code == 500, response.text  # a new account row (ADR-0015 §8)
    assert await _rows(db) == before


@pytest.mark.parametrize("backend", [_guarded(COUNTED)])
async def test_custom_actions_ask_the_guard_once_and_only_about_linked_accounts(
    sign_in: SignIn, counted: RuleGuard
) -> None:
    root = await sign_in("root")
    counted.calls.clear()
    response = await root.send("POST", "/models/projects/actions/award_badge", {"pks": ["2"]})
    assert response.status_code == 200, response.text
    assert counted.calls == []  # no account link changed: no call
    keys = {"pks": [str(ALPHA), str(GAMMA)]}
    _refused(await root.send("POST", "/models/projects/actions/drop", keys))
    # Every account whose link row goes: members and assignments of both.
    assert counted.calls == [{str(KIOSK), str(STAFF), str(TEMP)}]


@pytest.mark.parametrize("name", list(LINK_WRITES))
async def test_every_write_to_a_link_table_is_checked(
    sign_in: SignIn, db: AsyncEngine, name: str
) -> None:
    root = await sign_in("root")
    before = await _rows(db)
    path = f"/models/projects/actions/{name}_{{}}"
    _refused(await root.send("POST", path.format("kiosk"), {"pks": [str(ALPHA)]}))
    assert await _rows(db) == before
    response = await root.send("POST", path.format("staff"), {"pks": [str(ALPHA)]})
    assert response.status_code == 200, response.text
    assert await _rows(db) != before


@pytest.mark.parametrize("name", list(OPAQUE_WRITES))
async def test_writes_it_cannot_analyse_are_refused(
    sign_in: SignIn, db: AsyncEngine, name: str
) -> None:
    """Aliases and prefixes on a link or cascading table fail closed, even for STAFF."""
    root = await sign_in("root")
    before = await _rows(db)
    response = await root.send("POST", f"/models/projects/actions/{name}", {"pks": [str(ALPHA)]})
    assert response.status_code == 500, response.text
    assert _code(response) == "internal_error"
    assert await _rows(db) == before


@pytest.mark.parametrize("backend", [_backend(protected_usernames=())])
@pytest.mark.parametrize("name", ["core_delete", "orphan", "bulk_insert"])
async def test_link_writes_are_not_watched_without_protection(
    sign_in: SignIn, db: AsyncEngine, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unused(*args: object) -> None:
        raise AssertionError(args)

    monkeypatch.setattr(_action_links, "LinkWatch", unused)
    root = await sign_in("root")
    path = f"/models/projects/actions/{name}_kiosk"
    response = await root.send("POST", path, {"pks": [str(ALPHA)]})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize("backend", [_guarded(COUNTED)])
async def test_link_writes_ask_the_guard_once(sign_in: SignIn, counted: RuleGuard) -> None:
    root = await sign_in("root")
    counted.calls.clear()
    path = "/models/projects/actions/core_update_staff"
    assert (await root.send("POST", path, {"pks": [str(ALPHA)]})).status_code == 200
    assert counted.calls == [{str(STAFF)}]


@pytest.fixture
async def other(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """A second database holding `Project.members`' link table (ALPHA linked to KIOSK)."""
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/other.db")
    async with engine.begin() as conn:
        await conn.run_sync(project_members.create)
        await conn.execute(insert(project_members).values(project_id=ALPHA, member_id=KIOSK))
    yield engine
    await engine.dispose()


@pytest.mark.parametrize("where", ["binds_only", "another_engine"])
async def test_link_writes_are_watched_on_every_engine_of_the_session(
    app: FastAPI,
    db: AsyncEngine,
    other: AsyncEngine,
    secret_key: str,
    where: str,
) -> None:
    """A factory routing only through `binds=`, and a link table on another engine."""
    binds: dict[Any, AsyncEngine] = {PBase: db}
    if where == "another_engine":
        binds[project_members] = other  # Core statements on it go there (a new connection)
    maker = async_sessionmaker(binds=binds, expire_on_commit=False)
    instance = Admin(app, session_maker=maker, auth_backend=_backend(), secret_key=secret_key)
    for model_admin in (*SIDES["both"], ProjectAdmin):
        instance.register(model_admin)
    async with AsyncExitStack() as stack:
        http = await stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
        )
        await http.get(f"{API}/auth/me")
        login = await http.post(
            f"{API}/auth/login",
            json={"username": "root", "password": PASSWORD},
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
        assert login.status_code == 200, login.text
        root = Client(http)
        # Without a default bind, Core statements on a bare table cannot run at all.
        orm = ("bulk_insert", "bulk_delete", "orphan")
        names = ("core_insert", "core_delete") if where == "another_engine" else orm
        for name in names:
            path = f"/models/projects/actions/{name}_{{}}"
            _refused(await root.send("POST", path.format("kiosk"), {"pks": [str(ALPHA)]}))
            response = await root.send("POST", path.format("staff"), {"pks": [str(ALPHA)]})
            assert response.status_code == 200, response.text
    if where == "another_engine":
        async with other.connect() as conn:
            rows = (await conn.execute(select(project_members))).all()
        # KIOSK's link stayed, no new one was added; STAFF's insert went through.
        assert sorted(map(tuple, rows)) == [(ALPHA, KIOSK), (BETA, STAFF)]


def _listens(conn: Connection, identifier: str, fn: Callable[..., None]) -> bool:
    """``event.contains(conn, ...)``, also for a listener `LinkWatch` added past a refusal.

    SQLAlchemy < 2.0.38 refuses an option engine's connections (the sync-engine
    wrapper's, ADR-0027) in ``event.contains`` too; `_action_links._joined_twice`.
    """
    try:
        return event.contains(conn, identifier, fn)
    except InvalidRequestError:
        if not _action_links._joined_twice(conn):
            raise
        return _EventKey(conn, identifier, fn, conn).contains()


async def test_a_connection_begun_again_is_watched_once_and_detached(db: AsyncEngine) -> None:
    """Savepoints begin the session's connection again (`after_begin`): one listener, removed."""
    watch = _action_links.LinkWatch(_action_links.Found({}, frozenset()))
    async with AsyncSession(db) as session:
        conn = (await session.connection()).sync_connection
        assert conn is not None
        dispatch = session.sync_session.dispatch
        before = list(dispatch.after_begin)
        with actions_module._watching(session, watch, [conn]):
            assert len(list(dispatch.after_begin)) == len(before) + 1  # it watches new connections
            for _ in range(2):
                async with session.begin_nested():
                    await session.execute(select(1))
            assert _listens(conn, "before_execute", watch.before_execute)
            assert _listens(conn, "after_execute", watch.after_execute)
        assert not _listens(conn, "before_execute", watch.before_execute)
        assert not _listens(conn, "after_execute", watch.after_execute)
        assert list(dispatch.after_begin) == before  # no leftover `after_begin` listener


class _SpyWatch(_action_links.LinkWatch):
    """A `LinkWatch` remembering the connections it saw (to check they are detached)."""

    seen: ClassVar[list[tuple[Any, Any]]] = []

    def before_execute(self, conn: Connection, *args: Any) -> None:
        type(self).seen.append((conn, self))
        super().before_execute(conn, *args)


@pytest.mark.parametrize(
    ("backend", "watched"),
    [(_backend(), True), (_backend(protected_usernames=()), False)],
    ids=["protection", "none"],
)
async def test_savepoints_in_custom_actions_stay_refused(
    sign_in: SignIn,
    db: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    watched: bool,
) -> None:
    """`begin_nested()` is a commit to the action check (500), with or without the watch."""
    _SpyWatch.seen.clear()
    monkeypatch.setattr(_action_links, "LinkWatch", _SpyWatch)
    root = await sign_in("root")
    before = await _rows(db)
    response = await root.send("POST", "/models/projects/actions/nested_kiosk", {"pks": ["1"]})
    assert response.status_code == 500, response.text
    assert _code(response) == "internal_error"
    assert "failed: HostCommitError" in caplog.text  # the original error, not a listener's
    assert "InvalidRequestError" not in caplog.text
    assert await _rows(db) == before
    assert bool(_SpyWatch.seen) is watched
    for conn, watch in _SpyWatch.seen:
        assert not _listens(conn, "before_execute", watch.before_execute)
        assert not _listens(conn, "after_execute", watch.after_execute)
