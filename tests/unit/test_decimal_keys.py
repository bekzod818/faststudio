"""Decimal primary keys a column cannot hold exactly are no key at all (#173)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import Numeric, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import ModelAdmin
from faststudio.api._serialize import key_fits, parse_key_string
from faststudio.registry import RegisteredModel, resolve_model_admin


class DkBase(DeclarativeBase):
    pass


class Priced(DkBase):
    __tablename__ = "dk_priced"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)


class Unbounded(DkBase):
    __tablename__ = "dk_unbounded"

    ref: Mapped[Decimal] = mapped_column(Numeric(), primary_key=True)


class Tagged(DkBase):
    """A composite key with a decimal part."""

    __tablename__ = "dk_tagged"

    tag: Mapped[str] = mapped_column(String(8), primary_key=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(5, 2), primary_key=True)


def _resolve(model: type[Any]) -> RegisteredModel:
    admin_class = type(f"{model.__name__}Admin", (ModelAdmin,), {}, model=model)
    return resolve_model_admin(admin_class, max_page_size=100)


PRICED = _resolve(Priced)
UNBOUNDED = _resolve(Unbounded)
TAGGED = _resolve(Tagged)


def _fits(registered: RegisteredModel, raw: str) -> bool:
    key = parse_key_string(registered, raw)
    assert key is not None, raw
    return key_fits(registered, key)


@pytest.mark.parametrize(
    "raw", ["12.50", "12.5", "12", "-12.5", "99999999.99", "0", "0.00", "-0.000", "1E+4", "0E+5"]
)
def test_keys_the_column_holds_fit(raw: str) -> None:
    assert _fits(PRICED, raw)


@pytest.mark.parametrize(
    "raw",
    [
        "12.501",  # finer than the scale: would be rounded onto 12.50
        "12.500000000000000000000000000001",
        "123456789",  # more integer digits than precision - scale: overflows
        "100000000",
        "1E+999999",
        "1E-999999",
        "0E+999999",  # a zero no driver binds
        "0E-999999",
    ],
)
def test_keys_the_column_cannot_hold_do_not_fit(raw: str) -> None:
    assert not _fits(PRICED, raw)


def test_unconstrained_numeric_keys_are_bounded() -> None:
    assert _fits(UNBOUNDED, "12.501")
    assert _fits(UNBOUNDED, "1" * 1000)
    assert not _fits(UNBOUNDED, "1" * 1001)
    assert not _fits(UNBOUNDED, "1E+999999")
    assert not _fits(UNBOUNDED, "0E+999999")


def test_every_decimal_part_of_a_composite_key_is_checked() -> None:
    assert _fits(TAGGED, "a,999.99")
    assert not _fits(TAGGED, "a,1000")
    assert not _fits(TAGGED, "a,1.001")
    assert not _fits(TAGGED, "a,0E+999999")


@pytest.mark.parametrize("raw", ["NaN", "Infinity", "-Infinity", "sNaN", "abc", ""])
def test_non_finite_and_unparseable_keys_stay_unparsed(raw: str) -> None:
    assert parse_key_string(PRICED, raw) is None


@pytest.mark.parametrize(
    "raw", ["1" * 1001, "1" + "0" * 1000, "0." + "0" * 1000 + "1", "-" + "9" * 1001]
)
def test_a_key_past_1000_digits_on_either_side_never_fits(raw: str) -> None:
    """Only an unconstrained Numeric on SQLite stores one; no URL addresses it."""
    assert not _fits(UNBOUNDED, raw)
    assert not _fits(PRICED, raw)
