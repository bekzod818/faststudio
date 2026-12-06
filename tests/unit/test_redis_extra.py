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


class _Failing:
    """An async client in a failover state: every call raises `error`."""

    def __init__(self, error: BaseException) -> None:
        self.error = error

    def register_script(self, script: str) -> Any:
        del script

        async def run(**kwargs: Any) -> Any:
            raise self.error

        return run

    async def execute_command(self, *args: Any) -> Any:
        raise self.error

    async def delete(self, *keys: str) -> int:
        raise self.error

    async def hgetall(self, key: str) -> dict[bytes, bytes]:
        raise self.error


@pytest.mark.parametrize(
    "name", ["ReadOnlyError", "ClusterDownError", "MasterDownError", "TryAgainError"]
)
async def test_failover_states_are_unavailable(name: str) -> None:
    # Needs the extra; the Redis CI jobs install it (and fail on any skip).
    exceptions = pytest.importorskip("redis.exceptions")

    from faststudio import RateLimiterUnavailable  # noqa: PLC0415
    from faststudio.sessions import StoreUnavailable  # noqa: PLC0415

    client = _Failing(getattr(exceptions, name)("failover"))
    limiter = RedisRateLimiter(client, max_attempts=1, window_seconds=1, key_secret=b"k" * 32)
    with pytest.raises(RateLimiterUnavailable):
        await limiter.hit("k")
    with pytest.raises(StoreUnavailable):
        await RedisSessionStore(client).get("x")


async def test_other_errors_stay_errors() -> None:
    exceptions = pytest.importorskip("redis.exceptions")

    client = _Failing(exceptions.ResponseError("WRONGTYPE"))
    limiter = RedisRateLimiter(client, max_attempts=1, window_seconds=1, key_secret=b"k" * 32)
    with pytest.raises(exceptions.ResponseError):
        await limiter.hit("k")


def test_wrapped_async_clients_are_accepted() -> None:
    """Instrumentation may wrap execute_command; an asyncio client still passes."""
    asyncio_redis = pytest.importorskip("redis.asyncio")
    client = asyncio_redis.Redis.from_url("redis://127.0.0.1:1/0")

    def wrapped(*args: Any) -> Any:
        return None

    client.execute_command = wrapped
    assert isinstance(RedisSessionStore(client), RedisSessionStore)


def test_redis_cluster_clients_are_refused_by_the_session_store() -> None:
    asyncio_redis = pytest.importorskip("redis.asyncio")
    cluster_class = getattr(asyncio_redis, "RedisCluster", None)
    if cluster_class is None:  # pragma: no cover - every supported redis-py has it
        pytest.skip("no RedisCluster")
    cluster: Any = cluster_class.__new__(cluster_class)  # never connects
    with pytest.raises(ConfigurationError, match="Redis Cluster is not supported"):
        RedisSessionStore(cluster)
