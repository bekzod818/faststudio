"""The item list and the verdict rows of the 1.0 API audit (M68, ADR-0030).

Every item of the committed M67 tables, and every shape, property and enum
value of the frozen contract baseline, gets a stable id such as
``py:faststudio.admin.Admin(engine)`` or ``route:GET /api/v1/meta``.
``docs/api-audit-1.0.md`` gives each id a verdict. A row names one id, or a
pattern in which ``*`` matches any text; the most specific matching row
decides (the one with the most literal characters, then the fewest ``*``).

The tables are read from their committed files: ``test_pins`` already proves
that those files match the code.

``audit_items.txt`` freezes the item list the M68 audit was written against.
An item pinned later must be decided by a row of its own (no ``*``), so a
broad ``keep`` pattern never accepts a new name silently. Regenerating the
list is a reviewed change::

    uv run python -m tests.stability._audit            # exit 1 if the list differs
    uv run python -m tests.stability._audit --write    # rewrite it (review the diff!)
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from tests.stability._source import REPO
from tests.stability._tables import path_for

DOCUMENT = REPO / "docs" / "api-audit-1.0.md"
BASELINE = Path(__file__).resolve().parent / "contract" / "baseline.schema.json"
FROZEN_ITEMS = Path(__file__).resolve().parent / "audit_items.txt"

VERDICTS = ("keep", "rename", "make private", "document", "fix")
#: The order of the verdicts in the document's ``Totals:`` line.
TOTALS_ORDER = ("keep", "document", "fix", "rename", "make private")

#: Id prefix -> what it covers. Every prefix must yield at least one item.
FAMILIES = {
    "py": (
        "Python names: classes, functions, parameters, attributes, members, fields,"
        " and re-export paths (`py:faststudio.Admin`)"
    ),
    "literal": (
        "Literal aliases and Literal-typed parameters and fields, and each of"
        " their values (`literal:faststudio.storage.Upload.kind=image`)"
    ),
    "route": "HTTP routes, by method and path",
    "serving": "SPA and static serving rules",
    "mount": "mounted sub-applications",
    "error": (
        "error `code` values, and the code each `HTTPException` status maps to (`error:http 404`)"
    ),
    "issue": "validation issue `type` values",
    "limit": "documented limits and defaults",
    "header": (
        "response headers, request headers, the download CSP, and the header"
        " scenarios (`header:scenario download`)"
    ),
    "hook": "how exceptions raised by host hooks map to HTTP answers",
    "cli": (
        "CLI commands, arguments (global ones as `cli:global <arg>`), whether a"
        " command is required (`cli:command_required`) and exit codes"
    ),
    "wire": (
        "cookies, environment variables, header names, storage keys, prefixes,"
        " SPA constants (`wire:spa frontend/src/api/client.ts#CSRF_COOKIE`) and"
        " the root logger name (`wire:logger faststudio`)"
    ),
    "contrib": "`contrib` tables, columns and mapped classes",
    "stored": "stored values: audit records, permissions, uploads, password hashes",
    "contract": "contract shapes, properties and enum values",
}

BEGIN = "<!-- audit:begin -->"
END = "<!-- audit:end -->"
HEADER = ("Item", "Verdict", "Notes")
_ROW = re.compile(r"^\|(?P<cells>.*)\|$")
_SEPARATOR_CELL = re.compile(r"^:?-+:?$")
_ITEM = re.compile(r"^`(?P<pattern>[^`]+)`$")
_TOTALS = re.compile(
    r"^Totals: "
    + ", ".join(
        f"{verdict} (?P<{verdict.replace(' ', '_')}>0|[1-9][0-9]*)" for verdict in TOTALS_ORDER
    )
    + r"\.$"
)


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
    aliases: set[str] = set()
    for name, entry in _table("python_signatures").items():
        item = f"py:{name}"
        items.add(item)
        aliases |= {f"py:{alias}" for alias in entry.get("aliases") or ()}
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
    # A re-export path (``faststudio.Admin``) is an item of its own.
    return items | aliases


def _http_items() -> set[str]:
    items: set[str] = set()
    routes = _table("http_routes")
    for route in routes["routes"]:
        items.add(f"route:{','.join(route['methods'])} {route['path']}")
    items |= {f"serving:{rule['request']}" for rule in routes["serving"]}
    items |= {f"mount:{mount['path']}" for mount in routes["mounts"]}
    errors = _table("http_errors")
    items |= {f"error:{code}" for code in errors["codes"]}
    items |= {f"error:http {status}" for status in errors["http_exception_codes"]}
    items |= {f"issue:{kind}" for kind in errors["issue_types"]}
    for group, values in _table("http_limits").items():
        items |= {f"limit:{group}.{key}" for key in values}
    headers = _table("http_headers")
    items |= {f"header:{name}" for name in headers["common_headers"]}
    items |= {f"header:request {name}" for name in headers["request_headers"].values()}
    items |= {"header:download_csp", "header:locales"}
    items |= {f"header:scenario {name}" for name in headers["scenarios"]}
    items |= {f"hook:{scenario}" for scenario in _table("http_hook_exceptions")["scenarios"]}
    return items


def _cli_items() -> set[str]:
    cli = _table("cli")
    items = {"cli:prog", "cli:command_required"}
    items |= {
        f"cli:global {arg}"
        for arg, spec in cli["global_arguments"].items()
        if not _is_help(arg, spec)
    }
    for command, arguments in cli["commands"].items():
        items.add(f"cli:{command}")
        items |= {
            f"cli:{command} {arg}" for arg, spec in arguments.items() if not _is_help(arg, spec)
        }
    items |= {f"cli:exit {code}" for code in cli["exit_codes"]["documented"]}
    return items


def _is_help(argument: str, spec: Any) -> bool:
    """argparse's own ``-h --help``: not an item."""
    return argument == "-h --help" and isinstance(spec, dict) and spec.get("kind") == "help"


