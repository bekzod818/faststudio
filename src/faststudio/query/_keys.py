"""Parse key values from text: URL keys, relation filters and choice lookups.

Shared by the API (`api/_serialize.py`) and the query parameter parser
(`query/_params.py`), so a key reads the same everywhere (ADR-0032 §2).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import Enum, Float, Integer, Numeric, String
from sqlalchemy.dialects import mysql
from sqlalchemy.types import TypeEngine

from faststudio.introspection._columns import base_type
from faststudio.introspection._fields import int_range

_ASCII_INT = re.compile(r"-?[0-9]{1,19}")
_INT64 = (-(2**63), 2**63 - 1)
#: MySQL and MariaDB integer types, which may be `UNSIGNED` (no driver needed).
_MYSQL_INTEGERS = (mysql.TINYINT, mysql.SMALLINT, mysql.MEDIUMINT, mysql.INTEGER, mysql.BIGINT)
#: Digits of the widest integer key, `BIGINT UNSIGNED` (2**64 - 1).
_INT_DIGITS = 20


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


def _int_bounds(type_: Integer) -> tuple[int, int]:
    """Return the portable range of an integer type; unsigned of the same width if `UNSIGNED`."""
    low, high = int_range(type_)
    if isinstance(type_, _MYSQL_INTEGERS) and type_.unsigned:
        return 0, 2 * high + 1
    return low, high


def column_holds(
    type_: TypeEngine[Any],
    value: object,
    *,
    stored: tuple[int | None, int | None] | None = None,
) -> bool:
    """Whether a column of `type_` can hold `value` unchanged (#191).

    A key column that cannot hold a value has no row with it, and binding the
    value with the column's type would overflow in the driver (asyncpg binds
    with the column's type) or fail on insert. Checked: an integer against an
    integer type's portable range (the bounds of its field spec; for MySQL's
    `UNSIGNED` types, the unsigned range of the same width) or a `Numeric`'s
    digits; a decimal against a `Numeric`'s digits, or against an integer
    type's range as a whole number; a string against a `String`'s length (an
    `Enum` takes only its choices). `stored` is the `(precision, scale)` a
    registered column stores, which on MySQL and MariaDB is `(10, 0)` for an
    unconstrained `Numeric` (#179); without it the declared ones apply. Any
    other pair holds: it is compared without overflow or rounding, or the
    database refuses it.
    """
    if isinstance(value, bool):
        return True
    column_type = base_type(type_)
    if isinstance(value, int | Decimal) and isinstance(column_type, Integer):
        low, high = _int_bounds(column_type)
        if isinstance(value, Decimal):
            # A whole number of at most 20 digits first: `int()` of `1E+999999999`
            # would build a billion-digit integer.
            if not fits_numeric(value, _INT_DIGITS, 0):
                return False
            value = int(value)
        return low <= value <= high
    if (
        isinstance(value, int | Decimal)
        and isinstance(column_type, Numeric)
        and not isinstance(column_type, Float)  # binary precision, no scale
    ):
        precision, scale = stored or (column_type.precision, column_type.scale)
        number = value if isinstance(value, Decimal) else Decimal(value)
        return fits_numeric(number, precision, scale)
    if isinstance(value, str) and isinstance(column_type, String):
        length = column_type.length
        return isinstance(column_type, Enum) or length is None or len(value) <= length
    return True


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
