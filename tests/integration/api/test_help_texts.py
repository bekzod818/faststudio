"""`ModelAdmin.help_texts` in `/meta` (M68): host text over the column comment, per locale."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import httpx
import pytest

from faststudio import Admin, ModelAdmin
from tests.factories.models import AllTypes, Person

META = "/admin/api/v1/meta"


class AllTypesAdmin(ModelAdmin, model=AllTypes):
    help_texts = MappingProxyType(
        {
            "s_unicode": "Up to 20 characters.",
            "i_int": {"en": "A whole number.", "ru": "Tseloe chislo.", "uz": "Butun son."},
            "t_text": {"en": "Any length.", "ru": "Lyubaya dlina."},
        }
    )


class PersonAdmin(ModelAdmin, model=Person):
    many_to_many = ("follows",)
    help_texts = MappingProxyType({"follows": {"en": "Who they follow.", "uz": "Kuzatadi."}})


class CommentedAdmin(ModelAdmin, model=AllTypes):
    help_texts = MappingProxyType({"s_len": "Overrides the comment."})


@pytest.fixture
def admin_options() -> dict[str, Any]:
    return {"locales": ("en", "uz", "ru")}


async def _fields(api: httpx.AsyncClient, identity: str, locale: str) -> dict[str, Any]:
    response = await api.get(META, headers={"accept-language": locale})
    assert response.status_code == 200, response.text
    assert response.headers["content-language"] == locale
    model = next(m for m in response.json()["models"] if m["identity"] == identity)
    return {field["name"]: field["help_text"] for field in model["fields"]}


async def test_the_column_comment_is_kept_without_an_entry(
    admin: Admin, api: httpx.AsyncClient
) -> None:
    admin.register(AllTypesAdmin)
    for locale in ("en", "uz", "ru"):
        help_texts = await _fields(api, "all_types", locale)
        assert help_texts["s_len"] == "A short string"
        assert help_texts["s_nolen"] is None


async def test_an_entry_beats_the_column_comment(admin: Admin, api: httpx.AsyncClient) -> None:
    admin.register(CommentedAdmin)
    help_texts = await _fields(api, "all_types", "en")
    assert help_texts["s_len"] == "Overrides the comment."
    assert "A short string" not in (await api.get(META)).text


@pytest.mark.parametrize(
    ("locale", "expected"),
    [
        ("en", ("Up to 20 characters.", "A whole number.", "Any length.")),
        ("uz", ("Up to 20 characters.", "Butun son.", "Any length.")),  # en fallback
        ("ru", ("Up to 20 characters.", "Tseloe chislo.", "Lyubaya dlina.")),
    ],
)
async def test_help_texts_are_in_the_request_locale(
    admin: Admin, api: httpx.AsyncClient, locale: str, expected: tuple[str, str, str]
) -> None:
    admin.register(AllTypesAdmin)
    help_texts = await _fields(api, "all_types", locale)
    assert (help_texts["s_unicode"], help_texts["i_int"], help_texts["t_text"]) == expected


@pytest.mark.parametrize(
    ("locale", "expected"),
    [("en", "Who they follow."), ("uz", "Kuzatadi."), ("ru", "Who they follow.")],  # ru: en
)
async def test_many_to_many_fields_take_help_text(
    admin: Admin, api: httpx.AsyncClient, locale: str, expected: str
) -> None:
    admin.register(PersonAdmin)
    help_texts = await _fields(api, "people", locale)
    assert help_texts["follows"] == expected
    assert help_texts["name"] is None
