"""`RedisSessionStore`: server-side sessions in Redis or Valkey (ADR-0017 §13)."""

from __future__ import annotations

from typing import Any

from faststudio.contrib.redis._client import redis_exceptions, text
from faststudio.exceptions import ConfigurationError
from faststudio.sessions import StoredSession, StoreUnavailable

__all__ = ["RedisSessionStore"]

#: Raise `seen` only (never backwards), only on a session that still exists.
_TOUCH = """
local seen = redis.call('HGET', KEYS[1], 'seen')
if seen and tonumber(seen) < tonumber(ARGV[1]) then
  redis.call('HSET', KEYS[1], 'seen', ARGV[1])
end
return 0
"""


class RedisSessionStore:
    """Keep admin sessions in Redis or Valkey; shared by every worker and server.

    Each session is a hash under ``<prefix>s:<token hash>`` that Redis expires
    at the session's absolute expiry; a set per account lists its sessions
    for "sign out everywhere". Connection failures raise `StoreUnavailable`.

    Args:
        redis: A ``redis.asyncio.Redis`` client.
        prefix: Prefix of the Redis keys.

    """

    def __init__(self, redis: Any, *, prefix: str = "faststudio:session:") -> None:  # noqa: ANN401
        """Use `redis` (a ``redis.asyncio.Redis``)."""
        self._unavailable = redis_exceptions()  # ConfigurationError without the extra
        prefix_value: object = prefix
        if not isinstance(prefix_value, str):
            msg = "RedisSessionStore: prefix must be a string."
            raise ConfigurationError(msg)
        self._redis = redis
        self._prefix = prefix
        self._touch = redis.register_script(_TOUCH)

    def _session(self, token_hash: str) -> str:
        return f"{self._prefix}s:{token_hash}"

    def _account(self, account_id: str) -> str:
        return f"{self._prefix}a:{account_id}"

    async def create(
        self,
        token_hash: str,
        *,
        session_id: str,
        account_id: str,
        auth_version: str,
        created_at: int,
        expires_at: int,
        idle_timeout: int | None,
    ) -> None:
        """Store the session with an absolute expiry."""
        key, account = self._session(token_hash), self._account(account_id)
        try:
            async with self._redis.pipeline(transaction=False) as pipe:
                pipe.hset(
                    key,
                    mapping={
                        "session_id": session_id,
                        "account_id": account_id,
                        "auth_version": auth_version,
                        "created_at": created_at,
                        "seen": created_at,
                        "expires_at": expires_at,
                        "idle_timeout": "" if idle_timeout is None else idle_timeout,
                    },
                )
                pipe.expireat(key, expires_at)
                pipe.sadd(account, token_hash)
                pipe.expireat(account, expires_at, nx=True)
                pipe.expireat(account, expires_at, gt=True)
                await pipe.execute()
        except self._unavailable as exc:
            raise StoreUnavailable(type(exc).__name__) from None

    async def get(self, token_hash: str) -> StoredSession | None:
        """Return the session, or None."""
        try:
            raw = await self._redis.hgetall(self._session(token_hash))
        except self._unavailable as exc:
            raise StoreUnavailable(type(exc).__name__) from None
        if not raw:
            return None
        values = {text(k): text(v) for k, v in raw.items()}
        idle = values.get("idle_timeout", "")
        return StoredSession(
            session_id=values["session_id"],
            account_id=values["account_id"],
            auth_version=values["auth_version"],
            created_at=int(values["created_at"]),
            seen=int(values["seen"]),
            expires_at=int(values["expires_at"]),
            idle_timeout=int(idle) if idle else None,
        )

    async def touch(self, token_hash: str, seen: int) -> None:
        """Record activity (never moves `seen` backwards)."""
        try:
            await self._touch(keys=[self._session(token_hash)], args=[seen])
        except self._unavailable as exc:
            raise StoreUnavailable(type(exc).__name__) from None

    async def revoke(self, token_hash: str) -> None:
        """Delete the session."""
        key = self._session(token_hash)
        try:
            account = await self._redis.hget(key, "account_id")
            await self._redis.delete(key)
            if account is not None:
                await self._redis.srem(self._account(text(account)), token_hash)
        except self._unavailable as exc:
            raise StoreUnavailable(type(exc).__name__) from None

    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        """Delete every session of the account, except `keep`."""
        account = self._account(account_id)
        try:
            hashes = [text(h) for h in await self._redis.smembers(account)]
            ended = [h for h in hashes if h != keep]
            if ended:
                await self._redis.delete(*(self._session(h) for h in ended))
                await self._redis.srem(account, *ended)
        except self._unavailable as exc:
            raise StoreUnavailable(type(exc).__name__) from None
