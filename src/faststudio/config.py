"""Resolved, validated FastStudio settings (private; not public API)."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from types import MappingProxyType

from faststudio._i18n import BUILTIN_LOCALES, localize
from faststudio._i18n.labels import check_localized, require_fallback
from faststudio.exceptions import ConfigurationError
from faststudio.security.secret import resolve_secret_key

logger = logging.getLogger("faststudio")

API_PREFIX = "/api/v1"
MAX_TITLE_LENGTH = 100
#: Longest `Admin(login_notice=...)` text, in characters (ADR-0031 §1).
MAX_NOTICE_LENGTH = 500
MIN_SESSION_MAX_AGE = timedelta(seconds=60)
MAX_PAGE_SIZE_LIMIT = 1000
#: Default and largest allowed `max_list_offset` (rows an OFFSET may skip).
DEFAULT_MAX_LIST_OFFSET = 10_000
MAX_LIST_OFFSET_LIMIT = 10_000_000
#: Default and hard limit of `max_export_rows` (ADR-0022 §7).
DEFAULT_MAX_EXPORT_ROWS = 10_000
MAX_EXPORT_ROWS_LIMIT = 1_000_000
#: Default `max_action_keys`, lowered to `max_page_size` when that is smaller.
DEFAULT_MAX_ACTION_KEYS = 100
_SEGMENT = re.compile(r"[A-Za-z0-9._~-]+")


def normalize_base_url(raw: object) -> str:
    """Validate a mount path and return it without a trailing slash.

    Accepts ``/segment[/segment...]`` where segments use unreserved URL
    characters only. Rejects the root path, empty or dot segments, queries,
    fragments, percent-encoding and absolute URLs. The result is safe to use
    as a cookie ``Path`` and inside ``<base href>``.
    """
    if not isinstance(raw, str):
        msg = f"base_url must be a str, got {type(raw).__name__}."
        raise ConfigurationError(msg)
    path = raw[:-1] if raw.endswith("/") and len(raw) > 1 else raw
    segments = path.split("/")
    valid = (
        path.startswith("/")
        and len(segments) > 1
        and all(_SEGMENT.fullmatch(s) and s not in {".", ".."} for s in segments[1:])
    )
    if not valid:
        msg = (
            f"Invalid base_url {raw!r}: expected a path like '/admin' made of letters, "
            "digits, '.', '_', '~' and '-' (the root path '/' is not allowed)."
        )
        raise ConfigurationError(msg)
    return path


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated configuration shared by all FastStudio components."""

    secret_key: str = field(repr=False)
    #: The `default_locale` text of `Admin(title=...)`.
    title: str
    base_url: str
    session_max_age: timedelta
    secure_cookies: bool
    max_page_size: int
    #: Lists never skip this many rows or more (OFFSET); see query/_params.py.
    max_list_offset: int
    show_powered_by: bool
    #: Sessions also end after this long without a request (ADR-0013); None = off.
    session_idle_timeout: timedelta | None = None
    #: Most records one action request may select (ADR-0015).
    max_action_keys: int = 100
    #: Most rows one export may hold (ADR-0022 §7).
    max_export_rows: int = DEFAULT_MAX_EXPORT_ROWS
    #: Configured locales, in order (ADR-0025 §1); only built-in ones.
    locales: tuple[str, ...] = ("en",)
    #: The locale used when `Accept-Language` matches none of `locales`.
    default_locale: str = "en"
    #: One title per configured locale when `title` was a mapping, else empty (ADR-0025 §5).
    titles: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    #: `Admin(login_notice=...)` per configured locale, resolved; empty without one.
    login_notices: Mapping[str, str] = field(default_factory=lambda: MappingProxyType({}))

    def title_for(self, locale: str) -> str:
        """Return the title in `locale` (the default title for a plain one)."""
        return self.titles.get(locale, self.title)

    @property
    def api_url(self) -> str:
        """Absolute path of the JSON API, e.g. ``/admin/api/v1``."""
        return f"{self.base_url}{API_PREFIX}"


