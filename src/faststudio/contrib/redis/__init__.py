"""Shared rate limiting and sessions in Redis or Valkey (ADR-0017, ADR-0018).

Needs the extra: ``pip install "faststudio[redis]"``. Pass an
``redis.asyncio.Redis`` client::

    import hmac, hashlib
    from redis.asyncio import Redis
    from faststudio.contrib.redis import RedisRateLimiter, RedisSessionStore

    redis = Redis.from_url("redis://localhost:6379/0")
    key_secret = hmac.new(SECRET_KEY.encode(), b"faststudio.rate-limit", hashlib.sha256).digest()
    admin = Admin(
        app, engine=engine, auth_backend=backend,
        rate_limiter=RedisRateLimiter(redis, max_attempts=5, window_seconds=900,
                                      key_secret=key_secret),
        client_rate_limiter=RedisRateLimiter(redis, max_attempts=30, window_seconds=900,
                                             key_secret=key_secret, prefix="faststudio:rlc:"),
        session_store=RedisSessionStore(redis),
    )
"""

from faststudio.contrib.redis._limiter import RedisRateLimiter
from faststudio.contrib.redis._sessions import RedisSessionStore

__all__ = ["RedisRateLimiter", "RedisSessionStore"]
