"""The `redis` extra: lazy import, a clear error without it, no other module imports it."""

from __future__ import annotations

import ast
import importlib
from pathlib import Path
from typing import Any

import pytest

import faststudio
from faststudio import ConfigurationError
from faststudio.contrib.redis import RedisRateLimiter, RedisSessionStore

PACKAGE = Path(faststudio.__file__).resolve().parent
REDIS_CONTRIB = PACKAGE / "contrib" / "redis"


@pytest.mark.parametrize(
    "path",
    [p for p in sorted(PACKAGE.rglob("*.py")) if REDIS_CONTRIB not in p.parents],
    ids=lambda p: str(p.relative_to(PACKAGE)),
)
def test_only_contrib_redis_imports_redis(path: Path) -> None:
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        names = (
            [a.name for a in node.names]
            if isinstance(node, ast.Import)
            else [node.module or ""]
            if isinstance(node, ast.ImportFrom)
            else []
        )
        assert not [n for n in names if n == "redis" or n.startswith("redis.")], path


def test_contrib_redis_imports_redis_only_when_used() -> None:
    source = "\n".join(p.read_text() for p in REDIS_CONTRIB.glob("*.py"))
    tree = ast.parse(source)
    top_level = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]
    assert not [
        n
        for n in top_level
        if isinstance(n, ast.ImportFrom) and (n.module or "").startswith("redis")
    ]


def test_a_missing_extra_names_it(monkeypatch: pytest.MonkeyPatch) -> None:
    real = importlib.import_module

    def without_redis(name: str, package: str | None = None) -> Any:
        if name == "redis" or name.startswith("redis."):
            raise ImportError(name)
        return real(name, package)

    monkeypatch.setattr(importlib, "import_module", without_redis)
    client: Any = object()
    with pytest.raises(ConfigurationError, match=r'pip install "faststudio\[redis\]"'):
        RedisRateLimiter(client, max_attempts=1, window_seconds=1, key_secret=b"k" * 32)
    with pytest.raises(ConfigurationError, match="faststudio"):
        RedisSessionStore(client)
