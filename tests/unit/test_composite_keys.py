"""Composite primary keys: registration, the key codec, statements, refusals (ADR-0020, M34)."""

from __future__ import annotations

import dataclasses
import random
from datetime import date
from typing import Any
from uuid import UUID

import pytest
from fastapi import FastAPI
from sqlalchemy import Column, Enum, ForeignKey, Integer, MetaData, String, Table
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ConfigurationError, ModelAdmin
from faststudio.api._escalation import EscalationRules
from faststudio.api._serialize import encode_key, key_of, parse_key_string
from faststudio.auth.capabilities import BackendCapabilities
from faststudio.auth.guard import FlagAccountGuard
from faststudio.query._actions import selected_rows_statement, touch_rows_statement
from faststudio.query._list import keys_in_scope_statement, record_statement
from faststudio.registry import RegisteredModel, Registry, resolve_model_admin
from tests._stubs import StubAuthBackend
from tests.factories.auth_models import (
    SCHEMA,
    AuthGroup,
    AuthUser,
    PermBackend,
    user_groups,
)


class CkBase(DeclarativeBase):
    pass


class Team(CkBase):
    __tablename__ = "ck_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40))


class Member(CkBase):
    __tablename__ = "ck_members"

    team_id: Mapped[int] = mapped_column(ForeignKey("ck_teams.id"), primary_key=True)
    handle: Mapped[str] = mapped_column(String(40), primary_key=True)
    role: Mapped[str] = mapped_column(String(20), default="member")


class Visit(CkBase):
    """Three key parts of three types."""

    __tablename__ = "ck_visits"

    day: Mapped[date] = mapped_column(primary_key=True)
    token: Mapped[UUID] = mapped_column(primary_key=True)
    seq: Mapped[int] = mapped_column(primary_key=True)
    note: Mapped[str] = mapped_column(String(40), default="")


class Pointer(CkBase):
    """An FK to the first key column of a composite-key model."""

    __tablename__ = "ck_pointers"

    id: Mapped[int] = mapped_column(primary_key=True)
    member_team: Mapped[int] = mapped_column(ForeignKey("ck_members.team_id"))


def _resolve(model: type[Any], **options: Any) -> RegisteredModel:
    admin_class = type(f"{model.__name__}Admin", (ModelAdmin,), options, model=model)
    return resolve_model_admin(admin_class, max_page_size=100)


MEMBER = _resolve(Member)
VISIT = _resolve(Visit)
TEAM = _resolve(Team)


# --------------------------------------------------------------------------- registration


def test_composite_keys_register_with_every_key_column() -> None:
    assert MEMBER.pk_fields == ("team_id", "handle")
    assert MEMBER.pk_field == "team_id"
    assert MEMBER.list_display[:2] == ("team_id", "handle")  # every key column first
    assert TEAM.pk_fields == ("id",)


def test_no_key_column_can_be_excluded() -> None:
    with pytest.raises(ConfigurationError, match="primary key 'handle' cannot be excluded"):
        _resolve(Member, exclude=("handle",))


def test_composite_key_models_are_never_relation_targets() -> None:
    """ADR-0020 §8: an FK to half of a composite key must not get a picker or scope."""
    registry = Registry()
    registry.add(MEMBER)
    registry.add(_resolve(Pointer))
    team_id: Any = Member.__table__.c.team_id
    assert registry.target_of(team_id) is None
    pointer = registry.get("ck_pointers")
    assert pointer.field_specs["member_team"].relation is None
    assert pointer.field_specs["member_team"].type == "integer"


# --------------------------------------------------------------------------- the codec


def test_single_keys_keep_their_wire_form() -> None:
    assert encode_key((7,)) == "7"
    assert encode_key(("a,b/c%",)) == "a,b/c%"  # no escaping for one column
    single = _resolve(
        type(
            "Code",
            (CkBase,),
            {
                "__tablename__": "ck_codes",
                "code": mapped_column(String(20), primary_key=True),
            },
        )
    )
    assert parse_key_string(single, "a,b") == ("a,b",)
    assert parse_key_string(TEAM, "07") == (7,)  # as lenient as v0.3 for single keys


@pytest.mark.parametrize(
    ("key", "wire"),
    [
        ((1, "alice"), "1,alice"),
        ((1, "a/b"), "1,a%2Fb"),
        ((1, "a,b"), "1,a%2Cb"),
        ((1, "100%"), "1,100%25"),
        ((1, "a%2C"), "1,a%252C"),
        ((-5, ""), "-5,"),
        ((1, "."), "1,."),
        ((1, "é,ü"), "1,é%2Cü"),
    ],
)
def test_composite_keys_round_trip(key: tuple[object, ...], wire: str) -> None:
    assert encode_key(key) == wire
    assert parse_key_string(MEMBER, wire) == key


