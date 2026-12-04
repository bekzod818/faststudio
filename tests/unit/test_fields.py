"""`faststudio.fields.FieldAdapter` validates its options up front (ADR-0019 §1)."""

from __future__ import annotations

from datetime import time
from typing import Any

import pytest
from sqlalchemy import String, Time

from faststudio import ConfigurationError
from faststudio.fields import TIME, FieldAdapter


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
    assert adapter.applies_to(String())
    assert not adapter.applies_to(Time())


def test_time_adapter() -> None:
    assert TIME.applies_to(Time())
    assert not TIME.applies_to(Time(timezone=True))
    assert TIME.to_wire(time(9, 30, 5, 120)) == "09:30:05.000120"
    assert TIME.to_python(time(9, 30)) == time(9, 30)
