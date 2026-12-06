# ADR-0017: Optional server-side session store

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes)
- Date: 2026-12-02
- Refines: ADR-0004, ADR-0013. Plan: docs/plans/v0.3.md
- Amended 2026-12-06 (M32 freeze review): the `503` uses the error code
  `service_unavailable` (additive, `schema_version` "1").

## Context

Sessions are stateless signed cookies (ADR-0004). Logout clears the
browser's cookie, but a copy stays valid until it expires. ADR-0013 added an
idle timeout and "sign out everywhere". Revoking a single session needs
state on the server, which was deferred to v0.3 (ADR-0004, ADR-0013, threat
model T1).

Today `SessionManager.load` is synchronous and runs twice per request: in
the CSRF middleware and in `current_user`. The CSRF middleware runs it on
every request, static files included.

## Decision

### The protocol

1. **`faststudio.sessions.SessionStore`** is a public protocol. Core
   generates every secret value, so stores never handle randomness:
   - `async create(token_hash, *, session_id, account_id, auth_version, created_at, expires_at, idle_timeout) -> None`
   - `async get(token_hash) -> StoredSession | None`
   - `async touch(token_hash, seen) -> None`
   - `async revoke(token_hash) -> None`
   - `async revoke_account(account_id, *, keep: str | None = None) -> None`

     `keep` is a token hash to spare. It is used when a password change
     revokes an account's other sessions.
2. **`StoredSession`** is a frozen, keyword-only dataclass:
   - `session_id`, `account_id` and `auth_version` (`str`);
   - `created_at`, `seen` and `expires_at` (`int`, epoch seconds, as in
     `SessionManager`);
   - `idle_timeout` (`int | None`, seconds).
3. **Outages.** `faststudio.sessions.StoreUnavailable` is a public
   exception. A store raises it when its backend is unreachable, and core
   maps it to `503`. Any other store exception is a bug and answers `500`.
   Core never catches a bare `Exception` here.

### Opt-in, and the cookie

4. **The store is opt-in:** `Admin(session_store=store)`. Without a store
   the 0.2 cookie is unchanged byte for byte, and a compat test pins this.
5. **With a store:**
   - **The cookie.** Core generates a 256-bit token and a separate random
     `session_id`; the `session_id` is never derived from the token. The
     cookie carries only the token, signed with its own salt,
     `faststudio.session.store`. Neither cookie format can be parsed as the
     other.
   - **What the store keeps.** It stores the token's SHA-256, so a leaked
     store or backup holds no usable cookies.
   - **On every request, core re-checks what `get` returns:**
     - absolute expiry (`expires_at`);
     - the idle timeout (`seen`);
     - `auth_version`, compared with `hmac.compare_digest` against the
       backend's current value, as `api/auth.py` does today.

     A mismatch revokes the session and answers `401`.
   - **The CSRF token** is bound to `session_id`.
   - **`touch`** runs at most once per refresh window (ADR-0013). The cookie
     never changes after login.

### Revocation

6. **Revocation triggers:**
   - **Logout:** `revoke` of the current session.
   - **Sign out everywhere:** `revoke_account`, plus the backend token
     rotation (ADR-0013).
   - **Own password change (`/auth/password`):**
     `revoke_account(account_id, keep=current)`. The current session also
     gets a new token, as at login.
   - **An admin setting another account's password:**
     `revoke_account(account_id)`.
   - **Changes outside these routes,** such as CLI `changepassword`,
     deactivation, a deleted account or a rotated `session_token`, are
     caught on the next request by the `auth_version` and `get_user`
     checks.

   A copied cookie stops working once its session is revoked, which closes
   the T1 limitation.
7. **Login always issues a new token (B8).** A token presented before login
   is never reused or upgraded, and if it belongs to a live session that
   session is revoked. This prevents session fixation, and the threat model
   says so.

### Request handling

8. **Sessions are resolved lazily and once.** The session is resolved at
   most once per request, memoized in the ASGI scope, and only where it is
   needed: unsafe API requests (CSRF) and `current_user`.
   - It is never resolved for `/assets/` or for the SPA's HTML.
   - A `StoreUnavailable` turns into `503` only on the paths where the
     session is resolved.
