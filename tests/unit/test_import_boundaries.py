"""Core never imports contrib, and contrib uses only the public API (architecture.md)."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path

import pytest

import faststudio
from tests.unit.test_package import FROZEN_MODULES

PACKAGE = Path(faststudio.__file__).resolve().parent
CONTRIB = PACKAGE / "contrib"


def _imports(path: Path) -> list[tuple[str, list[str]]]:
    """(module, names) for every absolute import in `path` (names empty for `import x`)."""
    found: list[tuple[str, list[str]]] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.extend((alias.name, []) for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            found.append((node.module, [alias.name for alias in node.names]))
    return found


def _is_public(module: str, name: str) -> bool:
    if module == "faststudio":
        return name in faststudio.__all__
    if name in FROZEN_MODULES.get(module, []):
        return True
    # A name defined in a private module but re-exported at the top level.
    value = getattr(importlib.import_module(module), name, None)
    return name in faststudio.__all__ and getattr(faststudio, name) is value


@pytest.mark.parametrize(
    "path",
    [p for p in sorted(PACKAGE.rglob("*.py")) if CONTRIB not in p.parents],
    ids=lambda p: str(p.relative_to(PACKAGE)),
)
def test_core_never_imports_contrib(path: Path) -> None:
    modules = [module for module, _ in _imports(path)]
    assert not [m for m in modules if m.startswith("faststudio.contrib")]


@pytest.mark.parametrize(
    "path", sorted(CONTRIB.rglob("*.py")), ids=lambda p: str(p.relative_to(PACKAGE))
)
def test_contrib_uses_only_the_public_api(path: Path) -> None:
    private = [
        f"{module}.{name}"
        for module, names in _imports(path)
        if module.startswith("faststudio") and not module.startswith("faststudio.contrib")
        for name in names or ["*"]
        if not _is_public(module, name)
    ]
    assert private == []


def test_the_check_catches_a_private_import(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text("from faststudio.auth.session import SessionManager\n", encoding="utf-8")
    module, names = _imports(sample)[0]
    assert not _is_public(module, names[0])
