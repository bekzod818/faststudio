"""Check one CHANGELOG.md section against the 1.x release rules (ADR-0029 §2, §5).

A 1.x minor or patch release (any X.Y.Z with X >= 1 that is not X.0.0) may
not contain:
- an entry under a **Removed** heading;
- an entry marked **Breaking**, under any heading;
- in a patch release (Z > 0), an entry under a **Deprecated** heading.

An entry whose leading markers include **Security** passes: the security
exception (§1.7) and the hardening of security defaults (§1.8). In a patch
release it must also cite its GHSA or CVE id, because §1.8 hardening ships
only in a minor release. Major releases and 0.x are not checked.

The parser fails closed: a heading other than the known ones (`KNOWN`) is
refused, any bullet (``-``, ``*``, ``+``) is an entry, every
other non-blank line continues the entry above it, a heading is known by its
first word in any case (``Removals`` and ``Removed:`` are Removed), a
deeper heading keeps its parent's kind, and **Breaking** counts wherever it
appears.

Usage: python scripts/check_changelog_policy.py 1.2.0
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

CHANGELOG = Path(__file__).resolve().parents[1] / "CHANGELOG.md"
_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?:(?:a|b|rc)\d+)?")
_HEADING = re.compile(r"^(#{3,})\s*[*_]*([A-Za-z]*)")
_BULLET = re.compile(r"^[-*+]\s")
_LEADING_MARKERS = re.compile(r"^[-*+]\s+((?:\*\*\w+\*\*\s*)+)")
_ADVISORY = re.compile(r"\b(?:GHSA(?:-[0-9a-z]{4}){3}|CVE-\d{4}-\d{4,})\b", re.IGNORECASE)
#: The ``###`` headings a section may use: Keep a Changelog's six plus this project's three.
KNOWN = (
    "added",
    "changed",
    "deprecated",
    "removed",
    "fixed",
    "security",
    "documentation",
    "tests",
    "ci",
)
SECURITY = "**Security**"
BREAKING = "**Breaking**"


def _section(text: str, version: str) -> str:
    pattern = rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## \[|\Z)"
    match = re.search(pattern, text, flags=re.MULTILINE | re.DOTALL)
    if match is None:
        msg = f"version {version} not found in CHANGELOG.md"
        raise LookupError(msg)
    return match.group(1)


def _kind(word: str) -> str:
    """``removed``, ``deprecated`` or the word itself, from a heading's first word."""
    word = word.casefold()
    for kind, prefix in (("removed", "remov"), ("deprecated", "deprecat")):
        if word.startswith(prefix):
            return kind
    return word


def _entries(section: str) -> tuple[list[tuple[str, str]], list[str]]:
    """Each entry as ``(heading kind, text)``, and the headings it does not know.

    Only a ``###`` heading sets the kind; a deeper one (``#### Python API``)
    keeps its parent's, and is unknown without one. Any heading ends the
    entry above it, so a later paragraph never continues it.
    """
    found: list[tuple[str, str]] = []
    unknown: list[str] = []
    kind = ""
    open_entry = False
    for line in section.splitlines():
        heading = _HEADING.match(line)
        if heading is not None:
            if len(heading.group(1)) == 3:  # noqa: PLR2004 - a `###` heading
                kind = _kind(heading.group(2))
                if kind not in KNOWN:
                    unknown.append(line.strip())
            elif not kind:
                unknown.append(line.strip())
            open_entry = False
        elif _BULLET.match(line):
            found.append((kind, line.strip()))
            open_entry = True
        elif line.strip() and open_entry:
            found[-1] = (found[-1][0], f"{found[-1][1]} {line.strip()}")
    return found, unknown


def _security_marked(entry: str) -> bool:
    markers = _LEADING_MARKERS.match(entry)
    return markers is not None and SECURITY in markers.group(1)


def problems(text: str, version: str) -> list[str]:
    """What the `version` section breaks, one message per entry."""
    parsed = _VERSION.fullmatch(version)
    if parsed is None:
        msg = f"version {version!r} must look like X.Y.Z (optionally aN, bN or rcN)"
        raise ValueError(msg)
    entries, unknown = _entries(_section(text, version))
    major, minor, patch = (int(part) for part in parsed.groups())
    if major == 0 or (minor == 0 and patch == 0):
        return []
    names = ", ".join("CI" if kind == "ci" else kind.capitalize() for kind in KNOWN)
    found = [
        f"{version}: unknown heading {heading!r}; use one of {names} (ADR-0029 §5)"
        for heading in unknown
    ]
    for kind, entry in entries:
        breaks = kind == "removed" or BREAKING in entry
        if breaks and not _security_marked(entry):
            what = "a Removed entry" if kind == "removed" else f"a {BREAKING} entry"
            found.append(
                f"{version}: {what} is allowed only in a major release, "
                f"or marked {SECURITY} (ADR-0029 §1.7, §1.8): {entry}"
            )
        elif breaks and patch > 0 and _ADVISORY.search(entry) is None:
            found.append(
                f"{version}: a {SECURITY} break in a patch release must cite its GHSA or "
                f"CVE id; tightening a default waits for a minor (ADR-0029 §1.7, §1.8): {entry}"
            )
        if kind == "deprecated" and patch > 0:
            found.append(
                f"{version}: deprecations land only in minor releases (ADR-0029 §2): {entry}"
            )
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
