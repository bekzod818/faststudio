"""Check that a release tag names the package version and that it is releasable.

Usage: python scripts/check_release_tag.py v0.6.0
       python scripts/check_release_tag.py --current

Used by .github/workflows/release.yml before anything is built or published.
The tag must be ``v`` + ``__version__``, and the version must be a final
release (``X.Y.Z``) or an ``a``/``b``/``rc`` pre-release (``X.Y.ZrcN``): a
development, post or local version (such as main's ``0.7.0.dev0``) is
refused even when the tag matches it. ``--current`` checks ``__version__``
alone, for a manual TestPyPI run, which has no tag. Prints the version on
success.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

INIT = Path(__file__).resolve().parents[1] / "src" / "faststudio" / "__init__.py"

_VERSION_LINE = re.compile(r'^__version__ = "([^"\n]*)"$', re.MULTILINE)
_RELEASABLE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?")


def check(init_text: str, tag: str) -> str:
    """Return the version, or raise ``ValueError`` saying why the tag is refused."""
    match = _VERSION_LINE.search(init_text)
    if match is None:
        msg = "__version__ not found"
        raise ValueError(msg)
    version = match.group(1)
    if tag != f"v{version}":
        msg = f"tag {tag} != v{version}"
        raise ValueError(msg)
    if _RELEASABLE.fullmatch(version) is None:
        msg = f"v{version} is not a releasable version (X.Y.Z or X.Y.Z{{a,b,rc}}N)"
        raise ValueError(msg)
    return version


def main(argv: list[str]) -> int:
    """CLI entry point."""
    if len(argv) != 1:
        print(__doc__)
        return 2
    text = INIT.read_text(encoding="utf-8")
    try:
        if argv[0] == "--current":
            match = _VERSION_LINE.search(text)
            tag = f"v{match.group(1)}" if match is not None else ""
        else:
            tag = argv[0]
        version = check(text, tag)
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
