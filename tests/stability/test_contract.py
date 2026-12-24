"""The contract stays additive against its frozen baseline (ADR-0029 §1.2, §5)."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.stability import _contract, contract_baseline
from tests.stability._contract import Role, check

# --------------------------------------------------------------------------- the real contract


def test_committed_contract_is_compatible_with_the_baseline() -> None:
    errors = _contract.check_files()
    assert not errors, "Breaking contract change:\n" + _contract.format_errors(errors)


def test_baseline_records_the_current_contract() -> None:
    """Additions are recorded too, so a later removal of them is caught."""
    assert _contract.BASELINE.read_text(encoding="utf-8") == _contract.CURRENT.read_text(
        encoding="utf-8"
    ), "Run `uv run python -m tests.stability.contract_baseline --write`."


def test_every_exported_shape_has_a_role() -> None:
    schema = _contract.load(_contract.CURRENT)
    assert set(schema["properties"]) == set(_contract.roles())
    assert {n for n, r in _contract.roles().items() if r == "request"} == {
        "ActionRequest",
        "ChangePasswordRequest",
        "LoginRequest",
        "SetPasswordRequest",
    }


def test_open_enum_locations_exist_in_the_baseline() -> None:
    defs = _contract.load(_contract.BASELINE)["$defs"]
    for location in _contract.OPEN_RESPONSE_ENUMS:
        owner, _, prop = location.partition(".")
        assert owner in defs, location
        assert not prop or prop in defs[owner]["properties"], location


def _real() -> dict[str, Any]:
    return _contract.load(_contract.BASELINE)


def test_removing_a_response_property_from_the_real_baseline_is_rejected() -> None:
    new = _real()
    del new["$defs"]["ListResponse"]["properties"]["total"]
    new["$defs"]["ListResponse"]["required"].remove("total")
    assert check(_real(), new) == ["ListResponse.total: property removed"]


def test_removing_a_nested_optional_property_from_the_real_baseline_is_rejected() -> None:
    new = _real()
    del new["$defs"]["FieldMeta"]["properties"]["upload"]
    errors = check(_real(), new)
    assert "MetaResponse.models[].fields[].upload: property removed" in errors


def test_a_new_field_type_is_accepted_and_a_new_placement_is_not() -> None:
    new = _real()
    new["$defs"]["FieldType"]["enum"].append("color")
    new["$defs"]["ActionMeta"]["properties"]["placement"]["enum"].append("menu")
    errors = check(_real(), new)
    assert errors == [
        "MetaResponse.models[].actions[].placement: new values ['menu'] in a closed "
        "response enum (ActionMeta.placement)"
    ]


# --------------------------------------------------------------------------- synthetic schemas

SHAPES: dict[str, Role] = {"Req": "request", "Resp": "response", "SpaConfig": "response"}


def _doc(**defs: dict[str, Any]) -> dict[str, Any]:
    return {"$defs": defs}


def _obj(required: tuple[str, ...] = (), *, closed: bool = True, **props: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": props, "required": list(required)}
    if closed:
        schema["additionalProperties"] = False
    return schema


STR: dict[str, Any] = {"type": "string"}
INT: dict[str, Any] = {"type": "integer"}
NULL: dict[str, Any] = {"type": "null"}


def _base() -> dict[str, Any]:
    return _doc(
        Req=_obj(
            ("name",),
            name={"type": "string", "maxLength": 10, "minLength": 1},
            count={"type": "integer", "minimum": 1, "maximum": 5},
            kind={"type": "string", "enum": ["a", "b"]},
            either={"anyOf": [STR, INT]},
            ratio={"type": "number"},
            tags={"type": "array", "items": STR, "maxItems": 3, "minItems": 1},
            mode={"type": "string", "default": "fast"},
            extra=_obj(closed=False),
        ),
        Resp=_obj(
            ("id", "kind", "label", "child"),
            id=STR,
            kind={"type": "string", "enum": ["x", "y"]},
            label={"anyOf": [STR, NULL]},
            child={"$ref": "#/$defs/Child"},
            note=STR,
        ),
        Child=_obj(("value",), value=INT),
    )


Mutation = Callable[[dict[str, Any]], object]


def _errors(mutate: Mutation) -> list[str]:
    new = _base()
    mutate(new)
    return check(_base(), new, shapes=SHAPES)


def _req(new: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = new["$defs"]["Req"]["properties"]
    return props


def _resp(new: dict[str, Any]) -> dict[str, Any]:
    props: dict[str, Any] = new["$defs"]["Resp"]["properties"]
    return props


def test_an_unchanged_schema_passes() -> None:
    assert _errors(lambda _: None) == []


def _swap(
    d: dict[str, Any],
    dropped: str | None,
    setting: tuple[str, str, dict[str, Any]],
    *,
    required: bool = False,
) -> None:
    """Drop a `$def` and set one property, optionally making it required."""
    if dropped is not None:
        del d["$defs"][dropped]
    owner, name, schema = setting
    d["$defs"][owner]["properties"][name] = schema
    if required:
        d["$defs"][owner]["required"].append(name)


REJECTED: dict[str, tuple[Mutation, str]] = {
    "removed top-level $def": (
        lambda d: d["$defs"].pop("Req"),
        "Req: top-level request shape removed",
    ),
    "removed nested $def": (
        lambda d: _swap(d, "Child", ("Resp", "child", STR)),
        "Resp.child: may now send string (type changed, optional or nullable)",
    ),
    "removed request property": (
        lambda d: _req(d).pop("ratio"),
        "Req.ratio: property removed",
    ),
    "request property became required": (
        lambda d: d["$defs"]["Req"]["required"].append("count"),
        "Req.count: became required",
    ),
    "new required request property": (
        lambda d: _swap(d, None, ("Req", "token", STR), required=True),
        "Req.token: new required property",
    ),
    "request enum value removed": (
        lambda d: _req(d)["kind"].__setitem__("enum", ["a"]),
        "Req.kind: enum values removed: ['b']",
    ),
    "request enum added to a free value": (
        lambda d: _req(d)["mode"].__setitem__("enum", ["fast"]),
        "Req.mode: now limited to ['fast']",
    ),
    "request type union shrunk": (
        lambda d: _req(d).__setitem__("either", STR),
        "Req.either: no longer accepts integer",
    ),
    "request property type changed": (
        lambda d: _req(d).__setitem__("ratio", STR),
        "Req.ratio: no longer accepts number",
    ),
    "request number became integer": (
        lambda d: _req(d).__setitem__("ratio", INT),
        "Req.ratio: no longer accepts number",
    ),
    "request maxLength lowered": (
        lambda d: _req(d)["name"].__setitem__("maxLength", 9),
        "Req.name: maxLength 10 -> 9",
    ),
    "request minLength raised": (
        lambda d: _req(d)["name"].__setitem__("minLength", 2),
        "Req.name: minLength 1 -> 2",
    ),
    "request maximum lowered": (
        lambda d: _req(d)["count"].__setitem__("maximum", 4),
        "Req.count: maximum 5 -> 4",
    ),
    "request minimum raised": (
        lambda d: _req(d)["count"].__setitem__("minimum", 2),
        "Req.count: minimum 1 -> 2",
    ),
    "request new maximum": (
        lambda d: _req(d)["ratio"].__setitem__("maximum", 1),
        "Req.ratio: maximum None -> 1",
    ),
    "request maxItems lowered": (
        lambda d: _req(d)["tags"].__setitem__("maxItems", 2),
        "Req.tags: maxItems 3 -> 2",
    ),
    "request item type narrowed": (
        lambda d: _req(d)["tags"].__setitem__("items", {"type": "string", "maxLength": 5}),
        "Req.tags[]: maxLength None -> 5",
    ),
    "request pattern added": (
        lambda d: _req(d)["name"].__setitem__("pattern", "^[a-z]+$"),
        "Req.name: pattern changed",
    ),
    "request additionalProperties closed": (
        lambda d: _req(d)["extra"].__setitem__("additionalProperties", False),
        "Req.extra: additionalProperties closed",
    ),
    "request additionalProperties narrowed": (
        lambda d: _req(d)["extra"].__setitem__("additionalProperties", INT),
        "Req.extra{*}: no longer accepts any",
    ),
    "request default changed": (
        lambda d: _req(d)["mode"].__setitem__("default", "slow"),
        "Req.mode: default changed",
    ),
    "removed response property": (
        lambda d: _resp(d).pop("note"),
        "Resp.note: property removed",
    ),
    "response property became optional": (
        lambda d: d["$defs"]["Resp"]["required"].remove("id"),
        "Resp.id: was required, became optional",
    ),
    "response property became nullable": (
        lambda d: _resp(d).__setitem__("id", {"anyOf": [STR, NULL]}),
        "Resp.id: may now send null (type changed, optional or nullable)",
    ),
    "response property type changed": (
        lambda d: _resp(d).__setitem__("id", INT),
        "Resp.id: may now send integer (type changed, optional or nullable)",
    ),
    "nested response property type changed": (
        lambda d: d["$defs"]["Child"]["properties"].__setitem__("value", STR),
        "Resp.child.value: may now send string (type changed, optional or nullable)",
    ),
    "new value in a closed response enum": (
        lambda d: _resp(d)["kind"]["enum"].append("z"),
        "Resp.kind: new values ['z'] in a closed response enum (Resp.kind)",
    ),
    "response enum dropped": (
        lambda d: _resp(d)["kind"].pop("enum"),
        "Resp.kind: no longer limited to ['x', 'y']",
    ),
}


@pytest.mark.parametrize(("mutate", "expected"), REJECTED.values(), ids=REJECTED.keys())
def test_breaking_changes_are_rejected(mutate: Mutation, expected: str) -> None:
    assert _errors(mutate) == [expected]


def _add_optional_request_property(d: dict[str, Any]) -> None:
    _req(d)["comment"] = STR


def _add_required_response_property(d: dict[str, Any]) -> None:
    _resp(d)["created"] = STR
    d["$defs"]["Resp"]["required"].append("created")


def _add_shape(d: dict[str, Any]) -> None:
    d["$defs"]["Other"] = _obj(("a",), a=STR)


def _rename_nested_def(d: dict[str, Any]) -> None:
    d["$defs"]["Kid"] = d["$defs"].pop("Child")
    _resp(d)["child"] = {"$ref": "#/$defs/Kid"}


def _widen_request(d: dict[str, Any]) -> None:
    props = _req(d)
    props["name"]["maxLength"] = 20
    props["name"].pop("minLength")
    props["count"]["maximum"] = 50
    props["kind"]["enum"].append("c")
    props["either"]["anyOf"].append(NULL)
    props["ratio"] = {"anyOf": [{"type": "number"}, NULL]}
    props["tags"].pop("maxItems")
    d["$defs"]["Req"]["required"].remove("name")
    d["$defs"]["Req"].pop("additionalProperties")


def _narrow_response(d: dict[str, Any]) -> None:
    props = _resp(d)
    props["label"] = STR
    props["kind"]["enum"] = ["x"]
    d["$defs"]["Resp"]["required"].append("note")


def _change_spa_config(d: dict[str, Any]) -> None:
    d["$defs"]["SpaConfig"] = _obj(("b",), b=INT)


ACCEPTED: dict[str, Mutation] = {
    "new optional request property": _add_optional_request_property,
    "new required response property": _add_required_response_property,
    "new response property": lambda d: _resp(d).__setitem__("extra", INT),
    "new $def": _add_shape,
    "renamed nested $def, same shape": _rename_nested_def,
    "wider request types, enums, bounds and unions": _widen_request,
    "narrower response": _narrow_response,
    "descriptions and titles": lambda d: _resp(d)["id"].__setitem__("description", "new text"),
}


@pytest.mark.parametrize("mutate", ACCEPTED.values(), ids=ACCEPTED.keys())
def test_additive_changes_are_accepted(mutate: Mutation) -> None:
    assert _errors(mutate) == []


def test_spa_config_is_not_covered() -> None:
    old = _doc(SpaConfig=_obj(("a",), a=STR))
    new = _doc(SpaConfig=_obj(("b",), b=INT))
    assert check(old, new, shapes=SHAPES) == []


@pytest.mark.parametrize(
    ("location", "values"),
    [("FieldType", None), ("WidgetMeta.kind", "kind"), ("Plain.kind", "kind")],
)
def test_only_declared_open_response_enums_take_new_values(
    location: str, values: str | None
) -> None:
    owner, _, prop = location.partition(".")
    enum: dict[str, Any] = {"type": "string", "enum": ["a"]}
    owner_def = enum if values is None else _obj((prop,), closed=True, **{prop: enum})
    old = _doc(Resp=_obj(("f",), f={"$ref": f"#/$defs/{owner}"}), **{owner: owner_def})
    new = copy.deepcopy(old)
    target = new["$defs"][owner] if values is None else new["$defs"][owner]["properties"][prop]
    target["enum"].append("b")
    errors = check(old, new, shapes=SHAPES)
    if location in _contract.OPEN_RESPONSE_ENUMS:
        assert errors == []
    else:
        assert errors == [f"Resp.f.{prop}: new values ['b'] in a closed response enum ({location})"]


def _tagged(*tags: str) -> dict[str, Any]:
    union = {
        "discriminator": {
            "propertyName": "kind",
            "mapping": {tag: f"#/$defs/{tag.title()}Data" for tag in tags},
        },
        "oneOf": [{"$ref": f"#/$defs/{tag.title()}Data"} for tag in tags],
    }
    members = {
        f"{tag.title()}Data": _obj(("kind",), kind={"const": tag, "type": "string"}) for tag in tags
    }
    return {"Resp": {"$ref": "#/$defs/WidgetData"}, "WidgetData": union, **members}


def test_a_new_widget_kind_is_accepted() -> None:
    old, new = {"$defs": _tagged("metric")}, {"$defs": _tagged("metric", "chart")}
    assert check(old, new, shapes=SHAPES) == []


def test_a_removed_widget_kind_is_rejected() -> None:
    old, new = {"$defs": _tagged("metric", "chart")}, {"$defs": _tagged("metric")}
    assert check(old, new, shapes=SHAPES) == ["Resp: member 'chart' removed"]


def test_a_changed_widget_member_is_rejected() -> None:
    old, new = {"$defs": _tagged("metric")}, {"$defs": _tagged("metric")}
    new["$defs"]["MetricData"]["properties"]["value"] = INT
    new["$defs"]["MetricData"]["required"] = ["kind", "value"]
    old["$defs"]["MetricData"]["properties"]["value"] = STR
    assert check(old, new, shapes=SHAPES) == [
        "Resp<metric>.value: may now send integer (type changed, optional or nullable)"
    ]


def test_a_new_member_of_a_closed_response_union_is_rejected() -> None:
    old = {"$defs": {**_tagged("metric"), "Resp": {"$ref": "#/$defs/Closed"}}}
    old["$defs"]["Closed"] = old["$defs"].pop("WidgetData")
    new = copy.deepcopy(old)
    new["$defs"]["Closed"]["discriminator"]["mapping"]["chart"] = "#/$defs/ChartData"
    new["$defs"]["ChartData"] = _obj(("kind",), kind={"const": "chart", "type": "string"})
    assert check(old, new, shapes=SHAPES) == ["Resp: new members ['chart'] in a closed union"]


def test_a_shared_def_is_checked_in_both_roles() -> None:
    shared = _obj(("a",), a=STR)
    old = _doc(
        Req=_obj(("s",), s={"$ref": "#/$defs/S"}), Resp=_obj(("s",), s={"$ref": "#/$defs/S"})
    )
    old["$defs"]["S"] = shared
    new = copy.deepcopy(old)
    new["$defs"]["S"]["properties"]["b"] = INT
    new["$defs"]["S"]["required"].append("b")
    assert check(old, new, shapes=SHAPES) == ["Req.s.b: new required property"]


@pytest.mark.parametrize(
    "link", [{"anyOf": [{"$ref": "#/$defs/Node"}, NULL]}, {"$ref": "#/$defs/Node"}]
)
def test_recursive_defs_terminate(link: dict[str, Any]) -> None:
    old = _doc(Resp=_obj(("n",), n={"$ref": "#/$defs/Node"}), Node=_obj((), next=link))
    assert check(old, copy.deepcopy(old), shapes=SHAPES) == []


@pytest.mark.parametrize(
    ("role", "old_type", "new_type", "expected"),
    [
        ("request", ["string", "null"], "string", ["Req.f: no longer accepts null"]),
        ("request", "string", ["string", "null"], []),
        (
            "response",
            "string",
            ["string", "null"],
            ["Resp.f: may now send null (type changed, optional or nullable)"],
        ),
        ("response", ["string", "null"], "string", []),
    ],
)
def test_type_lists_are_unions(
    role: Role, old_type: object, new_type: object, expected: list[str]
) -> None:
    name = "Req" if role == "request" else "Resp"
    old = _doc(**{name: _obj(("f",), f={"type": old_type})})
    new = _doc(**{name: _obj(("f",), f={"type": new_type})})
    assert check(old, new, shapes=SHAPES) == expected


# --------------------------------------------------------------------------- the entry point


@pytest.fixture
def files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    baseline, current = tmp_path / "contract" / "baseline.json", tmp_path / "current.json"
    monkeypatch.setattr(contract_baseline, "BASELINE", baseline)
    monkeypatch.setattr(contract_baseline, "CURRENT", current)
    return baseline, current


def _write(path: Path, schema: dict[str, Any]) -> str:
    text = json.dumps(schema, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    return text


def test_write_creates_a_missing_baseline(files: tuple[Path, Path]) -> None:
    baseline, current = files
    text = _write(current, _real())
    assert contract_baseline.main([]) == 1
    assert not baseline.exists()
    assert contract_baseline.main(["--write"]) == 0
    assert baseline.read_text(encoding="utf-8") == text
    assert contract_baseline.main([]) == 0


def test_write_records_additions(files: tuple[Path, Path]) -> None:
    baseline, current = files
    baseline.parent.mkdir()
    _write(baseline, _real())
    added = _real()
    added["$defs"]["ListResponse"]["properties"]["next"] = {"type": "integer"}
    text = _write(current, added)
    assert contract_baseline.main([]) == 1  # behind: additions not recorded yet
    assert contract_baseline.main(["--write"]) == 0
    assert baseline.read_text(encoding="utf-8") == text


def test_write_refuses_a_breaking_change(
    files: tuple[Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    baseline, current = files
    baseline.parent.mkdir()
    before = _write(baseline, _real())
    broken = _real()
    del broken["$defs"]["Row"]["properties"]["pk"]
    _write(current, broken)
    assert contract_baseline.main(["--write"]) == 1
    assert baseline.read_text(encoding="utf-8") == before
    assert "Row.pk: property removed" in capsys.readouterr().err
    assert contract_baseline.main([]) == 1


def test_usage_errors(files: tuple[Path, Path]) -> None:
    del files
    assert contract_baseline.main(["--force"]) == 2
