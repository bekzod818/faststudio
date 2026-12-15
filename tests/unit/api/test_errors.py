"""Unit tests for contract error helpers (`faststudio.api.errors`)."""

from __future__ import annotations

import json

import pytest

from faststudio._i18n import CATALOGS, Text
from faststudio.api.errors import Issue, error_response, validation_issues
from faststudio.schemas.contract import ValidationIssue


def _body(issues: list[Issue], locale: str = "en") -> str:
    response = error_response(422, "validation_error", locale=locale, details=issues)
    return bytes(response.body).decode()


def test_validation_issues_handles_scalar_loc() -> None:
    issues = validation_issues([{"loc": "body", "msg": "m", "type": "t", "input": "SECRET"}])
    assert issues[0].loc == ["body"]
    assert "SECRET" not in _body(issues)


def test_validation_issues_keeps_integer_loc_parts() -> None:
    issues = validation_issues([{"loc": ("body", "items", 3), "msg": "m", "type": "t"}])
    assert issues[0].loc == ["body", "items", 3]


def test_ctx_is_read_but_never_sent() -> None:
    error = {
        "loc": ("body", "name"),
        "msg": "String should have at most 3 characters",
        "type": "string_too_long",
        "ctx": {"max_length": 3, "secret": "SECRET"},
    }
    body = _body(validation_issues([error]), "ru")
    assert "SECRET" not in body
    assert "ctx" not in body
    assert json.loads(body)["error"]["details"] == [
        {
            "loc": ["body", "name"],
            "msg": "String should have at most 3 characters",
            "type": "string_too_long",
        }
    ]


def test_messages_and_issues_are_translated_when_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(CATALOGS["ru"], "error.validation_error", "Nevernye dannye.")
    monkeypatch.setitem(CATALOGS["ru"], "issue.invalid_key", "Nevernyy klyuch.")
    issues: list[Issue | ValidationIssue] = [
        Issue(loc=["pks"], msg=Text("issue.invalid_key"), type="value_error"),
        Issue(loc=["host"], msg="Host text", type="host"),
        ValidationIssue(loc=["v"], msg="As given", type="x"),
    ]
    response = error_response(422, "validation_error", locale="ru", details=issues)
    error = json.loads(bytes(response.body))["error"]
    assert error["message"] == "Nevernye dannye."
    assert [issue["msg"] for issue in error["details"]] == [
        "Nevernyy klyuch.",
        "Host text",
        "As given",
    ]


def test_english_is_byte_identical() -> None:
    response = error_response(404, "not_found", locale="en")
    assert response.body == b'{"error":{"code":"not_found","message":"Not found.","details":null}}'


def test_host_messages_pass_unchanged() -> None:
    response = error_response(409, "action_refused", "Already shipped.", locale="ru")
    assert json.loads(bytes(response.body))["error"]["message"] == "Already shipped."
