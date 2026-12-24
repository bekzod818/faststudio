"""The Python API pins: collectors, normaliser and mutation tests (ADR-0029 §1.1, M67).

Each mutation test makes an unreviewed change to the public surface with
``monkeypatch`` and checks that the collector no longer matches the
committed table, so ``test_pins.py`` would fail on it.
"""

from __future__ import annotations

import dataclasses
import datetime
import decimal
import enum
import getpass
import inspect
import json
import re
import time
import typing
from collections.abc import Callable, Iterator
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Literal

import pytest

import faststudio
from faststudio.admin import Admin
from faststudio.auth.capabilities import ALL
from faststudio.auth.passwords import hash_password
from faststudio.dashboard import Chart
from faststudio.exceptions import FastStudioError
from faststudio.model_admin import OPTION_NAMES, ModelAdmin
from faststudio.security.rate_limit import RateLimitDecision, RateLimiter
from faststudio.storage import Storage
from tests.stability import _python_api
from tests.stability._python_api import (
    TABLES,
    callable_entry,
    canonical_objects,
    collect_exceptions,
    collect_literals,
    collect_protocols,
    collect_signatures,
    defining_path,
    nested_literals,
    normalise,
    type_namespace,
)
from tests.stability._tables import path_for, render
from tests.unit.test_package import FROZEN_MODULES, V0_5_SIGNATURES

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src" / "faststudio"


def committed(name: str) -> dict[str, typing.Any]:
    data: dict[str, typing.Any] = json.loads(path_for(name).read_text(encoding="utf-8"))
    return data


def as_json(value: object) -> dict[str, typing.Any]:
    """The collector's output as it would be written (JSON round trip)."""
    data: dict[str, typing.Any] = json.loads(render(value))
    return data


@pytest.fixture(autouse=True)
def fresh_namespaces() -> Iterator[None]:
    """Annotation namespaces are cached per module; mutations must see a fresh one."""
    type_namespace.cache_clear()
    yield
    type_namespace.cache_clear()


# ---------------------------------------------------------------- coverage of the tables


def test_the_module_registers_the_four_tables() -> None:
    assert set(TABLES) == {
        "python_signatures",
        "python_protocols",
        "python_exceptions",
        "python_literals",
    }


def _public_names() -> list[str]:
    names = [f"{module}.{name}" for module, names in FROZEN_MODULES.items() for name in names]
    return names + [f"faststudio.{name}" for name in faststudio.__all__]


@pytest.mark.parametrize("path", sorted(_public_names()))
def test_every_public_name_is_in_python_signatures(path: str) -> None:
    table = committed("python_signatures")
    owners = [key for key, entry in table.items() if key == path or path in entry["aliases"]]
    assert len(owners) == 1, owners


def test_each_object_is_recorded_once_under_its_defining_module() -> None:
    table = committed("python_signatures")
    entry = table["faststudio.auth.validators.CommonPasswordValidator"]
    assert entry["public"] is True
    assert entry["aliases"] == ["faststudio.contrib.auth.CommonPasswordValidator"]
    assert "faststudio.contrib.auth.CommonPasswordValidator" not in table
    # Defined in a module that is not itself public: recorded there, not public.
    limiter = table["faststudio.security.rate_limit.RateLimiter"]
    assert (limiter["public"], limiter["aliases"]) == (False, ["faststudio.RateLimiter"])


def test_defining_path_follows_the_import_chain_for_constants() -> None:
    assert defining_path("faststudio", "ALL", ALL) == "faststudio.auth.capabilities.ALL"
    assert (
        defining_path("faststudio.contrib.auth", "DEFAULT_VALIDATORS", object())
        == "faststudio.auth.validators.DEFAULT_VALIDATORS"
    )
    with pytest.raises(LookupError):
        defining_path("faststudio", "no_such_name", object())


@pytest.mark.parametrize("path", sorted(V0_5_SIGNATURES))
def test_python_signatures_extends_v0_5_signatures(path: str) -> None:
    fields = committed("python_signatures")[path]["fields"]
    positional = [f["name"] for f in fields if not f["kw_only"]]
    keyword = [f["name"] for f in fields if f["kw_only"]]
    assert (positional, keyword) == V0_5_SIGNATURES[path]
    assert all("has_default" in f for f in fields)


