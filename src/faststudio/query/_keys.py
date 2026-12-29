"""Parse key values from text: URL keys, relation filters and choice lookups.

Shared by the API (`api/_serialize.py`) and the query parameter parser
(`query/_params.py`), so a key reads the same everywhere (ADR-0032 §2).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from uuid import UUID

_ASCII_INT = re.compile(r"-?[0-9]{1,19}")
_INT64 = (-(2**63), 2**63 - 1)


def parse_int_key(raw: str, low: int | None, high: int | None) -> int:
    """Parse an ASCII integer within the column's range (64-bit when unknown)."""
    if not _ASCII_INT.fullmatch(raw):
        raise ValueError(raw)
    value = int(raw)
    lower = _INT64[0] if low is None else low
    upper = _INT64[1] if high is None else high
    if not lower <= value <= upper:
        raise ValueError(raw)
    return value


def _parse_decimal(raw: str) -> Decimal:
    number = Decimal(raw)
    if not number.is_finite():
        raise ValueError(raw)
    return number


#: Digits a decimal of unconstrained precision may have on each side of the
#: point: far more than any real key, far less than the databases' limits.
_MAX_UNCONSTRAINED_DIGITS = 1000


def fits_numeric(value: Decimal, precision: int | None, scale: int | None) -> bool:
    """Whether a finite `value` is stored unchanged by a `Numeric(precision, scale)`.

    A value with more fraction digits than `scale` would be rounded, and one
    with more integer digits than `precision - scale` overflows, so neither
    can equal a stored key.
    """
    # Not `normalize()`: it rounds to the context's 28 digits, which would
    # make `12.500000000000000000000000000001` look like `12.5`.
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):  # pragma: no cover - parse_key refuses NaN and Infinity
        return False
    significant = "".join(map(str, digits)).rstrip("0")
    if not significant:  # a zero fits, unless written with an exponent no driver binds
        return abs(exponent) <= _MAX_UNCONSTRAINED_DIGITS
    exponent += len(digits) - len(significant)  # trailing zeros moved into the exponent
    fraction = max(0, -exponent)
    integer = max(0, len(significant) + exponent)
    if precision is None:
        return max(fraction, integer) <= _MAX_UNCONSTRAINED_DIGITS
    places = scale or 0
    return fraction <= places and integer <= precision - places


_PK_PARSERS: dict[str, Callable[[str], object]] = {
    "uuid": UUID,
    "decimal": _parse_decimal,
    "date": date.fromisoformat,
    "datetime": datetime.fromisoformat,
    "string": str,
    "text": str,
}


def parse_key(
    field_type: str, raw: str, *, low: int | None = None, high: int | None = None
) -> object | None:
    """Parse a key of `field_type` from text; None if it cannot be a valid key."""
    try:
        if field_type == "integer":
            return parse_int_key(raw, low, high)
        parser = _PK_PARSERS.get(field_type)
        return parser(raw) if parser is not None else None
    except (ValueError, InvalidOperation):
        return None
