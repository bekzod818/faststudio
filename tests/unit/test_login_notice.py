"""`Admin(login_notice=...)`: host text on the sign-in page (ADR-0031 §1, #135)."""

from __future__ import annotations

import json
import re
import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from faststudio import Admin, ConfigurationError
from faststudio._spa import render_index
from faststudio.config import Settings, resolve_settings
from tests._stubs import StubAuthBackend

TEMPLATE = (
    '<!doctype html><html lang="en"><head><!-- faststudio:head --><title>FastStudio</title>'
    "</head><body></body></html>"
)


def _resolve(**overrides: Any) -> Settings:
    kwargs: dict[str, Any] = {
        "secret_key": secrets.token_urlsafe(48),
        "title": "FastStudio",
        "base_url": "/admin",
        "session_max_age": 3600,
        "secure_cookies": True,
        "max_page_size": 100,
        "max_list_offset": 10_000,
        "show_powered_by": True,
    }
    kwargs.update(overrides)
    return resolve_settings(**kwargs)


def _config(rendered: str) -> dict[str, Any]:
    match = re.search(r'<script type="application/json" id="fs-config">(.*?)</script>', rendered)
    assert match is not None
    config: dict[str, Any] = json.loads(match[1])
    return config


# ------------------------------------------------------------------ allowed


def test_no_notice_by_default() -> None:
    assert _resolve().login_notices == {}


def test_a_plain_notice_is_used_in_every_locale() -> None:
    settings = _resolve(login_notice="Demo: viewer / pass", locales=("en", "ru", "uz"))
    assert dict(settings.login_notices) == dict.fromkeys(("en", "ru", "uz"), "Demo: viewer / pass")


def test_line_breaks_are_kept() -> None:
    settings = _resolve(login_notice="Line one\nLine two")
    assert settings.login_notices["en"] == "Line one\nLine two"


@pytest.mark.parametrize("length", [1, 500])
def test_length_bounds_are_accepted(length: int) -> None:
    assert len(_resolve(login_notice="x" * length).login_notices["en"]) == length


def test_a_mapping_falls_back_to_the_default_locale_then_english() -> None:
    settings = _resolve(
        login_notice={"en": "English", "ru": "Русский"},
        locales=("en", "ru", "uz"),
        default_locale="ru",
    )
    assert dict(settings.login_notices) == {"en": "English", "ru": "Русский", "uz": "Русский"}


def test_a_mapping_falls_back_to_english_without_a_default_text() -> None:
    settings = _resolve(login_notice={"en": "English"}, locales=("uz", "en"), default_locale="uz")
    assert dict(settings.login_notices) == {"uz": "English", "en": "English"}


def test_keys_of_unconfigured_locales_are_ignored() -> None:
    settings = _resolve(login_notice={"en": "English", "uz": "Uzbek"})
    assert dict(settings.login_notices) == {"en": "English"}


# ------------------------------------------------------------------ refused


@pytest.mark.parametrize(
    "notice",
    [
        "",
        "   ",
        "x" * 501,
        "tab\there",
        "carriage\rreturn",
        "nul\x00",
        "escape\x1b[31m",
        "c1\x85control",
        "zero\u200bwidth",
        "bidi\u202eoverride",
        "isolate\u2066x",
        "bom\ufeff",
        "tag\U000e0041",
        "soft\u00adhyphen",
        "lone\ud800surrogate",
    ],
)
def test_bad_text_is_refused(notice: str) -> None:
    with pytest.raises(ConfigurationError, match="login_notice"):
        _resolve(login_notice=notice)


@pytest.mark.parametrize("notice", [b"bytes", 1, ["a"], ("a",), object()])
def test_a_non_text_notice_is_refused(notice: object) -> None:
    with pytest.raises(ConfigurationError, match="login_notice"):
        _resolve(login_notice=notice)


@pytest.mark.parametrize(
    "notice",
    [
        {},
        {"fr": "Bonjour"},
        {"en": ""},
        {"en": "ok", "ru": "\u200b"},
        {"en": 1},
        {1: "x"},
    ],
)
def test_bad_mappings_are_refused(notice: object) -> None:
    with pytest.raises(ConfigurationError, match="login_notice"):
        _resolve(login_notice=notice)


def test_a_mapping_needs_a_default_or_english_text() -> None:
    with pytest.raises(ConfigurationError, match=r"login_notice needs a text for 'uz' or 'en'"):
        _resolve(login_notice={"ru": "Только русский"}, locales=("uz", "ru"))


def test_admin_refuses_a_bad_notice_at_startup(secret_key: str) -> None:
    with pytest.raises(ConfigurationError, match="login_notice"):
        Admin(
            FastAPI(),
            engine=_engine(),
            auth_backend=StubAuthBackend(),
            secret_key=secret_key,
            login_notice="bad\u202e",
        )


def _engine() -> Any:
    from sqlalchemy.ext.asyncio import create_async_engine  # noqa: PLC0415

    return create_async_engine("sqlite+aiosqlite://")


# ------------------------------------------------------------------ delivery


def test_the_config_block_carries_one_text_per_locale() -> None:
    rendered = render_index(
        TEMPLATE,
        admin_root="/admin",
        title="FastStudio",
        max_list_offset=10_000,
        locale="ru",
        locales=("en", "ru"),
        login_notice={"en": "Hello", "ru": "Привет"},
    )
    assert _config(rendered)["login_notice"] == {"en": "Hello", "ru": "Привет"}


def test_the_config_block_has_no_notice_key_without_one() -> None:
    rendered = render_index(TEMPLATE, admin_root="/admin", title="t", max_list_offset=1)
    assert "login_notice" not in _config(rendered)


def test_markup_in_a_notice_stays_escaped_in_the_config_block() -> None:
    notice = "</script><script>alert(1)</script> & <b>bold</b>"
    rendered = render_index(
        TEMPLATE,
        admin_root="/admin",
        title="t",
        max_list_offset=1,
        login_notice={"en": notice},
    )
    block = rendered.split('id="fs-config">', 1)[1].split("</script>", 1)[0]
    assert "<" not in block
    assert ">" not in block
    assert "&" not in block.replace("\\u0026", "")
    assert _config(rendered)["login_notice"] == {"en": notice}


async def test_the_sign_in_page_shows_the_notice_in_the_negotiated_locale(
    secret_key: str, static_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx  # noqa: PLC0415

    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    app = FastAPI()
    Admin(
        app,
        engine=_engine(),
        auth_backend=StubAuthBackend(),
        secret_key=secret_key,
        locales=("en", "ru"),
        login_notice={"en": "Data resets every 30 minutes.", "ru": "Данные сбрасываются."},
    )
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as client:
        page = await client.get("/admin/login", headers={"accept-language": "ru"})
    assert page.status_code == 200
    config = _config(page.text)
    assert config["locale"] == "ru"
    assert config["login_notice"] == {
        "en": "Data resets every 30 minutes.",
        "ru": "Данные сбрасываются.",
    }


@pytest.fixture
def static_dir(tmp_path: Path) -> Path:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(TEMPLATE, encoding="utf-8")
    return static