@pytest.mark.parametrize(
    ("path", "fields"),
    [
        ("faststudio.auth.backend.AuthenticatedUser", ["id", "username", "auth_version"]),
        ("faststudio.security.rate_limit.RateLimitDecision", ["allowed", "retry_after"]),
    ],
)
def test_positional_dataclasses_record_their_field_order(path: str, fields: list[str]) -> None:
    entry = committed("python_signatures")[path]
    assert entry["kind"] == "dataclass"
    assert [f["name"] for f in entry["fields"]] == fields
    assert not any(f["kw_only"] for f in entry["fields"])


def test_write_intent_is_recorded_keyword_only() -> None:
    entry = committed("python_signatures")["faststudio.auth.guard.WriteIntent"]
    assert [f["name"] for f in entry["fields"]] == ["model", "obj", "action", "changes"]
    assert all(f["kw_only"] and not f["has_default"] for f in entry["fields"])


def test_model_admin_records_every_option_and_hook() -> None:
    entry = committed("python_signatures")["faststudio.model_admin.ModelAdmin"]
    assert set(entry["attributes"]) == OPTION_NAMES
    assert entry["attributes"]["page_size"] == {
        "annotation": "ClassVar[int]",
        "default": 25,
        "has_default": True,
    }
    assert entry["attributes"]["model"]["has_default"] is False
    hooks = {name for name, m in entry["members"].items() if m["kind"] == "classmethod"}
    assert {"visible_rows", "has_view_permission", "has_delete_permission"} <= hooks


def test_admin_records_its_init() -> None:
    entry = committed("python_signatures")["faststudio.admin.Admin"]
    params = {p["name"]: p for p in entry["init"]["parameters"]}
    assert params["app"]["kind"] == "positional-or-keyword"
    assert params["theme"] == {
        "annotation": "Theme | None",
        "default": None,
        "has_default": True,
        "kind": "keyword-only",
        "name": "theme",
    }
    assert params["base_url"]["default"] == "/admin"


def test_protocols_are_not_expanded_in_python_signatures() -> None:
    entry = committed("python_signatures")["faststudio.storage.Storage"]
    assert entry == {"aliases": [], "kind": "protocol", "public": True, "see": "python_protocols"}


def test_every_public_protocol_is_in_python_protocols() -> None:
    signatures = committed("python_signatures")
    protocols = {path for path, entry in signatures.items() if entry["kind"] == "protocol"}
    assert protocols == set(committed("python_protocols"))
    assert "faststudio.auth.capabilities.PermissionBackend" in protocols


@pytest.mark.parametrize(
    "name",
    [
        "ActionRefused",
        "ConfigurationError",
        "FastStudioError",
        "RateLimiterUnavailable",
        "StorageUnavailable",
        "StoreUnavailable",
        "WriteRefused",
    ],
)
def test_python_exceptions_covers_the_host_facing_exceptions(name: str) -> None:
    table = committed("python_exceptions")
    (path,) = [key for key in table if key.endswith(f".{name}")]
    mro = table[path]["mro"]
    assert mro[0] == path
    assert mro[-1] == "builtins.BaseException"


def test_python_exceptions_is_every_public_exception_class() -> None:
    exceptions = {
        path
        for path, (obj, _) in canonical_objects().items()
        if isinstance(obj, type) and issubclass(obj, BaseException)
    }
    assert exceptions == set(committed("python_exceptions"))


@pytest.mark.parametrize(
    ("location", "values"),
    [
        ("faststudio.auth.guard.WriteAction", ["create", "delete", "update"]),
        ("faststudio.auth.guard.RefusalCode", ["last_admin", "self_lockout"]),
        ("faststudio.dashboard.Chart.kind", ["bar", "line"]),
        ("faststudio.dashboard.Chart.bucket", ["day", "month", "week"]),
        ("faststudio.dashboard.Metric.aggregate", ["avg", "count", "max", "min", "sum"]),
        ("faststudio.auth.guard.WriteRefused.__init__(code)", ["last_admin", "self_lockout"]),
        ("faststudio.audit.AuditEvent.effect", ["created", "deleted", "updated"]),
    ],
)
def test_python_literals_records_aliases_and_their_uses(location: str, values: list[str]) -> None:
    assert committed("python_literals")[location]["values"] == values


def test_python_literals_names_the_alias_behind_a_use() -> None:
    table = committed("python_literals")
    assert table["faststudio.auth.guard.WriteIntent.action"]["aliases"] == [
        "faststudio.auth.guard.WriteAction"
    ]
    assert table["faststudio.auth.guard.WriteAction"]["exported"] is True
    # A private alias used in a public field is listed too, marked as such.
    assert table["faststudio.dashboard._ChartKind"]["exported"] is False


