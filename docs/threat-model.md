# Threat model

FastStudio exposes read/write access to application data, so a compromise of
the admin is usually a compromise of the application. This document lists the
assets, attackers, threats and the controls FastStudio implements. **Every
control listed here must have a test that proves it**; the test locations are
listed per control and are checked by the `security-checklist` skill.

## Assets

- Application data reachable through registered models.
- Admin credentials (password hashes in the host's user table).
- Session cookies and CSRF tokens.
- `FASTSTUDIO_SECRET_KEY`.
- Files stored for upload fields (ADR-0023) and the storage root.

## Attackers

| Attacker | Capability |
|---|---|
| Anonymous internet user | Sends arbitrary HTTP requests to the admin. |
| Malicious website | Makes the admin's browser send cross-site requests. |
| Low-privilege app user | Has an account in the host user table but is not an admin. |
| Admin with stolen session | Holds a valid cookie (XSS elsewhere, shared device). |
| Malicious data author | Stores crafted strings in data the admin later views, or uploads crafted files (T12). |

## Trust boundaries

Browser ⇄ admin API (untrusted input); admin API ⇄ database (only parameterized
SQLAlchemy expressions); host app configuration (trusted, validated at startup).

## Threats and controls

### T1. Authentication bypass

| Control | Tests |
|---|---|
| Every route except `POST /auth/login` is on the session-protected router; a test enumerates all mounted API routes and asserts 401 without a session. | `tests/integration/security/test_auth.py::test_every_api_route_except_login_requires_a_session` |
| Session cookie signed with itsdangerous (HMAC), purpose-specific salt; tampered, truncated, forged-payload or foreign-key cookie ⇒ 401 and the cookie is cleared. | `tests/unit/auth/test_tokens.py`, `tests/integration/security/test_auth.py` |
| Absolute expiry via the signed issue time (`session_max_age`), plus a 60 s future-skew limit; expired ⇒ 401. Logout clears the browser's cookie but cannot revoke a copy of it before expiry (see Known limitations). | `tests/unit/auth/test_tokens.py`, `tests/integration/security/test_auth.py` (incl. `test_logout_does_not_revoke_a_copied_cookie`) |
| `auth_version` in cookie must match the user's current value (`ModelUserBackend`: SHA-256 of password hash + active/admin flags); password change, deactivation or losing admin rights invalidates sessions. `AuthenticatedUser.auth_version` is a required, non-empty field so custom backends cannot silently disable this. | `tests/integration/security/test_auth.py`, `tests/unit/auth/test_model_backend.py`, `tests/unit/test_authenticated_user.py` |
| `ModelUserBackend` admits only active **and** admin users; its column configuration is validated at startup. | `tests/unit/auth/test_model_backend.py` |
| Cookie flags: `HttpOnly`, `Secure`, `SameSite=Lax`, `Path` = browser-visible admin root (proxy prefix + `base_url`), `Max-Age` = `session_max_age` (on a sliding refresh: the remaining absolute lifetime). | `tests/integration/security/test_auth.py`, `tests/integration/security/test_session_idle.py` |
| Optional idle timeout (`session_idle_timeout`, ADR-0013): the cookie then carries a signed last-seen time; `now - seen > timeout` ⇒ 401, and a `seen` before the issue time or beyond the skew limit is refused. Active sessions slide at most every `min(timeout / 4, 5 min)`, keeping the session id (CSRF binding) and the issue time (absolute expiry unchanged). A refresh is never added to a 401 or to a response that sets the session cookie itself (login, logout, password changes, sign out everywhere). Responses carrying it are `Cache-Control: no-store` like every admin response. The SPA does not poll, so only real use slides a session. Off, the cookie is byte-identical to 0.1.x. Because any response may renew the cookie, the SPA cancels its query retries, aborts and awaits every request in flight, and sends nothing else until the logout, sign out everywhere or password change has settled, so a late refresh cannot bring a signed-out session back (a request from another open tab still can: use "sign out everywhere" on shared computers). **The idle timeout bounds abandoned cookies only; an attacker actively using a stolen cookie keeps it alive until the absolute `session_max_age` or "sign out everywhere".** | `tests/unit/auth/test_session_idle.py`, `tests/integration/security/test_session_idle.py`, `frontend/src/app/query.test.ts`, `frontend/src/app/App.test.tsx`, `frontend/src/api/client.test.ts` |
| "Sign out everywhere" (`POST /auth/sign-out-everywhere`, `session_revocation` capability): rotates a random per-account token that is part of `auth_version`, so every session of the account ends; needs a session and CSRF; clears this browser's cookie like logout. `contrib.auth` provides it; `ModelUserBackend` only with `session_token_field` (validated string column ≥ 43 characters, a secret field). `404` without the capability. | `tests/integration/security/test_sign_out_everywhere.py`, `tests/integration/contrib/test_contrib_auth.py` |
| **Server-side sessions (ADR-0017, opt-in `session_store`).** The cookie holds a signed random 256-bit token (own salt: neither cookie format parses as the other); the store keeps its SHA-256. Core re-checks absolute and idle expiry and `auth_version` on every request and revokes on mismatch. Logout, sign out everywhere, own and admin password changes revoke on the server, so a copied cookie stops working. Login always issues a new token and revokes the presented one (fixation, B8). The session is resolved once per request and never for assets or the SPA's HTML; the CSRF cookie is re-issued only where the session was resolved. An unreachable store answers `503` (logout still clears the cookies). Without a store the cookie is byte-identical to 0.2. Post-commit steps are best-effort (ADR-0030 §2, H1/H3): when the store fails after a password change was committed, the answer is `204` with the session cookie cleared and an anonymous CSRF cookie, and every session of the account, the presented one included, is refused at its next request because the change moved `auth_version`; a failed `revoke_account` after a committed change is logged, not reported. The `login` audit event is recorded only after the session was issued. Password changes, set password and sign out everywhere log an error when a custom backend's `auth_version` did not change (the contract this relies on). | `tests/integration/security/test_session_store.py`, `tests/unit/test_session_stores.py`, `tests/integration/cli/test_cli_audit.py`, `tests/integration/security/test_post_commit.py` |
| The shipped package contains no hook that shifts session time or bypasses checks (no environment variable, flag or route); tests inject a clock through `SessionManager(clock=...)` from outside the package. | `tests/unit/test_no_test_hooks.py` |

### T2. Credential attacks and user enumeration

| Control | Tests |
|---|---|
| argon2id hashing (`argon2-cffi` defaults); verification never raises on malformed hashes; no plaintext ever stored or logged (failed logins log only the client address). `LoginRequest` hides the password from `repr` and validation errors; passwords are capped at 1024 chars (argon2 cost) and usernames reject control/bidi characters (log injection). | `tests/unit/auth/test_passwords.py`, `tests/unit/schemas/test_contract.py` |
| Identical status, body and code for unknown user vs wrong password vs inactive/non-admin. | `tests/integration/security/test_auth.py` |
| Dummy argon2 verification for unknown or ambiguous usernames and for rows without a usable argon2 hash (NULL, legacy bcrypt, SSO-only); inactive/non-admin rows still verify the password; the dummy hash is computed at startup; the `AuthBackend` protocol documents this as a requirement for custom backends. | `tests/unit/auth/test_model_backend.py` (asserts the verifications run) |
| Login rate limit (default 5 / 15 min per client IP + username normalized to approximate MySQL's accent-insensitive collation (marks, invisible and other ignorable characters dropped, NFKC, casefold, other-script digits and stroke letters mapped, trimmed), and, once the backend's `accounts` capability matches the username to an account, also per client IP + account, so every spelling the database signs in as that account (any collation look-alike, e.g. `🅐lice` for `alice` on MySQL) shares one bucket; counted before verifying, reset on success (the typed spelling, the account's own username and the account); rejected attempts do not extend the lockout) ⇒ 429 with `Retry-After`; pluggable `RateLimiter`. The client and username checks run before any database query, so a throttled client costs no query. When only the account bucket is full, the answer is `401 invalid_credentials` after a dummy verification (same time as a wrong password, the password is not checked), so a look-alike spelling cannot reveal whether an account exists. Password changes count against the same keys. Backends without `accounts` get the per-username key only. | `tests/unit/security/test_rate_limit.py`, `tests/integration/security/test_auth.py`, `tests/integration/security/test_login_limit_servers.py` |
| Per-client budget across all usernames: at most 30 login attempts per client IP per 15 min (in-process, never reset by a success), so one address cannot spray a password over many usernames. | `tests/integration/security/test_auth.py::test_one_client_cannot_spray_many_usernames` |
| argon2 runs in worker threads (at most 4 concurrent verifications per event loop, the rest queue), so login floods cannot block the event loop the admin shares with the host app. Custom `AuthBackend`s must not hash on the event loop either. | `tests/unit/auth/test_passwords.py::test_async_verification_runs_off_the_event_loop` |
| Constant-time comparisons (`hmac.compare_digest`) for CSRF tokens, CSRF header vs cookie, and `auth_version`. | code review, `tests/unit/auth/test_tokens.py` |
| Password endpoints (opt-in for `ModelUserBackend`): changing one's own password needs the current one, verified in constant time (dummy verify for missing or unusable hashes); every attempt counts against both login limiters (429); success changes `auth_version` (signs out every other session) and re-issues the session and a CSRF token bound to it. Successful changes count against the per-client budget too (as logins do). Setting another account's password needs every permission and the model's edit hooks (checked before the lookup; object-level edit and view hooks apply, a hidden record is a 404), never targets one's own account, and signs that account out everywhere. New passwords pass the hard limits and the backend's validators (length, similarity to name and email, numeric-only, and a bundled list of 20 000 common passwords). Bodies are strict and never echoed; passwords are never logged. | `tests/integration/security/test_passwords.py`, `tests/unit/auth/test_validators.py` |
| **Shared limits (ADR-0018).** `client_rate_limiter` makes the per-client budget configurable; `faststudio.contrib.redis.RedisRateLimiter` (extra `redis`) shares both budgets across servers with an atomic Lua sliding window on the Redis clock (refused attempts not recorded; concurrent attempts never exceed the limit). Limiter keys are HMAC-SHA256 hashed with a purpose-bound secret of at least 32 bytes, so client addresses and usernames never reach Redis through the limiters. Redis must not evict keys (documented: `maxmemory-policy noeviction`): eviction would reset limits. An unreachable limiter raises `RateLimiterUnavailable`: `hit` runs first, so login and the password routes answer `503` and never run unlimited. A failed `reset` after verified credentials or a committed password change is best-effort (ADR-0030 §2, H3): it is logged without limiter keys, usernames or the exception text, and the request succeeds; the counter expires on its own. | `tests/integration/contrib/test_redis.py` (Redis 7.4, Valkey 8.1), `tests/integration/security/test_limiter_outages.py` |

Residual risks (documented, accepted):

- The in-memory limiter is per process; multi-worker deployments need a
  shared `RateLimiter`.
- Limits are per client IP + username, per client IP + matched account, and
  per client IP. An attacker with many addresses (e.g. rotating IPv6) gets
  more guesses against one account. Use a shared limiter with a per-network
  budget for internet-facing admins. A custom `AuthBackend` without the
  `accounts` capability gets the per-username key only, so look-alike
  spellings its lookup accepts beyond the normalization above get extra
  buckets.
- An admin who, after 5 failed attempts, types a look-alike of their own
  username (e.g. `🅐lice` on MySQL) sees "invalid username or password"
  rather than "too many attempts" until the window passes. So does any
  spelling whose own username bucket is not yet full.
- Anyone who knows an admin's username can keep that account locked out from
  their IP (5 attempts per window). **Behind a reverse proxy without trusted
  proxy headers (uvicorn `--proxy-headers --forwarded-allow-ips`), all clients
  share one IP**: any 30 attempts (successful or not) then lock out every
  admin for 15 minutes. Configure proxy headers.
- The per-client budget is per process, like the in-memory limiter.
- The limiter keeps at most 10 000 keys (least recently used evicted), so
  spraying that many keys can reset a lockout.
- **The bundled common-password list is small** (20 000 entries from
  Dropbox zxcvbn; plan amendment A5) and, with the default 12-character
  minimum, mostly redundant: only 97 entries are 12 characters or longer,
  and about 89 of those are not already refused for being only digits. It does not
  catch passwords leaked later or long but guessable phrases; hosts with
  stricter needs can pass a bigger list (`CommonPasswordValidator(path)`) or
  check against a breach service themselves.
- `ModelUserBackend(password_endpoints=True)` lets any admin set any other
  admin's password, because every admin of that backend holds every
  permission (documented; off by default).
- `ModelUserBackend` refuses logins when a username matches several rows (and
  warns at startup if the column is not declared unique), and does not rehash
  passwords with outdated argon2 parameters (it never writes to the host's
  user table).

### T3. Cross-site request forgery

| Control | Tests |
|---|---|
| All POST/PUT/PATCH/DELETE under `/api/` (including login, logout and unknown paths, checked before routing) require header `X-FastStudio-CSRF` equal to cookie `faststudio_csrftoken` (double submit) and an HMAC-valid token. | `tests/integration/security/test_auth.py`, `tests/integration/test_errors.py` |
| After login the token is bound to the session id (`HMAC(key, sid|nonce)`); a token from another session, or an anonymous token while signed in (cookie tossing), is rejected (login itself still accepts an anonymous token). | `tests/unit/auth/test_tokens.py`, `tests/integration/security/test_auth.py` |
| `Origin` / `Sec-Fetch-Site` must indicate same origin when present. Enforced for **every** `/api/*` request, including GET, so a permissive host CORS policy cannot expose admin reads (ADR-0008). | `tests/integration/security/test_origin.py`, `tests/integration/security/test_auth.py` |
| An unsafe request whose session cookie is present but no longer valid (expired, idle, tampered) is `401 not_authenticated` before the token check, with that cookie cleared and an anonymous token issued; nothing runs, as with a `403`. (Its token was bound to the dead session, so it could otherwise only be `403 csrf_failed`, and the UI could not offer to sign in again.) The origin check still runs first; with a valid session the token check is unchanged. | `tests/integration/security/test_session_idle.py::test_an_idle_write_is_401_not_a_csrf_failure`, `::test_a_write_without_a_valid_token_is_still_refused` |
| `SameSite=Lax` session cookie as defense in depth. | `tests/integration/security/test_auth.py` |
| A session or CSRF cookie that appears more than once in a request (planted by a sibling subdomain with `Domain=`) is treated as absent by both the server and the SPA, so a planted value never decides the session or the token (fails closed). | `tests/integration/security/test_auth.py::test_repeated_session_cookie_is_rejected`, `::test_repeated_csrf_cookie_is_rejected`, `frontend/src/lib/cookies.test.ts` |
| Token rotated on login and logout, and reset to an anonymous token whenever an invalid session is cleared; a missing or invalid token cookie is replaced on the next response (never on cacheable `/assets/` responses). | `tests/integration/security/test_auth.py` |

### T4. Injection (SQL / query manipulation)

| Control | Tests |
|---|---|
| No SQL text is built from input; all queries are SQLAlchemy Core/ORM expressions with bound parameters, built only in `faststudio/query/`. | code review, bandit, `tests/integration/api/test_list_injection.py` |
| `ordering` fields must be in the sortable allowlist (`RegisteredModel.sortable_fields`: `list_display` + default `ordering`, minus `json`/`unsupported`, computed at `register()`); `filter[...]` fields in `list_filter`; values in declared choices; unknown or repeated parameters ⇒ 400 without echoing values. | `tests/unit/schemas/test_contract.py`, `tests/integration/api/test_list_injection.py`, `tests/unit/query/test_params.py` |
| Search uses `ILIKE` with bound parameters on `search_fields` only; `%`, `_` and `\` in input are escaped (`ESCAPE '\'`); `q` is limited to 200 characters without control characters. | `tests/integration/api/test_list.py`, `tests/unit/query/test_params.py` |
| Model identity and field names resolved via registry dicts, never `getattr` on user input; URL primary keys are parsed by column type (unparseable ⇒ 404), and a decimal key, or decimal part of a composite key, that its Numeric column cannot hold exactly (finer than its scale, more integer digits than its precision allows, or more than 1000 digits on either side of the point on an unconstrained Numeric) ⇒ 404 before any SQL, so it is never rounded onto another row or sent to the driver (#173). Composite keys (ADR-0020) are one string: parts escaped (`%`, `,`, `/`), split on `,`, decoded in one pass that accepts only the codec's uppercase escapes, each part parsed by its column type, and the result re-encoded and compared with the input, so one key value has one URL and one audit key; anything else ⇒ 404 (or 422 in `ActionRequest.pks`; a parsed decimal key that does not fit is 404 there too, like a missing record). The allowlists are validated at `register()`. | `tests/unit/test_model_admin_validation.py`, `tests/integration/api/test_retrieve_and_choices.py`, `tests/unit/test_composite_keys.py`, `tests/integration/api/test_composite_keys.py`, `tests/unit/test_decimal_keys.py`, `tests/integration/api/test_decimal_keys.py` |
| `page_size` capped at `max_page_size`; `page` ≤ 100 000 (no unbounded offsets); `ordering` ≤ 5 fields. | `tests/integration/api/test_list_injection.py` |
| **Relation and range filters (ADR-0032).** Filter keys match `filter\[([^\[\]]+)\](?:\[(gte|lte)\])?` exactly and name a `list_filter` field (a visible column, never an excluded one); the field's kind, decided by one function at `register()`, decides which keys it takes. Every value is parsed before any SQL runs, into the column's Python type: relation keys with the foreign-key column's own type and integer range, as writes parse them (NUL refused; decimal keys in plain notation of at most 40 characters), dates as `YYYY-MM-DD`, datetimes as ISO 8601 of at most 40 characters with the write rules for offsets, numbers in plain notation of at most 40 characters, range-checked for integer columns, so a value the driver cannot bind is a `400`, never a `500`; `gte` after `lte` is refused. Conditions are `=`, `IS NULL`, `>=` and `<=` expressions with bound parameters (decimal and float values bound without the column's precision, so the database neither rounds them nor overflows), built only in `faststudio/query/_list.py` and shared by lists, counts and exports; dashboard `where` takes no ranges. | `tests/unit/query/test_filter_params.py` (seeded property tests), `tests/unit/query/test_filter_sql.py`, `tests/unit/test_list_filter_options.py`, `tests/integration/api/test_list_filters.py` (SQLite, PostgreSQL, MySQL) |
| **What a relation filter's choices reveal (ADR-0032 §3).** The choices list applies the target's `visible_rows`, exactly as the target's own list does, and not its object-level view hook (`has_view_permission(request, obj)`), which only retrieve applies. So a view-only admin sees, through a filter's picker, the labels the target's own list already shows them, and no more; editors see the same in forms. `?value=<key>` (the selected label) also applies the view hook, and a key that does not parse, a missing row, a row out of scope and a hidden row are one `404`: no oracle on keys. The relation filter itself checks nothing on the target: it is an equality on a key column of rows the admin may already see. | `tests/integration/security/test_filter_choices.py` (SQLite, PostgreSQL, MySQL) |
| **Dashboard widgets (ADR-0024).** Widgets are declared in Python only; a request names a widget by its position (`0` to `23`, one spelling, `404` otherwise) and passes no field, aggregate or filter. Widget fields, `group_by`, `ordering` and `where` keys are validated at `register()` against the same allowlists as lists (`list_filter` for `where`, sortable fields for `ordering`, no excluded or adapted fields for aggregates and groups). Aggregates, date buckets, category groups and recent records are built only in `faststudio/query/_dashboard.py` with bound parameters and fixed per-dialect bucket expressions; every builder takes the model's criterion (structure test). Foreign-key category charts read at most `limit + 1` groups (at most 61); enum and boolean groups are bounded by their values; date charts read at most 60 buckets, recent records at most 20 rows. | `tests/unit/test_dashboard_options.py`, `tests/unit/test_dashboard_queries.py`, `tests/unit/test_visibility_structure.py`, `tests/integration/api/test_dashboard.py` (SQLite, PostgreSQL, MySQL) |

### T5. Mass assignment and data exposure

| Control | Tests |
|---|---|
| Write bodies validated by generated Pydantic models (`extra="forbid"`, inputs hidden in errors); only writable fields exist on them. Readonly, excluded, managed and unknown fields ⇒ 422 and the row is unchanged. Primary keys (every column of the mapper's key, flagged on the table or not) are never writable on update; only natural keys (`create_only`) are accepted on create. Values are validated at least as strictly as the database (lengths, NUL, ranges, precision, enums, timezones, referenced rows); bodies are capped at 1 MiB. Decimal values, foreign keys included, must fit their Numeric column's declared precision and scale exactly, or the request gets a 422 before any SQL, so they are not rounded onto another value or row and not left for the driver to reject (#176); decimal many-to-many keys are not supported (refused at `register()`). An unconstrained `Numeric()` is checked as what the model's database stores: `DECIMAL(10,0)` on MySQL and MariaDB, so a fraction or an eleventh integer digit is a 422 `value_error` there too (#179; before 1.1.1 MySQL rounded the fraction), and at most 1000 digits on either side of the point elsewhere; `/meta` keeps the declared precision and scale. The database is the one the session maker binds the model to at `register()`. Residual risk: when FastStudio cannot tell it (a `session_maker` without a bind for the model, or a `get_bind()` that fails at `register()`), such a column is checked as unconstrained and a startup warning says so; on MySQL, MySQL then rounds a fraction. There, bind the session maker or declare `Numeric(p, s)`. A routing `get_bind()` that sends the model to a different database at request time than at `register()` is still checked as the database seen at `register()`. | `tests/integration/api/test_write.py`, `tests/unit/schemas/test_dynamic.py`, `tests/unit/schemas/test_decimal_fit.py`, `tests/integration/api/test_decimal_writes.py`, `tests/integration/api/test_unconstrained_numeric.py`, `tests/unit/introspection/test_mysql_numeric.py` |
| Fixed request bodies are closed: every object in each request schema of the contract (`LoginRequest`, `ChangePasswordRequest`, `SetPasswordRequest`, `ActionRequest`; a new `*Request` model must be exported as a request) has `additionalProperties: false`, and every `*Request` model has `extra="forbid"`, so an unknown field (for example `is_admin` on login) ⇒ 422 `extra_forbidden`. | `tests/integration/security/test_closed_request_shapes.py` |
| Writability is derived at `register()` and fails closed: database/SQLAlchemy-maintained columns (autoincrement, identity, computed, sequence, trigger defaults, `onupdate`, discriminator, version id), unsupported or value-converting types, dialect-dependent types (`with_variant`), and FKs whose own type is unsupported are `readonly`. Relations only point at primary keys. A `TypeDecorator` overriding `load_dialect_impl` (e.g. SQLModel's `AutoString`) is writable only if, on the dialect of every registered driver of SQLite, PostgreSQL, MySQL, MariaDB, SQL Server and Oracle plus a generic dialect, each at an unknown, the oldest and the newest server version, it returns without raising exactly its `impl`'s class with the parameters validation reads (collation; enum members, class, `native_enum`, `values_callable`; `timezone`; `asdecimal`, precision, scales; `as_uuid`, `native_uuid`; `none_as_null`); only a string's length may differ, and the smallest one is published and enforced; unlisted classes and probe failures stay `readonly` (failures logged at debug level, type and dialect names only). Limit: the probe dialects are unconnected, so an override reading connection state, `create_engine` options or a third-party dialect name is not seen (documented in configuration.md). | `tests/unit/introspection/test_fields.py`, `tests/unit/introspection/test_dialect_types.py` (every rejected shape, including the M61 security review's probe), `tests/integration/api/test_sqlmodel.py` (SQLite, PostgreSQL, MySQL; async and sync) |
| Defaults of `unsupported` or sensitive-looking fields are not published; other scalar defaults, column comments and host-supplied `ModelAdmin.help_texts` are (documented). FastStudio never reads SQLModel's `Field(description=...)` itself: publishing it is the host's opt-in through `help_texts`, whose texts are checked at `register()` (at most 500 characters, no control or invisible formatting characters, no lone surrogates) and rendered as text, never markup. A column comment, which comes from the host's schema, is cleaned the same way instead of refused (control, format and lone-surrogate characters dropped, cut to 500 characters). | `tests/unit/introspection/test_fields.py`, `tests/unit/test_model_admin_validation.py`, `tests/integration/api/test_help_texts.py` |
| `exclude`d fields never appear in metadata (checked on the whole serialized payload), list, retrieve or choices responses (relation labels use visible fields only, never `__str__`; lists load only displayed columns; label and choices queries go through the mapped entity so inheritance joins and discriminators apply), and cannot be configured as display, search, filter, ordering, readonly, label, help-text or choice-label fields (which would turn search/sort into an oracle on hidden values, e.g. `password_hash`). Exclusion is column-based: another attribute mapped to an excluded column must be excluded too. Unknown `ModelAdmin` attributes fail registration, so a misspelled `exclude` cannot fail open. Visible fields with sensitive-looking names log a warning. | `tests/unit/test_model_admin_validation.py`, `tests/unit/test_choice_labels.py::test_an_excluded_field_is_refused`, `tests/unit/schemas/test_contract.py`, `tests/integration/api/` |
| Many-to-many fields are opt-in (`ModelAdmin.many_to_many`), limited to plain association tables with exact join conditions (the API writes the table directly), validated like the target primary key (distinct, at most `max_items`, every key must exist), replaced atomically in the write's transaction, and refused when the stored set is truncated. A lost race (duplicate pair, foreign-key violation) is 409, never 500. Reads use explicit bounded queries (no lazy loading) and chunked `IN` lists. | `tests/unit/introspection/test_many.py`, `tests/unit/test_many_to_many_options.py`, `tests/integration/api/test_many_to_many.py` (SQLite with foreign keys on and off, PostgreSQL) |
| `can_create` / `can_edit` / `can_delete` enforced server-side (403, before reading the body), not only hidden in the UI. With a permission backend the permission is needed too (T9). | `tests/integration/api/test_write.py`, `tests/integration/security/test_authorization.py` |
| Account safety (ADR-0009; public `FlagAccountGuard` since ADR-0011): when the user model of `ModelUserBackend` is registered, an admin cannot change their own sign-in flags or delete their own row (409 `self_lockout`), and no write can remove the last active admin (409 `last_admin`). The last-admin check runs for every write that could remove an admin (decided from the request, not the possibly stale loaded row), locks the active admin rows (`FOR UPDATE`) and re-reads the remaining active admins with a locking read after the flush, in the same transaction, so concurrent removals cannot both succeed; the loser of a lock race gets 409, never 500. Other mappings of the user table are refused at `register()`. | `tests/unit/auth/test_account_guard.py`, `tests/unit/auth/test_account_guard_mappings.py`, `tests/integration/security/test_account_guard.py`, `tests/integration/security/test_account_guard_servers.py` (PostgreSQL 17 and MySQL 8.4 CI jobs, each at READ COMMITTED, REPEATABLE READ and SERIALIZABLE), `tests/unit/api/test_db_errors.py` |
| Integrity errors return 409, data errors 422, other database errors 500, all with generic messages; FastStudio logs only the exception types (never SQL or parameters), also for unhandled database errors on reads. Error `details` are typed (`ValidationIssue`: `loc`, `msg`, `type` only) so a handler cannot echo submitted values. | `tests/unit/schemas/test_contract.py`, `tests/integration/api/test_write.py` |

### T6. Cross-site scripting

| Control | Tests |
|---|---|
| React renders all data as text; ESLint forbids `dangerouslySetInnerHTML` and `innerHTML`. | ESLint in CI |
| **Widget links and colours (ADR-0019 B3).** The `url` widget links only values the WHATWG URL parser (no base) reads as `http:` or `https:`, using the normalized `href` and `rel="noopener noreferrer"`; `javascript:`, `data:`, `vbscript:`, mixed case, leading controls or spaces, tabs or newlines inside the scheme, entity-encoded schemes and relative or protocol-relative values stay text. The `email` widget links only a strict addr-spec (one `@`; no whitespace, controls, `?`, `#`, `%`, `,`, `;`, `:`, `/`, `\`) as `mailto:` with percent-encoded parts, so no header injection. The `color` swatch uses a value only if it matches `#rrggbb`, set through the CSSOM (allowed by the CSP). The same rules apply in list cells and form previews. Widgets are hints only; validation stays per type. | `frontend/src/features/fields/safe.test.ts`, `frontend/src/features/fields/widgets.test.tsx`, `frontend/e2e/widgets.spec.ts` (fails on any CSP violation) |
| **Field adapters (ADR-0019).** Never applied to primary- or foreign-key columns; adapted fields are searched, filtered or sorted only when declared; `to_python`/`to_wire` failures answer `422`/`500` and are logged without values. | `tests/integration/api/test_field_adapters.py`, `tests/unit/test_fields.py` |
| Runtime config is embedded as `<script type="application/json">` with `<`, `>`, `&` and non-ASCII escaped; the `<title>` is HTML-escaped; a title containing `</script>` cannot break out. Titles reject control/format characters. The pre-login config carries no version. | `tests/integration/test_spa.py`, `tests/unit/test_config.py` |
| Strict CSP: `default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'`. No inline scripts. Applied by an ASGI wrapper *outside* the admin app, so redirects, 404/405/422 and 500 responses are covered too. File downloads get the stricter sandbox policy instead (T12). | `tests/integration/security/test_headers.py`, `frontend/e2e/smoke.spec.ts` (fails on any CSP violation of the built SPA) |
| `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY`, `Cross-Origin-Opener-Policy` and `Cross-Origin-Resource-Policy: same-origin`, restrictive `Permissions-Policy`, HSTS over HTTPS, `Cache-Control: no-store` except hashed assets. | `tests/integration/security/test_headers.py` |
| Static files: only `assets/` (Starlette `StaticFiles`, no symlinks) and top-level SPA files from an exact-name allowlist built at startup (no filesystem access per request: no case-folding aliases like `INDEX.HTML`, no NUL/long-name errors, no dotfiles or symlinks). Unknown `/api/*` never falls back to HTML. Only real asset paths (prefix match from the mount root) are cached as immutable. | `tests/integration/test_spa.py`, `tests/integration/security/test_headers.py` |
| Errors never leak internals: 500s return a generic body (details only in the `faststudio.api` log, path without query string); `HTTPException.detail` is never echoed; 422 details contain only `loc`/`msg`/`type` with `loc` parts capped at 64 chars and at most 50 issues (client-chosen key names can appear in `loc`, values never do). Admin 500s still propagate to host error handlers (ADR-0008). | `tests/integration/security/test_headers.py`, `tests/integration/test_errors.py` |
| Login `next` redirect accepts only in-app relative paths: no scheme-relative `//`, backslashes, control/bidi characters or percent-encoded control, C1 or bidi characters (checked after decoding), and never the login page itself in any case or trailing-slash form (no open redirect, no loop). A malformed CSRF cookie is treated as absent. | `frontend/src/lib/navigation.test.ts` |
| List view state read from the URL (`page`, `q`, `ordering`, `filter[...]`) is validated against the model metadata before it is sent: unknown fields, values and malformed input are dropped (defence in depth; the server stays authoritative). | `frontend/src/features/list/query.test.ts`, `frontend/e2e/list.spec.ts` |
| Forms validate with the server's write rules before sending and send only changed fields on edit; readonly, create-only and excluded fields are never sent (the server's `extra="forbid"` stays authoritative). Dialogs use the native `<dialog>` element, not scroll-lock libraries that inject `<style>`. | `frontend/src/features/form/codec.test.ts`, `frontend/src/features/record/RecordPages.test.tsx`, `frontend/e2e/forms.spec.ts` |
| Frontend dependencies must not inject `<style>`/`<script>` elements or probe `eval` at runtime (CSP blocks and reports them): toasts are an in-house component, and zod runs with `jitless: true`. E2E records every `securitypolicyviolation` event, including blocked attempts a library swallows. | `frontend/src/components/ui/toaster.test.tsx`, `frontend/src/lib/zod-setup.test.ts`, `frontend/e2e/smoke.spec.ts` |

### T7. Secret management

| Control | Tests |
|---|---|
| No secret ships with the package or repo; gitleaks runs in pre-commit. | pre-commit |
| Missing, non-string, short (< 32 chars; < 43 if hand-written charset or word passphrase), placeholder, sequential/keyboard-run, low-diversity or whitespace-padded secret ⇒ `ConfigurationError` at startup; the value never appears in messages, exception chains or `repr`. False rejection of generated keys (token_urlsafe, token_hex, base64, Django-style) is negligible (< 1e-7 per key) and covered by a seeded regression test. | `tests/unit/security/test_secret.py`, `tests/unit/test_config.py` |
| Purpose-specific key derivation: sessions use itsdangerous with salt `faststudio.session` and HMAC-SHA256; CSRF tokens use an HMAC key derived with label `faststudio.csrf`. | `tests/unit/auth/test_tokens.py::test_session_and_csrf_keys_are_separate`, `::test_session_signature_uses_sha256` |

### T8. Supply chain

Dependabot, pip-audit, pnpm audit, CodeQL, SHA-pinned GitHub Actions, PyPI
Trusted Publishing (OIDC, no long-lived tokens). The release workflow re-runs
the full gate (lint, types, tests, bandit, both audits) on the tagged commit,
uses no dependency caches, does not persist checkout credentials and pins the
build backend; publishing to PyPI needs the `pypi` environment (required
reviewer, `v*` tags only). Minimum dependency versions are tested in CI;
`starlette>=0.49.1` excludes the Range-header DoS (CVE-2025-62727).

### T9. Authorization (ADR-0011)

Attacker: a signed-in admin with limited permissions who tries to read or
change models they were not granted, or to grant themselves (or an
accomplice) more than they hold. Without a permission backend every admin
holds every permission (v0.1 behaviour, 0 extra queries).

| Control | Tests |
|---|---|
| Permissions are resolved once per request through the backend's optional, namespaced `faststudio_capabilities` (validated at startup; nothing else on a backend is inspected; a backend still implementing 0.1.1's private guard methods fails startup instead of silently losing its guard). A malformed result is a 500, never a guess. | `tests/unit/auth/test_capabilities.py`, `tests/integration/security/test_authorization.py` |
| Every model route resolves permissions and asks the `ModelAdmin` hooks before reading the body: list and retrieve need view, choices need create or edit on the model (or view, for a `relation` filter in `list_filter`, ADR-0032 §3) and view on the target, writes need their action (object-level for edit and delete), link counts need delete. A hook allows only by returning `True`; an exception is a 500. A test enumerates the mounted routes and fails if one does not resolve permissions; a matrix covers route × user × missing permission. | `tests/integration/security/test_authorization.py` |
| `/meta` lists only viewable models. An object-level view refusal answers 404 like a missing record (no existence oracle), on retrieve, edit, delete and link counts alike; edit and delete refusals of a visible record answer 403. | `tests/integration/security/test_authorization.py` |
| Related models (A1): labels of foreign keys and many-to-many keys whose target the admin cannot view fall back to the key and run no query; `/meta` hides the target and marks the field readonly; writing such a field is refused like a readonly field (422 `extra_forbidden`, before the existence check), so an admin cannot probe which keys exist in a denied model. Link counts leave out fields of hidden models. | `tests/integration/security/test_authorization.py` |
| **Choices for list filters (ADR-0032 §3).** View permission on the model opens `GET .../fields/{field}/choices` only for a `relation` filter in `list_filter` (least privilege: a foreign key that keeps its 1.0 `boolean` or `choice` kind stays a form feature); view on the target is still required. A view-only admin asking about any other field gets `403` (as in 1.0), so the endpoint is no oracle on field names; `list_filter` itself is in `/meta` for every viewer. This is the only permission change of ADR-0032: some `403`s became `200`s (additive, ADR-0029 §1.2). | `tests/integration/security/test_filter_choices.py`, `tests/integration/security/test_authorization.py` (route matrix) |
| Create without view returns a minimal `Row` (primary key and the submitted fields): no labels or server-generated values of a model the admin may not view. | `tests/integration/security/test_authorization.py` |
| **Escalation rules**, enforced by core on create, update and delete for admins who do not hold `ALL`, before the account guard (403): only `ALL` may change the superuser-like flag or edit or delete an account holding `ALL`; the codenames a write could give anyone (user and group grants, membership, reverse sides, renaming a permission) must be held by the actor. Computed from the write's intent with a conservative closed form (fixed number of queries), after the record lock and with the affected group and user rows locked `FOR UPDATE` in primary-key order. The target account is re-read under a lock before the flag and `ALL` checks; an account the backend does not report is treated as holding `ALL`. Registering another mapping of a declared user, group, permission or association table, a writable many-to-many over an association table that the backend's `PermissionSchema` does not declare, or a composite-key model whose key columns reference two of the schema's models (an undeclared association class, ADR-0020), fails at `register()`; schema models need single-column keys; a backend with permissions but no schema logs a warning (grants are then unchecked). | `tests/integration/security/test_escalation.py` (SQLite, PostgreSQL), `tests/unit/auth/test_permission_schema.py`, `tests/unit/test_composite_keys.py` |
| `contrib.auth`: any active user may sign in, so the tables hold staff accounts only (documented). Usernames are unique in a normalized form (NFKC, case-folded) on every database, so look-alike accounts cannot be created. New users get an unusable password. `password_hash` and `session_token` are declared secret by the account guard: registering an admin for the user model fails unless both are excluded (subclasses of the default admins included). The last active superuser cannot be removed; every user/group/permission side is declared to the escalation rules. | `tests/integration/contrib/`, `tests/unit/test_contrib_auth_backend.py` |
| Query budget: 0 extra queries without a permission backend or for superusers, exactly 1 otherwise, independent of the number of models and hooks; escalation checks add queries only on writes to users, groups and permissions. | `tests/integration/api/test_query_budget.py`, `tests/integration/security/test_authorization.py` |
| **Row-level visibility (ADR-0014).** `ModelAdmin.visible_rows(request)` returns a SQL criterion; every row-reading statement builder takes it as a required argument (a structural test checks this, and that the API layer never uses `session.get`). It applies to lists and their counts, choices (the target's criterion), FK and M2M labels (a hidden target shows its key), single records (404 like a missing row on retrieve, links, update, delete and set-password) and FK/M2M keys sent in writes (`422 foreign_key`, identical to a missing key). Writes are checked by difference: unchanged FK values and already-linked keys are not re-checked, and links to hidden targets are kept when a field is replaced. After a create or update, the row and the targets of added or removed links are re-checked before the commit; a row that left the scope is `403 out_of_scope` and the write is rolled back (also for create without view; no check when the hook returns `None`). The hook runs once per request and model; anything but `None` or a criterion on the model's own tables at the top level is a 500 (fail closed). | `tests/integration/security/test_visibility.py` (SQLite, PostgreSQL, MySQL), `tests/unit/api/test_scope.py`, `tests/unit/test_visibility_structure.py` |
| **Actions (ADR-0015).** `POST /models/{identity}/actions/{name}` is in the protected router (CSRF, permissions). It needs model view plus the action's permission, so a codename alone cannot probe keys; the selected keys (at most `max_action_keys`, distinct) are loaded within `visible_rows` and locked in primary-key order (a no-op `UPDATE` of the scoped rows on SQLite), so a hidden or missing key is the same `404`; every record must pass the view hook (`404`) and the edit or delete hook (`403`) before host code runs; host code runs in one transaction followed by the `visible_rows` re-check (`403 out_of_scope`); `ActionRefused` and any error roll everything back, other host exceptions are a `500` logged without values. Lost lock races are retried only before host code runs (at most 5 attempts in about 2 seconds). Messages are plain text (control and formatting characters removed, 500 characters). Custom actions are refused at registration on guarded and permission-schema models; `delete_selected` reuses the single-delete path (links, dependents `409`, escalation rules, account guard). | `tests/integration/security/test_actions.py` (SQLite, PostgreSQL, MySQL), `tests/unit/test_actions_options.py` |
| **Host refusals (`WriteRefused`, ADR-0030 §2, H5).** The code must be `last_admin` or `self_lockout`: another raises `ValueError` at construction, and both mapping sites (`writing`, `_run_host_action`) check it again, so a subclass that skips `__init__` gets a logged `500 internal_error` with the generic text, never its own code, and the write is rolled back. The host's message is plain text: control, format and lone-surrogate characters removed, capped at 500 characters; nothing left gives the generic text. FastStudio's own built-in text keeps its translation only as a frozen copy of what was checked, clean in every built-in locale; nothing of the raised object is read after the check. A refusal is honoured only inside a write; from an audit sink or elsewhere it is a `500`. `faststudio changepassword` turns a refusal into exit code 1 with the cleaned message and commits nothing. | `tests/integration/security/test_write_refused.py`, `tests/unit/auth/test_account_guard.py`, `tests/integration/cli/test_cli.py` |
| **Related panels (ADR-0021).** `ModelAdmin.related` adds no route and no write path: children are listed by the child's own list route with `related_to` / `parent` (allowlisted, both or neither, `400` otherwise, values never echoed) and written through the child's own routes. The child's view permission and `visible_rows` apply as for any list; the parent goes through `retrieve_item`'s checks (view permission `403`; missing, outside `visible_rows` or refused by the view hook: the same `404`), so a panel is no existence oracle for parents. `/meta` lists a panel only when its child is viewable. One extra query (the parent load). | `tests/integration/api/test_related_panels.py` (SQLite, PostgreSQL, MySQL), `tests/unit/test_related_panels.py` |
| **Dashboard widgets (ADR-0024).** `GET /dashboard/{id}` is in the protected router and the route enumeration tests. `/meta` lists a widget only when its model is registered and the admin may view it (permission and `has_view_permission` without an object); otherwise the route answers `404`, like an unknown id. Numbers, chart groups (the "Other" point included) and recent records are computed within the model's `visible_rows`, so scoped admins see their own numbers. Foreign-key labels follow A1 and ADR-0014 (the key for hidden models and rows). Like list totals, numbers do not apply the per-object view hook (documented). | `tests/integration/api/test_dashboard.py::test_meta_lists_the_widgets_each_admin_may_see`, `::test_widget_routes`, `::test_the_model_level_view_hook_hides_widgets`, `::test_scoped_admins_see_their_own_numbers`, `::test_the_other_point_stays_in_scope`, `tests/unit/test_dashboard_queries.py::test_the_rest_of_the_categories_is_scoped` |
| **Uploads and downloads (ADR-0023).** Uploading needs `create` or `edit` on the model; downloading needs `view` and the record's view hook and `visible_rows` (`404` like a missing record). Details in T12. | `tests/integration/api/test_uploads.py::test_upload_needs_create_or_edit`, `::test_create_or_edit_alone_may_upload`, `tests/integration/api/test_downloads.py::test_download_needs_view` |

**Hide rows with `visible_rows`, not with object-level hooks.**
`has_view_permission(request, obj)` hides a record from retrieve, edit and
delete only; rows still appear in lists and choices. `visible_rows` (ADR-0014)
filters every read.

**Residual disclosure despite `visible_rows`** (documented, not prevented):
- unique-constraint or primary-key conflicts: `409` on create or update when
  keys are natural or supplied by the client;
- the delete dependents check: `409` when hidden rows reference the record;
- delete-confirmation link counts include links to hidden rows (models the
  admin may not view are left out);
- deleting a record removes all of its many-to-many links, also links to rows
  the admin cannot see (ADR-0010), which a field edit never removes;
- account-guard conflicts such as the last-superuser `409`;
- timing: a costly criterion only runs when the key exists;
- the B1 re-check itself lets a writer probe what the criterion reads;
- dashboard numbers, like list totals, count rows the per-object view hook
  would hide (only the model-level hook and `visible_rows` apply);
- saving one upload token on a second record is refused (`422
  upload_in_use`) also when the first record has since left the admin's
  scope, which tells the token's holder that a hidden row holds that file;
- plain-value foreign keys (to a non-primary-key or composite column) are
  not relations to FastStudio: the API neither checks nor scopes them, so the
  database's own foreign-key error (`409`) can reveal whether a hidden row
  with that value exists;
- the re-check covers the written row and the targets of its changed links
  only: a criterion that reads another model's columns (for example the
  folder's owner) changes when that other row is edited, which can move rows
  out of an admin's scope indirectly. Scope the other model too.

Model identities are not secret: a model the admin may not view answers 403,
an unknown one 404. Deleting a record needs only the delete permission on its
model, also when it removes many-to-many links that other models' fields hold
(removals never escalate). Permission changes take effect on the next
request; they do not end sessions.

### T10. Audit log (ADR-0016)

Attackers: an admin who wants to change data unrecorded, or to read data
through the audit log that they cannot read in its model; anyone who can
make the log store secrets; an outsider who floods it.

| Control | Tests |
|---|---|
| **Allowlist and redaction.** Events hold only the model's registered fields, in their API form: excluded, deferred and unsupported columns never appear; the backend's secret fields and `ModelAdmin.audit_redact` fields are `"[redacted]"`. `changes` are capped at 64 KiB after redaction. Password values never appear in events or logs. | `tests/integration/security/test_audit.py`, `tests/unit/api/test_audit_changes.py` |
| **Fail closed for data.** Every admin data write (create, update, delete, each object of an action, set and change password) records its event in its own transaction after the post-write checks; a sink failure, including a database error of the sink's own rows, is a `500` and rolls the change back, logged without values. The CLI's recording commands fail the same way. | `tests/integration/security/test_audit.py`, `tests/integration/cli/test_cli_audit.py` |
| **Fail open for sessions.** Sign-in, failed sign-in, sign-out and "sign out everywhere" events use a fresh transaction with a 5-second limit; a sink failure or a hung sink is logged and never blocks ending a session or signing in (writes still fail closed while the sink is down). A sink may not commit or end the change's transaction (`500`). | `tests/integration/security/test_audit.py` |
| **Attribution.** A failed sign-in has an anonymous actor and names the targeted account as the subject. Unknown usernames are stored only when the sink opts in. CLI events carry the OS user and hostname, which are claimed values. Snapshots are taken before changes, so autoflush in action code cannot hide old values; changes outside an action's selection and Core statements are not attributed (documented). | `tests/integration/security/test_audit.py`, `tests/integration/cli/test_cli_audit.py` |
| **Confidentiality (B2).** The audit admin's `visible_rows` is `faststudio.audit.visible_events`: events of models the viewer may view and, for models scoped by `visible_rows`, only of rows in scope today, keys compared byte for byte (case- and pad-sensitive; `CAST(... AS BINARY)` on MySQL, `COLLATE BINARY` on SQLite). Scoped models with keys other than integer or string (enums included) have all their events hidden; keys longer than the column are stored empty, never cut. Events without a model (failed sign-ins) need `ALL`. Hidden events answer `404`. Not applied: object-level view hooks (documented: use `visible_rows`); MySQL key columns outside `utf8mb4` (documented); many-to-many keys follow the actor's scope, so a viewer with a narrower target scope can see target keys, never values (documented). | `tests/integration/security/test_audit.py` (SQLite, PostgreSQL, MySQL), `tests/unit/test_contrib_audit.py` |
| **Tampering.** The audit admin refuses create, edit and delete and has no actions; events change only through the database (database administrators) and `pruneaudit`, which records itself. | `tests/integration/security/test_audit.py`, `tests/integration/cli/test_cli_audit.py` |
| **Availability.** A broken audit table stops admin data writes (by design). Failed sign-ins add at most the login rate limiters' budget of rows per client (30 per 15 minutes); `pruneaudit` removes old events. | `tests/integration/security/test_audit.py` |

### T11. Export (ADR-0022)

Attackers: an admin, or a stolen admin session, that takes data out in bulk;
a record value that becomes a formula in a spreadsheet; an admin who loads
the server with large exports.

| Control | Tests |
|---|---|
| **Opt-in and permission.** Export is off unless `ModelAdmin.can_export`; it needs the view permission and the hook (without an object), plus `"<identity>.export"`. A permission-less, view-only or export-only admin gets `403`; `/meta` lists formats only where all apply. The route is in the protected router and the route enumeration test. | `tests/integration/api/test_export.py`, `tests/integration/security/test_authorization.py`, `tests/unit/test_no_test_hooks.py` |
| **Scope.** Rows come from the list pipeline with `visible_rows`, the allowlisted search, filters and ordering, and `export_fields` (never excluded fields). Foreign-key labels follow A1 and ADR-0014 (the key for hidden models and rows), read on a second session scoped the same way. Relationship loaders are off for the rows query. The label targets' hooks run before the response, so their failures are JSON errors. The request session closes only after the last byte (a test pins the teardown order). | `tests/integration/api/test_export.py` (SQLite, PostgreSQL, MySQL) |
| **Volume.** `max_export_rows` (default 10,000, at most 1,000,000) is checked by a count before the file starts (`422 export_too_large`), and the query itself has `LIMIT max_export_rows`. One export at a time per admin account per process (`429`); the slot is freed when the refusal is raised, when the stream ends, when a send fails and when the client disconnects; the stream's cursor and label session are closed at once. While it streams (or while an Excel workbook is built) an export holds two pooled connections, so many admins exporting at once can use up the pool (documented). An Excel workbook is built in full before it is sent: in memory up to 8 MiB, then in temporary files (openpyxl's and a spooled file, mode 0600) that are removed on every path; its serialisation and the file reads run in worker threads. Clean-up after a cancellation is shielded for at most 10 seconds. | `tests/integration/api/test_export.py` |
| **Audit.** Each export records action `export` with the format, the row count, the filter names and whether a search was used (never their values) before the first byte, so an interrupted download is still recorded. Recording fails open with a log, like sign-ins. | `tests/integration/api/test_export.py` |
| **Formula injection.** Every cell that is text on the wire (any field type, adapted fields included, string keys, labels, headers, JSON strings and objects) starting with `=`, `+`, `-`, `@`, tab or carriage return gets a leading `'`; numbers, booleans and plain negative decimals are written as they are. Leading spaces and full-width variants are not escaped (accepted: spreadsheets do not run them). Excel files type every cell as a string, so nothing is a formula (a test reads the sheet XML). | `tests/unit/test_export.py`, `tests/integration/api/test_export.py` |
| **Optional dependency.** `openpyxl` comes only with the `faststudio[excel]` extra and is imported only when a workbook is built; a test asserts that importing the package and its routes never loads it, and the wheel check asserts it is never a base requirement. | `tests/unit/test_export.py`, `tests/unit/test_verify_wheel.py` |
| **Same stack.** The streamed response passes through the security headers (CSP, `nosniff`, `Cache-Control: no-store`), the session refresh and the same-origin guard; a cross-site request is `403`. | `tests/integration/api/test_export.py` |

Not covered: the per-process slot means N worker processes allow N
concurrent exports per admin (documented); export events have no record
key, so admins scoped on the exported model do not see them in the audit
log (documented).

### T12. Uploaded files (ADR-0023)

Attackers: a malicious data author who uploads a file that runs as script
when another admin opens it (stored XSS, content sniffing); an admin, or a
stolen admin session, that tries to read files of hidden rows, to attach
another admin's upload, or to make FastStudio read or delete files outside
its storage; an admin or outsider who holds server resources with large or
slow uploads.

| Control | Tests |
|---|---|
| **Opt-in.** Nothing changes until a model declares `ModelAdmin.uploads` and the admin sets `Admin(storage=...)`; a model with uploads but no storage, an upload field on a key, foreign-key, excluded, adapted, widget or too short (`String(n < 133)`) column, or on a model of an `AccountGuard` or `PermissionSchema`, fails at `register()`. Upload fields are never searched, filtered, sorted or used as labels. | `tests/unit/test_upload_options.py`, `tests/unit/test_files.py` |
| **Routes.** `POST /models/{identity}/fields/{field}/upload` and `GET /models/{identity}/items/{pk}/files/{field}` are in the protected router and the route enumeration tests (session, permissions, same-origin guard); the upload also needs CSRF. Uploading needs `create` or `edit` on the model (hooks without an object) and a writable upload field (`404` otherwise). No multipart parser is used or installed. | `tests/integration/api/test_uploads.py`, `tests/integration/security/test_auth.py::test_every_api_route_except_login_requires_a_session`, `tests/integration/security/test_authorization.py::test_every_route_resolves_permissions`, `tests/unit/test_no_test_hooks.py`, `tests/unit/test_files.py::test_uploads_need_no_multipart_parser` |
| **Types.** A fixed internal table of extensions and media types (never `mimetypes`) holds no script-capable type; `accept` cannot name one. A known extension must match its leading bytes (PDF, ZIP-based and OLE formats, the four raster images): truncated headers, empty files, an SVG renamed `.png` and a PDF extension on other bytes are refused (`422 file_type`) before anything is written. `kind="image"` decides by the leading bytes only. Only the leading bytes are checked: a polyglot (a valid signature followed by HTML or script) is stored, and is defused by how files are served (next row). | `tests/unit/test_files.py`, `tests/integration/api/test_uploads.py::test_types_are_checked` |
| **Serving.** Files leave only through the download route: `Content-Disposition: attachment` (UTF-8 `filename*` of the safe name), the type from the table by extension (`application/octet-stream` for unknown and script-capable extensions, so `.html`, `.svg`, `.xml`, `.js` are never rendered), `nosniff`, `Cache-Control: private, no-store`, the download CSP below; so a polyglot is never rendered as a document. `inline` is `1` or absent (`422` otherwise) and is honoured only for image fields whose bytes sniff as PNG, JPEG, GIF or WebP; SVG is always an attachment. | `tests/integration/api/test_downloads.py` |
| **Download CSP.** `SecurityHeadersMiddleware` owns `DOWNLOAD_CSP` (`sandbox; default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'`) and applies it when the download route marks the ASGI scope; it never trusts a CSP header from a response, so no route can weaken it, and no other route gets it. The global CSP is unchanged. | `tests/integration/api/test_downloads.py::test_no_other_route_gets_the_download_policy`, `::test_a_response_cannot_weaken_the_download_policy`, `::test_marking_outside_the_middleware_does_nothing` |
| **Download scope.** The record is loaded like a retrieve: view permission and hook, `visible_rows`; a missing or hidden record, an empty field, a stored value that is not a FastStudio key and a file gone from storage are the same `404`. Downloads are not audited, like record views. | `tests/integration/api/test_downloads.py::test_download_needs_view`, `::test_hidden_rows_are_404`, `::test_the_view_hook_is_respected`, `::test_hand_written_values_are_404`, `::test_a_file_gone_from_storage_is_404` |
| **Keys and paths.** The column stores a key FastStudio generates (`<32 hex>/<safe ASCII name>`, at most 133 characters; trailing dots dropped, Windows device names prefixed). Every key read from the database is matched against the key pattern before it reaches a storage; anything else reads as no file and is never deleted. No route accepts a key from a client. `LocalStorage` maps a key to `root/<hex>/<name>`, opens with `O_NOFOLLOW` and `dir_fd` (a resolved-path check where unavailable), opens files non-blocking (a planted FIFO cannot hold a worker thread), writes to a temporary file renamed into place, uses modes `0700`/`0600`, and never follows a planted file, directory or root symlink. | `tests/unit/test_files.py`, `tests/unit/test_local_storage.py`, `tests/integration/api/test_uploads.py::test_hand_written_values_read_as_no_file` |
| **Tokens.** An upload answers a token signed with the admin secret and a salt that includes the mount path, binding the admin account, model, field and key (which holds the name), valid one hour. Create and update refuse a tampered, expired or foreign token (another admin, mount, model or field) with one generic `422 upload_invalid`. The read form `{"name": ...}` is never accepted as a write. Tokens are signed, not encrypted: their holder can read the key, which is not a secret (no route takes a key). | `tests/unit/test_upload_tokens.py`, `tests/integration/api/test_uploads.py::test_tokens_are_bound_to_the_admin_model_and_field`, `::test_tokens_expire`, `::test_the_read_form_is_never_accepted` |
| **One key, one row.** Inside the write's transaction, a token whose key is already stored in that column by any row, hidden rows included (an unscoped internal read listed in `UNSCOPED_BUILDERS`), is `422 upload_in_use`; a retried write of the record's own key is a no-op. Best effort: two concurrent writes with one token can both store it (no lock, no unique constraint), so deletion never assumes one row per key. | `tests/integration/api/test_uploads.py::test_one_key_one_row`, `::test_one_key_one_row_on_create`, `::test_a_key_held_by_a_hidden_row_is_in_use`, `tests/unit/test_visibility_structure.py` |
| **Body size and transfer time.** The JSON body cap does not apply; the field's `max_bytes` (1 B to 1 GiB) is checked on `Content-Length` before reading and again while streaming (`413 payload_too_large`, also when a storage wraps the error). Both routes run their database checks first and close the request's session before any byte moves, so slow clients hold no pooled connection. One upload at a time per admin account per process (`429`). A failed, oversized, cancelled or disconnected upload leaves nothing in storage (a failing storage `delete` is logged, and `pruneuploads` collects what remains). Only uploads are slot-limited; concurrent downloads hold no connection but are not capped (left to the proxy). | `tests/integration/api/test_uploads.py::test_the_size_cap_on_content_length`, `::test_the_size_cap_while_streaming`, `::test_a_wrapped_size_cap_is_still_413`, `::test_no_connection_is_held_while_bytes_move`, `::test_one_upload_at_a_time_per_admin`, `::test_a_client_that_disconnects_leaves_nothing`, `::test_a_cancelled_upload_leaves_nothing`, `tests/integration/api/test_downloads.py::test_no_connection_is_held_while_bytes_move` |
| **Lifecycle.** After a write or an admin delete commits, the replaced, cleared or deleted record's files are deleted unless an unscoped `exists` check on that column finds the key still stored, so a scoped admin's change does not delete a file a hidden row uses. The check runs after the commit without a lock: if a concurrent write stores the same key between the check and the deletion (only the token's holder can, see "One key, one row"), that row then points at a missing file (`404`). A failed write keeps the old file; deletion and reference-check failures are logged, never raised. `pruneuploads --older-than DAYS` (at least 1 day, longer than a token's life) deletes only unreferenced keys, asks first, lists before asking, records itself in the audit log, and never deletes names that are not keys. | `tests/integration/api/test_downloads.py::test_a_replaced_file_is_deleted`, `::test_deleting_keeps_a_file_a_hidden_row_holds`, `::test_a_failed_write_keeps_the_old_file`, `::test_hand_written_values_are_never_deleted`, `tests/integration/cli/test_cli_uploads.py` |
| **Audit and export.** File changes are diffed by key and recorded as `{"name": ...}` (`audit_redact` wins); keys and tokens are never recorded. Rows, exports and `/meta` carry the name only. | `tests/integration/api/test_uploads.py::test_upload_save_read_audit_and_export`, `::test_redacted_file_changes_are_recorded_without_names` |
| **Storage outages.** `StorageUnavailable` from a storage answers `503 service_unavailable` on both routes (from 1.1, its subclass `StorageFull` answers `507 storage_full` on the upload route, T15); other storage errors are a generic `500`, logged by exception type only. | `tests/integration/api/test_uploads.py::test_storage_failures`, `tests/integration/api/test_downloads.py::test_an_unavailable_storage_is_503` |

Not covered (documented): the content of a file is not scanned for
malware (hosts can wrap a `Storage`); files of non-raster types are only as
safe as the program that opens them after download; one upload slot per
process means N workers allow N concurrent uploads per admin; files left by
custom actions, Core statements, database cascades or abandoned uploads stay
until `pruneuploads`; a storage root shared by two `Admin`s lets one admin's
prune delete the other's files; a proxy in front of the admin must allow the
body size and transfer time the fields need. Without
`LocalStorage(quota_bytes=)` or a host storage quota (T15) there is no
storage quota, and without `write_rate_limiter` (T15) no upload rate limit
beyond one at a time: an admin who may create or edit
an upload model can fill the disk with uploads they never save, which stay
until `pruneuploads` (at least a day later). `pruneuploads` treats as
unused every file that no upload field of the models registered by its
`--app` references: run it against the same `Admin` configuration as the
app, and use `--dry-run` first after changing `uploads` or registration,
or it deletes files that records still use.

### T13a. Locale negotiation (ADR-0025)

Attackers: anyone who sends a crafted `Accept-Language` header to exhaust
the server while it is parsed, to grow a cache without bound, or to inject
markup through the language into the shell; a shared cache that serves one
user's language to another.

| Control | Tests |
|---|---|
| **Bounded, total parsing.** Negotiation runs once per request in `SecurityHeadersMiddleware`, from `Accept-Language` only (no cookie, query parameter or server state). Only the first 256 bytes are read, cut at the last comma so a cut tag never matches; at most 16 non-empty tags; a tag over 35 characters, a malformed tag or a malformed weight is skipped; `*` and `q=0` are ignored. Parsing decodes as Latin-1 and never raises. With one configured locale the header is not read at all. | `tests/unit/i18n/test_negotiate.py` (including 5,000 random headers: never raises, always a configured locale), `tests/unit/security/test_locale_headers.py::test_one_locale_adds_nothing_and_never_parses` |
| **Closed result.** The result is always one of the admin's configured locales (validated at startup: only the built-in `en`, `uz`, `ru`), so raw header text never reaches the shell, a cache key, a catalog lookup or a response header. `<html lang>` is rewritten by one regex anchored at the template's start, and the value is escaped. | `tests/unit/test_config.py::test_invalid_locales`, `tests/unit/test_spa.py::test_only_the_html_element_is_rewritten`, `::test_a_template_without_the_html_lang_element_fails` |
| **Cache split only by configured locales.** The rendered-shell cache is keyed by `(admin root, locale)`; a locale that is not configured renders and caches as `default_locale`, and the cap is 16 roots times the number of locales (at most 48 entries). | `tests/unit/test_spa.py::test_rendered_cache_is_bounded_per_locale`, `::test_only_configured_locales_are_cache_keys` |
| **`Vary` and `Content-Language`.** With more than one locale, the middleware appends `Accept-Language` to `Vary` (never replacing or repeating a value, never next to `*`) and sets `Content-Language` on the shell, API JSON and error responses (500s and the trailing-slash redirect included), so a shared cache keys these responses by language (they are also `no-store`). Assets, downloads and exports, which never depend on the locale, get neither header: the middleware matches the export route by its exact path (`/api/v1/models/{identity}/export` under the admin root) before any dependency runs, uses `default_locale` for every response of it (401 and 404 included), and only the middleware sets the headers. With one locale the v0.5 headers are unchanged. | `tests/unit/security/test_locale_headers.py`, `tests/integration/test_i18n.py`, `tests/integration/api/test_downloads.py::test_downloads_do_not_vary_by_locale`, `tests/integration/api/test_export.py::test_exports_do_not_vary_by_locale`, `::test_exports_use_the_default_locale`, `::test_export_errors_before_the_route_use_the_default_locale`, `tests/unit/security/test_locale_headers.py::test_only_the_export_path_is_matched`, `tests/compat/test_v0_5_0.py`, `tests/compat/test_v0_6_0.py` |
| **Messages.** Only `message` and issue `msg` change with the locale; `code`, `type` and `loc` do not. Catalog placeholders are filled in one pass from a closed set of names (never `str.format`), so a value cannot expand into another placeholder or an attribute lookup. Pydantic's `ctx` is read to translate a message and is never sent. Built-in text behind public `str` APIs (password validators, `FlagAccountGuard`, action messages) is translated before it is cleaned of control characters, so translation never bypasses the cleaning. English output is byte-identical to v0.5, except the `delete_selected` result (`Deleted: <count>`). | `tests/unit/i18n/test_text.py::test_values_are_never_expanded_again`, `tests/unit/api/test_errors.py::test_ctx_is_read_but_never_sent`, `::test_english_is_byte_identical`, `tests/unit/i18n/test_catalogs.py`, `tests/integration/security/test_i18n_producers.py` |
| **Host text per locale (`LocalizedText`).** A mapping's keys must be built-in locales, so a typo fails at startup; each text passes the checks of a plain string for that option (length, no control or invisible formatting characters and no lone surrogates, now also for `@action` `label` and `confirm`, and from 1.1 for each label of `ModelAdmin.choice_labels`, ADR-0033, which changes only `ChoiceMeta.label`, never a choice's wire value); a mapping without a `default_locale` or `en` text fails at startup, so every locale always has a text. Texts are resolved once at startup per configured locale; the request locale only selects among them. | `tests/unit/i18n/test_labels.py`, `tests/unit/test_localized_options.py`, `tests/unit/test_actions_options.py::test_action_texts_refuse_hidden_characters`, `tests/integration/api/test_i18n_messages.py::test_meta_is_in_the_request_locale`, `tests/unit/test_choice_labels.py`, `tests/integration/api/test_choice_labels.py` |

Not covered: the CSRF and same-origin checks are unchanged and
`Accept-Language` is not a credential; a client can always choose any
configured language for itself.

### T13b. Public branding route (ADR-0026)

Attackers: an anonymous visitor who probes `GET {base_url}/branding/{name}`
(the only route besides login and the admin page with its bundled files
that answers without a session) for other files, uses it to plant a
per-user cookie in a shared cache, or gets a branding file run as a
document; a host value that injects CSS, or a hostile or huge file passed
as a theme file.

| Control | Tests |
|---|---|
| **Fixed map, exact names.** The route exists only with `Admin(theme=...)`. It serves the exact keys of a map built at startup from the validated `Theme` (content-hashed names such as `logo.<16 hex>.png`); every other name, including case variants, traversal and nested paths, is a `404` in the contract format. The bytes were read in `Theme.__init__`, so no request touches the filesystem. `branding` is always a reserved first segment: without a theme every `/branding/...` path is a `404`, never the shell. | `tests/integration/security/test_branding.py::test_anything_else_is_a_404_that_is_never_cached`, `::test_without_a_theme_branding_paths_are_404`, `::test_the_route_exists_only_with_a_theme`, `tests/unit/test_spa.py::test_branding_is_always_reserved`, `tests/compat/test_v0_5_0.py`, `tests/compat/test_v0_6_0.py` |
| **Public by allowlist.** The route enumeration walks every sub-app route, not only `/api/`, with a theme configured; only `POST /api/v1/auth/login` and `GET /branding/{name}` answer without a session (an explicit allowlist), and the only mount is the SPA bundle at `/assets`. | `tests/integration/security/test_auth.py::test_every_route_except_the_public_ones_requires_a_session` |
| **Headers from the middleware.** On a hit the route sets a branding mark and nothing else; `SecurityHeadersMiddleware` then sets `DOWNLOAD_CSP` (sandbox, `default-src 'none'`), keeps `nosniff` with the sniffed content type, and the immutable `Cache-Control` of `/assets` for 200, 206 and 304 only. A `404` is unmarked and stays `no-store`. Branding responses never carry `Vary: Accept-Language` or `Content-Language`. | `tests/integration/security/test_branding.py::test_branding_files_are_served_with_the_download_policy`, `::test_a_revalidation_stays_immutable`, `::test_head_is_answered_too` |
| **No cookies.** One predicate, `_is_public_static`, covers `/assets/` and `/branding/` for `csrf.py` and `headers.py`: no CSRF cookie is issued there (a stateless first visit or a stale token would otherwise get a per-user `Set-Cookie` on a publicly cacheable response), and in session-store mode the session is never resolved there. | `tests/integration/security/test_branding.py::test_no_cookie_in_stateless_mode`, `::test_no_cookie_for_a_signed_in_admin`, `::test_no_cookie_with_a_session_store`, `::test_no_cookie_with_a_session_store_when_signed_in`, `tests/unit/security/test_public_static.py` |
| **No injection through values.** Colors must match `#rgb`/`#rrggbb` and are emitted as lowercase `#rrggbb`; `font_family` matches `[A-Za-z0-9][A-Za-z0-9 _-]{0,63}` and is emitted quoted; `theme.css` sets only `--fs-primary`, `--fs-primary-foreground`, `--fs-ring`, `--fs-font` and one `@font-face`. The shell gets at most two `<link>`s before `</head>` (escaped, relative to `<base href>`): the stylesheet only when the theme sets a color or a font, the icon only with a favicon. The logo URLs go in the JSON config block; no inline style is used, and the CSP is unchanged. The SPA accepts logo URLs only as in-app absolute paths. | `tests/unit/test_theme.py::test_malformed_colors_are_refused`, `::test_font_families_that_are_refused`, `::test_the_stylesheet_sets_only_the_adr_properties`, `tests/unit/test_spa.py::test_the_theme_links_go_last_in_the_head`, `::test_branding_without_a_stylesheet_or_favicon_adds_no_link`, `tests/unit/test_theme.py::test_a_theme_without_tokens_has_no_stylesheet`, `frontend/src/lib/config.test.ts` |
| **Files checked by content.** Each file must be a regular file (checked before opening, then opened non-blocking and checked again on the descriptor, so a FIFO swapped in between never blocks), is read once with a size cap (logo 512 KiB each, favicon 64 KiB, font 1 MiB), and its type comes from its bytes: logos PNG, JPEG, WebP (GIF refused) or SVG (`<?xml` or `<svg` after an optional BOM and whitespace); favicons PNG or ICO; fonts WOFF2 with a well-formed table directory. Unreadable or invalid files fail startup with `ConfigurationError`. | `tests/unit/test_theme.py::test_size_caps`, `::test_other_logo_types_are_refused`, `::test_other_favicon_types_are_refused`, `::test_files_that_are_not_woff2_are_refused`, `::test_a_fifo_is_refused_without_blocking`, `::test_a_file_replaced_after_the_check_is_refused`, `::test_a_fifo_swapped_in_after_the_check_does_not_block` |
| **Readable colors.** `primary` needs 4.5:1 against the light background and `primary_dark` against the dark one (the SPA's own `--fs-background` values, pinned by a test); the error names the ratio, never rounded up. Without `primary_dark` the dark tokens are untouched. | `tests/unit/test_theme.py::test_a_light_primary_with_poor_contrast_is_refused`, `::test_a_dark_primary_with_poor_contrast_is_refused_and_named`, `::test_the_backgrounds_match_index_css`, `::test_without_primary_dark_the_dark_tokens_are_untouched` |

Not covered (documented): an SVG logo is host content, not an upload, and is
allowed as an amendment of ADR-0023 §9; it is shown only as an `<img>`
(scripts never run) and a direct visit gets the sandbox CSP. Its content is
not sanitized. Branding files are public to anyone who can reach the admin
mount, like the SPA bundle.

### T14. Synchronous engines (ADR-0027)

Attackers: an admin (or anyone who can reach login) who starts many slow
requests, or cancels them, to pile up worker threads or host connections
when the host passes a sync `Engine` or `sessionmaker`; host code that keeps
per-request database state (a row-level-security tenant) on pooled
connections; a host `handle_error` listener or error handler that would
get a raw driver cursor from an error.

| Control | Tests |
|---|---|
| **Thread and connection exhaustion.** Each checkout of FastStudio's wrapper takes a slot of one cap per host pool, shared by every wrapper over it: `pool_size + max_overflow` for a `QueuePool`, 32 for an unbounded `QueuePool`, `NullPool`, `StaticPool` (one shared worker thread) and unknown pool classes; `SingletonThreadPool` and `AssertionPool` are refused at startup. Waiting for a slot always ends (a bounded wait: the pool's `timeout` when it is a positive finite number, else 30 s) with `sqlalchemy.exc.TimeoutError`, as an exhausted async pool does. (The session store's `503` for it is pinned over the wrapper as a regression guard, not a supported configuration: the store takes only an `async_sessionmaker`.) A slot is released only by the worker thread itself, after the connection is back in the host pool, never when the awaiting request is cancelled. A worker whose checkout ended waits idle, holding no slot, and is reused by the next checkout; a new worker starts only when none is idle, after exited ones are joined. An idle worker exits after 30 s unused, or when a wrapper over the pool, the host engine or a variant of it is disposed (a listener on the root engine that, in a forked child, touches nothing until the fork reset has run, so a host's own at-fork `dispose(close=False)` hook registered before FastStudio's never waits on a lock a parent thread held), and only tries the lock on its way out, so it never waits on a checkout that is joining it. The cap survives `host.dispose()` (the new pool inherits it, so connections still out from the old one count, also for an `execution_options()` variant first wrapped after the dispose: variants share their root engine's cap state), and a slot handed to a waiter whose event loop closed before taking it is reclaimed. A reused worker must be alive: a forked child (gunicorn `--preload`, Celery prefork) has none of its parent's threads, so `os.register_at_fork` resets every cap state in the child (new locks, no idle, exiting or shared worker, no waiters, `in_use = 0`: in-flight checkouts can never be given back there) and marks the parent's workers stopped, so a stale connection refuses calls instead of hanging; the child calls `host.dispose(close=False)`, as SQLAlchemy documents. So live worker threads (busy, idle or exiting) and checked-out host connections never exceed the cap, also under cancellation (as requests start, inside the host's checkout, and inside a statement) and under churn, and two checkouts in one request time out rather than deadlock. A load test (marked `load`; SQLite and, in CI, PostgreSQL with `psycopg2` and psycopg 3 and MySQL with `pymysql`) runs many concurrent requests over a small pool, checks the peaks, the `TimeoutError` only while the cap is held, and that no thread or host connection is left. | `tests/integration/test_sync_engine_load.py`, `tests/unit/test_sync_engine.py::test_idle_workers_are_reused`, `::test_idle_workers_exit_after_the_idle_timeout`, `::test_a_busy_worker_never_exits_on_the_idle_timeout`, `::test_disposing_the_wrapper_stops_its_idle_workers`, `::test_disposing_the_host_stops_the_idle_workers`, `::test_the_host_dispose_listener_is_added_once_and_holds_no_wrapper`, `::test_disposing_any_variant_of_the_host_stops_the_idle_workers`, `::test_disposing_the_host_during_checkouts_keeps_the_cap`, `::test_a_host_dispose_hook_running_before_the_fork_reset_never_hangs`, `::test_a_dispose_before_the_fork_reset_touches_nothing`, `::test_a_variant_wrapped_after_a_dispose_shares_the_roots_state`, `::test_the_cap_survives_host_dispose_for_a_variant_wrapped_after_it`, `::test_a_variant_without_its_parent_link_is_refused`, `::test_live_threads_never_outnumber_the_cap_under_churn`, `::test_an_idle_worker_never_waits_for_the_lock`, `::test_a_stopped_idle_worker_never_takes_the_lock_again`, `::test_a_retiring_worker_never_needs_the_lock_again`, `tests/integration/security/test_sync_engines.py::test_cancelled_requests_never_exceed_the_cap`, `::test_timed_out_waiters_never_exceed_the_cap`, `::test_a_cap_timeout_in_the_session_store_answers_503`, `tests/unit/test_sync_engine.py::test_cap_and_wait_follow_the_pool_class`, `::test_the_wait_for_a_queue_pool_slot_is_its_timeout`, `::test_pools_without_a_usable_timeout_still_wait_a_bounded_time`, `::test_a_second_checkout_times_out_instead_of_deadlocking`, `::test_cancelling_a_statement_rolls_back_and_returns_the_connection`, `::test_cancelling_during_checkout_returns_the_connection_later`, `::test_a_dropped_connection_is_given_back_by_the_garbage_collector`, `::test_the_cap_survives_host_dispose`, `::test_a_hand_off_to_a_closed_loop_is_reclaimed`, `::test_a_reclaimed_slot_goes_to_the_oldest_waiter`, `::test_a_base_exception_in_a_posted_call_never_stops_the_worker`, `::test_refused_engines`, `::test_a_forked_child_checks_out_on_its_own_threads`, `::test_checkouts_in_flight_at_a_fork_free_their_slots_in_the_child`, `::test_dead_idle_workers_are_never_reused`, `::test_a_dead_shared_worker_is_replaced`, `::test_the_fork_reset_forgets_the_parents_threads_and_checkouts`, the worker-thread leak guard in `tests/conftest.py` |
| **A connection serving another checkout.** Once a wrapper connection is closed, it is (or soon is) back in the host pool, possibly serving another request. Every driver call runs on the connection's worker thread and is refused once the connection is closed. No driver object reaches host or user code through the public surface (results, attributes, exceptions, tracebacks, and FastStudio's own debug log records, which carry an error's type and code lines only, never the exception object or its message); the proxies keep theirs in private slots (underscore names, not an API) and touch them only on the worker. Forwarded driver attributes and methods return only data, checked on the worker (a refused value never leaves it; driver methods are called there by name); `execute`/`executemany` on the connection return wrapped cursors, and a cursor's `connection` is the wrapped connection; psycopg's `connection.info` is a read-only view exposing only `transaction_status` (what SQLAlchemy's psycopg dialect reads), checked to be data, with writes refused; methods known to return driver objects (`executescript`, `iterdump`, `backup`, ...) are refused before they run, and any other driver object is refused when returned. Errors raised on the worker are sanitized there: their traceback is cut (worker frames hold the driver cursor in their locals; it is logged first at debug level, frames only), and an exception holding a driver object (`psycopg2.Error.cursor`, psycopg 3's result and connection), or whose cause or context does, is replaced by a copy without it that keeps the class, message and SQLSTATE/`pgcode`/errno, so SQLAlchemy's mapping and FastStudio's driver-neutral codes still work; one that cannot be copied clean becomes an error of its nearest buildable class carrying the message. A host `handle_error` listener sees the sanitized error. A connection SQLAlchemy invalidates (a disconnect, an explicit `invalidate()`) is invalidated in the host pool too, so the host never reuses a broken connection; a cancelled one is returned and reset (rolled back) by the host pool. On every give-back path (close, cancellation at any phase, garbage collection) the worker always rolls back first, whatever the host's `pool_reset_on_return` (SQLAlchemy skips its rollback on terminate, and `pool_reset_on_return=None` skips the pool's), so a cancelled admin write that was flushed but not committed (the post-write visibility check of ADR-0014 §5, the fail-closed audit of ADR-0016 §4) never reaches the host's next `commit()` and holds no locks; it then puts back driver attributes written through the wrapper, and restores the settings the wrapper changed through `execution_options` (isolation level, PostgreSQL read-only/deferrable) to the host's defaults, since SQLAlchemy skips that reset when it terminates a connection; a connection whose rollback or reset fails in any way (even a `BaseException`) is invalidated, never returned. A worker drops each call once run, so a dropped connection is never kept alive by its own worker and its finalizer gives it back. Without this a cancelled request on an AUTOCOMMIT variant would leave the host's own connection in autocommit, so the host's `rollback()` would undo nothing. A worker never stops on an error, even a `BaseException`, in a call posted without waiting, so a shared `StaticPool` worker keeps serving. | `tests/unit/test_sync_engine.py::test_driver_objects_never_escape`, `::test_connection_info_is_a_read_only_data_proxy`, `::test_connection_info_refuses_a_driver_object`, `tests/integration/test_sync_engine_servers.py`, `tests/unit/test_sync_engine.py::test_a_closed_connection_refuses_further_calls`, `::test_an_invalidated_connection_is_invalidated_in_the_host_pool`, `::test_a_disconnect_invalidates_the_host_connection`, `::test_cancelling_a_statement_rolls_back_and_returns_the_connection`, `::test_a_cancelled_request_never_leaks_its_isolation_level`, `::test_a_cancelled_per_connection_isolation_level_is_restored`, `::test_a_failed_isolation_reset_invalidates_the_host_connection`, `::test_a_cancelled_write_never_reaches_a_host_pool_without_reset`, `::test_a_dropped_connection_is_rolled_back_without_host_reset`, `::test_a_cancelled_checkout_is_rolled_back_without_host_reset`, `::test_a_failed_give_back_rollback_invalidates`, `::test_raw_driver_attribute_writes_are_undone_at_give_back`, `::test_a_base_exception_in_a_posted_call_never_stops_the_worker`, `::test_driver_errors_reach_the_caller_without_driver_objects`, `::test_tracebacks_of_driver_errors_hold_no_driver_objects`, `::test_a_refused_driver_object_never_reaches_the_event_loop`, `::test_sanitizing_keeps_plain_errors_and_cuts_unsafe_ones`, `::test_sanitizing_falls_back_to_plain_errors`, `::test_an_error_that_cannot_be_sanitized_is_replaced`, `::test_worker_tracebacks_are_logged_at_debug_level_without_values`, `::test_driver_methods_stay_on_the_worker`, `tests/integration/test_sync_engine_servers.py::test_driver_errors_keep_their_class_and_codes_but_no_driver_objects`, `::test_lock_conflicts_keep_their_codes`, `::test_postgres_errors_from_execute_and_server_side_fetches_hold_no_cursor` (named-cursor fetch included) |
| **Per-request database state in `begin` (or a committed `checkout`), never `connect`.** Every call handed to a worker runs in a copy of the awaiting request's context, so a host pool `checkout` event sees the request's context variables. A connection dropped without being closed goes back in its checkout's context, never in that of whatever request triggered garbage collection. A `connect` event runs once per new DBAPI connection, in whichever request opened it, and the connection is then reused by other requests: state set there from a context variable (such as `SET app.tenant_id` for PostgreSQL row-level security) would leak into other tenants' requests. Hosts must set it transaction-locally in a `begin` event (recommended), or in a `checkout` event that clears it when there is no tenant and commits it: psycopg runs the listener's `SET` inside a transaction, and PostgreSQL undoes it if that transaction rolls back, which would bring back the previous request's tenant for the request's next transaction (docs/sync-engines.md, docs/configuration.md; both documented listeners are tested on PostgreSQL with `psycopg2` and psycopg 3, including a rolled-back first transaction, each request seeing only its own tenant; the `begin` variant needs a real transaction, not `AUTOCOMMIT`, and per-request state needs a pool that gives each checkout its own connection, not `StaticPool`). Workers are reused across requests, so state kept in `threading.local` (or a thread-scoped `scoped_session`) by host pool-event code is seen by the next request on that thread: such code must keep per-request state in context variables, never in thread-locals (docs/configuration.md; a documented host obligation, no FastStudio control). | `tests/integration/security/test_sync_engines.py::test_checkout_events_see_the_requests_context`, `tests/integration/test_sync_engine_servers.py::test_the_documented_tenant_listeners_never_show_another_requests_tenant`, `::test_the_begin_listener_leaves_nothing_on_the_connection`, `tests/unit/test_sync_engine.py::test_worker_calls_run_in_the_callers_context`, `::test_a_dropped_connection_goes_back_in_its_checkout_context` |

The wrapper sits below SQLAlchemy's compiler, so T4's allowlists, bound
parameters and caps are unchanged. The host engine's `hide_parameters`
carries over, keeping bound values out of error text and logs
(`tests/unit/test_sync_engine.py::test_hide_parameters_keeps_bound_values_out_of_errors`),
and so do engine-level `execution_options` such as `schema_translate_map`
(`::test_engine_execution_options_carry_over`). The host's engine
connection events (`before_cursor_execute`, ...) fire for admin queries
(M60), so host listeners, which are host code, see the admin's statements
and bound parameters (password hashes, tokens); parameters are hidden from
SQLAlchemy's own logs and errors only when the host sets
`hide_parameters`. Listeners receive wrapped connections and cursors, never
driver objects (a `handle_error` listener gets the sanitized error), and a failing listener still lets the connection go back
(`::test_a_failing_listener_never_leaks_the_slot_or_connection`,
`::test_listeners_see_the_request_context_and_only_wrapped_objects`). Without
an `OptionEngine` that shares the host's listeners, sync engines are refused
rather than run without them
(`::test_without_option_engines_sync_engines_are_refused`).

### T15. Public deployments (ADR-0031)

Attackers: anyone on the internet, when the admin is reachable publicly (a
live demo, an admin exposed to partners, a small shared host), including
people who sign in with a shared account whose credentials are published.
Each control below is opt-in and off by default, enforced on the server
(the SPA only reflects it), and refuses through the existing error format
with a new, additive `code` (the rate limits reuse `rate_limited` and
`service_unavailable`).

| Control | Tests |
|---|---|
| **The sign-in notice is public text** (`Admin(login_notice=...)`, ADR-0031 §1). Anyone who can load the sign-in page reads it: the docs say never to put secrets in it (demo credentials for a read-only demo are the host's choice). Each text is checked at startup: 1 to 500 characters, no control characters other than `\n`, no format characters (bidi controls, zero-width characters, the BOM, tag characters) and no surrogates; a mapping follows the localized-label rules (built-in locales, a text for `default_locale` or `en`). It reaches the page only through the JSON config block (`<`, `>`, `&` and non-ASCII escaped; the key is absent without a notice) and the SPA renders it as a text node, never as markup, with no clickable links. The CSP is unchanged. | `tests/unit/test_login_notice.py` |
| **Protected accounts** (`protected_usernames=` on both backends, `FlagAccountGuard(protected=)`, or an `AccountGuard.protected_accounts`, ADR-0031 §2). A visitor signed in with a shared account cannot change its password, end its sessions for everyone ("sign out everywhere"), edit or delete it, or change its links. FastStudio answers `409 protected_account` (it raises the refusal itself; `RefusalCode` stays closed) for: any update of the account's row (fields, flags, groups, direct permissions); its delete, and a `delete_selected` that selects it (the whole request, before anything is deleted); any create, update or delete of another model that adds or removes a many-to-many link to it, from either side (a group's `users` field, deleting a group or permission it is linked to, which drops the link rows); setting its password; signed in as it, `POST /auth/password` and `POST /auth/sign-out-everywhere`; and a custom action whose statements add, remove or repoint such a link. While a custom action runs, every `INSERT`, `UPDATE` and `DELETE` construct on the action session's connections (those of the action's model and of every link table owner, plus any the session begins meanwhile) passes a `before_execute` listener, so ORM flushes (collections from either side and with or without a backref, cascades and delete-orphan, association-class rows of any class or registry, many-to-one relationships, unloaded or expired old values), ORM-enabled and legacy bulk operations and Core statements are all followed. Link tables are the `secondary` tables of relationships whose target or owner the guard covers, found once per `Admin` as `Table` objects; statements are matched by table name. An `INSERT` names the account values of every row (values and parameters, executemany included); an `UPDATE` or `DELETE` names those of every row it matches, read before it runs on the same connection with the same parameters (`SELECT ... FOR UPDATE`), plus the values an `UPDATE` sets. All are refused after the host code and before the visibility re-check, in one guard call, all rolled back. A `DELETE` on a table a link table references with `ON DELETE CASCADE`, `SET NULL` or `SET DEFAULT` names the accounts of the link rows the database removes with it (read through the link joined on the statement's `WHERE`, as the write path does). The listener is attached once per connection (also when the session begins it again) and always removed, whatever the action raised. A statement touching a link table or a table a link cascades from (as its target, in a `FROM`, a subquery or a `SET` key, or through an alias; matched by table name, case-insensitively and whatever the schema) is analysed only in plain form: one `INSERT`, `UPDATE` or `DELETE` on the registered `Table` itself, setting columns of that table only. Another `Table` object for a watched table (reflected into another `MetaData`, or declared twice) fails closed. Aliases, prefixes such as `OR REPLACE`, CTEs and other nested DML, multi-table `SET`, `INSERT ... FROM SELECT` and upserts are a logged `500` (fail closed), as are a SQL expression as a value, an account value left to a default or an `onupdate`, parameters given with a multi-row `VALUES`, and an account with a composite key. Other tables read in a plain statement's `WHERE` stay allowed. A parameter named after an account column is checked as well as a literal value, since it overrides the literal. An `INSERT` or `UPDATE` on a link or cascading table whose model declares SQLite `ON CONFLICT REPLACE` (`sqlite_on_conflict*="REPLACE"` on a constraint or column) fails closed, as it may delete rows. An `UPDATE` or `DELETE` on a link table that changes another number of rows than its pre-read matched (a volatile `WHERE` such as `random()`, or a `WHERE` join that repeats rows) fails closed where the driver reports a reliable row count. The pre-read uses the statement's `schema_translate_map`. The listener is only active while a guard can protect someone: without such a guard nothing is listened to. Writes check the **stored** state before anything changes (creates and updates after the escalation rules; deletes before their links are removed), so renaming a protected account out of the list is itself refused. The password and session routes check after every permission, scope and visibility check, so a `409` reveals nothing an earlier `403` or `404` would hide. Names compare through `normalize_username` (NFKC, then case-folded): a spelling the database's collation treats as different but that normalizes the same is protected too, the safe direction. The guard member is called once per check with every id the request touches (never once per row), must be a coroutine function (else startup fails), and fails closed: an exception or an answer that is not a collection of `str` is a logged `500` with nothing written; only ids it returns and that were asked count (`FlagAccountGuard` maps each parsed key back to every spelling asked, so an upper-case UUID id is found, and a loaded row whose key matches no asked id, as under a case-insensitive collation, fails closed). Once a guard can protect anyone, `/meta` asks it about every signed-in user, so a failing guard makes the whole SPA answer `500`. `/meta` reports `change_password` and `sign_out_everywhere` as false for a protected signed-in account, and its rows carry `account_protected: true` (both only reflect the server's refusals). | `tests/integration/security/test_protected_accounts.py` (every route, allowed and refused; both sides of a many-to-many link; `delete_selected`; custom actions: every write path to a link table (collections, deletes, database cascades, delete-orphan, association classes in any registry, many-to-one relationships, expired old values, ORM and legacy bulk, Core statements), forms it cannot analyse (aliases, prefixes), composite keys, other engines; ids in another spelling; fail-closed answers; one call per request), `tests/integration/security/test_protected_accounts_contrib.py` (groups, permissions, the reverse side, group-permission edits allowed), `tests/unit/auth/test_protected_accounts.py` (options, normalization, the predicate's single query, startup checks), `tests/unit/test_action_links.py` (the plain-form allowlist, aliases, prefixes, CTEs, multi-table `SET`, other `Table` objects of a watched name, `ON CONFLICT REPLACE` tables, volatile `WHERE` counts, schema translation, `INSERT OR REPLACE` with a real cascade, parameters overriding literals) |
| **Write and export rate limits** (`Admin(write_rate_limiter=, export_rate_limiter=)`, ADR-0031 §3, off by default). A FastAPI dependency on each route, not path matching, so no path spelling avoids it: one write budget for create, update, delete, actions (`delete_selected` included), uploads and set-password, and one export budget for `GET /models/{identity}/export`. It runs right after `current_user` and before the permissions are resolved: one `hit` per request, after the session and CSRF checks (an unauthenticated request is a `401` and one failing CSRF a `403`, neither counted) and before any of the route's own database work, so a refused request costs only the session's user lookup. A route test enumerates the mounted routes and fails if an unsafe model route lacks the write limit, if it is not directly after authentication, or if any other route carries a limit. Over the limit: `429 rate_limited` with `Retry-After`; a limiter whose backend is down (`RateLimiterUnavailable`) is a `503 service_unavailable`, logged without the key or the error text: the check fails closed. Keys are `write:<client>` and `export:<client>`, where the client is `request.client.host` normalized with `ipaddress`: an IPv4-mapped IPv6 address is unwrapped to IPv4, a zone id is dropped, IPv4 is keyed per address (/32) and IPv6 per /64 (one host usually holds a whole /64, so rotating addresses inside it gains nothing); a value that is not an IP address is used as it is, and a request without `request.client` falls into one shared `unknown` bucket. `RedisRateLimiter` shares both budgets across workers with HMAC-hashed keys (T2). | `tests/integration/security/test_write_export_limits.py` (every route: `429` with `Retry-After`, `503`, one hit under its key, nothing counted without a session, with a failing CSRF check or an ended session; off by default; the route enumeration; mapped addresses and /64 buckets end to end), `tests/unit/security/test_limit_keys.py` (normalization), `tests/integration/contrib/test_redis.py` (two servers share each budget; an unreachable Redis is a `503`) |
| **Upload quota** (`LocalStorage(quota_bytes=...)`, ADR-0031 §4, off by default). A visitor cannot fill the disk through uploads: the total size of the files under the root, files being written included, never passes the quota. Each incoming chunk is cut into pieces of at most 64 KiB whatever the ASGI server delivers, and each piece is reserved in the ledger `root/.faststudio-usage` before it is written; a reservation over the quota stops the save, removes its temporary file and answers `507 storage_full` (mapped before the `StorageUnavailable` `503`; a host storage may raise `StorageFull` for its own quota). What a failed or cancelled save reserved is given back before the save ends: the give-back is not detached from the save, a cancelled save waits for it (a repeated cancellation does not cut the wait short; the wait is bounded per waiter, queued behind the in-process lock with up to the 2-second lock retry for each waiter, plus a rescan) and then re-raises the cancellation; an error the give-back raises after a cancellation is logged by exception type only. If the event loop is torn down while a give-back still waits for the in-process lock, its bytes stay counted (an over-count, the safe direction) until a rescan; a reservation that arrives after its save was given back is dropped, and one still being written when the give-back starts is waited for and taken back. Every worker-thread call that uses one of the save's descriptors (the temporary file's open, each write, `fsync`, and the commit's rename on the directory descriptor) is waited for before the descriptor is closed, as without a quota (`_in_thread`, GHSA-5mxm-5x9j-5x2q); a temporary file opened after a cancellation is closed and removed, and its reservation given back. Deletes through `Storage.delete` (replacing or clearing a file, deleting a record, `pruneuploads`) lower the usage by the `lstat` size of a regular file they removed, never below 0. **The lock:** reservations, give-backs and deletes take an `asyncio.Lock` in the process and `flock(LOCK_EX \| LOCK_NB)` on `root/.faststudio-quota.lock` across processes, retried for at most 2 seconds; then an upload answers `503 service_unavailable`, a give-back leaves its bytes counted (an over-count) and a delete removes nothing (logged; `pruneuploads` reports it); the commit (the rename into place) takes `flock` and the in-process thread lock only; the lock is held for one read, add and write (the commit: one rename), never while bytes move, so a stalled upload blocks nobody and no thread waits on `flock` without bound. **Filesystem trust:** both control files are opened relative to the root's descriptor with `O_NOFOLLOW` and `O_NONBLOCK` and used only if they are regular files, so a planted link, directory or FIFO fails closed (`503`) and nothing outside the root is read, written or created; the lock file is created exclusively (`O_EXCL`), retried a bounded number of times while processes race to create it. The rename of a finished upload into place also runs under `flock`, so a rescan in another process never lists a directory halfway through it. In the process, the event loop never waits for a lock that a worker thread holds across file I/O: reservations are registered under a separate lock that is never held across I/O. The ledger is replaced atomically (a temporary `.faststudio-usage.tmp-*`, `fsync`, `rename`). A missing ledger, or one that is not a plain decimal number of at most 20 digits (empty, negative, non-integer, non-ASCII digits, too long), is rebuilt by a rescan under the lock and never read as 0: the rescan walks the root through directory descriptors, counts regular files by `lstat`, follows no link, skips the root-level `.faststudio-*` control files, and replaces this process's own temporary files by their reservations. It descends at most 64 directories: a deeper tree fails closed (`503`), never under-counted and never an unbounded walk. The quota needs `fcntl` and directory-relative opens: elsewhere (Windows) `quota_bytes` is a `ConfigurationError`, never a silent per-process count. Without a quota no control file is created. | `tests/unit/security/test_upload_quota_integrity.py` (planted links, dangling links, directories and FIFOs at both names; atomic writes; unwritable and unreadable ledgers; every unusable ledger form rebuilt, never 0; the rescan's `lstat`, links, control files and vanishing entries; a busy lock refused after the bounded retry, taken when freed, and a reservation cancelled while waiting; the create race; `flock` failing; the commit and give-back races; several processes racing without a rescan never pass the quota, and the one-piece bound after a rescan), `tests/unit/test_upload_quota.py` (options, `fcntl` missing, 64 KiB pieces, a stalled upload not blocking others, cancellation and failures giving back, deletes and the floor at 0, own reservations in a rescan, `keys()` skipping control files, no files without a quota), `tests/integration/security/test_upload_quota.py` (`507` and its message in every locale, a host storage's `StorageFull`, `503` on a busy lock, pieces through the route, a replaced file lowering the usage), `tests/integration/cli/test_cli_uploads.py::test_pruning_lowers_the_quota_usage`, `tests/unit/security/test_storage_descriptors.py` (every descriptor case with the quota on as well; a save cancelled during its reservation or its give-back, and a cancelled delete, end only once the ledger is exact, with no reservation or temporary file left) |

Limits of protected accounts (documented in docs/auth.md):

- **The CLI is not refused.** `faststudio changepassword` (and the other
  commands) run by the operator on the server are the recovery path
  (`tests/integration/cli/test_cli.py::test_changepassword_of_a_protected_account`).
- **Group permissions are not refused.** Editing the permissions of a group
  a protected account belongs to stays allowed: what a group grants is a
  permission question (ADR-0011), so a deployment with shared accounts gives
  them no group permissions they should not use.
- **Signing in and signing out** of the current session stay allowed.
- **A delete reveals a linked protected account.** Deleting a record linked
  to a protected account is refused even when that account is outside the
  acting admin's row-level visibility (ADR-0014), so the `409` tells that
  some protected account is linked; it names none. This is the same residual
  as T9's dependents check (`409` while hidden rows still reference a
  record).
- **Writes the statement watch cannot see.** In custom actions, textual
  SQL (`text()`, `exec_driver_sql()`), statements on another connection or
  engine than the action's session, and what the database does beyond a link
  table's own `ON DELETE` foreign keys (triggers, `ON UPDATE CASCADE`,
  cascades through another table, SQLite `ON CONFLICT REPLACE` present
  only in the database's DDL and not declared in the model) are not
  followed (docs/auth.md). Nor is a volatile `WHERE` matching as many other
  rows as its pre-read, a row count the driver does not report reliably
  (`RETURNING` on SQLite, `executemany` without a reliable multi-row
  count), or a volatile `WHERE` on a `DELETE` whose rows cascade to a link
  table (the cascade pre-read is not counted). Link tables are found from
  the registries of the registered models and the targets of their
  relationships; a relationship defined only on a class none of them reach
  does not declare a link table. Between the read of an `UPDATE` or
  `DELETE` and the statement itself, a row another transaction inserts and
  commits can be matched without being read (a phantom under
  `READ COMMITTED`).

Limits of the write and export rate limits (documented in
docs/configuration.md):

- **Proxies.** The client is `request.client.host`, as for sign-in (T2).
  Behind a reverse proxy without trusted proxy headers every visitor is the
  proxy, so one visitor can spend everyone's budget. A host that trusts
  proxy headers from anywhere lets a client pick its own key, and so its
  own budget.
- **Shared addresses.** Clients behind one NAT or carrier-grade NAT, and
  the hosts of one IPv6 /64, share a budget: one of them can use it up for
  the others. Requests without a client address (for example a server on a
  Unix socket without proxy headers) all share the `unknown` bucket.
- **Many addresses.** An attacker with many IPv4 addresses or many IPv6
  /64s gets a budget for each; the limits slow abuse from one network, they
  do not cap the total.
- **Per process.** `InMemoryRateLimiter` counts per worker; several workers
  need a shared limiter.
- **Budget spent by refused requests.** A request refused after the check
  (`403`, `404`, `409`, `422`) has used the budget, and one admin can spend
  the budget of every admin at the same address.

Limits of the upload quota (documented in docs/configuration.md):

- **Trust in the filesystem.** The quota trusts the root: anyone who can
  write there (the app's own user) can edit or delete the ledger. Deleting
  it only forces a rescan; writing a smaller number lets uploads pass the
  quota until the next rescan. Keep the root private to the app's user, as
  for the files themselves (T12 above).
- **One host.** `flock` coordinates processes on one host. Several hosts
  sharing one network filesystem are not supported: `flock` there is
  unreliable, and each host could pass the quota. A filesystem where
  `flock` fails outright answers `503`. Many concurrent uploads can
  exceed the 2-second lock retry and answer `503` on any filesystem, most
  of all on a network filesystem, where the serialized count updates are
  slowest (fail closed; docs/performance.md "Upload quota").
- **The rescan bound.** A rescan adds this process's open reservations but
  counts another process's upload by its bytes on disk, so right after a
  rescan the usage can be under by at most one 64 KiB piece per upload in
  flight in another process, until the next rescan. Rescans happen only
  when the ledger is missing or unusable.
- **Over-counting.** Files removed outside FastStudio, and temporary files
  a crash leaves behind, keep counting until the next rescan (delete the
  ledger to force one); a give-back that cannot take the lock is left
  counted too. Each of these is the safe direction: uploads are refused
  early, never let through.
- **Slow uploads.** A slow or stalled upload holds what it reserved until
  it ends or times out. Upload slots are per worker process
  (`AccountSlots`), so one account holds at most the largest `max_bytes`
  per worker at a time, and many accounts can hold more between them. A
  public deployment sets a request body timeout at its proxy
  (configuration.md, "Deploying with uploads").
- **Running without the quota.** A `LocalStorage` without `quota_bytes`
  (an earlier run, or another writer on the same root) never updates the
  ledger, so after the quota is turned off and on again the ledger is short
  by what was written meanwhile. Delete the ledger after any run without
  the quota: that forces a rescan. FastStudio does not detect this, because
  a storage without a quota touches no file under the root but its own
  uploads (1.0 behaviour).
- **Deep trees.** The rescan descends at most 64 directories; a deeper tree
  under the root fails it closed (`503`) instead of exhausting the stack.
- **Concurrent uploads near the quota** reserve piece by piece, so several
  large uploads can each be refused when together they would pass the
  quota, even if one of them alone would fit.

## Known limitations

- A repeated session or CSRF cookie is refused (T3). Besides a sibling
  subdomain planting one, this happens when an old cookie for a previous
  mount path is still in the browser: after changing `base_url` or a proxy
  prefix, admins may need to clear the site's cookies. FastStudio logs a
  warning naming the cookie.
- **Undeclared permission links.** The association-class refusal (T9)
  sees only `ForeignKey`s declared in the SQLAlchemy metadata on key
  columns. A surrogate-key association class (an `id` key plus foreign keys
  to user and group), a foreign key on a non-key column, or a foreign key
  that exists only in the database is accepted, as before v0.4. Hosts must
  declare in the `PermissionSchema` every user, group or permission link
  their permission backend reads, and must not register other models over
  those links.
- **Composite-key audit visibility on MySQL.** Scoped audit visibility
  compares each key part's bytes (`CAST AS BINARY`) with the UTF-8 audit
  key. A key column in a character set other than `utf8mb4`/`utf8mb3` can
  make its non-ASCII keys miss, so those events stay hidden from scoped
  admins (fail closed, ADR-0020 §6).
- **Same-origin exposure.** The session cookie is scoped to `base_url`, but
  a cookie path is not a security boundary: script running anywhere on the
  host's origin (an XSS in the host app) can read admin data with a
  same-origin `fetch`. Writes stay protected (the session-bound CSRF token is
  not readable from there). If the host serves untrusted or user-generated
  content, mount the admin on its own subdomain.

- **Without a session store, logout only clears the browser's cookie.** With
  `session_store` (ADR-0017) logout and the other revocation triggers end
  copies of a cookie too; the rest of this item is about the default
  stateless cookies. Sessions are stateless signed
  cookies (ADR-0004): the server keeps no session list, so signing out cannot
  invalidate a copy of the cookie. A copied or stolen session cookie stays
  valid until `session_max_age` after sign-in (default 8 hours; absolute)
  unless the user's password or active/admin flags change, or the user
  signs out everywhere, each of which changes `auth_version` and revokes
  every session of that user (a custom backend revokes sessions when its
  own `auth_version` changes). With `session_idle_timeout`, a cookie that
  is left unused also expires; one that an attacker keeps using does not,
  until `session_max_age` or "sign out everywhere". Mitigations: `HttpOnly`
  and `Secure` cookies, a short `session_max_age`, an idle timeout, "sign
  out everywhere" (backends with `session_revocation`), changing the
  password after a suspected leak, and rotating `FASTSTUDIO_SECRET_KEY`,
  which signs everyone out at once.
- Without a permission backend every admin can access every registered
  model. Row-level rules need `visible_rows`; object-level permission hooks
  alone do not filter lists or choices (T9).
- The account-safety guard (ADR-0009) only covers writes through the admin
  API, with `ModelUserBackend` or a backend that provides the
  `account_guard` capability (for example `FlagAccountGuard`). Host code, direct database
  changes, and database-only `ON DELETE CASCADE` foreign keys from other
  tables (no ORM relationship, so the delete check cannot see them) can still
  remove the last admin; recover with `restore_admin.py`
  (docs/getting-started.md).
- After a successful commit, the response is built from a fresh read of the
  row. If that read fails (the row was deleted right after the commit, or a
  SQLite writer holds the lock past the busy timeout), the client gets an
  error although the write was saved.
- The audit log (ADR-0016, `Admin(audit_log=...)`) is off by default; it
  does not attribute Core statements or an action's changes outside its
  selection, and database administrators can edit its rows (T10). It
  follows `visible_rows`, not object-level view hooks, and its many-to-many
  keys follow the acting admin's scope (keys, never values).
- Server-side sessions (ADR-0017): `InMemorySessionStore` is per process
  (one worker only); `RedisSessionStore` does not support Redis Cluster; a
  store outage makes signed-in requests answer `503`. Shared limiters and
  sessions in Redis need `maxmemory-policy noeviction`: eviction would reset
  login limits and sign admins out (ADR-0018).
- Field adapters (ADR-0019): search and sorting on an adapted field compare
  stored values (an encrypted column cannot be searched meaningfully), and
  an adapter that decrypts values puts plain text in the audit log unless
  the field is in `audit_redact`.
- The foreign-key existence check on writes queries the referenced table even
  when its model is not registered, so an admin can learn whether a given key
  exists there (the database constraint would reveal the same via 409).
- Deletes are refused while an ORM relationship the delete would touch has
  related rows (one-to-many, many-to-many, or many-to-one with a `delete`
  cascade); hosts that rely on ORM cascades must remove related rows first
  (or use database-level `ON DELETE` rules). Rows inserted concurrently
  between that check and the delete can still be nulled or deleted by the
  ORM (a database foreign key alone does not stop the ORM's own `UPDATE ...
  SET fk = NULL`); only `passive_deletes=True` together with a database
  foreign key or `ON DELETE` rule leaves it to the database.
- Host-side logging of SQLAlchemy errors (e.g. `echo=True` or host exception
  handlers after ADR-0008 propagation) may include parameters; create the
  engine with `hide_parameters=True` in production.
- Read-API cost for authenticated admins: deep pages use `OFFSET`, capped
  below `max_list_offset` rows (default 10 000; configurable up to
  10 000 000), every list runs a `COUNT(*)`, contains
  search (`%q%`) always scans, and sorting on unindexed `list_display`
  columns is slow on large tables; text and JSON columns in `list_display` are
  returned whole. Index sortable/searchable columns and keep `list_display`
  lean for big tables.
- Secret strength checks are heuristics: a hand-chosen passphrase of 43+
  characters that avoids placeholder words and sequences can still pass. Documentation tells
  users to generate keys with `secrets.token_urlsafe(48)`.
- `AuthBackend` validation at startup checks shape (instance, async methods),
  not behaviour; a custom backend that leaks timing or returns users it should
  not is out of FastStudio's control.
