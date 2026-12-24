import secrets
from datetime import timedelta
from typing import Any

import pytest

from faststudio import ConfigurationError
from faststudio.config import Settings, normalize_base_url, resolve_settings


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("/admin", "/admin"),
        ("/admin/", "/admin"),
        ("/back-office/studio", "/back-office/studio"),
        ("/a_b.c~d", "/a_b.c~d"),
    ],
)
def test_base_url_normalized(raw: str, expected: str) -> None:
    assert normalize_base_url(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "/",
        "admin",
        "//admin",
        "/\\evil.example",
        "/admin//x",
        "/admin/../x",
        "/./admin",
        "/admin?x=1",
        "/admin#x",
        "/ad min",
        "/admin\n",
        "/admin;x",
        "/admin/<script>",
        "http://evil.example/admin",
        "/%61dmin",
        "/\N{CYRILLIC SMALL LETTER A}dmin",
    ],
)
def test_invalid_base_url_rejected(raw: str) -> None:
    with pytest.raises(ConfigurationError, match="base_url"):
        normalize_base_url(raw)


@pytest.mark.parametrize("raw", [None, b"/admin", 1])
def test_non_str_base_url_rejected(raw: object) -> None:
    with pytest.raises(ConfigurationError, match="base_url must be a str"):
        normalize_base_url(raw)


def _resolve(**overrides: Any) -> Settings:
    kwargs: dict[str, Any] = {
        "secret_key": secrets.token_urlsafe(48),
        "title": "FastStudio",
        "base_url": "/admin",
        "session_max_age": timedelta(hours=8),
        "secure_cookies": True,
        "max_page_size": 100,
        "max_list_offset": 10_000,
        "show_powered_by": True,
    }
    kwargs.update(overrides)
    return resolve_settings(**kwargs)


def test_settings_resolved() -> None:
    settings = _resolve(
        title="  My Admin  ",
        base_url="/studio/",
        session_max_age=timedelta(hours=1),
        max_page_size=50,
        show_powered_by=False,
    )
    assert settings.title == "My Admin"
    assert settings.base_url == "/studio"
    assert settings.api_url == "/studio/api/v1"
    assert settings.session_max_age == timedelta(hours=1)
    assert settings.max_page_size == 50
    assert settings.secure_cookies is True
    assert settings.show_powered_by is False


def test_secret_not_in_repr() -> None:
    key = secrets.token_urlsafe(48)
    settings = _resolve(secret_key=key)
    assert key not in repr(settings)
    assert settings.secret_key == key


@pytest.mark.parametrize(
    "title", ["", "   ", "x" * 101, "Admin\x00", "Ad\u202emin", "tab\tbed", "Ad\ud800min"]
)
def test_invalid_title(title: str) -> None:
    with pytest.raises(ConfigurationError, match="title"):
        _resolve(title=title)


@pytest.mark.parametrize("age", [timedelta(0), timedelta(seconds=-1), timedelta(seconds=59)])
def test_invalid_session_max_age(age: timedelta) -> None:
    with pytest.raises(ConfigurationError, match="session_max_age"):
        _resolve(session_max_age=age)


@pytest.mark.parametrize("age", [3600, timedelta(hours=1)])
def test_session_max_age_accepts_int_seconds_or_timedelta(age: int | timedelta) -> None:
    assert _resolve(session_max_age=age).session_max_age == timedelta(hours=1)


def test_invalid_int_session_max_age() -> None:
    with pytest.raises(ConfigurationError, match="session_max_age must be at least 60 seconds"):
        _resolve(session_max_age=59)


def test_idle_timeout_is_off_by_default() -> None:
    assert _resolve().session_idle_timeout is None


@pytest.mark.parametrize("timeout", [60, 1800, timedelta(minutes=30), timedelta(hours=8)])
def test_idle_timeout_accepted(timeout: int | timedelta) -> None:
    resolved = _resolve(session_idle_timeout=timeout).session_idle_timeout
    expected = timeout if isinstance(timeout, timedelta) else timedelta(seconds=timeout)
    assert resolved == expected


