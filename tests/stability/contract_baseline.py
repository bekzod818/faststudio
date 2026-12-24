"""Check the API contract against its frozen baseline, or move the baseline forward.

    uv run python -m tests.stability.contract_baseline           # exit 1 if incompatible or behind
    uv run python -m tests.stability.contract_baseline --write   # record additions

``--write`` copies ``src/faststudio/schemas/contract.schema.json`` to
``tests/stability/contract/baseline.schema.json`` only when the change is
additive (see ``tests/stability/_contract.py``), and refuses otherwise. A
refusal means the change breaks ``/api/v1`` (ADR-0029 §1.2): ship it as
``/api/v2`` with ``schema_version "2"`` in a major release, or, for a change
under the security exception (§1.7) or the hardening rule (§1.8), replace the
baseline by hand in a reviewed change that cites the section.
"""

from __future__ import annotations

import sys

from tests.stability._contract import BASELINE, CURRENT, check, format_errors, load


def main(argv: list[str]) -> int:
    if argv not in ([], ["--write"]):
        print(__doc__, file=sys.stderr)
        return 2
    write = argv == ["--write"]
    current_text = CURRENT.read_text(encoding="utf-8")
    if not BASELINE.exists():
        return _create(current_text) if write else _fail(f"missing: {BASELINE}; use --write")
    errors = check(load(BASELINE), load(CURRENT))
    if errors:
        return _fail(
            f"{'refused' if write else 'incompatible'}: the contract changed in ways a v1 "
            "client would notice (ADR-0029 §1.2):\n" + format_errors(errors)
        )
    if BASELINE.read_text(encoding="utf-8") == current_text:
        print("OK: the contract matches its baseline")
        return 0
    if not write:
        return _fail("behind: compatible additions; record them with --write")
    BASELINE.write_text(current_text, encoding="utf-8")
    print(f"wrote: {BASELINE.name} (additive changes only)")
    return 0


def _create(text: str) -> int:
    BASELINE.parent.mkdir(parents=True, exist_ok=True)
    BASELINE.write_text(text, encoding="utf-8")
    print(f"created: {BASELINE.name}")
    return 0


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
