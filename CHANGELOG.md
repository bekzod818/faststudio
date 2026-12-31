# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
While in `0.x`, minor releases may contain breaking changes; they are always
listed under **Changed** or **Removed** with migration notes. From 1.0, the
stability promise and the deprecation policy in `docs/stability.md` apply.

## [Unreleased]

### Tests

- A v1.1.2 compat snapshot (`tests/compat/v1_1_2/`) runs the v1.1.2 README
  quickstart, with no warning, and `examples/basic` as released: localized
  enum choice labels with unchanged wire values, and relation and range
  list filters (in lists, the choices endpoint and exports). It also runs
  that example with the 1.1 options the README documents switched on:
  `login_notice`, a protected account (`409 protected_account`), write and
  export rate limits (`429 rate_limited` with `Retry-After`) and an upload
  quota (`507 storage_full`).

## [1.1.2] - 2026-12-31

### Fixed

- A foreign-key value that fits its own column but not the target's key
  column is refused with `422 validation_error` (issue type `foreign_key`),
  like a missing key, without querying the target, for every key type, not
  only decimals (#181): an integer outside the target key's portable range
  (16, 32 or 64 bits; for MySQL's `SMALLINT`, `INT` and `BIGINT UNSIGNED`
  the unsigned range of the same width) or `Numeric` digits, a decimal
  that is not a whole number within an integer key's range, or a string
  longer than the target's `String(n)`. On PostgreSQL, a `BigInteger`
  foreign-key value beyond int4 pointing at an `Integer` key (or beyond
  int2 at a `SmallInteger` key) overflowed in the existence check: a
  `500`. A
  registered target's stored bounds apply, so on MySQL and MariaDB a value
  with a fraction for an unconstrained `Numeric()` key is refused the same
  way before any query. SQLite, which does not enforce these types, could
  match such a value against a target row stored outside the admin; it is
  now refused the same way (see
  [docs/upgrading.md](docs/upgrading.md#111--112))
  ([#191](https://github.com/bekzod818/faststudio/issues/191)).
- A many-to-many key that the target holds but the association table's
  column cannot (an integer beyond an `Integer` link column's range, a
  string longer than its `String(n)`) is refused with
  `422 validation_error` (issue type `foreign_key`) before the insert. On
  PostgreSQL the insert failed with a `500`; on MySQL it was a `422`
  with issue type `database`. SQLite, which does not enforce these types,
  stored such keys; they are now refused the same way (see
  [docs/upgrading.md](docs/upgrading.md#111--112))
  ([#191](https://github.com/bekzod818/faststudio/issues/191)).
- Lists, records, exports and dashboards no longer fail with a `500` on
  PostgreSQL when a stored foreign-key or many-to-many value (written
  outside the admin, with no database foreign key) is wider than the
  target's key column: the label lookup leaves it out, and it shows as its
  key, like a value without a target row. On SQLite such values could get
  a label before; they no longer do
  ([#191](https://github.com/bekzod818/faststudio/issues/191)).

## [1.1.1] - 2026-12-31

### Fixed

- On MySQL and MariaDB, a `Numeric` column without a precision is checked
  as the `DECIMAL(10,0)` the database creates: a fraction or more than 10
  integer digits in a create or update body (plain fields and foreign keys)
  is a `422 validation_error` (issue type `value_error`) before any query,
  instead of being rounded or failing in the database, and a record key in
  a URL or an action that cannot fit is a `404`. `/meta` is unchanged.
  FastStudio takes the database from the engine the session maker binds
  the model to at `register()`; when it cannot tell, the column stays
  unconstrained and a startup warning says so. PostgreSQL, SQLite and
  `Numeric(p, s)` columns are unchanged
  ([#179](https://github.com/bekzod818/faststudio/issues/179)).
- A foreign-key value that fits its own `Numeric` column but not the
  target's key column (for example `12.501` in a `Numeric(14, 4)` foreign
  key pointing at a `Numeric(10, 2)` key) is refused with
  `422 validation_error` (issue type `foreign_key`), like a missing key,
  without querying the target. On PostgreSQL the existence check rounded
  it onto another row, so the write failed at the database's constraint
  with a `409`, and a value with too many integer digits for the target
  was a `500`
  ([#181](https://github.com/bekzod818/faststudio/issues/181)).
- The form's decimal check matches the server's (#176), so the error shows
  before submitting instead of as a 422: a `Numeric(p)` field without a
  scale takes no fraction digits, a zero written with an exponent beyond
  ±1000 is refused, and an unconstrained decimal is limited to 1000 digits
  on either side of the point. Exponent notation such as `1E+4`, which
  writes already accept, is now accepted in the form and checked the same
  way ([#180](https://github.com/bekzod818/faststudio/issues/180)).

## [1.1.0] - 2026-12-30

1.1 is additive: it removes and deprecates nothing, `schema_version` stays
`"1"`, and every new control is off by default. An app that runs on 1.0
runs on 1.1 without code changes; [docs/upgrading.md](docs/upgrading.md#10x--11)
lists what looks or behaves differently.
From 1.1.0, 1.0 gets security fixes only, until 2027-06-30
([SECURITY.md](SECURITY.md)).

### Added

- `Admin(login_notice=...)`: plain text above the sign-in form, such as
  demo credentials or "data resets every 30 minutes", one string or one per
  locale (1–500 characters each; line breaks kept, other control and
  invisible formatting characters refused at startup). It is public: never
  put secrets in it. The SPA config block carries it as `login_notice`, a
  text per configured locale; the key is absent without a notice. The
  sign-in page shows the text of the active language, as plain text with
  its line breaks kept, and follows a language switch
  ([#135](https://github.com/bekzod818/faststudio/issues/135), ADR-0031 §1).
- Protected accounts for shared logins
  ([#136](https://github.com/bekzod818/faststudio/issues/136), ADR-0031 §2):
  - `protected_usernames=` on `ModelUserBackend` and
    `contrib.auth.DatabaseAuthBackend` (compared through NFKC and case
    folding; a bare string is refused), `FlagAccountGuard(protected=)` (a
    synchronous predicate on the account row) and an optional
    `async AccountGuard.protected_accounts(session, account_ids)` for your
    own rule (called once per check, never per row; a member that is not a
    coroutine function fails startup);
  - a protected account cannot be edited (fields, flags, groups,
    permissions), deleted (`delete_selected` refuses the whole request),
    linked or unlinked from another model (deleting a group it belongs to
    included, and a custom action issuing any `INSERT`, `UPDATE` or
    `DELETE` on such a link table through its session: ORM flushes, bulk
    operations, Core statements and deletes the database cascades to the
    link rows, watched per statement and rolled back; statements touching a
    link or cascading table are analysed only in plain form: aliases,
    another `Table` object of the same name, prefixes such as
    `OR REPLACE`, CTEs and multi-table forms (`SET` on
    another table, `INSERT ... FROM SELECT`, upserts) fail closed with
    `500`, as do an account value left to a default, a write on a table
    declaring SQLite `ON CONFLICT REPLACE` and a row count that differs
    from the pre-read (a volatile `WHERE`); a parameter named after an
    account column is checked as well as a literal it overrides),
    or have its password set;
    signed in as it, changing its own password and "sign out everywhere"
    are refused. Each answers
    `409 protected_account`, a new error code raised by FastStudio
    (`RefusalCode` is unchanged). Signing in and out, the CLI and editing
    a group's permissions stay allowed. A guard that fails or answers
    anything but a collection of strings fails the request closed (`500`);
  - rows gain `account_protected` (false unless protected), and `/meta`
    reports `change_password` and `sign_out_everywhere` as false for a
    protected signed-in account;
  - the SPA shows a "Protected account" badge on such rows in lists and on
    their record, renders the record read-only without Delete or Set
    password, offers no selection for them in lists, and hides "Change
    password" and "Sign out everywhere" for a protected signed-in account;
    a `protected_account` refusal shows the server's localized message.
- `Admin(write_rate_limiter=..., export_rate_limiter=...)`: per-client rate
  limits on writes and exports, off by default
  ([#137](https://github.com/bekzod818/faststudio/issues/137), ADR-0031 §3).
  Any `RateLimiter` works; `RedisRateLimiter` shares the budget across
  workers. Create, update, delete, actions (`delete_selected` included),
  uploads and setting another account's password share one write budget;
  the export route has its own. Each request counts once, after the session
  and CSRF checks and before any database work of the route, so requests
  without a session or failing the CSRF check never count. Over the limit:
  `429 rate_limited` with `Retry-After`; a limiter that cannot be reached:
  `503 service_unavailable`. The client is `request.client.host`: IPv4 per
  address, IPv6 per /64 (an IPv4-mapped address counts as its IPv4
  address), so clients behind one NAT share a budget, and requests without
  a client address share one `unknown` bucket. Sign-in and password changes
  keep their own limiters. The SPA no longer retries an upload refused by
  the write limit (`429` with `Retry-After`) or by a `429` that is not
  FastStudio's busy-upload answer; it shows the message, and the file can
  be chosen again. A refused export shows as a failed browser download.
- `LocalStorage(root, quota_bytes=...)`: a total size for the files under
  the root, off by default
  ([#138](https://github.com/bekzod818/faststudio/issues/138), ADR-0031 §4).
  An upload that would pass it is refused with `507 storage_full`, a new
  error code, and nothing of it is kept. Every worker process on the host
  shares the count, kept in `root/.faststudio-usage` under a short
  `flock` on `root/.faststudio-quota.lock`: each piece of at most 64 KiB is
  reserved before it is written, so concurrent uploads never pass the
  quota, and a failed or cancelled upload gives its reservation back
  before it ends.
  Deletes through FastStudio (replacing or clearing a file, deleting a
  record, `faststudio pruneuploads`) lower it. A missing or unparseable
  count is rebuilt from the files on disk; delete the file to force that.
  The rebuild descends at most 64 directories (deeper is a `503`).
  A quota lock still busy after 2 seconds is a `503`. Needs `fcntl`
  (`ConfigurationError` on Windows); one host only (no network filesystem
  shared by several hosts). The new `faststudio.storage.StorageFull`
  (a `StorageUnavailable`, so existing handlers still catch it) lets a host
  storage report its own quota the same way.

- Relation and range list filters
  ([#141](https://github.com/bekzod818/faststudio/issues/141), ADR-0032):
  - `list_filter` now also takes a many-to-one foreign key to a
    single-column primary key, named by its column (`customer_id`;
    `FilterMeta.kind` `relation`, `filter[f]=<key>`), and `Date`,
    `DateTime` and number columns (`date_range`, `datetime_range`,
    `number_range`; `filter[f][gte]=` and/or `filter[f][lte]=`, both
    inclusive). A foreign key to another unique column filters by its own
    type (a string one fails startup). Composite foreign keys and other
    columns still fail startup. Values are parsed before any SQL runs:
    keys with the foreign-key column's own type and range (decimal keys
    in plain notation of at most 40 characters), `YYYY-MM-DD` dates,
    ISO 8601 datetimes with the write rules for offsets (converted to UTC
    on aware columns, refused on naive ones), plain-notation numbers of at
    most 40 characters checked against the column; anything else is
    `400 invalid_query`. Decimal and float values compare exactly, whatever
    the column's precision. Exports take the same filters; dashboard
    `where` accepts relation values (as strings) but not ranges;
  - a `Float` foreign key to a primary key is a `relation` that accepts
    only `null` (no float key can be parsed); `register()` logs a warning
    when one is in `list_filter`;
  - the choices endpoint answers a view-only admin for a `relation`
    filter in `list_filter` (view on the target is still needed; any other
    field stays `403`), and takes `?value=<key>` to return one choice, after the
    target's scope and view hook (`404` otherwise);
  - the SPA renders them next to the boolean and choice selects: a relation
    is the form's searchable picker (with "Empty" for a nullable column; a
    key restored from a link is labelled with one `?value=` lookup, or
    shown as is when that is refused), and a range is a fieldset of
    "From" and "To" inputs (date, date and time to the minute, or a
    number) applied with its Apply button or Enter. Datetime bounds carry
    the browser's offset on aware columns and none on naive ones; "To" is
    the end of the chosen minute. Values are checked before they are sent
    (a "from" after "to" is explained next to the fields), a refused filter
    shows the server's message, filters live in the URL (reload, back and
    forward, shared links) and exports use them; "Clear filters" removes
    them all and keeps the search. A relation whose target is not
    registered or viewable has no control;
  - examples/basic filters products by category, created-at and price, and
    tasks by due date;
  - docs: [List filters](docs/configuration.md#list-filters) with a time
    zone table, and how indexed filters narrow a search on a large table
    ([Performance](docs/performance.md#narrowing-a-search-with-filters));
    #150 stays open.

- `ModelAdmin.choice_labels`: labels for the choices of enum columns, one
  string or one per locale
  ([#143](https://github.com/bekzod818/faststudio/issues/143), ADR-0033):
  - `{field: {choice: label}}`, where a choice is an enum member or its
    wire value (the member name, or the string of a string
    `sqlalchemy.Enum`); labels follow the `column_labels` rules (at most
    100 characters, no control or invisible formatting characters, a text
    for `default_locale` or `"en"`). Choices left out keep their humanized
    name;
  - `register()` refuses an option or inner value that is not a mapping, a
    field name that is not a `str`, an unknown, excluded or non-enum
    field, a relationship, an Enum foreign key (it has no choices of its own), a
    field mapped by a `FieldAdapter` (its `choices` carry the labels), an
    empty inner mapping, a key that is neither an enum member nor a `str`,
    an unknown choice (a member of another enum included), a member key on
    a `sqlalchemy.Enum` declared with strings, the same choice given as a
    member and as its name, and a member's value used instead of its name,
    for a `StrEnum` or any enum whose values are strings (the message
    names the member);
  - `/meta` field and filter choices (`ChoiceMeta.label`) and dashboard
    chart points are in the request's language, so list cells, the record
    page, form selects, filters and charts with their "Show as table" view
    show them. No contract change. Wire values never change: filters,
    writes, list data, exports and stored data keep the member names;
  - examples/basic labels its `Status` and `Role` choices in English,
    Uzbek and Russian;
  - docs: [Enum choice labels](docs/configuration.md#enum-choice-labels)
    and the [languages guide](docs/i18n.md#enum-choices).

### Fixed

- A decimal primary key that its `Numeric(p, s)` column cannot hold exactly
  (`12.501` or `123456789` on `Numeric(10, 2)`, `1E+999999`, `0E+999999`)
  is now `404 not_found` before any query on every route that loads records
  by key (`items/{pk}` with `GET`, `PATCH`, `DELETE`, `links`, `password`
  and `files/{field}`, a related panel's `parent`, and `actions/{name}`),
  like a missing key. On PostgreSQL such a key was rounded onto another row
  (`items/12.501` reached the `12.50` row) or failed with a `500`. A zero
  with a huge exponent (`0E+999999`), which failed on PostgreSQL, is now
  refused the same way on every database. Equal keys in another form
  (`12.5` for `12.50`) still find the row. On SQLite, which does not
  enforce the precision, a row stored with more digits than its column
  declares is no longer reachable by URL
  ([#173](https://github.com/bekzod818/faststudio/issues/173)).
- Create and update bodies refuse a decimal that its `Numeric` column cannot
  hold exactly, with `422 validation_error` (issue type `value_error`)
  before any query, on every database. This covers plain fields,
  foreign keys and many-to-many keys. On PostgreSQL and MySQL a fraction
  in a `Numeric(p)` column without a scale was rounded (a foreign key
  `12.501` was stored as `13`, another row), and a zero with a huge
  exponent (`0E+999999`) failed with a `500`. An unconstrained `Numeric`
  takes at most 1000 digits on either side of the point. MySQL creates it
  as `DECIMAL(10,0)`, so there a fraction is still rounded and more than 10
  integer digits still fail until
  [#179](https://github.com/bekzod818/faststudio/issues/179); declare
  `Numeric(p, s)` on MySQL. Inputs Pydantic
  already refused keep their issue types (`decimal_max_places`,
  `decimal_max_digits`, `decimal_whole_digits`). On SQLite, which does not
  enforce the precision, this changes what is accepted: a fraction in a
  `Numeric(p)` column without a scale, and digits past the declared
  precision, are now refused, and a foreign key that did not fit, refused
  before with issue type `foreign_key`, is now `value_error`. Rows already
  stored that way stay editable:
  the SPA sends only changed fields, and a value that is not sent is not
  checked ([#176](https://github.com/bekzod818/faststudio/issues/176)).
- Lists no longer make the whole page scroll sideways on narrow screens
  (320 CSS pixels, WCAG 1.4.10): visually hidden text in table cells now
  stays inside the table's scroll box.
- The sign-in and re-authentication error messages meet the 4.5:1 contrast
  minimum in light mode (they were 4.09:1, WCAG 1.4.3); they use the
  bordered error style of the rest of the admin.
- Accessibility to WCAG 2.2 AA ([conformance statement](docs/accessibility.md#conformance-statement)):
  - field borders (inputs, selects, text areas, comboboxes) have at least
    3:1 contrast against the page and the card in both themes, with a new
    `--fs-input` token; `--fs-border` stays for dividers
    ([#154](https://github.com/bekzod818/faststudio/issues/154));
  - every page has its own document title, `<page> · <admin title>`, in
    the active locale ([#155](https://github.com/bekzod818/faststudio/issues/155));
  - after an in-app navigation, focus moves to the new page's heading;
    not on the first load, and not when only a list's search, filters,
    sorting or page change ([#156](https://github.com/bekzod818/faststudio/issues/156));
  - a localized "Skip to main content" link is the first focusable
    element ([#157](https://github.com/bekzod818/faststudio/issues/157));
  - "Save changes" is always enabled; saving an unchanged form shows "No
    changes to save." and sends no request
    ([#158](https://github.com/bekzod818/faststudio/issues/158));
  - each dashboard "Show as table" button's name includes its chart's
    title ([#159](https://github.com/bekzod818/faststudio/issues/159));
  - a bar chart's "Other" bar has at least 3:1 contrast against the card
    in both themes, with a new `--fs-chart-other` token
    ([#160](https://github.com/bekzod818/faststudio/issues/160));
  - dialogs that hold a form, such as "Set password", focus their first
    field; confirmations still start on Cancel
    ([#161](https://github.com/bekzod818/faststudio/issues/161));
  - a disabled select looks disabled, like other fields
    ([#134](https://github.com/bekzod818/faststudio/issues/134)).
- `register()` no longer fails with `AssertionError` on a model whose
  foreign-key column has an `Enum` type; `readonly_fields` or `exclude` is
  no longer needed. Writes to the field take an enum member name, like an
  enum field, and are refused otherwise (`422`). The field stays a
  `foreign_key` with its `choice` list filter, as in 1.0
  ([#172](https://github.com/bekzod818/faststudio/issues/172)).

### Documentation

- [Performance](docs/performance.md): a baseline for lists, search, filters,
  `/meta` and CSV export on a 1,000,000-row PostgreSQL table, how to run it
  again (`scripts/bench/lists.py`, not part of the package), and trigram
  indexes for search on large PostgreSQL tables, which took search from
  ~504 ms to ~33 ms at p95 ([#150](https://github.com/bekzod818/faststudio/issues/150)).
- [Performance](docs/performance.md#upload-quota): the cost of the upload
  quota, measured before 1.1.0 (`scripts/bench/uploads.py`): with
  `quota_bytes`, the host's total upload rate peaked at about 170 MiB/s on
  APFS, 50 MiB/s on ext4 and 20–30 MiB/s on NFS, and with 16 or more
  concurrent uploads on NFS 4–7 % answered `503`; the count stayed exact.
  Reserving in larger blocks is tracked in
  [#184](https://github.com/bekzod818/faststudio/issues/184).
- [Comparison](docs/comparison.md) with SQLAdmin 0.34.0 and Starlette-Admin
  1.0.5; every feature of theirs it lists links to their docs or source.
- A demo GIF of `examples/rbac` in the README, recorded with Playwright by
  `scripts/record_demo_gif.py`.
- Every Python and `faststudio` command snippet in the README and docs is
  now tested: it parses and imports only names that exist, `ModelAdmin`
  classes set only real options, keyword arguments to FastStudio's
  callables exist, self-contained examples run, and documented commands
  parse.
- [Accessibility](docs/accessibility.md): the WCAG 2.2 AA audit of the admin
  (keyboard, focus in dialogs, labels, contrast in both themes, reflow),
  what was fixed and what is left for a later release. axe-core checks of
  both color schemes, keyboard focus checks and a reflow check now run in
  the Playwright suite (`frontend/e2e/a11y.spec.ts`).
- [v1.1 plan](docs/plans/v1.1.md) with ADR-0031 (controls for public
  deployments), ADR-0032 (relation and range list filters) and ADR-0033
  (localized labels for enum choices), all Accepted, with errata
  (ADR-0031 M76 and M81, ADR-0032 M79, ADR-0033 M81). The accessibility
  page links each finding left for a later release to its issue.

### Tests

- A v1.0.1 compat snapshot (`tests/compat/v1_0_1/`) runs the v1.0.1 README
  quickstart, with no warning, and checks what its `UserAdmin` declares
  (columns, search, filters, permissions, the hidden password hash).

## [1.0.2] - 2026-12-28

### Security

- `LocalStorage` closes a file descriptor only after the worker thread using
  it is done when a download or an upload is cancelled
  ([GHSA-5mxm-5x9j-5x2q](https://github.com/bekzod818/faststudio/security/advisories/GHSA-5mxm-5x9j-5x2q)).

## [1.0.1] - 2026-12-25

### Fixed

- Decimal values are sent in plain positional notation. On PostgreSQL with
  asyncpg, a `Numeric` value that ends in zero groups (for example
  `1950000` in a `Numeric(14, 0)` column) came back from the driver as
  `Decimal('1.95E+6')`. Records, lists, related panels, exports, audit
  changes and dashboard sums then showed `1.95E+6`, and the form reported
  such a field as invalid. Decimal primary keys (`pk`, URLs, choices and
  relation labels) and column defaults are written the same way, so a
  foreign key's value matches its target's key. Values with more than 1000
  digits on either side of the point keep the short exponent form.
  Composite keys with a decimal part still accept the exponent text that
  1.0.0 sent, so earlier URLs and audit keys still resolve; audit entries
  written before this release keep their old key text.
  ([#144](https://github.com/bekzod818/faststudio/issues/144))

- Signing out (or signing out everywhere) no longer sends `GET /auth/me`
  and `GET /meta` again with the ended session, answered `401`. The
  navigation to the login page renders in a transition, so it could finish
  before the signed-in layout unmounted; the cached data is now dropped
  only once the layout is gone. While the login page loads, the admin
  shows a loading state, and a navigation that interrupts the sign-out
  (a back button) leads to the login page again.

### Documentation

- New [Getting help](docs/support.md) page: where to ask (GitHub
  Discussions, issues, private vulnerability reports), what is supported
  (releases, Python versions, the CI-tested databases and drivers) and what
  a bug report needs.
- The bug report form now asks, as required fields, for the FastStudio,
  Python, database and driver versions and a minimal reproduction, and has
  a regression checkbox.

## [1.0.0] - 2026-12-25

1.0 freezes the public API reviewed in ADR-0030. It removes nothing:
0.8 deprecated nothing, so an app that runs on 0.8 runs unchanged. See
[docs/upgrading.md](docs/upgrading.md#08x--10) and
[docs/stability.md](docs/stability.md).

### Changed

- The package is classified `Development Status :: 5 - Production/Stable`,
  and the README and the documentation home no longer say alpha.
- From 1.0.0, 0.x (0.8 included) is no longer supported; the latest 1.x
  minor gets all fixes and each earlier 1.x minor gets security fixes for
  6 months after its successor ships (ADR-0029 §3). There were no 0.8.x
  patch releases (ADR-0029 §3, amended).

### Documentation

- `SECURITY.md` has the 1.x support table and the dates of each release.
- `docs/upgrading.md` has the 0.8 → 1.0 guide.
- The release procedure takes the branch as a parameter (`main` or
  `release/1.N`), adds a patch procedure for `release/1.N` and an
  embargoed security backport procedure, names preparation branches
  `chore/release-X.Y.Z`, installs a TestPyPI candidate without
  `--extra-index-url` (only the wheel from TestPyPI, its dependencies from
  PyPI) and uses annotated tags. CONTRIBUTING recommends protecting
  `release/*` branches and limiting the `testpypi` environment.
- ADR-0029 §3 is amended (no 0.x patch releases once `main` carries a
  1.0.0 pre-release) and has two errata: a `release/1.N` branch is cut at
  the latest `v1.N.x` tag, and embargoed security fixes skip TestPyPI and
  are merged, tagged and published to PyPI in one sitting.

### Tests

- A v0.8.0 compat snapshot (`tests/compat/v0_8_0/`) runs the v0.8.0 README
  quickstart, with no warning, and the 0.8 additions (`help_texts`,
  `faststudio.exceptions`, `except FastStudioError` for every FastStudio
  exception, the `WriteRefused` codes, the keyword-only `Theme`) against
  1.0.
- The public-module pins are final "at 1.0.0", and the package
  classifier and status notes are checked against the version.

## [0.8.0] - 2026-12-24

### Added

- `ModelAdmin.help_texts`: form help text per field, a str or a mapping per
  locale (at most 500 characters), shown under the field and published in
  `/meta`. An entry replaces the column comment, which stays the default, so
  `/meta` is unchanged without the option. Opted-in many-to-many fields can
  have help text too. SQLModel users can publish `Field(description=...)`
  with `help_texts = {n: f.description for n, f in Hero.model_fields.items()
  if f.description}`; FastStudio never reads descriptions on its own.
- Python 3.14 is supported: CI runs the test suite and the wheel smoke test
  on it, and the package declares it. Python 3.11 stays supported in 1.0.
- `FastStudioDeprecationWarning` (in `faststudio` and `faststudio.exceptions`),
  a subclass of `DeprecationWarning`, not of `FastStudioError`. A deprecated
  name, argument, `ModelAdmin` option or CLI flag keeps working and emits it
  (ADR-0029 §2); the message names the replacement and the removal version,
  and the warning points at your line. 0.8 deprecates nothing (the 1.0 API
  review renamed and removed nothing). To find uses before an upgrade, run
  your tests with `pytest -W error::faststudio.FastStudioDeprecationWarning`
  (see `docs/deprecations.md`). A deprecated CLI flag also prints
  `Warning: ...` to stderr.
- `faststudio.exceptions` is a listed public module with an `__all__`:
  `FastStudioError`, `ConfigurationError` and `FastStudioDeprecationWarning`
  (ADR-0030 §3).

### Changed

- `ActionRefused`, `WriteRefused`, `RateLimiterUnavailable` and
  `StoreUnavailable` subclass `FastStudioError`, so every exception
  FastStudio defines does (ADR-0030 §2). A broad `except FastStudioError`
  now also catches them.
- `WriteRefused` accepts only the codes `last_admin` and `self_lockout`:
  another code raises `ValueError`, and a subclass that sends one anyway
  gets a logged `500 internal_error`; the write is rolled back.
- `Theme` is declared keyword-only (`kw_only=True`). Construction does not
  change; a positional `case Theme(...)` pattern now raises `TypeError`.
- Steps after a committed change are best-effort (ADR-0030 §2, maintainer
  decision 3):
  - a shared rate limiter that cannot reset its counter after a
    successful sign-in or password change is logged, without keys or
    usernames, and the request succeeds instead of answering `503`;
  - when the session store fails while issuing the new session after a
    committed password change, `POST /auth/password` answers `204` with
    the session cookie cleared and an anonymous CSRF cookie, instead of
    `503`. The admin page then asks you to sign in with the new password.
- `register()` logs a warning for each public method, classmethod,
  staticmethod, property or nested class of a `ModelAdmin` subclass that
  is not a FastStudio hook or option: name helpers with a leading `_`, as
  a 1.x release may add hooks (ADR-0029 §1.1, ADR-0030 decision 4).
- Password changes, set password and "sign out everywhere" log an error
  when a custom backend's `auth_version` did not change; other sessions
  rely on it to end.
- Column comments used as help text are cleaned instead of published as
  they are: control, format and lone-surrogate characters are dropped,
  line breaks become spaces, and the text is cut to 500 characters.

### Fixed

- The `login` audit event is recorded only after the session was issued;
  a sign-in that failed in the session store answered `503` but was
  logged as successful.
- The message of a `WriteRefused` is sent as plain text: control, format
  and lone-surrogate characters are removed and it is capped at 500
  characters. FastStudio's own built-in text keeps its translation only as
  a frozen copy, clean in every built-in locale; anything else, a `Text`
  subclass included, is sent as cleaned English.
- An `ActionRefused` whose message is not a `str` now logs a warning (the
  client still gets the generic text).
- `faststudio changepassword` prints `Password not changed: <reason>` and
  exits with code 1 when the backend refuses the change, instead of
  failing with a traceback.
- Host texts checked at startup (`ModelAdmin` labels, names and
  `help_texts`, `Admin(title=...)`, action labels and confirmations, and
  dashboard titles) now refuse lone surrogates. Such a text cannot be
  encoded as UTF-8, so `/meta` or the page answered 500. Action messages
  drop them at runtime, as they already drop control characters.
- `column_descriptions` and `help_text` on a `ModelAdmin` now fail with
  "did you mean 'help_texts'?".

### Documentation

- `SECURITY.md`: support for `0.x` ends when 1.0.0 ships. The README's
  alpha note links to the stability and support page.
- The 0.7 → 0.8 upgrade guide. `docs/api-contract.md`, `docs/auth.md` and
  `docs/configuration.md` apply the "document" verdicts of the API audit
  (ADR-0030): both meanings of a `204` from the password change, the
  missing endpoint-table rows, undocumented issue types, the download
  route's query rules, the `invalid_query` fallback, no `Retry-After` on
  `503`, where `WriteRefused` is honoured, the open response sets, every
  audit event's `changes`, the `auth_version` contract for custom
  backends, the identity rules and the `faststudio:theme` storage key.
- `docs/stability.md` summarizes the stability promise, the deprecation
  policy and the support window for users (ADR-0029); `docs/deprecations.md`
  lists what is deprecated (nothing). CONTRIBUTING and the release
  procedure gain the 1.x rules.
- The 1.0 public API audit (`docs/api-audit-1.0.md`) gives every item of the
  stability pins a verdict: keep, document or fix; nothing is renamed or
  made private. ADR-0030 (accepted on 2026-12-24) records the result, the
  0.8 changes, the new `help_texts` option and the maintainer's decisions.
  ADR-0029 §4 records the Python version decisions.
- The v1.0 plan (`docs/plans/v1.0.md`) and ADR-0029 (the stability
  promise, the deprecation policy and the support window), accepted on
  2026-12-24; the ROADMAP's v1.0 section links them. ADR-0003 and ADR-0011
  note the amendment.
- `docs/api-contract.md` documents the list offset cap (`max_list_offset`):
  the last reachable page and the `400 invalid_query` past it, for lists
  and the choices endpoint. The `page` row said "1 … 100 000", which the
  code never enforced. It also documents `Vary: Accept-Language` and
  `Content-Language` with several locales, and which responses omit them.
- `docs/api-contract.md`: clients handle an error `code` they do not know
  by the response's HTTP status; from 1.0 a breaking HTTP change needs
  `/api/v2` in a major release; the SPA config block is not part of the
  stability promise.

### Tests

- Security tests for every post-commit failure point of a password change,
  limiter resets, the `auth_version` contract check, both `WriteRefused`
  mapping sites (codes and message cleaning) and the CLI refusal path; the
  hook pin records the new outcomes and three new scenarios.
- M69 pins: the root logger name `faststudio`, the 100-character label and
  500-character help-text caps, the outage answers of `SessionStore.touch`
  under an idle timeout and of the login account bucket, the password-change
  client budget, the `CommonPasswordValidator` list (by size and hash), and
  the names FastStudio itself feeds into computed attribute lookups. A new
  security test checks that every request shape in the contract is closed
  (`additionalProperties: false`, `extra="forbid"`). The stability helpers
  share one source module.
- `tests/compat/test_v0_7_1.py` runs a frozen copy of the v0.7.1 README,
  `examples/sync` and `examples/sqlmodel` against the current code.
- Stability pins (ADR-0029 §5, M67): `tests/stability/` rebuilds tables of
  the covered surface from the code and compares them with committed copies.
  The tables cover the Python API (signatures, parameter kinds and
  defaults, Protocol members required and optional, exception bases,
  `Literal` values), the HTTP API (routes, query parameters, error codes and
  issue types, limits, headers on real responses), the CLI (commands,
  flags, exit codes), wire names, the `contrib` table schemas and stored
  values (identities, permission codenames, audit actions and `changes`
  shapes, upload keys, the password-hash scheme). An additive-only checker
  compares `contract.schema.json` with a frozen baseline. A password hash
  made by 0.7.1 must still verify.
- The Redis tests close their clients on every supported redis-py:
  `Redis.aclose()` arrived in 5.0.1, and 5.0.0 is the `redis` extra's
  floor.
- A new stability pin, `http_hook_exceptions`, records how each exception
  that host hooks raise (`ActionRefused`, `WriteRefused`,
  `StorageUnavailable`, `StoreUnavailable`, `RateLimiterUnavailable`)
  answers on every path, and fails when a new handler for one of them is
  not covered (ADR-0029 §1.1).
- `tests/stability/test_audit.py` fails when a pinned item has no verdict
  in `docs/api-audit-1.0.md`, when a row matches nothing, or when a verdict
  other than keep has no migration line.

### CI

- A manual TestPyPI run of the release workflow builds and publishes only
  from `main` or a `release/1.N` branch (ADR-0029 §3); before, any branch
  could take a version number on TestPyPI.
- `scripts/check_changelog_policy.py` enforces the 1.x CHANGELOG rules: it
  refuses a **Removed** or **Breaking** entry in a 1.x minor or patch
  unless it starts with **Security** (in a patch, with its GHSA or CVE id),
  a **Deprecated** entry in a patch, and headings other than Keep a
  Changelog's six and Documentation, Tests and CI.
- The `lowest dependencies` job installs both extras at their floors
  (openpyxl 3.1.3, redis-py 5.0.0) and runs against a Redis server, so the
  `redis` extra is tested together with the core floors (ADR-0029 §4). The
  `Redis 7.4, redis-py 5.0` job had resolved `redis==5.0.*` to the newest
  5.0 release, so 5.0.0 itself had not been tested.

## [0.7.1] - 2026-12-23

### Fixed

- **Sync engines: disposing your engine stops FastStudio's idle worker
  threads.** Before, they exited only 30 s after their last use, which
  mattered to code that builds and drops many apps in one process (some
  test suites). An `engine_disposed` listener on your root engine, holding
  no FastStudio object, stops them, whether you dispose the engine or an
  `execution_options()` variant of it; a worker still serving a request
  finishes it first. A variant first wrapped after a dispose now shares
  the engine's connection cap (before, it got a cap of its own, so
  connections could exceed `pool_size + max_overflow`). In a forked
  child the listener does nothing until FastStudio's fork reset has run,
  so an at-fork `dispose(close=False)` hook of yours never hangs the
  child. No public API change (ADR-0027 amendment).
- **The type probe also covers SQLAlchemy 2.1's `mssql.mssqlpython`
  driver.** A `TypeDecorator` whose `load_dialect_impl` differs on that
  driver is no longer classified from the other drivers only; a test now
  compares the probed drivers with those SQLAlchemy ships, so a new one is
  not missed again. A driver whose dialect cannot be loaded or created is
  logged at debug level (its name and the exception's class only).
- **Release workflow:** a manual TestPyPI run checks that `__version__` is
  releasable too (`scripts/check_release_tag.py --current`), so a
  development version such as `0.8.0.dev0` is never published there.

## [0.7.0] - 2026-12-23

Ecosystem: synchronous SQLAlchemy engines behind the async core, SQLModel
support and the documentation website. Upgrading from 0.6 needs no
changes; see [docs/upgrading.md](docs/upgrading.md#06x--07).

### Added

- **Synchronous SQLAlchemy engines** (ADR-0027). `Admin(engine=...)` also
  takes a sync `Engine`, and `Admin(session_maker=...)` a sync
  `sessionmaker`. FastStudio runs them behind a private `AsyncEngine` whose
  connections come from your engine's own pool, each on a worker thread, so
  hooks still receive an `AsyncSession`. A sync `sessionmaker` keeps its
  `Session` class, listeners and options (with `expire_on_commit=False` for
  FastStudio's sessions only, leaving your factory unchanged); an
  `async_sessionmaker` is used as it is. Checkouts are capped per host pool
  (`pool_size + max_overflow`, or 32), a wait for a slot always ends (the
  pool's `pool_timeout`, else 30 s) and a slot is freed only once its
  connection is back in the pool, also when a request is cancelled; an
  exhausted cap raises `sqlalchemy.exc.TimeoutError`, as an exhausted async
  pool does. What carries over from your engine: its pool (size,
  `connect_args`, `creator`, pool events), its dialect state and dialect
  events, its URL, `echo`, `echo_pool`, `logging_name`, `hide_parameters`,
  `query_cache_size` and engine-level `execution_options` (such as
  `schema_translate_map`), and its engine connection events
  (`before_cursor_execute`, `begin`, `commit` and the like, also listeners
  added later; `retval=True` rewriting applies). A
  connection SQLAlchemy invalidates is invalidated in your pool too,
  a connection always goes back to your pool rolled back (also when a
  request is cancelled, and whatever your `pool_reset_on_return`), with
  settings such as an `isolation_level` set through `execution_options`
  restored, and driver objects never leave FastStudio's worker threads. Thread-bound
  pools (`SingletonThreadPool`, `AssertionPool`), SQLite with
  `check_same_thread=True`, async drivers in a sync engine, a sync
  `Connection`, `Connection` binds, mixed binds, a missing bind and a
  `Session` class overriding `get_bind()` are refused at startup; a custom
  `creator=` must pass `check_same_thread=False` itself. Drivers other than
  `pysqlite`, `psycopg2`, psycopg 3 and `pymysql` log a one-time warning.
  `contrib.sessions.DatabaseSessionStore` still takes only an
  `async_sessionmaker`. See "Synchronous engines" in
  `docs/configuration.md` and threat model T14. CI runs the whole suite on
  sync SQLite engines, also with the lowest supported dependencies, and the
  PostgreSQL and MySQL suites on `psycopg2`, psycopg 3 and `pymysql`.
- Sync engines on servers (ADR-0027, M60): your engine's connection
  events fire for admin queries (the wrapper is built on SQLAlchemy's
  `OptionEngine`, the maintainer's choice; without it sync engines are
  refused rather than run without your listeners); worker threads are reused
  between checkouts and exit after 30 s unused (idle workers stay within
  the cap; there is no public way to stop them sooner yet, see
  docs/sync-engines.md, "Deploying"); exports stream through
  a lazily fetched cursor on SQLite too (a 100 000-row export peaks under
  8 MiB of traced memory on every supported driver); psycopg's
  `connection.info` is a read-only view of `transaction_status`, so
  `get_isolation_level()` works on psycopg 3; a wrapped cursor's
  `connection` is the wrapped connection (`psycopg2`'s dialect reads its
  notices); a `psycopg2` named cursor's `description` is read after its
  first fetch. A load test (marker `load`) checks the cap, bounded waits
  and leaks under concurrency, and counts the give-back rollback: two
  extra driver `rollback()` calls per admin checkout, no extra round trip
  on `psycopg2`, psycopg 3 and `sqlite3`, two on `pymysql`.
  `psycopg2-binary`, `psycopg[binary]` and `pymysql` are new dev
  dependencies; there is no new runtime dependency.
  Driver errors keep their class, message and codes but reach your code
  (and your `handle_error` listeners) without traceback and without driver
  objects (a `psycopg2` error's `cursor` is `None`, its `diag` empty); the
  worker traceback is logged at debug level. A forked child (gunicorn
  `--preload`, Celery prefork) resets FastStudio's worker threads and
  slots by itself; call `engine.dispose(close=False)` on your engine in the
  child, as SQLAlchemy documents. Keep per-request state in pool listeners
  in `contextvars`, not `threading.local`: workers serve many requests.
- **SQLModel support** (M61). SQLModel table models are registered like any
  SQLAlchemy model; tests cover list, search, filter, sort, create, edit,
  delete, relations and many-to-many link models on SQLite, PostgreSQL and
  MySQL, on async and sync engines. FastStudio does not depend on SQLModel
  and never imports it. An `async_sessionmaker` of SQLModel's `AsyncSession`
  (whose `execute()` emits a `DeprecationWarning` on every FastStudio query)
  is still used as it is, and FastStudio now logs one warning when the admin
  is built, recommending `engine=`. See `docs/sqlmodel.md` and
  `examples/sqlmodel`.

### Fixed

- **Aware datetimes with a non-UTC offset were stored shifted on SQLite and
  MySQL.** A `DateTime(timezone=True)` field written as
  `2026-01-02T03:04:05+05:00` was passed on with its offset, which SQLite
  and MySQL `DATETIME` drop: they stored the wall time `03:04:05`, which
  reads back as 03:04:05 UTC, five hours off. Aware input is now converted
  to UTC before writing, as documented (naive input was already UTC), so
  every database stores the same instant. PostgreSQL was not affected.
  **Upgrade impact:** rows written earlier through the admin with a non-UTC
  offset on SQLite or MySQL keep their shifted wall time; FastStudio does
  not rewrite them. A date and time that cannot be expressed in UTC (such
  as `0001-01-01T00:00:00+05:00`) is now a `422` validation issue on that
  field instead of a `500`.
- **SQLModel `str` fields were read-only.** SQLModel's `AutoString` (a
  `VARCHAR(255)` on MySQL and MariaDB, the declared `String` elsewhere)
  overrides `load_dialect_impl`, and FastStudio classified every such type
  as `unsupported`. Such a type is now classified by its `impl` when, on the
  dialect of every registered driver of the built-in backends and a generic
  dialect (each at three server versions), it loads exactly the `impl`'s
  class with the parameters FastStudio reads (collation, enum members,
  timezone, numeric precision and scale, UUID and JSON options); only a
  string's length may differ, and the smallest one is published and
  enforced. So SQLModel `str` fields are now strings: editable, searchable,
  with `max_length` 255 when none is declared (their length on MySQL), or
  the declared one. Anything else stays `unsupported`; probe failures are
  logged at debug level. See `docs/configuration.md`.
- **A MySQL lock-wait timeout answered 500 instead of 409.** pymysql (also
  under aiomysql) reports error 1205 with the generic SQLSTATE `HY000`, and
  the conflict check read the SQLSTATE first and stopped there. MySQL's
  error number is now checked as well, so a lock-wait timeout or deadlock is
  a `409 conflict` (and a deadlock is retried at startup sync) on every
  MySQL driver. This affected async engines too.
- **Synchronous engines: debug log records no longer carry the exception
  object.** Three debug-level messages on `faststudio.sync_engine` (a failed
  background call, a failed give-back, a failed error sanitizing) logged
  with `exc_info`, so a log handler that keeps records kept the worker
  traceback, whose frames hold driver objects. They now log the error's
  type and code lines only, never the exception or its message.

### Changed

- **Upgrade note: SQLModel `str` columns are now editable.** They were
  read-only (`unsupported`) before; now they are strings (see **Fixed**).
  On a registered model that includes secret columns, such as
  `password_hash` on a SQLModel user model, `exclude` them in its
  `ModelAdmin`, as for any SQLAlchemy model.
- The release workflow refuses a tag whose version is not a final release
  or an `a`/`b`/`rc` pre-release, so a development version such as
  `0.7.0.dev0` can never be published to PyPI, even when the tag matches.
  The tag check moved into `scripts/check_release_tag.py`, with unit tests.

### Documentation

- **`docs/sync-engines.md`**, a guide to synchronous engines: setup per
  driver, how the wrapper works, `run_sync` in actions, sizing the shared
  pool, per-request database state, event listeners and
  `hide_parameters`, deploying (forking, several workers) and what is
  refused at startup. **`examples/sync`** is a runnable app on a sync
  engine shared with its own `def` routes, with integration and E2E tests.
  Per-request database state is set in a `begin` listener with a
  transaction-local `set_config(..., true)` (or a `checkout` listener that
  clears it when there is no tenant and commits it), tested on PostgreSQL
  with `psycopg2` and psycopg 3, a rolled-back first transaction included.
  Your engine's listeners receive the admin's bound parameters (password
  hashes included): `hide_parameters` covers only SQLAlchemy's own logs and
  errors.
- `docs/upgrading.md` covers 0.6 → 0.7; `docs/configuration.md` lists the
  sync drivers next to the async ones and gains "Other ORMs" (SQLAlchemy and
  SQLModel only; Tortoise ORM and Beanie are not supported, ADR-0028). It
  no longer calls the default session store "in-memory": the default is
  the stateless session cookie. Architecture, the threat model (T14), the
  README and the docs site link the guide.
- **Documentation website** at https://bekzod818.github.io/faststudio/,
  built with MkDocs Material from the Markdown in `docs/` (guides,
  reference, ADRs and plans). A new `docs.yml` workflow builds it with
  `mkdocs build --strict` on every pull request and deploys it to GitHub
  Pages only from `main`. The site uses no analytics, external fonts or
  third-party scripts; `scripts/check_docs_site.py` fails the build if a
  page loads anything from another host. Links from `docs/` to files
  outside it now point to GitHub, and the README links the site.
- `docs/sqlmodel.md`: SQLModel setup, what works, `datetime` fields (a
  `FieldAdapter` for SQLModel's `UTCDateTime`), help text from column
  comments, sessions and caveats; linked from the README and
  `docs/configuration.md`.
- `docs/api-contract.md` shows the full `SpaConfig` block as the server
  renders it, including `locale`, `locales`, `titles`, `max_list_offset` and
  the logo URLs, with a second example for three locales and a theme.
- The v0.7 plan (`docs/plans/v0.7.md`) and ADR-0027 (synchronous
  SQLAlchemy engines behind a private async wrapper); the ROADMAP's v0.7
  section links them.

### Tests

- CI runs both test suites (async and sync engines) on SQLAlchemy's
  development branch, allowed to fail, on pushes to `main`: the sync
  engine wrapper relies on SQLAlchemy internals (ADR-0027 §4), so this
  shows a coming break before a SQLAlchemy release.
- A unit test proves no module under `src/faststudio` imports `sqlmodel`
  (statically, inside functions or by name), and that importing every
  module and building an `Admin` on each engine kind loads no `sqlmodel`.
  `sqlmodel` is a dev dependency (`>=0.0.51,<0.1`).
- `tests/compat/test_v0_6_0.py` runs a frozen copy of the v0.6.0 README and
  `examples/basic` (three locales, a theme, uploads and dashboard widgets)
  against the current code.

## [0.6.0] - 2026-12-18

Internationalization and theming: the admin in English, Uzbek (Latin) and
Russian, with your labels per locale, and your brand color, logo, favicon
and font. Upgrading from 0.5 needs no changes; see
[docs/upgrading.md](docs/upgrading.md#05x--06).

### Added

- **Locales** (ADR-0025, part of M51): `Admin(locales=("en", "uz", "ru"),
  default_locale=None)` chooses the UI and API languages from the built-in
  English, Uzbek (Latin script) and Russian; a bare string, duplicates,
  unknown codes and a `default_locale` outside `locales` fail at startup.
  Each request uses the best match for its `Accept-Language` header (an
  RFC 4647 lookup with bounded parsing). With more than one locale,
  responses carry `Vary: Accept-Language` and `Content-Language`, except
  assets, file downloads and exports. With the default single locale the
  output is unchanged.
- Error `message`s and FastStudio's own validation issue `msg`s (writes,
  uploads, action keys and write-schema validators) are looked up in the
  request locale; in English they are unchanged, and Pydantic's own
  messages pass through as before. Error `code`, issue `type` and `loc`
  never change.
- The new public module `faststudio.i18n` with `LocalizedText` and
  `request_locale(request)`, which returns the locale of an admin request
  (for host text in actions and guards) and raises `FastStudioError`
  outside one.
- The shell's `<html lang>` follows the request locale, and `SpaConfig`
  gains `locale`, `locales` and `titles` (additive, with defaults;
  `schema_version` stays `"1"`). An SPA rebuilt from source must keep
  `<html lang="...">` first in its `index.html` (after the doctype), as the
  bundled one does; hosts cannot supply their own.
- **Localized host text** (ADR-0025 §5): `Admin(title=)`, `ModelAdmin.name`,
  `name_plural` and `column_labels` values, `@action(label=, confirm=)` and
  dashboard widget titles accept `LocalizedText`, a str or a mapping such as
  `{"en": "Order", "ru": "Заказ"}`. Keys must be built-in locales (else
  `ConfigurationError`), keys of unconfigured locales are ignored, each text
  passes the option's usual checks, and a mapping needs a text for
  `default_locale` or `"en"`; `name_plural` is required when `name` has
  non-English texts. `/meta`, link counts and dashboard data use the request
  locale (fallback: `default_locale`, then `en`). `Admin.title` stays a str
  (the `default_locale` text); `SpaConfig.titles` holds one title per
  configured locale when the title is a mapping.
- `contrib.auth` (users, groups, permissions) and `contrib.audit` set their
  names and column labels for every built-in locale; English is unchanged.
- Built-in texts behind public `str` APIs are translated per request: the
  password validators and limits, the password routes, `FlagAccountGuard`
  refusals, list query errors, the dashboard's "Other", "(none)", "Count",
  "Yes" and "No", and `delete_selected`'s label and confirmation. English is
  unchanged except the `delete_selected` result (see Changed).
- **The admin UI in the chosen language** (ADR-0025 §7, M52): every
  FastStudio text of the SPA comes from typed catalogs (English, Uzbek,
  Russian), with plural forms
  from `Intl.PluralRules`. With more than one locale the account bar and the
  login page show a language switcher, each language named in itself. The
  choice is kept in the browser (`localStorage["faststudio:locale"]`, no
  table), sent as `Accept-Language` on every API call and upload, and
  updates `<html lang>`, the page title and every loaded view at once. The
  first visit follows the language the server negotiated from the browser.
  With one locale nothing is shown and the English UI is unchanged.
- **Uzbek and Russian translations** (M53) of every FastStudio text: the
  SPA, API errors and validation issues, the translated Pydantic issue
  types, password and query messages, the dashboard labels and
  `delete_selected`, and the `contrib.auth` and `contrib.audit` names and
  column labels. Uzbek uses the official Latin alphabet (`oʻ`, `gʻ` with
  U+02BB, the tutuq belgisi with U+02BC). Host nouns in sentences are not
  inflected: Russian and Uzbek sentences put them after a colon or in
  parentheses.
- `examples/basic` runs in English, Uzbek and Russian, with its names,
  column labels and dashboard titles given per locale.
- **Theming** (ADR-0026, M54): `Admin(theme=Theme(...))` with the new public
  module `faststudio.theme` (`Theme`, not re-exported from `faststudio`).
  `Theme(primary=, primary_dark=, logo=, logo_dark=, favicon=,
  font_family=, font_file=)` is keyword-only and immutable; it checks every
  value and reads its files once. Colors are `#rgb` or `#rrggbb` and need a
  4.5:1 contrast against the light (`primary`) or dark (`primary_dark`)
  background; the text on the primary is black or white, whichever
  contrasts more. File types come from the content (logo PNG, JPEG, WebP or
  SVG up to 512 KiB each; favicon PNG or ICO up to 64 KiB; one WOFF2 font up
  to 1 MiB, declared `font-weight: 100 900` when variable). Any invalid value
  fails startup with `ConfigurationError`.
- The theme's files are served from content-hashed names at
  `GET {base_url}/branding/{name}`, the only public route besides login,
  with the download CSP, `nosniff`, immutable caching and no cookies. The
  shell links the generated `theme.css` (and the favicon) after the
  bundle's stylesheet, and `SpaConfig` gains `logo_url` and `logo_dark_url`
  (additive, default `null`; `schema_version` stays `"1"`). The SPA's
  stylesheet gains the `--fs-font` token (the same system font stack as
  before). `primary` applies in light mode only; dark mode keeps the
  built-in primary unless `primary_dark` is set (ADR-0026 §4, amended).
- **Theme logo in the UI** (ADR-0026 §5, M55): the theme's logo is shown
  before the title in the sidebar's home link and in the login heading, at
  a fixed height. Its `alt` is the admin title, and the visible title beside
  it is hidden from assistive technology, so the link and the heading are
  still named once by the title. The dark logo is used while the dark theme
  is active (else the logo), and a logo that fails to load is hidden.
  Without a logo the header and the login page are unchanged.
- `examples/basic` has a theme: a teal primary for each mode, its own SVG
  logo and dark-mode logo, and a PNG favicon (in `examples/basic/branding/`).

### Changed

- The admin UI formats dates, numbers and file sizes in its active locale
  instead of the browser's default, so an English-only admin shows English
  formats in every browser. The export limit note no longer hard-codes
  `en-US` grouping.
- The `delete_selected` result message is `Deleted: <count>` (one plural
  entry per locale) instead of `<count> <name> deleted.`.
- Exports use the admin's `default_locale` for headers (the `" (label)"`
  suffix included) and for every error the export route answers, those of
  authentication and an unknown model included; no export response carries
  `Vary` or `Content-Language`.
- **Security:** `@action` `label` and `confirm` (plain strings and every
  mapping value) refuse control and invisible formatting characters (such
  as bidi overrides, NUL and zero-width spaces), like `ModelAdmin.name`;
  before, they were accepted and shown as given.
- `ModelAdmin` option values (`name`, `name_plural`, `column_labels`),
  `@action` `label`/`confirm` and widget `title` are typed `LocalizedText`;
  code that reads them must expect a mapping (see docs/upgrading.md).
- `{base_url}/branding/...` paths answer `404` in every app, also without a
  theme; before, they served the SPA shell (whose router showed its own
  "not found" page). An SPA rebuilt from source must keep
  exactly one `</head>` in its `index.html`, as the bundled one does.

### Documentation

- Two new guides: `docs/i18n.md` (configuring locales, how the language is
  chosen, what is and is not translated, labels per locale and their rules,
  `request_locale`, the response headers, and notes for Uzbek and Russian
  translators) and `docs/theming.md` (every `Theme` option and its checks,
  the generated stylesheet and its selectors, the logo and favicon, the
  `/branding/` route, SVG and font licensing advice, and the startup errors
  with their fixes). `docs/upgrading.md` gains the 0.5 → 0.6 guide;
  `configuration.md`, `architecture.md` (status, package layout, the
  `faststudio.i18n` public API row), `api-contract.md` (the `/branding/`
  route), the threat model (T13b: at most two theme links) and the READMEs
  link the guides.
- The v0.6 plan (`docs/plans/v0.6.md`) and ADRs 0025 (internationalization:
  English, Uzbek and Russian) and 0026 (theming: colors, logo, favicon and
  font), accepted after the M50 architect review. The ROADMAP moves synchronous sessions, SQLModel and
  ORM support, and the documentation website to v0.7.

### Fixed

- Model names in a sentence ("Search users", "Выбрать: заметка 1") are
  lowercased in any script, not only ASCII, so Cyrillic names no longer keep
  a capital letter mid-sentence; acronyms such as "SKU" stay as they are.
- **Security:** the sliding idle timeout records activity at the time a
  request's session was validated. Before, the refresh read the clock again
  after the user lookup, so a slow lookup could make a refresh due and stamp
  a later time, keeping the session alive slightly longer than the idle
  timeout allows. This affected both stateless cookies and session stores.

### Tests

- Catalog parity (same keys and placeholders as English, each locale's own
  plural categories), a literal text scan of the SPA sources that fails on
  hard-coded English (JSX text, text props, toasts, `ApiError`s, and prose
  or capitalised words in any expression, class lists excepted), and a
  Playwright test that switches the language, checks the `Accept-Language`
  sent and the `Content-Language` returned, and keeps the choice across a
  reload (`tests/e2e/locales_server.py`). It also signs in through the
  Uzbek login page and checks Russian record counts in their one, few and
  many forms.
- No `uz` or `ru` message may be left in English (Python and SPA catalogs,
  the contrib labels and `examples/basic`), apart from listed acronyms,
  units and placeholder-only texts. In SPA plural entries `{name}` and
  `{plural}` count as one host-noun slot, so Russian action counts use the
  host's plural for every form ("заметки: 21", not "заметка: 21").
- `tests/compat/test_v0_5_0.py` runs a frozen copy of the v0.5.0 README and
  `examples/basic` (uploads and dashboard widgets) against the current code.
- Playwright specs that do not test signing in reuse one saved session per
  server (`e2e/auth.setup.ts`), so retries no longer use up the example
  server's login budget (30 sign-ins per 15 minutes, unchanged). The
  expired-session test starts from a page with no requests in flight, so a
  late dashboard widget request can no longer end the session early.
- The idle-timeout E2E test waits until the server has answered the record
  page's reads before moving the session clock; a read handled after the
  jump refreshed the session, so the save succeeded instead of asking to
  sign in.

## [0.5.0] - 2026-12-14

Data workflows II: file and image uploads with pluggable storage, and
dashboard widgets. Upgrading from 0.4 needs no changes; see
[docs/upgrading.md](docs/upgrading.md#04x--05).

### Added

- File and image uploads, backend part (ADR-0023, M43). `ModelAdmin.uploads`
  (`{"photo": Upload(kind="image")}`, `faststudio.storage.Upload`) turns
  string or text columns (`String(133)` or longer) into `file` and `image`
  fields that store a key FastStudio generates; `Admin(storage=...)` takes a
  `faststudio.storage.Storage`, such as the built-in `LocalStorage(root)`.
  `POST {base_url}/api/v1/models/{identity}/fields/{field}/upload` takes the
  raw file (its name in `X-FastStudio-Filename`), checks its size and type
  (images by their bytes; known document types by extension and signature;
  script-capable types never accepted) and answers a signed upload token,
  valid for one hour, that create and update accept as the field's value.
  A file field reads as `{"name": ...}`; the key never leaves the server, is
  never in the audit log (file changes are recorded by name, compared by
  key) and exports as the file's name. One stored file belongs to one row.
  No new dependency (no `python-multipart`).
- File downloads and clean-up (ADR-0023, M44).
  `GET {base_url}/api/v1/models/{identity}/items/{pk}/files/{field}` sends a
  stored file to admins who can view the record (hidden, missing or empty is
  `404`), as an attachment; `?inline=1` shows images inline only when their
  bytes are PNG, JPEG, GIF or WebP. Downloads get their own sandboxing
  Content-Security-Policy and `Cache-Control: private, no-store`, set by the
  security headers middleware, and no database connection is held while the
  bytes stream. After a change commits, a replaced or cleared file, and the
  files of records deleted through the admin (`delete_selected` included),
  are deleted from storage unless another row still references them.
  `faststudio pruneuploads --older-than DAYS [--dry-run] [--yes]` deletes
  older files that nothing references (custom actions, other code and
  database cascades leave files behind).
- Upload UI (ADR-0023 §13, M45). File and image fields get a file input on
  create and edit: choosing a file uploads it at once, with a progress bar
  and "Cancel upload"; "Remove" clears the field; the form is saved with
  the upload's token and cannot be saved, or left without a warning, while
  an upload runs. Uploads of one browser tab run one after the other; one
  refused because another tab's upload is running (`429`) is tried again
  until that upload ends. An upload that meets an expired session asks for
  a sign-in in place, like a save, and is sent again. Stored files show their
  name as a download link (also in list columns other than the first) and
  images a preview (`?inline=1`); read-only upload fields show the name and
  link only. Files over the field's limit are refused before uploading.
  `examples/basic` has a product photo and a PDF manual.
- Dashboard widgets, backend part (ADR-0024, M46). `Admin(dashboard=[...])`
  takes up to 24 widgets from the new public module `faststudio.dashboard`:
  `Metric` (a count, or the sum, average, minimum or maximum of a field),
  `RecentRecords` (the first records in an ordering) and `Chart` (one series
  per enum, boolean or foreign-key group, or per UTC day, week or month).
  Widgets check their own options when created and their fields in the
  `register()` call of their model (`ConfigurationError`); a widget of a
  model that is never registered is left out with a warning.
  `MetaResponse.dashboard` lists the widgets the admin may see (view
  permission on the model) and `GET {base_url}/api/v1/dashboard/{id}`
  returns one widget's data (`WidgetData`: `metric`, `records` or `chart`),
  computed within the admin's row visibility; numbers have one JSON form on
  PostgreSQL, MySQL and SQLite. The contract change is additive
  (`schema_version` stays `"1"`). ADR-0024 gains an M46 amendment: rows dated
  later within the current bucket are counted, `where` enum values are
  member names, widgets compare by identity.
- Dashboard UI (ADR-0024 §8, M47). Widgets show above the model list, in
  declaration order, in a responsive grid; each loads with its own request,
  in parallel, with its own loading, empty and error states. Metrics show
  one number (decimal strings keep every digit; dates are formatted);
  recent records are a compact table with the list's cells, the first
  column linking to the record. Charts are FastStudio's own SVG bar and line
  components (no chart library, no `style` attributes, so the CSP is
  unchanged), with axis labels, a `role="img"` summary ("N points, highest
  ... at ..."), and a "Show as table" toggle with the same data. Missing
  values are gaps (and "—" in the table), the remainder is "Other" in a
  muted colour, dropped categories get a note, and date buckets are
  formatted from their ISO keys. With no widgets the dashboard is unchanged.
  The example app (`examples/basic`) declares seven widgets.

### Fixed

- Clearing an upload field whose stored value FastStudio did not write
  (it reads as no file) is now recorded in the audit log (`[null, null]`,
  or `"[redacted]"`); before, the change was left out because both sides
  read as null. The stored value is still never recorded (M49 release
  review).

### Documentation

- The v0.5 plan (`docs/plans/v0.5.md`) and ADRs 0023 (file and image
  uploads with pluggable storage) and 0024 (dashboard widgets), accepted.
- v0.5 documentation (M48): an "Uploads" section in configuration.md with
  the `Storage` protocol and deployment notes (storage root, one root per
  admin, proxy body size and timeouts); "Files and the dashboard" in
  auth.md; the upload, download and dashboard routes, `UploadMeta`,
  `WidgetMeta`, `WidgetData` and the new validation issue types in
  api-contract.md; threat model T12 (uploaded files) and the widget rows
  of T4 and T9; architecture.md brought up to v0.5; the 0.4 → 0.5
  upgrading guide.

### Tests

- `tests/compat/test_v0_4_0.py` runs a frozen copy of the v0.4.0 README
  quickstart and `examples/basic` (composite keys, related panels, CSV
  export) against the current code.

## [0.4.0] - 2026-12-10

Data workflows: composite primary keys, related panels and export. Upgrading
from 0.3 needs no changes for most apps; see
[docs/upgrading.md](docs/upgrading.md#03x--04).

### Added

- Composite primary keys (ADR-0020). Models whose key spans several columns,
  such as association objects, can be registered, listed, opened, edited,
  deleted and used in actions and the audit log. A record's key is one string
  with each part escaped (`%`, `,`, `/`) and the parts joined by `,`; only the
  canonical form is accepted. `ModelMeta.pk_fields` lists the key columns.
  Single-column keys keep their wire form. Admin account models, the user,
  group and permission models of a `PermissionSchema`, and composite-key
  models whose key references two of those models are refused at startup.
  A foreign key to a model with a composite key stays a plain value.
  The admin UI opens, edits, deletes and selects composite-key records, and
  titles them part by part with each key column's label.
- Related panels (ADR-0021): `ModelAdmin.related` names one-to-many
  relationships whose children are shown on the parent's record page.
  `ModelMeta.related` lists the panels whose child the admin may view, and
  the child's list route accepts `related_to=<identity>.<relationship>` with
  `parent=<key>`. The parent is checked like opening it (`403` without view
  permission, `404` when missing or hidden), so panels never widen access.
  On the record page each panel is a compact, paginated list of the child's
  `list_display` columns (the foreign key column left out), with a search box
  when the child has `search_fields` and rows that open the child's own
  page. "Add" (with the child's create permission) opens the child's create
  page with the foreign key filled in and locked; saving returns to the
  parent. Deleting a parent no longer refetches its panels.
- `examples/basic` has a stock-level model with a composite key
  `(product_id, warehouse)`, and a task-assignment association object
  (task, user, role). Categories show their products, products their stock
  levels and tasks their assignments as related panels. Both are covered by
  the Playwright suite.
- CSV export (ADR-0022), opt-in per model with `ModelAdmin.can_export` and
  `ModelAdmin.export_fields` (default `list_display`). It adds the permission
  `"<identity>.export"`, needed together with view.
  `GET /models/{identity}/export?format=csv` takes the list's search,
  filters and ordering, keeps `visible_rows`, adds a label column after each
  foreign key to a registered model and escapes any text (of any field type)
  that a spreadsheet would run as a formula.
  `Admin(max_export_rows=10_000)` caps one export (`422 export_too_large`),
  each admin runs one export at a time per process (`429`), and every export
  is recorded in the audit log (action `export`, without filter or search
  values) before the file is sent. `ModelMeta.export_formats` and
  `MetaResponse.max_export_rows` are new in `/meta`. The clean-up of an
  interrupted export waits at most 10 seconds.
- Excel export through the optional `faststudio[excel]` extra (openpyxl,
  imported only when a workbook is built). `format=xlsx` writes one sheet
  whose cells are all string cells, so no value runs as a formula; control
  characters are removed and cells are cut to Excel's 32,767 characters.
  Without the extra, `export_formats` lists CSV only and `xlsx` is refused
  with `422 validation_error` (one issue at `query.format`).
- Export buttons on the list page: one download link per format that
  `/meta` allows, carrying the current search, filters and ordering (every
  page). Over `max_export_rows` the buttons are disabled with a message
  instead of downloading an error; an empty list has nothing to export.
  `examples/basic` exports products.

### Fixed

- Signing in as another account from the "Sign in to continue" dialog could
  leave a record in the UI's cache: the page being left could fetch it again
  (with the new session) before it closed. The UI now drops whatever pages
  that are gone fetched once the navigation to the dashboard completes.
- The admin UI opened the wrong record (or none) when a key contained the
  text `%2F`: the router decoded it to `/`. Record pages now decode the key
  from the URL exactly once.
- Key columns declared only on the mapper (`__mapper_args__["primary_key"]`)
  are now treated like flagged key columns: create-only, or read-only when
  they have a default or are generated, with `FieldMeta.primary_key` true;
  before, they were writable on create and update.
  `ModelUserBackend(session_token_field=...)` naming such a column is now
  refused at startup, as a flagged key column already was.

### Documentation

- The v0.4 plan (`docs/plans/v0.4.md`) and ADRs 0020 (composite primary
  keys), 0021 (related panels) and 0022 (export), accepted. ADR-0018 and
  ADR-0019 record three v0.3 behaviours the maintainer accepted: where the
  two-server Redis test lives, the `503` after saving one's own password
  during an outage, and the `max_length` of adapted string fields. ROADMAP: uploads
  and dashboard widgets move to v0.5, the ecosystem release to v0.6.
- Upgrading from 0.3 to 0.4 (`docs/upgrading.md`): what API clients may
  see, the mapper-declared key columns, the new `export` audit action, and
  what to check before turning on composite keys, related panels and export.
- `auth.md` states which models need a single-column key; configuration
  notes that field adapters' `to_wire` runs in a worker thread during Excel
  exports; ADR-0010 and ADR-0014 point to the v0.4 ADRs; the README and
  architecture overview list the v0.4 features.

### Tests

- `tests/compat/test_v0_3_1.py` runs a frozen copy of the v0.3.1 README
  quickstart and `examples/rbac` (visibility, actions, audit) against the
  current code.

## [0.3.1] - 2026-12-06

### Fixed

- The release workflow's test gate now runs the PostgreSQL, MySQL and Redis
  tests too (with the same services as CI) and fails if any of them is
  skipped for want of its service URL.
- The in-memory fingerprint of a redacted audit value no longer shows its
  hash in its `repr`.
- The source distribution no longer ships the test-only E2E launchers or
  the examples' READMEs.

### Documentation

- 0.3.0 notes, completed: `DatabaseAuditSink(record_unknown_usernames=True)`
  stores the username typed in a failed sign-in when it matches no account;
  `AuditEventMixin` and `SessionMixin` are public for type hints; the
  `503 service_unavailable` code also answers when a shared rate limiter is
  unreachable.

## [0.3.0] - 2026-12-06

Actions, extensibility and auditing. Upgrading from 0.2 needs no changes;
see [docs/upgrading.md](docs/upgrading.md#02x--03).

### Added

- Row-level visibility (ADR-0014): `ModelAdmin.visible_rows(request)` returns a
  SQL criterion (or `None`) selecting the rows an admin may see. It filters
  lists, counts, choices, relation labels, single records (`404`) and relation
  keys sent in writes (`422`, like a missing key); a create or update that
  would leave the record outside it is refused with the new error code
  `403 out_of_scope`. `faststudio.auth.permissions.current_admin(request)`
  returns the signed-in admin for such rules.
- Bulk and row actions (ADR-0015): decorate an async function with
  `faststudio.actions.action` and list it in `ModelAdmin.actions`, together with
  the built-in `"delete_selected"`. `POST /models/{identity}/actions/{name}`
  runs it on up to `Admin(max_action_keys=...)` records (default
  `min(100, max_page_size)`), all or
  nothing: model view and the action's permission, the selected records loaded
  within `visible_rows` and locked in primary-key order, the object hooks on
  every record, one transaction and a visibility re-check. `ActionRefused`
  answers `409 action_refused` with a plain-text message. `/meta` lists the
  actions each admin may run (`ModelMeta.actions`) and the per-run limit
  (`MetaResponse.max_action_keys`). Custom actions are refused on admin
  account, group and permission models.
- Actions in the admin UI (ADR-0015): when a model has bulk actions, list rows
  can be selected (the current page, up to `max_action_keys`) and an action
  menu runs the chosen action on them; row actions appear on a record's page.
  Destructive actions and actions with a `confirm` text ask first (row
  actions also when the page has unsaved changes); results
  and refusals are shown as plain-text notifications.
- Audit log (ADR-0016): `Admin(audit_log=sink)` records creates, updates,
  deletes, actions (one event per record), password changes, sign-ins,
  failed sign-ins, sign-outs, "sign out everywhere" and the account and
  permission CLI commands, as `faststudio.audit.AuditEvent`s with
  `{field: [old, new]}` changes. Only exposed fields are recorded; secret
  fields and the new `ModelAdmin.audit_redact` are redacted, and changes are
  capped at 64 KiB. Data events fail closed (`500`, rolled back); session
  events fail open. `faststudio.contrib.audit` adds `AuditModels`,
  `DatabaseAuditSink` and a read-only `audit_admin` that shows each admin only
  events of models and rows they may see (`faststudio.audit.visible_events`).
  New command: `faststudio pruneaudit --older-than DAYS`.
- Server-side sessions (ADR-0017): `Admin(session_store=store)` keeps sessions
  on the server; the cookie holds only a signed random token, stored by its
  SHA-256. Logout, "sign out everywhere" and password changes end copies of a
  cookie too; signing in always starts a new session. New public module
  `faststudio.sessions` (`SessionStore`, `StoredSession`, `StoreUnavailable`,
  `InMemorySessionStore`) and `faststudio.contrib.sessions`
  (`SessionModels`, `DatabaseSessionStore`); new command
  `faststudio clearsessions`; new error code `503 service_unavailable` while
  the store is unreachable. Without a store nothing changes. Turning a store
  on signs everyone out once.
- Shared rate limiting and the `redis` extra (ADR-0018):
  `Admin(client_rate_limiter=...)` makes the per-client budget configurable;
  `faststudio.RateLimiterUnavailable` makes sign-in and the password routes
  answer `503` instead of running unlimited; `pip install "faststudio[redis]"`
  adds `faststudio.contrib.redis` with `RedisRateLimiter` (atomic sliding
  window, HMAC-hashed keys) and `RedisSessionStore`. Needs Redis 7.0+ or
  Valkey 7.2+ and redis-py 5+; tested on Redis 7.4 and Valkey 8.1, and with
  redis-py 5.0. The base install's dependencies are unchanged.
- Field adapters and widgets (ADR-0019): `faststudio.fields.FieldAdapter` and
  `Admin(field_adapters=...)` make other column types (encrypted strings,
  money types) editable as built-in field types; never key columns.
  `fields.TIME` opts naive `Time` columns into the new `time` field type
  (read-only without it, as before). `ModelAdmin.widgets` picks built-in
  widgets (`textarea`, `email`, `url`, `tel`, `color`, `radio`, `code`),
  published as `FieldMeta.widget`; links and colour swatches render only for
  safe values.
- examples/rbac: a "Publish" action (needs `articles.publish`), "Delete
  selected", row-level visibility (drafts hidden from admins without
  `articles.edit`) and the audit log.
- docs/upgrading.md: upgrading from 0.2 to 0.3 (no changes required).

## [0.2.1] - 2026-12-02

### Added

- docs/auth.md: choosing an auth backend, setting up `contrib.auth`, what
  each permission allows in the API and the UI, related models, escalation
  rules, custom rules, passwords (with the common-password list's
  provenance), sessions and the CLI.
- docs/upgrading.md: 0.1 → 0.2 needs no changes; what to check if you
  customized backends, rate limiters or API clients; moving from
  `ModelUserBackend` to `contrib.auth`.
- `examples/rbac`: a `contrib.auth` app with a view-only group and a custom
  `articles.publish` permission, tested end to end (API and Playwright).
- README: a "Users and permissions" section pointing to the new guides.

### Fixed

- Admin UI: deleting a record could make its page fetch the deleted record
  once more before leaving (a `404` in the browser console). The record is
  now dropped from the cache only after its page has closed.

## [0.2.0] - 2026-11-30

### Added

- Many-to-many fields (ADR-0010). `ModelAdmin.many_to_many` opts in
  relationships over a plain association table, edited as a list of target
  keys. `ModelAdmin.many_to_many_limits` sets the most keys per field
  (default 500, at most 10 000). Both are validated at registration.
- API contract (additive, `schema_version` stays `"1"`):
  - `FieldType` `"many_to_many"`;
  - `FieldMeta.max_items`;
  - `Row.many_labels` and `Row.truncated`;
  - the choices endpoint for many-to-many fields;
  - `GET /models/{identity}/items/{pk}/links`: how many many-to-many links
    deleting the record would remove, per field (`LinkCountsResponse`);
  - a documented forward-compatibility rule for clients.
- Admin UI: many-to-many fields are edited with a searchable multi-select
  (removable chips, keyboard support, further pages loaded on scroll). Fields
  truncated on a record are shown read-only with an explanation and are
  never sent. The delete confirmation lists the links the delete removes.
- The example app has `Tag` and a `Task.tags` many-to-many field.
- Authorization (ADR-0011):
  - backend capabilities: `faststudio_capabilities` returning
    `BackendCapabilities`, with `PermissionBackend` and `PermissionSchema`
    in `faststudio.auth.capabilities`;
  - the public account guard in `faststudio.auth.guard`, and
    `FlagAccountGuard`;
  - async permission hooks on `ModelAdmin`;
  - `ModelAdmin.extra_permissions`;
  - `faststudio.has_perm` and `faststudio.ALL`.
- Every route is authorized per model:
  - `/meta` lists only viewable models;
  - labels and choices of models the admin may not view are withheld;
  - create without view returns a minimal `Row`.
- Escalation rules: nobody grants a permission they do not hold, whichever
  side of a relationship the write comes from. Only admins holding every
  permission may change the superuser-like flag or touch such accounts.
- API contract (additive): `PermissionsMeta.view`, `AccountMeta.admin_flag`.
- Admin UI: a "Not found or no access" page.
- `faststudio.contrib.auth`: `AuthModels(Base)` (users, groups,
  permissions on your declarative base), `DatabaseAuthBackend` (sign-in,
  superusers, per-user and group permissions, escalation rules, passwords),
  and the users/groups/permissions admins (`user_admin`, `group_admin`,
  `permission_admin` to customize). For admin staff accounts only.
- The `faststudio` command line (ADR-0012): `createadmin`,
  `changepassword`, `syncpermissions` (`--dry-run`, `--prune`, `--yes`) and
  `checkusers` (`--fix`). Passwords are only read interactively, twice.
  `--app` takes an `Admin`, a FastAPI application with one `Admin` mounted,
  or a factory returning either (e.g. `examples.basic.app:create_app`).
- `Admin(sync_permissions_on_startup=True)`. Several processes starting at
  once sync without errors or log noise (a deadlock victim is retried after
  a short backoff).
- `AccountManager.find_account`, `required_fields` and `create_admin`;
  `BackendCapabilities.username_audit` (`UsernameAudit`, `AuditedAccount`);
  `PermissionSchema.name_field`.
- Public password helpers in `faststudio.auth.passwords` for custom
  backends: `hash_password_async`, `verify_password_async`,
  `dummy_verify_async`, `prepare_dummy_hash`, `is_password_hash` (with the
  existing `hash_password`).
- `AccountGuard.secret_fields` (enforced at `register()`; a required member
  of the not yet released `AccountGuard` protocol, so custom guards written
  against earlier development builds must add it) and
  `BackendCapabilities.register_admins`.
- Passwords (ADR-0011, ADR-0013):
  - validators in `faststudio.auth.validators` (`DEFAULT_VALIDATORS`:
    length, similarity to name and email, not only digits, not one of
    20 000 common passwords). `CommonPasswordValidator()` uses a bundled
    list from Dropbox zxcvbn (MIT; provenance in
    `faststudio/auth/data/NOTICE` and `THIRD_PARTY_NOTICES`), or your own
    file;
  - the `accounts` capability (`AccountManager`) and `password_endpoints`;
  - `ModelUserBackend(password_validators=..., password_endpoints=False)`;
  - `POST /auth/password` and `POST /models/{identity}/items/{pk}/password`;
  - "Change password" and "Set password" in the UI;
  - contract (additive): `MetaResponse.capabilities`,
    `AccountMeta.set_password`.
- Sessions (ADR-0013):
  - `Admin(session_idle_timeout=...)` (off by default): sessions also end
    after that long without a request, and active ones slide. Off, the
    session cookie is unchanged from 0.1.x. Enable it only once every worker
    runs 0.2 (0.1 workers refuse the longer cookie);
  - `Admin(session_max_age=...)` also accepts int seconds;
  - "Sign out everywhere": `POST /auth/sign-out-everywhere`, a header button,
    the `session_revocation` capability (`SessionRevocation` in
    `faststudio.auth.capabilities`) and
    `MetaResponse.capabilities.sign_out_everywhere`. `contrib.auth`
    provides it; `ModelUserBackend(session_token_field=...)` names a string
    column of your user model for it (turning it on signs everyone out once);
  - a save that meets an expired session asks for the password in place and
    retries with the original input.

- Tested databases are documented (SQLite with Python 3.11–3.13,
  PostgreSQL 17, MySQL 8.4 LTS with `aiomysql[rsa]`); CI runs the MySQL
  suite.

### Changed

- The public API is now defined per module: in a public module (listed in
  docs/architecture.md, "Public API") the public names are exactly its
  `__all__`. `faststudio.admin`, `faststudio.model_admin` and
  `faststudio.auth.session` gained an `__all__`.
- The login rate limit treats spellings that MySQL's default collation
  signs in as one account as one username: besides case and width, also
  accents (`José` / `jose`), invisible characters (soft hyphen, zero-width
  space) and stroke letters (`ø` / `o`).
- The login rate limit also counts attempts per matched account (per client
  address) when the auth backend provides the `accounts` capability
  (`ModelUserBackend`, `contrib.auth`). Every spelling the database signs in
  as one account, including collation look-alikes the username key misses
  (`🅐lice` on MySQL), now shares that account's budget. Password changes
  count against the same keys. When only the account's budget is used up,
  login answers `401 invalid_credentials` (not 429), so a look-alike cannot
  reveal whether an account exists. Throttled requests never query the
  database. `RateLimiter` implementations see more keys (keys are opaque
  strings); the protocol is unchanged.
- The admin UI's first download is about a quarter smaller (main script
  505 kB → 375 kB, gzip 160 kB → 121 kB): the login page and its form
  libraries load only when needed.
- A write (POST, PATCH, DELETE) sent with an expired session cookie now
  gets `401 not_authenticated` instead of `403 csrf_failed`, with the dead
  cookie cleared; nothing runs in either case.
- The README and getting-started create the first admin with
  `faststudio createadmin`; the v0.1 `create_admin.py` script is kept under
  "Without the CLI".
- Auth backends that still implement 0.1.1's private account-guard methods
  without `faststudio_capabilities` fail at startup instead of silently
  losing their guard. `ModelUserBackend` provides its guard through
  `faststudio_capabilities`; its private `guards`, `before_write`,
  `check_model` and `protected_fields` methods are gone, so a subclass that
  overrode them must move its rules into an `AccountGuard` (startup logs a
  warning while such methods exist). Creates now reach the account guard
  (`WriteIntent.action == "create"`).
- Deleting a record removes the links of its opted-in many-to-many fields,
  and of opted-in fields of other models pointing at it, instead of
  answering `409`. Relationships that are not opted in behave as before.
- Foreign-key labels are loaded in chunks of at most 500 keys per query.
- Many-to-many writes lock the record's row with `SELECT ... FOR UPDATE` on
  PostgreSQL and MySQL/MariaDB, so host `ON UPDATE` triggers never fire when
  only links change. On SQLite a no-change `UPDATE` takes the write lock,
  so SQLite triggers do fire. Under PostgreSQL REPEATABLE READ, concurrent
  link edits of one record may merge (documented).

### Fixed

- A browser that disconnects while sending a create or edit no longer
  produces a server traceback ("Exception in ASGI application") or an
  error log; one debug line is logged instead.

## [0.1.1] - 2026-11-24

### Added

- `Admin(max_list_offset=...)` and the matching `max_list_offset` field in the
  SPA's runtime config.
- Error codes `self_lockout` and `last_admin` in the API contract.
- `ModelMeta.account` (additive, `schema_version` stays `"1"`): on the model
  that holds the admins' accounts it lists the fields an admin cannot change
  on their own record. The UI shows them read-only there and hides the delete
  button; the server enforces the rule regardless.

### Changed

- Lists and relation pickers stop at `max_list_offset` rows (default
  10 000): a page is reachable while `(page - 1) * page_size` is below it,
  and pages past that now return `400 invalid_query`. Before, pages up to
  100 000 were accepted (an `OFFSET` of up to 10 million rows). Response
  shapes are unchanged. **Migration:** pass
  `Admin(max_list_offset=...)` (up to 10 000 000) to restore deeper paging.
- With `ModelUserBackend`, `Admin.register()` now raises `ConfigurationError`
  for a model that maps the user model's table without being the user model
  or a subclass of it (an inheritance base class, a sibling subclass sharing
  the table, or a second class on the same table), because writes through it
  would bypass the account-safety checks. **Migration:** register the user
  model itself (or a subclass of it).

### Fixed

- An admin could lock themselves out: clearing their own `is_admin` /
  `is_active` flag or deleting their own row in the registered user model
  succeeded, and every later request returned 401. These writes now return
  `409 self_lockout`, and no write can remove the last active admin
  (`409 last_admin`, checked atomically in the write's transaction; ADR-0009).
- Writes that lose a race to a concurrent request (SQLite "database is
  locked", serialization failures, deadlocks, or an update of a row deleted
  meanwhile) return `409 conflict` instead of `500`.

## [0.1.0] - 2026-11-24

### Added

- Project scaffold: packaging with a wheel build hook that bundles the React SPA,
  CI (lint, mypy, tests on Python 3.11–3.13, security scans, wheel smoke test,
  Playwright E2E), release workflow with PyPI Trusted Publishing, CodeQL and
  Dependabot.
- Architecture docs, threat model and ADRs 0001–0008.
- `Admin` validates all options (values and types) at startup and raises
  `ConfigurationError` on misconfiguration: exactly one of `engine` (must be an
  `AsyncEngine`) or `session_maker`, an `AuthBackend` instance with async
  methods, title, `base_url`, `session_max_age` and `max_page_size` bounds.
- Secret key resolution from `secret_key=` or `FASTSTUDIO_SECRET_KEY`; startup
  fails if it is missing, too short, a known placeholder, sequential or a
  keyboard run, low diversity, hand-written and under 43 characters, or has
  surrounding whitespace. The secret never appears in error messages or `repr`.
- Public `AuthBackend` protocol and `AuthenticatedUser` dataclass with a
  required, non-empty `auth_version` for session revocation.
- `ModelAdmin` declarative options and `Admin.register()` (also usable as a
  class decorator). Registration validates everything at startup: mapped
  model, single-column primary key, unique identity and model, field names
  (with the list of available fields in the error), text-only
  `search_fields`, boolean/enum-only `list_filter`, `ordering` syntax,
  `page_size` within `max_page_size`, and that `exclude`d fields are not
  displayed, searched, filtered, sorted, made readonly or labelled (including
  through another attribute mapped to the same column). Unknown public class
  attributes are rejected so a misspelled option never fails open; typos and
  Django/SQLAdmin option names get a suggestion. Joined-table inheritance is
  supported. Visible fields with sensitive-looking names log a warning.
- Introspection of every visible column into a field description: type
  (`string`, `text`, `integer`, `float`, `decimal`, `boolean`, `date`,
  `datetime`, `enum`, `json`, `uuid`, `foreign_key`, `unsupported`),
  label, nullable/required/readonly flags, JSON-safe default, max length,
  enum choices, many-to-one relation target, timezone, precision/scale and
  help text from the column comment, integer ranges, and a `create_only` flag
  for natural primary keys. Writability fails closed: database- or
  SQLAlchemy-maintained columns, value-converting `TypeDecorator`s and
  unsupported types are read-only; relations only target primary keys;
  sensitive and unsupported defaults are not published. A warning is logged
  when `can_create` is enabled but a required column can never be supplied.
- Versioned API contract (`schema_version` "1") as frozen Pydantic models
  (`MetaResponse`, `ModelMeta`, `FieldMeta`, `ListResponse`, `Row`,
  `ChoicesResponse`, `UserResponse`, `LoginRequest`, `ErrorResponse`), with
  `ModelMeta` built from registered models (relation targets resolved
  across the registry, preferring the table owner under single-table
  inheritance; sortable-field allowlist computed at registration). Login
  passwords never appear in `repr` or errors, usernames reject control
  characters, error details never echo inputs, and unsafe integer bounds
  are not published.
- `scripts/export_contract.py` exports the contract to a committed,
  deterministic JSON Schema; `pnpm gen:contract` generates
  `frontend/src/api/contract.gen.ts` from it. CI and pre-commit fail on drift.
- `Admin` mounts an isolated sub-application at `base_url`: the bundled SPA
  with history fallback, runtime config injected into `index.html`
  (`SpaConfig`, escaped), hashed assets, a JSON-only `/api` namespace, and
  every error in the contract format (new code `method_not_allowed`; 422s
  list `loc`/`msg`/`type` only; 500s are generic and logged).
- Security headers on every admin response, including redirects and 500s:
  strict CSP, `nosniff`, `Referrer-Policy`, `X-Frame-Options: DENY`,
  COOP/CORP, `Permissions-Policy`, HSTS over HTTPS and `Cache-Control`.
- Same-origin guard on every `/api/*` request, including reads, so a
  permissive host CORS policy cannot expose admin data (ADR-0008).
- Works behind path-prefix proxies (`--root-path`): the SPA shell, assets,
  API URLs and the trailing-slash redirect include the prefix.
- Authentication: `POST /auth/login`, `POST /auth/logout`, `GET /auth/me`;
  every other API route requires a session. Public `ModelUserBackend`
  (admins from your own user model, argon2id, timing-equalized failures),
  `hash_password()`, `RateLimiter`, `RateLimitDecision` and
  `InMemoryRateLimiter` (default 5 attempts / 15 min per IP + username).
- Signed, HttpOnly, SameSite=Lax session cookies with absolute expiry and
  revocation when a user's password or access changes.
- CSRF protection for every unsafe API request: signed double-submit tokens
  bound to the session, rotated on login and logout.
- Read API (session required): `GET /meta`, `GET /models/{identity}/items`
  (pagination, case-insensitive search, sorting and filters, all validated
  against the `ModelAdmin` allowlists; anything else is `400`),
  `GET /models/{identity}/items/{pk}` and foreign-key
  `GET /models/{identity}/fields/{field}/choices`. Rows carry relation labels
  from visible fields; large integers are sent as strings.
- Write API (session + CSRF required): `POST`, `PATCH` and `DELETE` on
  `/models/{identity}/items`. Bodies are validated by write schemas generated
  at registration (unknown, readonly, excluded, managed and primary-key
  fields rejected with 422), values at least as strictly as the database,
  foreign keys checked, `can_*` flags enforced server-side, integrity errors
  returned as 409, bodies capped at 1 MiB (new error code
  `payload_too_large`).
- `Admin(title=...)` rejects control and invisible formatting characters.
- Playwright E2E now runs the built SPA through the real admin mount and
  fails on any CSP violation.
- Frontend foundation: login page (React Hook Form + Zod, generic errors,
  `next` limited to in-app paths), authenticated layout with sidebar built
  from `/meta`, dashboard of registered models, light/dark/system theme
  (`faststudio:theme`), typed API client that sends the CSRF header on writes
  and returns to login when a session expires mid-use. Toasts use a small
  in-house component because toast libraries that inject `<style>` elements
  violate the admin's strict CSP, and zod runs without its `eval` probe.
  The theme toggle cycles light, dark and system (system follows OS changes).
  Playwright now signs in end to end, covers session expiry, and fails on any
  `securitypolicyviolation` event, unexpected 401 or console error.
- List view: a table per model built from `list_display` with type-aware
  cells (booleans, enum labels, foreign-key labels, localised datetimes,
  exact big integers, truncated text and JSON), sortable headers
  (`aria-sort`), debounced search, boolean/choice filters (including
  "Empty" for nullable fields) and pagination. View state lives in the URL
  and is validated against the model metadata before any request, so
  shared links, reload and the back button work and tampered links never
  produce a `400`. Starting a search adds a history entry (Back undoes it);
  refining it does not. Previous results stay visible while the next page
  loads (with a notice if a refresh fails), and stale requests are cancelled.
- A signed-in admin who opens the login page is sent straight to `next`.
- Create and edit forms generated from the model metadata: one widget per
  field type (text, numbers, decimals, switches, tri-state booleans, enum
  selects, date/datetime pickers, JSON and UUID inputs) and a searchable
  picker for foreign keys backed by the choices endpoint. The browser
  applies the same rules as the server (lengths in characters, integer
  ranges with exact big integers, decimal precision/scale, timezone-aware
  datetimes) and server validation errors appear next to their fields.
  Edits send only changed fields; readonly and create-only fields are
  shown but locked; models with editing disabled are read-only.
- Delete with a confirmation dialog built on the native `<dialog>` element
  (no injected styles, so it works under the strict CSP); refused deletes
  (`409`) are explained. Leaving a form or signing out with unsaved changes
  asks first; deleting the record and session-expiry redirects are never
  blocked.
- Toasts confirm creates, saves and deletes. Records link from the first
  list column; an "Add" button appears when creating is allowed.
- Model pages are loaded on demand, keeping the initial bundle small; a
  page whose code cannot be loaded (e.g. a tab opened before an upgrade)
  offers a reload, and a progress bar shows while pages load.
- `examples/basic`: a runnable shop back office (users, categories,
  products, tasks) covering every supported field type, with demo data, a
  `create_admin` command and a throwaway `--ephemeral` mode. Playwright now
  runs against it, and the wheel smoke test runs it on the installed wheel
  (SPA shell, every referenced asset, sign-in, list, create, delete).

### Security

- Login verifies passwords in worker threads (at most 4 at a time per event
  loop), so login floods no longer block the event loop shared with the host
  application.
- Each client address gets at most 30 login attempts per 15 minutes across
  all usernames (on top of the per-username limit), stopping password
  spraying from one address.
- A session or CSRF cookie sent more than once (planted by a sibling
  subdomain) is refused by the server and the UI.
- Requires `starlette>=0.49.1` (Range-header DoS, CVE-2025-62727),
  `fastapi>=0.120.1` and `pydantic>=2.10`; CI now also tests the minimum
  supported versions.
- Logged request paths are escaped (no terminal control sequences in logs).
- Release workflow re-runs every check on the tagged commit, uses no
  dependency caches and does not persist checkout credentials; the build
  backend is pinned.

### Fixed

- List cells show offset-less values of timezone-aware datetime columns
  (e.g. from SQLite) as UTC, consistent with the edit form; they were shown
  as local time.
- Model display names keep acronyms that contain digits together
  (`E2EUser` -> "E2E users", previously "E2 E users").


[Unreleased]: https://github.com/bekzod818/faststudio/compare/v1.1.2...HEAD
[1.1.2]: https://github.com/bekzod818/faststudio/releases/tag/v1.1.2
[1.1.1]: https://github.com/bekzod818/faststudio/releases/tag/v1.1.1
[1.1.0]: https://github.com/bekzod818/faststudio/releases/tag/v1.1.0
[1.0.2]: https://github.com/bekzod818/faststudio/releases/tag/v1.0.2
[1.0.1]: https://github.com/bekzod818/faststudio/releases/tag/v1.0.1
[1.0.0]: https://github.com/bekzod818/faststudio/releases/tag/v1.0.0
[0.8.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.8.0
[0.7.1]: https://github.com/bekzod818/faststudio/releases/tag/v0.7.1
[0.7.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.7.0
[0.6.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.6.0
[0.5.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.5.0
[0.4.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.4.0
[0.3.1]: https://github.com/bekzod818/faststudio/releases/tag/v0.3.1
[0.3.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.3.0
[0.2.1]: https://github.com/bekzod818/faststudio/releases/tag/v0.2.1
[0.2.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.2.0
[0.1.1]: https://github.com/bekzod818/faststudio/releases/tag/v0.1.1
[0.1.0]: https://github.com/bekzod818/faststudio/releases/tag/v0.1.0