@pytest.mark.parametrize(
    ("timeout", "message"),
    [
        (59, "session_idle_timeout must be at least 60 seconds"),
        (timedelta(0), "session_idle_timeout must be at least 60 seconds"),
        (8 * 3600 + 1, "session_idle_timeout must not exceed session_max_age"),
        (timedelta(hours=9), "session_idle_timeout must not exceed session_max_age"),
        (10**15, "session_idle_timeout is too large"),
    ],
)
def test_invalid_idle_timeout(timeout: int | timedelta, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _resolve(session_idle_timeout=timeout)


@pytest.mark.parametrize("size", [0, -5, 1001])
def test_invalid_max_page_size(size: int) -> None:
    with pytest.raises(ConfigurationError, match="max_page_size"):
        _resolve(max_page_size=size)


@pytest.mark.parametrize("offset", [1, 10_000, 10_000_000])
def test_max_list_offset_bounds_accepted(offset: int) -> None:
    assert _resolve(max_list_offset=offset).max_list_offset == offset


@pytest.mark.parametrize("offset", [0, -1, 10_000_001])
def test_invalid_max_list_offset(offset: int) -> None:
    with pytest.raises(ConfigurationError, match="max_list_offset must be between 1 and 10000000"):
        _resolve(max_list_offset=offset)


@pytest.mark.parametrize(
    ("option", "value", "message"),
    [
        ("max_list_offset", "10000", "max_list_offset must be int"),
        ("max_list_offset", True, "max_list_offset must be int"),
        ("title", None, "title must be str"),
        ("title", 1, "title must be str"),
        ("session_max_age", True, "session_max_age must be int seconds or timedelta"),
        ("session_max_age", 3600.0, "session_max_age must be int seconds or timedelta"),
        ("session_max_age", "3600", "session_max_age must be int seconds or timedelta"),
        ("session_idle_timeout", True, "session_idle_timeout must be int seconds or timedelta"),
        ("session_idle_timeout", "600", "session_idle_timeout must be int seconds or timedelta"),
        ("max_page_size", "100", "max_page_size must be int"),
        ("max_page_size", True, "max_page_size must be int"),
        ("max_page_size", 10.0, "max_page_size must be int"),
        ("secure_cookies", "yes", "secure_cookies must be bool"),
        ("secure_cookies", 1, "secure_cookies must be bool"),
        ("show_powered_by", None, "show_powered_by must be bool"),
        ("secret_key", b"x" * 48, "secret key must be a str"),
        ("base_url", None, "base_url must be a str"),
    ],
)
def test_wrong_option_types_raise_configuration_error(
    option: str, value: object, message: str
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _resolve(**{option: value})


def test_insecure_cookies_log_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="faststudio"):
        _resolve(secure_cookies=False)
    assert any("secure_cookies=False" in r.getMessage() for r in caplog.records)
    assert all(r.name.startswith("faststudio") for r in caplog.records)


def test_no_insecure_warning_when_startup_fails(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="faststudio"), pytest.raises(ConfigurationError):
        _resolve(secure_cookies=False, secret_key="short")
    assert caplog.records == []


def test_secure_cookies_no_warning(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("WARNING", logger="faststudio"):
        _resolve(secure_cookies=True)
    assert caplog.records == []


# --------------------------------------------------------------------------- locales (ADR-0025 §1)


def test_locales_default_to_english() -> None:
    settings = _resolve()
    assert settings.locales == ("en",)
    assert settings.default_locale == "en"


@pytest.mark.parametrize(
    ("locales", "default", "expected"),
    [
        (("en", "uz", "ru"), None, (("en", "uz", "ru"), "en")),
        (["ru", "en"], None, (("ru", "en"), "ru")),
        (("en", "uz", "ru"), "uz", (("en", "uz", "ru"), "uz")),
        (("ru",), "ru", (("ru",), "ru")),
    ],
)
def test_locales_accepted(
    locales: Any, default: str | None, expected: tuple[tuple[str, ...], str]
) -> None:
    settings = _resolve(locales=locales, default_locale=default)
    assert (settings.locales, settings.default_locale) == expected


@pytest.mark.parametrize(
    ("locales", "default", "message"),
    [
        ("en", None, "tuple"),
        ("ru", "ru", "tuple"),
        ((), None, "at least one"),
        ([], None, "at least one"),
        (("en", "en"), None, "more than once"),
        (("en", "fr"), None, "'fr'"),
        (("EN",), None, "'EN'"),
        (("uz-Cyrl",), None, "'uz-Cyrl'"),
        (("en", None), None, "None"),
        (("en", b"ru"), None, "b'ru'"),
        ({"en", "ru"}, None, "sequence"),
        (None, None, "sequence"),
        (("en", "ru"), "uz", "default_locale"),
        (("en", "ru"), "EN", "default_locale"),
        (("en", "ru"), 1, "default_locale"),
    ],
)
def test_invalid_locales(locales: Any, default: Any, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _resolve(locales=locales, default_locale=default)
