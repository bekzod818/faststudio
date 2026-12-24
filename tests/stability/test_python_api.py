"""The Python API pins: collectors, normaliser and mutation tests (ADR-0029 §1.1, M67).

Each mutation test makes an unreviewed change to the public surface with
``monkeypatch`` and checks that the collector no longer matches the
committed table, so ``test_pins.py`` would fail on it.
"""

from __future__ import annotations

import ast
import dataclasses
import datetime
import decimal
import enum
import functools
import getpass
import importlib
import inspect
import json
import re
import time
import typing
from collections.abc import Callable, Iterator, Mapping
from types import MappingProxyType
from typing import Any, ClassVar, Literal

import pytest

import faststudio
from faststudio import admin as admin_module
from faststudio import sessions as sessions_module
from faststudio.admin import Admin
from faststudio.auth import validators as validators_module
from faststudio.auth.capabilities import ALL
from faststudio.auth.passwords import hash_password, is_password_hash
from faststudio.auth.validators import (
    CommonPasswordValidator,
    MinimumLengthValidator,
    NumericPasswordValidator,
)
from faststudio.dashboard import Chart
from faststudio.exceptions import FastStudioError
from faststudio.model_admin import OPTION_NAMES, ModelAdmin
from faststudio.security.rate_limit import RateLimitDecision, RateLimiter
from faststudio.storage import Storage, Upload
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
from tests.stability._source import REPO, SRC, called_name, module_name, source_files
from tests.stability._tables import path_for, render
from tests.unit.test_package import FROZEN_MODULES, V0_5_SIGNATURES


def committed(name: str) -> dict[str, typing.Any]:
    data: dict[str, typing.Any] = json.loads(path_for(name).read_text(encoding="utf-8"))
    return data


def as_json(value: object) -> dict[str, typing.Any]:
    """The collector's output as it would be written (JSON round trip)."""
    data: dict[str, typing.Any] = json.loads(render(value))
    return data


@pytest.fixture(autouse=True)
def fresh_namespaces() -> Iterator[None]:
    """Namespaces and public constants are cached; mutations must see fresh ones."""
    type_namespace.cache_clear()
    _python_api._public_constants.cache_clear()
    yield
    type_namespace.cache_clear()
    _python_api._public_constants.cache_clear()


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
    sources = source_files().values()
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


#: Functions that look an attribute up by name, called bare or as `builtins.x`/`inspect.x`.
_LOOKUP_FUNCTIONS = frozenset({"getattr", "hasattr", "getattr_static"})
_LOOKUP_MODULES = frozenset({"builtins", "inspect"})


def _lookup_function(func: ast.expr) -> str | None:
    """`getattr` for `getattr`, `builtins.getattr` and `inspect.getattr_static`; else None."""
    if isinstance(func, ast.Name) and func.id in _LOOKUP_FUNCTIONS:
        return func.id
    if (
        isinstance(func, ast.Attribute)
        and func.attr in _LOOKUP_FUNCTIONS
        and isinstance(func.value, ast.Name)
        and func.value.id in _LOOKUP_MODULES
    ):
        return func.attr
    return None


def _namespace_of(node: ast.expr) -> ast.expr | None:
    """`x` for `x.__dict__` or `vars(x)`: looking a name up in them reads an attribute."""
    if isinstance(node, ast.Attribute) and node.attr == "__dict__":
        return node.value
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "vars"
        and node.args
    ):
        return node.args[0]
    return None


def _looked_up(target: ast.expr, name: ast.expr) -> str:
    if isinstance(name, ast.Constant) and isinstance(name.value, str):
        return name.value
    return f"<{ast.unparse(target)}, {ast.unparse(name)}>"


