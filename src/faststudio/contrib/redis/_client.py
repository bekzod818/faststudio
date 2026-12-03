"""The lazily imported `redis` package (the `redis` extra)."""

from __future__ import annotations

import importlib
from types import ModuleType

from faststudio.exceptions import ConfigurationError


def redis_exceptions() -> tuple[type[BaseException], ...]:
    """Return the errors meaning "Redis cannot be reached" (connection, timeout, socket)."""
    exceptions = _import("redis.exceptions")
    return (exceptions.ConnectionError, exceptions.TimeoutError, OSError)


def _import(name: str) -> ModuleType:
    try:
        return importlib.import_module(name)
    except ImportError:
        msg = 'faststudio.contrib.redis needs the redis package: pip install "faststudio[redis]".'
        raise ConfigurationError(msg) from None


def text(value: object) -> str:
    """Decode a Redis reply (bytes unless the client decodes responses)."""
    return value.decode() if isinstance(value, bytes) else str(value)
