"""FastStudio's own issue texts are `_i18n.Text`, translated per request (ADR-0025 §4).

`uz` and `ru` are English copies until M53, so these tests replace single
catalog entries to see the lookup; English output must stay byte-identical.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from faststudio import Admin, ModelAdmin
from faststudio._i18n import CATALOGS
from tests.factories.models import Tag

BASE = "/admin/api/v1/models"


@pytest.fixture
def admin_options() -> dict[str, Any]:
    return {"locales": ("en", "uz", "ru")}


class TagAdmin(ModelAdmin, model=Tag):
    actions = ("delete_selected",)


@pytest.fixture
def tags(admin: Admin) -> str:
    admin.register(TagAdmin)
    return f"{BASE}/tags/actions/delete_selected"


def _headers(api: httpx.AsyncClient, locale: str) -> dict[str, str]:
    token = api.cookies.get("faststudio_csrftoken")
    assert token
    return {"x-faststudio-csrf": token, "accept-language": locale}


async def _post(api: httpx.AsyncClient, locale: str, body: object) -> dict[str, Any]:
    response = await api.post(f"{BASE}/notes/items", json=body, headers=_headers(api, locale))
    assert response.status_code == 422, response.text
    assert response.headers["content-language"] == locale
    error: dict[str, Any] = response.json()["error"]
    return error


def _russian(monkeypatch: pytest.MonkeyPatch, **entries: str) -> None:
    for message_id, text in entries.items():
        monkeypatch.setitem(CATALOGS["ru"], message_id.replace("__", "."), text)


async def test_english_texts_are_unchanged(api: httpx.AsyncClient) -> None:
    error = await _post(api, "en", {"title": "x", "due": "2026-01-01T00:00:00+05:00"})
    assert error["message"] == "Invalid input."
    assert error["details"] == [
        {
            "loc": ["due"],
            "msg": "Value error, this field stores local time without a timezone",
            "type": "value_error",
        }
    ]
    error = await _post(api, "en", {"title": "x" * 21, "team_id": 99})
    assert error["details"] == [
        {
            "loc": ["title"],
            "msg": "String should have at most 20 characters",
            "type": "string_too_long",
        }
    ]
    error = await _post(api, "en", {"title": "x", "team_id": 99})
    assert error["details"] == [
        {"loc": ["team_id"], "msg": "Referenced record does not exist.", "type": "foreign_key"}
    ]


async def test_schema_validator_texts_are_translated(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _russian(
        monkeypatch,
        error__validation_error="Nevernye dannye.",
        issue__value_error="Oshibka znacheniya: {error}",
        issue__naive_datetime="tolko mestnoe vremya",
    )
    error = await _post(api, "ru", {"title": "x", "due": "2026-01-01T00:00:00+05:00"})
    assert error["message"] == "Nevernye dannye."
    assert error["details"][0]["msg"] == "Oshibka znacheniya: tolko mestnoe vremya"
    assert error["details"][0]["type"] == "value_error"


async def test_pydantic_limits_are_translated_with_plurals(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        CATALOGS["ru"],
        "pydantic.string_too_long",
        {
            "one": "Ne bolee {count} simvola",
            "few": "Ne bolee {count} simvolov",
            "many": "Ne bolee {count} simvolov",
            "other": "Ne bolee {count} simvola",
        },
    )
    error = await _post(api, "ru", {"title": "x" * 21})
    assert error["details"][0]["msg"] == "Ne bolee 20 simvolov"
    assert error["details"][0]["type"] == "string_too_long"


async def test_route_issues_are_translated(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _russian(
        monkeypatch,
        issue__foreign_key="Svyazannaya zapis ne sushchestvuet.",
        issue__body_not_json="Telo dolzhno byt JSON.",
    )
    error = await _post(api, "ru", {"title": "x", "team_id": 99})
    assert error["details"][0]["msg"] == "Svyazannaya zapis ne sushchestvuet."
    response = await api.post(f"{BASE}/notes/items", content=b"{}", headers=_headers(api, "ru"))
    assert response.json()["error"]["details"][0]["msg"] == "Telo dolzhno byt JSON."


async def test_action_key_issues_are_translated(
    api: httpx.AsyncClient, tags: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _russian(
        monkeypatch,
        issue__invalid_key="Nevernyy klyuch.",
        issue__duplicate_selection="Kazhdaya zapis vybiraetsya odin raz.",
    )
    url = tags
    response = await api.post(url, json={"pks": ["x"]}, headers=_headers(api, "ru"))
    assert response.json()["error"]["details"] == [
        {"loc": ["pks", 0], "msg": "Nevernyy klyuch.", "type": "value_error"}
    ]
    response = await api.post(url, json={"pks": ["1", "01"]}, headers=_headers(api, "ru"))
    assert response.json()["error"]["details"][0]["msg"] == "Kazhdaya zapis vybiraetsya odin raz."
    response = await api.post(url, json={"pks": ["x"]}, headers=_headers(api, "en"))
    assert response.json()["error"]["details"][0]["msg"] == "Not a valid key."


@pytest.mark.parametrize("admin_options", [{"locales": ("en", "ru"), "max_action_keys": 2}])
async def test_the_key_limit_is_a_plural(
    api: httpx.AsyncClient, tags: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        CATALOGS["ru"],
        "issue.too_many_keys",
        {
            "one": "Ne bolee {count} zapisi.",
            "few": "Ne bolee {count} zapisey.",
            "many": "Ne bolee {count} zapisey.",
            "other": "Ne bolee {count} zapisi.",
        },
    )
    url = tags
    pks = {"pks": ["1", "2", "3"]}
    response = await api.post(url, json=pks, headers=_headers(api, "ru"))
    assert response.json()["error"]["details"][0]["msg"] == "Ne bolee 2 zapisey."
    response = await api.post(url, json=pks, headers=_headers(api, "en"))
    assert response.json()["error"]["details"][0]["msg"] == "At most 2 records per action."
