"""Encode database values in the wire format (docs/api-contract.md)."""

from __future__ import annotations

import enum
import logging
import math
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from faststudio._files import is_key, name_of
from faststudio.api.errors import ApiError
from faststudio.introspection._fields import FieldSpec, JsonValue, decimal_text, is_plain_json
from faststudio.introspection._types import FieldType
from faststudio.query._list import label_statement
from faststudio.query._many import chunks
from faststudio.registry import RegisteredModel, Registry
from faststudio.schemas.contract import MAX_SAFE_INTEGER, Row

logger = logging.getLogger("faststudio.api")

if TYPE_CHECKING:
    from faststudio.api._scope import Scope
    from faststudio.fields import FieldAdapter

MAX_UNSUPPORTED_LENGTH = 200
MAX_LABEL_LENGTH = 200


def _text(value: object, limit: int) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _safe_json(value: JsonValue) -> JsonValue:
    """Nested integers outside the JavaScript-safe range become strings too."""
    if isinstance(value, bool) or not isinstance(value, int | list | dict):
        return value
    if isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INTEGER else str(value)
    if isinstance(value, list):
        return [_safe_json(item) for item in value]
    return {key: _safe_json(item) for key, item in value.items()}


def encode_value(field_type: FieldType, value: object) -> JsonValue:  # noqa: PLR0911
    """Encode one value for JSON; large integers and decimals become strings."""
    if value is None:
        return None
    if field_type == "integer" and isinstance(value, int):
        return value if abs(value) <= MAX_SAFE_INTEGER else str(value)
    if field_type == "float" and isinstance(value, int | float):
        return float(value) if math.isfinite(value) else None
    if field_type == "decimal" and isinstance(value, Decimal | int | float):
        number = value if isinstance(value, Decimal) else Decimal(str(value))
        return decimal_text(number) if number.is_finite() else None
    if field_type in {"date", "datetime"} and isinstance(value, date | datetime):
        return value.isoformat()
    if field_type == "enum":
        return value.name if isinstance(value, enum.Enum) else str(value)
    if field_type == "json":
        return _safe_json(value) if is_plain_json(value) else None
    if field_type in {"file", "image"}:
        # The key never leaves the server; a value FastStudio did not generate is no file.
        return {"name": name_of(value)} if is_key(value) else None
    if field_type in {"string", "text", "uuid"} or (
        field_type == "boolean" and isinstance(value, bool)
    ):
        return value if isinstance(value, bool) else str(value)
    if isinstance(value, bytes | bytearray | memoryview):
        return f"<{len(value)} bytes>"
    return _text(value, MAX_UNSUPPORTED_LENGTH)


def encode_field(spec: FieldSpec, value: object) -> JsonValue:
    """Encode a value of `spec`'s field (foreign keys use their own column type).

    An adapted field goes through its adapter's `to_wire` (ADR-0019); any
    failure there, or a result JSON cannot carry, is a 500 logged with the
    model, field and exception type, never the value.
    """
    if spec.adapter is not None:
        return _adapted_wire(spec, spec.adapter, value)
    field_type = spec.relation.value_type if spec.relation is not None else spec.type
    return encode_value(field_type, value)


_STRING_TYPES = frozenset({"string", "text", "uuid", "date", "datetime", "time", "decimal"})


def _fits(spec: FieldSpec, wire: object) -> bool:
    """Whether an adapter's output has its field type's wire shape (the SPA relies on it)."""
    field_type = spec.type
    if field_type in _STRING_TYPES:
        return isinstance(wire, str)
    if field_type == "integer":
        return isinstance(wire, int) and not isinstance(wire, bool)
    if field_type == "float":
        return isinstance(wire, int | float) and not isinstance(wire, bool)
    if field_type == "boolean":
        return isinstance(wire, bool)
    if field_type == "enum":
        return isinstance(wire, str) and any(c.value == wire for c in spec.choices or ())
    return True  # json: any JSON value


def _adapted_wire(spec: FieldSpec, adapter: FieldAdapter, value: object) -> JsonValue:
    if value is None:
        return None
    model = getattr(spec.column, "table", None)
    try:
        wire: object = adapter.to_wire(value)
    except Exception as exc:
        logger.error(
            "Field adapter to_wire failed on %s.%s: %s",
            getattr(model, "name", "?"),
            spec.name,
            type(exc).__name__,
        )
        raise ApiError(500, "internal_error") from None
    if not is_plain_json(wire) or not _fits(spec, wire):
        logger.error(
            "Field adapter to_wire returned %s on %s.%s, not a %s wire value",
            type(wire).__name__,
            getattr(model, "name", "?"),
            spec.name,
            spec.type,
        )
        raise ApiError(500, "internal_error")
    return _safe_json(wire)


def encode_pk(value: object) -> str:
    """Primary keys are always strings in URLs and `Row.pk`."""
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal) and value.is_finite():
        return decimal_text(value)  # the same text as the key's value in fields (#144)
    return str(value)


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


def _parse_part(registered: RegisteredModel, field: str, raw: str) -> object | None:
    spec = registered.field_specs[field]
    field_type = spec.relation.value_type if spec.relation is not None else spec.type
    return parse_key(field_type, raw, low=spec.min_value, high=spec.max_value)


def parse_pk(registered: RegisteredModel, raw: str) -> object | None:
    """Parse a single-column primary key from a URL; None if it cannot be a valid key."""
    return _parse_part(registered, registered.pk_field, raw)


