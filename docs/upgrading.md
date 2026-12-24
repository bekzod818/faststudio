# Upgrading

## 0.8.x → 1.0

```bash
pip install -U faststudio
```

1.0 changes nothing that 0.8 does not warn about, and 0.8 emits no
deprecation warning: the 1.0 API review renamed and removed nothing
([ADR-0030](adr/0030-public-api-at-1-0.md)). An app that runs on 0.8 runs on
1.0 with the same routes, session cookie, database schema, settings and
dependencies. Before you upgrade, check the 0.8 startup log for the
`faststudio` warning about public attributes on your `ModelAdmin` subclasses
(see the helper methods below); if there is none, nothing in your app is
affected.

### What 1.0 adds

- **The stability promise.** From 1.0 the public API follows Semantic
  Versioning: a 1.x release never removes or breaks covered API; a
  deprecated name keeps working, with a warning, until 2.0 (security fixes
  aside). What is covered, and what
  is not, is in [Stability and support](stability.md).
- **A support window.** The latest 1.x minor gets all fixes; each earlier
  1.x minor gets security fixes for 6 months after its successor ships.
  There are no 0.8.x patch releases: fixes ship in 1.0, so upgrade.
- **Helper methods.** If you skipped the 0.8 advice, prefix your own
  `ModelAdmin` helper methods with `_`
  ([why](stability.md#your-modeladmin-helper-methods-need-a-_-prefix)): a
  1.x minor may add a hook with the same name.

## 0.7.x → 0.8

```bash
pip install -U faststudio
```

0.8 is the last 0.x release: **1.0 changes nothing that 0.8 does not
warn about**, and 0.8 itself deprecates nothing (the 1.0 API review renamed
and removed nothing; see [Stability and support](stability.md)). An app
that runs on 0.7 starts on 0.8 with the same routes, session cookie,
database schema and settings, and no new runtime dependency, unless one of
its texts contains a lone surrogate (see below).

### Visible in every app

- **Startup warns about public helper attributes on `ModelAdmin`
  subclasses.** From 1.x, FastStudio may add new hooks to `ModelAdmin` in
  a minor release, and a hook with the name of one of your methods would
  then be called. 0.8 logs a warning on the `faststudio` logger at
  `register()` for each public callable, classmethod, staticmethod,
  property or nested class of your subclass (or of a mixin between it and
  `ModelAdmin`) that is not a FastStudio hook or option. Rename it with a
  `_` prefix: `def make_slug(...)` becomes `def _make_slug(...)`. A mixin
  listed after `ModelAdmin` in the bases is not checked: list mixins before
  `ModelAdmin`, and prefix their helpers with `_` too.
- **A failure after a change is saved no longer answers `503`.**
  - Your own password change answers `204` even when the session store
    fails while issuing the new session. The response then ends this
    browser's session, and the admin page asks you to sign in with the new
    password.
  - A shared rate limiter that cannot reset its counter after a successful
    sign-in or password change is logged, and the request succeeds.
  - A sign-in that fails because the session store is unavailable is no
    longer recorded as a successful sign-in in the audit log.
- **Host messages are sanitized.** The message of a `WriteRefused` is sent
  as plain text, capped at 500 characters, with control and invisible
  formatting characters removed (line breaks too). Column comments shown as
  help text are cleaned too, but a line break or tab becomes a space; they
  are cut to 500 characters, and startup never fails because of a comment.

### Check these if they apply to you

- **A host text with a lone surrogate now fails at startup.** `ModelAdmin`
  labels, names and `help_texts`, `Admin(title=...)`, action labels and
  confirmations, and dashboard titles are checked at startup, which now
  refuses lone surrogates (`\ud800`–`\udfff` on their own) with a
  `ConfigurationError`. Such a text cannot be encoded as UTF-8, so on 0.7
  `/meta` or the page already answered `500`; fix the text.
- **`except FastStudioError`** now also catches `ActionRefused`,
  `WriteRefused`, `RateLimiterUnavailable` and `StoreUnavailable`, so that
  every exception FastStudio defines subclasses `FastStudioError`. A broad
  handler around code that raises them now catches them too.
- **`WriteRefused` accepts only `"last_admin"` and `"self_lockout"`.**
  Another code raises `ValueError` when the exception is created, and an
  off-contract code from a subclass answers `500`. The write is rolled
  back in every case.
- **An `ActionRefused` whose message is not a `str`** still shows the
  generic text, and now logs a warning.
- **`faststudio changepassword`** prints `Password not changed: <reason>`
  and exits with code 1 when the auth backend refuses the change with
  `WriteRefused`; before, the exception escaped with a traceback.
- **`Theme` is declared keyword-only.** Construction does not change, but
  a positional pattern such as `case Theme(primary)` now raises
  `TypeError` ("accepts 0 positional sub-patterns"); use keyword patterns
  (`case Theme(primary=primary)`).
- **A custom `AuthBackend`** must change `auth_version` when the password
  changes and when `rotate_session_token` runs. This was already required
  for stateless sessions; 0.8 logs an error when it does not happen. See
  [auth.md](auth.md#auth_version-in-your-own-backend).
- **Custom API clients** must ignore `export_formats` entries, list-filter
  `kind` values and action `placement` values they do not know. Custom
  `AuditSink`s must accept `source` values they do not know. See
  [API contract](api-contract.md#forward-compatibility).
- **`faststudio.exceptions`** is now a documented public module. Import
  `FastStudioError`, `ConfigurationError` and the new
  `FastStudioDeprecationWarning` from it or from `faststudio`.
- **Deprecation warnings.** Run your tests with
  `pytest -W error::faststudio.FastStudioDeprecationWarning` (see
  [Stability and support](stability.md#how-deprecations-work)) so that
  later 1.x deprecations show up early.

### New in 0.8, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Help text per field, up to 500 characters, which beats the column comment (FastStudio never copies SQLModel's `Field(description=...)` by itself) | `ModelAdmin.help_texts = {"field": "text"}` | [configuration.md](configuration.md#modeladmin-options) |
| The stability promise for 1.0 and the deprecation list | – | [stability.md](stability.md), [deprecations.md](deprecations.md) |
| Python 3.14 support (3.11 stays supported in 1.0) | – | [stability.md](stability.md) |

## 0.6.x → 0.7

```bash
pip install -U faststudio
```

**No changes are required** for an app on an async engine. It starts and
behaves as before: the same routes, responses (apart from the fixes below),
session cookie, database schema and settings, and no new runtime
dependency. `tests/compat/` now also runs a frozen copy of the v0.6.0
README and `examples/basic` (three locales, a theme, uploads and dashboard
widgets) against the current code on every change.

### Visible in every app

These are bug fixes; they change what some requests return or store.

- **Aware datetimes are stored in UTC on SQLite and MySQL.** A
  `DateTime(timezone=True)` value written through the admin with a
  non-UTC offset (`2026-01-02T03:04:05+05:00`) was stored as its wall time
  (`03:04:05`), which reads back as UTC, so it was off by the offset. It is
  now converted to UTC first, as documented. **Rows written earlier this
  way keep their shifted time**: FastStudio does not rewrite them. If your
  admins entered such values on SQLite or MySQL, check those columns.
  PostgreSQL was not affected.
- **A date and time that cannot be expressed in UTC** (such as
  `0001-01-01T00:00:00+05:00`) is refused with `422` and a validation
  issue on that field, instead of failing with `500`.
- **A MySQL lock-wait timeout or deadlock answers `409 conflict`**, as on
  PostgreSQL, instead of `500`. This applies to every MySQL driver, async
  ones included.

### Check these if they apply to you

- **SQLModel `str` fields are now editable strings.** They were read-only
  (`unsupported`) before. On a registered SQLModel model with secret
  columns, such as `password_hash`, `exclude` them in its `ModelAdmin`, as
  for any SQLAlchemy model. See [sqlmodel.md](sqlmodel.md).
- **A `session_maker` of SQLModel's `AsyncSession`** now logs one warning
  when the admin is built: that session's `execute()` emits a
  `DeprecationWarning` on every admin query. Pass `engine=` instead; see
  [sqlmodel.md](sqlmodel.md#sessions).
- **Type annotations.** `Admin(engine=...)` is now typed
  `AsyncEngine | Engine` and `session_maker=` is
  `async_sessionmaker[Any] | sessionmaker[Any]`. Code that passes the old
  types needs no change.
- **Imports from private modules** stay private. 0.7 adds no public module
  and changes no public name.

### New in 0.7, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Sync SQLAlchemy engines (`psycopg2`, psycopg 3, `pymysql`, `sqlite3`), sharing your app's pool | `Admin(engine=create_engine(...))` or `Admin(session_maker=sessionmaker(...))` | [sync-engines.md](sync-engines.md) |
| SQLModel table models | register them like any model | [sqlmodel.md](sqlmodel.md) |
| The documentation website | – | https://bekzod818.github.io/faststudio/ |

### Before you turn things on

- **Sync engines:** a file SQLite database works as it is; an in-memory
  one needs `StaticPool` and `check_same_thread=False`, and startup says
  so if not. The admin shares
  your pool, so size it for both, and keep per-request database state in
  `checkout` or `begin` events with context variables
  ([guide](sync-engines.md#per-request-database-state)). With several
  workers and server-side sessions, use `RedisSessionStore`:
  `DatabaseSessionStore` still needs an async engine.
- **Other ORMs** (Tortoise ORM, Beanie) are not supported
  ([configuration.md](configuration.md#other-orms), ADR-0028).

## 0.5.x → 0.6

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.5 starts and behaves as
before: with the defaults `locales=("en",)` and `theme=None` the admin is
English, has no language switcher and no branding, and sends no new
response headers. The same routes and responses (apart from the items
below), the same session cookie, the same database schema and no new
dependency. `tests/compat/` now also runs a frozen copy of the v0.5.0
README and `examples/basic` against the current code on every change.

### Visible in every app

- **`{base_url}/branding/...` answers `404`.** The path is reserved for
  theme files, also without a theme. Before, it served the admin page,
  whose router then showed its own "not found" page. Nothing links there
  unless you did.
- **Dates, numbers and file sizes** in the admin UI are formatted in the
  admin's language (English by default) instead of the browser's own
  locale, so an English-only admin shows English formats in every browser.
- **The `delete_selected` result message** is now `Deleted: <count>`
  instead of `<count> <name> deleted.`; match on the response's `count`,
  not its text.

### Check these if they apply to you

- **Option types widened from `str` to `LocalizedText`.** `Admin(title=)`,
  `ModelAdmin.name`, `name_plural` and the `column_labels` values,
  `@action(label=, confirm=)` and the `title` of `Metric`, `RecentRecords`
  and `Chart` accept `faststudio.i18n.LocalizedText`: a `str` or a mapping
  of locale to text. Passing strings works as before. Code that **reads
  these attributes back** (`SomeAdmin.name`, `widget.title`, your own type
  annotations or checks) must expect a mapping too, and type checkers will
  say so where you annotate them as `str`. `Admin.title` still returns a
  `str` (the `default_locale` text).
- **`@action` `label` and `confirm`** now refuse control and invisible
  formatting characters (bidi overrides, NUL, zero-width spaces), like
  `ModelAdmin.name` already did. An action with such characters fails at
  startup.
- **API clients** (not the bundled UI) may see new, additive things:
  - `SpaConfig` (the shell's JSON config block) gains `locale`, `locales`,
    `titles`, `logo_url` and `logo_dark_url`, at their defaults (`"en"`,
    `["en"]`, `{}`, `null`, `null`) unless you configure locales or a
    theme; `schema_version` stays `"1"`;
  - with more than one locale, error `message`s and validation issue
    `msg`s follow `Accept-Language`, and responses carry
    `Vary: Accept-Language` and `Content-Language`. Error `code`s and issue
    `type`s and `loc`s never change.
- **The `contrib.auth` and `contrib.audit` admins** set `name`,
  `name_plural` and `column_labels` as mappings for every built-in locale
  (English texts unchanged). A subclass that sets its own `column_labels`
  replaces them; one that hides fields keeps only the labels of fields it
  still shows. A subclass that changes `name` should set `name_plural`
  too (both as strings or both as mappings), or the inherited plural no
  longer matches.
- **Password validator messages** from `validate_password` and the built-in
  validators may be a `str` subclass that the admin translates per request.
  Only `str` behaviour is guaranteed: any `str` operation on them
  (formatting, slicing, `strip()`) gives the English text.
- **Imports from private modules** stay private. 0.6 adds two public
  modules, `faststudio.i18n` (`LocalizedText`, `request_locale`) and
  `faststudio.theme` (`Theme`), and changes no existing public name.

### New in 0.6, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| The admin in Uzbek and Russian, with a language switcher | `Admin(locales=("en", "uz", "ru"))` | [i18n.md](i18n.md) |
| Your labels per language | `name = {"en": "Order", "ru": "Заказ"}`, `name_plural = {"en": "Orders", "ru": "Заказы"}` (and the other `LocalizedText` options) | [i18n.md](i18n.md#your-labels-per-locale), [configuration.md](configuration.md#localized-text) |
| Brand color, logo, favicon and font | `Admin(theme=Theme(primary="#0f766e", logo=Path(...)))` | [theming.md](theming.md) |

### Before you turn things on

- **Locales:** give `name_plural` wherever `name` has non-English texts
  (startup fails otherwise), and let any cache in front of the admin
  respect `Vary`. Exports keep using `default_locale`, whatever the user's
  language.
- **Theme:** colors need 4.5:1 contrast against the admin's backgrounds,
  and file types are checked by content, so try the theme once locally;
  every problem fails at startup with a message saying what to change
  ([troubleshooting](theming.md#troubleshooting)). Theme files are public
  to anyone who can reach the admin's address: serve only files you may
  publish, fonts included.

## 0.4.x → 0.5

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.4 starts and behaves as
before: the same routes and responses (apart from the additions below), the
same session cookie, the same database schema, the same home page, and no
new required dependency (uploads need no `python-multipart`).
`tests/compat/` runs frozen copies of the v0.1.0, v0.2.1, v0.3.1 and v0.4.0
README quickstarts and examples against the current code on every change.

### Check these if they apply to you

- **API clients** (not the bundled UI) may see new, additive things:
  - `/meta` gains `dashboard` (empty without `Admin(dashboard=...)`), and
    each field gains `upload` (null except on upload fields);
  - two field types, `file` and `image`, only on fields listed in
    `ModelAdmin.uploads`; clients that do not know them must show them as
    `unsupported` (read-only), as the contract already requires;
  - three routes: `POST /models/{identity}/fields/{field}/upload`,
    `GET /models/{identity}/items/{pk}/files/{field}` and
    `GET /dashboard/{id}`. Until a model declares uploads or the admin
    declares widgets they do nothing and answer `404` (or `403` where the
    admin lacks the model permission they check first);
  - validation issue types `filename`, `file_type`, `inline`,
    `upload_invalid` and `upload_in_use`, and the existing codes
    `413 payload_too_large`, `429 rate_limited` and `503
    service_unavailable` on the upload routes.
- **A custom `AuditSink`** receives changes of file fields as
  `{"name": ...}` values, and `faststudio pruneuploads` records a
  `cli:pruneuploads` event. Nothing changes until you use uploads.
- **Imports from private modules** stay private. 0.5 adds two public
  modules, `faststudio.storage` and `faststudio.dashboard`, and changes no
  existing public name.

### New in 0.5, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| File and image uploads | `Admin(storage=LocalStorage(root))`, `ModelAdmin.uploads = {"photo": Upload(kind="image")}` | [configuration.md](configuration.md#uploads), [auth.md](auth.md#files-and-the-dashboard) |
| Clean-up of unused files | `faststudio pruneuploads --app main:admin --older-than 7` | [configuration.md](configuration.md#command-line-faststudio) |
| Dashboard widgets | `Admin(dashboard=[Metric(...), RecentRecords(...), Chart(...)])` | [configuration.md](configuration.md#dashboard), [auth.md](auth.md#files-and-the-dashboard) |

### Before you turn things on

- **Uploads need a column per field.** Use a `String(n)` with `n >= 133`,
  or `Text`, that FastStudio may own: it stores a key FastStudio generates,
  and values it did not write read as no file. Add the column with your
  own migration; FastStudio creates no tables or columns.
- **Plan the storage root.** Keep it outside anything a web server serves,
  use one root per admin, back it up with the database, and allow the
  largest `max_bytes` and slow transfers in your reverse proxy (see
  [Deploying with uploads](configuration.md#deploying-with-uploads)).
  Several servers need shared storage or your own `Storage`.
- **Schedule `pruneuploads`.** Files replaced or removed through the admin
  are deleted after the change commits; files left by custom actions, your
  own code, database cascades or abandoned uploads stay until
  `pruneuploads` removes them. Run it with the same `--app` as the server,
  and with `--dry-run` first after changing `uploads` or registration: it
  deletes every file no registered upload field references.
- **Uploading needs `create` or `edit`** on the model, and downloading the
  same access as opening the record; there is no new permission to sync.
- **Widgets follow the model's permissions and `visible_rows`,** not
  per-object view hooks. Each widget is one request per dashboard visit
  (not cached), with one or a few queries; prefer indexed columns for
  `where`, `group_by` and `ordering` on large tables.
- **Date charts are in UTC.** On MySQL with a named session `time_zone`,
  `TIMESTAMP` buckets need the server's time zone tables (see
  [Dashboard](configuration.md#dashboard)).

## 0.3.x → 0.4

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.3 starts and behaves as
before: the same routes and responses (apart from the additions below), the same
session cookie, the same database schema and no new required dependency.
Records with a single-column key keep their exact key form in `Row.pk`,
URLs, action requests and the audit log. `tests/compat/` runs frozen copies
of the v0.1.0, v0.2.1 and v0.3.1 README quickstarts and `examples/rbac`
against the current code on every change.

### Check these if they apply to you

- **API clients** (not the bundled UI) may see new, additive things:
  - `/meta` gains `max_export_rows`, and each model gains `pk_fields` (one
    entry unless the key is composite), `related` (empty unless the model
    sets `related`) and `export_formats` (empty unless the model sets
    `can_export`);
  - the error code `422 export_too_large`, only for models that turn
    export on;
  - one new route, `GET /models/{identity}/export`, which answers `403`
    for models that do not turn export on, and the list route's
    `related_to` and `parent` parameters;
  - changed field flags for key columns declared only on the mapper (next
    item).
- **Key columns declared only on the mapper**
  (`__mapper_args__["primary_key"]`, not `primary_key=True` on the column)
  are now treated like flagged key columns: create-only, or read-only when
  they have a default or are generated, and `FieldMeta.primary_key` is true
  for them. Before 0.4 they were writable on create and update.
- **`ModelUserBackend(session_token_field=...)`** naming a key column
  declared only on the mapper is now refused at startup, as a flagged key
  column already was. Use a non-key string column.
- **Models with a composite primary key**, refused at startup before 0.4,
  now register. If you kept one out of the admin for that reason only, you
  can register it now; account, group and permission models still need a
  single-column key (see [auth.md](auth.md#your-own-permission-backend)).
- **Imports from private modules** stay private. 0.4 adds no public module
  or name; its features are `ModelAdmin` options and one `Admin` argument.

### New in 0.4, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Composite primary keys | register the model | [configuration.md](configuration.md#modeladmin-options), [api-contract.md](api-contract.md#record-keys) |
| Related panels | `ModelAdmin.related = ("lines",)` | [configuration.md](configuration.md#related-panels) |
| CSV export | `ModelAdmin.can_export = True`, `export_fields`, `Admin(max_export_rows=...)` | [configuration.md](configuration.md#export), [auth.md](auth.md#export) |
| Excel export | `pip install "faststudio[excel]"` with export turned on | [configuration.md](configuration.md#export) |

### Before you turn things on

- **Export needs a permission.** With a permission backend, `can_export`
  adds `"<identity>.export"`: run `faststudio syncpermissions` (or set
  `sync_permissions_on_startup=True`) and grant it to the groups that may
  take data out of the admin. `contrib.auth` superusers (or any admin your
  backend grants every permission) can export at once, and so can every
  admin when there is no permission backend.
- **A custom `AuditSink`** receives a new action, `export`, with the model
  set and no record key. Recording fails open: a sink that refuses it only
  logs an error.
- **Export volume.** One export holds up to `max_export_rows` rows
  (default 10,000) and keeps the request's database connection, plus a
  second one for foreign-key labels, until the file is sent. Size the pool
  for concurrent exports; each admin runs one at a time per process.
- **Excel exports and field adapters.** Building a workbook runs adapters'
  `to_wire` in a worker thread; keep it a pure function of its value (see
  [configuration.md](configuration.md#field-adapters-and-widgets)).
- **Related panels need the child registered** with its foreign key shown
  and writable on create; registration explains what is missing.
- **Foreign keys to a composite-key model** stay plain values, and
  `visible_rows` does not check them (ADR-0014, ADR-0020).

## 0.2.x → 0.3

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.2 starts and behaves as
before: the same routes and responses (apart from new keys, below), the same
session cookie, the same database schema, no new required dependency, and
`Time` columns stay read-only. `tests/compat/` runs a frozen copy of the
v0.2.1 README quickstart and `examples/rbac` against the current code on
every change, and checks that the session cookie keeps the 0.1/0.2 format.

### Check these if they apply to you

- **API clients** (not the bundled UI) may see new, additive things:
  - `/meta` gains `max_action_keys`, `ModelMeta.actions` and
    `FieldMeta.widget` (null unless a model sets `widgets`);
  - the field type `time`, only for `Time` columns of an app that opts in
    with `fields.TIME`;
  - the error codes `403 out_of_scope` (a write that would leave the
    admin's `visible_rows`), `409 action_refused` and
    `503 service_unavailable` (a session store or shared rate limiter that
    cannot be reached). None of them occur unless you use the matching
    feature.
- **A custom `RateLimiter`** may raise the new
  `faststudio.RateLimiterUnavailable` when its backend is down: sign-in and
  the password routes then answer `503` instead of `500`. Nothing changes if it does not.
- **Imports from private modules** stay private; the new public modules are
  listed in [architecture.md, "Public API"](architecture.md#public-api).

### New in 0.3, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Row-level visibility | `ModelAdmin.visible_rows(request)` returns a criterion | [auth.md](auth.md#row-level-visibility) |
| Bulk and row actions | `@faststudio.actions.action` functions in `ModelAdmin.actions`, `"delete_selected"` | [auth.md](auth.md#actions) |
| Audit log | `audit = AuditModels(Base)`; `Admin(audit_log=DatabaseAuditSink(audit))`; `admin.register(audit_admin(audit))` | [auth.md](auth.md#audit-log) |
| Server-side sessions | `Admin(session_store=...)` (`InMemorySessionStore`, `contrib.sessions`, `contrib.redis`) | [auth.md](auth.md#server-side-sessions) |
| Shared rate limits | `Admin(rate_limiter=..., client_rate_limiter=...)`, `pip install "faststudio[redis]"` | [configuration.md](configuration.md#redis-and-valkey) |
| Field adapters, `time`, widgets | `Admin(field_adapters=[...])`, `fields.TIME`, `ModelAdmin.widgets` | [configuration.md](configuration.md#field-adapters-and-widgets) |
| New commands | `faststudio pruneaudit`, `faststudio clearsessions` | [auth.md](auth.md#command-line) |

### Before you turn things on

- **New tables.** `contrib.audit` and `contrib.sessions` declare their
  tables on your `Base`; FastStudio never creates them. Generate a migration
  (Alembic autogenerate sees them) or run `Base.metadata.create_all`.
- **A session store signs everyone out once.** Stateless cookies are not
  accepted in store mode. Turning the store off again makes older stateless
  cookies valid until they expire: rotate `FASTSTUDIO_SECRET_KEY` then.
- **The audit log fails closed.** While the sink cannot write, admin data
  changes answer `500` and are rolled back, and so do the CLI commands that
  record events. Monitor the `faststudio.audit` logger.
- **Redis** needs Redis 7.0+ or Valkey 7.2+, a single server or a replica
  set (not Redis Cluster for sessions), and `maxmemory-policy noeviction`.
- **`visible_rows` replaces object-level hiding for lists.** Rows hidden only
  by `has_view_permission(request, obj)` still appear in lists, choices and
  the audit log; move such rules into `visible_rows`.

## 0.1.x → 0.2

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.1 starts and behaves as
before: its admins keep every permission, its database schema is untouched,
and signed-in admins stay signed in (the session cookie format is unchanged
unless you turn on the new idle timeout). This is tested on every change:
`tests/compat/` runs a frozen copy of the v0.1.0 README quickstart and
example app against the current code, including a session cookie issued the
v0.1 way. The upgrade from 0.1.1 to 0.2 with the unchanged v0.1 quickstart
was also checked by hand before the release.

### Check these if they apply to you

Most apps are not affected. The full list is under "Changed" in
[CHANGELOG.md](https://github.com/bekzod818/faststudio/blob/main/CHANGELOG.md).

- **A custom auth backend that overrode `ModelUserBackend`'s private guard
  methods** (`guards`, `before_write`, `check_model`, `protected_fields`):
  those methods are gone, and a backend that still implements 0.1.1's
  private account-guard methods without `faststudio_capabilities` now fails
  at startup instead of silently losing its guard. Move the rules into an
  `AccountGuard` (or use `FlagAccountGuard`) returned from
  `faststudio_capabilities` ([auth.md](auth.md#your-own-permission-backend)).
  Creates now reach the guard too (`WriteIntent.action == "create"`).
- **A custom `RateLimiter`** sees an extra kind of key (per client and
  matched account). Treat keys as opaque strings; the protocol is unchanged.
- **API clients** (not the bundled UI): a write sent with an expired session
  cookie now gets `401 not_authenticated` instead of `403 csrf_failed`.
  When only an account's login budget is used up (another spelling of the
  same account was throttled), login answers `401 invalid_credentials`
  rather than `429`.
- **Imports from private modules:** in a public module the public names are
  exactly its `__all__`; everything else, and `faststudio.api` as a whole,
  is private ([architecture.md, "Public API"](architecture.md#public-api)).

### New in 0.2, all opt-in

| Feature | Turn it on |
|---|---|
| Many-to-many fields | `ModelAdmin.many_to_many = ("tags",)` ([configuration.md](configuration.md#many-to-many-fields)) |
| Users, groups and permissions | `faststudio.contrib.auth` ([auth.md](auth.md)) |
| Per-model permission hooks | `has_view_permission` and friends on a `ModelAdmin` |
| Command line | `faststudio createadmin`, `changepassword`, `syncpermissions`, `checkusers` |
| Idle timeout | `Admin(..., session_idle_timeout=1800)` (a 5-item cookie; older cookies stay valid) |
| Sign out everywhere | built into `contrib.auth`; `ModelUserBackend(..., session_token_field="session_token")` (signs everyone out once when turned on) |
| Password endpoints | built into `contrib.auth`; `ModelUserBackend(..., password_endpoints=True)` |

### Moving from `ModelUserBackend` to `contrib.auth`

There is no automatic migration: the two keep accounts in different tables.

1. Add `AuthModels(Base)` and create its tables with your migrations.
2. Switch the `Admin` to `DatabaseAuthBackend(auth)`, then run
   `faststudio createadmin` and `faststudio syncpermissions`.
3. Recreate the other admins in the admin UI and set their passwords there
   ("Set password"). If you prefer a script, copy only the rows that were
   active admins (every active `contrib.auth` user can sign in), create them
   through the ORM (so the normalized username is set) and copy their
   argon2id hashes. Make superusers deliberately and put everyone else in
   groups. Copied hashes skip the password validators; ask for a new
   password later if that matters.
4. Remove the old user model's `ModelAdmin` if it was only there for admin
   accounts.
