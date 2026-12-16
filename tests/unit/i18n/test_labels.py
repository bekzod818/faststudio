"""Host labels per locale: shape, fallback and resolution (ADR-0025 §5)."""

from __future__ import annotations

import copy
import pickle
from collections.abc import Mapping

import pytest

from faststudio import ConfigurationError
from faststudio._i18n import Label, english_text, translate
from faststudio._i18n.labels import check_localized, require_fallback, resolve_label


def _check(option: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        msg = f"{option} must be a non-empty str."
        raise ConfigurationError(msg)
    return value.strip()


def _fail(message: str) -> ConfigurationError:
    return ConfigurationError(f"X: {message}")


def test_a_plain_string_is_checked_and_kept() -> None:
    assert check_localized(" Order ", "name", _check, _fail) == "Order"


def test_a_mapping_is_checked_per_value_and_frozen() -> None:
    value = check_localized({"en": " Order ", "ru": "Zakaz"}, "name", _check, _fail)
    assert isinstance(value, Mapping)
    assert dict(value) == {"en": "Order", "ru": "Zakaz"}
    with pytest.raises(TypeError):
        value["uz"] = "x"  # type: ignore[index]  # read-only


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ({"fr": "Commande"}, r"X: name: unknown locale 'fr'"),
        ({"EN": "Order"}, r"unknown locale 'EN'"),
        ({1: "Order"}, r"unknown locale 1"),
        ({}, r"X: name must not be an empty mapping"),
        ({"en": ""}, r"name\['en'\] must be a non-empty str"),
        ({"en": 3}, r"name\['en'\] must be a non-empty str"),
        (3, r"^name must be a non-empty str"),
        (["en"], r"^name must be a non-empty str"),
    ],
)
def test_bad_shapes_are_refused(value: object, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        check_localized(value, "name", _check, _fail)


@pytest.mark.parametrize(
    ("value", "default"),
    [
        ("Order", "ru"),
        ({"ru": "Zakaz"}, "ru"),
        ({"en": "Order"}, "ru"),
        ({"en": "Order", "uz": "Buyurtma"}, "uz"),
    ],
)
def test_a_default_or_english_text_is_enough(value: str | Mapping[str, str], default: str) -> None:
    require_fallback(value, "name", default, _fail)


def test_without_default_or_english_text_it_fails() -> None:
    with pytest.raises(ConfigurationError, match=r"X: name needs a text for 'ru' or 'en'"):
        require_fallback({"uz": "Buyurtma"}, "name", "ru", _fail)


def test_resolving_a_plain_string_keeps_it() -> None:
    assert resolve_label("Order", ("en", "ru"), "en") == "Order"
    assert not isinstance(resolve_label("Order", ("en", "ru"), "en"), Label)


def test_a_resolved_mapping_is_its_default_text_and_translates() -> None:
    value = {"en": "Order", "ru": "Zakaz", "uz": "Buyurtma"}
    label = resolve_label(value, ("ru", "en"), "ru")
    assert isinstance(label, Label)
    assert label == "Zakaz"
    assert dict(label.texts) == {"ru": "Zakaz", "en": "Order"}  # uz is not configured
    assert translate(label, "en") == "Order"
    assert translate(label, "ru") == "Zakaz"
    assert translate(label, "uz") == "Zakaz"  # never a key the admin does not use
    assert type(translate(label, "en")) is str
    assert english_text(label) == "Order"


def _label(value: str | Mapping[str, str], locales: tuple[str, ...], default: str) -> Label:
    label = resolve_label(value, locales, default)
    assert isinstance(label, Label)
    return label


def test_missing_locales_fall_back_to_default_then_english() -> None:
    label = _label({"en": "Order", "uz": "Buyurtma"}, ("en", "uz", "ru"), "uz")
    assert dict(label.texts) == {"en": "Order", "uz": "Buyurtma", "ru": "Buyurtma"}
    label = _label({"en": "Order"}, ("ru",), "ru")
    assert dict(label.texts) == {"ru": "Order"}  # en is the last fallback, also unconfigured


def test_english_text_without_english_is_the_default() -> None:
    label = resolve_label({"ru": "Zakaz"}, ("ru",), "ru")
    assert english_text(label) == "Zakaz"
    assert english_text("Plain") == "Plain"


def test_labels_survive_copies() -> None:
    label = resolve_label({"en": "Order", "ru": "Zakaz"}, ("en", "ru"), "en")
    for copied in (copy.copy(label), copy.deepcopy(label), pickle.loads(pickle.dumps(label))):
        assert isinstance(copied, Label)
        assert copied == "Order"
        assert translate(copied, "ru") == "Zakaz"
        assert english_text(copied) == "Order"
