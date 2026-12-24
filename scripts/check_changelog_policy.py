"""Check one CHANGELOG.md section against the 1.x release rules (ADR-0029 §2, §5).

A 1.x minor or patch release (any X.Y.Z with X >= 1 that is not X.0.0) may
not contain:
- a **Removed** entry;
- a **Changed** entry marked **Breaking**;
- in a patch release (Z > 0), a **Deprecated** entry.

An entry marked **Security** passes: the security exception (§1.7) and the
hardening of security defaults (§1.8). Major releases and 0.x are not
checked.

Usage: python scripts/check_changelog_policy.py 1.2.0
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(?:a|b|rc)\d+)?")
_HEADING = re.compile(r"^### (.+?)\s*$")
SECURITY = "**Security**"
BREAKING = "**Breaking**"


def _section(text: str, version: str) -> str:
    pattern = rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)"
    match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)
    if match is None:
        msg = f"version {version} not found in CHANGELOG.md"
        raise LookupError(msg)
    return match.group(1)


def _entries(section: str) -> dict[str, list[str]]:
    """Each `### Kind` heading's list entries, one string per entry."""
    found: dict[str, list[str]] = {}
    kind: str | None = None
    for line in section.splitlines():
        heading = _HEADING.match(line)
        if heading is not None:
            kind = heading.group(1)
            found.setdefault(kind, [])
        elif kind is not None and line.startswith("- "):
            found[kind].append(line.strip())
        elif kind is not None and found[kind] and line.startswith("  "):
            found[kind][-1] += " " + line.strip()
    return found


def problems(text: str, version: str) -> list[str]:
    """What the `version` section breaks, one message per entry."""
    parsed = _VERSION.fullmatch(version)
    if parsed is None:
        msg = f"version {version!r} must look like X.Y.Z (optionally aN, bN or rcN)"
        raise ValueError(msg)
    entries = _entries(_section(text, version))
    major, minor, patch = (int(part) for part in parsed.groups())
    if major == 0 or (minor == 0 and patch == 0):
        return []
    found = [
        f"{version}: a Removed entry is allowed only in a major release, "
        f"or marked {SECURITY} (ADR-0029 §1.7, §1.8): {entry}"
        for entry in entries.get("Removed", [])
        if SECURITY not in entry
    ]
    found += [
        f"{version}: a {BREAKING} Changed entry is allowed only in a major release, "
        f"or marked {SECURITY} (ADR-0029 §1.7, §1.8): {entry}"
        for entry in entries.get("Changed", [])
        if BREAKING in entry and SECURITY not in entry
    ]
    if patch > 0:
        found += [
            f"{version}: deprecations land only in minor releases (ADR-0029 §2): {entry}"
            for entry in entries.get("Deprecated", [])
        ]
    return found


def main(argv: list[str], changelog: Path = CHANGELOG) -> int:
    """CLI entry point: exit 0 when the section follows the rules."""
    if len(argv) != 1:
        print(__doc__)
        return 2
    try:
        found = problems(changelog.read_text(encoding="utf-8"), argv[0])
    except (LookupError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    for problem in found:
        print(f"ERROR: {problem}", file=sys.stderr)
    if found:
        return 1
    print(f"OK: the {argv[0]} section follows the 1.x release rules")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
