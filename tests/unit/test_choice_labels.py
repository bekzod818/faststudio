"""`ModelAdmin.choice_labels`: startup checks and resolution (ADR-0033, #143).

Keys are enum members or wire values (the member name, or the string of a
string `sqlalchemy.Enum`); labels follow the `column_labels` rules (ADR-0025).
"""

from __future__ import annotations

import enum
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy import Enum, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from faststudio import ConfigurationError, ModelAdmin
from faststudio._i18n import Label, translate
from faststudio.fields import FieldAdapter
from faststudio.model_admin import OPTION_NAMES
from faststudio.registry import resolve_model_admin
from tests.factories.models import AllTypes, Gadget, Letter, Role

THREE = ("en", "uz", "ru")


class _Base(DeclarativeBase):
    pass


class Shade(enum.StrEnum):
    LIGHT = "light"
    DARK = "dark"
    #: Name and value are equal: a str key matches the name.
    SAME = "SAME"


class Other(enum.Enum):
    ADMIN = "admin"


class Palette(_Base):
    __tablename__ = "cl_palettes"

    shade: Mapped[Shade] = mapped_column(Enum(Shade, name="cl_shade"), primary_key=True)


class Swatch(_Base):
    __tablename__ = "cl_swatches"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    shade: Mapped[Shade] = mapped_column(Enum(Shade, name="cl_shade"), default=Shade.LIGHT)
    #: An Enum foreign key: field type `foreign_key`, no declared choices (#172, #175).
    palette: Mapped[Shade | None] = mapped_column(ForeignKey("cl_palettes.shade"))
    secret: Mapped[Shade | None] = mapped_column(Enum(Shade, name="cl_shade"))
    title: Mapped[str] = mapped_column(String(20), default="")
    tags: Mapped[list[Tag]] = relationship(secondary="cl_swatch_tags")


class Tag(_Base):
    __tablename__ = "cl_tags"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)


class SwatchTag(_Base):
    __tablename__ = "cl_swatch_tags"

    swatch_id: Mapped[int] = mapped_column(ForeignKey("cl_swatches.id"), primary_key=True)
    tag_id: Mapped[int] = mapped_column(ForeignKey("cl_tags.id"), primary_key=True)


def _resolve(admin_class: type[ModelAdmin], **options: Any) -> Any:
    options.setdefault("locales", THREE)
    options.setdefault("default_locale", "en")
    return resolve_model_admin(admin_class, max_page_size=100, **options)


def _admin(model: type[Any], labels: object, **options: object) -> type[ModelAdmin]:
    return type("ColorAdmin", (ModelAdmin,), {"choice_labels": labels, **options}, model=model)


def _choices(registered: Any, field: str, locale: str) -> dict[str, str]:
    return {
        choice.value: translate(choice.label, locale)
        for choice in registered.field_specs[field].choices
    }


def test_the_option_is_known() -> None:
    assert "choice_labels" in OPTION_NAMES
    assert ModelAdmin.choice_labels == {}


def test_without_the_option_choices_keep_their_humanized_names() -> None:
    registered = _resolve(_admin(AllTypes, MappingProxyType({})))
    assert _choices(registered, "e_enum", "ru") == {
        "ADMIN": "Admin",
        "EDITOR": "Editor",
        "VIEWER": "Viewer",
    }


def test_member_and_name_keys_resolve_per_locale() -> None:
    labels = {
        "e_enum": {
            Role.ADMIN: {"en": "Administrator", "uz": "Administrator", "ru": "Администратор"},
            "EDITOR": {"en": "Editor", "ru": "Редактор"},
        },
    }
    registered = _resolve(_admin(AllTypes, labels))
    assert _choices(registered, "e_enum", "en") == {
        "ADMIN": "Administrator",
        "EDITOR": "Editor",
        "VIEWER": "Viewer",  # left out: the humanized name in every locale
    }
    assert _choices(registered, "e_enum", "ru") == {
        "ADMIN": "Администратор",
        "EDITOR": "Редактор",
        "VIEWER": "Viewer",
    }
    assert _choices(registered, "e_enum", "uz")["EDITOR"] == "Editor"  # default, then en
    label = registered.field_specs["e_enum"].choices[0].label
    assert isinstance(label, Label)
    assert label == "Administrator"  # the default locale text is the str value


