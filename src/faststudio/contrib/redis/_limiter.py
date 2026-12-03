"""`RedisRateLimiter`: an atomic sliding window shared by every server (ADR-0018 §4)."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from faststudio import RateLimitDecision, RateLimiterUnavailable
from faststudio.contrib.redis._client import redis_exceptions, require_async_client
from faststudio.exceptions import ConfigurationError

__all__ = ["RedisRateLimiter"]

MIN_KEY_SECRET_BYTES = 32

#: KEYS: the window (a sorted set) and its member counter.
#: ARGV: max attempts, window in microseconds.
#: Returns {allowed (1/0), retry_after seconds}.
_WINDOW = """
local window, counter = KEYS[1], KEYS[2]
local limit = tonumber(ARGV[1])
local span = tonumber(ARGV[2])
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000000 + tonumber(t[2])
redis.call('ZREMRANGEBYSCORE', window, '-inf', now - span)
if redis.call('ZCARD', window) < limit then
  local n = redis.call('INCR', counter)
  -- The member is the exact time plus a counter: attempts in the same
  -- microsecond stay distinct (tostring(now) would round it).
  redis.call('ZADD', window, now, t[1] .. '.' .. t[2] .. ':' .. tostring(n))
  local ttl = math.ceil(span / 1000)
  redis.call('PEXPIRE', window, ttl)
  redis.call('PEXPIRE', counter, ttl)
  return {1, 0}
end
local oldest = redis.call('ZRANGE', window, 0, 0, 'WITHSCORES')
local wait = tonumber(oldest[2]) + span - now
return {0, math.max(1, math.ceil(wait / 1000000))}
"""


class RedisRateLimiter:
    """Login rate limiting shared through Redis or Valkey.

    A Lua script keeps each key's attempts in a sorted set, timed by the
    server's clock (``TIME``), so servers with skewed clocks agree. Refused
    attempts are not recorded. Keys are HMAC-SHA256 hashed with `key_secret`:
    client addresses and usernames never reach Redis, and key length is
    bounded. Derive `key_secret` for this purpose only, e.g.
    ``hmac.new(secret_key, b"faststudio.rate-limit", sha256).digest()``.

    Args:
        redis: A ``redis.asyncio.Redis`` (or cluster) client.
        max_attempts: Attempts allowed per key within the window.
        window_seconds: The sliding window.
        key_secret: At least 32 bytes.
        prefix: Prefix of the Redis keys.

    """

    def __init__(
        self,
        redis: Any,  # noqa: ANN401 - redis.asyncio.Redis, an optional dependency
        *,
        max_attempts: int,
        window_seconds: int,
        key_secret: bytes | str,
        prefix: str = "faststudio:rl:",
    ) -> None:
        """Validate the settings and register the script."""
        self._unavailable = redis_exceptions()  # ConfigurationError without the extra
        require_async_client(redis, "RedisRateLimiter")
        for name, value in (("max_attempts", max_attempts), ("window_seconds", window_seconds)):
            raw: object = value  # untyped callers
            if not isinstance(raw, int) or isinstance(raw, bool) or raw < 1:
                msg = f"RedisRateLimiter: {name} must be a positive int."
                raise ConfigurationError(msg)
        secret: object = key_secret
        if isinstance(secret, str):
            secret = secret.encode()
        if not isinstance(secret, bytes) or len(secret) < MIN_KEY_SECRET_BYTES:
            msg = (
                f"RedisRateLimiter: key_secret must be at least {MIN_KEY_SECRET_BYTES} bytes "
                "(derive it from your secret key for this purpose only)."
            )
            raise ConfigurationError(msg)
        prefix_value: object = prefix
        if not isinstance(prefix_value, str):
            msg = "RedisRateLimiter: prefix must be a string."
            raise ConfigurationError(msg)
        self._redis = redis
        self._max = max_attempts
        self._span = window_seconds * 1_000_000
        self._secret = secret
        self._prefix = prefix
        self._script = redis.register_script(_WINDOW)

    def _keys(self, key: str) -> list[str]:
        digest = hmac.new(self._secret, key.encode(), hashlib.sha256).hexdigest()
        # The hash tag keeps both keys in one cluster slot.
        window = f"{self._prefix}{{{digest}}}"
        return [window, f"{window}:n"]

    async def hit(self, key: str) -> RateLimitDecision:
        """Record an allowed attempt for `key`, or refuse it with `retry_after`."""
        try:
            allowed, retry_after = await self._script(
                keys=self._keys(key), args=[self._max, self._span]
            )
        except self._unavailable as exc:
            raise RateLimiterUnavailable(type(exc).__name__) from None
        if int(allowed) == 1:
            return RateLimitDecision(allowed=True)
        return RateLimitDecision(allowed=False, retry_after=max(1, int(retry_after)))

    async def reset(self, key: str) -> None:
        """Forget `key`'s attempts."""
        try:
            await self._redis.delete(*self._keys(key))
        except self._unavailable as exc:
            raise RateLimiterUnavailable(type(exc).__name__) from None
