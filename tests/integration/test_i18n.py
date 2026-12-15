"""Locale negotiation over HTTP: the shell, headers and error texts (ADR-0025 §2-4, T13a)."""

from __future__ import annotations

import json
import re
from typing import Any

import httpx
import pytest

from faststudio import ConfigurationError
from faststudio._i18n import CATALOGS
from tests.integration.conftest import AdminFactory, csrf_headers

THREE = ("en", "uz", "ru")


def _config(page: httpx.Response) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', page.text)
    assert found is not None
    config: dict[str, Any] = json.loads(found.group(1))
    return config


def _vary(response: httpx.Response) -> list[str]:
    return [
        token.strip().lower()
        for value in response.headers.get_list("vary")
        for token in value.split(",")
    ]


async def test_one_locale_is_the_v0_5_output(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin()
    page = await client.get("/admin/", headers={"accept-language": "ru-RU,ru;q=0.9"})
    assert '<html lang="en">' in page.text
    assert "accept-language" not in _vary(page)
    assert "content-language" not in page.headers
    config = _config(page)
    assert (config["locale"], config["locales"], config["titles"]) == ("en", ["en"], {})


async def test_the_shell_follows_accept_language(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(locales=THREE)
    page = await client.get("/admin/models/x", headers={"accept-language": "ru-RU,en;q=0.5"})
    assert page.status_code == 200
    assert '<html lang="ru">' in page.text
    assert "accept-language" in _vary(page)
    assert page.headers["content-language"] == "ru"
    config = _config(page)
    assert (config["locale"], config["locales"], config["titles"]) == ("ru", list(THREE), {})


async def test_without_a_match_the_default_locale_is_used(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(locales=THREE, default_locale="uz")
    page = await client.get("/admin/", headers={"accept-language": "fr"})
    assert '<html lang="uz">' in page.text
    assert page.headers["content-language"] == "uz"
    page = await client.get("/admin/")
    assert page.headers["content-language"] == "uz"


async def test_a_single_non_english_locale(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(locales=("ru",))
    page = await client.get("/admin/", headers={"accept-language": "en"})
    assert '<html lang="ru">' in page.text
    assert "content-language" not in page.headers
    assert _config(page)["locales"] == ["ru"]


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [
        ("GET", "/admin/api/v1/nope", 404),
        ("GET", "/admin/api/v1/auth/me", 401),
        ("POST", "/admin/", 405),
        ("GET", "/admin", 307),
    ],
)
async def test_api_errors_and_the_redirect_carry_the_headers(
    make_admin: AdminFactory, client: httpx.AsyncClient, method: str, path: str, status: int
) -> None:
    make_admin(locales=THREE)
    response = await client.request(method, path, headers={"accept-language": "uz"})
    assert response.status_code == status
    assert "accept-language" in _vary(response)
    assert response.headers["content-language"] == "uz"


async def test_assets_carry_neither_header(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(locales=THREE)
    for path in ("/admin/assets/app.js", "/admin/assets/missing.js"):
        response = await client.get(path, headers={"accept-language": "ru"})
        assert "accept-language" not in _vary(response)
        assert "content-language" not in response.headers


async def test_a_500_carries_the_headers_and_the_translated_text(
    make_admin: AdminFactory, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = make_admin(locales=THREE)

    async def boom() -> None:
        raise RuntimeError

    admin._sub_app.add_api_route("/api/v1/_boom", boom)
    monkeypatch.setitem(CATALOGS["ru"], "error.internal_error", "Vnutrennyaya oshibka servera.")
    response = await client.get("/admin/api/v1/_boom", headers={"accept-language": "ru"})
    assert response.status_code == 500
    assert response.headers["content-language"] == "ru"
    assert response.json()["error"]["message"] == "Vnutrennyaya oshibka servera."


async def test_error_messages_follow_the_locale(
    make_admin: AdminFactory, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_admin(locales=THREE)
    monkeypatch.setitem(CATALOGS["ru"], "error.not_found", "Ne naydeno.")
    russian = await client.get("/admin/api/v1/nope", headers={"accept-language": "ru"})
    assert russian.json()["error"] == {
        "code": "not_found",
        "message": "Ne naydeno.",
        "details": None,
    }
    english = await client.get("/admin/api/v1/nope", headers={"accept-language": "en"})
    assert english.json()["error"]["message"] == "Not found."
    uzbek = await client.get("/admin/api/v1/nope", headers={"accept-language": "uz"})
    assert uzbek.json()["error"]["message"] == "Not found."  # uz is an English copy until M53


async def test_csrf_and_origin_refusals_are_translated(
    make_admin: AdminFactory, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_admin(locales=THREE)
    monkeypatch.setitem(CATALOGS["ru"], "error.csrf_failed", "Oshibka CSRF.")
    monkeypatch.setitem(CATALOGS["ru"], "error.cross_origin", "Chuzhoy istochnik.")
    login = {"username": "a", "password": "b"}
    response = await client.post(
        "/admin/api/v1/auth/login", json=login, headers={"accept-language": "ru"}
    )
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "Oshibka CSRF."
    assert response.headers["content-language"] == "ru"
    headers = await csrf_headers(client)
    response = await client.post(
        "/admin/api/v1/auth/login",
        json=login,
        headers={**headers, "origin": "https://evil.example", "accept-language": "ru"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["message"] == "Chuzhoy istochnik."


async def test_pydantic_messages_stay_english_in_english(
    make_admin: AdminFactory, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_admin(locales=THREE)
    monkeypatch.setitem(CATALOGS["en"], "pydantic.missing", "CHANGED")
    monkeypatch.setitem(CATALOGS["ru"], "pydantic.missing", "Obyazatelnoe pole")
    headers = await csrf_headers(client)
    english = await client.post(
        "/admin/api/v1/auth/login",
        json={"username": "a"},
        headers={**headers, "accept-language": "en"},
    )
    assert english.status_code == 422
    issue = english.json()["error"]["details"][0]
    assert issue == {"loc": ["body", "password"], "msg": "Field required", "type": "missing"}
    russian = await client.post(
        "/admin/api/v1/auth/login",
        json={"username": "a"},
        headers={**headers, "accept-language": "ru"},
    )
    issue = russian.json()["error"]["details"][0]
    assert issue == {"loc": ["body", "password"], "msg": "Obyazatelnoe pole", "type": "missing"}
    assert "ctx" not in russian.text


def test_invalid_locales_fail_at_startup(make_admin: AdminFactory) -> None:
    with pytest.raises(ConfigurationError, match="tuple"):
        make_admin(locales="ru")
    with pytest.raises(ConfigurationError, match="default_locale"):
        make_admin(locales=("en", "ru"), default_locale="uz")


async def test_a_title_mapping_fills_the_shell_titles(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(locales=("en", "ru"), title={"en": "Shop", "ru": "Magazin", "uz": "Dokon"})
    page = await client.get("/admin/", headers={"accept-language": "ru"})
    config = _config(page)
    assert config["titles"] == {"en": "Shop", "ru": "Magazin"}  # uz is not configured
    assert config["title"] == "Magazin"
    assert "<title>Magazin</title>" in page.text
    english = await client.get("/admin/", headers={"accept-language": "en"})
    assert _config(english)["title"] == "Shop"
    assert "<title>Shop</title>" in english.text
