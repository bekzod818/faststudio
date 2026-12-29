"""`fits_numeric`: whether a decimal key can equal a stored `Numeric` value (M79)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from faststudio.query._keys import fits_numeric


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