def _require_type(name: str, value: object, expected: type) -> None:
    # bool is a subclass of int; never accept True/False where a number is expected.
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        msg = f"{name} must be {expected.__name__}, got {type(value).__name__}."
        raise ConfigurationError(msg)


def _title_text(option: str, value: object) -> str:
    _require_type(option, value, str)
    clean = str(value).strip()
    if not clean or len(clean) > MAX_TITLE_LENGTH:
        msg = f"{option} must be 1-{MAX_TITLE_LENGTH} characters."
        raise ConfigurationError(msg)
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in clean):
        msg = f"{option} must not contain control or invisible formatting characters."
        raise ConfigurationError(msg)
    return clean


def _title(value: object) -> str | Mapping[str, str]:
    """Check `Admin(title=...)`: a str or a mapping of built-in locale to str (ADR-0025 §5)."""
    return check_localized(value, "title", _title_text, ConfigurationError)


def _notice_text(option: str, value: object) -> str:
    """Check one sign-in notice text: plain, 1-500 characters, line breaks kept (ADR-0031 §1).

    The label rules of `_title_text`, except that line breaks are kept: no other
    control character (Cc), no format character (Cf: bidi controls,
    zero-width characters, the BOM, tags) and no surrogate (Cs).
    """
    if not isinstance(value, str):
        msg = f"{option} must be str, got {type(value).__name__}."
        raise ConfigurationError(msg)
    clean = str.__str__(value).strip()
    if not clean or len(clean) > MAX_NOTICE_LENGTH:
        msg = f"{option} must be 1-{MAX_NOTICE_LENGTH} characters."
        raise ConfigurationError(msg)
    if any(ch != "\n" and unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in clean):
        msg = (
            f"{option} must be plain text: no control characters other than line breaks "
            "and no invisible formatting characters."
        )
        raise ConfigurationError(msg)
    return clean


def _login_notices(value: object, locales: Sequence[str], default_locale: str) -> Mapping[str, str]:
    """Check `Admin(login_notice=...)` and resolve one text per configured locale."""
    if value is None:
        return MappingProxyType({})
    checked = check_localized(value, "login_notice", _notice_text, ConfigurationError)
    require_fallback(checked, "login_notice", default_locale, ConfigurationError)
    return MappingProxyType(
        {locale: localize(checked, locale, default_locale) for locale in locales}
    )


def _duration(name: str, value: object) -> timedelta:
    """Normalize int seconds or a timedelta (never bool) and check the minimum."""
    if isinstance(value, timedelta):
        duration = value
    elif isinstance(value, int) and not isinstance(value, bool):
        try:
            duration = timedelta(seconds=value)
        except OverflowError:
            msg = f"{name} is too large."
            raise ConfigurationError(msg) from None
    else:
        msg = f"{name} must be int seconds or timedelta, got {type(value).__name__}."
        raise ConfigurationError(msg)
    if duration < MIN_SESSION_MAX_AGE:
        msg = f"{name} must be at least {MIN_SESSION_MAX_AGE.total_seconds():.0f} seconds."
        raise ConfigurationError(msg)
    return duration


def _locales(locales: object, default_locale: object) -> tuple[tuple[str, ...], str]:
    """Validate `locales` and `default_locale` (ADR-0025 §1)."""
    if isinstance(locales, str):
        msg = f"locales must be a tuple of locale codes such as ({locales!r},), not a str."
        raise ConfigurationError(msg)
    if not isinstance(locales, Sequence):
        msg = f"locales must be a sequence of locale codes, got {type(locales).__name__}."
        raise ConfigurationError(msg)
    if not locales:
        msg = "locales must name at least one locale."
        raise ConfigurationError(msg)
    allowed = ", ".join(repr(locale) for locale in BUILTIN_LOCALES)
    for locale in locales:
        if not isinstance(locale, str) or locale not in BUILTIN_LOCALES:
            msg = f"Unknown locale {locale!r} in locales; the built-in locales are {allowed}."
            raise ConfigurationError(msg)
    if len(set(locales)) != len(locales):
        msg = "locales must not name a locale more than once."
        raise ConfigurationError(msg)
    resolved = tuple(locales)
    if default_locale is None:
        return resolved, resolved[0]
    if not isinstance(default_locale, str) or default_locale not in resolved:
        msg = f"default_locale must be one of locales {resolved!r}, got {default_locale!r}."
        raise ConfigurationError(msg)
    return resolved, default_locale


