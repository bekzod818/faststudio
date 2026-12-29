"""Foreign keys of Enum, Boolean and Float type at `register()` (#172, ADR-0032 §1 precedence).

A foreign key's field type is `foreign_key`; its writes are validated with
the column's own type. An Enum or Boolean foreign key keeps the filter kind
1.0 gave it (`choice`) and is never a `relation`.
"""

from __future__ import annotations

import enum
import json
import logging
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import Boolean, Enum, Float, ForeignKey, Integer, String
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin
from faststudio.introspection._filters import filter_kind
from faststudio.registry import RegisteredModel
from faststudio.schemas._dynamic import WriteSchema
from faststudio.schemas._meta import build_model_meta
from tests._stubs import StubAuthBackend


class _Base(DeclarativeBase):
    pass


class Rank(enum.Enum):
    GOLD = "gold"
    SILVER = "silver"


class Tier(_Base):
    __tablename__ = "u_tiers"

    rank: Mapped[Rank] = mapped_column(Enum(Rank, name="u_rank"), primary_key=True)


class Letter(_Base):
    """A string Enum (no Python enum class) primary key."""

    __tablename__ = "u_letters"

    letter: Mapped[str] = mapped_column(Enum("a", "b", name="u_letter"), primary_key=True)


class Switch(_Base):
    __tablename__ = "u_switches"

    on: Mapped[bool] = mapped_column(Boolean, primary_key=True, autoincrement=False)


class Gauge(_Base):
    __tablename__ = "u_gauges"

    ratio: Mapped[float] = mapped_column(Float, primary_key=True)


class Badge(_Base):
    __tablename__ = "u_badges"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    #: The type is taken from the target (`Enum(Rank)`).
    rank: Mapped[Rank] = mapped_column(ForeignKey("u_tiers.rank"))
    #: An explicit Enum type next to the foreign key, as in the issue.
    spare: Mapped[Rank | None] = mapped_column(
        Enum(Rank, name="u_rank"), ForeignKey("u_tiers.rank")
    )
    letter: Mapped[str | None] = mapped_column(ForeignKey("u_letters.letter"))
    switch: Mapped[bool | None] = mapped_column(ForeignKey("u_switches.on"))
    gauge: Mapped[float | None] = mapped_column(ForeignKey("u_gauges.ratio"))
    name: Mapped[str] = mapped_column(String(20), default="")


@pytest.fixture
def admin(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> Admin:
    return Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)


def _register(admin: Admin, **options: Any) -> RegisteredModel:
    admin.register(
        type("BadgeAdmin", (ModelAdmin,), {"identity": "badges", **options}, model=Badge)
    )
    return admin._registry.get("badges")


def _parse(schema: type[WriteSchema], body: dict[str, Any]) -> dict[str, Any]:
    return schema.model_validate_json(json.dumps(body)).submitted()


def test_an_enum_foreign_key_registers_and_is_writable(admin: Admin) -> None:
    registered = _register(admin)
    for name in ("rank", "spare", "letter"):
        spec = registered.field_specs[name]
        assert spec.type == "foreign_key"
        assert spec.relation is not None
        assert spec.relation.value_type == "enum"
        assert not spec.readonly
    create, update = registered.create_schema, registered.update_schema
    assert {"rank", "spare", "letter", "switch"} <= set(create.field_map.values())
    body = {"rank": "GOLD", "spare": None, "letter": "b", "switch": True}
    assert _parse(create, body) == {"rank": Rank.GOLD, "spare": None, "letter": "b", "switch": True}
    assert _parse(update, {"spare": "SILVER"}) == {"spare": Rank.SILVER}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("rank", "gold"),  # the member's value, not its name
        ("rank", "Rank.GOLD"),
        ("rank", "BRONZE"),
        ("rank", ""),
        ("rank", 1),
        ("rank", None),  # not nullable
        ("spare", "BRONZE"),
        ("letter", "c"),
        ("switch", "true"),  # strict boolean, like the column's own type
    ],
)
def test_an_enum_foreign_key_refuses_other_values(admin: Admin, field: str, value: object) -> None:
    registered = _register(admin)
    with pytest.raises(ValidationError):
        _parse(registered.update_schema, {field: value})


def test_a_missing_required_enum_foreign_key_is_refused(admin: Admin) -> None:
    registered = _register(admin)
    with pytest.raises(ValidationError):
        _parse(registered.create_schema, {"name": "x"})


def test_enum_and_boolean_foreign_keys_keep_the_choice_kind(admin: Admin) -> None:
    """ADR-0032 erratum, §1 precedence: never `relation`, and a Boolean one never `boolean`."""
    for target in (Tier, Letter, Switch):
        admin.register(type(f"{target.__name__}Admin", (ModelAdmin,), {}, model=target))
    registered = _register(admin, list_filter=("rank", "spare", "letter", "switch"))
    meta = build_model_meta(registered, admin._registry)
    assert [(f.field, f.kind, f.choices) for f in meta.list_filter] == [
        ("rank", "choice", []),
        ("spare", "choice", []),
        ("letter", "choice", []),
        ("switch", "choice", []),
    ]
    fields = {f.name: f for f in meta.fields}
    for name in ("rank", "spare", "letter", "switch"):
        assert fields[name].type == "foreign_key"
        assert fields[name].choices is None  # as for a readonly Enum foreign key in 1.0
        assert fields[name].readonly is False
        relation = fields[name].relation
        assert relation is not None
        assert relation.value_type == ("boolean" if name == "switch" else "enum")


def test_a_float_foreign_key_filter_warns(admin: Admin, caplog: pytest.LogCaptureFixture) -> None:
    """Its kind stays `relation`, but no float key parses, so only `null` filters."""
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        registered = _register(admin, list_filter=("gauge",))
    assert filter_kind(registered.field_specs["gauge"]) == "relation"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("'gauge'" in m and "float" in m for m in warnings), warnings


def test_a_float_foreign_key_outside_list_filter_does_not_warn(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        _register(admin, list_filter=("rank",))
    assert not [r for r in caplog.records if "gauge" in r.getMessage()]
