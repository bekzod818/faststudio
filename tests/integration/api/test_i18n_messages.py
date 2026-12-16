"""FastStudio's own issue texts are `_i18n.Text`, translated per request (ADR-0025 §4).

`uz` and `ru` are English copies until M53, so these tests replace single
catalog entries to see the lookup; English output must stay byte-identical.
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import httpx
import pytest

from faststudio import Admin, ModelAdmin
from faststudio._i18n import CATALOGS
from faststudio.actions import action
from tests.factories.models import Tag

BASE = "/admin/api/v1/models"


@pytest.fixture
def admin_options() -> dict[str, Any]:
    return {"locales": ("en", "uz", "ru"), "title": {"en": "Studio", "ru": "Studiya"}}


@action(label={"en": "Pin", "ru": "Zakrepit"}, permission="edit", confirm={"en": "Pin them?"})
async def pin(request: object, session: object, objects: list[Any]) -> str:
    del request, session
    return f"{len(objects)} pinned"


class TagAdmin(ModelAdmin, model=Tag):
    name = MappingProxyType({"en": "Tag", "ru": "Metka"})
    name_plural = MappingProxyType({"en": "Tags", "ru": "Metki"})
    column_labels = MappingProxyType({"label": {"en": "Text", "ru": "Nadpis"}})
    actions = ("delete_selected", pin)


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


# --------------------------------------------------------------------------- part B: labels


def _tags(meta: dict[str, Any]) -> dict[str, Any]:
    found: dict[str, Any] = next(m for m in meta["models"] if m["identity"] == "tags")
    return found


async def test_meta_is_in_the_request_locale(
    api: httpx.AsyncClient, tags: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    del tags
    _russian(
        monkeypatch,
        action__delete_selected__label="Udalit vybrannye",
        action__delete_selected__confirm="Udalit?",
    )
    meta = (await api.get("/admin/api/v1/meta", headers={"accept-language": "ru"})).json()
    assert meta["title"] == "Studiya"
    found = _tags(meta)
    assert (found["name"], found["name_plural"]) == ("Metka", "Metki")
    assert next(f for f in found["fields"] if f["name"] == "label")["label"] == "Nadpis"
    assert [(a["label"], a["confirm"]) for a in found["actions"]] == [
        ("Udalit vybrannye", "Udalit?"),
        ("Zakrepit", "Pin them?"),
    ]
    english = _tags((await api.get("/admin/api/v1/meta", headers={"accept-language": "en"})).json())
    assert (english["name"], english["name_plural"]) == ("Tag", "Tags")
    assert [(a["label"], a["confirm"]) for a in english["actions"]] == [
        ("Delete selected", "Delete the selected records? This cannot be undone."),
        ("Pin", "Pin them?"),
    ]
    uzbek = (await api.get("/admin/api/v1/meta", headers={"accept-language": "uz"})).json()
    assert uzbek["title"] == "Studio"  # default locale, then en
    assert _tags(uzbek)["name"] == "Tag"


async def test_delete_selected_reports_a_count(
    api: httpx.AsyncClient, tags: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(
        CATALOGS["ru"],
        "action.delete_selected.result",
        {
            category: f"Udaleno ({category}): {{count}}"
            for category in ("one", "few", "many", "other")
        },
    )
    pks = []
    for label in ("a", "b", "c"):
        created = await api.post(
            f"{BASE}/tags/items", json={"label": label}, headers=_headers(api, "en")
        )
        assert created.status_code == 201, created.text
        pks.append(created.json()["pk"])
    english = await api.post(tags, json={"pks": pks[:1]}, headers=_headers(api, "en"))
    assert english.json() == {"message": "Deleted: 1", "count": 1}
    russian = await api.post(tags, json={"pks": pks[1:]}, headers=_headers(api, "ru"))
    assert russian.json() == {"message": "Udaleno (few): 2", "count": 2}


async def test_query_messages_are_translated(
    api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _russian(monkeypatch, query__unknown_parameter="Neizvestnyy parametr.")
    url = f"{BASE}/notes/items"
    russian = await api.get(url, params={"bogus": "1"}, headers={"accept-language": "ru"})
    assert russian.status_code == 400
    assert russian.json()["error"]["message"] == "Neizvestnyy parametr."
    english = await api.get(url, params={"bogus": "1"}, headers={"accept-language": "en"})
    assert english.json()["error"]["message"] == "Unknown query parameter."
