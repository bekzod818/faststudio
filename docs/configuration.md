# Configuration

`app` is the only positional argument to `faststudio.Admin`; all other options
are keyword-only. Every option is validated at startup: a wrong value or type
raises `faststudio.ConfigurationError`. Environment variables use the
`FASTSTUDIO_` prefix.

| Option | Type | Default | Env var | Description |
|---|---|---|---|---|
| `app` | `FastAPI` | required | – | Host application to mount on. |
| `engine` | `AsyncEngine \| Engine` | – | – | An async engine, or a sync one ([Synchronous engines](#synchronous-engines)); FastStudio creates its own `async_sessionmaker`. |
| `session_maker` | `async_sessionmaker[Any] \| sessionmaker[Any]` | – | – | Use instead of `engine` to share your session factory: an `async_sessionmaker` is used as it is, a sync `sessionmaker` is wrapped ([Synchronous engines](#synchronous-engines)). Exactly one is required. |
| `auth_backend` | `AuthBackend` | required | – | An *instance* with async `authenticate()` and `get_user()`, e.g. `ModelUserBackend(User)`. |
| `secret_key` | `str` | env | `FASTSTUDIO_SECRET_KEY` | Signs sessions and CSRF tokens. ≥ 32 characters, random; weak or placeholder values fail startup. |
| `title` | `LocalizedText` | `"FastStudio"` | – | UI title, 1–100 characters (surrounding whitespace stripped). A mapping gives one title per locale (see [Localized text](#localized-text)); `Admin.title` is the `default_locale` text. |
| `base_url` | `str` | `"/admin"` | – | Mount path such as `/admin` or `/back-office/studio`. Segments may use letters, digits, `.`, `_`, `~`, `-`; a trailing `/` is removed. `/`, empty or dot segments, queries, fragments and percent-encoding are rejected. |
| `session_max_age` | `int` (seconds) or `timedelta` | 8 h | – | Absolute session lifetime; at least 60 seconds. |
| `session_idle_timeout` | `int` (seconds), `timedelta` or `None` | `None` (off) | – | Also end a session after this long without a request; 60 seconds up to `session_max_age`. See [Sessions](#sessions). |
| `secure_cookies` | `bool` | `True` | – | `Secure` cookie flag. Browsers accept secure cookies on `http://localhost`, so keep this on for local dev too. `False` logs a warning at startup. |
| `max_page_size` | `int` | `100` | – | Hard cap for list requests and `ModelAdmin.page_size`; 1–1000. |
| `max_list_offset` | `int` | `10_000` | – | Lists and relation pickers never skip this many rows or more; see [Deep pagination](#deep-pagination). 1–10 000 000. |
| `max_action_keys` | `int \| None` | `min(100, max_page_size)` | – | Most records one action may select (ADR-0015); 1 to `max_page_size`. |
| `max_export_rows` | `int` | `10000` | – | Most rows one export may hold (ADR-0022); 1 to 1,000,000. A larger export is refused (`422 export_too_large`). |
| `audit_log` | `AuditSink \| None` | `None` | – | Records who changed what (ADR-0016; see [auth.md, "Audit log"](auth.md#audit-log)). While the sink fails, data changes fail with `500` and are rolled back; sign-in and sign-out events are only logged. |
| `session_store` | `SessionStore \| None` | `None` | – | Keep sessions on the server (ADR-0017; see [auth.md, "Server-side sessions"](auth.md#server-side-sessions)): logout, sign out everywhere and password changes also end copies of a cookie. Turning it on signs everyone out once; while the store is unreachable the admin answers `503`. |
| `field_adapters` | `Sequence[FieldAdapter]` | `()` | – | `faststudio.fields.FieldAdapter`s that make other column types (encrypted strings, money, `Time` with `fields.TIME`) editable as built-in field types (ADR-0019; see ["Field adapters and widgets"](#field-adapters-and-widgets)). Never applied to key columns. |
| `storage` | `Storage \| None` | `None` | – | Where files of `ModelAdmin.uploads` fields are kept, e.g. `faststudio.storage.LocalStorage("/srv/uploads")` (ADR-0023), optionally with a total size (`quota_bytes=`, see [Upload quota](#upload-quota)). Needed by any model with uploads; one storage root per admin. |
| `dashboard` | `Sequence[Metric \| RecentRecords \| Chart]` | `()` | – | Widgets on the home page, at most 24, from `faststudio.dashboard` (ADR-0024; see [Dashboard](#dashboard)). Each widget's fields are checked by the `register()` call of its model. |
| `locales` | `Sequence[str]` | `("en",)` | – | UI and API languages (ADR-0025), from `"en"`, `"uz"` (Uzbek, Latin script) and `"ru"`, as a tuple such as `("en", "ru")`; a bare string, duplicates and other codes are refused. Each request uses the best match for its `Accept-Language` header (the SPA sends the user's choice). With more than one locale, responses carry `Vary: Accept-Language` and `Content-Language`. A request for `uz-Cyrl` gets the Latin-script `uz` catalog until a Cyrillic one ships. A client that refuses every configured locale with `q=0` still gets `default_locale`. See [i18n.md](i18n.md). |
| `default_locale` | `str \| None` | `None` | – | The locale used when no configured locale matches; one of `locales`. `None` means the first entry. Exports and `Admin.title` always use it. |
| `login_notice` | `LocalizedText \| None` | `None` | – | Plain text shown above the sign-in form (ADR-0031 §1): demo credentials, "data resets every 30 minutes", a legal notice. A str or a mapping of locale to text (see [Localized text](#localized-text)); each text is 1–500 characters after stripping surrounding whitespace. Line breaks are kept; other control characters, invisible formatting characters (bidi controls, zero-width characters, the BOM, tag characters) and lone surrogates fail startup. The SPA renders it as a text node with `white-space: pre-line`: never as markup, and links are not made clickable; the CSP is unchanged. **It is public**: anyone who can load the sign-in page reads it, so never put secrets in it. `None` shows nothing. |
| `theme` | `Theme \| None` | `None` | – | The admin's primary color (light and dark), logo, favicon and font, a `faststudio.theme.Theme` (ADR-0026). Colors need 4.5:1 contrast against the admin's backgrounds; file types come from the content (logo PNG, JPEG, WebP or SVG up to 512 KiB; favicon PNG or ICO up to 64 KiB; one WOFF2 font up to 1 MiB). Invalid values fail startup. The files are served at `{base_url}/branding/`, public, like login and the admin page with its bundled files (`/assets/` and any top-level files of the build); every other route needs a session. The logo is shown at a fixed height before the title in the header and on the login page, with the title as its `alt`; `logo_dark` replaces it while the dark theme is active. In an SVG logo, prefer presentation attributes (`fill="#7c3aed"`) to a `<style>` element or `style=` attributes: the files are served with a strict CSP, which some browsers may apply inside SVG images. `None` keeps FastStudio's look. See [theming.md](theming.md). |
| `rate_limiter` | `RateLimiter` | `InMemoryRateLimiter()` | – | Login and password-change throttling: 5 attempts / 15 min per client IP + username, and per client IP + account once the backend's `accounts` capability matches the username (every spelling the database signs in as one account shares its budget). In-memory is per process; use a shared backend with multiple workers. Independently, each client IP gets at most 30 attempts / 15 min across all usernames (per process). Client IPs must be real: behind a reverse proxy enable trusted proxy headers (`uvicorn --proxy-headers --forwarded-allow-ips=...`). |
| `client_rate_limiter` | `RateLimiter \| None` | `InMemoryRateLimiter(max_attempts=30, window_seconds=900)` | – | The per-client budget across all usernames (ADR-0018). Pass a shared limiter, such as `faststudio.contrib.redis.RedisRateLimiter`, with several workers or servers. |
| `write_rate_limiter` | `RateLimiter \| None` | `None` | – | Counts writes per client (ADR-0031 §3): create, update, delete, actions (`delete_selected` included), uploads and setting another account's password share one budget. Over it: `429 rate_limited` with `Retry-After`; a limiter that cannot be reached: `503 service_unavailable`. See [Write and export limits](#write-and-export-limits). `None` limits nothing. |
| `export_rate_limiter` | `RateLimiter \| None` | `None` | – | Counts exports (`GET /models/{identity}/export`) per client, the same way. `None` limits nothing. |
| `show_powered_by` | `bool` | `True` | – | Footer credit. |
| `sync_permissions_on_startup` | `bool` | `False` | – | Create missing permissions on the first admin request, as `faststudio syncpermissions` does without `--prune`; needs a permission schema (e.g. `contrib.auth`). A failure is logged and retried. |

## Mounting

`Admin(app, ...)` mounts an isolated sub-application at `base_url` (ADR-0006):
it has its own error handling and security headers, and adds nothing to the
host's OpenAPI schema. Host routes registered on `app` before the admin that
start with `base_url` take precedence, so keep `base_url` exclusive to
FastStudio. Behind a reverse proxy with a path prefix, set the prefix on the
**server** (e.g. `uvicorn --root-path /prefix`), not with the deprecated
`FastAPI(root_path=...)`; the SPA, its assets and API URLs are then rendered
with the prefix. A mismatched setup leaves the admin unreachable.

Host middleware still wraps the admin. In particular a permissive,
credentialed **CORS** policy on the host would normally let other websites
read responses; FastStudio rejects every cross-origin browser request to its
API (including GET) with `403`, so admin data stays same-origin regardless
(ADR-0008). Unhandled admin errors return a generic 500 and are then re-raised
to the host, so your error monitoring sees them.

## Authentication

`ModelUserBackend(model, *, username_field="username",
password_field="password_hash", is_active_field="is_active",
is_admin_field="is_admin", password_validators=DEFAULT_VALIDATORS,
password_endpoints=False, session_token_field=None,
protected_usernames=())` reads admins from your own SQLAlchemy model.
Column names are checked at startup. Only active admins can sign in; pass
`is_admin_field=None` only if every row of that table is an administrator.
Store passwords with `faststudio.hash_password()` (argon2id); rows without a
usable argon2 hash (NULL, other algorithms) cannot sign in. Declare the
username column unique: if several rows match a username, the login is
refused (FastStudio logs a warning at startup when it is not unique).

### Protected accounts

`protected_usernames` (on `ModelUserBackend` and on `contrib.auth`'s
`DatabaseAuthBackend`) names shared accounts, such as a public demo's
`viewer` or a kiosk account, that nobody may change in the admin
(ADR-0031 §2):

```python
ModelUserBackend(User, protected_usernames=("viewer", "kiosk"))
DatabaseAuthBackend(auth, protected_usernames=("viewer",))
```

- It is a collection of non-empty strings. A bare string is refused
  (`"demo"` would otherwise protect "d", "e", "m" and "o").
- Names compare through NFKC and case folding (`normalize_username`), on
  both sides: `"Viewer"` and its full-width form are protected too. A name
  with no account yet is allowed, and is protected once it exists.
- For a protected account FastStudio answers `409 protected_account` to any
  update of its row (fields, flags, groups, direct permissions), its
  deletion (`delete_selected` refuses the whole request), any create,
  update or delete of another model that adds or removes a many-to-many
  link to it (a group's `users` field, deleting a group or permission it is
  linked to), setting its password, and, while signed in as it, changing
  its own password and "sign out everywhere". `/meta` reports
  `change_password` and `sign_out_everywhere` as false for it, and its rows
  carry `account_protected: true`; the UI hides edit, delete, set-password
  and selection for them.
- Still allowed: signing in and signing out, the CLI (`faststudio
  changepassword` is the operator's recovery path), and editing the
  permissions of a group it belongs to (that is a permission question: give
  shared accounts no group permissions they should not use).
- The check reads the **stored** username, so renaming a protected account
  out of the list is refused too.

Your own backend can protect accounts by any rule: pass
`FlagAccountGuard(..., protected=predicate)`, a synchronous predicate on the
account row (it must not do I/O or trigger lazy loads; FastStudio loads the
rows with one `WHERE pk IN (...)` query per check, up to 500 ids each), or
give your `AccountGuard` an `async def protected_accounts(self, session,
account_ids)` that returns the protected subset (see
[auth.md](auth.md#protected-accounts)). `protected=` needs an integer, UUID or
string primary key.

### Passwords

New passwords set through FastStudio (the HTTP endpoints below, and the
CLI) are checked by the backend's validators, after the hard limits (not
empty, at most 1024 characters, no NUL):

```python
from faststudio import ModelUserBackend
from faststudio.auth.validators import (
    CommonPasswordValidator,
    MinimumLengthValidator,
    NumericPasswordValidator,
    UserAttributeSimilarityValidator,
)

backend = ModelUserBackend(
    User,
    password_validators=[
        MinimumLengthValidator(14),
        UserAttributeSimilarityValidator(),  # username and email
        NumericPasswordValidator(),
        CommonPasswordValidator(),  # the bundled list; or ("my-list.txt.gz")
    ],
    password_endpoints=True,  # see the warning below
)
```

The default is `DEFAULT_VALIDATORS`: at least 12 characters, not similar to
the username or email, not only digits, and not one of 20 000 common
passwords. It applies to `ModelUserBackend`, `contrib.auth`, the HTTP
password endpoints and the `faststudio` CLI unless you pass your own
`password_validators`.

`CommonPasswordValidator()` uses the **bundled list**: the 20 000 most
frequent entries of Dropbox zxcvbn's password list (commit `67c4ece9`, MIT
licence; source, version, checksum and licence text in
`faststudio/auth/data/NOTICE` and the repository's `THIRD_PARTY_NOTICES`).
zxcvbn credits Mark Burnett's 10M password corpus, reported as released to
the public domain; zxcvbn ships its data under the repository's MIT
licence. The list holds passwords only and is read on first use.
`CommonPasswordValidator("my-list.txt.gz")` reads your own file instead (one
password per line, UTF-8, optionally gzip-compressed); both compare
case-insensitively.

**HTTP password endpoints** are off for `ModelUserBackend` unless
`password_endpoints=True`:

- `POST /auth/password` lets every admin change their own password (the
  current password is required; wrong guesses count against the login rate
  limit). The admin's other sessions are signed out.
- `POST /models/{identity}/items/{pk}/password` sets another account's
  password. It needs every permission. **With `ModelUserBackend` every admin
  holds every permission, so enabling the endpoints lets any admin reset any
  other admin's password.** Enable them only if that is acceptable.

The UI shows "Change password" in the header and "Set password" on account
records when the endpoints are available.

### Sessions

Sessions are signed cookies (`faststudio_session`, HttpOnly, `SameSite=Lax`,
Secure unless `secure_cookies=False`) scoped to the admin path. Changing a
user's password, deactivating them or removing admin rights signs them out
everywhere on their next request. Rotating `FASTSTUDIO_SECRET_KEY` signs
everyone out.

- **Absolute lifetime** (`session_max_age`, 8 hours by default): a session
  ends that long after sign-in, whatever happens.
- **Idle timeout** (`session_idle_timeout`, off by default): a session also
  ends after that long without a request. Active sessions slide: the cookie
  is renewed at most every `min(timeout / 4, 5 minutes)`, keeping its
  session id and its absolute end. The UI does no background polling, so
  only real use keeps a session alive. If a save hits an expired session,
  the UI asks for the password in place and retries the save with the
  original input (kept in memory only). The idle timeout limits cookies left
  behind (an unlocked, abandoned browser); it does not stop someone actively
  using a stolen cookie, which stays valid until `session_max_age` or
  "Sign out everywhere".
- **Sign out everywhere**: a button in the header ends every session of the
  signed-in admin, in every browser. It needs a backend with the
  `session_revocation` capability: `contrib.auth` has it; for
  `ModelUserBackend` pass `session_token_field`:

```python
class User(Base):
    ...
    session_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


backend = ModelUserBackend(User, session_token_field="session_token")
```

The column must be a string of at least 43 characters (or unbounded). Its
value becomes part of every session, so **turning the option on signs
every admin out once**. Rows where it is NULL or empty can still sign in;
the first "Sign out everywhere" stores a random token, and
`faststudio createadmin` sets one. Password changes leave it alone (the
password hash already ends the other sessions). It is a secret field:
exclude it from the user model's `ModelAdmin`, or registration fails.

Custom backends implement `faststudio.AuthBackend` (async `authenticate()` and
`get_user()`, returning `faststudio.AuthenticatedUser`); FastStudio provides
cookies, CSRF protection, expiry and rate limiting around them.

For several workers, pass shared limiters as `rate_limiter` and
`client_rate_limiter`. They implement `faststudio.RateLimiter` (async
`hit(key) -> RateLimitDecision` and `reset(key)`). Treat keys as opaque
strings: their format is not part of the public API. A limiter whose backend
cannot be reached raises `faststudio.RateLimiterUnavailable`; sign-in and the
password routes then answer `503`, never running without a limit.

### Write and export limits

`write_rate_limiter` and `export_rate_limiter` (ADR-0031 §3) are off by
default. Turn them on where visitors you do not fully trust can sign in,
such as a public demo or an admin shared with partners:

```python
from faststudio import Admin, InMemoryRateLimiter

admin = Admin(
    app,
    engine=engine,
    auth_backend=backend,
    write_rate_limiter=InMemoryRateLimiter(max_attempts=60, window_seconds=60),
    export_rate_limiter=InMemoryRateLimiter(max_attempts=10, window_seconds=600),
)
```

- **What counts.** Every write route counts against one write budget:
  create, update, delete, actions (`delete_selected` included), uploads and
  setting another account's password. The export route counts against the
  export budget. Reads, sign-in, logout, password changes and "sign out
  everywhere" never count; sign-in and password changes keep their own
  limiters (`rate_limiter`, `client_rate_limiter`).
- **When it counts.** Once per request, after the session and the CSRF
  token are checked and before any of the route's own database work. A
  request without a valid session gets `401` and a request that fails the
  CSRF check gets `403`, and neither uses the budget. A request refused later (`403`,
  `404`, `422`) has used it.
- **Answers.** Over the limit: `429 rate_limited` with `Retry-After`
  (seconds), as for sign-in. A limiter whose backend cannot be reached
  (`RateLimiterUnavailable`): `503 service_unavailable`; nothing runs
  without a limit. The SPA shows the message for a refused write; a refused
  upload is not retried. The SPA's export link is a plain download, so a
  refused export (`429` or `503`) shows in the browser as a failed download
  without the reason: wait for the `Retry-After` period, or for the running
  export to finish, and try again.
- **Who is a client.** The address in `request.client.host`, as for
  sign-in, so behind a reverse proxy configure trusted proxy headers
  (`uvicorn --proxy-headers --forwarded-allow-ips=...`); otherwise every
  visitor is the proxy and shares one budget. IPv4 addresses are counted
  one by one and IPv6 addresses per /64, because one host usually holds a
  whole /64. An IPv4-mapped IPv6 address (`::ffff:203.0.113.5`, from a
  dual-stack listener) counts as its IPv4 address, and a zone id is ignored.
  **Clients behind one NAT or one carrier-grade NAT share a budget**: size
  the limits for that. A server that sees no client address at all (some
  ASGI servers on a Unix socket without proxy headers) puts every request in
  one shared `unknown` bucket. A client value that is not an IP address is
  used as it is.
- **Several workers.** `InMemoryRateLimiter` counts per process; pass a
  shared limiter such as `RedisRateLimiter` (below), with its own `prefix`
  for each limiter.

### Redis and Valkey

`pip install "faststudio[redis]"` adds `faststudio.contrib.redis` (ADR-0018):

```python
import hashlib
import hmac

from redis.asyncio import Redis

from faststudio.contrib.redis import RedisRateLimiter, RedisSessionStore

redis = Redis.from_url("redis://localhost:6379/0")
# A key for this purpose only, derived from your secret key (never the key itself).
key_secret = hmac.new(SECRET_KEY.encode(), b"faststudio.rate-limit", hashlib.sha256).digest()
admin = Admin(
    app,
    engine=engine,
    auth_backend=backend,
    rate_limiter=RedisRateLimiter(redis, max_attempts=5, window_seconds=900, key_secret=key_secret),
    client_rate_limiter=RedisRateLimiter(
        redis, max_attempts=30, window_seconds=900, key_secret=key_secret, prefix="faststudio:rlc:"
    ),
    session_store=RedisSessionStore(redis),
)
```

- `RedisRateLimiter` keeps a sliding window per key in one atomic Lua script,
  timed by the Redis server's clock, so every app server agrees. Refused
  attempts are not counted. Limiter keys are HMAC-SHA256 hashed with
  `key_secret` (at least 32 bytes): client addresses and usernames never
  reach Redis through the limiters. Give each limiter its own prefix (for
  example `faststudio:rlw:` for `write_rate_limiter` and `faststudio:rle:`
  for `export_rate_limiter`).
- `RedisSessionStore` keeps each session until its absolute expiry (a Redis
  TTL) and a set of session keys per account for "sign out everywhere".
  The session store keeps account ids as they are (in keys and values).
- Both raise `RateLimiterUnavailable` or `StoreUnavailable` when Redis cannot
  be reached or is failing over (`503`).
- **Requirements:** Redis 7.0 or later, or Valkey 7.2 or later, and
  redis-py 5 or later with an async client (`redis.asyncio`). CI tests
  Redis 7.4 and Valkey 8.1. `RedisRateLimiter` also works on Redis Cluster;
  `RedisSessionStore` needs a single server or a replica set (a session and
  its account's list live in different hash slots).
- **Memory:** use a Redis instance (or database) of its own with
  `maxmemory-policy noeviction` and enough memory. Each client address and
  username pair adds keys. Under an eviction policy, an attacker spraying
  usernames from many addresses can push other keys out: that resets login
  limits and signs admins out. With `noeviction`, a full Redis refuses
  writes and sign-ins fail instead (`500`), which is safe but needs
  monitoring.

## Field adapters and widgets

Columns FastStudio cannot map (a value-converting `TypeDecorator` such as an
encrypted string or a money type, or SQLAlchemy `Time`) are read-only
(`unsupported`). A field adapter maps such a type to a built-in field type
(ADR-0019):

```python
from decimal import Decimal

from faststudio.fields import TIME, FieldAdapter


def to_cents(value: Decimal) -> int:
    """Validated Decimal -> stored cents; sub-cent amounts are refused (422)."""
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError("at most two decimal places")
    return int(cents)


MONEY = FieldAdapter(
    match=Cents,  # your TypeDecorator class
    field_type="decimal",
    to_python=to_cents,
    to_wire=lambda cents: str(Decimal(cents) / 100),
    supports=frozenset({"order"}),
)
admin = Admin(app, engine=engine, auth_backend=backend, field_adapters=[MONEY, TIME])
```

- `to_python` receives the value already validated as `field_type` (lengths,
  ranges and strictness apply first) and returns what the column stores;
  raising `ValueError` or `TypeError` answers `422` for that field (the
  value is not echoed). `to_wire` returns the API form, a JSON value. Any
  other failure is a `500`, logged without the value.
- `None` (SQL `NULL`) never reaches `to_python` or `to_wire`.
- `to_wire` must return its type's wire form (a string for `string`,
  `decimal`, `date` and the like, a number for `integer`/`float`, a bool,
  one of the choices for `enum`); anything else is a `500`.
- The nearest matching adapter in the type's MRO decides; if its `accepts`
  refuses the column, the column keeps its built-in mapping. Two adapters
  for one type are refused. Adapters never apply to primary-key or
  foreign-key columns. `max_length` fits string and text only,
  `min_value`/`max_value` integer only, `choices` enum, string and text.
- SQLAlchemy's `Enum` (and `Text`, `Unicode`) are subclasses of `String`: a
  broad `match=String` adapter takes them too unless its `accepts` excludes
  them, for example `accepts=lambda t: not isinstance(t, sqlalchemy.Enum)`.
- Adapted fields are never used as record labels in relations.
- An adapted field is searched, filtered or sorted only when
  `supports` says so: `search` (string/text), `filter` (boolean, or with
  `choices`; filter values go through `to_python`) and `order`. Search and
  sorting compare the **stored** values: an encrypted column cannot be
  searched meaningfully.
- `fields.TIME` makes naive `Time` columns editable as the `time` type
  (`HH:MM[:SS[.ffffff]]`); `Time(timezone=True)` columns stay read-only.
  Without it, `Time` columns stay read-only, as before.
- An adapter that decrypts values puts plain text in the audit log: list
  such fields in `ModelAdmin.audit_redact`.
- Keep `to_wire` a pure function of its value. During an Excel export it
  runs in a worker thread, not on the event loop, so it must not rely on
  context variables, the request, or anything that is not thread-safe.

`ModelAdmin.widgets` picks a built-in widget per field; widgets are UI
hints and change no validation:

| Widget | Field types | In the UI |
|---|---|---|
| `textarea` | string | multi-line input |
| `email` | string | e-mail input; a `mailto:` link for a strict address |
| `url` | string | URL input; a link only for an absolute `http`/`https` URL |
| `tel` | string | phone input |
| `color` | string | colour picker; a swatch only for `#rrggbb` |
| `radio` | enum, boolean | radio buttons |
| `code` | text, json | monospace editor |

Anything a link or swatch rule refuses (for example `javascript:` URLs) is
shown as plain text.

## Databases

FastStudio works with SQLAlchemy 2.0 engines, async or
[sync](#synchronous-engines), and is tested in CI on:

| Database | Version | Async driver (URL prefix) | Sync drivers (URL prefix) |
|---|---|---|---|
| SQLite | the one bundled with Python 3.11–3.14 | `aiosqlite` (`sqlite+aiosqlite://`) | `pysqlite` (`sqlite://`) |
| PostgreSQL | 17 | `asyncpg` (`postgresql+asyncpg://`) | `psycopg2` (`postgresql+psycopg2://`), psycopg 3 (`postgresql+psycopg://`) |
| MySQL | 8.4 LTS | `aiomysql[rsa]` (`mysql+aiomysql://`) | `pymysql` (`mysql+pymysql://`) |

The servers' default isolation level (READ COMMITTED on PostgreSQL,
REPEATABLE READ on MySQL) is tested throughout. The concurrency tests also
run the account rules (ADR-0009) at READ COMMITTED, REPEATABLE READ and
SERIALIZABLE on both servers, and many-to-many writes at all three levels on
both.

- **SQLite:** enable foreign keys (below). One writer at a time.
- **Concurrent writes** that lose a race (a lock conflict, a deadlock or a
  serialization failure) get `409 conflict` on both servers. Under
  SERIALIZABLE, InnoDB turns plain reads into shared locks, so concurrent
  edits of the same accounts deadlock more often; one request still wins.
- **MySQL 8.4** authenticates with `caching_sha2_password` by default, which
  needs the `cryptography` package on the client: install
  `"aiomysql[rsa]>=0.3"` (or `aiomysql` plus `cryptography`).
- **MySQL collations.** With the default `utf8mb4_0900_ai_ci`, comparisons
  are case- and accent-insensitive: a unique username column refuses `Ann`
  next to `ANN`, and signing in as `jose` finds `José`. The login rate
  limiter folds case, width, accents, invisible characters (soft hyphens,
  zero-width spaces) and stroke letters (`ø`, `ł`) the same way, so such
  spellings share one limit; the per-client budget caps anything the
  collation merges beyond that. That collation
  predates newer Unicode case pairs (e.g. Georgian capital letters), so
  `faststudio checkusers` can still find collisions; keep running it. With
  a binary collation (`utf8mb4_bin`), usernames compare as on PostgreSQL.
- **MariaDB** is not tested. It shares the MySQL SQL paths, but its error
  codes and snapshot behaviour differ in places, so test your setup.
- Other databases with an async SQLAlchemy driver may work; FastStudio uses
  a savepoint per insert where it cannot rely on an "insert, skip
  duplicates" statement.
- **SQLModel** table models are SQLAlchemy models and work as they are; see
  the [SQLModel guide](sqlmodel.md) for sessions, `datetime` fields and
  caveats.
- **Other ORMs**: see [below](#other-orms).

### Synchronous engines

FastStudio also takes a sync SQLAlchemy `Engine`, or a sync `sessionmaker`
bound to one, with a sync driver such as `pysqlite` (`sqlite://`),
`psycopg2`, psycopg 3 or `pymysql` (ADR-0027):

```python
from sqlalchemy import create_engine

engine = create_engine("postgresql+psycopg2://app@db/app")  # your app's engine
admin = Admin(app, engine=engine, auth_backend=backend)
```

The [synchronous engines guide](sync-engines.md) walks through setup,
sizing, per-request state and deployment; this section is the full
reference.

FastStudio stays async inside: it puts the engine behind an `AsyncEngine` of
its own, whose connections are checked out of **your engine's pool** (its
size, `connect_args`, pool events, pre-ping and recycle all apply), each on a
worker thread, so the event loop never blocks. Actions (and the
`AuthBackend` capability methods) still receive an `AsyncSession`; call `await session.run_sync(fn)` for sync helpers. The
supported drivers are `pysqlite`, `psycopg2`, psycopg 3 and `pymysql`; CI
runs the whole suite on each (SQLite, PostgreSQL 17 and MySQL 8.4). Other
drivers log a one-time warning.

- **Concurrency is capped per pool**: `pool_size + max_overflow` checkouts
  for the default `QueuePool`, 32 for an unbounded `QueuePool`, `NullPool`,
  `StaticPool` and other pool classes. A request waits for a free slot at
  most the pool's `pool_timeout` (30 s when it has none), then fails with
  `sqlalchemy.exc.TimeoutError`, as with an exhausted async pool. The admin
  shares the pool with your app, so at capacity it can slow your own
  endpoints.
- **Worker threads are reused.** A worker whose checkout ended waits for
  the next one, and exits after 30 s unused; idle workers hold no slot, and
  live threads never exceed the cap. Disposing your engine (your lifespan;
  since 0.7.1, also through an `execution_options()` variant) stops the
  idle ones, as the CLI's disposal of the admin's own engine does.
  Because a thread serves many requests, keep per-request state in pool
  listeners in `contextvars`, never in `threading.local` or a
  thread-scoped `scoped_session`: those would be seen by the next request
  on that thread.
- **Forking** (gunicorn `--preload`, Celery prefork, `multiprocessing` with
  fork): FastStudio resets its worker threads and slots in the child by
  itself. As SQLAlchemy documents for any engine, call
  `engine.dispose(close=False)` on your engine in the child before using
  it, so the child never uses the parent's connections.
- **Exports stream** through a lazily fetched cursor on every supported
  driver, SQLite included, so a large CSV or Excel export holds only a batch
  of rows at a time.
- **Each checkout rolls back when it goes back to your pool**, whatever your
  `pool_reset_on_return`, so a cancelled admin write is never committed by
  your next `commit()`. With the default `"rollback"` reset that adds two
  driver `rollback()` calls per admin checkout. `psycopg2`, psycopg 3 and
  `sqlite3` skip a rollback when no transaction is open, so they cost no
  round trip; `pymysql` always sends one, so an admin checkout on MySQL
  costs two extra round trips (measured by the M60 load test).
- **Refused at startup**: `SingletonThreadPool` (the default for in-memory
  SQLite) and `AssertionPool`; SQLite with `check_same_thread=True` (given
  in `connect_args` or the URL, or SQLite's default for an in-memory
  database); an engine with an async driver (pass an `AsyncEngine` instead,
  or the `AsyncEngine` itself rather than its `.sync_engine`); a sync
  `Connection` (pass its `Engine`). For in-memory SQLite use
  `poolclass=StaticPool` with `connect_args={"check_same_thread": False}`;
  statements then run one at a time on one thread, and every checkout
  shares one connection, so one request's give-back rolls back another's
  open transaction. Use it for development and tests only.
- **A custom `creator=` is not checked.** FastStudio cannot see the
  arguments your creator passes to `sqlite3.connect`, so it must pass
  `check_same_thread=False` itself:
  `create_engine("sqlite://", creator=lambda: sqlite3.connect(path, check_same_thread=False))`.
- **A sync `sessionmaker`**: FastStudio's sessions use its `Session` class,
  its listeners (a `before_flush` hook runs on admin writes too) and its
  options, but always with `expire_on_commit=False`; your factory itself is
  not changed. It must have a `bind` or `binds=`; a `Session` class that
  overrides `get_bind()`, a `Connection` bind and binds mixing sync and
  async engines are refused. An `async_sessionmaker` is used as it is.
- **Per-request database state goes in a `begin` (or `checkout`) event,
  never `connect`, and in context variables, never thread-locals.** Pool
  events run on FastStudio's reused worker threads and connection events
  on the event loop's thread, both in the request's context, so they see
  the request's context variables; `threading.local` state is not per
  request. Use a pool that gives each checkout its own connection (not
  `StaticPool`). A `connect` listener runs once per new connection, in whichever
  request opened it, and the connection is then reused by other requests.
  For example, a PostgreSQL row-level-security tenant, set for each
  transaction:

  ```python
  @event.listens_for(engine, "begin")
  def _tenant(conn):
      tenant_id = tenant.get(None)
      # true: transaction-local, so the setting ends with the transaction.
      conn.exec_driver_sql(
          "SELECT set_config('app.tenant_id', %s, true)",
          ("" if tenant_id is None else str(tenant_id),),
      )
  ```

  With no tenant the setting is `''`: write policies so that `''` means no
  tenant, for example
  `USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)`,
  which matches no rows. A setting kept for the whole checkout
  (`set_config(..., false)` in a `checkout` event) must be cleared when
  there is no tenant and committed by the listener, or a rolled-back
  transaction would bring back the previous request's tenant; the
  [guide](sync-engines.md#per-request-database-state) shows both. The
  `begin` listener needs a real transaction: under `AUTOCOMMIT` use the
  `checkout` one. Both examples are tested on PostgreSQL with `psycopg2`
  and psycopg 3.

- **What carries over from your engine**, exactly:
  - its pool, with its size, `connect_args`, `creator`, pre-ping, recycle
    and pool events (`connect`, `checkout`, `checkin`, `reset`, ...);
  - its dialect state: the server version, type handling, JSON
    serializers, the `isolation_level` given to `create_engine`, and
    dialect events (`do_execute`, `do_connect`, ...);
  - its URL, `echo`, `echo_pool`, `logging_name`, `hide_parameters` and
    `query_cache_size`;
  - its engine-level `execution_options` (`schema_translate_map`,
    `isolation_level`, ...). Passing `engine.execution_options(...)` as
    `engine=` gives the admin that variant's options. Connections go back
    to your pool with your engine's defaults restored, also when an admin
    request is cancelled.

  Driver objects never reach your code: code running in an admin session
  (`run_sync`, hooks) gets wrapped connections and cursors that return
  data only. psycopg's `connection.info` is a read-only view exposing
  `transaction_status`, the one value SQLAlchemy reads from it. Driver
  errors keep their class, message and codes (SQLSTATE, errno), but are
  handed back without traceback and without driver objects: a `psycopg2`
  error's `cursor` is `None` and its `diag` is empty (use `pgcode` and
  `pgerror`). Their worker traceback is logged at debug level on the
  `faststudio.sync_engine` logger (frames only).

  **Engine connection events fire for admin queries**:
  `before_cursor_execute`, `after_cursor_execute`, `begin`, `commit`,
  `rollback` and the other `ConnectionEvents` registered on your `Engine`
  (as tracing tools do), also those added after the `Admin` is built;
  `retval=True` listeners can rewrite statements and parameters. They run
  in the request's context on the event loop, as on an async engine, and
  receive FastStudio's wrapped connection and cursor. So your listeners see
  the admin's statements and parameters (password hashes being written
  included): `hide_parameters=True` on your engine keeps values out of
  SQLAlchemy's own logs and errors, but does not filter what listeners
  receive, so your listeners and tracing tools must not record parameters,
  or must redact them. A listener's exception
  reaches the caller unchanged. Options you set on your engine after the
  `Admin` is built reach it as they reach any `execution_options()`
  variant: connection characteristics such as `isolation_level` do, other
  options such as `schema_translate_map` do not. Admin statements share
  your engine's compiled cache. Disposing the admin's
  engine does not fire your `engine_disposed`. Listen for pool events such
  as SQLite's `PRAGMA foreign_keys` on your engine itself (not on
  `.sync_engine`).
- `contrib.sessions.DatabaseSessionStore` still takes an
  `async_sessionmaker` only. With a sync engine, keep the default stateless
  sessions, or for server-side sessions use `InMemorySessionStore` (one
  process) or `RedisSessionStore` (several workers) (ADR-0027 §1).
- The CLI disposes FastStudio's wrapper, never your engine.

### Other ORMs

FastStudio supports SQLAlchemy 2.0 only: its model introspection, list
queries, writes, row-level visibility, audit log and account rules are
built on SQLAlchemy mappers and sessions. **SQLModel** table models are
SQLAlchemy models and work ([guide](sqlmodel.md)).

**Tortoise ORM, Beanie and other ORMs are not supported**, and no adapter
layer is planned before v1.0 (ADR-0028). Beanie and other MongoDB ODMs will
not be supported in the core: FastStudio's security guarantees rely on
foreign keys, row locks and transactions. If your app uses Tortoise ORM on a
relational database, you can still use FastStudio by mapping the same
tables with SQLAlchemy declarative models for the admin, next to your
Tortoise models, and passing an engine for that database. Keep migrations
in one tool, and declare in the SQLAlchemy models only the columns and
constraints that exist.

## Writes and database constraints

Create, edit and delete go through the generated write schemas and a single
transaction per request; integrity errors return `409`. On **SQLite**,
foreign keys are not enforced unless you enable them, e.g.:

```python
from sqlalchemy import event


@event.listens_for(engine.sync_engine, "connect")
def _fk_on(dbapi_connection, _record):
    dbapi_connection.execute("PRAGMA foreign_keys=ON")
```

FastStudio still checks that a submitted foreign-key value, and every
many-to-many key, exists. With `PRAGMA foreign_keys` off that check is the
**only** guard against links to missing rows, so enable foreign keys in
production. Deleting a row referenced by a table without an ORM
`relationship()` only fails if the database enforces the constraint.

Deleting is refused (`409`) while an ORM `relationship()` the delete would
touch still has related rows (one-to-many, many-to-many, or many-to-one with a
`delete` cascade), so ORM cascades cannot change rows of other models. A row
added concurrently between that check and the delete is not covered: the
ORM would still null or delete it. To leave that decision to the database,
declare the relationship with `passive_deletes=True` and enforce the foreign
key (or an `ON DELETE` rule) in the database.

Registration fails when a readonly column is still writable through another
attribute, or when two writable attributes map to the same column.

In production create the engine with `hide_parameters=True` so that any
SQLAlchemy error logged by your application never contains row values.

## List filters

`list_filter` names columns the list can be filtered on. The column decides
the kind of filter (`FilterMeta.kind` in `/meta`, ADR-0032):

| Column | Kind | The list offers | Query parameters |
|---|---|---|---|
| `Boolean` | `boolean` | Yes / No (and empty, if nullable) | `filter[f]=true`, `false` or `null` |
| `Enum`, or a field adapter with choices | `choice` | the choices | `filter[f]=<choice value>` or `null` |
| many-to-one foreign key to a single-column primary key | `relation` | a searchable picker of the target's records | `filter[f]=<target key>` or `null` |
| `Date` | `date_range` | from / to dates | `filter[f][gte]=YYYY-MM-DD`, `filter[f][lte]=...` |
| `DateTime` | `datetime_range` | from / to date and time | `filter[f][gte]=<ISO 8601>`, `filter[f][lte]=...` |
| `Integer`, `SmallInteger`, `BigInteger`, `Numeric`, `Float` | `number_range` | from / to numbers | `filter[f][gte]=<number>`, `filter[f][lte]=...` |

```python
class OrderAdmin(ModelAdmin, model=Order):
    list_filter = ("status", "customer_id", "created_at", "total")
```

- **Relations** are named by the foreign-key column (`customer_id`), not by
  the relationship (`customer`). The picker lists the target model's records
  through the choices endpoint, so the target must be registered for the
  picker to appear (it may be registered after this model); the admin needs
  view permission on the target, and sees only the target rows its
  `visible_rows` allows. Without a registered or viewable target the filter
  still works on keys in the API, but the SPA shows no control for it (and
  ignores it in a link). A nullable column also offers "Empty". A key in a
  shared link is labelled with one lookup; if the admin may not see that
  record, the picker shows the key itself. A key value is parsed like a
  write to the foreign-key column: with its type and, for an integer
  column, its range; a decimal key is written in plain notation, like a
  number bound. Composite foreign keys cannot be filters
  (`ConfigurationError`).
- **Other foreign keys.** A foreign key to a unique column that is not the
  target's primary key has no relation, so it filters by its own type: an
  integer one is a `number_range`, a date one a `date_range`. A `Boolean`
  or `Enum` foreign key keeps the kind 1.0 gave it (`choice`), and is not a
  relation. The choices endpoint answers a view-only admin only for
  `relation` filters. Writes to an `Enum` foreign key take a member
  name, like an enum field. A `Float` foreign key to a primary key is a
  `relation`, but no float key can be parsed, so its filter accepts only
  `null` (no value) and every other value is `400` (`items/{pk}` cannot
  address a float key either); FastStudio logs a warning at startup when
  one is in `list_filter`. Filter on another column instead.
- **Ranges** take either bound or both; both are inclusive. Decimal and
  float bounds compare exactly with the stored value, whatever the
  column's precision (`9.991` is above a stored `9.99`). A single-precision
  float column (`Float(24)`, PostgreSQL `REAL`, MySQL `FLOAT`) stores an
  approximation: a stored `0.1` is slightly above `0.1`, so `to 0.1` leaves
  it out. A `from` after a
  `to` is refused. Numbers are plain notation (no exponent, at most 40
  characters), checked against the column's type: an integer column refuses
  fractions and values outside its range. In the SPA each range is a group
  of "From" and "To" inputs, applied with its Apply button or Enter; the
  SPA checks the values first and explains a problem next to the fields.
- The SPA keeps the applied filters in the URL, so reload, back and forward
  and shared links keep them; "Clear filters" removes them all and keeps the
  search.
- **Excluded** columns cannot be filters, so a filter never reveals an
  excluded value.
- Anything else in `list_filter` (text, JSON, UUID, `Time`, uploads,
  dialect-dependent types) is a `ConfigurationError` at `register()`.
- Exports take the same filters. Dashboard `where` accepts boolean, choice
  and relation filters, not ranges (a `ConfigurationError`). A relation
  value is the key as a string (`{"customer_id": "7"}`) or `None`; `True`
  or `False` there is a `ConfigurationError`.

### Time zones in datetime filters

Datetime filters follow the same rules as writes (api-contract.md,
"Writes"). The SPA's inputs have minute precision; for "to" it sends the
end of the chosen minute (`hh:mm:59.999999`), so every row in that minute
is kept.

| Column | Value sent with an offset (`...T09:00+05:00`) | Value sent without one (`...T09:00`) | What the SPA sends |
|---|---|---|---|
| `DateTime(timezone=True)` | converted to UTC (`04:00Z`) and compared as an instant | taken as UTC | the browser's local time **with** its offset, so "09:00" in Tashkent matches rows stored as `04:00Z` |
| `DateTime` (naive) | refused (`400 invalid_query`) | compared as stored, wall-clock time | the typed time as-is, no offset |

Around daylight-saving changes the offset tells the instants apart: in
Berlin, 02:30 on 2026-10-25 happens twice, as `02:30+02:00` (00:30 UTC) and
`02:30+01:00` (01:30 UTC). The SPA sends the offset the browser uses for the
chosen local time. SQLite and MySQL `DATETIME` store no offset: for a
`DateTime(timezone=True)` column, values are written in UTC (see "Writes"),
and filters compare in UTC too.

In a hand-written URL, encode the `+` of an offset as `%2B`: a raw `+` in a
query string means a space, and the value is then refused.

## Many-to-many fields

List a `relationship()` in `ModelAdmin.many_to_many` to edit it as a field (a
list of the target's primary keys):

```python
class PostAdmin(ModelAdmin, model=Post):
    many_to_many = ("tags",)
    many_to_many_limits = {"tags": 2_000}  # default 500, at most 10 000
```

- **Plain association tables only.** FastStudio reads and writes the
  `secondary` table directly, so the relationship must meet all of these:
  - the table has exactly two foreign keys, each referencing the
    single-column primary key of one side;
  - every other column has a default;
  - the join conditions are just those two equalities;
  - the target primary key is an integer, string or UUID.

  Anything else (association objects, extra criteria in `primaryjoin` or
  `secondaryjoin`, also on `viewonly` relationships) fails registration with
  the reason. Self-referential relationships work.
- **Opt-in.** Unlisted relationships stay invisible, so upgrading never
  exposes new writable fields.
  - `readonly_fields` and `column_labels` accept the names.
  - `viewonly=True` relationships are read-only.
  - The fields cannot be used in `list_display`, `search_fields`,
    `list_filter` or `ordering`.
- **Bounded.** A record shows at most `max_items` links. When it has more,
  the field is marked truncated and becomes read-only for that record, so a
  partial list is never written back.
- **Unique pairs.** Give the association table a primary key or unique
  constraint on the two foreign keys. FastStudio serializes its own link
  writes per record, but other code writing the table could still store
  duplicate links, so registration warns when the table has none. Reads hide
  duplicates either way.
- **Concurrent writes.** Before changing a record's links, FastStudio locks
  the record's row and reads its current links with a locking read, so
  concurrent link writes to the same record are serialized:
  - **PostgreSQL and MySQL/MariaDB:** `SELECT ... FOR UPDATE`. The row is not
    written, so your `ON UPDATE` triggers (audit, `updated_at`) do not fire
    when only links change. Under READ COMMITTED (PostgreSQL's default),
    InnoDB's REPEATABLE READ and SERIALIZABLE (the second writer gets `409`),
    concurrent link edits of one record never merge.
  - **PostgreSQL REPEATABLE READ:** the second writer keeps its earlier
    snapshot and no error is raised, so two concurrent link edits of the same
    record may merge (and, without a unique pair, store a duplicate row that
    reads hide). A merge can exceed `max_items`, after which the field is
    read-only in the admin until links are removed in the database; the
    second writer may instead get `409`. Use READ COMMITTED or SERIALIZABLE for
    the admin's engine if that matters.
  - **SQLite** has no `FOR UPDATE`: FastStudio takes the database write lock
    with a no-change `UPDATE` of the record's row, so SQLite `ON UPDATE`
    triggers on that table **do** fire when only links change. SQLAlchemy
    `onupdate` defaults are not applied.
- **Deleting** a record removes its opted-in links (both directions for
  self-referential fields, and links of other registered models' opted-in
  fields pointing at it) instead of refusing with `409`. Relationships that
  are not opted in keep the `409` rule above. The admin's delete
  confirmation lists how many links each field loses.
- **In the admin UI** the field is a searchable multi-select: chosen items
  are chips with a remove button, the option list loads further pages as it
  is scrolled, and Enter toggles the highlighted option (Backspace in the
  empty search box removes the last chip). A save sends the field only when
  its set changed, and never for read-only or truncated fields.

## Related panels

List one-to-many relationships in `ModelAdmin.related` to show a record's
children on its page, for example an order's lines or a team's memberships
(an association object with a composite key, ADR-0020):

```python
class TeamAdmin(ModelAdmin, model=Team):
    related = ("memberships",)  # Team.memberships = relationship(...)
```

At registration each name must be a one-to-many `relationship()` joining one
foreign key column of the child to this model's single-column primary key,
with no other join condition. Many-to-one and `secondary` relationships, and
parents with a composite primary key, are refused. When the child model is
registered, its admin must show that foreign key and accept it on create (not
excluded or read-only). A panel whose child model is not registered is left
out, like a foreign key to an unregistered model.

Panels never widen access (ADR-0021):

- a panel appears only when the admin may view the child model;
- children are read through the child's own list, with its permissions,
  `visible_rows`, search, ordering and pagination, plus `fk == parent key`;
- the parent is checked like opening it: a parent the admin cannot open is
  `404`, never a hint that it exists;
- children are created, edited and deleted through the child's own pages and
  routes, with every check of a standalone write. There is no nested save:
  each child save is its own transaction.

Deleting a parent that still has children is refused (`409`), as before.

In the UI each panel shows ten children per page with the child's
`list_display` columns (the foreign key, which always names this parent, is
left out unless it is the only column), a search box when the child has
`search_fields`, and a link from each row to the child's own page, where it
is edited or deleted. With the child's create permission, "Add" opens the
child's create page with
`?related_to=<identity>.<relationship>&parent=<key>`: the foreign key is
filled in and locked, the back link and the save return to the parent. The
lock is a convenience, not a check: the server treats the save like any other
create of the child.

## Export

Export is off by default. Turn it on per model with `can_export`, and choose
the columns with `export_fields` (default: `list_display`):

```python
class OrderAdmin(ModelAdmin, model=Order):
    list_display = ("id", "customer_id", "total", "status")
    can_export = True
    export_fields = ("id", "customer_id", "total", "status", "created_at")
```

`can_export = True` adds the permission `"<identity>.export"` (as if it were
listed in `extra_permissions`; a description you give there is kept).
`faststudio syncpermissions` creates it. An export needs the view
permission, the `has_view_permission` hook and `export`; superusers pass as
usual. `ModelMeta.export_formats` lists the formats the signed-in admin may
use, so the UI offers export only where it is allowed.

`GET {base_url}/api/v1/models/{identity}/export?format=csv|xlsx` takes the list's
`q`, `ordering` and `filter[...]` parameters (paging parameters are refused
with `400`) and returns the matching rows as one file:

- rows are those the admin can see (`visible_rows`), in the list's order with
  the key columns as the final sort keys;
- values have their API form (field adapters apply); a foreign key column
  whose target model is registered is followed by a `<label> (label)` column
  with the target's label, or its key when the admin may not view that
  model or row;
- headers (and every error of the route, 401 and 404 included) are in the admin's
  `default_locale`, whatever the request's language, so a file never depends
  on who downloads it (ADR-0025 §6);
- CSV is UTF-8 with a byte-order mark and a header row. Text that a
  spreadsheet would run as a formula (starting with `=`, `+`, `-`, `@`, a tab
  or a carriage return) is prefixed with `'`, whatever the field type;
  numbers, booleans and plain negative decimals are not changed.
- Excel (`format=xlsx`) needs `pip install "faststudio[excel]"`, which adds
  `openpyxl`. Without it the UI offers CSV only and the route refuses `xlsx`
  with `422`. Every cell is a text cell, so nothing is run as a formula and
  no `'` is added; characters Excel refuses are removed and cells are cut to
  32,767 characters. A workbook is complete only when saved, so it is built
  (in memory up to 8 MiB, then in a temporary file) before the download
  starts. Building a large workbook takes a while; the admin's export slot
  and both connections are held until it is sent. For xlsx, rows are
  converted to text in a worker thread, so field adapters' `to_wire` runs
  there (see [Field adapters and widgets](#field-adapters-and-widgets)).

The list page shows **Export** buttons where export is allowed. It downloads
the rows the list currently shows (search, filters and ordering, every
page), and explains instead of downloading when the list holds more rows
than `max_export_rows`.

Limits:

- `Admin(max_export_rows=10_000)` caps the rows of one export (1 to
  1,000,000). A larger result is refused with `422 export_too_large`; narrow
  it with search or filters. The cap is published in `/meta`.
- Each admin account runs one export at a time per process; a second one
  gets `429`. With several worker processes an admin can run one per worker.
- While it streams (or, for Excel, while the workbook is built), an export
  holds the request's database connection and, for foreign-key labels, a
  second pooled connection. Size the pool for concurrent exports.

Each export is recorded in the audit log (`Admin(audit_log=...)`) with action
`export` before the first row is sent: the format, the row count, the names
of the filters used and whether a search was used, never their values.
Recording fails open (an error is logged), as for sign-ins, because an
export changes no data. Export events have no record key: an admin whom the
exported model's `visible_rows` limits does not see that model's export
events in the audit log; unscoped admins and superusers do.

## Uploads

File and image fields store a file in a storage and a key in a string or
text column of the record (ADR-0023). Set a storage on the admin and name
the fields with `ModelAdmin.uploads`:

```python
from faststudio.storage import LocalStorage, Upload

admin = Admin(app, engine=engine, auth_backend=backend, storage=LocalStorage("/srv/uploads"))


class ProductAdmin(ModelAdmin, model=Product):
    list_display = ("id", "name", "photo")
    uploads = {
        "photo": Upload(kind="image", max_bytes=5 * 2**20),
        "manual": Upload(accept=("application/pdf",)),
    }
```

`Upload(*, kind="file", max_bytes=10 * 2**20, accept=None)`:

| Option | Meaning |
|---|---|
| `kind` | `"file"`, or `"image"`: a PNG, JPEG, GIF or WebP image, judged by its bytes alone. |
| `max_bytes` | The largest file accepted, 1 byte to 1 GiB (default 10 MiB). |
| `accept` | Media types accepted, from FastStudio's type table below; `None` accepts every type in the table and files of other types (sent back as `application/octet-stream`). For images, a subset of the four raster types. |

The type table: PNG, JPEG, GIF, WebP, PDF, ZIP, DOCX, XLSX, PPTX, ODT, ODS,
ODP, DOC, XLS, PPT, TXT and CSV. A file whose extension is in the table must
start with that type's signature (where FastStudio knows one), so an SVG
renamed `photo.png` is refused. Script-capable types (`text/html`,
`image/svg+xml`, XML, JavaScript) cannot be named in `accept`; with
`accept=None` such files are accepted but always downloaded as
`application/octet-stream`, never shown.

Checks at `register()` (`ConfigurationError` otherwise):

- the admin has a storage;
- each name is a mapped `String`/`Text` column of this model, not a key or
  foreign key, not excluded, without a field adapter and not in `widgets`;
  a `String(n)` needs `n >= 133` (the longest key);
- upload fields are not in `search_fields` or `ordering` (and, not being
  booleans or enums, never in `list_filter`); they are never chosen as a
  record's label. They can be in `list_display` and `export_fields` (the
  file name) and in `readonly_fields` (shown and downloadable, never
  written);
- models of an account guard or a permission schema (users, groups,
  permissions) declare no uploads.

**What is stored.** The column holds a key FastStudio generates:
`<32 hex characters>/<safe name>`. The safe name keeps the original name's
letters, digits, `.`, `_` and `-` and turns everything else into `_` (so
`My Photo.png` is stored as `My_Photo.png`), drops leading characters that
are not letters or digits, is cut to 100 characters keeping an extension of
1 to 10 characters, and prefixes Windows device names with `file_`. The
original name is not kept. A value that is
not such a key (written by other code) reads as no file, cannot be
downloaded and is never deleted by FastStudio.

**In the API.** A file field reads as `{"name": "photo.png"}` or `null`;
the key never leaves the server. Uploading is two steps:

1. `POST {base_url}/api/v1/models/{identity}/fields/{field}/upload` with the
   raw file as the body and its name, percent-encoded UTF-8, in
   `X-FastStudio-Filename`. It needs `create` or `edit` permission on the
   model and answers `201` with `{"token": ..., "name": ...}`.
2. Create or update the record with the token as the field's value, within
   one hour. Omitting the field keeps the file; `null` clears it.

A token works only for the admin, model and field it was issued for, and
only on one record: saving it on a second record is refused (`422
upload_in_use`; best effort, two concurrent saves of one token can both
succeed). Each admin account uploads one file at a time per process
(`429` while another upload of theirs runs).

`GET {base_url}/api/v1/models/{identity}/items/{pk}/files/{field}` sends the
file as an attachment. It needs the same access as opening the record
(view permission and hook, `visible_rows`); a hidden record, an empty field
and a file missing from storage are all `404`. `?inline=1` shows images of
`kind="image"` fields in the browser when their bytes are PNG, JPEG, GIF or
WebP; everything else, SVG included, is downloaded. Downloads get a
sandboxing Content Security Policy and `Cache-Control: private, no-store`.
They are not recorded in the audit log, like opening a record.

**In the UI.** Create and edit forms show a file input per upload field.
Choosing a file uploads it at once, with a progress bar and "Cancel
upload"; "Remove" clears the field. The form cannot be saved while an
upload runs. Images get a preview, other files a download link; lists and
read-only fields show the name with a download link.

**Lifecycle.** After an admin write commits, the file a field held before
(replaced or cleared) is deleted, and deleting a record through the admin
(the delete button or `delete_selected`) deletes its files, unless another
row still stores the key in that column. Failures to delete are logged, not
raised: the record is already committed, so a storage outage while a file is
replaced or cleared leaves the old file for `pruneuploads`. Custom actions, your own code, Core statements and database
cascades leave files behind, as do uploads that were never saved. Remove
them with `faststudio pruneuploads --app main:admin --older-than 7` (see
[Command line](#command-line-faststudio)), for example from a daily cron
job.

**Audit and export.** File changes are recorded as `{"name": ...}`, also
when a file is replaced by another with the same name (`audit_redact`
hides them as usual). Exports hold the file name.

### Storage

`LocalStorage(root)` keeps files under a local directory, as
`root/<hex>/<name>`, with `0700` directories and `0600` files. The root must
be an existing directory when `LocalStorage` is created. A host storage implements the
`faststudio.storage.Storage` protocol:

```python
class Storage(Protocol):
    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None: ...
    async def open(self, key: str) -> AsyncIterator[bytes]: ...
    async def delete(self, key: str) -> None: ...
```

- `save` consumes `chunks`; if they raise, nothing may remain at `key`.
- `open` is a coroutine: awaiting it raises `FileNotFoundError` for a
  missing key before any byte, and returns an async iterator of chunks.
- `delete` of a missing key is not an error.
- Optional: `def keys(self) -> AsyncIterator[tuple[str, datetime]]`, each
  key with its modification time as a timezone-aware datetime (UTC);
  `pruneuploads` needs it.
- Raise `faststudio.storage.StorageUnavailable` when the backend cannot be
  reached: the routes answer `503 service_unavailable`.
- Raise `faststudio.storage.StorageFull` (from 1.1) from `save` when your
  backend's own quota is reached: the upload route answers
  `507 storage_full`. It subclasses `StorageUnavailable`, so code that
  catches `StorageUnavailable` still catches it.

#### Upload quota

`LocalStorage(root, quota_bytes=...)` (from 1.1, ADR-0031 §4) caps the total
size of the files under the root, files still being written included:

```python
storage = LocalStorage("/srv/uploads", quota_bytes=2 * 2**30)  # 2 GiB
```

- `None`, the default, means no quota, and nothing changes from 1.0.
  Otherwise a positive `int` (`ConfigurationError` for anything else,
  `True` included).
- An upload that would pass the quota stops at once: nothing of it is
  kept and the upload route answers `507 storage_full`.
- Each piece of an upload, at most 64 KiB whatever the server delivers, is
  reserved before it is written, so uploads running at the same time, in
  any worker process of the host, never pass the quota together. A failed
  or cancelled upload gives back what it reserved.
- Deletes through FastStudio lower the count: replacing or clearing a file,
  deleting a record and `faststudio pruneuploads`.
- The count lives in `root/.faststudio-usage`, changed under a short lock
  on `root/.faststudio-quota.lock` (an `flock`, held for one update and
  never while bytes move). For an upload, a lock still busy after 2
  seconds answers `503 service_unavailable`; a delete that cannot take it
  removes nothing and is logged (`pruneuploads` reports it). Both files
  are created on first use and skipped by `keys()` and `pruneuploads`.
- When the count file is missing or does not hold a plain number, it is
  rebuilt from the files on disk. Delete it to force a rebuild, for
  example after removing files by hand: until then such files still count
  (the safe direction), as do temporary files left by a crash. A link or a
  directory planted at either name is never followed; uploads answer `503`
  until it is removed. The rebuild descends at most 64 directories deep:
  a deeper tree under the root (FastStudio itself writes only one level)
  answers `503` until it is flattened or moved out of the root.
- **One host.** All processes must run on one host; several hosts sharing
  one network filesystem are not supported (`flock` is unreliable there).
- **Not on Windows.** The quota needs `fcntl` and directory-relative opens
  (`dir_fd`, `O_NOFOLLOW`): `quota_bytes` raises `ConfigurationError` where
  they are missing.
- **Cost.** Each 64 KiB piece takes one `flock` and one rewrite of the
  count file with `fsync`, and these are serialized across all uploads on
  the host; finishing a file takes one more lock. This is the price of an
  exact count: it caps the host's total upload rate (about 50 MiB/s on
  ext4 and 20–30 MiB/s on NFS in the
  [benchmark](performance.md#upload-quota)), and many concurrent uploads
  can wait past the 2-second lock retry and answer `503`, most of all on a
  network filesystem. Measure it on your disk if uploads are large and
  frequent.
- **Everything under the root counts.** Files under the root that are not
  stored keys (anything `keys()` does not list, such as files you put
  there yourself) count against the quota and are never removed by
  `pruneuploads`. Keep the root for FastStudio's uploads only.
- **Turning the quota off and on.** A `LocalStorage` without `quota_bytes`
  never updates the count file, so files written while the quota was off
  (or by another writer without it) are missing from the count. Delete
  `root/.faststudio-usage` after running without the quota: the next upload
  rebuilds it from the files on disk.
- **Not fair allocation.** Uploads reserve piece by piece, so several large
  uploads running near the quota can all be refused, even though one of
  them alone would fit. The quota protects the disk; it does not share
  space between uploads.
- **Slow uploads hold their reservation** until they end or time out. One
  admin account runs one upload at a time per worker process, so it holds
  at most the largest `max_bytes` per worker. Set a request body timeout
  in the proxy (see [Deploying with uploads](#deploying-with-uploads)).

FastStudio does not scan files for malware. To scan, wrap a storage and
check the chunks in `save`: an exception there refuses the upload (`500`,
`503` for `StorageUnavailable`, `507` for `StorageFull`) and nothing is
kept.

### Deploying with uploads

- **Keep the root private.** It must not be inside any directory a web
  server or the host app serves: files must leave only through the admin's
  download route, which applies permissions, scope and the download headers.
  Give the root to the app's user only and include it in backups together
  with the database.
- **One root per admin.** Two `Admin`s (or two apps) sharing a root would
  delete each other's files in `pruneuploads`. Every worker process of one
  admin shares its root.
- **One host.** `LocalStorage` suits a single server (several workers on one
  host are fine). Several servers need a shared filesystem or a host
  `Storage` for an object store.
- **Proxy body size.** A reverse proxy must accept bodies as large as the
  largest `max_bytes`, for example nginx `client_max_body_size 10m;` for the
  admin's location (the default 1 MiB refuses larger uploads with the
  proxy's own `413`).
- **Timeouts.** Uploads and downloads take as long as the transfer: raise
  the proxy's read and send timeouts (`proxy_read_timeout`,
  `proxy_send_timeout`, `client_body_timeout`) for the admin's location if
  large files go over slow links. Buffering the request body in the proxy
  (nginx's default) shields the app from slow clients. With an upload
  quota, keep a body timeout (nginx's `client_body_timeout`, 60 seconds
  between two reads by default) so a stalled upload does not hold its
  reserved bytes for long.
- **Connections.** Neither route holds a database connection while bytes
  move, so slow transfers do not use up the pool. Uploads run one at a time
  per admin account and process; downloads are not capped, so limit
  concurrent connections in the proxy if needed.
- **Disk space.** Without `quota_bytes` there is no storage quota: watch
  the free space of the root (abandoned uploads count until `pruneuploads`
  removes them), set an [upload quota](#upload-quota), or enforce your own
  in a host `Storage` that raises `StorageFull`.
- **Prune with the app's configuration.** `pruneuploads` keeps only files
  that an upload field of a model registered by its `--app` references.
  Point it at the same `Admin` the app uses; after removing a field from
  `uploads` or unregistering a model, its files count as unused. Run it
  with `--dry-run` first after such changes.

## Dashboard

`Admin(dashboard=[...])` puts widgets above the model list on the home page
(at most 24, in this order). FastStudio computes their data; there is no
host code to write:

```python
from faststudio.dashboard import Chart, Metric, RecentRecords

admin = Admin(
    app,
    engine=engine,
    auth_backend=backend,
    dashboard=[
        Metric(Order, "Paid orders", where={"status": "paid"}),
        Metric(Order, "Revenue", aggregate="sum", field="total"),
        RecentRecords(User, "New users", ordering=["-created_at"], limit=5),
        Chart(Order, "Orders per day", group_by="created_at", bucket="day", kind="line"),
        Chart(Order, "Orders by status", group_by="status"),
    ],
)
```

Every argument after the title is keyword-only. The title is a str or a
mapping per locale ([Localized text](#localized-text)).

| Widget | Options |
|---|---|
| `Metric(model, title, *, aggregate="count", field=None, where=None)` | One number: `"count"` of rows, `"sum"` or `"avg"` of a numeric field, `"min"` or `"max"` of a numeric, date or datetime field. |
| `RecentRecords(model, title, *, ordering, fields=None, limit=5)` | The first `limit` records (1 to 20) in `ordering` (`"field"` / `"-field"`, fields the list can sort by: `list_display` and `ordering`), with the columns `fields` (default `list_display`), each linking to its record. |
| `Chart(model, title, *, group_by, bucket=None, aggregate="count", field=None, where=None, kind="bar", limit=12)` | One series. `group_by` is an enum, boolean or foreign-key field (categories), or a date or datetime field with `bucket` `"day"`, `"week"` or `"month"`. `kind` is `"bar"` or `"line"` (`"line"` needs a `bucket`). `limit` (1 to 60) is the number of buckets or of categories. |

Checks:

- Each widget checks its own options when it is created (ranges, names,
  `sum`/`avg`/`min`/`max` need `field`, `count` takes none).
- The `register()` call that registers a widget's model checks the fields:
  they exist, are not excluded, have no field adapter (`field`, `group_by`)
  and have the right type; `ordering` uses sortable list fields; `fields`
  follow `list_display`'s rules; `where` keys are in `list_filter`.
  A failure is a `ConfigurationError` from that `register()`.
- A widget whose model is never registered is left out, its route answers
  `404`, and a warning is logged at the first `/meta` request.

`where` is a fixed filter, `{field: value}`, combined with AND: each field
must be in the model's `list_filter`, and each value is one that filter
accepts, as in `?filter[field]=value`: an enum member's name (the value the
API sends, e.g. `"PAID"` for `Status.PAID`), `True`/`False` (or `"true"` /
`"false"`) for booleans, the target's key as a string for a foreign key
(`"42"`), `None` (or `"null"`) for "empty" on a nullable field. Range
filters (dates, datetimes, numbers) cannot be used in `where` yet
(`ConfigurationError`).

**Permissions and scope.** An admin sees a widget only if they may view its
model (permission and `has_view_permission` without an object), exactly like
the model list; `GET {base_url}/api/v1/dashboard/{id}` answers `404`
otherwise. The data is computed with the model's `visible_rows`, so admins
with different scopes see different numbers. Like list totals, widget numbers
do **not** apply the per-object `has_view_permission(obj)` hook. Foreign-key
labels in charts and recent records follow the list's rules: the key itself
when the admin may not view the target model or row.

**Numbers.** `count` is an int. Sums, minimums and maximums of integer
fields are ints (a decimal string beyond ±(2**53 − 1)); averages of integers
are floats. `Numeric` fields give decimal strings at the column's scale
(averages rounded half to even; a `Numeric` column without a scale gives
averages to 28 significant digits; on MySQL and MariaDB a `Numeric` without
a precision is `DECIMAL(10,0)`, so its scale is 0); `Float` fields give
floats. Minimums and
maximums of dates and datetimes are their API strings. Over no rows, a sum is
0 (`0.0`, or `"0.00"` at the column's scale) and the others are `null`. The
results are the same on PostgreSQL, MySQL and SQLite (averages are computed
from the sum and the count, so MySQL's rounding of `AVG` does not show).

**Date buckets.** Buckets are in UTC; weeks start on Monday. A chart shows
the last `limit` buckets up to and including the current one (today, this
week or this month in UTC), with 0 (count, sum) or `null` (avg, min, max) for
buckets without rows; rows after the current bucket are not counted. Keys
and labels are ISO dates (`2026-06-15`), or `2026-06` for months; the UI
formats them.

- Naive `DateTime` columns are taken as UTC; `Date` columns as dates.
  `DateTime(timezone=True)` is converted to UTC on PostgreSQL. MySQL
  `DATETIME` and SQLite store no offset, so their values are taken as UTC.
- MySQL `TIMESTAMP` columns are converted from the session `time_zone` to
  UTC with `CONVERT_TZ`. With a named session time zone (`Europe/Berlin`)
  this needs the server's time zone tables (`mysql_tzinfo_to_sql`); without
  them MySQL returns NULL and the chart fails with `500` (logged), never
  shows an empty chart. An offset-style `time_zone` such as `'+00:00'`
  needs no tables.

**Categories.** The top `limit` groups by value, descending, ties broken by
key; the group of empty values (`null`, labelled "(none)") competes like any
other. For `count` and `sum` the rest is one extra point, labelled "Other"
(`other: true`, key `null`); for `avg`, `min` and `max` the rest is dropped
and `truncated` is true. Enum groups are labelled with their choice labels,
booleans "Yes" and "No" (these built-in labels follow the request locale). A client tells the "Other" point from the
"(none)" group by `other`. For foreign-key groups the cut to `limit` groups
is made by the database (its own `AVG` and collation), so near-ties at the
cut, or ties between text keys, may be decided differently on different
databases; enum and boolean groups are ranked in Python, ties by API value.

**In the UI.** Widgets are shown above the model list, in this order:
metrics as one number, recent records as a small table whose first column
opens the record, charts as bars (or a line for `kind="line"`) with the
group field's label under the axis and the aggregated field's label (or
"Count") beside it. Every chart has a "Show as table" button with the same
data; screen readers get a summary of it (number of points, highest and
lowest). Missing values are gaps in the chart and "—" in the table, and a
chart whose categories were cut (`avg`, `min`, `max`) says so. Date buckets
are shown in the browser's locale (days and weeks as dates, months as month
and year), computed in UTC. Each widget loads on its own: a failing widget
shows an error without hiding the others.

**Cost.** Every widget is one request, run each time the dashboard is shown
(results are not cached), within the admin's scope. Charts of foreign-key
groups read at most `limit + 1` groups; prefer indexed columns for `where`,
`group_by` and `ordering` on large tables. A chart's "Other" point is read
by a second query, so under concurrent writes the numbers of one widget are
not a single snapshot.

## Permissions

Without a permission backend (for example with `ModelUserBackend`) every
signed-in admin may do everything the `ModelAdmin` flags allow, as in v0.1.
A backend can add per-user permissions through its optional
`faststudio_capabilities` (ADR-0011); `faststudio.contrib.auth` provides
users, groups and permissions out of the box.

**Codenames** are `"<identity>.<action>"` with the actions `view`, `create`,
`edit` and `delete` (`edit` implies `view`), plus your own:

```python
from faststudio import ModelAdmin, has_perm


class ArticleAdmin(ModelAdmin, model=Article):
    extra_permissions = {"publish": "Publish articles"}  # codename "articles.publish"

    @classmethod
    async def has_edit_permission(cls, request, obj=None) -> bool:
        if obj is not None and obj.published and not await has_perm(request, "articles.publish"):
            return False
        return await super().has_edit_permission(request, obj)
```

- **Hooks** are async classmethods: `has_view_permission(request, obj=None)`,
  `has_create_permission(request)`, `has_edit_permission(request, obj=None)`
  and `has_delete_permission(request, obj=None)`. Each defaults to the static
  flag (`can_create`, …) **and** the permission. Return `True` to allow;
  anything else refuses. Registration fails if a hook is not an async
  classmethod.
- **`faststudio.has_perm(request, codename)`** checks one codename. The
  permissions were resolved once for the request, so it runs no query.
- **Object-level checks** (`obj`) run on retrieve, edit and delete. A record
  `has_view_permission(request, obj)` refuses is a 404 for all three (and for
  its link counts); an edit or delete refusal of a visible record is a 403.
  **They do not filter lists or choices**: use `visible_rows` for that.
- **`visible_rows(request)`** (async classmethod, ADR-0014) returns a SQL
  criterion selecting the rows the admin may see, or `None` (default: every
  row). It filters lists, counts, choices, labels, single records (404) and
  relation keys in writes (422, like a missing key); a write that would leave
  the record outside it is `403 out_of_scope`. Use
  `faststudio.auth.permissions.current_admin(request)` for owner rules. See
  [auth.md, "Row-level visibility"](auth.md#row-level-visibility).
- **Related models:** an admin who may not view a model sees its keys instead
  of labels in other models' fields, cannot open its choices, and cannot set
  relations to it (the field is readonly for them).
- **Create or delete without view** works through the API only; the model is
  not listed in the UI.

**Writing a permission backend.** Return a `BackendCapabilities` from a
`faststudio_capabilities` property. `permissions` resolves a user to `ALL` or
a frozenset of codenames (`resolve`, once per request; `resolve_accounts`, for
the escalation rules). Keep each to one query and return `ALL` for
superusers. `resolve_accounts` must return an entry for every requested
account that exists, keyed by the same values (an account it leaves out is
treated as possibly holding `ALL` and cannot be edited by others).
`permission_schema` tells FastStudio where users, groups and permissions are
stored; **without it, grants edited in the admin are not checked** (startup
logs a warning).

```python
from faststudio import ALL, BackendCapabilities, FlagAccountGuard
from faststudio.auth.capabilities import PermissionSchema


class MyBackend:
    @property
    def faststudio_capabilities(self) -> BackendCapabilities:
        return BackendCapabilities(
            account_guard=FlagAccountGuard(
                User,
                "id",
                ("is_active", "is_superuser"),
                admin_flag="is_superuser",
            ),
            permissions=self,
            permission_schema=PermissionSchema(
                user_model=User,
                permission_model=Permission,
                codename_field="codename",
                user_permissions="permissions",
                group_model=Group,
                user_groups="groups",
                group_permissions="permissions",
            ),
        )

    async def resolve(self, session, user): ...
    async def resolve_accounts(self, session, keys): ...
```

**Password helpers for backends** (`faststudio.auth.passwords`, public):
`hash_password` / `hash_password_async` (argon2id), `verify_password_async`,
`is_password_hash`, and `dummy_verify_async` with `prepare_dummy_hash` (call
it at startup) to spend the same time on unknown accounts, as the
`AuthBackend` protocol requires. The async variants run off the event loop.

**Escalation rules.** When users, groups or permissions are edited in the
admin, FastStudio refuses (403) any write by an admin who does not hold every
permission that would change the superuser-like flag, touch an account
holding every permission, or give anyone a codename the admin does not hold,
from either side of a relationship. The check is deliberately conservative:
adding a codename the admin lacks to a group is refused even if every member
already holds it. Declare every writable side in the `PermissionSchema`:
registering a writable many-to-many over a declared association table that
the schema does not name, or another mapping of a declared table (an alias of
the permission table, say), fails at `register()`.

A backend that still implements 0.1.1's private guard methods (`guards`,
`before_write`, `check_model`) without `faststudio_capabilities` fails at
startup: wrap its rules in an `AccountGuard` (or use `FlagAccountGuard`) and
return it as `BackendCapabilities(account_guard=...)`. Creates now reach the
guard too (`WriteIntent.action == "create"`).

## Command line (`faststudio`)

The `faststudio` command manages accounts and permissions. `--app`
(`module.path:attr`, imported from the current directory) names your `Admin`
instance, your FastAPI application, or a zero-argument factory returning
either (e.g. `main:create_app`). For an application, the one `Admin` mounted
on it is used; with none or several mounted, the command stops and lists
them (point `--app` at the `Admin` itself then). The application's lifespan
never runs, and the CLI never creates tables: run your migrations first.

| Command | Does |
|---|---|
| `faststudio createadmin --app main:admin [--username U] [--set FIELD=VALUE ...]` | Creates an active account with every permission (`ModelUserBackend`: its active/admin flags; `contrib.auth`: a superuser). Asks for required columns without a default (e.g. `email`); `--set` gives text columns. |
| `faststudio changepassword USERNAME --app main:admin` | Sets a new password; the account is signed out everywhere. When the auth backend refuses the change (`WriteRefused`), it prints `Password not changed: <reason>`, changes nothing and exits with code 1. |
| `faststudio syncpermissions --app main:admin [--dry-run] [--prune [--yes]]` | Creates a permission for every `<identity>.<action>` and `extra_permissions` entry, updates names, and lists stale codenames (no registered model produces them, e.g. after renaming an `identity`) and orphaned ones (stale but still granted). One transaction; idempotent. Deletes stale permissions and their grants only with `--prune`, after confirmation or `--yes`. |
| `faststudio checkusers --app main:admin [--fix [--yes]]` | `contrib.auth`: reports usernames whose normalized form drifted and case-insensitive collisions; `--fix` repairs drift that does not collide, after confirmation or `--yes`. |
| `faststudio pruneaudit --app main:admin --older-than DAYS [--yes]` | deletes audit events older than DAYS days (1 to 36 500) through the sink's `prune()` (`contrib.audit`), after confirmation or `--yes`, and records a `cli:pruneaudit` event. Exit code 2 when the sink has no `prune`. |
| `faststudio clearsessions --app main:admin` | deletes expired and idle server-side sessions through the store's `clear_expired()` (`contrib.sessions`) and records a `cli:clearsessions` audit event. Exit code 2 when the store has no `clear_expired`. |
| `faststudio pruneuploads --app main:admin --older-than DAYS [--dry-run] [--yes]` | deletes stored files older than DAYS days (1 to 36 500) that no upload column of a registered model references, through the storage's `keys()` (`LocalStorage` has one); `--dry-run` only lists them. Asks first unless `--yes`, and records a `cli:pruneuploads` audit event. Exit code 2 when no storage is configured or it has no `keys()`; 1 when a file could not be deleted or the audit log could not record the run, in which case other files may already be deleted (each failure is printed). A storage root must belong to one `Admin`. |

- **Passwords** are only asked interactively, twice, and checked by the
  backend's validators. They are never read from arguments or environment
  variables; `--yes` only answers confirmations. Without a terminal, a
  command that needs input refuses.
- **Exit codes:** 0 success, 1 the command refused or failed (nothing is
  changed), 2 usage error (bad arguments, `--app` not found, input needed
  without a terminal), 130 interrupted with Ctrl-C (nothing is changed).
  Database errors are reported by type only.
- `Admin(..., sync_permissions_on_startup=True)` runs the sync (never
  `--prune`) on the first admin request instead. Several workers or
  replicas starting at once are fine: concurrent inserts of the same
  permission are skipped, and a deadlock victim is retried after a short
  backoff (at most 5 attempts within about 2 seconds), without logging.
  Other failures, lock-wait timeouts included, are logged (type only) and
  retried after 30 seconds; requests are served meanwhile.
- `--app` calls a factory but never starts the application: what its
  lifespan sets up (for example a database URL fetched at startup) is not
  seen. Point `--app` at an `Admin` built with the right engine in that case.

## Users, groups and permissions (`contrib.auth`)

`faststudio.contrib.auth` stores admin accounts, groups and permissions in
tables FastStudio declares on your own SQLAlchemy base:

```python
# main.py
import os

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import DeclarativeBase

from faststudio import Admin
from faststudio.contrib.auth import AuthModels, DatabaseAuthBackend


class Base(DeclarativeBase):
    pass


auth = AuthModels(Base)  # faststudio_user, faststudio_group, faststudio_permission, ...
# Read the database URL (and its password) from the environment, never from code
engine = create_async_engine(os.environ.get("DATABASE_URL", "sqlite+aiosqlite:///app.db"))
app = FastAPI()
# secret_key defaults to the FASTSTUDIO_SECRET_KEY environment variable
admin = Admin(app, engine=engine, auth_backend=DatabaseAuthBackend(auth))
# admin.register(...) your own models here
```

> **These are admin staff accounts, not your application's users.** Every
> active user in these tables can sign in to the admin. Never store your
> application's end users (customers, members) here.

**First setup**, in this order:

1. Export `FASTSTUDIO_SECRET_KEY` (see "Generating a secret key"). Every
   step below imports `main.py`, which builds the `Admin`, and that needs
   the key.
2. Create the tables with Alembic (`pip install alembic`):
   ```bash
   alembic init -t async migrations
   ```
   Keep credentials out of `alembic.ini` (it is usually committed): leave
   its `sqlalchemy.url` unused and take the URL from your app instead. In
   `migrations/env.py` replace `target_metadata = None` with:
   ```python
   from main import Base, engine

   target_metadata = Base.metadata
   url = engine.url.render_as_string(hide_password=False)
   config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
   ```
   Then:
   ```bash
   alembic revision --autogenerate -m "admin tables"
   alembic upgrade head
   ```
3. `faststudio createadmin --app main:admin` creates the first superuser
   (it asks for the username and the password twice).
4. `faststudio syncpermissions --app main:admin` creates a permission for
   every registered model. Run it again after registering new models (or
   use `sync_permissions_on_startup=True`).
5. `uvicorn main:app`, open `/admin` and sign in as the superuser. To give
   someone restricted access, create a group with the permissions it needs
   (for example `notes.view` only), create the user in that group with
   "Is superuser" left off, and use "Set password" on the user.

- **Tables.** Create them with your migrations: Alembic autogenerate sees
  them because they live on your `Base` (`table_prefix=` changes the
  `faststudio_` prefix). Association tables cascade deletes.
- **Sign-in.** Any active user may sign in. Usernames are compared in a
  normalized form (NFKC, case-folded): `Admin`, `admin` and full-width
  variants are the same account, and cannot be created twice (409).
  `last_login` is recorded.
- **Permissions.** Superusers hold every permission. Other users hold the
  permissions granted to them and to their groups, resolved with one query
  per request. The escalation rules apply to every edit of users, groups and
  permissions. The last active superuser cannot be deactivated, demoted or
  deleted, and nobody can do that to their own account.
- **Passwords.** New users get an unusable password: they cannot sign in
  until one is set, with "Set password" (by a superuser) or the CLI.
  The password endpoints are on. `password_validators=` works as for
  `ModelUserBackend`.
- **Permission rows** follow your registered models (`<identity>.<action>`
  and `extra_permissions`); `faststudio syncpermissions` creates them.
  The permissions admin is read-only.

**Customizing the admins.** By default the users, groups and permissions
admins are registered for you. To change them, turn that off and register
subclasses of the exported defaults:

```python
from faststudio.contrib.auth import group_admin, permission_admin, user_admin

admin = Admin(app, engine=engine, auth_backend=DatabaseAuthBackend(auth, register_admins=False))


class StaffAdmin(user_admin(auth)):
    list_display = ("id", "username", "email", "last_login")


admin.register(StaffAdmin)
admin.register(group_admin(auth))
admin.register(permission_admin(auth))
```

`password_hash` and `session_token` must stay excluded: registration fails
otherwise. Customize only this way: with automatic registration on, the
registered classes are not reachable from your code.

`username_normalized` is kept in sync when `username` is assigned through
the ORM (the admin, the CLI, `user.username = ...`). Core `update()` or bulk
statements bypass it: always change usernames through the ORM. Run
`faststudio checkusers --app main:admin` (for example in CI) to find drift
and case-insensitive collisions; `--fix` repairs what it safely can.

## Deep pagination

Lists page with SQL `OFFSET`, and the database reads and discards every
skipped row, so page 40 000 of a large table costs far more than page 1.
FastStudio therefore stops at `max_list_offset` (default 10 000) rows:

- A page is reachable while its offset, `(page - 1) * page_size`, is **less
  than** `max_list_offset`. The last reachable page is
  `ceil(max_list_offset / page_size)`: with the default cap that is page 400
  at 25 rows per page, page 334 at 30, and page 100 at 100.
- The relation picker (choices endpoint, 20 rows per page) follows the same
  rule: page 500 is its last page by default.
- A request past the last reachable page gets `400 invalid_query`. The UI
  stops its pagination there and tells the admin to narrow the results.

To reach older rows, search, filter or sort the list (for example by newest
first) instead of paging. Raise `max_list_offset` only if your database
handles the deeper scans (an index on the sort column helps), up to
10 000 000. Response shapes do not change.

## Generating a secret key

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Store it in your secret manager or environment; never commit it. FastStudio
refuses to start if the key:

- is missing or not a string, or has leading/trailing whitespace;
- is shorter than 32 characters, or shorter than 43 if it looks hand-written
  (characters outside base64/base64url/hex, or a passphrase of 3+ lower- or
  title-case words joined by `-`/`_`);
- contains a placeholder (`changeme`, `secretkey`, `example`, `password`,
  `faststudio`, ... anywhere, or `admin`, `secure`, `super`, `qwerty` as a
  separate word);
- contains a run of 8+ sequential or keyboard-row characters (`abcdefgh`,
  `12345678`, `qwertyui`, also reversed);
- uses fewer than 11 distinct characters.

These checks catch common mistakes but cannot prove randomness: always generate
the key. Rotating the key signs everyone out.

## Localized text

The [languages guide](i18n.md) covers locales end to end: how the language
is chosen, what is translated, Uzbek spelling and a full example. In short:
with more than one locale (`Admin(locales=...)`), host text can be given per
locale. These options take `faststudio.i18n.LocalizedText`, a plain `str`
(used in every locale) or a mapping from built-in locale codes to texts:
`Admin(title=...)`, `ModelAdmin.name`, `name_plural` and the values of
`column_labels` and `help_texts`, the labels of `choice_labels`
([Enum choice labels](#enum-choice-labels)), `@action(label=..., confirm=...)`,
and the `title` of dashboard widgets.

```python
from faststudio.actions import action


class OrderAdmin(ModelAdmin, model=Order):
    name = {"en": "Order", "ru": "Заказ", "uz": "Buyurtma"}
    name_plural = {"en": "Orders", "ru": "Заказы", "uz": "Buyurtmalar"}
    column_labels = {"total": {"en": "Total", "ru": "Сумма"}}


@action(label={"en": "Ship", "ru": "Отправить"}, permission="edit")
async def ship(request, session, objects): ...
```

- Each request uses the text for its locale, then the `default_locale`
  text, then the `"en"` text. A mapping must have a text for
  `default_locale` or `"en"` (checked at startup: `Admin(...)` for the title
  and widgets, `register()` for `ModelAdmin` options and actions).
- Keys must be built-in locales (`"en"`, `"uz"`, `"ru"`); any other key is a
  `ConfigurationError`, so a typo never passes silently. Keys of locales the
  admin does not use are accepted and ignored.
- Each text passes the same checks as a plain string for that option.
- `name_plural` is required when `name` has texts for locales other than
  `"en"`: the default plural is English.
- Exports, permission descriptions (`"Can export orders"`) and `Admin.title`
  use one fixed text: exports and `Admin.title` the `default_locale` text,
  permission descriptions the `"en"` text (else the default one).
- Your own messages (action results, `ActionRefused`, a guard's
  `WriteRefused`) are plain strings; in code that receives the admin
  request (actions, `visible_rows`, the `has_*_permission` hooks), choose
  them with `faststudio.i18n.request_locale(request)`.

**In the browser.** With more than one locale, the account bar and the login
page show a language switcher, each language named in itself. The first
visit uses the language the server chose from the browser's
`Accept-Language`; a choice made in the switcher is kept in the browser
(`localStorage["faststudio:locale"]`, nothing is stored on the server; the
light or dark theme choice is kept the same way in
`localStorage["faststudio:theme"]`) and
wins on later visits while it is still one of `locales`. The SPA sends the
chosen locale as `Accept-Language` on every API call, so `/meta`, lists,
messages and validation errors follow it; file links are navigations and
carry the browser's own header, and exports always use `default_locale`.
Dates, numbers and file sizes are formatted in the chosen locale. A switch
reloads every view, and the login form's checks follow it at once; other
messages already on screen from an earlier save or request keep the
language they were made in until the next attempt. With a single locale
there is no switcher.

### Enum choice labels

An enum column's choices are labelled with their humanized member names
(`IN_PROGRESS` is "In progress") in every language. `choice_labels` gives
your own labels, per locale if you like (ADR-0033):

```python
import enum


class ProductStatus(enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class ProductAdmin(ModelAdmin, model=Product):
    choice_labels = {
        "status": {
            ProductStatus.PUBLISHED: {
                "en": "Published",
                "uz": "Nashr qilingan",
                "ru": "Опубликован",
            },
            "DRAFT": {"en": "Draft", "uz": "Qoralama", "ru": "Черновик"},
            # ARCHIVED is left out: it stays "Archived" in every language.
        },
    }
```

- **Fields.** Each key is an enum column of the model (`sqlalchemy.Enum`,
  also behind a `TypeDecorator`), visible (not in `exclude`).
- **Choices.** Each inner key is an enum member, or the choice's wire
  value: the member **name** for a Python enum (`"DRAFT"`), or the string
  of a `sqlalchemy.Enum` declared with strings (`Enum("draft",
  "published")`). Naming the same choice twice, once as a member and once
  as its name, is an error. For a `StrEnum` (or any enum whose values are
  strings), a key equal to a member's value but not to its name fails, and
  the message names the member: the wire uses names, not values.
- **Labels.** A plain `str` (every locale) or a mapping per locale, with
  the same rules as `column_labels` ([Localized text](#localized-text)): at
  most 100 characters, no control or invisible formatting characters, a
  text for `default_locale` or `"en"`.
- **Partial.** Choices you leave out keep their humanized name.
- **Type annotations.** The option is typed
  `ClassVar[Mapping[str, Mapping[enum.Enum | str, LocalizedText]]]`. A
  mapping's key type must match exactly for mypy, so annotate the inner
  mapping as `dict[enum.Enum | str, LocalizedText]`, not
  `dict[ProductStatus, ...]`; an unannotated literal needs nothing.
- **Where they show.** List cells, the record page, the form select (and
  the `radio` widget), list filters, dashboard charts and their "Show as
  table" view, all in the request's language.
- **Labels only.** Wire values never change: filters
  (`filter[status]=PUBLISHED`), writes, list and record data, exports and
  stored data keep the member names. Exports write values, as before; only
  their headers are localized (in `default_locale`).
- **Refused at startup** (`ConfigurationError`): an unknown or excluded
  field, a relationship, a field that is not an enum column, an Enum
  **foreign key** (its values are keys of another table, so it has no
  choices of its own), an unknown choice, an empty mapping, and a field
  mapped by a `FieldAdapter`: an adapter's `choices` carry its labels, so a
  field never has two sources of labels.

## `ModelAdmin` options

Declare with `class UserAdmin(ModelAdmin, model=User)` and register with
`admin.register(UserAdmin)` or the `@admin.register` decorator. Field names are
the model's **attribute** names (not database column names). All options are
validated by `register()`; mistakes raise `ConfigurationError` naming the class
and option.

**Unknown public class attributes are rejected**, so a misspelled option such
as `exclude_fields` can never silently leave a column exposed. Name your own
class attributes with a leading underscore (`_cache = ...`); methods,
properties and class/static methods are allowed. Misspellings (`list_filters`)
and Django/SQLAdmin names (`list_per_page`, `column_details_exclude_list`,
...) are reported with a suggestion; options FastStudio does not support
(`fields`, `fieldsets`, `list_editable`, ...) say so.

At registration FastStudio logs a warning for visible fields whose names look
sensitive (`password`, `hash`, `secret`, `token`, `api_key`, `salt`, `otp`).
Add them to `exclude`. It also warns when `can_create` is enabled but a
required database column can never be supplied (excluded, readonly or of an
unsupported type).

Field metadata sent to the admin UI includes scalar column **defaults** and
help text: `ModelAdmin.help_texts`, else the column **comment**. Don't put
secrets in any of them.
Columns maintained by the database or SQLAlchemy (`onupdate`, `Sequence`,
`Computed`, `Identity`, triggers, version id, polymorphic discriminator) are
read-only automatically. Custom `TypeDecorator`s that convert values are shown
read-only (see `docs/api-contract.md`).

| Option | Default | Notes |
|---|---|---|
| `identity` | table name | URL slug: 1–64 of `a-z 0-9 _ -`, starting with a letter or digit; unique. The default is the mapped table's name without its schema (`billing.invoice` gives `invoice`), and a single-table subclass gets its parent's table name, so register one of them with an explicit `identity`. A table name with uppercase letters, a leading `_` or more than 64 characters needs an explicit `identity`. The identity is part of every permission codename (`<identity>.view`): changing it later moves the grants, so set it explicitly for schema-qualified tables |
| `name` / `name_plural` | humanized model class name / simple English plural | display labels, ≤ 100 chars, no control or invisible formatting characters; each a str or a mapping per locale ([Localized text](#localized-text)); `name_plural` is required when `name` has texts for locales other than `"en"` |
| `icon` | `None` | sidebar icon, one of: `box`, `building-2`, `calendar-days`, `credit-card`, `database`, `file`, `file-text`, `folder`, `globe`, `image`, `key`, `mail`, `map-pin`, `message-square`, `package`, `settings`, `shopping-cart`, `tag`, `user`, `users`. Other names show the default `database` icon |
| `list_display` | PK + next 4 visible columns | columns shown in the list |
| `search_fields` | `()` | string/text columns only (not enums), case-insensitive contains |
| `list_filter` | `()` | boolean, enum, foreign-key, date, datetime and number columns (see [List filters](#list-filters)) |
| `ordering` | `()` | default sort, e.g. `["-created_at", "email"]` |
| `page_size` | `25` (or `max_page_size` if smaller) | 1 … `Admin(max_page_size=...)`; an explicit larger value is an error |
| `readonly_fields` | `()` | shown, never writable |
| `exclude` | `()` | never shown, searched, filtered, sorted or writable; cannot appear in any other option; the primary key cannot be excluded; every attribute mapped to an excluded column must be excluded too |
| `column_labels` | `{}` | `{field: label}` display labels; each label a str or a mapping per locale ([Localized text](#localized-text)) |
| `choice_labels` | `{}` | `{field: {choice: label}}` labels for the choices of enum columns; a choice is an enum member or its wire value (member name, or the string of a string `Enum`); each label a str or a mapping per locale; choices left out keep their humanized name; labels only, wire values never change (see [Enum choice labels](#enum-choice-labels)) |
| `help_texts` | `{}` | `{field: text}` help text shown under the form field, replacing the column comment; each text a str or a mapping per locale ([Localized text](#localized-text)), at most 500 characters counted before surrounding whitespace is stripped, no control or invisible formatting characters; a column comment used instead is cleaned rather than refused (control and invisible formatting characters dropped, line breaks and tabs turned into spaces, cut to 500 characters); fields as for `column_labels` (opted-in many-to-many fields included, excluded fields refused); **published to the browser** |
| `many_to_many` | `()` | many-to-many relationships shown as editable fields; each must be a plain association table (see [Many-to-many fields](#many-to-many-fields)); unlisted relationships stay invisible |
| `many_to_many_limits` | `{}` | most related keys per many-to-many field, default 500, 1–10 000; keys must be listed in `many_to_many` |
| `related` | `()` | one-to-many relationships shown as panels of child records on the record page (see [Related panels](#related-panels)) |
| `extra_permissions` | `{}` | custom permissions as `{key: description}`; codename `"<identity>.<key>"`, key `[a-z][a-z0-9_]{0,40}`, not an action, codename ≤ 100 characters (see [Permissions](#permissions)) |
| `actions` | `()` | bulk and row actions: `@faststudio.actions.action` functions, and `"delete_selected"` for the built-in bulk delete; not allowed (except `"delete_selected"`) on admin account, group or permission models (ADR-0015; see [auth.md, "Actions"](auth.md#actions)) |
| `audit_redact` | `()` | fields the audit log records as `"[redacted]"` (ADR-0016); the auth backend's secret fields are always redacted, excluded fields never recorded |
| `widgets` | `{}` | built-in widgets per field: `textarea`, `email`, `url`, `tel`, `color` (string), `radio` (enum, boolean), `code` (text, json); checked against the field type at registration; UI hints only (ADR-0019) |
| `can_create` / `can_edit` / `can_delete` | `True` | static switches per model (`bool`); with a permission backend, the admin also needs the permission |
| `can_export` | `False` | allow exporting the list as CSV (`bool`); adds the permission `"<identity>.export"`, needed with the view permission (see [Export](#export)) |
| `export_fields` | `None` | exported columns; `None` exports `list_display`. Columns only, never excluded fields or many-to-many fields (see [Export](#export)) |
| `uploads` | `{}` | file and image fields, e.g. `{"photo": Upload(kind="image")}` (`faststudio.storage.Upload`; ADR-0023). Each names a string or text column (`String(133)` or longer) that stores a key FastStudio generates; needs `Admin(storage=...)` |

List options must be lists or tuples: `search_fields = "email"` is an error
(use `["email"]`). Models with a composite primary key are supported
(ADR-0020): every key column is shown first in the default list, none can be
excluded, and records are addressed by one key string (see
[api-contract.md](api-contract.md#record-keys)). Admin account, group and
permission models need a single-column key, and a composite-key model whose
key references two of those models (an association class over an undeclared
user–group or other schema link) is refused; a foreign key to a model with a
composite key is shown as a plain value, and many-to-many sides need
single-column keys (ADR-0010).
Joined-table inheritance models are supported. Attributes defined by SQL
expressions or by columns of other tables are not fields. Columns whose type
depends on the database dialect (`with_variant`, or a `TypeDecorator`
overriding `load_dialect_impl` that loads a different type on some dialect)
are read-only and cannot be used in `search_fields` or `list_filter`.

A `load_dialect_impl` override is classified by its `impl` only if it
stores the same type everywhere FastStudio can check. FastStudio calls it
with the dialect of every driver SQLAlchemy registers for SQLite,
PostgreSQL, MySQL, MariaDB, SQL Server and Oracle, and with a generic
dialect, each at an unknown, the oldest and the newest server version. On
each, the override must return, without raising, a type of exactly the
`impl`'s class (no `TypeDecorator`, no subclass, no variants) with the same
parameters FastStudio reads: `collation` for strings; members, enum class,
`native_enum`, `values_callable` and length for `Enum`; `timezone` for
`DateTime` and `Time`; `asdecimal`, precision and scales for `Numeric` and
`Float`; `as_uuid` and `native_uuid` for `Uuid`; `none_as_null` for `JSON`.
Other classes (`Integer` and its subclasses, `Boolean`, `Date`) must match
exactly, and any class not listed here stays read-only. A string's length
alone may differ: FastStudio then publishes and enforces the smallest
length any dialect stores. SQLModel's `AutoString` qualifies (a `str`
without `max_length` gets 255, its length on MySQL and MariaDB). Most
overrides that wrap their result in `dialect.type_descriptor(...)` do not,
because some drivers adapt the class.

The probe dialects are not connected to a database: an override that reads
state they do not have (connection settings, `sql_mode`, options given to
`create_engine`, a third-party dialect it names) is not seen, and is
classified by its `impl`. Failures are logged at debug level on
`faststudio.introspection` (the type and dialect names only).
