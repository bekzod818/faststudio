"""Additive-only check of the API contract against a frozen baseline (ADR-0029 §1.2, §5).

``contract/baseline.schema.json`` is a byte copy of
``src/faststudio/schemas/contract.schema.json`` as last accepted. `check`
compares the committed schema with it and lists every change a v1 client
could notice. The committed file is the one compared (not a fresh export),
so the result is the same on every Pydantic version; ``scripts/export_contract.py
--check`` keeps that file equal to the models.

**Requests and responses.** ``scripts/export_contract.py`` exports the
models of ``REQUESTS`` in validation mode (what the server accepts) and those
of ``RESPONSES`` in serialization mode (what it sends). The role of every
top-level shape is frozen with the baseline in ``contract/roles.json``, and
the check walks the baseline's shapes: a shape no longer exported (dropped
from both lists) or whose role changed is reported, never skipped. Each shape
is checked in its role, and so is every ``$def`` reached from it: a model
reached from both roles is checked under both rules. ``SpaConfig`` is not
covered (ADR-0029 §1.2: the SPA and the server ship together) and is skipped.

**Unknown keywords.** Only the keywords in `KNOWN_KEYWORDS` are compared (or
ignored as annotations); a schema using any other (``allOf``,
``prefixItems``, ``multipleOf``, ...) in either document raises
`UnsupportedSchemaError`, so the checker is extended before such a schema
can pass unchecked. Keywords next to a ``$ref`` (Pydantic's field
``default``) are compared like the target's own.

**What is compared.** The wire format, not the file: ``$ref``s are resolved,
so renaming a nested ``$def`` with the same shape is allowed (``$defs`` names
are not covered, §1.2), while removing one changes every property that
referred to it. Titles, descriptions and response defaults are ignored.

**Rules for requests** (the new schema must accept every old body):

- no removed top-level shape, property or union member (``anyOf``/``oneOf``);
- no property that becomes required and no new required property;
- no narrowed type: no enum value removed, no ``maxLength``/``maximum``/
  ``maxItems`` lowered, no ``minLength``/``minimum``/``minItems`` raised, no new
  or changed ``pattern``, no ``additionalProperties`` closed or narrowed, no
  ``number`` that becomes ``integer``, no changed default (the field's, or
  one inside an ``anyOf``/``oneOf`` member, which Pydantic does not emit
  today).

**Rules for responses** (an old client must still read every new body):

- no removed top-level shape or property;
- no property that was required and becomes optional, nullable, or of
  another type, and no new union member;
- no loosened constraint (a value range or length that grows);
- **new enum values.** api-contract.md "Forward compatibility" tells clients
  to accept unknown values only for some sets, so a new value is allowed
  exactly there (`OPEN_RESPONSE_ENUMS`): ``FieldType``, ``ErrorCode`` (a new
  code for a new failure mode, handled by its HTTP status), the widget
  ``kind`` (a new ``WidgetData`` member too), ``chart_kind``, ``bucket``,
  ``aggregate`` and ``FilterMeta.kind`` (ADR-0032). Every other response
  enum is closed: a new value there (for example a third ``export_formats``
  entry or a new action ``placement``) is rejected until api-contract.md
  declares the set open and it is listed here.
  ``ValidationIssue.type`` and ``UploadMeta.accept`` are plain strings in the
  schema, so they need no entry.

Additions are allowed: new optional request properties, new response
properties, new top-level shapes and ``$defs``, a wider request type, a
narrower response type, a removed response union member.

``python -m tests.stability.contract_baseline --write`` rewrites the baseline
only when `check` passes. A refusal means the change is breaking under
§1.2: it needs ``/api/v2`` with ``schema_version "2"`` in a major release, or
it must qualify under the security exception (§1.7) or the hardening rule
(§1.8), in which case the baseline is replaced by hand in a reviewed change
that cites the section.
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from pathlib import Path
from typing import Any, Literal

from tests.stability._source import REPO, SRC

CURRENT = SRC / "schemas" / "contract.schema.json"
BASELINE = Path(__file__).resolve().parent / "contract" / "baseline.schema.json"
#: The role of each top-level shape when the baseline was accepted (written with it).
ROLES = BASELINE.parent / "roles.json"
EXPORT_SCRIPT = REPO / "scripts" / "export_contract.py"

#: Top-level shapes outside the stability promise (ADR-0029 §1.2).
UNCOVERED = frozenset({"SpaConfig"})
#: Response sets api-contract.md "Forward compatibility" declares open: the
#: enclosing ``$def`` and property, or the ``$def`` of a named enum or union.
OPEN_RESPONSE_ENUMS = frozenset(
    {
        "FieldType",
        "ErrorCode",
        "WidgetMeta.kind",
        "WidgetMeta.chart_kind",
        "WidgetMeta.bucket",
        "WidgetMeta.aggregate",
        "WidgetData",
        # Declared open by ADR-0030 §2; new kinds since 1.1 (ADR-0032).
        "FilterMeta.kind",
    }
)

#: Schema keywords the checker compares, or ignores as annotations (`title`,
#: `description`). Any other keyword, in either document, raises
#: `UnsupportedSchemaError`: a keyword nobody compares would let a change pass.
KNOWN_KEYWORDS = frozenset(
    {
        "$ref",
        "additionalProperties",
        "anyOf",
        "const",
        "default",
        "description",
        "discriminator",
        "enum",
        "exclusiveMaximum",
        "exclusiveMinimum",
        "format",
        "items",
        "maxItems",
        "maxLength",
        "maxProperties",
        "maximum",
        "minItems",
        "minLength",
        "minProperties",
        "minimum",
        "oneOf",
        "pattern",
        "properties",
        "required",
        "title",
        "type",
    }
)
#: Keys of the document itself (scripts/export_contract.py `build_schema`).
ROOT_KEYS = frozenset(
    {"$defs", "$schema", "additionalProperties", "description", "properties", "title", "type"}
)

Role = Literal["request", "response"]
Schema = Mapping[str, Any]
_ANY: Schema = {}
_MISSING = object()


class UnsupportedSchemaError(ValueError):
    """The schema uses something the checker does not compare; extend the checker first."""


@cache
def roles() -> dict[str, Role]:
    """Top-level shape name -> role, from ``scripts/export_contract.py``."""
    spec = importlib.util.spec_from_file_location("_export_contract_roles", EXPORT_SCRIPT)
    if spec is None or spec.loader is None:  # pragma: no cover - the script moved
        msg = f"cannot load {EXPORT_SCRIPT}"
        raise RuntimeError(msg)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    found: dict[str, Role] = {model.__name__: "response" for model in module.RESPONSES}
    found.update({model.__name__: "request" for model in module.REQUESTS})
    return found


@dataclass(frozen=True)
class _Context:
    old_doc: Schema
    new_doc: Schema
    role: Role
    #: Where we are, for messages: `Shape.property[].property`.
    path: str
    #: The innermost old `$def` and property, for `OPEN_RESPONSE_ENUMS`.
    owner: str
    prop: str | None = None
    seen: frozenset[tuple[str, str, Role]] = field(default_factory=frozenset)

    def at(self, suffix: str, *, prop: str | None = None) -> _Context:
        return replace(self, path=self.path + suffix, prop=prop)

    @property
    def location(self) -> str:
        return self.owner if self.prop is None else f"{self.owner}.{self.prop}"


def _def_name(ref: str) -> str:
    prefix = "#/$defs/"
    if not ref.startswith(prefix):  # pragma: no cover - not exported this way
        msg = f"unsupported $ref {ref!r}"
        raise ValueError(msg)
    return ref[len(prefix) :]


def _resolve(node: Schema, doc: Schema) -> tuple[Schema, str | None]:
    """Follow `$ref`s; return the schema and the last `$def` name (None if inline).

    Keywords next to a `$ref` (Pydantic puts a field's `default` there) apply
    on top of the target, the outermost first.
    """
    name = None
    siblings: dict[str, Any] = {}
    while "$ref" in node:
        siblings = {**{k: v for k, v in node.items() if k != "$ref"}, **siblings}
        name = _def_name(node["$ref"])
        node = doc["$defs"][name]
    return ({**node, **siblings} if siblings else node), name


def _validate_node(node: object, path: str) -> None:
    if not isinstance(node, Mapping):
        msg = f"{path}: a schema must be an object, got {type(node).__name__}"
        raise UnsupportedSchemaError(msg)
    unknown = sorted(set(node) - KNOWN_KEYWORDS)
    if unknown:
        msg = f"{path}: keywords the contract checker does not compare: {unknown}"
        raise UnsupportedSchemaError(msg)
    for name, sub in node.get("properties", {}).items():
        _validate_node(sub, f"{path}/properties/{name}")
    # Draft-07 tuple validation (`items` as a list) is compared by nobody: refuse it
    # rather than crash on it later (M67 final review, nit 18).
    if "items" in node and not isinstance(node["items"], Mapping):
        msg = f"{path}/items: only a single schema is compared, not a list (tuple form)"
        raise UnsupportedSchemaError(msg)
    extra = node.get("additionalProperties", True)
    if not isinstance(extra, bool | Mapping):
        msg = f"{path}/additionalProperties: expected a boolean or a schema"
        raise UnsupportedSchemaError(msg)
    for key in ("items", "additionalProperties"):
        if isinstance(node.get(key), Mapping):
            _validate_node(node[key], f"{path}/{key}")
    for key in ("anyOf", "oneOf"):
        for index, sub in enumerate(node.get(key, ())):
            _validate_node(sub, f"{path}/{key}/{index}")


def validate(doc: Schema, shape_roles: Mapping[str, Role], label: str) -> None:
    """Refuse a document the checker cannot judge, or roles that do not name its shapes."""
    unknown = sorted(set(doc) - ROOT_KEYS)
    if unknown:
        msg = f"{label}: keys the contract checker does not compare: {unknown}"
        raise UnsupportedSchemaError(msg)
    for name, node in doc.get("$defs", {}).items():
        _validate_node(node, f"{label} $defs/{name}")
    for name, node in doc.get("properties", {}).items():
        _validate_node(node, f"{label} properties/{name}")
    if "properties" in doc and set(doc["properties"]) != set(shape_roles):
        differ = sorted(set(doc["properties"]) ^ set(shape_roles))
        msg = f"{label}: the roles and the exported shapes differ: {differ}"
        raise UnsupportedSchemaError(msg)


def load_roles(path: Path) -> dict[str, Role]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not all(r in {"request", "response"} for r in data.values()):
        msg = f"{path}: expected an object of shape name -> 'request' or 'response'"
        raise UnsupportedSchemaError(msg)
    return data


def _alternatives(
    node: Schema, doc: Schema, *, branch: bool = False
) -> list[tuple[Schema, str | None]]:
    """Flatten `anyOf`/`oneOf` and `type` lists into single-type alternatives.

    A union member keeps its own `default`, for `_compare_single`; the
    `default` of the node itself is left out, as `_compare` compares it.
    """
    resolved, name = _resolve(node, doc)
    for key in ("anyOf", "oneOf"):
        if key in resolved:
            found: list[tuple[Schema, str | None]] = []
            for item in resolved[key]:
                found.extend(_alternatives(item, doc, branch=True))
            return found
    if not branch and "default" in resolved:
        resolved = {k: v for k, v in resolved.items() if k != "default"}
    kind = resolved.get("type")
    if isinstance(kind, list):
        return [({**resolved, "type": single}, name) for single in kind]
    return [(resolved, name)]


def _kind(node: Schema) -> str:
    """The JSON type of a single alternative; `any` without a `type` (a `JsonValue`)."""
    return str(node.get("type", "any"))


def _covers(wide: str, narrow: str) -> bool:
    return wide in {narrow, "any"} or (wide == "number" and narrow == "integer")


def _values(node: Schema) -> list[object] | None:
    if "const" in node:
        return [node["const"]]
    values = node.get("enum")
    return list(values) if values is not None else None


def check(
    old: Schema,
    new: Schema,
    *,
    shapes: Mapping[str, Role] | None = None,
    old_roles: Mapping[str, Role] | None = None,
    new_roles: Mapping[str, Role] | None = None,
) -> list[str]:
    """Every incompatible change from `old` to `new`; empty when only additions.

    The shapes checked are the baseline's own (`old_roles`, default: the
    committed ``roles.json``), so a shape that is no longer exported, or whose
    role changed, is reported rather than skipped. `new_roles` defaults to
    `roles()`; `shapes` sets both (for tests).

    Raises:
        UnsupportedSchemaError: either document uses a keyword the checker
            does not compare, or the roles do not name its exported shapes.

    """
    if shapes is not None:
        old_roles = new_roles = shapes
    old_roles = load_roles(ROLES) if old_roles is None else old_roles
    new_roles = roles() if new_roles is None else new_roles
    validate(old, old_roles, "baseline")
    validate(new, new_roles, "current")
    errors: list[str] = []
    for name, role in sorted(old_roles.items()):
        if name in UNCOVERED or name not in old.get("$defs", {}):
            continue  # `validate` ties the roles to the exported shapes of a real document
        if name not in new.get("$defs", {}) or name not in new_roles:
            errors.append(f"{name}: top-level {role} shape removed or no longer exported")
            continue
        if new_roles[name] != role:
            errors.append(f"{name}: role changed from {role} to {new_roles[name]}")
            continue
        context = _Context(old, new, role, path=name, owner=name)
        ref = {"$ref": f"#/$defs/{name}"}
        errors.extend(_compare(ref, ref, context))
    return errors


def _compare(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    old_resolved, old_name = _resolve(old, ctx.old_doc)
    new_resolved, new_name = _resolve(new, ctx.new_doc)
    if old_name is not None:
        key = (old_name, new_name or "", ctx.role)
        if key in ctx.seen:
            return []  # a cycle: assume compatible, the first visit reports
        ctx = replace(ctx, owner=old_name, prop=None, seen=ctx.seen | {key})
    errors: list[str] = []
    if (
        ctx.role == "request"
        and "default" in old_resolved
        and old_resolved["default"] != new_resolved.get("default", _MISSING)
    ):
        errors.append(f"{ctx.path}: default changed")
    if "discriminator" in old_resolved and "discriminator" in new_resolved:
        return errors + _compare_tagged(old_resolved, new_resolved, ctx)
    old_alts = _alternatives(old_resolved, ctx.old_doc)
    new_alts = _alternatives(new_resolved, ctx.new_doc)
    # Requests: every old alternative must still be accepted. Responses: every
    # new alternative must be one an old client reads.
    wide, narrow = (new_alts, old_alts) if ctx.role == "request" else (old_alts, new_alts)
    for alt, alt_name in narrow:
        candidates = [w for w in wide if _covers(_kind(w[0]), _kind(alt))]
        if not candidates:
            what = (
                f"no longer accepts {_kind(alt)}"
                if ctx.role == "request"
                else f"may now send {_kind(alt)} (type changed, optional or nullable)"
            )
            errors.append(f"{ctx.path}: {what}")
            continue
        attempts: list[list[str]] = []
        for candidate, candidate_name in candidates:
            pair = ((candidate, candidate_name), (alt, alt_name))
            (o, o_name), (n, n_name) = pair if ctx.role == "response" else pair[::-1]
            key = (o_name or "", n_name or "", ctx.role)
            if key in ctx.seen:
                attempts.append([])  # a cycle: the first visit reports
                break
            sub = ctx if o_name is None else replace(ctx, owner=o_name, prop=None)
            if o_name is not None or n_name is not None:
                sub = replace(sub, seen=ctx.seen | {key})
            attempts.append(_compare_single(o, n, sub))
            if not attempts[-1]:
                break
        else:
            errors.extend(attempts[0])
    return errors


def _compare_tagged(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    """Discriminated unions (`WidgetData`): members matched by their tag."""
    old_map: dict[str, str] = old["discriminator"]["mapping"]
    new_map: dict[str, str] = new["discriminator"]["mapping"]
    errors: list[str] = []
    for tag in sorted(old_map.keys() - new_map.keys()):
        errors.append(f"{ctx.path}: member {tag!r} removed")
    added = sorted(new_map.keys() - old_map.keys())
    if added and ctx.role == "response" and ctx.location not in OPEN_RESPONSE_ENUMS:
        errors.append(f"{ctx.path}: new members {added} in a closed union")
    for tag in sorted(old_map.keys() & new_map.keys()):
        errors.extend(_compare({"$ref": old_map[tag]}, {"$ref": new_map[tag]}, ctx.at(f"<{tag}>")))
    return errors


def _compare_single(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    """Two alternatives of compatible JSON types."""
    errors: list[str] = []
    changed_default = "default" in old and old["default"] != new.get("default", _MISSING)
    if ctx.role == "request" and changed_default:
        errors.append(f"{ctx.path}: default of a union member changed")
    errors += _compare_values(old, new, ctx)
    errors += _compare_bounds(old, new, ctx)
    kind = _kind(old) if _kind(old) != "any" else _kind(new)
    if kind == "object":
        errors += _compare_object(old, new, ctx)
    elif kind == "array":
        errors += _compare(old.get("items", _ANY), new.get("items", _ANY), ctx.at("[]"))
    return errors


def _compare_values(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    old_values, new_values = _values(old), _values(new)
    if ctx.role == "request":
        return _request_values(old_values, new_values, ctx)
    if old_values is None:
        return []
    if new_values is None:
        return [f"{ctx.path}: no longer limited to {old_values}"]
    added = [v for v in new_values if v not in old_values]
    if added and ctx.location not in OPEN_RESPONSE_ENUMS:
        return [f"{ctx.path}: new values {added} in a closed response enum ({ctx.location})"]
    return []


def _request_values(
    old_values: list[object] | None, new_values: list[object] | None, ctx: _Context
) -> list[str]:
    if new_values is None:
        return []
    if old_values is None:
        return [f"{ctx.path}: now limited to {new_values}"]
    removed = [v for v in old_values if v not in new_values]
    return [f"{ctx.path}: enum values removed: {removed}"] if removed else []


#: (keyword, which direction narrows a request): "upper" bounds narrow when lowered.
_BOUNDS: Sequence[tuple[str, Literal["upper", "lower"]]] = (
    ("maxLength", "upper"),
    ("maximum", "upper"),
    ("exclusiveMaximum", "upper"),
    ("maxItems", "upper"),
    ("maxProperties", "upper"),
    ("minLength", "lower"),
    ("minimum", "lower"),
    ("exclusiveMinimum", "lower"),
    ("minItems", "lower"),
    ("minProperties", "lower"),
)


def _compare_bounds(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    """Requests may only loosen bounds; responses may only tighten them."""
    errors: list[str] = []
    wide, narrow = (new, old) if ctx.role == "request" else (old, new)
    for keyword, side in _BOUNDS:
        w, n = wide.get(keyword), narrow.get(keyword)
        if w is None:
            continue  # the accepting side is unbounded here
        if n is None or (w < n if side == "upper" else w > n):
            errors.append(f"{ctx.path}: {keyword} {old.get(keyword)} -> {new.get(keyword)}")
    for keyword in ("pattern", "format"):
        if keyword in wide and wide.get(keyword) != narrow.get(keyword):
            errors.append(f"{ctx.path}: {keyword} changed")
    return errors


def _compare_object(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    errors: list[str] = []
    old_props: Mapping[str, Schema] = old.get("properties", {})
    new_props: Mapping[str, Schema] = new.get("properties", {})
    old_required, new_required = set(old.get("required", ())), set(new.get("required", ()))
    for name in sorted(old_props):
        where = ctx.at(f".{name}", prop=name)
        if name not in new_props:
            errors.append(f"{where.path}: property removed")
            continue
        if ctx.role == "request" and name in new_required - old_required:
            errors.append(f"{where.path}: became required")
        if ctx.role == "response" and name in old_required - new_required:
            errors.append(f"{where.path}: was required, became optional")
        errors.extend(_compare(old_props[name], new_props[name], where))
    if ctx.role == "request":
        for name in sorted(new_required - old_props.keys()):
            errors.append(f"{ctx.path}.{name}: new required property")
    errors += _compare_additional(old, new, ctx)
    return errors


def _additional(node: Schema) -> Schema | None:
    """`additionalProperties` as a schema (absent or true: any), None when closed."""
    value = node.get("additionalProperties", True)
    if value is False:
        return None
    return _ANY if value is True else value


def _compare_additional(old: Schema, new: Schema, ctx: _Context) -> list[str]:
    old_extra, new_extra = _additional(old), _additional(new)
    where = ctx.at("{*}")
    if ctx.role == "request":
        if old_extra is None:
            return []
        if new_extra is None:
            return [f"{ctx.path}: additionalProperties closed"]
        return _compare(old_extra, new_extra, where)
    # Responses: clients ignore unknown keys of a model; maps keep their value type.
    if old_extra is None or new_extra is None:
        return []
    return _compare(old_extra, new_extra, where)


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def check_files(baseline: Path = BASELINE, current: Path = CURRENT) -> list[str]:
    """`check` on the committed baseline and schema."""
    return check(load(baseline), load(current))


def format_errors(errors: Iterable[str]) -> str:
    return "\n".join(f"  - {error}" for error in errors)
