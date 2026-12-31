# Upgrading

## 1.1.1 → 1.1.2

```bash
pip install -U faststudio
```

**No changes are required.** 1.1.2 is a patch release: it fixes bugs and
adds, renames, deprecates and removes nothing.

### Check these if they apply to you

- **A foreign key whose type is wider than its target's key.** A value
  that fits the foreign-key column but not the target's key column is now
  a `422 validation_error` with issue type `foreign_key`, like a missing
  key, without querying the target, for every key type: an integer outside
  the target's 16-, 32- or 64-bit range (unsigned for MySQL's `SMALLINT`,
  `INT` and `BIGINT UNSIGNED`) or its `Numeric` digits, a decimal that is
  not a whole number within an integer key's range, or a string longer than
  its `String(n)`.
  Before, PostgreSQL answered `500` for an integer beyond the target's range
  (a `BigInteger` foreign key pointing at an `Integer` key), and on
  PostgreSQL and MySQL the other cases were already a `422` after a query.
  On MySQL and MariaDB, a fraction for a registered target's `Numeric()`
  key (`DECIMAL(10,0)`) is refused before the query too. SQLite
  does not enforce these types: there, a target row stored outside the
  admin with a key beyond its column's portable range or length can no
  longer be chosen (its URL was already refused for an integer key)
  ([#191](https://github.com/bekzod818/faststudio/issues/191)).
- **A many-to-many association column narrower than the target's key**
  (an `Integer` link column for a `BigInteger` key, a `String(5)` one for
  a `String(20)` key). A key the column cannot hold is now a
  `422 validation_error` with issue type `foreign_key`. Before, PostgreSQL
  answered `500` and MySQL a `422` with issue type `database`; SQLite,
  which does not enforce these types, stored the key. On SQLite, such a
  record that already links a key beyond the column's portable range (or
  longer than its length) cannot save that field until the link is
  removed outside the admin.
- **Stored values wider than the target's key** (written outside the
  admin, without a database foreign key) no longer make lists, records,
  exports and dashboards answer `500` on PostgreSQL: they get no label
  and show as their key. On SQLite, which stores such values and could
  find a target row for them, they now lose their label too.

## 1.1.0 → 1.1.1

```bash
pip install -U faststudio
```

**No changes are required.** 1.1.1 is a patch release: it fixes bugs and
adds, renames, deprecates and removes nothing.

### Check these if they apply to you

