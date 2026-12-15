"""Checks and resolution of `LocalizedText` options (ADR-0025 §5).

Shape (`check_localized`) is checked where an option is declared; the
default-or-English rule (`require_fallback`) once the admin's locales are
known; `resolve_label` then fixes one text per configured locale.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from types import MappingProxyType

from faststudio._i18n.text import BUILTIN_LOCALES, Label, localize

#: `check(option, value) -> cleaned str`, raising for a value a plain option refuses.
Check = Callable[[str, object], str]
#: Builds the error for a message (adds the option owner's name, e.g. the ModelAdmin).
Fail = Callable[[str], Exception]
_ALLOWED = ", ".join(repr(locale) for locale in BUILTIN_LOCALES)


def check_localized(
    value: object, option: str, check: Check, fail: Fail
) -> str | Mapping[str, str]:
    """Return a checked `str`, or a read-only mapping of built-in locale -> checked text.

    Anything but a mapping goes to `check`, which refuses non-strings with the
    option's usual message. Each text passes the same checks. Keys must be
    built-in locales, so a typo fails; keys the admin does not use are kept
    and ignored later.
    """
    if not isinstance(value, Mapping):
        return check(option, value)  # a plain option's own messages, as before
    if not value:
        raise fail(f"{option} must not be an empty mapping.")
    texts: dict[str, str] = {}
    for key, text in value.items():
        if not isinstance(key, str) or key not in BUILTIN_LOCALES:
            raise fail(f"{option}: unknown locale {key!r}; the built-in locales are {_ALLOWED}.")
        texts[key] = check(f"{option}[{key!r}]", text)
    return MappingProxyType(texts)


def require_fallback(
    value: str | Mapping[str, str], option: str, default_locale: str, fail: Fail
) -> None:
    """Refuse a mapping without a text for `default_locale` or for `en`, the last fallback."""
    if isinstance(value, str) or value.get(default_locale) or value.get("en"):
        return
    wanted = "'en'" if default_locale == "en" else f"{default_locale!r} or 'en'"
    raise fail(f"{option} needs a text for {wanted}.")


def resolve_label(
    value: str | Mapping[str, str], locales: Sequence[str], default_locale: str
) -> str:
    """Return a plain `str` as is, or a `Label` with one text per configured locale.

    Call `require_fallback` first. Texts fall back from the locale to
    `default_locale`, then to `en`; keys of unconfigured locales are never used.
    """
    if isinstance(value, str):
        return value
    texts = {locale: localize(value, locale, default_locale) for locale in locales}
    default = localize(value, default_locale, default_locale)
    return Label(default, texts, value.get("en") or default)