def _attribute_lookups(source: str) -> set[str]:
    """The names a module looks up by name: literals, or `<object, expression>`.

    Covers `getattr`, `hasattr` and `inspect.getattr_static`, called bare or
    through `builtins`/`inspect`, and the namespace forms `vars(x).get(name)`,
    `x.__dict__.get(name)` and `name in vars(x)` (or `not in`, or `x.__dict__`).
    A lookup function used other than by a direct call (bound to another name,
    imported under another name, put in a container) is `<alias name>`: the
    scan could not follow it, so it must be explained.
    """
    found: set[str] = set()
    called: set[int] = set()
    tree = ast.parse(source)
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for op, right in zip(node.ops, node.comparators, strict=True):
                target = _namespace_of(right)
                if isinstance(op, ast.In | ast.NotIn) and target is not None:
                    found.add(_looked_up(target, node.left))
            continue
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if _lookup_function(func) is not None and len(node.args) >= 2:  # object and name
            called.add(id(func))
            found.add(_looked_up(node.args[0], node.args[1]))
        elif isinstance(func, ast.Attribute) and func.attr == "get" and node.args:
            target = _namespace_of(func.value)
            if target is not None:
                found.add(_looked_up(target, node.args[0]))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in _LOOKUP_MODULES:
            found.update(
                f"<alias {alias.name}>"
                for alias in node.names
                if alias.name in _LOOKUP_FUNCTIONS and alias.asname not in (None, alias.name)
            )
        elif isinstance(node, ast.Name | ast.Attribute) and id(node) not in called:
            name = _lookup_function(node)
            if name is not None:
                found.add(f"<alias {name}>")
    return found


def _lookup_sites(tree: ast.AST) -> Iterator[tuple[ast.expr, ast.expr, ast.AST]]:
    """``(object, name, node)`` of every lookup `_attribute_lookups` reads."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Compare):
            for op, right in zip(node.ops, node.comparators, strict=True):
                target = _namespace_of(right)
                if isinstance(op, ast.In | ast.NotIn) and target is not None:
                    yield target, node.left, node
        elif isinstance(node, ast.Call):
            func = node.func
            if _lookup_function(func) is not None and len(node.args) >= 2:
                yield node.args[0], node.args[1], node
            elif isinstance(func, ast.Attribute) and func.attr == "get" and node.args:
                target = _namespace_of(func.value)
                if target is not None:
                    yield target, node.args[0], node


def _strings(value: object) -> list[str] | None:
    """A string, or a collection of strings, as sorted names; None for anything else."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, tuple | list | set | frozenset) and all(isinstance(v, str) for v in value):
        return sorted(set(value))
    return None


def _feed_values(module: str, node: ast.expr | None) -> list[str] | None:
    """The names a feed holds: a literal, a constant of `module`, or ``CONSTANT.items()``."""
    if node is None:
        return None
    try:
        return _strings(ast.literal_eval(node))
    except ValueError:
        pass
    if isinstance(node, ast.Name):
        return _strings(getattr(importlib.import_module(module), node.id, None))
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"items", "keys"}
        and isinstance(node.func.value, ast.Name)
    ):
        mapping = getattr(importlib.import_module(module), node.func.value.id, None)
        return _strings(tuple(mapping)) if isinstance(mapping, Mapping) else None
    return None


def _argument(
    call: ast.Call, function: ast.FunctionDef | ast.AsyncFunctionDef, name: str
) -> ast.expr | None:
    """The argument `call` passes for parameter `name` of `function`."""
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    positional = [a.arg for a in (*function.args.posonlyargs, *function.args.args)]
    if positional[:1] in (["self"], ["cls"]) and isinstance(call.func, ast.Attribute):
        positional = positional[1:]
    index = positional.index(name) if name in positional else len(call.args)
    return call.args[index] if index < len(call.args) else None


def _assigns(function: ast.AST, name: str) -> bool:
    """Whether `function` binds `name` itself (an assignment, ``for`` target or ``with``)."""
    return any(
        isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, ast.Store)
        for n in ast.walk(function)
    )


