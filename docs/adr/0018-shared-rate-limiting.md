# ADR-0018: Shared rate limiting and the `redis` extra

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes)
- Date: 2026-12-02
- Builds on: ADR-0004. Plan: docs/plans/v0.3.md
- Amended 2026-12-06 (maintainer, M33): the two-server Redis test lives in
  `test_redis.py` (§6). When an admin changes their own password and the
  limiter's `reset` (or storing the new session) then fails, the answer is
  `503` although the new password is saved. The account's other sessions
  still end, because the change rotated its `auth_version`.
- Amended 2026-12-06 (M32 freeze review): the `503` uses the error code
  `service_unavailable`, shared with ADR-0017.

## Context

The `RateLimiter` protocol (async `hit` and `reset`) lets hosts share login
limits across processes, but FastStudio ships only `InMemoryRateLimiter`.

The per-client budget (30 attempts per 15 minutes across all usernames) is
always a hard-coded in-memory limiter (`admin.py`), so it cannot be shared
at all. A limiter exception currently surfaces as a `500`. v0.2 also had
the rule "no new runtime dependency".

## Decision

1. **`Admin(client_rate_limiter=…)`** replaces the hard-coded per-client
   limiter. The default stays `InMemoryRateLimiter(max_attempts=30,
   window_seconds=900)`. It is validated like `rate_limiter`.
2. **Outages.** `RateLimiterUnavailable` is a new public exception, exported
   from the top-level `faststudio` package next to `RateLimiter` (the
   `faststudio.security.rate_limit` module stays private). A limiter raises it when its backend is
   unreachable.
   - Core maps it to `503` on login and on both password routes. These
     routes never run unlimited.
   - If `reset` fails after a successful authentication, the answer is also
     `503`, and no session is issued.
   - Other limiter exceptions stay `500`.
3. **An optional extra.** `pip install "faststudio[redis]"` adds `redis>=5`
   (redis-py, MIT) in `[project.optional-dependencies]`.
   - The base install's dependencies do not change.
   - `faststudio.contrib.redis` imports `redis` lazily. When it is missing,
     it raises a `ConfigurationError` that names the extra.
   - A test asserts that no other FastStudio module imports `redis`.
4. **`RedisRateLimiter(redis, *, max_attempts, window_seconds, key_secret, prefix="faststudio:rl:")`.**
   - **The window.** An atomic Lua script keeps a sliding window in a
     sorted set:
     - it takes the time from `redis.call('TIME')`, so app servers with
       skewed clocks agree;
     - it drops entries older than the window, then counts;
     - it adds the attempt only if it is allowed, as a unique member: the
       timestamp plus an `INCR` counter, so equal timestamps never collapse
       into one entry. Refused attempts are not recorded, as the protocol
       requires.
   - **`retry_after`** is computed from the oldest entry, and is at least 1.
   - **Keys.** Each limiter key is HMAC-SHA256 hashed with `key_secret`.
     A `key_secret` shorter than 32 bytes is a `ConfigurationError`. The
     docs derive it as `HMAC-SHA256(secret_key, "faststudio.rate-limit")`,
     a purpose-bound key, never the raw `secret_key`. A plain
     hash would not hide anything: client addresses and usernames are
     low-entropy and can be recovered by dictionary. The hash also bounds
     key length.
   - **Expiry.** Each key has a TTL equal to the window, and `reset`
     deletes the key.
   - **Errors.** Connection errors raise `RateLimiterUnavailable`.
5. **`RedisSessionStore`** (ADR-0017) lives in the same module.
6. **CI.**
   - Services: Redis 7 and Valkey 8. Valkey is API-compatible, and covers
     hosts that moved away from Redis after its licence change.
   - A `redis` pytest marker and `FASTSTUDIO_TEST_REDIS_URL`; the job fails
     if the Redis tests are skipped.
   - A multi-server login test runs two apps sharing one Redis. It lives in
     `tests/integration/security/test_redis.py`, next to the other Redis
     tests (amended 2026-12-06), rather than in `test_login_limit_servers.py`.

## Alternatives considered

- **Only the protocol and a recipe in the docs.** Every host would
  re-implement the atomic window, a classic source of subtle bugs.
- **A database-backed limiter.** Row locks on every login attempt are a
  poor fit; deferred.
- **A required dependency.** It would break "no new runtime dependency" for
  hosts that never use Redis.

## Consequences

- **Public names:**
  - `Admin(client_rate_limiter=…)`;
  - `faststudio.RateLimiterUnavailable`;
  - the `redis` extra;
  - `faststudio.contrib.redis`: `RedisRateLimiter`, `RedisSessionStore`.
- **Docs.** docs/configuration.md ("Rate limiting") and threat model T1 are
  updated: the per-client budget can now be shared, and limiter keys are
  HMAC-hashed.
- **Tests:**
  - concurrent hits never exceed `max_attempts`, including with frozen,
    identical timestamps;
  - refused attempts are not recorded;
  - keys are HMAC-hashed, and a short `key_secret` is refused;
  - `503` when Redis is down, including on `reset` after a successful
    login;
  - the missing-extra error;
  - the wheel metadata lists the extra.