def test_a_generated_dataclass_init_is_not_repeated_in_python_literals() -> None:
    assert "faststudio.dashboard.Chart.__init__(kind)" not in committed("python_literals")


@pytest.mark.parametrize("name", sorted(TABLES))
def test_tables_hold_no_memory_addresses(name: str) -> None:
    text = path_for(name).read_text(encoding="utf-8")
    assert not re.search(r"0x[0-9a-f]{4,}|object at ", text)


# ---------------------------------------------------------------- optional Protocol members


def _optional() -> list[tuple[str, str, dict[str, str]]]:
    return [
        (protocol, name, facts)
        for protocol, members in _python_api._OPTIONAL_MEMBERS.items()
        for name, facts in members.items()
    ]


@pytest.mark.parametrize(("protocol", "name", "facts"), _optional())
def test_an_optional_member_is_not_declared_on_its_protocol(
    protocol: str, name: str, facts: dict[str, str]
) -> None:
    del facts
    entry = committed("python_protocols")[protocol]
    assert name not in entry["required"]
    assert name in entry["optional"]


@pytest.mark.parametrize(("protocol", "name", "facts"), _optional())
def test_an_optional_member_is_looked_up_with_getattr(
    protocol: str, name: str, facts: dict[str, str]
) -> None:
    del protocol, facts
    pattern = re.compile(rf'getattr\(\w+, "{re.escape(name)}"')
    sources = (p.read_text(encoding="utf-8") for p in SRC.rglob("*.py"))
    assert any(pattern.search(source) for source in sources)


@pytest.mark.parametrize(("protocol", "name", "facts"), _optional())
def test_an_optional_member_is_documented(protocol: str, name: str, facts: dict[str, str]) -> None:
    del protocol
    where = facts["documented_in"]
    if where.startswith("docs/"):
        text = (REPO / where).read_text(encoding="utf-8")
    else:
        text = inspect.getdoc(_python_api._resolve(where)) or ""
    assert name in text


def test_auth_backend_lists_the_capabilities_as_optional_fields() -> None:
    optional = committed("python_protocols")["faststudio.auth.backend.AuthBackend"]["optional"]
    capabilities = optional["faststudio_capabilities"]["capabilities"]
    assert capabilities["permissions"]["default"] is None
    assert capabilities["password_endpoints"]["default"] is False
    assert all(field["has_default"] for field in capabilities.values())


# ---------------------------------------------------------------- normaliser


class _Colour(enum.Enum):
    RED = "red"


def _helper() -> None:
    """A function default."""


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, None),
        (True, True),
        (0, 0),
        (2.5, 2.5),
        ("text", "text"),
        (float("inf"), "<float inf>"),
        ((1, "a", None), [1, "a", None]),
        (((1, 2), ("x",)), [[1, 2], ["x"]]),
        (frozenset({"b", "a"}), {"frozenset": ["a", "b"]}),
        ({"b", "a"}, {"set": ["a", "b"]}),
        ([3, 1], {"list": [3, 1]}),
        ({"k": (1,)}, {"dict": {"k": [1]}}),
        (MappingProxyType({}), {"mappingproxy": {}}),
        ({1: "a"}, "<dict of 1 items>"),
        (_Colour.RED, "<enum _Colour.RED>"),
        (decimal.Decimal("1.50"), "<Decimal 1.50>"),
        (datetime.timedelta(hours=8), "<timedelta 8:00:00>"),
        (b"ab", "<bytes b'ab'>"),
        (Admin, "<class faststudio.admin.Admin>"),
        (_helper, f"<function {__name__}._helper>"),
        (time.monotonic, "<function time.monotonic>"),
        (ALL, "<constant faststudio.auth.capabilities.ALL>"),
        (object(), "<object instance>"),
    ],
)
def test_normalise(value: object, expected: object) -> None:
    assert normalise(value) == expected


def test_normalise_names_a_platform_dependent_function_by_its_public_name() -> None:
    assert normalise(getpass.getpass) == "<function getpass.getpass>"


def test_normalise_never_shows_a_memory_address() -> None:
    class Opaque:
        pass

    rendered = json.dumps(normalise([Opaque(), Opaque]))
    assert "0x" not in rendered
    assert "Opaque instance" in rendered


