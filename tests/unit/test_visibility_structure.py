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
    # ADR-0023 §6-7: whether any row, visible or not, still stores a file key
    "key_stored_statement": "upload reference check (one key, one row; never delete in use)",
    # ADR-0031 §2: the account keys a delete would unlink, sent only to the
    # guard's protected_accounts, never to the client (documented residual, T15)
    "link_targets_statement": "protected-account check of a delete (association keys)",
    "link_sources_statement": "protected-account check of a delete (association keys)",
    "matched_links_statement": "protected-account check of a custom action (association keys)",
    "cascaded_links_statement": "protected-account check of a cascading delete (association keys)",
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
    for name in (
        "list_statements",
        "label_statement",
        "choices_statements",
        "record_statement",
        "keys_in_scope_statement",
        "exists_statement",
        "metric_statement",
        "date_chart_statement",
        "category_chart_statement",
        "category_rest_statement",
        "records_statement",
    ):
        assert "criterion" in builders[name], name
    assert "criterion" in builders["existing_keys_statement"]


def _loads_by_identity(tree: ast.AST) -> list[int]:
    """Lines calling `<x>.get(<y>.model, ...)` or `<a session variable>.get(...)`.

    An identity-map load (`AsyncSession.get`) bypasses the visibility scope.
    Matched: any `.get` whose first argument is a `.model` attribute, and any
    `.get` on a variable whose name contains "session". Not matched: a session
    under another name loading a bare class name (keep sessions named
    `session` in the API layer).
    """
    lines = []
    for node in ast.walk(tree):
        if not (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "get"
            and node.args
        ):
            continue
        first = node.args[0]
        model_attr = isinstance(first, ast.Attribute) and first.attr == "model"
        session_var = isinstance(node.func.value, ast.Name) and "session" in node.func.value.id
        if model_attr or session_var:
            lines.append(node.lineno)
    return lines


def test_the_api_layer_never_loads_records_by_identity() -> None:
    offenders = [
        f"{path.name}:{line}"
        for path in sorted((PACKAGE / "api").glob("*.py"))
        for line in _loads_by_identity(ast.parse(path.read_text(encoding="utf-8")))
    ]
    assert offenders == [], offenders


#: API functions allowed to build `select(...)` inline (`module:function`), and why.
INLINE_SELECTS: dict[str, str] = {
    "_escalation.py:_lock": "internal read: escalation rules (ADR-0014 point 7)",
    "_escalation.py:_codenames": "internal read: escalation rules (ADR-0014 point 7)",
    "_escalation.py:_group_codenames": "internal read: escalation rules (ADR-0014 point 7)",
    "_permission_sync.py:plan_sync": "internal read: permission sync (ADR-0014 point 7)",
    "_permission_sync.py:_created_query": "internal read: permission sync (ADR-0014 point 7)",
    "_scope.py:validated_criterion": "validates a criterion's FROM list; executes nothing",
    "write.py:_lock_record": "locks the record already loaded in scope",
}


def _inline_selects(path: Path) -> set[str]:
    """`module:function` for every `select(...)` call inside a function of `path`."""
    found: set[str] = set()
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(function):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id == "select"
            ):
                found.add(f"{path.name}:{function.name}")
    return found


def test_inline_selects_in_the_api_layer_are_listed() -> None:
    """Row reads belong in `query/` builders, which take the criterion."""
    found = {
        name for path in sorted((PACKAGE / "api").glob("*.py")) for name in _inline_selects(path)
    }
    assert found <= set(INLINE_SELECTS), sorted(found - set(INLINE_SELECTS))
    assert set(INLINE_SELECTS) <= found, sorted(set(INLINE_SELECTS) - found)  # no stale entries


def test_the_structure_checks_would_catch_a_regression() -> None:
    """Self-check: the scanners find what they look for."""
    tree = ast.parse(
        "async def f(session, db, registered, headers):\n"
        "    await session.get(Model, 1)\n"
        "    await db.get(registered.model, 1)\n"
        "    headers.get('origin')\n"
    )
    assert _loads_by_identity(tree) == [2, 3]
    assert "count_links_statement" in _builders()
