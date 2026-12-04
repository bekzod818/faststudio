"""`faststudio.fields.FieldAdapter` validates its options up front (ADR-0019 §1)."""

from __future__ import annotations

from datetime import time
from typing import Any

import pytest
from sqlalchemy import Column, String, Time

from faststudio import ConfigurationError
from faststudio.fields import TIME, FieldAdapter
from faststudio.introspection._fields import matching_adapter


def _adapter(**options: Any) -> FieldAdapter:
    settings: dict[str, Any] = {
        "match": String,
        "field_type": "string",
        "to_python": str,
        "to_wire": str,
        **options,
    }
    return FieldAdapter(**settings)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"match": str}, "TypeEngine"),
        ({"match": String()}, "TypeEngine"),
        ({"field_type": "foreign_key"}, "field_type"),
        ({"field_type": "many_to_many"}, "field_type"),
        ({"field_type": "unsupported"}, "field_type"),
        ({"field_type": "enum"}, "needs choices"),
        ({"to_python": "x"}, "to_python"),
        ({"to_wire": None}, "to_wire"),
        ({"accepts": 3}, "accepts"),
        ({"max_length": 0}, "max_length"),
        ({"min_value": "1"}, "min_value"),
        ({"choices": "ab"}, "choices"),
        ({"choices": [("a",)]}, "pairs"),
        ({"choices": [("a", "A"), ("a", "B")]}, "unique"),
        ({"supports": {"sort"}}, "supports"),
        ({"field_type": "integer", "supports": frozenset({"search"})}, "search needs"),
        ({"supports": frozenset({"filter"})}, "filter needs"),
        ({"field_type": "decimal", "max_length": 3}, "max_length applies"),
        ({"field_type": "decimal", "min_value": 1}, "min_value and max_value"),
        ({"field_type": "integer", "choices": [("1", "One")]}, "choices apply"),
    ],
)
def test_bad_options_are_refused(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _adapter(**options)


def test_good_options() -> None:
    adapter = _adapter(
        field_type="enum",
        choices=[("a", "A"), ["b", "B"]],
        supports={"filter", "order"},
        accepts=lambda column_type: True,
    )
    assert adapter.choices == (("a", "A"), ("b", "B"))
    assert adapter.supports == frozenset({"filter", "order"})
    assert matching_adapter(Column("s", String()), [adapter]) is adapter
    assert matching_adapter(Column("t", Time()), [adapter]) is None


def test_time_adapter() -> None:
    assert matching_adapter(Column("t", Time()), [TIME]) is TIME
    assert matching_adapter(Column("t", Time(timezone=True)), [TIME]) is None
    assert TIME.to_wire(time(9, 30, 5, 120)) == "09:30:05.000120"
    assert TIME.to_python(time(9, 30)) == time(9, 30)


def test_the_nearest_match_decides_and_accepts_must_answer_a_bool() -> None:
    from sqlalchemy.types import TypeDecorator  # noqa: PLC0415

    from faststudio import ConfigurationError as Err  # noqa: PLC0415

    class Wrapped(TypeDecorator[str]):
        impl = String
        cache_ok = True

    refusing = _adapter(match=Wrapped, accepts=lambda column_type: False)
    general = _adapter(match=TypeDecorator)
    # The nearest match refuses: the built-in mapping, not the general adapter (§1).
    assert matching_adapter(Column("w", Wrapped()), [refusing, general]) is None
    truthy = _adapter(match=Wrapped, accepts=lambda column_type: "yes")
    with pytest.raises(Err, match="must return a bool"):
        matching_adapter(Column("w", Wrapped()), [truthy])

    def broken(column_type: object) -> bool:
        raise RuntimeError

    with pytest.raises(Err, match="accepts failed"):
        matching_adapter(Column("w", Wrapped()), [_adapter(match=Wrapped, accepts=broken)])
