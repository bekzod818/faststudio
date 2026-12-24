"""The item list and the verdict rows of the 1.0 API audit (M68, ADR-0030).

Every item of the committed M67 tables, and every shape, property and enum
value of the frozen contract baseline, gets a stable id such as
``py:faststudio.admin.Admin(engine)`` or ``route:GET /api/v1/meta``.
``docs/api-audit-1.0.md`` gives each id a verdict. A row names one id, or a
pattern in which ``*`` matches any text; the most specific matching row
decides (the one with the most literal characters, then the fewest ``*``).

The tables are read from their committed files: ``test_pins`` already proves
that those files match the code.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.stability._tables import path_for

ROOT = Path(__file__).resolve().parents[2]
DOCUMENT = ROOT / "docs" / "api-audit-1.0.md"
BASELINE = Path(__file__).resolve().parent / "contract" / "baseline.schema.json"

VERDICTS = ("keep", "rename", "make private", "document", "fix")

#: Id prefix -> what it covers. Every prefix must yield at least one item.
FAMILIES = {
    "py": "Python names: classes, functions, parameters, attributes, members, fields",
    "literal": "Literal aliases and Literal-typed parameters and fields",
    "route": "HTTP routes, by method and path",
    "serving": "SPA and static serving rules",
    "mount": "mounted sub-applications",
    "error": "error `code` values",
    "issue": "validation issue `type` values",
    "limit": "documented limits and defaults",
    "header": "response headers, request headers and the download CSP",
    "hook": "how exceptions raised by host hooks map to HTTP answers",
    "cli": "CLI commands, arguments and exit codes",
    "wire": "cookies, environment variables, header names, storage keys, prefixes",
    "contrib": "`contrib` tables, columns and mapped classes",
    "stored": "stored values: audit records, permissions, uploads, password hashes",
    "contract": "contract shapes, properties and enum values",
}

BEGIN = "<!-- audit:begin -->"
END = "<!-- audit:end -->"
_ROW = re.compile(r"^\|(?P<cells>.*)\|\s*$")
_SEPARATOR = re.compile(r"^\|[\s:|-]+\|\s*$")
_ITEM = re.compile(r"^`(?P<pattern>[^`]+)`$")


class AuditError(ValueError):
    """The audit document cannot be read."""


@dataclass(frozen=True)
class Row:
    pattern: str
    verdict: str
    notes: str
    line: int


# -- items ---------------------------------------------------------------------


def _table(name: str) -> Any:
    return json.loads(path_for(name).read_text(encoding="utf-8"))


def _parameters(prefix: str, parameters: list[dict[str, Any]]) -> set[str]:
    return {f"{prefix}({p['name']})" for p in parameters if p["name"] not in {"self", "cls"}}


def _python_items() -> set[str]:
    items: set[str] = set()
    for name, entry in _table("python_signatures").items():
        item = f"py:{name}"
        items.add(item)
        if isinstance(entry.get("parameters"), list):
            items |= _parameters(item, entry["parameters"])
        init = entry.get("init")
        if isinstance(init, dict):
            items |= _parameters(item, init["parameters"])
        for group in ("attributes", "members"):
            value = entry.get(group)
            if isinstance(value, (dict, list)):
                items |= {f"{item}.{member}" for member in value}
        for field in entry.get("fields") or ():
            items.add(f"{item}.{field['name']}")
    for name, entry in _table("python_protocols").items():
        items.add(f"py:{name}")
        for group in ("required", "optional"):
            items |= {f"py:{name}.{member}" for member in entry[group]}
    items |= {f"py:{name}" for name in _table("python_exceptions")}
    return items


def _http_items() -> set[str]:
    items: set[str] = set()
    routes = _table("http_routes")
    for route in routes["routes"]:
        items.add(f"route:{','.join(route['methods'])} {route['path']}")
    items |= {f"serving:{rule['request']}" for rule in routes["serving"]}
    items |= {f"mount:{mount['path']}" for mount in routes["mounts"]}
    errors = _table("http_errors")
    items |= {f"error:{code}" for code in errors["codes"]}
    items |= {f"issue:{kind}" for kind in errors["issue_types"]}
    for group, values in _table("http_limits").items():
        items |= {f"limit:{group}.{key}" for key in values}
    headers = _table("http_headers")
    items |= {f"header:{name}" for name in headers["common_headers"]}
    items |= {f"header:request {name}" for name in headers["request_headers"].values()}
    items |= {"header:download_csp", "header:locales"}
    items |= {f"hook:{scenario}" for scenario in _table("http_hook_exceptions")["scenarios"]}
    return items


def _cli_items() -> set[str]:
    cli = _table("cli")
    items = {"cli:prog"}
    for command, arguments in cli["commands"].items():
        items.add(f"cli:{command}")
        items |= {f"cli:{command} {arg}" for arg in arguments if arg != "-h --help"}
    items |= {f"cli:exit {code}" for code in cli["exit_codes"]["documented"]}
    return items


def _wire_items() -> set[str]:
    wire = _table("wire_names")
    items = {"wire:base_url_default", "wire:api_prefix", "wire:schema_version"}
    cookies = wire["cookies"]
    items |= {f"wire:cookie {name}" for name in cookies if name.startswith("faststudio_")}
    items |= {"wire:cookie path_rule", "wire:cookie secure_default"}
    items |= {f"wire:env {name}" for name in wire["environment_variables"]["read_by_the_package"]}
    items |= {f"wire:header {entry['name']}" for entry in wire["headers"].values()}
    items |= {f"wire:storage {key}" for key in wire["spa"]["storage_keys"]}
    return items


def _contrib_items() -> set[str]:
    schemas = _table("contrib_schemas")
    items: set[str] = set()
    for table, entry in schemas["tables"].items():
        items.add(f"contrib:{table}")
        items |= {f"contrib:{table}.{column}" for column in entry["columns"]}
    for module, classes in schemas["mapped_classes"].items():
        for key, value in classes.items():
            items.add(f"contrib:{module}.{key}")
            if isinstance(value, dict):
                items |= {f"contrib:{module}.{key}.{attr}" for attr in value["attributes"]}
    return items


def _stored_items() -> set[str]:
    stored = _table("stored_values")
    items = {f"stored:audit.action {action}" for action in stored["audit"]["actions"]}
    items |= {f"stored:audit.{key}" for key in stored["audit"] if key != "actions"}
    items |= {f"stored:permission.{action}" for action in stored["permissions"]["builtin_actions"]}
    items |= {
        f"stored:permissions.{key}" for key in stored["permissions"] if key != "builtin_actions"
    }
    for group in ("password_hashes", "uploads"):
        items |= {f"stored:{group}.{key}" for key in stored[group]}
    items.add("stored:identity")
    return items


def _contract_items() -> set[str]:
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    items: set[str] = set()
    for name, shape in baseline["$defs"].items():
        items.add(f"contract:{name}")
        items |= {f"contract:{name}.{prop}" for prop in shape.get("properties", {})}
        items |= {f"contract:{name}={value}" for value in shape.get("enum", ())}
    return items


def pinned_items() -> set[str]:
    """Every id the audit must cover."""
    return (
        _python_items()
        | _literal_items()
        | _http_items()
        | _cli_items()
        | _wire_items()
        | _contrib_items()
        | _stored_items()
        | _contract_items()
    )


def _literal_items() -> set[str]:
    return {f"literal:{name}" for name in _table("python_literals")}


# -- rows ----------------------------------------------------------------------


def read_document() -> str:
    return DOCUMENT.read_text(encoding="utf-8")


def parse_rows(text: str) -> list[Row]:
    """The verdict rows between the audit markers, checked for shape."""
    lines = text.splitlines()
    begins = [n for n, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [n for n, line in enumerate(lines) if line.strip() == END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        msg = f"the document needs exactly one {BEGIN} ... {END} pair of markers"
        raise AuditError(msg)
    rows: list[Row] = []
    seen: dict[str, int] = {}
    for index in range(begins[0] + 1, ends[0]):
        line = lines[index]
        match = _ROW.match(line)
        if match is None or _SEPARATOR.match(line):
            continue
        cells = [cell.strip() for cell in match["cells"].split("|")]
        number = index + 1
        if cells[:2] == ["Item", "Verdict"]:
            continue
        if len(cells) != 3:
            msg = f"line {number}: a row has three cells: item, verdict, notes"
            raise AuditError(msg)
        item, verdict, notes = cells
        found = _ITEM.match(item)
        if found is None:
            msg = f"line {number}: the item must be in backticks"
            raise AuditError(msg)
        pattern = found["pattern"]
        if verdict not in VERDICTS:
            msg = f"line {number}: unknown verdict {verdict!r}; use one of {VERDICTS}"
            raise AuditError(msg)
        if verdict != "keep" and not re.search(r"Migration:\s*\S", notes):
            msg = f"line {number}: a {verdict!r} verdict needs a 'Migration:' line"
            raise AuditError(msg)
        if pattern in seen:
            msg = f"line {number}: `{pattern}` is listed twice (first on line {seen[pattern]})"
            raise AuditError(msg)
        seen[pattern] = number
        rows.append(Row(pattern, verdict, notes, line=number))
    if not rows:
        msg = "the audit markers enclose no rows"
        raise AuditError(msg)
    return rows


def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(".*".join(re.escape(part) for part in pattern.split("*")), re.DOTALL)


def _specificity(row: Row) -> tuple[int, int]:
    return (len(row.pattern.replace("*", "")), -row.pattern.count("*"))


def resolve(items: set[str], rows: list[Row]) -> dict[str, Row]:
    """The deciding row of each item that any row matches."""
    compiled = [(row, _compile(row.pattern)) for row in rows]
    chosen: dict[str, Row] = {}
    for item in items:
        matching = [row for row, regex in compiled if regex.fullmatch(item)]
        if matching:
            chosen[item] = max(matching, key=_specificity)
    return chosen


def problems(items: set[str], rows: list[Row]) -> list[str]:
    """Items without a verdict, then rows that match no item."""
    chosen = resolve(items, rows)
    found = [f"{item} has no verdict row" for item in sorted(items - set(chosen))]
    for row in rows:
        regex = _compile(row.pattern)
        if not any(regex.fullmatch(item) for item in items):
            found.append(f"line {row.line}: `{row.pattern}` matches no pinned item")
    return found


def verdicts() -> Counter[str]:
    """How many items each verdict decides, for the audit summary."""
    rows = parse_rows(read_document())
    return Counter(row.verdict for row in resolve(pinned_items(), rows).values())
