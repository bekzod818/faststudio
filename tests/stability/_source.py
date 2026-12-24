"""Helpers shared by the stability collectors: paths, source walking, `Set-Cookie` parsing.

``SRC`` is the package that is imported (``faststudio.__file__``), so the
source scans read the same code the collectors import, whichever checkout
or environment runs them.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import faststudio

#: The repository root (docs, frontend, scripts).
REPO = Path(__file__).resolve().parents[2]
#: The imported ``faststudio`` package directory.
SRC = Path(faststudio.__file__).resolve().parent


def module_name(path: Path) -> str:
    """The dotted module name of a file under `SRC` (``faststudio.api`` for its ``__init__``)."""
    return ".".join(path.relative_to(SRC.parent).with_suffix("").parts).removesuffix(".__init__")


def source_files() -> dict[str, str]:
    """Every module of the package, by path relative to ``faststudio/``, in path order."""
    return {
        path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(SRC.rglob("*.py"))
    }


def modules() -> Iterator[tuple[str, ast.Module]]:
    """Every module of the package as ``(dotted name, parsed tree)``, in path order."""
    for path in sorted(SRC.rglob("*.py")):
        yield module_name(path), ast.parse(path.read_text(encoding="utf-8"))


def called_name(call: ast.Call) -> str | None:
    """The name a call is made through: ``f`` for ``f()`` and ``x.f()``; None otherwise."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


@dataclass(frozen=True)
class SetCookie:
    """One ``Set-Cookie`` header: name, value and attributes (lower-case keys)."""

    name: str
    value: str
    #: ``key -> value``; a flag without a value (``HttpOnly``) maps to True.
    attributes: dict[str, str | bool] = field(default_factory=dict)

    @property
    def cleared(self) -> bool:
        return self.value in {"", '""'}


def parse_set_cookie(header: str) -> SetCookie:
    """Split a ``Set-Cookie`` header into its name, value and attributes."""
    first, *attributes = (part.strip() for part in header.split(";"))
    name, _, value = first.partition("=")
    parsed: dict[str, str | bool] = {}
    for attribute in attributes:
        key, sep, setting = attribute.partition("=")
        parsed[key.lower()] = setting if sep else True
    return SetCookie(name, value, parsed)