def _binds(target: ast.expr, name: str) -> bool:
    return any(isinstance(n, ast.Name) and n.id == name for n in ast.walk(target))


def _feeds(
    module: str,
    tree: ast.Module,
    name: ast.Name,
    site: ast.AST,
    parents: dict[int, ast.AST],
    *,
    seen: frozenset[tuple[str, str]] = frozenset(),
) -> dict[str, list[str]]:
    """Where a computed lookup's name comes from, for the feeds that are FastStudio's own.

    Walking out from the lookup: the innermost ``for`` or comprehension that
    binds the name gives its iterable; a bare name iterated is followed in
    turn. A parameter of the enclosing function gives the arguments of every
    call to that function in the module; an argument that is itself a
    parameter of the caller is followed the same way (``_flag(option)``
    passing its name on to ``option(option)``), once per parameter. A name no
    scope binds is a module constant. Anything else (host data, attributes)
    gives nothing.
    """
    node: ast.AST = site
    current = name.id
    while id(node) in parents:
        child, node = node, parents[id(node)]
        loops: list[tuple[ast.expr, ast.expr]] = []
        if isinstance(node, ast.For | ast.AsyncFor) and child is not node.iter:
            loops = [(node.target, node.iter)]
        elif isinstance(node, ast.ListComp | ast.SetComp | ast.GeneratorExp | ast.DictComp):
            loops = [(g.target, g.iter) for g in node.generators]
        for target, iterable in loops:
            if _binds(target, current):
                values = _feed_values(module, iterable)
                if values:
                    return {ast.unparse(iterable): values}
                if not isinstance(iterable, ast.Name):
                    return {}
                current = iterable.id  # `for m in methods`: follow `methods`
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = node.args
            every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            if current in {a.arg for a in every}:
                found = _passed_names(module, tree, node, current, parents=parents, seen=seen)
                return {f"{node.name}({current}=...)": sorted(found)} if found else {}
            if _assigns(node, current):
                return {}
    values = _feed_values(module, ast.Name(id=current))
    return {current: values} if values else {}


def _passed_names(
    module: str,
    tree: ast.Module,
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parameter: str,
    *,
    parents: dict[int, ast.AST],
    seen: frozenset[tuple[str, str]],
) -> set[str]:
    """The names every call in the module passes for `parameter` of `function`."""
    hop = seen | {(function.name, parameter)}
    found: set[str] = set()
    for call in ast.walk(tree):
        if isinstance(call, ast.Call) and called_name(call) == function.name:
            argument = _argument(call, function, parameter)
            values = _feed_values(module, argument)
            if values is None and isinstance(argument, ast.Name) and hop != seen:
                passed = _feeds(module, tree, argument, call, parents, seen=hop)
                values = [value for names in passed.values() for value in names]
            found |= set(values or ())
    return found