- **MySQL or MariaDB and a `Numeric` without a precision.** These databases
  create such a column as `DECIMAL(10,0)`. A create or update body with a
  fraction or more than 10 integer digits for it (a plain field or a
  foreign key) is now a `422 validation_error` with issue type
  `value_error`, before any query. Before, MySQL rounded the fraction
  (`12.5` was stored as `13`) and refused an eleventh digit only in the
  database. A record key in a URL or an action that such a column cannot
  hold is a `404`, like a missing record. `/meta` is unchanged: the field's
  `precision` and `scale` stay `null`
  ([#179](https://github.com/bekzod818/faststudio/issues/179)).
- **A new startup warning** names a model that has such a column when
  FastStudio cannot tell which database the model is stored in: a
  `session_maker` without a `bind` or `binds` for it, or a `get_bind()`
  that fails at `register()`. The column is then checked as unconstrained,
  as in 1.1.0. Bind the session maker to the engine, or declare
  `Numeric(precision, scale)`.
- **A foreign key whose target key has a smaller precision or scale.** A
  value that fits the foreign-key column but not the target's key column
  (`12.501` in a `Numeric(14, 4)` foreign key pointing at a
  `Numeric(10, 2)` key) is now a `422 validation_error` with issue type
  `foreign_key`, like a missing key, without querying the target. Before,
  PostgreSQL answered `409` or `500`. A client that handled those statuses
  for this case gets the `422` now
  ([#181](https://github.com/bekzod818/faststudio/issues/181)).

## 1.0.x → 1.1

```bash
pip install -U faststudio
```

**No changes are required.** 1.1 adds options and fixes bugs; it
deprecates, renames and removes nothing, and every new option is off by
default ([Stability and support](stability.md)). An app that runs on 1.0
starts on 1.1 with the same routes, session cookie, database schema and
settings, the same supported Python versions (3.11 to 3.14) and no new
runtime dependency. The metadata `schema_version` stays `"1"`.

### Visible in every app

- **The admin looks a little different** (WCAG 2.2 AA,
  [Accessibility](accessibility.md#conformance-statement)). The look is not
  covered by the stability promise, so check any screenshots or visual
  tests you keep:
  - field borders (inputs, selects, text areas, comboboxes) are darker,
    with a new `--fs-input` token; `--fs-border` stays for dividers;
  - a bar chart's "Other" bar uses a new `--fs-chart-other` token;
  - a disabled select looks disabled, like other fields;
  - the sign-in and re-authentication errors use the bordered error style
    of the rest of the admin;
  - lists no longer make the whole page scroll sideways on narrow screens.

  A custom `Theme` keeps working: it sets the primary color, logo, favicon
  and font, and none of these tokens.
- **The admin behaves a little differently for keyboard and screen-reader
  users.** If you test the admin's pages with your own browser tests,
  check these:
  - every page has its own browser tab title, `<page> · <admin title>`;
  - after an in-app navigation, focus moves to the new page's heading;
  - a "Skip to main content" link is the first focusable element;
  - "Save changes" is always enabled: saving an unchanged form shows "No
    changes to save." and sends no request;
  - a dialog that holds a form, such as "Set password", focuses its first
    field;
  - each dashboard "Show as table" button's name ends with its chart's
    title.
- **Rows carry `account_protected`.** List and item rows gain
  `account_protected`, which is `false` unless you turn on protected
  accounts. A custom API client must ignore fields it does not know
  ([API contract](api-contract.md#forward-compatibility)).
- **A decimal that its `Numeric` column cannot hold exactly is refused.**
  These are bug fixes:
  - a record key in a URL that its `Numeric(p, s)` column cannot hold
    (`12.501` or `123456789` on `Numeric(10, 2)`) is `404 not_found`
    before any query, on every route that loads a record by key. On
    PostgreSQL such a key reached another row (`items/12.501` the `12.50`
    row) or failed with `500`. Equal keys in another form (`12.5` for
    `12.50`) still find the row;
  - a create or update body with such a decimal (plain fields, foreign keys
    and many-to-many keys) is `422 validation_error`, issue type
    `value_error`, before any query. On PostgreSQL and MySQL a fraction in
    a `Numeric(p)` column without a scale was rounded, which could store a
    foreign key to another row, and a zero with a huge exponent
    (`0E+999999`) failed with `500`. Inputs refused before keep their
    issue types (`decimal_max_places`, `decimal_max_digits`,
    `decimal_whole_digits`).
- **An upload refused with a `429` that is not FastStudio's busy-upload
  answer** (from a proxy in front of the admin, for example) is no longer
  retried by the admin page: the page shows the message, and the file can
  be chosen again.

### Check these if they apply to you

- **SQLite and `Numeric` columns.** SQLite does not enforce a column's
  precision, so the decimal fixes above change what is accepted there: a
  fraction in a `Numeric(p)` column without a scale, and digits past the
  declared precision, are now refused, and a foreign key that does not fit
  is refused with issue type `value_error` instead of `foreign_key`. A row
  already stored with more digits than its column declares is no longer
  reachable by its key in a URL. Other rows stored that way stay editable:
  the admin page sends only the fields that changed, and a value that is
  not sent is not checked.
- **MySQL and an unconstrained `Numeric`.** MySQL creates it as
  `DECIMAL(10,0)`, so in 1.1.0 a fraction there is still rounded and more
  than 10 integer digits still fail
  ([#179](https://github.com/bekzod818/faststudio/issues/179)). Fixed in
  1.1.1 (see [1.1.0 → 1.1.1](#110--111)); on 1.1.0, declare
  `Numeric(p, s)` on MySQL.
- **An `Enum` foreign-key column** no longer fails `register()` with
  `AssertionError`: you can drop the `readonly_fields` or `exclude` entry
  you added to work around it. Writes to the field take an enum member
  name and refuse anything else (`422`); its list filter stays a `choice`
  filter.
- **A custom `AccountGuard`** needs no change: without the new optional
  `protected_accounts` member, no account is protected
  ([auth.md](auth.md#protected-accounts-in-your-own-backend)).
- **Custom API clients** that read `/meta` meet new `FilterMeta.kind`
  values (`relation`, `date_range`, `datetime_range`, `number_range`) and
  new error codes (`409 protected_account`, `507 storage_full`) only once
  the matching option is turned on. Handle an unknown kind by ignoring the
  filter and an unknown code by its HTTP status
  ([API contract](api-contract.md#forward-compatibility)).

### New in 1.1, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Plain text above the sign-in form (demo credentials, a legal notice), per locale | `Admin(login_notice="...")` | [configuration.md](configuration.md) (the `login_notice` row) |
| Protected accounts: shared logins whose password, sessions, row and links cannot be changed through the admin (`409 protected_account`) | `DatabaseAuthBackend(..., protected_usernames=("viewer",))`, `ModelUserBackend(..., protected_usernames=...)`, `FlagAccountGuard(protected=...)` | [auth.md](auth.md#protected-accounts) |
| Per-client rate limits on writes and exports (`429 rate_limited` with `Retry-After`) | `Admin(write_rate_limiter=..., export_rate_limiter=...)` | [configuration.md](configuration.md#write-and-export-limits) |
| A total size for uploaded files (`507 storage_full`) | `LocalStorage(root, quota_bytes=...)` | [configuration.md](configuration.md#upload-quota) |
| List filters on many-to-one foreign keys, and from / to ranges on `Date`, `DateTime` and number columns | name the column in `list_filter` | [configuration.md](configuration.md#list-filters) |
| Labels for enum choices, per locale | `ModelAdmin.choice_labels = {"status": {Status.DONE: "Done"}}` | [configuration.md](configuration.md#enum-choice-labels), [i18n.md](i18n.md#enum-choices) |

### Before you turn things on

- **Sign-in notice:** it is public. Anyone who can load the sign-in page
  reads it, so never put secrets in it.
- **Protected accounts:** the CLI is not refused
  (`faststudio changepassword` is how an operator recovers such an
  account), and neither is editing the permissions of a group a protected
  account belongs to: give shared accounts no group permissions they
  should not use ([auth.md](auth.md#protected-accounts)). Once a guard can
  protect anyone, `/meta` asks it about every signed-in user, so a guard
  that fails makes the whole SPA answer `500`
  ([auth.md](auth.md#protected-accounts-in-your-own-backend)).
- **Rate limits:** the client is `request.client.host`, as for sign-in.
  Behind a reverse proxy, configure trusted proxy headers
  (`uvicorn --proxy-headers --forwarded-allow-ips=...`); without them
  every visitor is the proxy and shares one budget. Clients behind one NAT
  share a budget too, so size the limits for that. With several workers,
  pass a shared limiter such as `RedisRateLimiter`, with its own `prefix`
  for each limiter ([Redis and Valkey](configuration.md#redis-and-valkey)).
- **Upload quota:** it needs `fcntl` (`quota_bytes` raises
  `ConfigurationError` on Windows), and every process must run on one
  host: several hosts sharing one network filesystem are not supported.
  Keep the root for FastStudio's uploads only, since everything under it
  counts. Each 64 KiB piece of an upload takes one lock and one `fsync`,
  which caps the host's total upload rate
  ([measured](performance.md#upload-quota)); measure it on your disk if
  uploads are large and frequent. Set a
  request body timeout at your proxy, so a stalled upload does not hold
  its reserved bytes for long
  ([Deploying with uploads](configuration.md#deploying-with-uploads)).
- **List filters:** a relation filter's picker appears only when the target
  model is registered and the admin may view it. A datetime range on a
  naive column refuses a value with an offset
  ([Time zones in datetime filters](configuration.md#time-zones-in-datetime-filters)).
  On a large table, index the filtered columns
  ([Performance](performance.md#narrowing-a-search-with-filters)).
- **Enum choice labels:** filters, writes, list and record data, exports
  and stored data keep the member names; only the labels change. For
  mypy, annotate the inner mapping as `dict[enum.Enum | str,
  LocalizedText]`, or leave the literal unannotated.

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
