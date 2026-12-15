"""Translatable built-in text: `Text`, `translate` and `localize` (ADR-0025 §4-5)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any, Self

from faststudio._i18n import en, ru, uz
from faststudio._i18n.plural import plural_category
from faststudio.exceptions import FastStudioError

#: The locales FastStudio ships catalogs for; `Admin(locales=...)` accepts only these.
BUILTIN_LOCALES: tuple[str, ...] = ("en", "uz", "ru")
#: Scope key of the negotiated locale (set by `SecurityHeadersMiddleware`).
LOCALE_KEY = "faststudio.locale"
#: locale -> message id -> text or plural entry. Private and mutable only for tests.
CATALOGS: Mapping[str, dict[str, str | dict[str, str]]] = {
    "en": en.MESSAGES,
    "uz": uz.MESSAGES,
    "ru": ru.MESSAGES,
}

Param = str | int
_PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*)\}")


def _placeholders(entry: str | Mapping[str, str]) -> frozenset[str]:
    texts = [entry] if isinstance(entry, str) else list(entry.values())
    return frozenset(name for text in texts for name in _PLACEHOLDER.findall(text))


def _render(entry: str | Mapping[str, str], params: Mapping[str, Param], locale: str) -> str:
    """Fill the entry's placeholders in one pass: values are never expanded again."""
    if isinstance(entry, str):
        template = entry
    else:
        category = plural_category(locale, int(params["count"]))  # an int, checked when made
        template = entry.get(category) or entry["other"]
    values = {
        name: translate(value, locale) if isinstance(value, str) else str(value)
        for name, value in params.items()
    }
    return _PLACEHOLDER.sub(lambda match: values.get(match[1], match[0]), template)


class Text(str):
    """Built-in text: its `str` value is the English text, translated by the API layer.

    Made as `Text(message_id, **params)`. Only the placeholders of the English
    entry are accepted, each a `str` (a nested `Text` is translated too) or an
    `int`; plural entries take an `int` `count`. Any `str` operation (strip,
    slicing, formatting) returns a plain `str`, which stays English, so a
    `Text` must be translated before it is changed.
    """

    id: str
    params: Mapping[str, Param]

    def __new__(cls, message_id: str, /, **params: Param) -> Self:
        """Make the text of `message_id` with `params` (FastStudioError if they do not fit)."""
        return cls._make(None, message_id, params)

    @classmethod
    def english(cls, english: str, message_id: str, /, **params: Param) -> Self:
        """Make a `Text` whose English is `english` as given, e.g. Pydantic's own message."""
        return cls._make(english, message_id, params)

    @classmethod
    def _make(cls, english: str | None, message_id: str, params: dict[str, Param]) -> Self:
        entry = CATALOGS["en"].get(message_id)
        if entry is None:
            msg = f"Unknown message id {message_id!r}."
            raise FastStudioError(msg)
        if set(params) != _placeholders(entry):
            msg = f"Message {message_id!r} takes {sorted(_placeholders(entry))}."
            raise FastStudioError(msg)
        for name, value in params.items():
            plural_count = name == "count" and not isinstance(entry, str)
            valid = isinstance(value, int) if plural_count else isinstance(value, str | int)
            if isinstance(value, bool) or not valid:
                msg = f"Invalid value for {name!r} in message {message_id!r}."
                raise FastStudioError(msg)
        text = _render(entry, params, "en") if english is None else english
        self = super().__new__(cls, text)
        self.id = message_id
        self.params = MappingProxyType(dict(params))
        return self

    def __reduce__(self) -> tuple[Any, ...]:
        """Copy and pickle as the same message (the default would pass the text as the id)."""
        return (_restore, (str(self), self.id, dict(self.params)))

    def render(self, locale: str) -> str:
        """Return the text in `locale` as a plain `str`; English when it has no entry."""
        catalog = CATALOGS.get(locale) if locale != "en" else None
        entry = None if catalog is None else catalog.get(self.id)
        if entry is None:
            return str(self)
        return _render(entry, self.params, locale)


def _restore(english: str, message_id: str, params: dict[str, Param]) -> Text:
    return Text.english(english, message_id, **params)


def translate(value: str, locale: str) -> str:
    """Translate a `Text` into `locale`; any other `str` (host text) is returned unchanged."""
    return value.render(locale) if isinstance(value, Text) else value


def localize(value: str | Mapping[str, str], locale: str, default_locale: str) -> str:
    """Pick a host label's text: the request locale, then `default_locale`, then `en`.

    A plain `str` is used in every locale. Mapping keys other than these three
    are never chosen; registration guarantees a text for `default_locale` or `en`.
    """
    if isinstance(value, str):
        return value
    for candidate in (locale, default_locale, "en"):
        text = value.get(candidate)
        if text:
            return text
    msg = f"No text for {locale!r}, {default_locale!r} or 'en'."
    raise FastStudioError(msg)


def scope_locale(scope: Mapping[str, Any]) -> str:
    """Return the locale negotiated for this request; `en` outside the admin's middleware."""
    locale = scope.get(LOCALE_KEY)
    return locale if isinstance(locale, str) else "en"