def test_wire_values_never_change() -> None:
    labels = {"e_enum": {Role.ADMIN: {"en": "Boss", "ru": "Начальник"}}}
    registered = _resolve(_admin(AllTypes, labels))
    assert [c.value for c in registered.field_specs["e_enum"].choices] == [
        "ADMIN",
        "EDITOR",
        "VIEWER",
    ]
    schema = registered.create_schema.model_json_schema()
    assert "ADMIN" in str(schema)
    assert "Boss" not in str(schema)


def test_a_plain_string_is_used_in_every_locale() -> None:
    registered = _resolve(_admin(AllTypes, {"e_letters": {Letter.A_ONE: "A1"}}))
    for locale in THREE:
        assert _choices(registered, "e_letters", locale)["A_ONE"] == "A1"
    assert not isinstance(registered.field_specs["e_letters"].choices[0].label, Label)


def test_a_string_enum_takes_its_strings() -> None:
    labels = {"e_strings": {"draft": {"en": "Draft", "uz": "Qoralama", "ru": "Черновик"}}}
    registered = _resolve(_admin(AllTypes, labels))
    assert _choices(registered, "e_strings", "uz") == {
        "draft": "Qoralama",
        "published": "Published",
    }


def test_a_str_enum_name_key_and_a_name_equal_to_its_value() -> None:
    labels = {"shade": {"LIGHT": "Pale", Shade.DARK: "Deep", "SAME": "Same one"}}
    registered = _resolve(_admin(Swatch, labels, exclude=("palette",)))
    assert _choices(registered, "shade", "en") == {
        "LIGHT": "Pale",
        "DARK": "Deep",
        "SAME": "Same one",
    }


def test_an_enum_behind_a_type_decorator_takes_its_members() -> None:
    registered = _resolve(_admin(Gadget, {"kind": {Role.ADMIN: {"en": "Boss", "uz": "Rahbar"}}}))
    assert _choices(registered, "kind", "uz")["ADMIN"] == "Rahbar"


def test_the_labels_live_on_every_choice_reader() -> None:
    """The filter and the dashboard read `FieldSpec.choices`, so they get the labels too."""
    labels = {"e_enum": {Role.VIEWER: {"en": "Reader", "ru": "Читатель"}}}
    registered = _resolve(_admin(AllTypes, labels, list_filter=("e_enum",)))
    assert registered.list_filter == ("e_enum",)
    assert _choices(registered, "e_enum", "ru")["VIEWER"] == "Читатель"


def test_a_single_locale_admin_resolves_to_its_text() -> None:
    labels = {"e_enum": {Role.ADMIN: {"en": "Boss", "ru": "Начальник"}}}
    registered = _resolve(_admin(AllTypes, labels), locales=("ru",), default_locale="ru")
    assert registered.field_specs["e_enum"].choices[0].label == "Начальник"


