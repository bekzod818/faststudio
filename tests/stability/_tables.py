"""The collector registry and the table format shared by every pin."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from tests.stability import _http, _python_api, _wire

TABLE_DIR = Path(__file__).resolve().parent / "tables"

#: A collector returns plain JSON data (dicts, lists, str, int, float, bool,
#: None) that is identical on every supported Python and dependency version.
Collector = Callable[[], object]


def collectors() -> dict[str, Collector]:
    """Every pin, by table name; each name is a file ``tables/<name>.json``."""
    merged: dict[str, Collector] = {}
    for module in (_python_api, _http, _wire):
        for name, collect in module.TABLES.items():
            if name in merged:
                msg = f"two collectors for table {name!r}"
                raise RuntimeError(msg)
            merged[name] = collect
    return merged


def render(value: object) -> str:
    """The exact text of a table file: stable key order, one trailing newline."""
    return json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def path_for(name: str) -> Path:
    return TABLE_DIR / f"{name}.json"
