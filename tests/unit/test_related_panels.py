"""`ModelAdmin.related`: declaration and registration checks (ADR-0021 §1, M36)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import (
    Boolean,
    Column,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Table,
    and_,
)
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, column_property, mapped_column, relationship

from faststudio import Admin, ConfigurationError, ModelAdmin
from faststudio.registry import RegisteredModel, resolve_model_admin
from faststudio.schemas._meta import build_models_meta
from faststudio.schemas.contract import PermissionsMeta
from tests._stubs import StubAuthBackend


class RpBase(DeclarativeBase):
    pass


team_tags = Table(
    "rp_team_tags",
    RpBase.metadata,
    Column("team_id", ForeignKey("rp_teams.id"), primary_key=True),
    Column("tag_id", ForeignKey("rp_tags.id"), primary_key=True),
)


class Tag(RpBase):
    __tablename__ = "rp_tags"

    id: Mapped[int] = mapped_column(primary_key=True)


class Team(RpBase):
    __tablename__ = "rp_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True)
    members: Mapped[list[Member]] = relationship(back_populates="team")
    active_members: Mapped[list[Member]] = relationship(
        primaryjoin=lambda: and_(Team.id == Member.team_ref, Member.active), viewonly=True
    )
    badges: Mapped[list[Badge]] = relationship()
    tags: Mapped[list[Tag]] = relationship(secondary=team_tags)
    seats: Mapped[list[Seat]] = relationship()


class Member(RpBase):
    __tablename__ = "rp_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_ref: Mapped[int] = mapped_column("team_id", ForeignKey("rp_teams.id"))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    team: Mapped[Team] = relationship(back_populates="members")


class Badge(RpBase):
    """References a unique column of the parent, not its key."""

    __tablename__ = "rp_badges"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_code: Mapped[str] = mapped_column(ForeignKey("rp_teams.code"))


class Seat(RpBase):
    """An association object: composite key, the parent FK is one key column."""

    __tablename__ = "rp_seats"

    team_id: Mapped[int] = mapped_column(ForeignKey("rp_teams.id"), primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)


class Pair(RpBase):
    """A composite-key parent."""

    __tablename__ = "rp_pairs"

    a: Mapped[int] = mapped_column(primary_key=True)
    b: Mapped[int] = mapped_column(primary_key=True)
    notes: Mapped[list[PairNote]] = relationship()


class PairNote(RpBase):
    __tablename__ = "rp_pair_notes"
    __table_args__ = (ForeignKeyConstraint(["pair_a", "pair_b"], ["rp_pairs.a", "rp_pairs.b"]),)

    id: Mapped[int] = mapped_column(primary_key=True)
    pair_a: Mapped[int]
    pair_b: Mapped[int]


class Shape(RpBase):
    """Joined-table inheritance: the subclass is the parent of a panel."""

    __tablename__ = "rp_shapes"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "shape"}  # noqa: RUF012


class Polygon(Shape):
    __tablename__ = "rp_polygons"

    id: Mapped[int] = mapped_column(ForeignKey("rp_shapes.id"), primary_key=True)
    corners: Mapped[list[Corner]] = relationship()
    __mapper_args__ = {"polymorphic_identity": "polygon"}  # noqa: RUF012


class Corner(RpBase):
    __tablename__ = "rp_corners"

    id: Mapped[int] = mapped_column(primary_key=True)
    polygon_id: Mapped[int] = mapped_column(ForeignKey("rp_polygons.id"))


class Shelf(RpBase):
    """Children declared from the child side (`backref`) and a view-only panel."""

    __tablename__ = "rp_shelves"

    id: Mapped[int] = mapped_column(primary_key=True)
    readonly_books: Mapped[list[Book]] = relationship(viewonly=True)


class Book(RpBase):
    __tablename__ = "rp_books"

    id: Mapped[int] = mapped_column(primary_key=True)
    shelf: Mapped[int] = mapped_column("shelf_id", ForeignKey("rp_shelves.id"))
    on: Mapped[Shelf] = relationship(backref="books")


class Rack(RpBase):
    """The child maps no attribute for its foreign key."""

    __tablename__ = "rp_shelves_b"

    id: Mapped[int] = mapped_column(primary_key=True)
    crates: Mapped[list[Crate]] = relationship()


_crate_rows = Table(
    "rp_crate_rows",
    RpBase.metadata,
    Column("id", Integer, primary_key=True),
    Column("rack_id", ForeignKey("rp_shelves_b.id")),
)


class Crate(RpBase):
    __table__ = _crate_rows
    __mapper_args__ = {"exclude_properties": ["rack_id"]}  # noqa: RUF012


class Item(RpBase):
    """Single-table inheritance: a panel names exactly one class of the chain."""

    __tablename__ = "rp_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(10))
    box_id: Mapped[int | None] = mapped_column(ForeignKey("rp_boxes.id"))
    __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "item"}  # noqa: RUF012


class SubItem(Item):
    __mapper_args__ = {"polymorphic_identity": "sub"}  # noqa: RUF012


class Box(RpBase):
    __tablename__ = "rp_boxes"

    id: Mapped[int] = mapped_column(primary_key=True)
    items: Mapped[list[Item]] = relationship()
    subitems: Mapped[list[SubItem]] = relationship(viewonly=True)


def _resolve(model: type[Any], **options: Any) -> RegisteredModel:
    admin_class = type(f"{model.__name__}Admin", (ModelAdmin,), options, model=model)
    return resolve_model_admin(admin_class, max_page_size=100)


@pytest.fixture
def admin(app: FastAPI, engine: AsyncEngine, secret_key: str) -> Admin:
    return Admin(app, engine=engine, auth_backend=StubAuthBackend(), secret_key=secret_key)


def _class(model: type[Any], **options: Any) -> type[ModelAdmin]:
    return type(f"{model.__name__}Admin", (ModelAdmin,), options, model=model)


# --------------------------------------------------------------------------- the option


def test_a_one_to_many_relationship_becomes_a_panel() -> None:
    registered = _resolve(Team, related=("members", "seats"))
    assert list(registered.related) == ["members", "seats"]
    members = registered.related["members"]
    assert members.child_model is Member
    assert members.fk_field == "team_ref"  # the child's attribute, not the column name
    assert registered.related["seats"].fk_field == "team_id"


def test_a_joined_inheritance_subclass_can_be_a_parent() -> None:
    panel = _resolve(Polygon, related=("corners",)).related["corners"]
    assert (panel.child_model, panel.fk_field) == (Corner, "polygon_id")


def test_backref_and_view_only_relationships_are_panels() -> None:
    registered = _resolve(Shelf, related=("books", "readonly_books"))
    assert {name: p.fk_field for name, p in registered.related.items()} == {
        "books": "shelf",
        "readonly_books": "shelf",
    }


def test_a_child_without_a_foreign_key_attribute_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="'crates' must join one foreign key column"):
        _resolve(Rack, related=("crates",))


def test_no_panels_by_default() -> None:
    assert dict(_resolve(Team).related) == {}


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("members", "must be a list or tuple of relationship names"),
        ((1,), "entries must be relationship names"),
        (("members", "members"), "duplicate relationship 'members'"),
        (("code",), "'code' is a column, not a relationship"),
        (("nope",), "unknown relationship 'nope'. One-to-many relationships: members"),
        (("tags",), "'tags' is a many-to-many relationship; list it in many_to_many"),
        (("active_members",), "'active_members' must join one foreign key column"),
        (("badges",), "'badges' must join one foreign key column"),
    ],
)
def test_invalid_declarations_are_refused(value: object, message: str) -> None:
    with pytest.raises(ConfigurationError, match=f"TeamAdmin: related:? {re.escape(message)}"):
        _resolve(Team, related=value)


def test_many_to_one_relationships_are_refused() -> None:
    with pytest.raises(ConfigurationError, match="'team' must be a one-to-many relationship"):
        _resolve(Member, related=("team",))


def test_composite_key_parents_are_refused() -> None:
    with pytest.raises(ConfigurationError, match="composite primary key cannot have related"):
        _resolve(Pair, related=("notes",))


# --------------------------------------------------------------------------- the child admin


@pytest.mark.parametrize("parent_first", [True, False])
@pytest.mark.parametrize(
    ("options", "state"),
    [({"exclude": ("team_ref",)}, "excluded"), ({"readonly_fields": ("team_ref",)}, "read-only")],
)
def test_the_child_must_accept_the_parent_key(
    admin: Admin, parent_first: bool, options: dict[str, Any], state: str
) -> None:
    parent = _class(Team, related=("members",))
    child = _class(Member, **options)
    first, second = (parent, child) if parent_first else (child, parent)
    admin.register(first)
    with pytest.raises(ConfigurationError, match=f"'team_ref' of MemberAdmin, which is {state}"):
        admin.register(second)


def test_panels_list_only_registered_viewable_children(admin: Admin) -> None:
    admin.register(_class(Team, related=("members", "seats")))
    admin.register(_class(Member, identity="members"))
    registry = admin._registry

    def panels(visible: set[str] | None) -> list[tuple[str, str, str, str]]:
        permissions = None
        if visible is not None:
            meta = PermissionsMeta(view=True, create=True, edit=True, delete=True)
            permissions = dict.fromkeys(visible, meta)
        teams = build_models_meta(registry, permissions=permissions)[0]
        return [(p.name, p.label, p.target_identity, p.fk_field) for p in teams.related]

    # Seats are not registered: no panel (like a foreign key to an unregistered model).
    assert panels(None) == [("members", "Members", "members", "team_ref")]
    assert panels({"rp_teams", "members"}) == [("members", "Members", "members", "team_ref")]
    assert panels({"rp_teams"}) == []  # a child the admin may not view is absent


@pytest.mark.parametrize(("registered", "shown"), [(SubItem, ["subitems"]), (Item, ["items"])])
def test_a_panel_needs_exactly_its_child_class(
    admin: Admin, registered: type[Any], shown: list[str]
) -> None:
    """A subclass or base of the child is another model: no panel, and `related_to` fails."""
    admin.register(_class(Box, related=("items", "subitems")))
    admin.register(_class(registered))
    registry = admin._registry
    box = registry.get("rp_boxes")
    assert [p.name for p in build_models_meta(registry)[0].related] == shown
    child = registry.get("rp_items")
    resolved = {name: registry.related_child(panel) for name, panel in box.related.items()}
    assert resolved == {
        "items": child if registered is Item else None,
        "subitems": child if registered is SubItem else None,
    }


def _inheritance(case: str) -> tuple[type[Any], type[Any]]:
    """Build a joined-inheritance parent with a `kids` panel (isolated metadata)."""

    class Base(DeclarativeBase):
        pass

    metadata = Base.metadata
    base = Table("p", metadata, Column("id", Integer, primary_key=True))

    class Top(Base):
        __table__ = base

    if case == "three-levels":
        middle = Table("m", metadata, Column("id", ForeignKey("p.id"), primary_key=True))
        sub = Table("s", metadata, Column("id", ForeignKey("m.id"), primary_key=True))

        class Middle(Top):
            __table__ = middle

        parent: type[Any] = Middle
    elif case == "other-join":  # `s.id` references `p.id`, but the join uses another column
        sub = Table(
            "s",
            metadata,
            Column("id", ForeignKey("p.id"), primary_key=True),
            Column("top_ref", ForeignKey("p.id")),
        )
        parent = Top
    elif case == "no-key-link":  # joined by another column: `s.id` is not the parent's key
        sub = Table(
            "s",
            metadata,
            Column("id", Integer, primary_key=True),
            Column("top_ref", ForeignKey("p.id")),
        )
        parent = Top
    else:  # "combined": a plain unique column mapped under the key attribute
        sub = Table(
            "s",
            metadata,
            Column("id", ForeignKey("p.id"), primary_key=True),
            Column("other", Integer, unique=True),
        )
        parent = Top
    target = sub.c.other if case == "combined" else sub.c.id
    kids = Table(
        "k",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("sub_id", ForeignKey(target)),
    )

    class Kid(Base):
        __table__ = kids

    namespace: dict[str, Any] = {"__table__": sub, "kids": relationship(Kid)}
    if case in {"no-key-link", "other-join"}:
        namespace["__mapper_args__"] = {"inherit_condition": sub.c.top_ref == base.c.id}
    if case == "combined":
        namespace["id"] = column_property(base.c.id, sub.c.id, sub.c.other)
    return type("Sub", (parent,), namespace), Kid


@pytest.mark.filterwarnings("ignore:Implicitly combining column:sqlalchemy.exc.SAWarning")
@pytest.mark.parametrize("case", ["no-key-link", "other-join", "combined"])
def test_a_column_merely_mapped_under_the_key_is_refused(case: str) -> None:
    """The join column must hold the parent's key, not just share its attribute."""
    sub, _kid = _inheritance(case)
    with pytest.raises(ConfigurationError, match="'kids' must join one foreign key column"):
        _resolve(sub, related=("kids",))


def test_a_joined_chain_of_three_tables_can_be_a_parent() -> None:
    sub, kid = _inheritance("three-levels")
    panel = _resolve(sub, related=("kids",)).related["kids"]
    assert (panel.child_model, panel.fk_field) == (kid, "sub_id")
