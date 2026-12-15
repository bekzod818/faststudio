"""Internationalization internals (ADR-0025): catalogs, negotiation, `Text`.

Private: the public surface is `faststudio.i18n`.
"""

from faststudio._i18n.text import (
    BUILTIN_LOCALES,
    CATALOGS,
    LOCALE_KEY,
    Text,
    localize,
    scope_locale,
    translate,
)

__all__ = [
    "BUILTIN_LOCALES",
    "CATALOGS",
    "LOCALE_KEY",
    "Text",
    "localize",
    "scope_locale",
    "translate",
]
