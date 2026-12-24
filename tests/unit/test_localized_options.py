"""`LocalizedText` options: checks at declaration, at register() and in Admin() (ADR-0025 §5)."""

from __future__ import annotations

from types import MappingProxyType
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio import Admin, ConfigurationError, ModelAdmin
from faststudio._i18n import Label, translate
from faststudio.actions import action
from faststudio.api._permission_sync import expected_permissions
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.registry import Registry, resolve_model_admin
from tests._stubs import StubAuthBackend
from tests.factories.models import Team, User

THREE = ("en", "uz", "ru")


def _resolve(admin_class: type[ModelAdmin], **options: Any) -> Any:
    options.setdefault("locales", THREE)
    options.setdefault("default_locale", "en")
    return resolve_model_admin(admin_class, max_page_size=100, **options)


# --------------------------------------------------------------------------- ModelAdmin


def test_names_and_labels_resolve_per_locale() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda"})
        name_plural = MappingProxyType({"en": "Teams", "ru": "Komandy", "uz": "Jamoalar"})
        column_labels = MappingProxyType({"name": {"en": "Title", "uz": "Nomi"}})

    registered = _resolve(TeamAdmin)
    assert registered.name == "Team"
    assert isinstance(registered.name, Label)
    assert translate(registered.name, "ru") == "Komanda"
    assert translate(registered.name, "uz") == "Team"  # default, then en
    assert translate(registered.name_plural, "uz") == "Jamoalar"
    label = registered.field_specs["name"].label
    assert (translate(label, "en"), translate(label, "uz"), translate(label, "ru")) == (
        "Title",
        "Nomi",
        "Title",
    )


def test_help_texts_resolve_per_locale() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        help_texts = MappingProxyType({"name": {"en": "Shown in lists", "ru": "V spiskakh"}})

    help_text = _resolve(TeamAdmin).field_specs["name"].help_text
    assert isinstance(help_text, Label)
    assert [translate(help_text, locale) for locale in THREE] == [
        "Shown in lists",
        "Shown in lists",  # no uz text: the default locale, then en
        "V spiskakh",
    ]


def test_the_default_locale_text_is_the_str_value() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda"})
        name_plural = MappingProxyType({"en": "Teams", "ru": "Komandy"})

    registered = _resolve(TeamAdmin, locales=("ru", "en"), default_locale="ru")
    assert registered.name == "Komanda"
    assert registered.name_plural == "Komandy"


def test_plain_strings_are_unchanged() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = " Squad "
        column_labels = MappingProxyType({"name": "Title"})

    registered = _resolve(TeamAdmin)
    assert (registered.name, registered.name_plural) == ("Squad", "Squads")
    assert not isinstance(registered.name, Label)
    assert registered.field_specs["name"].label == "Title"


def test_an_english_only_name_may_use_the_english_plural() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Squad"})

    assert _resolve(TeamAdmin).name_plural == "Squads"


def test_other_locales_need_a_plural() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda"})

    with pytest.raises(ConfigurationError, match="TeamAdmin: name_plural is required"):
        _resolve(TeamAdmin)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"name": {"fr": "Equipe", "en": "Team"}}, r"TeamAdmin: name: unknown locale 'fr'"),
        ({"name": {"uz": "Jamoa"}, "name_plural": {"uz": "Jamoalar"}}, r"name needs a text"),
        ({"name": {"en": "Team\u202e"}}, r"name\['en'\] must not contain control"),
        ({"name": {"en": " "}}, r"name\['en'\] must be a non-empty str"),
        ({"name": {}}, r"name must not be an empty mapping"),
        ({"name_plural": {"en": "x" * 200}}, r"name_plural\['en'\] must be a non-empty str"),
        ({"column_labels": {"name": {"de": "Name"}}}, r"column_labels\['name'\]: unknown locale"),
        ({"column_labels": {"name": 3}}, r"column_labels\['name'\] must be a non-empty str"),
    ],
)
def test_mapping_refusals(options: dict[str, Any], message: str) -> None:
    admin_class = type("TeamAdmin", (ModelAdmin,), dict(options), model=Team)
    with pytest.raises(ConfigurationError, match=message):
        _resolve(admin_class)


def test_unconfigured_keys_are_accepted_and_ignored() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda", "uz": "Jamoa"})
        name_plural = MappingProxyType({"en": "Teams", "ru": "Komandy", "uz": "Jamoalar"})

    registered = _resolve(TeamAdmin, locales=("en",), default_locale="en")
    assert dict(registered.name.texts) == {"en": "Team"}


def test_permission_descriptions_prefer_english() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda"})
        name_plural = MappingProxyType({"en": "Teams", "ru": "Komandy"})
        can_export = True

    registered = _resolve(TeamAdmin, locales=("ru", "en"), default_locale="ru")
    assert registered.extra_permissions["export"] == "Can export teams"


# --------------------------------------------------------------------------- actions


def test_action_texts_are_checked_at_declaration() -> None:
    with pytest.raises(ConfigurationError, match="unknown locale 'de'"):
        action(label={"en": "Ship", "de": "Versenden"}, permission="edit")
    with pytest.raises(ConfigurationError, match="action confirm"):
        action(label="Ship", permission="edit", confirm={"en": ""})


