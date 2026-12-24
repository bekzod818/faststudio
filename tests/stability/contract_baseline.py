"""Check the API contract against its frozen baseline, or move the baseline forward.

    uv run python -m tests.stability.contract_baseline           # exit 1 if incompatible or behind
    uv run python -m tests.stability.contract_baseline --write   # record additions

``--write`` copies ``src/faststudio/schemas/contract.schema.json`` to
``tests/stability/contract/baseline.schema.json``, and the role of each
top-level shape (``scripts/export_contract.py``) to ``contract/roles.json``,
only when the change is additive (see ``tests/stability/_contract.py``), and refuses otherwise. A
refusal means the change breaks ``/api/v1`` (ADR-0029 §1.2): ship it as
``/api/v2`` with ``schema_version "2"`` in a major release, or, for a change
under the security exception (§1.7) or the hardening rule (§1.8), replace the
baseline by hand in a reviewed change that cites the section.
"""

from __future__ import annotations

import json
import sys

from tests.stability import _contract
from tests.stability._contract import (
    BASELINE,
    CURRENT,
    ROLES,
    UnsupportedSchemaError,
    check,
    format_errors,
    load,
    load_roles,
)


def main(argv: list[str]) -> int:
    if argv not in ([], ["--write"]):
        print(__doc__, file=sys.stderr)
        return 2
    write = argv == ["--write"]
    current_text = CURRENT.read_text(encoding="utf-8")
    current_roles = _roles_text(_contract.roles())
    if not BASELINE.exists():
        if write:
            return _save(current_text, current_roles, "created")
        return _fail(f"missing: {BASELINE}; use --write")
    if (problem := _problem(write)) is not None or (
        not write and not _same(current_text, current_roles)
    ):
        return _fail(problem or "behind: compatible additions; record them with --write")
    if _same(current_text, current_roles):
        print("OK: the contract matches its baseline")
        return 0
    return _save(current_text, current_roles, "wrote (additive changes only)")


def _same(schema: str, roles: str) -> bool:
    return (
        BASELINE.read_text(encoding="utf-8") == schema
        and ROLES.read_text(encoding="utf-8") == roles
    )


def _problem(write: bool) -> str | None:
    """Why the current contract cannot replace the baseline, or None."""
    if not ROLES.exists():
        return f"missing: {ROLES}; restore it from git (it is part of the baseline)"
    try:
        errors = check(
            load(BASELINE),
            load(CURRENT),
            old_roles=load_roles(ROLES),
            new_roles=_contract.roles(),
        )
    except UnsupportedSchemaError as exc:
        return f"cannot check the contract: {exc}"
    if errors:
        return (
            f"{'refused' if write else 'incompatible'}: the contract changed in ways a v1 "
            "client would notice (ADR-0029 §1.2):\n" + format_errors(errors)
        )
    return None


def _roles_text(roles: dict[str, _contract.Role]) -> str:
    return json.dumps(roles, indent=2, sort_keys=True) + "\n"


def _save(schema: str, roles: str, verb: str) -> int:
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(schema, encoding="utf-8")
    ROLES.write_text(roles, encoding="utf-8")
    print(f"{verb}: {BASELINE.name}, {ROLES.name}")
    return 0


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