def _lookup_feeds(module: str, source: str) -> dict[str, dict[str, list[str]]]:
    """The FastStudio names behind each computed lookup of `module` (see `_LOOKUP_FEEDS`)."""
    tree = ast.parse(source)
    parents = {id(c): n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    found: dict[str, dict[str, list[str]]] = {}
    for target, name, site in _lookup_sites(tree):
        if isinstance(name, ast.Name):
            feeds = _feeds(module, tree, name, site, parents)
            if feeds:
                key = f"<{ast.unparse(target)}, {name.id}>"
                for text, values in feeds.items():
                    merged = set(found.setdefault(key, {}).get(text, ())) | set(values)
                    found[key][text] = sorted(merged)
    return found


def _feeds_in_src() -> dict[str, dict[str, dict[str, list[str]]]]:
    feeds = {
        module_name(SRC / path): _lookup_feeds(module_name(SRC / path), text)
        for path, text in source_files().items()
    }
    return {module: found for module, found in feeds.items() if found}


def _lookups_in_src() -> dict[str, set[str]]:
    lookups = {
        module_name(SRC / path): _attribute_lookups(text) for path, text in source_files().items()
    }
    return {module: names for module, names in lookups.items() if names}


def _unexplained(lookups: dict[str, set[str]]) -> dict[str, list[str]]:
    optional = {name for members in _python_api._OPTIONAL_MEMBERS.values() for name in members}
    listed = _python_api._NON_PROTOCOL_LOOKUPS
    unexplained = {
        module: sorted(names - optional - set(listed.get(module, {})))
        for module, names in lookups.items()
    }
    return {module: names for module, names in unexplained.items() if names}


def test_every_attribute_lookup_in_src_is_explained() -> None:
    """A ratchet (ADR-0029 §1.1): a new `getattr(obj, "x", default)` may be a new optional
    Protocol member, which must be reviewed and listed in `_OPTIONAL_MEMBERS`; any other
    lookup goes in `_NON_PROTOCOL_LOOKUPS` with its reason.

    Only `getattr`/`hasattr` probes (and the `vars()` forms) are seen: an optional member
    must be probed that way, never with `try`/`except AttributeError` or `in dir(obj)`.
    """
    assert _unexplained(_lookups_in_src()) == {}


def test_no_listed_lookup_is_stale() -> None:
    lookups = _lookups_in_src()
    stale = {
        module: sorted(set(names) - lookups.get(module, set()))
        for module, names in _python_api._NON_PROTOCOL_LOOKUPS.items()
    }
    assert {module: names for module, names in stale.items() if names} == {}


def test_a_new_optional_lookup_is_caught() -> None:
    """Mutation: a backend probe that nobody listed fails the ratchet."""
    source = 'def f(backend):\n    return getattr(backend, "describe_user", None)\n'
    lookups = _lookups_in_src()
    lookups["faststudio.admin"] = lookups["faststudio.admin"] | _attribute_lookups(source)
    assert _unexplained(lookups) == {"faststudio.admin": ["describe_user"]}


def test_a_computed_lookup_is_caught() -> None:
    source = "def f(store, name):\n    return hasattr(store, name)\n"
    assert _unexplained({"faststudio.sessions": _attribute_lookups(source)}) == {
        "faststudio.sessions": ["<store, name>"]
    }


def _pinned_feeds() -> dict[str, dict[str, dict[str, list[str]]]]:
    return {
        module: {
            key: {feed: list(names) for feed, names in feeds.items()} for key, feeds in by.items()
        }
        for module, by in _python_api._LOOKUP_FEEDS.items()
    }


def test_the_names_behind_computed_lookups_are_pinned() -> None:
    """Review M67 (computed lookups): the tuples feeding `<object, name>` lookups are pinned,
    so a name added to one is reviewed like a new literal lookup."""
    assert _feeds_in_src() == _pinned_feeds()


def test_every_fed_lookup_is_a_listed_lookup() -> None:
    listed = _python_api._NON_PROTOCOL_LOOKUPS
    assert {
        module: sorted(set(keys) - set(listed.get(module, {})))
        for module, keys in _python_api._LOOKUP_FEEDS.items()
        if set(keys) - set(listed.get(module, {}))
    } == {}


def test_a_name_added_to_a_feeding_constant_is_caught(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: `_STORE_METHODS` grows by one name; the ratchet itself still passes."""
    monkeypatch.setattr(admin_module, "_STORE_METHODS", (*admin_module._STORE_METHODS, "peek"))
    assert _unexplained(_lookups_in_src()) == {}
    feeds = _feeds_in_src()
    assert feeds != _pinned_feeds()
    assert "peek" in feeds["faststudio.admin"]["<store, m>"]["_STORE_METHODS"]


@pytest.mark.parametrize(
    ("old", "new", "key", "feed"),
    [
        pytest.param(
            'for m in ("hit", "reset")',
            'for m in ("hit", "reset", "peek")',
            "<limiter, m>",
            "('hit', 'reset', 'peek')",
            id="literal-tuple",
        ),
        pytest.param(
            'coroutines=("audit", "fix"),',
            'coroutines=("audit", "fix", "peek"),',
            "<value, method>",
            "_check_protocol(coroutines=...)",
            id="call-argument",
        ),
    ],
)
def test_a_name_added_in_the_source_is_caught(old: str, new: str, key: str, feed: str) -> None:
    source = source_files()["admin.py"]
    assert source.count(old) == 1, old
    feeds = _lookup_feeds("faststudio.admin", source.replace(old, new))
    assert "peek" in feeds[key][feed]
    assert feeds != _pinned_feeds()["faststudio.admin"]


def test_a_new_computed_lookup_fed_by_a_constant_is_caught() -> None:
    source = (
        "PROBED = ('describe_user',)\n"
        "def f(backend):\n    return [getattr(backend, n, None) for n in PROBED]\n"
    )
    # `PROBED` is resolved from the real module: give it one that has the constant.
    feeds = _lookup_feeds("faststudio.admin", source.replace("PROBED", "_STORE_METHODS"))
    assert feeds == {"<backend, n>": {"_STORE_METHODS": sorted(admin_module._STORE_METHODS)}}


def test_a_feed_passed_through_a_parameter_is_followed() -> None:
    """M69: `_flag("can_create")` passes its name on to `option(option)`, which looks it
    up; the names of every hop reach the pin, and a cycle ends."""
    source = (
        "class V:\n"
        "    def option(self, option):\n        return getattr(self.cls, option)\n"
        "    def _flag(self, option):\n"
        "        self._other(option)\n        return self.option(option)\n"
        "    def _other(self, option):\n        return self._flag(option)\n"
        "    def run(self):\n"
        "        self.option('icon')\n        self._flag('can_create')\n"
    )
    feeds = _lookup_feeds("faststudio.admin", source)
    assert feeds == {"<self.cls, option>": {"option(option=...)": ["can_create", "icon"]}}


def test_lookups_fed_by_host_data_have_no_feed() -> None:
    source = "def f(obj, registered):\n    return getattr(obj, registered.pk_field)\n"
    assert _lookup_feeds("faststudio.admin", source) == {}
    shadowed = "def f(obj, rows):\n    for name in rows:\n        getattr(obj, name)\n"
    assert _lookup_feeds("faststudio.admin", shadowed) == {}


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ('import builtins\ndef f(s):\n    return builtins.getattr(s, "x")\n', {"x"}),
        ('import builtins\ndef f(s):\n    return builtins.hasattr(s, "x")\n', {"x"}),
        ('import inspect\ndef f(s):\n    return inspect.getattr_static(s, "x", None)\n', {"x"}),
        (
            'from inspect import getattr_static\ndef f(s):\n    return getattr_static(s, "x")\n',
            {"x"},
        ),
        ('def f(s):\n    return type(s).__dict__.get("x")\n', {"x"}),
        ('def f(s):\n    return vars(s).get("x")\n', {"x"}),
        ("look = getattr\n", {"<alias getattr>"}),
        ("from builtins import hasattr as has\n", {"<alias hasattr>"}),
        ("def f(s):\n    return [getattr][0](s, 'x')\n", {"<alias getattr>"}),
        ('def f(s):\n    return "x" in vars(s)\n', {"x"}),
        ('def f(s):\n    return "x" not in s.__dict__\n', {"x"}),
        ("def f(s, n):\n    return n in vars(s)\n", {"<s, n>"}),
        ("def f(s):\n    return s.get('x')\n", set()),
        ("def f(s):\n    return 'x' in s\n", set()),
    ],
)
def test_every_form_of_attribute_lookup_is_scanned(source: str, found: set[str]) -> None:
    assert _attribute_lookups(source) == found


def test_the_scan_sees_the_getattr_static_in_src() -> None:
    assert "_has_events" in _lookups_in_src()["faststudio._sync_engine"]
    assert "supports_statement_cache" in _lookups_in_src()["faststudio._sync_engine"]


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


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (
            MinimumLengthValidator(10),
            {
                "instance": "faststudio.auth.validators.MinimumLengthValidator",
                "state": {"min_length": 10},
            },
        ),
        (
            NumericPasswordValidator(),
            {"instance": "faststudio.auth.validators.NumericPasswordValidator", "state": {}},
        ),
        (
            Upload(kind="image"),
            {
                "instance": "faststudio.storage.Upload",
                "state": {"accept": None, "kind": "image", "max_bytes": 10485760},
            },
        ),
    ],
)
def test_normalise_renders_the_public_state_of_faststudio_instances(
    value: object, expected: object
) -> None:
    assert normalise(value) == expected


def test_normalise_keeps_private_state_out() -> None:
    validator = MinimumLengthValidator(10)
    validator._secret = "x"  # type: ignore[attr-defined]  # private state is not rendered
    state = typing.cast("dict[str, object]", normalise(validator))["state"]
    assert state == {"min_length": 10}


def test_normalise_survives_a_self_referencing_instance() -> None:
    validator = MinimumLengthValidator(10)
    validator.me = validator  # type: ignore[attr-defined]
    state = typing.cast("dict[str, object]", normalise(validator))["state"]
    assert state == {"me": "<MinimumLengthValidator instance>", "min_length": 10}


def test_default_validators_pin_their_arguments() -> None:
    entry = committed("python_signatures")["faststudio.auth.validators.DEFAULT_VALIDATORS"]
    assert entry["value"][0] == {
        "instance": "faststudio.auth.validators.MinimumLengthValidator",
        "state": {"min_length": 12},
    }


def test_common_password_validator_pins_its_list_by_digest() -> None:
    """Finding 42: the public state is the `passwords` property, never the 20 000 items."""
    entry = committed("python_signatures")["faststudio.auth.validators.DEFAULT_VALIDATORS"]
    common = entry["value"][3]
    assert common["instance"] == "faststudio.auth.validators.CommonPasswordValidator"
    rendered = common["state"]["passwords"]
    assert re.fullmatch(r"<frozenset of 20000 str, sha256 [0-9a-f]{64}>", rendered)


def test_signatures_catch_a_changed_common_password_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: one more password in the bundled list moves the digest, not only the count."""
    bundled = validators_module._bundled_passwords()
    before = normalise(CommonPasswordValidator())
    monkeypatch.setattr(validators_module, "_bundled_passwords", lambda: bundled | {"hunter2!"})
    grown = normalise(CommonPasswordValidator())
    swapped = frozenset({*sorted(bundled)[1:], "hunter2!"})
    monkeypatch.setattr(validators_module, "_bundled_passwords", lambda: swapped)
    same_size = normalise(CommonPasswordValidator())
    states = [
        typing.cast("dict[str, Any]", v)["state"]["passwords"] for v in (before, grown, same_size)
    ]
    assert len(set(states)) == 3
    assert "of 20001 str" in states[1]
    assert "of 20000 str" in states[2]


def test_a_small_set_of_names_is_not_digested() -> None:
    assert _python_api._digest(frozenset({"a", "b"})) == frozenset({"a", "b"})


class _Slotted:
    __slots__ = ("_hidden", "limit", "unset")

    def __init__(self) -> None:
        self.limit = 3
        self._hidden = "x"


class _Callable:
    def __call__(self) -> None:
        """A `__call__` instance: no signature in python_signatures."""


def test_normalise_reads_slots_without_a_dict(monkeypatch: pytest.MonkeyPatch) -> None:
    """M67 final review, minor 17: a `__slots__` instance rendered an empty state."""
    monkeypatch.setattr(_Slotted, "__module__", "faststudio.fake")
    assert normalise(_Slotted()) == {
        "instance": f"faststudio.fake.{_Slotted.__qualname__}",
        "state": {"limit": 3},
    }


def test_normalise_refuses_a_callable_faststudio_instance(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_Callable, "__module__", "faststudio.fake")
    with pytest.raises(TypeError, match="callable"):
        normalise(_Callable())


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(MinimumLengthValidator(10).validate, id="bound-method"),
        pytest.param(_Callable(), id="call-instance"),
    ],
)
def test_a_public_callable_constant_without_a_signature_fails(value: object) -> None:
    """M67 final review, minor 17: these were pinned as signature-less "constants"."""
    with pytest.raises(TypeError, match="not a function, partial or wrapper"):
        _python_api.value_entry("faststudio.fake.CHECK", value)