9. **CSRF cookie handling in store mode.** The CSRF cookie is checked and
   re-issued only on responses where the session was resolved: API
   responses after `current_user`, login, and logout.
   - On other responses, such as the SPA's HTML, the CSRF cookie is
     neither checked nor replaced. A valid session-bound token therefore
     never becomes an anonymous one, which would break the next write with
     `403 csrf_failed`.
   - Anonymous tokens are never accepted while a valid session is
     resolved, except on the login route, as today
     (`security/csrf.py`, `login=True`). Signing in again with an expired or
     revoked session cookie still works.
   - **Without a store,** the middleware keeps today's behaviour: it checks
     and re-issues on every non-asset response.
10. **Logout during an outage.**
    - **Logout's cookies are always cleared.** Logout no longer depends on
      `current_user`. A `503` from the CSRF middleware on the logout path
      also carries the session-ending cookies, so the browser's cookies are
      cleared even when the store cannot be reached.
    - **A failed revoke answers `503`.** Logout tries `revoke`, and if that
      fails it answers `503`, so the UI does not claim a revocation that did
      not happen. The failure is logged without values.
    - **Login answers `503`** during an outage.

### Implementations

11. **`InMemorySessionStore` (core).** For a single process, development and
    tests; the docs say so, and startup warns when it detects several
    workers. It is bounded (B8):
    - `max_sessions_per_account` (default 20): a new login evicts that
      account's oldest session first, so one account cannot push others
      out;
    - `max_sessions` (default 10 000): beyond that cap, the
      least-recently-used session is evicted and that admin is signed out;
    - expired entries are removed on access, and swept when the store
      grows.
12. **`faststudio.contrib.sessions`.** `SessionModels(Base)` declares one
    table on the host's `Base` (FastStudio never creates it), and
    `DatabaseSessionStore(models, session_maker)` uses it.
    - It offers `clear_expired() -> int`.
    - `faststudio clearsessions` calls `clear_expired()` on
      `Admin.session_store` if the method exists, and exits with code 2 and
      a clear message otherwise. It is a documented optional method, not
      part of the protocol.
13. **`faststudio.contrib.redis.RedisSessionStore(redis, *, prefix=…)`.**
    Session keys expire through Redis TTLs, and a per-account set supports
    `revoke_account`. It raises `StoreUnavailable` on connection errors
    (ADR-0018).

### Rollout

14. **Turning a store on signs everyone out once.** Stateless cookies are
    not accepted in store mode, because accepting them would defeat
    revocation.
15. **Turning a store off makes older stateless cookies valid again** until
    they expire. The docs say to rotate `secret_key` when doing that.

## Alternatives considered

- **Accepting stateless cookies during a migration window.** Revocation
  would not work for those sessions.
- **Storing the raw token.** A leaked database would hand out live
  sessions.
- **Letting stores generate tokens.** Every third-party store would have to
  get randomness right.
- **Encrypting the whole session in the cookie (JWE).** It is still not
  revocable without server state.

## Consequences

- **Public names:**
  - `faststudio.sessions`: `SessionStore`, `StoredSession`,
    `StoreUnavailable`, `InMemorySessionStore`;
  - `Admin(session_store=…)`;
  - `faststudio.contrib.sessions`: `SessionModels`, `DatabaseSessionStore`;
  - `faststudio.contrib.redis.RedisSessionStore`;
  - the `clearsessions` command.
- **Cost.** With a store, a request that needs the session costs one store
  lookup, and at most one write per refresh window.
- **Tests:**
  - in store mode, a copied cookie is rejected after logout. This replaces
    `test_logout_does_not_revoke_a_copied_cookie` for that mode;
  - every revocation trigger in point 6, including CLI `changepassword`
    caught through `auth_version`;
  - fixation (B8);
  - the per-account and global caps;
  - lazy resolution (no store call for `/assets/`);
  - in store mode, loading the SPA HTML with a valid session and then
    writing succeeds (the CSRF cookie is untouched on HTML);
  - `503` on `StoreUnavailable`, and logout during an outage;
  - the salt separation;
  - the cookie without a store is byte-identical to 0.2.
- **Docs.** The threat model's T1 and "Known limitations" are updated, and
  ADR-0004 gains an amendment note.
