"""Pydantic issue messages (ADR-0025 §4): English unchanged, the table for uz and ru."""

from __future__ import annotations

import json
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Any, Literal

import pytest
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, Strict, ValidationError

from faststudio._i18n import CATALOGS, Text, translate
from faststudio._i18n.issues import PYDANTIC_TYPES, issue_message


class Color(Enum):
    RED = "red"
    BLUE = "blue"


def _own_check(value: str) -> str:
    if value == "bad":
        raise ValueError(Text("issue.no_nul"))
    if value == "host":
        msg = "host says no"
        raise ValueError(msg)
    return value


class Sample(BaseModel):
    model_config = ConfigDict(extra="forbid")

    short: Annotated[str, Field(min_length=2, max_length=3)] = "ab"
    text: Annotated[str, Strict()] = "x"
    number: int = 0
    real: float = 0.0
    amount: Decimal = Decimal(0)
    flag: bool = False
    day: Annotated[date, Strict()] = date(2026, 1, 1)  # strict, as in write schemas
    stamp: Annotated[datetime, Strict()] = datetime(2026, 1, 1)
    low: Annotated[int, Field(ge=1, le=9)] = 1
    color: Color = Color.RED
    kind: Literal["a", "b"] = "a"
    checked: Annotated[str, AfterValidator(_own_check)] = "ok"
    required: int


CASES: list[tuple[dict[str, Any], str]] = [
    ({}, "missing"),
    ({"required": 1, "nope": 1}, "extra_forbidden"),
    ({"required": 1, "short": "a"}, "string_too_short"),
    ({"required": 1, "short": "abcd"}, "string_too_long"),
    ({"required": 1, "text": 5}, "string_type"),
    ({"required": 1, "number": "x"}, "int_parsing"),
    ({"required": 1, "real": "x"}, "float_parsing"),
    ({"required": 1, "amount": "x"}, "decimal_parsing"),
    ({"required": 1, "flag": "x"}, "bool_parsing"),
    ({"required": 1, "day": "x"}, "date_parsing"),
    ({"required": 1, "stamp": "x"}, "datetime_parsing"),
    ({"required": 1, "low": 0}, "greater_than_equal"),
    ({"required": 1, "low": 10}, "less_than_equal"),
    ({"required": 1, "color": "green"}, "enum"),
    ({"required": 1, "kind": "c"}, "literal_error"),
]


def _error(data: dict[str, Any]) -> dict[str, Any]:
    with pytest.raises(ValidationError) as info:
        Sample.model_validate_json(json.dumps(data))
    errors = info.value.errors(include_input=False, include_url=False)
    assert len(errors) == 1, errors
    return dict(errors[0])


def test_the_cases_cover_the_table() -> None:
    assert sorted(kind for _, kind in CASES) == sorted(PYDANTIC_TYPES)


@pytest.mark.parametrize(("data", "kind"), CASES)
def test_english_is_pydantics_own_text(data: dict[str, Any], kind: str) -> None:
    error = _error(data)
    assert error["type"] == kind
    message = issue_message(error)
    assert message == error["msg"]
    assert translate(message, "en") == error["msg"]
    assert isinstance(message, Text)
    assert message.id == f"pydantic.{kind}"


@pytest.mark.parametrize(("data", "kind"), CASES)
def test_russian_uses_the_table(
    data: dict[str, Any], kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    english = CATALOGS["en"][f"pydantic.{kind}"]
    if isinstance(english, str):
        monkeypatch.setitem(CATALOGS["ru"], f"pydantic.{kind}", "RU " + english)
    else:
        monkeypatch.setitem(
            CATALOGS["ru"],
            f"pydantic.{kind}",
            dict.fromkeys(("one", "few", "many", "other"), "RU " + english["other"]),
        )
    message = issue_message(_error(data))
    translated = translate(message, "ru")
    assert translated.startswith("RU ")
    assert "{" not in translated  # every placeholder was filled


def test_limits_fill_the_placeholders() -> None:
    assert translate(issue_message(_error({"required": 1, "short": "abcd"})), "ru") == (
        "Строка должна содержать не более 3 символов"
    )
    assert translate(issue_message(_error({"required": 1, "low": 0})), "uz") == (
        "Qiymat kamida 1 boʻlishi kerak"  # noqa: RUF001 - Uzbek letter
    )


def test_own_validator_text_is_translated(monkeypatch: pytest.MonkeyPatch) -> None:
    error = _error({"required": 1, "checked": "bad"})
    assert error["msg"] == "Value error, must not contain NUL characters"
    message = issue_message(error)
    assert message == error["msg"]
    monkeypatch.setitem(CATALOGS["ru"], "issue.value_error", "Oshibka: {error}")
    monkeypatch.setitem(CATALOGS["ru"], "issue.no_nul", "bez NUL")
    assert translate(message, "ru") == "Oshibka: bez NUL"


def test_host_validator_text_stays() -> None:
    error = _error({"required": 1, "checked": "host"})
    message = issue_message(error)
    assert message == "Value error, host says no"
    assert not isinstance(message, Text)


def test_other_types_keep_pydantics_text() -> None:
    error = {"type": "url_parsing", "msg": "Input should be a valid URL", "loc": ("x",)}
    assert issue_message(error) == "Input should be a valid URL"
    assert not isinstance(issue_message(error), Text)


@pytest.mark.parametrize(
    "error",
    [
        {"type": "string_too_long", "msg": "m"},  # no ctx
        {"type": "string_too_long", "msg": "m", "ctx": {}},
        {"type": "string_too_long", "msg": "m", "ctx": {"max_length": "3"}},
        {"type": "string_too_long", "msg": "m", "ctx": {"max_length": True}},
        {"type": "greater_than_equal", "msg": "m", "ctx": None},
        {"type": "value_error", "msg": "m"},
        {"type": "value_error", "msg": "m", "ctx": {"error": "not an exception"}},
        {"type": "value_error", "msg": "m", "ctx": {"error": ValueError(Text("issue.no_nul"), 2)}},
        {"type": None, "msg": "m"},
        {"type": "missing"},
    ],
)
def test_incomplete_errors_keep_their_text(error: dict[str, Any]) -> None:
    message = issue_message(error)
    assert message == str(error.get("msg", ""))
    assert not isinstance(message, Text)