def test_a_constant_that_is_a_public_object_does_not_name_itself() -> None:
    entry = committed("python_signatures")["faststudio.auth.capabilities.ALL"]
    assert entry["value"] == "<AllPermissions instance>"


def test_the_version_value_is_not_pinned() -> None:
    assert committed("python_signatures")["faststudio.__version__"] == {
        "aliases": [],
        "kind": "constant",
        "public": True,
        "type": "str",
    }


def test_annotations_are_kept_only_as_source_text() -> None:
    namespace: dict[str, object] = {}
    code = compile("def f(x: int = 1) -> int:\n    return x", "<test>", "exec", dont_inherit=True)
    exec(code, namespace)  # compiled without `from __future__ import annotations`
    function = typing.cast("Callable[..., object]", namespace["f"])
    assert callable_entry(function) == {
        "async": False,
        "parameters": [
            {"default": 1, "has_default": True, "kind": "positional-or-keyword", "name": "x"}
        ],
    }
    entry = callable_entry(hash_password)
    assert entry["returns"] == "str"


def test_callable_entry_marks_async_generators() -> None:
    async def chunks(*args: int, **kwargs: str) -> typing.AsyncIterator[int]:
        yield 1

    entry = callable_entry(chunks)
    assert entry["async"] is True
    assert entry["generator"] is True
    kinds = [p["kind"] for p in typing.cast("list[dict[str, object]]", entry["parameters"])]
    assert kinds == ["*args", "**kwargs"]


def test_nested_literals_looks_inside_unions_classvars_and_callables() -> None:
    a = Literal["a"]
    b = Literal["b", "c"]
    hint = ClassVar[Callable[[a], b | None] | int]
    assert list(nested_literals(hint)) == [a, b]
    assert list(nested_literals(int)) == []


# ---------------------------------------------------------------- mutation tests


def _changed(name: str, collect: Callable[[], object], key: str) -> None:
    """The collector's entry for `key` now differs from the committed table."""
    current = as_json(collect())
    assert current.get(key) != committed(name).get(key)
    assert render(collect()) != path_for(name).read_text(encoding="utf-8")


def test_unchanged_code_matches_every_table() -> None:
    for name, collect in TABLES.items():
        assert render(collect()) == path_for(name).read_text(encoding="utf-8"), name


def test_signatures_catch_a_changed_keyword_default(monkeypatch: pytest.MonkeyPatch) -> None:
    defaults = dict(Admin.__init__.__kwdefaults__ or {})
    defaults["title"] = "Other"
    monkeypatch.setattr(Admin.__init__, "__kwdefaults__", defaults)
    _changed("python_signatures", collect_signatures, "faststudio.admin.Admin")


def test_signatures_catch_a_new_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    signature = inspect.signature(hash_password)
    extra = inspect.Parameter("rounds", inspect.Parameter.KEYWORD_ONLY, default=12)
    monkeypatch.setattr(
        hash_password,
        "__signature__",
        signature.replace(parameters=[*signature.parameters.values(), extra]),
        raising=False,
    )
    _changed("python_signatures", collect_signatures, "faststudio.auth.passwords.hash_password")


def test_signatures_catch_a_changed_parameter_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    signature = inspect.signature(hash_password)
    positional_only = [
        p.replace(kind=inspect.Parameter.POSITIONAL_ONLY) for p in signature.parameters.values()
    ]
    monkeypatch.setattr(
        hash_password,
        "__signature__",
        signature.replace(parameters=positional_only),
        raising=False,
    )
    _changed("python_signatures", collect_signatures, "faststudio.auth.passwords.hash_password")


def test_signatures_catch_a_changed_dataclass_default(monkeypatch: pytest.MonkeyPatch) -> None:
    field = {f.name: f for f in dataclasses.fields(RateLimitDecision)}["retry_after"]
    monkeypatch.setattr(field, "default", 1)
    _changed(
        "python_signatures",
        collect_signatures,
        "faststudio.security.rate_limit.RateLimitDecision",
    )


def test_signatures_catch_a_dataclass_field_turning_keyword_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    field = {f.name: f for f in dataclasses.fields(Chart)}["title"]
    monkeypatch.setattr(field, "kw_only", True)
    _changed("python_signatures", collect_signatures, "faststudio.dashboard.Chart")