def test_mixed_part_types_round_trip() -> None:
    key = (date(2026, 12, 6), UUID(int=255), 3)
    wire = encode_key(key)
    assert wire == "2026-12-06,00000000-0000-0000-0000-0000000000ff,3"
    assert parse_key_string(VISIT, wire) == key


@pytest.mark.parametrize(
    "wire",
    [
        "1",  # too few parts
        "1,a,b",  # too many: a raw comma is a separator
        "1,a/b",  # a raw slash: ActionRequest.pks never pass through a URL
        "1,a%2fb",  # lowercase escape
        "1,a%41",  # an escape the codec never produces
        "1,a%",  # a lone percent sign
        "1,a%2",
        "01,a",  # not canonical: the integer part re-encodes as "1"
        "x,a",  # not an integer
        "99999999999999999999,a",  # out of the 64-bit range
    ],
)
def test_non_canonical_or_invalid_keys_are_refused(wire: str) -> None:
    assert parse_key_string(MEMBER, wire) is None


def test_double_escapes_never_alias_another_row() -> None:
    """Chained replaces would decode "a%252C" (the part "a%2C") into "a,"."""
    assert parse_key_string(MEMBER, "1,a%252C") == (1, "a%2C")
    assert parse_key_string(MEMBER, "1,a%2C") == (1, "a,")
    assert parse_key_string(VISIT, "2026-12-6,00000000-0000-0000-0000-0000000000ff,3") is None


def test_random_keys_round_trip_and_stay_one_path_segment() -> None:
    alphabet = "%,/aC25F. é"
    rng = random.Random(20261206)
    for _ in range(3000):
        handle = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 7)))
        key = (rng.randint(-(2**31), 2**31 - 1), handle)  # team_id is a 32-bit Integer
        wire = encode_key(key)
        assert "/" not in wire
        assert wire not in {".", ".."}
        assert parse_key_string(MEMBER, wire) == key
        for escape in ("%2C", "%2F"):
            if escape in wire:  # the same key with one escape in lowercase: refused
                assert parse_key_string(MEMBER, wire.replace(escape, escape.lower(), 1)) is None


def test_key_of_reads_every_key_column() -> None:
    assert key_of(MEMBER, Member(team_id=3, handle="x")) == (3, "x")
    assert key_of(TEAM, Team(id=4, name="t")) == (4,)


# --------------------------------------------------------------------------- statements


def _sql(statement: Any, dialect: Any) -> str:
    return str(statement.compile(dialect=dialect))


def test_records_are_selected_by_every_key_column() -> None:
    sql = _sql(record_statement(MEMBER, (1, "x"), Member.role != "y"), sqlite.dialect())
    assert "ck_members.team_id = " in sql
    assert "ck_members.handle = " in sql


def test_scope_checks_use_row_values_for_composite_keys() -> None:
    sql = _sql(
        keys_in_scope_statement(MEMBER, [(1, "a"), (2, "b")], Member.role != "y"),
        postgresql.dialect(),  # type: ignore[no-untyped-call]
    )
    assert "(ck_members.team_id, ck_members.handle) IN" in sql
    single = _sql(keys_in_scope_statement(TEAM, [(1,)], Team.name != "y"), sqlite.dialect())
    assert "ck_teams.id IN" in single  # v0.3 SQL for single keys


def test_actions_lock_rows_in_key_tuple_order() -> None:
    statement = selected_rows_statement(MEMBER, [(2, "b"), (1, "a")], Member.role != "x", lock=True)
    pg = _sql(statement, postgresql.dialect())  # type: ignore[no-untyped-call]
    assert "ORDER BY ck_members.team_id ASC, ck_members.handle ASC FOR UPDATE OF ck_members" in pg
    my = _sql(statement, mysql.dialect())
    assert "ORDER BY ck_members.team_id ASC, ck_members.handle ASC FOR UPDATE" in my


def test_the_sqlite_touch_updates_composite_rows_by_row_value() -> None:
    sql = _sql(touch_rows_statement(MEMBER, [(1, "a")], Member.role != "x"), sqlite.dialect())
    assert "WHERE (ck_members.team_id, ck_members.handle) IN (SELECT" in sql
    assert "SET team_id=ck_members.team_id, handle=ck_members.handle" in sql


# --------------------------------------------------------------------------- refusals


class _GuardEverything:
    """An account guard that guards every model (a host's custom guard)."""

    def guards(self, model: type[Any]) -> bool:
        del model
        return True

    def check_model(self, model: type[Any]) -> None:
        del model

    def secret_fields(self, model: type[Any]) -> tuple[str, ...]:
        del model
        return ()

    def protected_fields(self, model: type[Any]) -> tuple[str, ...]:
        del model
        return ()

    def admin_flag(self, model: type[Any]) -> str | None:
        del model
        return None

    async def before_write(self, session: Any, user: Any, intent: Any) -> None:
        del session, user, intent