def _wire_items() -> set[str]:
    wire = _table("wire_names")
    items = {"wire:base_url_default", "wire:api_prefix", "wire:schema_version"}
    cookies = wire["cookies"]
    items |= {f"wire:cookie {name}" for name in cookies if name.startswith("faststudio_")}
    items |= {"wire:cookie path_rule", "wire:cookie secure_default"}
    items |= {f"wire:env {name}" for name in wire["environment_variables"]["read_by_the_package"]}
    items |= {f"wire:header {entry['name']}" for entry in wire["headers"].values()}
    items |= {f"wire:storage {key}" for key in wire["spa"]["storage_keys"]}
    items |= {f"wire:spa {key}" for key in wire["spa"]["constants"]}
    items.add(f"wire:logger {wire['logger']}")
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
    items: set[str] = set()
    for name, entry in _table("python_literals").items():
        items.add(f"literal:{name}")
        items |= {f"literal:{name}={value}" for value in entry["values"]}
    return items


# -- rows ----------------------------------------------------------------------


def read_document() -> str:
    return DOCUMENT.read_text(encoding="utf-8")


def _marked_lines(text: str) -> list[tuple[int, str]]:
    """The lines strictly between the audit markers, with 1-based numbers."""
    lines = text.splitlines()
    begins = [n for n, line in enumerate(lines) if line.strip() == BEGIN]
    ends = [n for n, line in enumerate(lines) if line.strip() == END]
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        msg = f"the document needs exactly one {BEGIN} ... {END} pair of markers"
        raise AuditError(msg)
    return [(index + 1, lines[index]) for index in range(begins[0] + 1, ends[0])]


def _cells(number: int, line: str) -> list[str] | None:
    """The three cells of a verdict row; ``None`` for the header and separator.

    Every line between the markers that starts with ``|`` (after leading
    blanks) is table syntax and must be well formed: a malformed row that was
    skipped would let a wildcard decide its item.
    """
    match = _ROW.match(line.strip())
    if match is None:
        msg = f"line {number}: a table row must start and end with `|`"
        raise AuditError(msg)
    cells = [cell.strip() for cell in match["cells"].split("|")]
    if len(cells) != len(HEADER):
        msg = (
            f"line {number}: a row has three cells: item, verdict, notes;"
            " `|` is not allowed inside a cell, not even escaped as `\\|`"
        )
        raise AuditError(msg)
    if all(_SEPARATOR_CELL.match(cell) for cell in cells):
        return None
    if cells[0] == HEADER[0]:
        if tuple(cells) != HEADER:
            msg = f"line {number}: the table header is `| {' | '.join(HEADER)} |`"
            raise AuditError(msg)
        return None
    return cells


def parse_rows(text: str) -> list[Row]:
    """The verdict rows between the audit markers, checked for shape."""
    rows: list[Row] = []
    seen: dict[str, int] = {}
    for number, line in _marked_lines(text):
        if not line.strip().startswith("|"):
            continue
        cells = _cells(number, line)
        if cells is None:
            continue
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


