"""Hand-written CLDR plural rules (ADR-0025 §4)."""

from __future__ import annotations

import pytest

from faststudio._i18n.plural import CATEGORIES, plural_category


@pytest.mark.parametrize(
    ("count", "expected"),
    [
        (0, "many"),
        (1, "one"),
        (2, "few"),
        (4, "few"),
        (5, "many"),
        (10, "many"),
        (11, "many"),
        (12, "many"),
        (14, "many"),
        (15, "many"),
        (21, "one"),
        (22, "few"),
        (25, "many"),
        (101, "one"),
        (111, "many"),
        (112, "many"),
        (122, "few"),
        (1_000_001, "one"),
        (-1, "one"),
        (-3, "few"),
    ],
)
def test_russian(count: int, expected: str) -> None:
    assert plural_category("ru", count) == expected


@pytest.mark.parametrize("locale", ["en", "uz"])
@pytest.mark.parametrize(
    ("count", "expected"),
    [(0, "other"), (1, "one"), (2, "other"), (-1, "one"), (11, "other"), (21, "other")],
)
def test_english_and_uzbek(locale: str, count: int, expected: str) -> None:
    assert plural_category(locale, count) == expected


def test_categories_per_locale() -> None:
    assert {
        "en": frozenset({"one", "other"}),
        "uz": frozenset({"one", "other"}),
        "ru": frozenset({"one", "few", "many", "other"}),
    } == CATEGORIES


@pytest.mark.parametrize("locale", sorted(CATEGORIES))
def test_every_category_is_declared(locale: str) -> None:
    assert {plural_category(locale, n) for n in range(-200, 1200)} <= CATEGORIES[locale]


def test_an_unknown_locale_is_an_error() -> None:
    with pytest.raises(KeyError):
        plural_category("fr", 1)
