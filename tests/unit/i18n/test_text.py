"""`_i18n.Text`, `translate` and `localize` (ADR-0025 §4-5)."""

from __future__ import annotations

import copy
import pickle
from collections.abc import Iterator

import pytest

from faststudio import FastStudioError
from faststudio._i18n import CATALOGS, Text, localize, translate


@pytest.fixture
def catalog() -> Iterator[None]:
    """Test-only messages in every catalog (uz and ru are English copies until M53)."""
    added = {
        "test.plain": ("Plain.", "Oddiy.", "Prostoy."),
        "test.named": ("Hello, {name}.", "Salom, {name}.", "Privet, {name}."),
        "test.wrapped": ("Outer: {inner}", "Tashqi: {inner}", "Vneshniy: {inner}"),
    }
    for message_id, (en, uz, ru) in added.items():
        CATALOGS["en"][message_id] = en
        CATALOGS["uz"][message_id] = uz
        CATALOGS["ru"][message_id] = ru
    CATALOGS["en"]["test.count"] = {"one": "{count} row", "other": "{count} rows"}
    CATALOGS["uz"]["test.count"] = {"one": "{count} qator", "other": "{count} qator"}
    CATALOGS["ru"]["test.count"] = {
        "one": "{count} stroka",
        "few": "{count} stroki",
        "many": "{count} strok",
        "other": "{count} stroki",
    }
    try:
        yield
    finally:
        for messages in CATALOGS.values():
            for message_id in [*added, "test.count"]:
                del messages[message_id]


@pytest.mark.usefixtures("catalog")
def test_text_is_its_english_rendering() -> None:
    text = Text("test.named", name="Ann")
    assert text == "Hello, Ann."
    assert isinstance(text, str)
    assert text.id == "test.named"
    assert dict(text.params) == {"name": "Ann"}


@pytest.mark.usefixtures("catalog")
def test_translate_picks_the_locale() -> None:
    assert translate(Text("test.plain"), "ru") == "Prostoy."
    assert translate(Text("test.named", name="Ann"), "uz") == "Salom, Ann."
    assert translate(Text("test.plain"), "en") == "Plain."


@pytest.mark.usefixtures("catalog")
def test_translate_returns_plain_str() -> None:
    for locale in ("en", "ru"):
        assert type(translate(Text("test.plain"), locale)) is str


def test_plain_str_passes_unchanged() -> None:
    host = "Host text"
    assert translate(host, "ru") is host


@pytest.mark.usefixtures("catalog")
def test_a_missing_entry_falls_back_to_english() -> None:
    del CATALOGS["ru"]["test.plain"]
    try:
        assert translate(Text("test.plain"), "ru") == "Plain."
    finally:
        CATALOGS["ru"]["test.plain"] = "Prostoy."
    assert translate(Text("test.plain"), "fr") == "Plain."


@pytest.mark.usefixtures("catalog")
@pytest.mark.parametrize(
    ("count", "en", "ru"),
    [(1, "1 row", "1 stroka"), (3, "3 rows", "3 stroki"), (5, "5 rows", "5 strok")],
)
def test_plural_entries(count: int, en: str, ru: str) -> None:
    text = Text("test.count", count=count)
    assert text == en
    assert translate(text, "ru") == ru


@pytest.mark.usefixtures("catalog")
def test_nested_text_is_translated_in_the_same_locale() -> None:
    text = Text("test.wrapped", inner=Text("test.plain"))
    assert text == "Outer: Plain."
    assert translate(text, "ru") == "Vneshniy: Prostoy."


@pytest.mark.usefixtures("catalog")
def test_values_are_never_expanded_again() -> None:
    text = Text("test.named", name="{name} {count} {0.__class__}")
    assert text == "Hello, {name} {count} {0.__class__}."
    assert translate(text, "ru") == "Privet, {name} {count} {0.__class__}."


