# ADR-0018: Shared rate limiting and the `redis` extra

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Builds on: ADR-0004. Plan: docs/plans/v0.3.md

## Context

The `RateLimiter` protocol (async `hit` and `reset`) lets hosts share login
limits across processes, but FastStudio ships only `InMemoryRateLimiter`.
The per-client budget (30 attempts per 15 minutes across all usernames) is
always a hard-coded in-memory limiter (`admin.py`), so it cannot be shared
at all. v0.2 also had the rule "no new runtime dependency".

## Decision

1. **`Admin(client_rate_limiter=…)`** replaces the hard-coded per-client
   limiter. The default stays `InMemoryRateLimiter(max_attempts=30,
   window_seconds=900)`. It is validated like `rate_limiter`.
2. **An optional extra.** `pip install "faststudio[redis]"` adds
   `redis>=5` (redis-py, MIT), in `[project.optional-dependencies]`.
   - The base install's dependencies do not change.
   - `faststudio.contrib.redis` imports `redis` lazily and raises a clear
     `ConfigurationError` that names the extra when it is missing.
   - A test asserts that no other FastStudio module imports `redis`.
3. **`RedisRateLimiter(redis, *, max_attempts, window_seconds, prefix="faststudio:rl:")`:**
   - An atomic Lua script keeps a sliding window in a sorted set: drop
     entries older than the window, count, and add the attempt only if it
     is allowed. Refused attempts are not recorded, as the protocol
     requires.
   - `retry_after` is computed from the oldest entry, at least 1.
   - **Keys are hashed.** The opaque limiter key goes through SHA-256 with
     the prefix, so usernames and addresses never reach Redis and key
     length is bounded.
   - Each key has a TTL equal to the window, and `reset` deletes the key.
   - Redis errors propagate. Login then answers `503` and fails closed;
     it is never unlimited.
4. **`RedisSessionStore`** (ADR-0017) lives in the same module.
5. **CI.**
   - A Redis 7 service and a Valkey 8 service (API-compatible; covers
     hosts that moved from Redis because of its licence change).
   - A `redis` pytest marker and `FASTSTUDIO_TEST_REDIS_URL`; the job fails
     if the Redis tests are skipped.
   - The multi-server login test
     (`tests/integration/security/test_login_limit_servers.py`) runs with
     two apps sharing one Redis.

## Alternatives considered

- **Protocol plus a docs recipe only.** Every host would re-implement the
  atomic window, a classic source of subtle bugs.
- **A database-backed limiter.** It is possible, but row locks on every
  login attempt are a poor fit; it is deferred.
- **A required dependency.** It would break the "no new runtime
  dependency" rule for hosts that never use Redis.

## Consequences

- **Public names:** `Admin(client_rate_limiter=…)`, the `redis` extra, and
  `faststudio.contrib.redis` (`RedisRateLimiter`, `RedisSessionStore`).
- docs/configuration.md "Rate limiting" and threat-model T1 are updated;
  the per-client budget can now be shared.
- **Tests:**
  - concurrent hits never exceed `max_attempts`;
  - refused attempts are not recorded;
  - hashed keys;
  - `503` when Redis is down;
  - the missing-extra error;
  - the wheel metadata lists the extra.