class _GuardedBackend(StubAuthBackend):
    @property
    def faststudio_capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(account_guard=_GuardEverything())


def test_account_models_with_composite_keys_are_refused(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    admin = Admin(app, engine=engine, auth_backend=_GuardedBackend(), secret_key=secret_key)
    with pytest.raises(ConfigurationError, match="account model with a composite primary key"):
        admin.register(type("MemberAdmin", (ModelAdmin,), {}, model=Member))
    admin.register(type("TeamAdmin", (ModelAdmin,), {}, model=Team))  # single keys are fine


def test_flag_account_guard_needs_a_single_column_key() -> None:
    with pytest.raises(ConfigurationError, match="is not the primary key"):
        FlagAccountGuard(Member, "team_id", ("role",))


@pytest.mark.parametrize("field", ["user_model", "group_model", "permission_model"])
def test_permission_schema_models_need_single_column_keys(field: str) -> None:
    changes: dict[str, Any] = {field: Member}
    schema = dataclasses.replace(SCHEMA, **changes)
    capabilities = BackendCapabilities(
        account_guard=FlagAccountGuard(AuthUser, "id", ("is_active",)),
        permissions=PermBackend(),
        permission_schema=schema,
    )
    with pytest.raises(ConfigurationError, match="Member has a composite primary key"):
        EscalationRules.from_capabilities(capabilities)


def test_a_permission_association_class_is_still_refused(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    """The composite-key refusal used to hide this; now `check_model` is the protection."""

    class LinkBase(DeclarativeBase):
        pass

    class UserGroupLink(LinkBase):
        __table__ = user_groups

    admin = Admin(app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
    with pytest.raises(ConfigurationError, match="maps a permission association table"):
        admin.register(type("LinkAdmin", (ModelAdmin,), {}, model=UserGroupLink))


class _LinkBase(DeclarativeBase):
    pass


class UserGroupGrant(_LinkBase):
    """An association class over an undeclared user-group link table."""

    __tablename__ = "t_user_group_grants"

    user_id: Mapped[int] = mapped_column(ForeignKey(AuthUser.__table__.c.id), primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey(AuthGroup.__table__.c.id), primary_key=True)
    note: Mapped[str] = mapped_column(String(40), default="")


class UserBookmark(_LinkBase):
    """A composite key referencing one schema side only: an ordinary model."""

    __tablename__ = "t_user_bookmarks"

    user_id: Mapped[int] = mapped_column(ForeignKey(AuthUser.__table__.c.id), primary_key=True)
    url: Mapped[str] = mapped_column(String(200), primary_key=True)


def test_an_undeclared_association_between_schema_sides_is_refused(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    admin = Admin(app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
    with pytest.raises(ConfigurationError, match="referencing group and user models"):
        admin.register(type("GrantAdmin", (ModelAdmin,), {}, model=UserGroupGrant))


def test_a_composite_key_on_one_schema_side_is_accepted(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    admin = Admin(app, engine=engine, auth_backend=PermBackend(), secret_key=secret_key)
    admin.register(type("BookmarkAdmin", (ModelAdmin,), {}, model=UserBookmark))


class _MapperKeyBase(DeclarativeBase):
    pass


_slots = Table(
    "ck_slots",
    _MapperKeyBase.metadata,
    Column("room", Integer, nullable=False),
    Column("hour", Integer, nullable=False),
    Column("title", String(40), nullable=False),
)


class Slot(_MapperKeyBase):
    """The mapper declares a key the table does not flag."""

    __table__ = _slots
    __mapper_args__ = {"primary_key": [_slots.c.room, _slots.c.hour]}  # noqa: RUF012


def test_mapper_declared_key_columns_are_key_fields() -> None:
    registered = _resolve(Slot)
    assert registered.pk_fields == ("room", "hour")
    for name in ("room", "hour"):
        spec = registered.field_specs[name]
        assert spec.primary_key
        assert spec.create_only  # settable on create, never on update
        assert not spec.readonly
    assert not registered.field_specs["title"].primary_key


def test_audit_visibility_fails_closed_for_other_part_types() -> None:
    """A date or UUID part has no defined SQL cast: scoped events stay hidden (ADR-0020 §6)."""
    from faststudio.audit import _record_key  # noqa: PLC0415

    table = Visit.__table__
    assert _record_key([table.c.day, table.c.token, table.c.seq]) is None
    members = Member.__table__
    assert _record_key([members.c.team_id, members.c.handle]) is not None
    kinds = Table(
        "ck_kinds",
        MetaData(),
        Column("kind", Enum("a", "b", name="ck_kind"), primary_key=True),
        Column("seq", Integer, primary_key=True),
    )
    assert _record_key([kinds.c.kind, kinds.c.seq]) is None