def test_aliases_and_classes_are_still_values() -> None:
    assert _python_api.value_entry("faststudio.fake.T", Literal["a"])["kind"] == "literal_alias"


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
    assert entry["value"] == {
        "instance": "faststudio.auth.capabilities.AllPermissions",
        "state": {},
    }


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
    # Its base is `FastStudioError` since ADR-0030 §2; dropping it is a change.
    assert issubclass(sessions_module.StoreUnavailable, FastStudioError)

    class StoreUnavailable(Exception):  # noqa: N818 - mirrors the real name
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


def test_signatures_catch_a_changed_default_validator(monkeypatch: pytest.MonkeyPatch) -> None:
    from faststudio.auth import validators  # noqa: PLC0415

    changed = (MinimumLengthValidator(8), *validators.DEFAULT_VALIDATORS[1:])
    monkeypatch.setattr(validators, "DEFAULT_VALIDATORS", changed)
    monkeypatch.setattr("faststudio.contrib.auth.DEFAULT_VALIDATORS", changed)
    _changed(
        "python_signatures",
        collect_signatures,
        "faststudio.auth.validators.DEFAULT_VALIDATORS",
    )


def _cached(function: Callable[..., object]) -> object:
    return functools.lru_cache(maxsize=None)(function)


def _wrapped_partial(function: Callable[..., object]) -> object:
    return functools.wraps(function)(functools.partial(function))


