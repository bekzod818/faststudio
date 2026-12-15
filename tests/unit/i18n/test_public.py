"""The public `faststudio.i18n` module (ADR-0025 §5)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import get_args

import pytest
from starlette.requests import Request

from faststudio import FastStudioError
from faststudio._i18n import LOCALE_KEY, scope_locale
from faststudio.i18n import LocalizedText, request_locale


def test_localized_text_is_str_or_mapping() -> None:
    args = get_args(LocalizedText)
    assert args[0] is str
    assert args[1].__origin__ is Mapping


def test_request_locale_reads_the_negotiated_locale() -> None:
    request = Request({"type": "http", "headers": [], LOCALE_KEY: "ru"})
    assert request_locale(request) == "ru"


@pytest.mark.parametrize("scope_extra", [{}, {LOCALE_KEY: None}, {LOCALE_KEY: 3}])
def test_request_locale_outside_an_admin_request_raises(scope_extra: dict[str, object]) -> None:
    request = Request({"type": "http", "headers": [], **scope_extra})
    with pytest.raises(FastStudioError, match="admin request"):
        request_locale(request)


def test_scope_locale_defaults_to_english() -> None:
    assert scope_locale({"type": "http"}) == "en"
    assert scope_locale({"type": "http", LOCALE_KEY: "uz"}) == "uz"