@pytest.mark.parametrize("bad", ["\u202e", "\x00", "\u200b", "\ud800"])
def test_action_mapping_texts_refuse_hidden_characters(bad: str) -> None:
    with pytest.raises(ConfigurationError, match=r"action label\['en'\] must not contain control"):
        action(label={"en": f"Sh{bad}ip"}, permission="edit")
    with pytest.raises(ConfigurationError, match=r"action confirm\['ru'\] must not contain"):
        action(label="Ship", permission="edit", confirm={"en": "Sure?", "ru": f"Tochno{bad}?"})


def test_action_texts_resolve_at_register() -> None:
    @action(label={"en": "Ship", "ru": "Otpravit"}, permission="edit", confirm={"ru": "Tochno?"})
    async def ship(*args: object) -> None:
        del args

    class TeamAdmin(ModelAdmin, model=Team):
        actions = (ship, "delete_selected")

    registered = _resolve(TeamAdmin, locales=("en", "ru"), default_locale="ru")
    found = registered.actions["ship"]
    assert (translate(found.label, "en"), translate(found.label, "ru")) == ("Ship", "Otpravit")
    assert found.confirm is not None
    assert translate(found.confirm, "en") == "Tochno?"  # unconfigured: default locale, then en


def test_an_action_without_default_or_english_text_fails_at_register() -> None:
    @action(label={"ru": "Otpravit"}, permission="edit")
    async def ship(*args: object) -> None:
        del args

    class TeamAdmin(ModelAdmin, model=Team):
        actions = (ship,)

    _resolve(TeamAdmin, locales=("ru",), default_locale="ru")
    with pytest.raises(ConfigurationError, match=r"TeamAdmin: actions: 'ship' label needs a text"):
        _resolve(TeamAdmin, locales=("en", "ru"), default_locale="en")


def test_delete_selected_texts_come_from_the_catalog() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        actions = ("delete_selected",)

    found = _resolve(TeamAdmin).actions["delete_selected"]
    assert found.label == "Delete selected"
    assert found.confirm == "Delete the selected records? This cannot be undone."


# --------------------------------------------------------------------------- widgets and title


@pytest.mark.parametrize("widget", [Metric, RecentRecords])
def test_widget_titles_keep_the_value_given(widget: Any) -> None:
    extra: dict[str, Any] = {"ordering": ("id",)} if widget is RecentRecords else {}
    made = widget(User, {"en": " Users ", "ru": "Polzovateli"}, **extra)
    assert isinstance(made.title, MappingProxyType)
    assert dict(made.title) == {"en": "Users", "ru": "Polzovateli"}
    assert widget(User, " Users ", **extra).title == "Users"


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ({"xx": "Users"}, "unknown locale 'xx'"),
        ({"en": ""}, r"title\['en'\] must be a non-empty str"),
        ({"en": "a\x00"}, r"title\['en'\] must not contain control"),
        (3, "title must be a non-empty str"),
    ],
)
def test_widget_title_refusals(title: object, message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        Chart(User, title, group_by="role")  # type: ignore[arg-type]  # deliberately wrong


def test_widget_titles_need_default_or_english_text(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> None:
    widget = Metric(User, {"uz": "Foydalanuvchilar"})
    options: dict[str, Any] = {
        "engine": engine,
        "auth_backend": auth_backend,
        "secret_key": secret_key,
        "dashboard": [widget],
    }
    Admin(FastAPI(), locales=("uz", "en"), **options)
    with pytest.raises(ConfigurationError, match=r"dashboard\[0\].*title needs a text for 'en'"):
        Admin(app, **options)


def test_admin_title_mapping(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> None:
    admin = Admin(
        app,
        engine=engine,
        auth_backend=auth_backend,
        secret_key=secret_key,
        title={"en": " Shop ", "ru": "Magazin", "uz": "Dokon"},
        locales=("ru", "en"),
    )
    assert admin.title == "Magazin"
    assert type(admin.title) is str
    assert dict(admin._settings.titles) == {"ru": "Magazin", "en": "Shop"}


@pytest.mark.parametrize(
    ("title", "message"),
    [
        ({"ru": "Magazin"}, "title needs a text for 'en'"),
        ({"en": "x" * 101}, r"title\['en'\] must be 1-100 characters"),
        ({"en": "Sh\u202eop"}, r"title\['en'\] must not contain control"),
        ({"fr": "Boutique", "en": "Shop"}, "title: unknown locale 'fr'"),
        (3, "title must be str"),
    ],
)
def test_admin_title_refusals(
    app: FastAPI,
    engine: AsyncEngine,
    auth_backend: StubAuthBackend,
    secret_key: str,
    *,
    title: object,
    message: str,
) -> None:
    with pytest.raises(ConfigurationError, match=message):
        Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key, title=title)  # type: ignore[arg-type]


def test_synced_permission_names_stay_english() -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        name = MappingProxyType({"en": "Team", "ru": "Komanda"})
        name_plural = MappingProxyType({"en": "Teams", "ru": "Komandy"})

    registry = Registry()
    registry.add(_resolve(TeamAdmin, locales=("ru", "en"), default_locale="ru"))
    assert expected_permissions(registry)["teams.view"] == "Can view teams"