# --------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("labels", "message"),
    [
        ("e_enum", r"ColorAdmin: choice_labels must be a mapping of field name to a mapping"),
        ({"nope": {}}, r"ColorAdmin: choice_labels: unknown field 'nope'"),
        ({3: {}}, r"choice_labels: entries must be field names \(str\), got 3"),
        ({"s_len": {"a": "A"}}, r"choice_labels: 's_len' is not an enum column; it is 'string'"),
        (
            {"fk_team": {"a": "A"}},
            r"choice_labels: 'fk_team' is not an enum column; it is 'foreign_key'",
        ),
        ({"e_enum": "Admin"}, r"choice_labels\['e_enum'\] must be a non-empty mapping"),
        ({"e_enum": {}}, r"choice_labels\['e_enum'\] must be a non-empty mapping"),
        (
            {"e_enum": {"admin": "A"}},
            r"choice_labels\['e_enum'\]: 'admin' is the value of Role.ADMIN; "
            r"use the member or its name 'ADMIN'",
        ),
        (
            {"e_enum": {"BOSS": "A"}},
            r"choice_labels\['e_enum'\]: unknown choice 'BOSS'; the choices are "
            r"'ADMIN', 'EDITOR', 'VIEWER'",
        ),
        (
            {"e_enum": {Other.ADMIN: "A"}},
            r"choice_labels\['e_enum'\]: Other.ADMIN is not a member of Role",
        ),
        (
            {"e_strings": {Role.ADMIN: "A"}},
            r"choice_labels\['e_strings'\]: Role.ADMIN is not one of its choices; "
            r"this enum is declared with strings: 'draft', 'published'",
        ),
        (
            {"e_enum": {1: "A"}},
            r"choice_labels\['e_enum'\]: keys must be enum members or str, got 1",
        ),
        (
            {"e_enum": {Role.ADMIN: "A", "ADMIN": "B"}},
            r"choice_labels\['e_enum'\]: 'ADMIN' is given twice \(as a member and as its name\)",
        ),
        (
            {"e_letters": {"A_ONE": {"en": "A", "fr": "B"}}},
            r"choice_labels\['e_letters'\]\['A_ONE'\]: unknown locale 'fr'",
        ),
        (
            {"e_letters": {"A_ONE": {"ru": "A"}}},
            r"choice_labels\['e_letters'\]\['A_ONE'\] needs a text for 'en'",
        ),
        (
            {"e_letters": {"A_ONE": " "}},
            r"choice_labels\['e_letters'\]\['A_ONE'\] must be a non-empty str of at most 100",
        ),
        (
            {"e_letters": {"A_ONE": "x" * 101}},
            r"choice_labels\['e_letters'\]\['A_ONE'\] must be a non-empty str of at most 100",
        ),
        (
            {"e_letters": {"A_ONE": {"en": "A\u202e"}}},
            r"choice_labels\['e_letters'\]\['A_ONE'\]\['en'\] must not contain control",
        ),
        (
            {"e_letters": {"A_ONE": 3}},
            r"choice_labels\['e_letters'\]\['A_ONE'\] must be a non-empty str",
        ),
    ],
)
def test_refusals(labels: object, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _resolve(_admin(AllTypes, labels))


def test_a_str_enum_value_key_hints_at_the_member() -> None:
    with pytest.raises(
        ConfigurationError,
        match=r"choice_labels\['shade'\]: 'light' is the value of Shade.LIGHT; "
        r"use the member or its name 'LIGHT'",
    ):
        _resolve(_admin(Swatch, {"shade": {"light": "Pale"}}, exclude=("palette",)))


def test_the_same_str_enum_member_twice() -> None:
    with pytest.raises(ConfigurationError, match=r"'DARK' is given twice"):
        _resolve(_admin(Swatch, {"shade": {Shade.DARK: "A", "DARK": "B"}}, exclude=("palette",)))


def test_an_enum_foreign_key_is_refused() -> None:
    """Its values are the target's keys; it has no declared choices (#172, #175)."""
    with pytest.raises(
        ConfigurationError,
        match=r"ColorAdmin: choice_labels: 'palette' is a foreign key; its values are keys "
        r"of another table, so it has no choices to label",
    ):
        _resolve(_admin(Swatch, {"palette": {Shade.DARK: "Deep"}}))


def test_an_excluded_field_is_refused() -> None:
    with pytest.raises(
        ConfigurationError, match=r"choice_labels: 'secret' is excluded and cannot be used here"
    ):
        _resolve(_admin(Swatch, {"secret": {Shade.DARK: "Deep"}}, exclude=("secret", "palette")))


def test_a_relationship_is_refused() -> None:
    with pytest.raises(ConfigurationError, match=r"choice_labels: 'tags' is a relationship"):
        _resolve(_admin(Swatch, {"tags": {"x": "y"}}, exclude=("palette",)))


def test_a_many_to_many_field_is_refused() -> None:
    with pytest.raises(ConfigurationError, match=r"choice_labels: 'tags' is not an enum column"):
        _resolve(_admin(Swatch, {"tags": {"x": "y"}}, exclude=("palette",), many_to_many=("tags",)))


def test_a_field_with_an_adapter_is_refused() -> None:
    adapter = FieldAdapter(
        match=Enum,
        field_type="enum",
        to_python=str,
        to_wire=str,
        choices=(("ADMIN", "Boss"), ("EDITOR", "Editor"), ("VIEWER", "Viewer")),
    )
    with pytest.raises(
        ConfigurationError,
        match=r"choice_labels: 'e_enum' uses a field adapter; its labels come from "
        r"FieldAdapter.choices",
    ):
        _resolve(_admin(AllTypes, {"e_enum": {Role.ADMIN: "Boss"}}), adapters=(adapter,))


def test_the_default_locale_fallback_rule() -> None:
    labels = {"e_enum": {Role.ADMIN: {"ru": "Начальник"}}}
    registered = _resolve(_admin(AllTypes, labels), locales=("ru", "en"), default_locale="ru")
    assert _choices(registered, "e_enum", "en")["ADMIN"] == "Начальник"
    with pytest.raises(ConfigurationError, match=r"needs a text for 'uz' or 'en'"):
        _resolve(_admin(AllTypes, labels), locales=("uz", "ru"), default_locale="uz")