def test_signatures_catch_a_changed_model_admin_option(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ModelAdmin, "page_size", 50)
    _changed("python_signatures", collect_signatures, "faststudio.model_admin.ModelAdmin")


def test_signatures_catch_a_new_public_method(monkeypatch: pytest.MonkeyPatch) -> None:
    def unregister(self: Admin, model: type) -> None:
        del self, model

    monkeypatch.setattr(Admin, "unregister", unregister, raising=False)
    _changed("python_signatures", collect_signatures, "faststudio.admin.Admin")


def test_signatures_catch_a_method_turning_sync(monkeypatch: pytest.MonkeyPatch) -> None:
    def has_perm(request: object, codename: str) -> bool:
        del request, codename
        return True

    has_perm.__module__ = faststudio.has_perm.__module__
    has_perm.__qualname__ = faststudio.has_perm.__qualname__
    monkeypatch.setattr("faststudio.auth.permissions.has_perm", has_perm)
    monkeypatch.setattr(faststudio, "has_perm", has_perm)
    _changed("python_signatures", collect_signatures, "faststudio.auth.permissions.has_perm")


def test_protocols_catch_an_added_member(monkeypatch: pytest.MonkeyPatch) -> None:
    async def peek(self: object, key: str) -> int:
        del self, key
        return 0

    monkeypatch.setattr(RateLimiter, "peek", peek, raising=False)
    _changed("python_protocols", collect_protocols, "faststudio.security.rate_limit.RateLimiter")


def test_protocols_catch_a_changed_member_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    async def delete(self: object, key: str, *, missing_ok: bool = True) -> None:
        del self, key, missing_ok

    monkeypatch.setattr(Storage, "delete", delete)
    _changed("python_protocols", collect_protocols, "faststudio.storage.Storage")


def test_protocols_catch_a_dropped_runtime_checkable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Storage, "_is_runtime_protocol", False)
    _changed("python_protocols", collect_protocols, "faststudio.storage.Storage")


def test_protocols_catch_a_removed_optional_member(monkeypatch: pytest.MonkeyPatch) -> None:
    optional = dict(_python_api._OPTIONAL_MEMBERS)
    optional["faststudio.storage.Storage"] = {}
    monkeypatch.setattr(_python_api, "_OPTIONAL_MEMBERS", optional)
    _changed("python_protocols", collect_protocols, "faststudio.storage.Storage")


def _redefine(monkeypatch: pytest.MonkeyPatch, module: str, cls: type) -> None:
    """Replace the public class `module.<name>` with `cls`, as an edit of its source would."""
    cls.__module__ = module
    monkeypatch.setattr(f"{module}.{cls.__qualname__}", cls)


def test_exceptions_catch_a_swapped_base(monkeypatch: pytest.MonkeyPatch) -> None:
    class StoreUnavailable(FastStudioError):  # noqa: N818 - mirrors the real name
        pass

    StoreUnavailable.__qualname__ = "StoreUnavailable"
    _redefine(monkeypatch, "faststudio.sessions", StoreUnavailable)
    _changed("python_exceptions", collect_exceptions, "faststudio.sessions.StoreUnavailable")


def test_exceptions_catch_a_new_intermediate_base(monkeypatch: pytest.MonkeyPatch) -> None:
    class RefusedError(Exception):
        pass

    class WriteRefused(RefusedError):  # noqa: N818 - mirrors the real name
        pass

    WriteRefused.__qualname__ = "WriteRefused"
    _redefine(monkeypatch, "faststudio.auth.guard", WriteRefused)
    _changed("python_exceptions", collect_exceptions, "faststudio.auth.guard.WriteRefused")


def test_literals_catch_a_removed_alias_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("faststudio.auth.guard.WriteAction", Literal["create", "update"])
    _changed("python_literals", collect_literals, "faststudio.auth.guard.WriteAction")
    _changed("python_literals", collect_literals, "faststudio.auth.guard.WriteIntent.action")


def test_literals_catch_a_removed_value_of_a_field(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("faststudio.dashboard._ChartKind", Literal["bar"])
    _changed("python_literals", collect_literals, "faststudio.dashboard.Chart.kind")


def test_literals_catch_an_added_value_of_a_parameter(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "faststudio.auth.guard.RefusalCode", Literal["self_lockout", "last_admin", "other"]
    )
    _changed(
        "python_literals", collect_literals, "faststudio.auth.guard.WriteRefused.__init__(code)"
    )