@pytest.mark.usefixtures("catalog")
@pytest.mark.parametrize(
    ("message_id", "params"),
    [
        ("test.unknown", {}),
        ("test.named", {}),
        ("test.named", {"name": "x", "other": "y"}),
        ("test.plain", {"name": "x"}),
        ("test.count", {}),
        ("test.count", {"count": "3"}),
        ("test.count", {"count": True}),
        ("test.named", {"name": 1.5}),
    ],
)
def test_only_documented_placeholders(message_id: str, params: dict[str, object]) -> None:
    with pytest.raises(FastStudioError):
        Text(message_id, **params)  # type: ignore[arg-type]  # deliberately wrong values


@pytest.mark.usefixtures("catalog")
def test_str_operations_lose_the_translation() -> None:
    """Why `Text` is translated before any sanitizing (ADR-0025 §8)."""
    text = Text("test.plain")
    assert type(text.strip()) is str
    assert type(text[:3]) is str
    assert type(f"{text}") is str


@pytest.mark.usefixtures("catalog")
def test_english_override_keeps_the_given_text() -> None:
    text = Text.english("Exact upstream text", "test.named", name="Ann")
    assert text == "Exact upstream text"
    assert translate(text, "en") == "Exact upstream text"
    assert translate(text, "ru") == "Privet, Ann."


# --------------------------------------------------------------------------- localize


def test_localize_plain_text_is_used_in_every_locale() -> None:
    assert localize("Orders", "ru", "en") == "Orders"


@pytest.mark.parametrize(
    ("value", "locale", "default", "expected"),
    [
        ({"en": "Order", "ru": "Zakaz"}, "ru", "en", "Zakaz"),
        ({"en": "Order", "ru": "Zakaz"}, "uz", "en", "Order"),
        ({"en": "Order", "ru": "Zakaz"}, "uz", "ru", "Zakaz"),
        ({"en": "Order", "uz": "Buyurtma"}, "ru", "uz", "Buyurtma"),
        ({"en": "Order", "uz": ""}, "uz", "ru", "Order"),
        ({"uz": "Buyurtma", "en": "Order"}, "ru", "ru", "Order"),
    ],
)
def test_localize_falls_back_to_default_then_english(
    value: dict[str, str], locale: str, default: str, expected: str
) -> None:
    assert localize(value, locale, default) == expected


def test_localize_never_chooses_another_key() -> None:
    with pytest.raises(FastStudioError):
        localize({"uz": "Buyurtma"}, "ru", "ru")


@pytest.mark.usefixtures("catalog")
def test_copies_keep_the_message() -> None:
    text = Text.english("Upstream", "test.named", name="Ann")
    for copied in (copy.copy(text), copy.deepcopy(text), pickle.loads(pickle.dumps(text))):
        assert isinstance(copied, Text)
        assert copied == "Upstream"
        assert (copied.id, dict(copied.params)) == ("test.named", {"name": "Ann"})


@pytest.fixture
def hidden_count() -> Iterator[None]:
    """A plural entry whose texts do not show `count` (it only picks the form)."""
    CATALOGS["en"]["test.hidden"] = {
        "one": "At most {limit} row.",
        "other": "At most {limit} rows.",
    }
    CATALOGS["ru"]["test.hidden"] = {
        "one": "Ne bolee {limit} stroki.",
        "few": "Ne bolee {limit} strok (few).",
        "many": "Ne bolee {limit} strok.",
        "other": "Ne bolee {limit} strok (other).",
    }
    try:
        yield
    finally:
        del CATALOGS["en"]["test.hidden"], CATALOGS["ru"]["test.hidden"]


@pytest.mark.usefixtures("hidden_count")
def test_a_plural_entry_needs_count_even_when_not_shown() -> None:
    with pytest.raises(FastStudioError, match="takes"):
        Text("test.hidden", limit="5")
    assert Text("test.hidden", limit="1", count=1) == "At most 1 row."
    assert Text("test.hidden", limit="5", count=5) == "At most 5 rows."
    assert Text("test.hidden", limit="3", count=3).render("ru") == "Ne bolee 3 strok (few)."
    assert Text("test.hidden", limit="5", count=5).render("ru") == "Ne bolee 5 strok."