#: A record's primary key: one value per key column, in `pk_fields` order.
Key = tuple[object, ...]

#: The only escapes of a composite key part (ADR-0020 §2), uppercase only.
_ESCAPES = {"%25": "%", "%2C": ",", "%2F": "/"}
_ESCAPED_PART = re.compile(r"(?:[^%,]|%25|%2C|%2F)*")
_ESCAPE = re.compile(r"%25|%2C|%2F")


def key_of(registered: RegisteredModel, obj: object) -> Key:
    """Return `obj`'s primary key as a tuple."""
    return tuple(getattr(obj, field) for field in registered.pk_fields)


def _escape_part(text: str) -> str:
    return text.replace("%", "%25").replace(",", "%2C").replace("/", "%2F")


def encode_key(key: Key) -> str:
    """Return the wire form of a key.

    One column: `encode_pk`, unchanged since v0.1. Several: each part escaped
    (``%``, ``,``, ``/``) and the parts joined by ``,`` (ADR-0020 §2).
    """
    if len(key) == 1:
        return encode_pk(key[0])
    return ",".join(_escape_part(encode_pk(part)) for part in key)


def parse_key_string(registered: RegisteredModel, raw: str) -> Key | None:
    """Parse a key's wire form; None if it cannot be a valid key of this model.

    Single-column keys parse as they always have. Composite keys decode each
    part in one pass (only ``%25``, ``%2C`` and ``%2F``), validate it with its
    column's spec, and must be canonical: encoding the result again gives
    `raw` back, so a row has exactly one key string (ADR-0020 §2). A decimal
    part also accepts the ``str()`` text that 1.0.0 sent (``1E+4`` next to
    ``10000``, #144), so earlier URLs and audit keys still resolve.
    """
    fields = registered.pk_fields
    if len(fields) == 1:
        value = parse_pk(registered, raw)
        return None if value is None else (value,)
    parts = raw.split(",")
    if len(parts) != len(fields):
        return None
    key: list[object] = []
    for field, part in zip(fields, parts, strict=True):
        if not _ESCAPED_PART.fullmatch(part):
            return None
        value = _parse_part(registered, field, _ESCAPE.sub(lambda m: _ESCAPES[m[0]], part))
        if value is None or not _canonical_part(value, part):
            return None
        key.append(value)
    return tuple(key)


def _canonical_part(value: object, part: str) -> bool:
    if _escape_part(encode_pk(value)) == part:
        return True
    # Input-only alias for the exponent form 1.0.0 sent for decimal keys (#144).
    return isinstance(value, Decimal) and _escape_part(str(value)) == part


def format_label(pk: object, label: object) -> str:
    """Display label of a related record: its label value, or its key when empty."""
    if label is None or label == "":
        return encode_pk(pk)
    if isinstance(label, datetime | date):
        return label.isoformat()
    return _text(label, MAX_LABEL_LENGTH)


async def relation_labels(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    rows: Sequence[object],
    fields: Sequence[str],
    *,
    visible: frozenset[str],
    scope: Scope,
) -> list[dict[str, str]]:
    """Display labels of foreign-key values, one query per relation field.

    Targets outside `visible` (models the admin may not view) are labelled with
    the key itself and never queried (A1); so are target rows outside the
    admin's visibility (ADR-0014).
    """
    labels: list[dict[str, str]] = [{} for _ in rows]
    for name in fields:
        spec = registered.field_specs[name]
        target = registry.target_of(spec.relation.target) if spec.relation else None
        if target is None:
            continue
        if target.identity not in visible:
            for index, row in enumerate(rows):
                value = getattr(row, name)
                if value is not None:
                    labels[index][name] = encode_pk(value)
            continue
        values = sorted({getattr(row, name) for row in rows} - {None}, key=repr)
        criterion = await scope.criterion(target)
        where = await scope.where(target)
        by_pk: dict[object, str] = {}
        for chunk in chunks(values):  # bounded IN lists (SQLite parameter limit)
            result = await session.execute(label_statement(target, chunk, where))
            by_pk.update((pk, format_label(pk, label)) for pk, label in result.all())
        for index, row in enumerate(rows):
            value = getattr(row, name)
            if value in by_pk:
                labels[index][name] = by_pk[value]
            elif value is not None and criterion is not None:
                labels[index][name] = encode_pk(value)  # outside the scope: the key (ADR-0014)
    return labels


def to_row(
    registered: RegisteredModel,
    obj: object,
    fields: Sequence[str],
    labels: dict[str, str],
    *,
    many: Mapping[str, list[JsonValue]] | None = None,
    many_labels: Mapping[str, dict[str, str]] | None = None,
    truncated: Sequence[str] = (),
    account_protected: bool = False,
) -> Row:
    """Serialize one ORM object: primary key, the given visible fields, labels.

    `many` holds already encoded many-to-many keys (detail rows only): they are
    loaded with explicit queries, never through the relationship attribute.
    """
    specs = registered.field_specs
    data: dict[str, JsonValue] = {
        name: encode_field(specs[name], getattr(obj, name)) for name in fields
    }
    data.update(many or {})
    return Row(
        pk=encode_key(key_of(registered, obj)),
        data=data,
        labels=labels,
        many_labels=dict(many_labels or {}),
        truncated=list(truncated),
        account_protected=account_protected,
    )
