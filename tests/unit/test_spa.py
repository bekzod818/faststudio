"""Unit tests for SPA serving helpers (`faststudio._spa`)."""

from __future__ import annotations

import json
import re
import secrets
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request
from starlette.types import Message, Scope

from faststudio import FastStudioError
from faststudio._i18n import LOCALE_KEY
from faststudio._spa import (
    ADMIN_ROOT_KEY,
    AdminRootRecorder,
    SpaSite,
    render_index,
    validate_template,
)
from faststudio.config import Settings, resolve_settings
from faststudio.schemas.contract import SpaConfig

TEMPLATE = '<html lang="en"><head><!-- faststudio:head --><title>x</title></head></html>'


def _settings(**options: Any) -> Settings:
    return resolve_settings(
        secret_key=secrets.token_urlsafe(48),
        title="T",
        base_url="/admin",
        session_max_age=timedelta(hours=1),
        secure_cookies=True,
        max_page_size=100,
        max_list_offset=10_000,
        show_powered_by=True,
        **options,
    )


@pytest.mark.parametrize(
    ("scope", "expected"),
    [
        ({"path": "/admin/models", "root_path": "/admin"}, "models"),
        ({"path": "/models", "root_path": ""}, "models"),
        ({"path": "/x/y", "root_path": "/other"}, "x/y"),
        ({"path": "/admin/assets/a.js", ADMIN_ROOT_KEY: "/admin"}, "assets/a.js"),
    ],
)
def test_route_path(tmp_path: Path, scope: dict[str, str], expected: str) -> None:
    request = Request({"type": "http", "headers": [], **scope})
    assert SpaSite(tmp_path, _settings()).route_path(request) == expected


def test_render_index_escapes_admin_root() -> None:
    html = render_index(TEMPLATE, admin_root='/a"b', title="T", max_list_offset=50)
    assert '<base href="/a&quot;b/">' in html


def test_rendered_cache_is_bounded(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    site = SpaSite(tmp_path, _settings())
    for i in range(40):
        site.index_for(f"/p{i}/admin", "en")
    assert len(site._rendered) == 16
    assert '<base href="/p39/admin/">' in site.index_for("/p39/admin", "en")


def test_rendered_cache_is_bounded_per_locale(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    site = SpaSite(tmp_path, _settings(locales=("en", "uz", "ru")))
    for i in range(40):
        for locale in ("en", "uz", "ru"):
            site.index_for(f"/p{i}/admin", locale)
    assert len(site._rendered) == 48
    assert {locale for _, locale in site._rendered} == {"en", "uz", "ru"}


def test_only_configured_locales_are_cache_keys(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    site = SpaSite(tmp_path, _settings(locales=("en", "ru"), default_locale="ru"))
    html = site.index_for("/admin", "fr-FR")
    assert '<html lang="ru">' in html
    assert set(site._rendered) == {("/admin", "ru")}


def _config(html: str) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', html)
    assert found is not None
    config: dict[str, Any] = json.loads(found.group(1))
    return config


def test_the_shell_names_its_locale(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    site = SpaSite(tmp_path, _settings(locales=("en", "uz", "ru")))
    html = site.index_for("/admin", "uz")
    assert html.startswith('<html lang="uz"><head>')
    config = _config(html)
    assert (config["locale"], config["locales"], config["titles"]) == ("uz", ["en", "uz", "ru"], {})


def test_a_single_locale_shell_has_the_defaults(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    html = SpaSite(tmp_path, _settings()).index_for("/admin", "en")
    assert '<html lang="en">' in html
    config = _config(html)
    assert (config["locale"], config["locales"], config["titles"]) == ("en", ["en"], {})


def test_spa_config_defaults() -> None:
    config = SpaConfig(
        schema_version="1", base_url="/admin", api_url="/admin/api/v1", title="T", max_list_offset=1
    )
    assert (config.locale, config.locales, config.titles) == ("en", ["en"], {})


def test_the_doctype_may_precede_the_html_element() -> None:
    template = '\n<!DOCTYPE html>\n<html lang="en">\n<head><!-- faststudio:head --><title>x</title>'
    html = render_index(
        template, admin_root="/admin", title="T", max_list_offset=5, locale="uz", locales=("uz",)
    )
    assert html.startswith('\n<!DOCTYPE html>\n<html lang="uz">\n<head>')


def test_only_the_html_element_is_rewritten() -> None:
    template = (
        '<html lang="en"><head><!-- faststudio:head --><title>x</title></head>'
        '<body><p lang="en">x</p><!-- <html lang="en"> --></body></html>'
    )
    html = render_index(
        template, admin_root="/admin", title="T", max_list_offset=5, locale="ru", locales=("ru",)
    )
    assert html.count('<html lang="ru">') == 1
    assert '<p lang="en">' in html
    assert '<!-- <html lang="en"> -->' in html


@pytest.mark.parametrize(
    "template",
    [
        "<!-- faststudio:head --><title>x</title>",
        "<html><!-- faststudio:head --></html>",
        "<HTML LANG='en'><!-- faststudio:head --></HTML>",
        '<html class="x" lang="en"><!-- faststudio:head --></html>',
    ],
)
def test_a_template_without_the_html_lang_element_fails(template: str) -> None:
    with pytest.raises(FastStudioError, match="html lang"):
        validate_template(template)


def test_the_fallback_renders_the_request_locale(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(TEMPLATE)
    site = SpaSite(tmp_path, _settings(locales=("en", "ru")))
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "headers": [],
            "path": "/admin/models",
            ADMIN_ROOT_KEY: "/admin",
            LOCALE_KEY: "ru",
        }
    )
    response = site.fallback(request)
    assert response is not None
    assert b'<html lang="ru">' in response.body


def test_index_for_without_template_raises(tmp_path: Path) -> None:
    with pytest.raises(FastStudioError, match="not built"):
        SpaSite(tmp_path, _settings()).index_for("/admin", "en")


async def test_root_recorder_ignores_non_http_scopes() -> None:
    seen: list[str] = []

    async def inner(scope: Scope, receive: object, send: object) -> None:
        seen.append(scope["type"])

    async def receive() -> Message:
        return {"type": "lifespan.startup"}

    async def send(message: Message) -> None:
        return None

    scope: Scope = {"type": "lifespan"}
    await AdminRootRecorder(inner)(scope, receive, send)
    assert seen == ["lifespan"]
    assert ADMIN_ROOT_KEY not in scope
