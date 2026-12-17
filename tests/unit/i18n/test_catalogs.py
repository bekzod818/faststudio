"""Catalog parity (ADR-0025 §8): same ids, same placeholders, the locale's plural categories."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import get_args

import pytest

from faststudio._i18n import BUILTIN_LOCALES, CATALOGS
from faststudio._i18n.issues import PYDANTIC_TYPES
from faststudio._i18n.plural import CATEGORIES
from faststudio.api.errors import _MESSAGES
from faststudio.schemas.contract import ErrorCode

_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_NAME = re.compile(r"[a-z_][a-z0-9_]*")


def _names(entry: str | Mapping[str, str]) -> set[str]:
    texts = [entry] if isinstance(entry, str) else list(entry.values())
    return {name for text in texts for name in _PLACEHOLDER.findall(text)}


def test_catalogs_are_the_built_in_locales() -> None:
    assert BUILTIN_LOCALES == ("en", "uz", "ru")
    assert set(CATALOGS) == set(BUILTIN_LOCALES)


@pytest.mark.parametrize("locale", ["uz", "ru"])
def test_every_catalog_has_exactly_the_english_ids(locale: str) -> None:
    assert sorted(CATALOGS[locale]) == sorted(CATALOGS["en"])


@pytest.mark.parametrize("locale", BUILTIN_LOCALES)
def test_entries_keep_placeholders_and_plural_shape(locale: str) -> None:
    for message_id, english in CATALOGS["en"].items():
        entry = CATALOGS[locale][message_id]
        assert _names(entry) == _names(english), message_id
        assert isinstance(entry, str) == isinstance(english, str), message_id
        if isinstance(entry, str):
            assert entry.strip(), message_id
            continue
        assert set(entry) == CATEGORIES[locale], message_id
        assert all(text.strip() for text in entry.values()), message_id


@pytest.mark.parametrize("locale", BUILTIN_LOCALES)
def test_placeholders_are_plain_names(locale: str) -> None:
    for message_id, entry in CATALOGS[locale].items():
        for name in _names(entry):
            assert _NAME.fullmatch(name), (message_id, name)


def test_every_error_code_has_a_message() -> None:
    assert set(_MESSAGES) == set(get_args(ErrorCode))
    for code, message in _MESSAGES.items():
        assert message.id == f"error.{code}"


def test_the_pydantic_table_is_the_adrs() -> None:
    assert sorted(PYDANTIC_TYPES) == sorted(
        [
            "missing",
            "extra_forbidden",
            "string_too_short",
            "string_too_long",
            "string_type",
            "int_parsing",
            "float_parsing",
            "decimal_parsing",
            "bool_parsing",
            "date_parsing",
            "datetime_parsing",
            "greater_than_equal",
            "less_than_equal",
            "enum",
            "literal_error",
        ]
    )
    for kind in PYDANTIC_TYPES:
        assert f"pydantic.{kind}" in CATALOGS["en"]


@pytest.mark.parametrize("locale", ["uz", "ru"])
def test_no_message_is_left_in_english(locale: str) -> None:
    """Every text was translated (M53); a new id must not ship as an English copy."""
    for message_id, english in CATALOGS["en"].items():
        entry = CATALOGS[locale][message_id]
        if isinstance(english, str):
            assert entry != english, message_id
        else:
            assert isinstance(entry, Mapping)
            assert not set(entry.values()) & set(english.values()), message_id