def resolve_settings(
    *,
    secret_key: str | None,
    title: str | Mapping[str, str],
    base_url: str,
    session_max_age: int | timedelta,
    secure_cookies: bool,
    max_page_size: int,
    max_list_offset: int,
    show_powered_by: bool,
    session_idle_timeout: int | timedelta | None = None,
    max_action_keys: int | None = None,
    max_export_rows: int = DEFAULT_MAX_EXPORT_ROWS,
    locales: Sequence[str] = ("en",),
    default_locale: str | None = None,
    login_notice: str | Mapping[str, str] | None = None,
) -> Settings:
    """Validate raw options and return :class:`Settings`.

    Raises:
        ConfigurationError: on any invalid option, including wrong types.

    """
    checked_title = _title(title)
    max_age = _duration("session_max_age", session_max_age)
    idle = (
        None
        if session_idle_timeout is None
        else _duration("session_idle_timeout", session_idle_timeout)
    )
    _require_type("secure_cookies", secure_cookies, bool)
    _require_type("max_page_size", max_page_size, int)
    _require_type("max_list_offset", max_list_offset, int)
    _require_type("show_powered_by", show_powered_by, bool)
    if idle is not None and idle > max_age:
        msg = "session_idle_timeout must not exceed session_max_age."
        raise ConfigurationError(msg)
    if not 1 <= max_page_size <= MAX_PAGE_SIZE_LIMIT:
        msg = f"max_page_size must be between 1 and {MAX_PAGE_SIZE_LIMIT}."
        raise ConfigurationError(msg)
    if not 1 <= max_list_offset <= MAX_LIST_OFFSET_LIMIT:
        msg = f"max_list_offset must be between 1 and {MAX_LIST_OFFSET_LIMIT}."
        raise ConfigurationError(msg)
    if max_action_keys is None:
        action_keys = min(DEFAULT_MAX_ACTION_KEYS, max_page_size)
    else:
        _require_type("max_action_keys", max_action_keys, int)
        if not 1 <= max_action_keys <= max_page_size:
            msg = "max_action_keys must be between 1 and max_page_size."
            raise ConfigurationError(msg)
        action_keys = max_action_keys
    _require_type("max_export_rows", max_export_rows, int)
    if not 1 <= max_export_rows <= MAX_EXPORT_ROWS_LIMIT:
        msg = f"max_export_rows must be between 1 and {MAX_EXPORT_ROWS_LIMIT:,}."
        raise ConfigurationError(msg)
    resolved_locales, resolved_default = _locales(locales, default_locale)
    require_fallback(checked_title, "title", resolved_default, ConfigurationError)
    notices = _login_notices(login_notice, resolved_locales, resolved_default)
    titles = (
        {}
        if isinstance(checked_title, str)
        else {loc: localize(checked_title, loc, resolved_default) for loc in resolved_locales}
    )
    settings = Settings(
        secret_key=resolve_secret_key(secret_key),
        title=localize(checked_title, resolved_default, resolved_default),
        titles=MappingProxyType(titles),
        base_url=normalize_base_url(base_url),
        session_max_age=max_age,
        session_idle_timeout=idle,
        secure_cookies=secure_cookies,
        max_page_size=max_page_size,
        max_list_offset=max_list_offset,
        show_powered_by=show_powered_by,
        max_action_keys=action_keys,
        max_export_rows=max_export_rows,
        locales=resolved_locales,
        default_locale=resolved_default,
        login_notices=notices,
    )
    if not secure_cookies:
        logger.warning(
            "FastStudio is running with secure_cookies=False: session cookies will be sent "
            "over plain HTTP. Never use this in production."
        )
    return settings
