"""Export options, settings, parameters and CSV cells (ADR-0022, M38)."""

from __future__ import annotations

import dataclasses
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest

from faststudio import ConfigurationError, ModelAdmin
from faststudio.api._export import cell, guard_formula
from faststudio.api.errors import ApiError
from faststudio.config import resolve_settings
from faststudio.query._params import parse_export_params
from faststudio.registry import RegisteredModel, resolve_model_admin
from tests.factories.models import Team, User


def _resolve(model: type[Any] = User, **options: Any) -> RegisteredModel:
    admin_class = type("Admin", (ModelAdmin,), options, model=model)
    return resolve_model_admin(admin_class, max_page_size=100)


# --------------------------------------------------------------------------- options


def test_export_is_off_by_default() -> None:
    registered = _resolve()
    assert registered.can_export is False
    assert "export" not in registered.extra_permissions
    assert registered.export_fields == registered.list_display


def test_can_export_adds_the_export_permission() -> None:
    registered = _resolve(Team, can_export=True)
    assert registered.can_export is True
    assert registered.extra_permissions["export"] == "Can export teams"


def test_a_declared_export_label_is_kept() -> None:
    registered = _resolve(Team, can_export=True, extra_permissions={"export": "Download teams"})
    assert registered.extra_permissions["export"] == "Download teams"


def test_actions_may_require_the_export_permission() -> None:
    from faststudio.actions import action  # noqa: PLC0415

    @action(label="Mail", permission="export")
    async def mail(request: object, session: object, objects: object) -> None:
        del request, session, objects

    registered = _resolve(Team, can_export=True, actions=(mail,))
    assert registered.actions["mail"].permission == "export"


def test_export_fields_are_validated_like_list_display() -> None:
    registered = _resolve(export_fields=("email", "team_id"), exclude=("password_hash",))
    assert registered.export_fields == ("email", "team_id")


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"can_export": 1}, "can_export must be True or False"),
        ({"export_fields": "email"}, "export_fields"),
        ({"export_fields": ()}, "export_fields must name at least one field"),
        ({"export_fields": ("nope",)}, "export_fields"),
        ({"export_fields": ("email", "email")}, "duplicate field"),
        ({"export_fields": ("password_hash",), "exclude": ("password_hash",)}, "excluded"),
    ],
)
def test_bad_export_options_are_refused(options: dict[str, Any], message: str) -> None:
    with pytest.raises(ConfigurationError, match=message):
        _resolve(**options)


# --------------------------------------------------------------------------- settings


def _settings(secret_key: str, **options: Any) -> Any:
    values: dict[str, Any] = {
        "secret_key": secret_key,
        "title": "T",
        "base_url": "/admin",
        "session_max_age": 3600,
        "secure_cookies": True,
        "max_page_size": 100,
        "max_list_offset": 10_000,
        "show_powered_by": True,
        **options,
    }
    return resolve_settings(**values)


def test_max_export_rows_defaults_and_bounds(secret_key: str) -> None:
    assert _settings(secret_key).max_export_rows == 10_000
    assert _settings(secret_key, max_export_rows=1).max_export_rows == 1
    assert _settings(secret_key, max_export_rows=1_000_000).max_export_rows == 1_000_000
    for bad in (0, 1_000_001, True, "10"):
        with pytest.raises(ConfigurationError, match="max_export_rows"):
            _settings(secret_key, max_export_rows=bad)


# --------------------------------------------------------------------------- parameters


def test_export_parameters() -> None:
    registered = _resolve(search_fields=("email",), list_filter=("is_active",))
    file_format, params = parse_export_params(
        [("format", "csv"), ("q", " ann "), ("ordering", "-id"), ("filter[is_active]", "true")],
        registered,
    )
    assert file_format == "csv"
    assert params.q == "ann"
    assert params.ordering == (("id", True),)
    assert params.filters == {"is_active": True}
    assert parse_export_params([("format", "xlsx")], registered)[0] == "xlsx"


@pytest.mark.parametrize(
    "items",
    [
        [],
        [("format", "CSV")],
        [("format", "csv"), ("format", "csv")],
        [("format", "csv"), ("page", "2")],
        [("format", "csv"), ("parent", "1")],
    ],
)
def test_bad_export_parameters(items: list[tuple[str, str]]) -> None:
    with pytest.raises(ApiError) as caught:
        parse_export_params(items, _resolve())
    assert caught.value.status_code == 400


# --------------------------------------------------------------------------- cells


@pytest.mark.parametrize("start", ["=", "+", "-", "@", "\t", "\r"])
def test_formula_starts_are_escaped(start: str) -> None:
    assert guard_formula(f"{start}1") == f"'{start}1"


def test_other_text_is_unchanged() -> None:
    assert guard_formula("a=b") == "a=b"
    assert guard_formula("") == ""
    assert guard_formula(" =x") == " =x"


def _spec(name: str) -> Any:
    return _resolve().field_specs[name]


def test_cells_use_the_wire_form() -> None:
    registered = _resolve()
    specs = registered.field_specs
    assert cell(specs["login_count"], -5) == "-5"  # numbers are never escaped
    assert cell(specs["is_active"], True) == "true"
    assert cell(specs["bio"], None) == ""
    assert cell(specs["bio"], "=SUM(A1)") == "'=SUM(A1)"
    assert cell(specs["email"], "@x") == "'@x"
    assert cell(specs["team_id"], 3) == "3"  # an integer foreign key


def test_plain_types_are_not_escaped() -> None:
    from faststudio.introspection._fields import FieldSpec  # noqa: PLC0415

    def spec(field_type: str) -> FieldSpec:
        base: FieldSpec = _spec("bio")
        return dataclasses.replace(base, type=field_type)  # type: ignore[arg-type]

    assert cell(spec("decimal"), Decimal("-1.50")) == "-1.50"
    assert cell(spec("date"), date(2026, 1, 2)) == "2026-01-02"
    assert cell(spec("uuid"), UUID(int=1)) == "00000000-0000-0000-0000-000000000001"
    assert cell(spec("json"), {"a": [1, "-x"]}) == '{"a":[1,"-x"]}'
    assert cell(spec("json"), "=x") == "'=x"
