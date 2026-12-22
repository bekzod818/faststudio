"""Core never imports contrib, and contrib uses only the public API (architecture.md)."""

from __future__ import annotations

import ast
import importlib
import subprocess
import sys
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


# --------------------------------------------------------------------------- sqlmodel (M61)

#: Calls that import a module named by a string.
_DYNAMIC_IMPORTS = {"import_module", "__import__", "find_spec", "import_string"}


def _imports_sqlmodel(path: Path) -> list[str]:
    """Statements in `path` that import `sqlmodel`: static, inside functions, or by name."""
    found: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")
            if name in _DYNAMIC_IMPORTS:
                modules = [
                    arg.value
                    for arg in node.args
                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                ]
        found.extend(m for m in modules if m == "sqlmodel" or m.startswith("sqlmodel."))
    return found


@pytest.mark.parametrize(
    "path", sorted(PACKAGE.rglob("*.py")), ids=lambda p: str(p.relative_to(PACKAGE))
)
def test_core_never_imports_sqlmodel(path: Path) -> None:
    assert _imports_sqlmodel(path) == []


@pytest.mark.parametrize(
    "source",
    [
        "import sqlmodel\n",
        "from sqlmodel.ext.asyncio.session import AsyncSession\n",
        "def f():\n    import sqlmodel.orm.session\n",
        "import importlib\nimportlib.import_module('sqlmodel')\n",
        "__import__('sqlmodel.main')\n",
    ],
)
def test_the_sqlmodel_check_catches_every_kind_of_import(tmp_path: Path, source: str) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(source, encoding="utf-8")
    assert _imports_sqlmodel(sample)


def test_the_sqlmodel_check_allows_names_in_strings(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text("MODULE = 'sqlmodel.orm.session'\n", encoding="utf-8")
    assert _imports_sqlmodel(sample) == []


_LOAD_EVERYTHING = """
import pkgutil, sys, importlib, secrets
import faststudio
for info in pkgutil.walk_packages(faststudio.__path__, "faststudio."):
    importlib.import_module(info.name)
from fastapi import FastAPI
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker
from faststudio import Admin, ModelAdmin

class Base(DeclarativeBase):
    pass

class Item(Base):
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str]

class Backend:
    async def authenticate(self, request, username, password):
        return None
    async def get_user(self, request, user_id):
        return None

class ItemAdmin(ModelAdmin, model=Item):
    search_fields = ("name",)

aio = create_async_engine("sqlite+aiosqlite://")
sync = create_engine(
    "sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
)
for options in (
    {"engine": aio},
    {"session_maker": async_sessionmaker(aio)},
    {"engine": sync},
    {"session_maker": sessionmaker(sync)},
):
    key = secrets.token_urlsafe(48)
    admin = Admin(FastAPI(), auth_backend=Backend(), secret_key=key, **options)
    admin.register(ItemAdmin)
loaded = sorted(m for m in sys.modules if m == "sqlmodel" or m.startswith("sqlmodel."))
print(",".join(loaded) or "none")
"""


def test_loading_faststudio_never_loads_sqlmodel() -> None:
    """Every module imported and an Admin built on each engine kind: no `sqlmodel` loaded."""
    result = subprocess.run(
        [sys.executable, "-c", _LOAD_EVERYTHING],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip().splitlines()[-1] == "none"
