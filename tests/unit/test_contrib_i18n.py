"""contrib names and labels use the public mapping form (ADR-0025 §4-5)."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

import pytest
from sqlalchemy.orm import DeclarativeBase

from faststudio import ModelAdmin
from faststudio._i18n import translate
from faststudio.contrib.audit import AuditModels, audit_admin
from faststudio.contrib.auth import AuthModels, group_admin, permission_admin, user_admin
from faststudio.registry import RegisteredModel, resolve_model_admin


class _Base(DeclarativeBase):
    pass


AUTH = AuthModels(_Base, table_prefix="i18n_")
AUDIT = AuditModels(_Base, table_name="i18n_audit")
FACTORIES: list[Callable[[], type[ModelAdmin]]] = [
    lambda: user_admin(AUTH),
    lambda: group_admin(AUTH),
    lambda: permission_admin(AUTH),
    lambda: audit_admin(AUDIT),
]
LOCALES = ("en", "uz", "ru")


def _resolve(admin_class: type[ModelAdmin], locales: tuple[str, ...] = LOCALES) -> RegisteredModel:
    return resolve_model_admin(
        admin_class, max_page_size=100, locales=locales, default_locale=locales[0]
    )


def _english(text: object) -> str:
    assert isinstance(text, Mapping)
    value: str = text["en"]
    return value


def _labels(registered: RegisteredModel, locale: str) -> dict[str, str]:
    return {
        **{k: translate(s.label, locale) for k, s in registered.field_specs.items()},
        **{k: translate(m.label, locale) for k, m in registered.many_to_many.items()},
    }


@pytest.mark.parametrize("factory", FACTORIES)
def test_every_text_is_given_in_all_three_locales(factory: Callable[[], type[ModelAdmin]]) -> None:
    admin_class = factory()
    texts: list[object] = [admin_class.name, admin_class.name_plural]
    texts.extend(admin_class.column_labels.values())
    for text in texts:
        assert isinstance(text, Mapping)
        assert set(text) == set(LOCALES)


@pytest.mark.parametrize("factory", FACTORIES)
def test_english_is_unchanged(factory: Callable[[], type[ModelAdmin]]) -> None:
    admin_class = factory()
    baseline_class: Any = type(
        "Baseline",
        (admin_class,),
        {
            "name": _english(admin_class.name),
            "name_plural": _english(admin_class.name_plural),
            "column_labels": {},
        },
    )
    baseline = _resolve(baseline_class, ("en",))
    registered = _resolve(admin_class)
    assert (translate(registered.name, "en"), translate(registered.name_plural, "en")) == (
        baseline.name,
        baseline.name_plural,
    )
    assert _labels(registered, "en") == _labels(baseline, "en")
    assert set(_labels(registered, "ru")) == set(_labels(baseline, "en"))


#: The same word in English: acronyms and loanwords.
_SAME_AS_ENGLISH = {("uz", "ID"), ("ru", "ID"), ("uz", "Model")}


@pytest.mark.parametrize("factory", FACTORIES)
@pytest.mark.parametrize("locale", ["uz", "ru"])
def test_uzbek_and_russian_are_translated(
    factory: Callable[[], type[ModelAdmin]], locale: str
) -> None:
    registered = _resolve(factory())
    english, translated = _labels(registered, "en"), _labels(registered, locale)
    left = {
        english[key]
        for key in english
        if translated[key] == english[key] and (locale, english[key]) not in _SAME_AS_ENGLISH
    }
    assert left == set()
    assert translate(registered.name, locale) != translate(registered.name, "en")
    assert translate(registered.name_plural, locale) != translate(registered.name_plural, "en")


def test_names_are_the_documented_ones() -> None:
    names = [(_resolve(f()).name, _resolve(f()).name_plural) for f in FACTORIES]
    assert names == [
        ("User", "Users"),
        ("Group", "Groups"),
        ("Permission", "Permissions"),
        ("Audit event", "Audit log"),
    ]


def test_a_subclass_may_hide_labelled_fields() -> None:
    class StaffAdmin(user_admin(AUTH)):  # type: ignore[misc]
        exclude = ("password_hash", "session_token", "username_normalized", "email")
        many_to_many = ("groups",)
        many_to_many_limits: Mapping[str, int] = MappingProxyType({})
        list_display = ("id", "username")
        search_fields = ("username",)

    registered = _resolve(StaffAdmin)
    assert "email" not in registered.field_specs
    assert "permissions" not in registered.many_to_many
    assert translate(registered.field_specs["username"].label, "en") == "Username"


def test_a_subclass_may_set_its_own_labels() -> None:
    class StaffAdmin(user_admin(AUTH)):  # type: ignore[misc]
        column_labels = MappingProxyType({"username": "Login"})

    registered = _resolve(StaffAdmin)
    assert registered.field_specs["username"].label == "Login"
    assert registered.field_specs["email"].label == "Email"


def test_labels_a_host_set_on_a_parent_are_inherited() -> None:
    class StaffAdmin(user_admin(AUTH)):  # type: ignore[misc]
        column_labels = MappingProxyType({"username": "Login"})

    class ManagerAdmin(StaffAdmin):
        pass

    class AuditorAdmin(audit_admin(AUDIT)):  # type: ignore[misc]
        pass

    class SeniorAuditorAdmin(AuditorAdmin):
        pass

    assert ManagerAdmin.column_labels is StaffAdmin.column_labels
    assert dict(SeniorAuditorAdmin.column_labels) == dict(AuditorAdmin.column_labels)
    assert set(SeniorAuditorAdmin.column_labels) == set(audit_admin(AUDIT).column_labels)
