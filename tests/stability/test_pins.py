"""Every committed stability table matches the code (ADR-0029 §5)."""

from __future__ import annotations

import difflib

import pytest

from tests.stability._tables import TABLE_DIR, collectors, path_for, render

HOW_TO_UPDATE = (
    "The covered surface changed (ADR-0029 §1). If the change is intended and "
    "allowed (§1, §1.7, §1.8, §2), run `uv run python -m tests.stability --write` "
    "and get the table diff reviewed."
)


@pytest.mark.parametrize("name", sorted(collectors()))
def test_table_matches_the_code(name: str) -> None:
    path = path_for(name)
    assert path.exists(), f"tables/{name}.json is missing. {HOW_TO_UPDATE}"
    committed = path.read_text(encoding="utf-8")
    current = render(collectors()[name]())
    if committed != current:
        diff = "".join(
            difflib.unified_diff(
                committed.splitlines(keepends=True),
                current.splitlines(keepends=True),
                f"tables/{name}.json (committed)",
                f"tables/{name}.json (code)",
            )
        )
        pytest.fail(f"{HOW_TO_UPDATE}\n{diff}")


def test_every_table_has_a_collector() -> None:
    names = {path.stem for path in TABLE_DIR.glob("*.json")}
    assert names <= set(collectors()), sorted(names - set(collectors()))
