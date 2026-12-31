"""`fits_numeric` and `column_holds`: whether a key can equal a stored value (M79, #191)."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import (
    BigInteger,
    Boolean,
    Enum,
    Float,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    Uuid,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.types import TypeDecorator, TypeEngine

from faststudio.query._keys import column_holds, fits_numeric


@pytest.mark.parametrize(
    ("raw", "precision", "scale", "expected"),
    [
        ("12.5", 10, 2, True),
        ("12.50", 10, 2, True),
        ("-12.50", 10, 2, True),
        ("0", 10, 2, True),
        ("0.00", 10, 2, True),
        ("0.00", 4, 0, True),  # a zero has no significant digits
        ("-0.000", 5, None, True),
        ("0E+999999", 10, 2, False),  # a zero with an exponent no driver binds
        ("0E-999999", None, None, False),
        ("0E+1000", None, None, True),
        ("0E-1001", 10, 2, False),
        ("99999999.99", 10, 2, True),
        ("100000000", 10, 2, False),  # nine integer digits: overflow
        ("12.501", 10, 2, False),  # finer than the scale: rounded
        ("12.500000000000000000000000000001", 10, 2, False),  # past 28 digits too
        ("1200", 4, 0, True),
        ("12000", 4, 0, False),
        ("0.001", 4, 3, True),
        ("1E+4", 10, 2, True),  # 1.0.0's key text (#144)
        ("1E+999999", 10, 2, False),
        ("1E-999999", 10, 2, False),
        ("7", 5, None, True),  # no scale: integers only
        ("7.5", 5, None, False),
        ("1" * 1000, None, None, True),  # unconstrained: bounded only by sanity
        ("1" * 1001, None, None, False),
        ("1E+999999", None, None, False),
        ("0." + "1" * 1000, None, None, True),
        ("0." + "1" * 1001, None, None, False),
    ],
)
def test_fits_numeric(raw: str, precision: int | None, scale: int | None, expected: bool) -> None:
    assert fits_numeric(Decimal(raw), precision, scale) is expected


# --------------------------------------------------------------------------- column_holds (#191)


class _Wrapped(TypeDecorator[int]):
    """A pass-through decorator: classified by its `impl`."""

    impl = SmallInteger
    cache_ok = True


@pytest.mark.parametrize(
    ("type_", "value", "expected"),
    [
        (SmallInteger(), 2**15 - 1, True),
        (SmallInteger(), -(2**15), True),
        (SmallInteger(), 2**15, False),
        (SmallInteger(), -(2**15) - 1, False),
        (Integer(), 2**31 - 1, True),
        (Integer(), -(2**31), True),
        (Integer(), 2**31, False),
        (Integer(), -(2**31) - 1, False),
        (BigInteger(), 2**63 - 1, True),
        (BigInteger(), 2**63, False),
        (_Wrapped(), 2**15, False),
        (Numeric(10, 2), 99_999_999, True),  # eight integer digits
        (Numeric(10, 2), 100_000_000, False),
        (Numeric(10, 2), -100_000_000, False),
        (Numeric(10, 2), Decimal("12.5"), True),
        (Numeric(10, 2), Decimal("12.501"), False),
        (Numeric(), 10**30, True),
        (Numeric(), Decimal("12.5"), True),
        (String(5), "abcde", True),
        (String(5), "abcdef", False),
        (String(5), "äöüßé", True),  # characters, not bytes
        (String(), "x" * 10_000, True),
        (Text(), "x" * 10_000, True),
        # MySQL and MariaDB `UNSIGNED`: the unsigned range of the same width.
        (mysql.SMALLINT(unsigned=True), 2**16 - 1, True),
        (mysql.SMALLINT(unsigned=True), 2**16, False),
        (mysql.SMALLINT(unsigned=True), -1, False),
        (mysql.INTEGER(unsigned=True), 3_000_000_000, True),
        (mysql.INTEGER(unsigned=True), 2**32 - 1, True),
        (mysql.INTEGER(unsigned=True), 2**32, False),
        (mysql.INTEGER(unsigned=True), -1, False),
        (mysql.BIGINT(unsigned=True), 2**63, True),
        (mysql.BIGINT(unsigned=True), 2**64 - 1, True),
        (mysql.BIGINT(unsigned=True), 2**64, False),
        (mysql.INTEGER(), 2**31, False),
        # TINYINT and MEDIUMINT have no portable range: 32 bits, never narrower than stored.
        (mysql.TINYINT(), 2**31 - 1, True),
        (mysql.TINYINT(unsigned=True), 2**32 - 1, True),
        (mysql.MEDIUMINT(unsigned=True), -1, False),
        # A decimal against an integer key: a whole number within the range.
        (Integer(), Decimal("2"), True),
        (Integer(), Decimal("1.0"), True),
        (Integer(), Decimal("2E+1"), True),
        (Integer(), Decimal("1.5"), False),
        (Integer(), Decimal("2147483648"), False),
        (Integer(), Decimal("1E+40"), False),
        (Integer(), Decimal("1E+999999999"), False),  # never expanded to an int
        (mysql.INTEGER(unsigned=True), Decimal("3000000000.0"), True),
        # Compared without overflow or rounding, or refused by the database: not checked.
        (Integer(), "12", True),
        (String(2), 12345, True),
        (Enum("first", "second", name="fit_enum"), "first", True),
        (Uuid(), uuid.UUID(int=1), True),
        (Float(), 2**80, True),
        (Float(precision=10), 10**12, True),  # binary digits, not decimal ones
        (Boolean(), True, True),
    ],
)
def test_column_holds(type_: TypeEngine[Any], value: object, expected: bool) -> None:
    assert column_holds(type_, value) is expected


def test_booleans_are_not_range_checked() -> None:
    assert column_holds(SmallInteger(), True) is True


@pytest.mark.parametrize(
    ("stored", "value", "expected"),
    [
        ((10, 0), Decimal("12.5"), False),  # MySQL's `DECIMAL(10,0)` for a `Numeric()` (#179)
        ((10, 0), Decimal("9999999999"), True),
        ((10, 0), 10_000_000_000, False),
        ((None, None), Decimal("12.5"), True),
    ],
)
def test_column_holds_takes_the_stored_bounds(
    stored: tuple[int | None, int | None], value: object, expected: bool
) -> None:
    assert column_holds(Numeric(), value, stored=stored) is expected


def test_the_stored_bounds_apply_only_to_decimals() -> None:
    assert column_holds(Integer(), 2**31, stored=(None, None)) is False
