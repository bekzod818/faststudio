# ADR-0017: Optional server-side session store

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Refines: ADR-0004, ADR-0013. Plan: docs/plans/v0.3.md

## Context

Sessions are stateless signed cookies (ADR-0004). Logout clears the
browser's cookie, but a copy stays valid until it expires. ADR-0013 added
an idle timeout and "sign out everywhere", but per-session revocation needs
server-side state; that is deferred to v0.3 (ADR-0004, ADR-0013, threat
model T1).

Today `SessionManager.load` is synchronous and runs twice per request:
once in the CSRF middleware and once in `current_user`.

## Decision

1. **A public protocol.** `faststudio.sessions.SessionStore`:
   - `async create(account_id, *, expires_at, idle_timeout) -> str` returns
     a new random token of 32 bytes (256 bits) and stores its SHA-256
     digest;
   - `async get(token_hash) -> StoredSession | None`;
   - `async touch(token_hash, seen)`;
   - `async revoke(token_hash)`;
   - `async revoke_account(account_id)`.

   `StoredSession` is a frozen dataclass: `session_id`, `account_id`,
   `created_at`, `seen`, `expires_at`, `idle_timeout`.
2. **Opt-in.** `Admin(session_store=store)`. Without a store the 0.2 cookie
   is unchanged byte for byte; a compat test pins it.
3. **With a store.**
   - The cookie still uses the itsdangerous signature, but carries only the
     token. The store keeps the token's SHA-256, so a leaked store or
     backup holds no usable cookies.
   - `session_id` (for the CSRF binding) comes from the store.
   - `auth_version` is still checked against the backend on every request,
     so deactivation and password changes still end sessions.
   - **Absolute expiry** is `expires_at`. **The idle timeout** uses `seen`
     in the store; `touch` runs at most once per refresh window
     (ADR-0013). The cookie never changes after login.
4. **Revocation.**
   - Logout revokes the session on the server.
   - "Sign out everywhere" calls `revoke_account` and keeps rotating the
     backend token.
   - A password change revokes the account's other sessions.
   - A copied cookie stops working once the session is revoked, which
     closes the T1 limitation.
5. **Login always issues a new token (B8).**
   - A token presented before login is never reused or upgraded; if it
     belongs to a live session, that session is revoked. This prevents
     session fixation.
   - It is stated in the threat model and tested.
6. **Loaded once per request.** A single ASGI layer resolves the session
   asynchronously, before the CSRF check, and caches it in the scope. The
   CSRF check and `current_user` read the cached result, so there is one
   store lookup per request. This refactor also applies without a store,
   where it is behaviour-preserving.
7. **Store unavailable.** Authenticated requests answer `503` and fail
   closed. Login is refused with `503`, and logout still clears the
   browser's cookies.
8. **Implementations.**
   - **`InMemorySessionStore` (core).** For one process, development and
     tests; documented as such. **It is bounded (B8):** `max_sessions`
     (default 10 000), with least-recently-used eviction (an evicted
     session is signed out). Expired entries are removed on access and
     swept when it grows.
   - **`faststudio.contrib.sessions`.** `SessionModels(Base)` declares one
     table on the host's `Base` (FastStudio never creates it), and
     `DatabaseSessionStore` stores sessions there. `faststudio
     clearsessions` deletes expired rows.
   - **`faststudio.contrib.redis.RedisSessionStore`.** Keys use TTLs and a
     per-account set for `revoke_account` (ADR-0018 extra).
9. **Rollout.** Turning a store on signs everyone out once, because
   stateless cookies are not accepted in store mode (accepting them would
   defeat revocation). This is documented in docs/upgrading.md.

## Alternatives considered

- **Accepting stateless cookies during a migration window.** Revocation
  would not work for those sessions, and the window would need its own
  configuration.
- **Storing the raw token.** A leaked database would hand out live
  sessions.
- **Encrypting the whole session in the cookie (JWE).** Still not
  revocable without server state.

## Consequences

- **Public names:**
  - `faststudio.sessions` (`SessionStore`, `StoredSession`,
    `InMemorySessionStore`);
  - `Admin(session_store=…)`;
  - `faststudio.contrib.sessions` (`SessionModels`,
    `DatabaseSessionStore`);
  - `faststudio.contrib.redis.RedisSessionStore`;
  - the `clearsessions` command.
- With a store, each request costs one store lookup and, at most once per
  refresh window, one write.
- **Tests:**
  - in store mode, a test that a copied cookie is rejected after logout
    replaces `test_logout_does_not_revoke_a_copied_cookie`;
  - login revokes a pre-login token (fixation);
  - the in-memory cap and eviction;
  - `503` when the store raises;
  - the cookie without a store stays byte-identical to 0.2;
  - one store lookup per request.
- The threat model's T1 and "Known limitations" are updated, and ADR-0004
  gains an amendment note.
