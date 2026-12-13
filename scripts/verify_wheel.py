"""Assert that a built wheel contains the bundled SPA and typing marker.

Usage: python scripts/verify_wheel.py dist/faststudio-*.whl
"""

from __future__ import annotations

import sys
import zipfile
from pathlib import Path

REQUIRED = (
    "faststudio/py.typed",
    "faststudio/static/index.html",
    "faststudio/schemas/contract.schema.json",
    "faststudio/auth/data/common-passwords.txt.gz",
    "faststudio/auth/data/NOTICE",
)


def verify(wheel: Path) -> list[str]:
    """Return a list of problems found in ``wheel`` (empty when valid)."""
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        metadata = next(
            (zf.read(n).decode() for n in names if n.endswith(".dist-info/METADATA")), ""
        )
    problems = [f"missing {name}" for name in REQUIRED if name not in names]
    assets = [n for n in names if n.startswith("faststudio/static/assets/")]
    if not any(n.endswith(".js") for n in assets):
        problems.append("no JavaScript bundle under faststudio/static/assets/")
    if not any(n.endswith("/licenses/THIRD_PARTY_NOTICES") for n in names):
        problems.append("missing THIRD_PARTY_NOTICES in the wheel metadata")
    # The redis extra (ADR-0018): optional, never a base requirement.
    if "Provides-Extra: redis" not in metadata:
        problems.append("the wheel metadata does not list the redis extra")
    requires = [line for line in metadata.splitlines() if line.startswith("Requires-Dist: redis")]
    if not requires or any("extra == " not in line for line in requires):
        problems.append("redis must be required only by the redis extra")
    # The excel extra (ADR-0022 §9): openpyxl, never a base requirement.
    if "Provides-Extra: excel" not in metadata:
        problems.append("the wheel metadata does not list the excel extra")
    requires = [
        line for line in metadata.splitlines() if line.startswith("Requires-Dist: openpyxl")
    ]
    if not requires or any("extra == 'excel'" not in line for line in requires):
        problems.append("openpyxl must be required only by the excel extra")
    if any(n.endswith(".map") for n in names):
        problems.append("source maps must not ship in the wheel")
    # Only the package and its metadata: never tests, examples or E2E launchers.
    tops = {name.split("/", 1)[0] for name in names}
    stray = sorted(t for t in tops if t != "faststudio" and not t.endswith(".dist-info"))
    if stray:
        problems.append(f"unexpected top-level entries: {', '.join(stray)}")
    return problems


def main(argv: list[str]) -> int:
    """CLI entry point."""
    if len(argv) != 1:
        print(__doc__)
        return 2
    wheel = Path(argv[0])
    problems = verify(wheel)
    for problem in problems:
        print(f"ERROR: {wheel.name}: {problem}")
    if not problems:
        print(f"OK: {wheel.name} contains the FastStudio SPA")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