@pytest.mark.parametrize("wrap", [_cached, _wrapped_partial])
def test_a_wrapped_public_function_keeps_its_signature(
    monkeypatch: pytest.MonkeyPatch, wrap: Callable[[Callable[..., object]], object]
) -> None:
    original = committed("python_signatures")["faststudio.auth.passwords.is_password_hash"]
    monkeypatch.setattr("faststudio.auth.passwords.is_password_hash", wrap(is_password_hash))
    entry = as_json(collect_signatures())["faststudio.auth.passwords.is_password_hash"]
    assert entry == original


def test_a_partial_public_function_gets_a_signature(monkeypatch: pytest.MonkeyPatch) -> None:
    def hashes(value: str, *, strict: bool = False) -> bool:
        del strict
        return is_password_hash(value)

    bound = functools.partial(hashes, strict=True)
    monkeypatch.setattr("faststudio.auth.passwords.is_password_hash", bound)
    entry = as_json(collect_signatures())["faststudio.auth.passwords.is_password_hash"]
    assert entry["kind"] == "function"
    assert [p["name"] for p in entry["parameters"]] == ["value", "strict"]
    assert entry["parameters"][1]["default"] is True


def test_a_wrapped_method_stays_a_member(monkeypatch: pytest.MonkeyPatch) -> None:
    def validate(self: object, password: str, user_inputs: object = ()) -> None:
        del self, password, user_inputs

    validate.__module__ = MinimumLengthValidator.__module__
    monkeypatch.setattr(MinimumLengthValidator, "validate", functools.lru_cache(validate))
    members = as_json(collect_signatures())["faststudio.auth.validators.MinimumLengthValidator"][
        "members"
    ]
    assert [p["name"] for p in members["validate"]["parameters"]] == [
        "self",
        "password",
        "user_inputs",
    ]
