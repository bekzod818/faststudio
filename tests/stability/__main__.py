"""Check or rewrite the committed stability tables.

    uv run python -m tests.stability           # exit 1 if any table is stale
    uv run python -m tests.stability --write   # rewrite them (review the diff!)
    uv run python -m tests.stability --write NAME...   # rewrite only these tables

A changed table is a change to the covered surface (ADR-0029 §1): in a 1.x
release only additions are allowed, outside the §1.7 and §1.8 exceptions.
"""

from __future__ import annotations

import logging
import sys

from tests.stability._tables import TABLE_DIR, collectors, path_for, render


def main(argv: list[str]) -> int:
    write = argv[:1] == ["--write"]
    only = set(argv[1:]) if write else set()
    if (argv and not write) or not only <= set(collectors()):
        print(__doc__, file=sys.stderr)
        return 2
    # The collectors drive real requests; FastStudio's own log records (a
    # rate-limit notice, for example) are noise here.
    logging.disable(logging.CRITICAL)
    expected = {path_for(name) for name in collectors()}
    stale = [] if only else [p for p in TABLE_DIR.glob("*.json") if p not in expected]
    changed: list[str] = []
    for name, collect in sorted(collectors().items()):
        if only and name not in only:
            continue
        path = path_for(name)
        text = render(collect())
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            changed.append(name)
            if write:
                path.write_text(text, encoding="utf-8")
    if write:
        for path in stale:
            path.unlink()
    for name in changed:
        print(f"{'wrote' if write else 'stale'}: tables/{name}.json")
    for path in stale:
        print(f"{'removed' if write else 'unknown'}: tables/{path.name}")
    return 0 if write or not (changed or stale) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
