"""Write schemas refuse decimals their `Numeric` column cannot hold exactly (#176).

Pydantic's `max_digits` / `decimal_places` stay in front and keep their issue
types; an extra check catches what they miss: a fraction on a `Numeric(p)`
without a scale, a zero with any exponent, and more than 1000 digits on an
unconstrained `Numeric`. Those are a `value_error`.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

import pytest
from fastapi import FastAPI
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Column, ForeignKey, Numeric, String, Table
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from faststudio import Admin, ConfigurationError, ModelAdmin
from faststudio._i18n import Text
from faststudio.registry import RegisteredModel
from faststudio.schemas._dynamic import ManyKeys, WriteSchema, many_annotation
from tests._stubs import StubAuthBackend


class FitBase(DeclarativeBase):
    pass


class Target(FitBase):
    __tablename__ = "fit_targets"

    ref: Mapped[Decimal] = mapped_column(Numeric(5), primary_key=True)


class Item(FitBase):
    __tablename__ = "fit_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(20), default="")
    scaled: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    whole: Mapped[Decimal | None] = mapped_column(Numeric(5))
    free: Mapped[Decimal | None] = mapped_column(Numeric())
    target_ref: Mapped[Decimal | None] = mapped_column(ForeignKey(Target.ref))


ITEM_TARGETS = Table(
    "fit_item_targets",
    FitBase.metadata,
    Column("bundle_id", ForeignKey("fit_bundles.id"), primary_key=True),
    Column("target_ref", ForeignKey(Target.ref), primary_key=True),
)


class Bundle(FitBase):
    """A many-to-many relationship to a decimal-keyed target."""

    __tablename__ = "fit_bundles"

    id: Mapped[int] = mapped_column(primary_key=True)
    targets: Mapped[list[Target]] = relationship(secondary=ITEM_TARGETS)


FIELDS = ["scaled", "whole", "free", "target_ref"]
EQUAL = ["12.5", "1.25E+1", "12.500", "0", "-0.000", "0E+3", "0E-3", "-7"]
#: (field, value) pairs Pydantic accepts but the column cannot hold exactly.
UNFIT = [
    ("whole", "12.501"),
    ("whole", "12.5"),
    ("target_ref", "12.501"),
    ("target_ref", "0.5"),
    *[(field, "0E+999999") for field in FIELDS],
    *[(field, "0E-999999") for field in FIELDS],
    *[(field, "0E+1001") for field in FIELDS],
    ("free", "1E+999999"),
    ("free", "1" * 1001),
    ("free", "0." + "0" * 1000 + "1"),
]


@pytest.fixture
def admin(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> Admin:
    return Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)


@pytest.fixture
def item(admin: Admin) -> RegisteredModel:
    admin.register(type("ItemA", (ModelAdmin,), {}, model=Item))
    return next(r for r in admin._registry if r.model is Item)


def _schemas(item: RegisteredModel) -> list[type[WriteSchema]]:
    return [item.create_schema, item.update_schema]


def _parse(schema: type[WriteSchema], body: dict[str, Any]) -> dict[str, Any]:
    return schema.model_validate_json(json.dumps(body)).submitted()


@pytest.mark.parametrize("value", EQUAL)
@pytest.mark.parametrize("field", FIELDS)
def test_values_the_column_holds_are_accepted(
    item: RegisteredModel, field: str, value: str
) -> None:
    if field in {"whole", "target_ref"} and value in {"12.5", "1.25E+1", "12.500"}:
        value = "125"
    for schema in _schemas(item):
        assert _parse(schema, {field: value}) == {field: Decimal(value)}


@pytest.mark.parametrize("field", FIELDS)
def test_null_is_still_accepted(item: RegisteredModel, field: str) -> None:
    for schema in _schemas(item):
        assert _parse(schema, {field: None}) == {field: None}


def test_unconstrained_values_up_to_1000_digits_are_accepted(item: RegisteredModel) -> None:
    for value in ("9" * 1000, "0." + "0" * 999 + "1", "1E+999", "-1E-1000"):
        assert _parse(item.update_schema, {"free": value}) == {"free": Decimal(value)}


@pytest.mark.parametrize(("field", "value"), UNFIT)
def test_values_the_column_cannot_hold_are_a_value_error(
    item: RegisteredModel, field: str, value: str
) -> None:
    for schema in _schemas(item):
        with pytest.raises(ValidationError) as exc_info:
            _parse(schema, {field: value})
        [issue] = exc_info.value.errors()
        assert issue["type"] == "value_error"
        assert issue["loc"] == (field,)
        reason = issue["ctx"]["error"]
        assert isinstance(reason, ValueError)
        assert isinstance(reason.args[0], Text)
        assert reason.args[0].id == "issue.decimal_fit"
        assert "input_value" not in str(exc_info.value)


@pytest.mark.parametrize(
    ("field", "value", "kind"),
    [
        ("scaled", "12.501", "decimal_max_places"),
        ("scaled", "123456789", "decimal_whole_digits"),
        ("scaled", "1E+999999", "decimal_max_digits"),
        ("whole", "123456", "decimal_max_digits"),
        ("whole", "1E+999999", "decimal_max_digits"),
        ("target_ref", "123456", "decimal_max_digits"),
        ("free", "NaN", "finite_number"),
        ("free", "x", "decimal_parsing"),
    ],
)
def test_pydantic_issue_types_are_unchanged(
    item: RegisteredModel, field: str, value: str, kind: str
) -> None:
    for schema in _schemas(item):
        with pytest.raises(ValidationError) as exc_info:
            _parse(schema, {field: value})
        assert [issue["type"] for issue in exc_info.value.errors()] == [kind]


@pytest.mark.parametrize("field", FIELDS)
def test_many_to_many_keys_are_checked_like_the_target_key(
    item: RegisteredModel, field: str
) -> None:
    # Many-to-many targets with a decimal key are refused at register today
    # (introspection/_many.py); the key list still validates each key like
    # the target's column, so the check holds if that ever changes.
    spec = item.field_specs[field]
    keys = TypeAdapter(many_annotation(ManyKeys(name="links", key_spec=spec, max_items=5)))
    assert keys.validate_json('["0", "-7"]') == [Decimal(0), Decimal(-7)]
    for value in ("0E+999999", "0E-999999"):
        with pytest.raises(ValidationError) as exc_info:
            keys.validate_json(json.dumps(["1", value]))
        [issue] = exc_info.value.errors()
        assert (issue["type"], issue["loc"]) == ("value_error", (1,))


def test_a_many_to_many_field_to_a_decimal_key_is_refused_at_register(admin: Admin) -> None:
    options = {"many_to_many": ("targets",)}
    bundle_admin = type("BundleA", (ModelAdmin,), options, model=Bundle)
    with pytest.raises(ConfigurationError, match=r"target primary key type \(decimal\)"):
        admin.register(bundle_admin)
