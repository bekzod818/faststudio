"""CLDR plural categories for the built-in locales, written by hand (ADR-0025 §4).

Only integer counts occur in FastStudio's messages, so the rules use the
integer operands of CLDR (`i`; `v = 0`). Negative counts use their absolute
value, as CLDR does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping

_ONE_OTHER = frozenset({"one", "other"})

#: The categories each locale's plural entries must have, exactly.
CATEGORIES: Mapping[str, frozenset[str]] = {
    "en": _ONE_OTHER,
    "uz": _ONE_OTHER,
    "ru": frozenset({"one", "few", "many", "other"}),
}


def _one_other(count: int) -> str:
    # en: one if i = 1 and v = 0; uz: one if n = 1.
    return "one" if count == 1 else "other"


def _russian(count: int) -> str:
    # ru (v = 0): one if i % 10 = 1 and i % 100 != 11; few if i % 10 = 2..4 and
    # i % 100 != 12..14; many otherwise. `other` is for fractions only.
    last, last_two = count % 10, count % 100
    if last == 1 and last_two != 11:  # noqa: PLR2004 - CLDR operands
        return "one"
    if 2 <= last <= 4 and not 12 <= last_two <= 14:  # noqa: PLR2004 - CLDR operands
        return "few"
    return "many"


_RULES: Mapping[str, Callable[[int], str]] = {
    "en": _one_other,
    "uz": _one_other,
    "ru": _russian,
}


def plural_category(locale: str, count: int) -> str:
    """CLDR category of the integer `count` in `locale` (KeyError for other locales)."""
    return _RULES[locale](abs(count))
