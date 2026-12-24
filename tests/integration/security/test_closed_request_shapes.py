"""Every request shape of the contract stays closed (M69; ADR-0030 §7 finding 31).

The contract checker (``tests/stability/_contract.py``) treats opening a
request shape, ``additionalProperties: false`` turning open, as a widening
it allows. For a request that is a security change, not a compatible one:
an unknown field (``is_admin``) would be accepted and ignored instead of
refused, and a later field of that name would change the meaning of old
requests. So every object a request body can hold, nested ones included,
must keep ``additionalProperties: false``.
"""

from __future__ import annotations

import copy
import inspect
import json
from collections.abc import Iterator, Mapping
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel

from faststudio.schemas import contract
from tests.integration.security._accounts import ORIGIN, AuthAdminFactory
from tests.stability._contract import CURRENT, roles

Schema = Mapping[str, Any]


def _resolve(node: Schema, doc: Schema) -> Schema:
    while "$ref" in node:
        node = doc["$defs"][node["$ref"].removeprefix("#/$defs/")]
    return node


def open_objects(name: str, doc: Schema) -> list[str]:
    """The paths of the objects under request shape `name` that are not closed.

    Follows ``$ref``, ``properties``, ``items`` (both forms), ``anyOf``,
    ``oneOf`` and a schema-valued ``additionalProperties`` (a map: open by
    definition, so reported).
    """
    found: list[str] = []
    seen: set[int] = set()

    def walk(node: Schema, path: str) -> None:
        node = _resolve(node, doc)
        if id(node) in seen:
            return
        seen.add(id(node))
        is_object = node.get("type") == "object" or "properties" in node
        if is_object and node.get("additionalProperties") is not False:
            found.append(path)
        for prop, sub in node.get("properties", {}).items():
            walk(sub, f"{path}.{prop}")
        items = node.get("items")
        if isinstance(items, list):
            for index, sub in enumerate(items):
                walk(sub, f"{path}[{index}]")
        elif isinstance(items, Mapping):
            walk(items, f"{path}[]")
        for key in ("anyOf", "oneOf"):
            for index, sub in enumerate(node.get(key, ())):
                walk(sub, f"{path}|{key}{index}")
        extra = node.get("additionalProperties")
        if isinstance(extra, Mapping):
            walk(extra, f"{path}{{*}}")

    walk({"$ref": f"#/$defs/{name}"}, name)
    return found


def _contract() -> dict[str, Any]:
    doc: dict[str, Any] = json.loads(CURRENT.read_text(encoding="utf-8"))
    return doc


REQUESTS = sorted(name for name, role in roles().items() if role == "request")


def test_the_request_shapes_are_the_four_known_ones() -> None:
    assert REQUESTS == [
        "ActionRequest",
        "ChangePasswordRequest",
        "LoginRequest",
        "SetPasswordRequest",
    ]


def _request_models() -> Iterator[str]:
    for name, value in vars(contract).items():
        if inspect.isclass(value) and issubclass(value, BaseModel) and name.endswith("Request"):
            yield name


def test_every_request_model_is_exported_as_a_request() -> None:
    """A request model exported as a response would escape the check below."""
    assert sorted(_request_models()) == REQUESTS


@pytest.mark.parametrize("name", REQUESTS)
def test_every_request_shape_is_closed(name: str) -> None:
    assert open_objects(name, _contract()) == []


@pytest.mark.parametrize("name", REQUESTS)
def test_the_models_forbid_unknown_fields(name: str) -> None:
    model = getattr(contract, name)
    assert model.model_config.get("extra") == "forbid"


# -- the check itself catches an opened shape ---------------------------------


def _with_nested(doc: dict[str, Any], extra: object) -> dict[str, Any]:
    """`doc` with a nested object (closed or not) added to `ActionRequest`."""
    changed = copy.deepcopy(doc)
    changed["$defs"]["Nested"] = {
        "type": "object",
        "properties": {"x": {"type": "string"}},
        **({} if extra is None else {"additionalProperties": extra}),
    }
    changed["$defs"]["ActionRequest"]["properties"]["options"] = {
        "anyOf": [{"items": {"$ref": "#/$defs/Nested"}, "type": "array"}, {"type": "null"}]
    }
    return changed


@pytest.mark.parametrize(
    ("extra", "found"),
    [
        pytest.param(False, [], id="nested-closed"),
        pytest.param(None, ["ActionRequest.options|anyOf0[]"], id="nested-default-open"),
        pytest.param(True, ["ActionRequest.options|anyOf0[]"], id="nested-opened"),
        pytest.param(
            {"type": "string"},
            ["ActionRequest.options|anyOf0[]"],
            id="nested-map",
        ),
    ],
)
def test_a_nested_open_object_is_reported(extra: object, found: list[str]) -> None:
    assert open_objects("ActionRequest", _with_nested(_contract(), extra)) == found


def test_an_opened_top_level_shape_is_reported() -> None:
    doc = copy.deepcopy(_contract())
    del doc["$defs"]["LoginRequest"]["additionalProperties"]
    assert open_objects("LoginRequest", doc) == ["LoginRequest"]


def test_tuple_form_items_are_followed() -> None:
    doc = copy.deepcopy(_contract())
    doc["$defs"]["ActionRequest"]["properties"]["pks"]["items"] = [
        {"type": "string"},
        {"type": "object"},
    ]
    assert open_objects("ActionRequest", doc) == ["ActionRequest.pks[1]"]


# -- over HTTP: the allowed and the refused body ------------------------------


@pytest.mark.parametrize(
    ("body", "status"),
    [
        pytest.param({"username": "admin", "password": "pw-admin"}, 200, id="allowed"),
        pytest.param(
            {"username": "admin", "password": "pw-admin", "is_admin": True}, 422, id="extra-field"
        ),
    ],
)
async def test_login_refuses_an_unknown_field(
    app: FastAPI, make_auth_admin: AuthAdminFactory, body: dict[str, object], status: int
) -> None:
    make_auth_admin()
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as http:
        await http.get("/admin/api/v1/auth/me")
        response = await http.post(
            "/admin/api/v1/auth/login",
            json=body,
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
    assert response.status_code == status, response.text
    if status == 422:
        [issue] = response.json()["error"]["details"]
        assert (issue["loc"], issue["type"]) == (["body", "is_admin"], "extra_forbidden")
