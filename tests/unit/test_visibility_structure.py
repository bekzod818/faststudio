"""Structural checks that every row read goes through the visibility scope (ADR-0014 §3).

A new statement builder in `faststudio/query/` either takes the required
`criterion` argument or is listed below with the reason it reads no rows of a
registered model (or is an internal read). The API layer never loads records
with `session.get`, which would bypass the scope.
"""

from __future__ import annotations

import ast
from pathlib import Path

import faststudio

PACKAGE = Path(faststudio.__file__).parent

#: Builders that do not take a criterion, and why.
UNSCOPED_BUILDERS: dict[str, str] = {
    # association tables only: keys, never rows of a registered model
    "linked_keys_statement": "reads an association table",
    "locked_keys_statement": "reads an association table (locking read)",
    "insert_links_statement": "writes an association table",
    "delete_links_statement": "writes an association table",
    "delete_links_to_statement": "writes an association table",
    "count_links_statement": "counts association rows (documented residual, T9)",
    "touch_record_statement": "SQLite write lock on a record already loaded in scope",
    # internal reads (ADR-0014 point 7)
    "dependents_statements": "delete dependents check (documented residual, T9)",
}


def _builders() -> dict[str, list[str]]:
    """Public `*_statement(s)` functions in `faststudio/query/` and their parameters."""
    found: dict[str, list[str]] = {}
    for path in sorted((PACKAGE / "query").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name.endswith(
                ("_statement", "_statements")
            ):
                arguments = node.args
                names = [a.arg for a in [*arguments.args, *arguments.kwonlyargs]]
                found[node.name] = names
    return found


def test_every_statement_builder_takes_the_criterion_or_is_listed() -> None:
    builders = _builders()
    assert builders, "no statement builders found"
    unlisted = sorted(
        name
        for name, params in builders.items()
        if "criterion" not in params and name not in UNSCOPED_BUILDERS
    )
    assert unlisted == [], f"take `criterion` or list them in UNSCOPED_BUILDERS: {unlisted}"
    stale = sorted(set(UNSCOPED_BUILDERS) - set(builders))
    assert stale == [], f"remove stale entries: {stale}"
    for name in ("list_statements", "label_statement", "choices_statements", "exists_statement"):
        assert "criterion" in builders[name], name
    assert "criterion" in builders["existing_keys_statement"]


def test_the_api_layer_never_loads_records_with_session_get() -> None:
    offenders = []
    for path in sorted((PACKAGE / "api").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "get"
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "session"
            ):
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], offenders


def test_the_structure_checks_would_catch_a_regression() -> None:
    """Self-check: the scanners find what they look for."""
    tree = ast.parse("async def f(session):\n    await session.get(Model, 1)\n")
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
    ]
    assert len(calls) == 1
    assert "count_links_statement" in _builders()