def parse_totals(text: str) -> dict[str, int]:
    """The verdict counts the document states, from its one ``Totals:`` line.

    The line sits between the markers, outside any table, exactly as
    ``Totals: keep N, document N, fix N, rename N, make private N.``
    """
    found: list[tuple[int, re.Match[str]]] = []
    for number, line in _marked_lines(text):
        if not line.strip().lower().startswith("totals"):
            continue
        match = _TOTALS.fullmatch(line)
        if match is None:
            msg = (
                f"line {number}: the totals line reads exactly 'Totals: keep N, document N,"
                " fix N, rename N, make private N.'"
            )
            raise AuditError(msg)
        found.append((number, match))
    if len(found) != 1:
        lines = ", ".join(str(number) for number, _ in found)
        msg = "the audit markers need exactly one 'Totals:' line" + (
            f" (found on lines {lines})" if found else ""
        )
        raise AuditError(msg)
    match = found[0][1]
    return {verdict: int(match[verdict.replace(" ", "_")]) for verdict in TOTALS_ORDER}


# -- resolution ----------------------------------------------------------------


def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(".*".join(re.escape(part) for part in pattern.split("*")), re.DOTALL)


def _specificity(row: Row) -> tuple[int, int]:
    return (len(row.pattern.replace("*", "")), -row.pattern.count("*"))


def _matches(items: set[str], rows: list[Row]) -> dict[str, list[Row]]:
    """Every row that matches each item, in document order."""
    compiled = [(row, _compile(row.pattern)) for row in rows]
    return {item: [row for row, regex in compiled if regex.fullmatch(item)] for item in items}


def resolve(items: set[str], rows: list[Row]) -> dict[str, Row]:
    """The deciding row of each item that any row matches.

    On a tie the first row in document order is returned; ``problems()``
    reports every tie, so the committed audit has none.
    """
    return {
        item: max(matching, key=_specificity)
        for item, matching in _matches(items, rows).items()
        if matching
    }


def problems(items: set[str], rows: list[Row], frozen: frozenset[str] | None = None) -> list[str]:
    """Everything that keeps the audit from deciding each item exactly once.

    In order: items without a verdict, items whose best rows tie, items pinned
    after the frozen list that only a wildcard decides, frozen items that are
    no longer pinned, rows that match no item, and rows that every match
    leaves to a more specific row. ``frozen`` defaults to ``audit_items.txt``.
    """
    if frozen is None:
        frozen = read_frozen_items()
    matches = _matches(items, rows)
    chosen = resolve(items, rows)
    # The rows of top specificity for each item: one, or a tie.
    best = {
        item: [row for row in matches[item] if _specificity(row) == _specificity(chosen[item])]
        for item in chosen
    }
    found = [f"{item} has no verdict row" for item in sorted(items - set(chosen))]
    for item in sorted(chosen):
        if len(best[item]) > 1:
            where = ", ".join(f"`{row.pattern}` (line {row.line})" for row in best[item])
            found.append(f"{item} is decided by equally specific rows: {where}")
    for item in sorted(set(chosen) - frozen):
        row = chosen[item]
        if "*" in row.pattern:
            found.append(
                f"{item} is not in {FROZEN_ITEMS.name} and needs a row of its own;"
                f" only `{row.pattern}` (line {row.line}) decides it"
            )
    found += [
        f"{item} is in {FROZEN_ITEMS.name} but no longer pinned; regenerate the list"
        for item in sorted(frozen - items)
    ]
    deciding = {row for tied in best.values() for row in tied}
    for row in rows:
        if not any(row in matching for matching in matches.values()):
            found.append(f"line {row.line}: `{row.pattern}` matches no pinned item")
        elif row not in deciding:
            found.append(
                f"line {row.line}: `{row.pattern}` decides no item; a more specific row"
                " decides every item it matches"
            )
    return found


def verdicts() -> Counter[str]:
    """How many items each verdict decides, for the audit summary."""
    rows = parse_rows(read_document())
    return Counter(row.verdict for row in resolve(pinned_items(), rows).values())


# -- the frozen item list --------------------------------------------------------


def parse_items(text: str) -> frozenset[str]:
    """The ids of an item list, one per line."""
    return frozenset(text.splitlines())


def read_frozen_items(path: Path = FROZEN_ITEMS) -> frozenset[str]:
    """The ids the M68 audit was written against."""
    return parse_items(path.read_text(encoding="utf-8"))


def render_items(items: set[str]) -> str:
    """The exact text of ``audit_items.txt``: sorted ids, one per line."""
    return "".join(f"{item}\n" for item in sorted(items))


def main(argv: list[str], path: Path = FROZEN_ITEMS) -> int:
    """Check (exit 1 if it differs) or, with ``--write``, rewrite the frozen list."""
    if argv not in ([], ["--write"]):
        print(__doc__, file=sys.stderr)
        return 2
    text = render_items(pinned_items())
    current = path.read_text(encoding="utf-8") if path.exists() else None
    if current == text:
        return 0
    if argv:
        path.write_text(text, encoding="utf-8")
        print(f"wrote: {path.name}")
        return 0
    print(f"stale: {path.name}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
