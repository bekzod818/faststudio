"""The lazily imported `redis` package (the `redis` extra)."""

from __future__ import annotations

import importlib
import inspect
from types import ModuleType

from faststudio.exceptions import ConfigurationError


def redis_exceptions() -> tuple[type[BaseException], ...]:
    """Return the errors meaning "Redis is not available now".

    Connection, timeout and socket errors, and the failover and cluster states
    (a demoted master, a cluster that is down or resharding). Other errors,
    such as a wrong key type or out of memory, are bugs or misconfiguration
    and stay errors (500).
    """
    exceptions = _import("redis.exceptions")
    return (
        exceptions.ConnectionError,
        exceptions.TimeoutError,
        exceptions.ReadOnlyError,
        exceptions.ClusterDownError,
        exceptions.MasterDownError,
        exceptions.TryAgainError,
        OSError,
    )


def is_cluster_client(client: object) -> bool:
    """Return whether `client` is an asyncio Redis Cluster client."""
    cluster = getattr(_import("redis.asyncio"), "RedisCluster", None)
    return cluster is not None and isinstance(client, cluster)


def require_async_client(client: object, owner: str) -> None:
    """Refuse a synchronous client up front (it would fail at the first login).

    Instances of the asyncio clients always pass, also when instrumentation
    wraps their methods; anything else needs a coroutine `execute_command`.
    """
    asyncio_clients = _import("redis.asyncio")
    known = (asyncio_clients.Redis, getattr(asyncio_clients, "RedisCluster", asyncio_clients.Redis))
    if isinstance(client, known):
        return
    if not inspect.iscoroutinefunction(getattr(client, "execute_command", None)):
        msg = f"{owner}: pass a redis.asyncio.Redis client, not a synchronous one."
        raise ConfigurationError(msg)


def _import(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError:
        msg = 'faststudio.contrib.redis needs the redis package: pip install "faststudio[redis]".'
        raise ConfigurationError(msg) from None


def text(value: object) -> str:
    """Decode a Redis reply (bytes unless the client decodes responses)."""
    return value.decode() if isinstance(value, bytes) else str(value)
