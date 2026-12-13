"""Export options, settings, parameters and CSV cells (ADR-0022, M38)."""

from __future__ import annotations

import ast
import dataclasses
import subprocess
import sys
from collections.abc import AsyncGenerator, MutableMapping
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import String

from faststudio import ConfigurationError, ModelAdmin
from faststudio.api._export import _Columns, cell, guard_formula
from faststudio.api.errors import ApiError
from faststudio.config import resolve_settings
from faststudio.fields import FieldAdapter
from faststudio.introspection._fields import Choice
from faststudio.query._params import parse_export_params
from faststudio.registry import RegisteredModel, resolve_model_admin
from tests.factories.models import Post, Role, Team, User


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


def test_many_to_many_fields_cannot_be_exported() -> None:
    with pytest.raises(ConfigurationError, match="export_fields"):
        _resolve(Post, export_fields=("id", "tags"))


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
    assert cell(spec("json"), -5) == "-5"  # a JSON number is a number


def _adapted(field_type: str) -> Any:
    adapter = FieldAdapter(
        match=String,
        field_type=field_type,  # type: ignore[arg-type]
        to_python=lambda value: value,
        to_wire=lambda value: value,  # passes stored text through
    )
    return dataclasses.replace(_spec("bio"), type=field_type, adapter=adapter)


@pytest.mark.parametrize("field_type", ["decimal", "date", "datetime", "time", "uuid"])
@pytest.mark.parametrize("text", ["=1+1", "+1", "-1+cmd", "@x", "\t1", "\r1", "-"])
def test_adapted_text_of_any_type_is_escaped(field_type: str, text: str) -> None:
    assert cell(_adapted(field_type), text) == "'" + text


def test_negative_decimals_are_left_as_numbers() -> None:
    for text in ("-1", "-1.50", "-2e3", "-2.5E-3"):
        assert cell(_adapted("decimal"), text) == text
    assert cell(_adapted("date"), "-1") == "'-1"  # only decimals may start with `-`
    assert cell(_adapted("decimal"), "-1.") == "'-1."


def test_enum_values_are_escaped() -> None:
    spec = _resolve().field_specs["role"]
    assert cell(spec, Role.ADMIN) == "ADMIN"
    adapter = FieldAdapter(
        match=String,
        field_type="enum",
        to_python=lambda value: value,
        to_wire=lambda value: value,
        choices=(("-x", "Minus"), ("=y", "Equals")),
    )
    choices = tuple(Choice(value, text) for value, text in adapter.choices or ())
    adapted = dataclasses.replace(spec, adapter=adapter, choices=choices)
    assert cell(adapted, "-x") == "'-x"
    assert cell(adapted, "=y") == "'=y"


def test_string_foreign_keys_are_escaped() -> None:
    spec = _spec("team_id")
    assert spec.relation is not None
    keyed = dataclasses.replace(
        spec, relation=dataclasses.replace(spec.relation, value_type="string")
    )
    assert cell(keyed, "@k") == "'@k"
    assert cell(keyed, "k") == "k"


def test_headers_and_labels_are_escaped() -> None:
    registered = _resolve(
        export_fields=("email", "team_id"),
        column_labels={"email": "=cmd", "team_id": "@Team"},
    )
    columns = _Columns(registered, frozenset({"team_id"}))
    assert columns.header() == ["'=cmd", "'@Team", "'@Team (label)"]
    # A label falls back to the key of a hidden target: a string key is escaped too.
    obj = User(email="+a", team_id=1)
    assert columns.values(obj, {"team_id": "=k"}) == ["'+a", "1", "'=k"]


# --------------------------------------------------------------------------- Excel


def test_core_never_imports_openpyxl() -> None:
    """Only building an Excel file imports the `excel` extra (ADR-0022 §9)."""
    code = (
        "import sys\n"
        "import faststudio, faststudio.api._app, faststudio.api.export, faststudio.cli\n"
        "import faststudio.api._export as export\n"
        "assert export.available_formats() == ('csv', 'xlsx')\n"
        "loaded = sorted(m for m in sys.modules if m.split('.')[0] == 'openpyxl')\n"
        "assert not loaded, loaded\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr


def test_only_the_export_module_imports_openpyxl() -> None:
    """No other module may import the `excel` extra, even lazily (plan v0.4, constraint 2)."""
    package = Path(__file__).resolve().parents[2] / "src" / "faststudio"
    importers = []
    for path in sorted(package.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            else:
                continue
            if any(name.split(".")[0] == "openpyxl" for name in names):
                importers.append(path.relative_to(package).as_posix())
    assert importers, "the scan found no import at all"
    assert set(importers) == {"api/_export.py"}


def test_available_formats_follow_the_extra(monkeypatch: pytest.MonkeyPatch) -> None:
    from faststudio.api import _export  # noqa: PLC0415

    assert _export.available_formats() == ("csv", "xlsx")
    monkeypatch.setattr(_export, "_has_openpyxl", lambda: False)
    assert _export.available_formats() == ("csv",)


def test_xlsx_text_drops_control_characters_and_caps_the_length() -> None:
    from faststudio.api._export import XLSX_CELL_LIMIT, xlsx_text  # noqa: PLC0415

    assert xlsx_text("a\x00b\x0bc\x1fd") == "abcd"
    assert xlsx_text("tab\tand\nnewline") == "tab\tand\nnewline"  # allowed in cells
    assert xlsx_text("=SUM(A1)") == "=SUM(A1)"  # typed as a string cell instead
    assert len(xlsx_text("x" * (XLSX_CELL_LIMIT + 10))) == XLSX_CELL_LIMIT


async def test_stream_clean_up_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    """A hanging clean-up gives up after CLOSE_TIMEOUT and still frees the slot."""
    import anyio  # noqa: PLC0415

    from faststudio.api import _export  # noqa: PLC0415

    monkeypatch.setattr(_export, "CLOSE_TIMEOUT", 0.05)
    released: list[bool] = []

    async def body() -> AsyncGenerator[bytes, None]:
        try:
            yield b"first"
            yield b"second"
        finally:
            await anyio.sleep(30)  # e.g. a database that never answers the close

    response = _export.ExportResponse(
        body(), release=lambda: released.append(True), media_type="text/csv", headers={}
    )

    async def receive() -> dict[str, Any]:
        await anyio.sleep_forever()
        raise AssertionError  # pragma: no cover

    async def send(message: MutableMapping[str, Any]) -> None:
        if message.get("body") == b"first":
            raise OSError("client went away")

    scope = {"type": "http", "asgi": {"version": "3.0"}}
    with anyio.fail_after(5), pytest.raises(OSError, match="client went away"):
        await response(scope, receive, send)
    assert released == [True]
