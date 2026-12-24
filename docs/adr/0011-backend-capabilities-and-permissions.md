# ADR-0011: Backend capabilities, authorization and contrib.auth

- Status: Accepted (2026-11-25, maintainer approval with amendments A1–A7)
- Date: 2026-11-24
- Amends: ADR-0004 (decision 1), ADR-0009 (made public), threat model T2 and new T9.
  Plan: docs/plans/v0.2.md §2, §4
- Amended by: ADR-0029 §1.2 (2026-12-24): from 1.0 a breaking contract
  change needs `/api/v2` with `schema_version "2"`, in a major release only;
  from 1.0, ADR-0029 §1.1 restates and extends this ADR's rules for
  Protocols and dataclasses.

## Context

v0.1 treats every authenticated admin as all-powerful. v0.2 adds optional
Django-style users, groups and permissions, while `ModelUserBackend` users
keep v0.1 behaviour and core never imports `contrib`. ADR-0009 deferred
public naming, capability detection, refusal codes, a shared guard helper
and the definition of "admin".

## Decision

1. **Capabilities are namespaced.** A backend may define
   `faststudio_capabilities`, returning a frozen `BackendCapabilities` with
   optional `account_guard`, `permissions`, `user_admin`,
   `session_revocation` and `register_admins`.
   - Unknown or unrelated attributes on a backend are never inspected.
   - Startup validates each present capability.
   - Capability methods receive an `AsyncSession` and never a `Request`,
     because the CLI has no request.
   - A backend whose `guards`, `before_write` and `check_model` (the 0.1.1
     private protocol) are all callable, but which has no
     `faststudio_capabilities`, gets a `ConfigurationError`, so it cannot
     fail open. A lone unrelated attribute never triggers this.
2. **Vocabulary.** The actions are `view`, `create`, `edit` and `delete`.
   - Codenames are `<identity>.<action>`, plus
     `ModelAdmin.extra_permissions` keys (`[a-z][a-z0-9_]{0,40}`, not one of
     the actions, codename at most 100 characters).
   - `edit` implies `view`.
3. **Resolution.** `PermissionBackend.resolve(session, user)` returns
   `ALL | frozenset[str]`, once per request, cached on `request.state`.
   - Without the capability: `ALL`, with 0 queries.
   - In contrib: superuser gives `ALL` with 0 queries; otherwise exactly
     1 query (direct ∪ group permissions).
4. **Hooks.** Async classmethods on `ModelAdmin`:
   - `has_view_permission(request, obj=None)`
   - `has_create_permission(request)`
   - `has_edit_permission(request, obj=None)`
   - `has_delete_permission(request, obj=None)`

   Each defaults to the static flag AND the permission. `has_perm(request,
   codename)` is public. Object-level hooks run on retrieve, edit and delete
   only: **they do not filter lists or choices** (a list-query hook is
   v0.3). An object-level refusal answers 404 on retrieve, and 403 on edit
   and delete (documented).
5. **Enforcement** on every route (`403 forbidden`), checked by a test that
   enumerates the mounted routes:
   - `/meta` lists only models the user can view, `permissions` gains
     `view`, and `relation.target_identity` is null for targets the user
     cannot view.
   - Choices need create or edit on the source, and answer `403` without
     view on the target.
   - FK and M2M labels of targets the user cannot view fall back to the
     primary key, in list and detail responses. FK and M2M fields pointing
     to such targets are readonly for that user, so the existence check
     cannot probe a denied model.
   - **Implications:** `edit` implies `view`. `create` and `delete` without
     `view` are API-only, because `/meta` lists only viewable models.
     Create without view returns a minimal `Row` (`pk` plus the submitted
     fields). The full table is in docs/auth.md ("What each grant allows").
6. **Escalation rules**, enforced by core before the account guard, on
   **create, update and delete**. The guard capability declares the
   superuser-like flag and the permission-bearing M2M fields, including any
   writable reverse sides. Checking a target account holding `ALL` resolves
   the target's permissions; this adds queries on guarded writes only.
   - Only a user holding `ALL` may set or change the superuser-like flag
     (including on create), edit or delete an account holding `ALL`, or set
     another user's password. Nobody may set their **own** password through
     the set-password endpoint; that goes through `POST /auth/password`.
   - **Effective-permission rule:** for any write that changes anyone's
     effective permissions, the codenames each affected user would gain
     (`effective_after − effective_before`) must be a subset of the actor's,
     unless the actor holds `ALL`. This covers `user.permissions`,
     `user.groups` (self-membership included), `group.permissions` (every
     member is affected) and writable reverse sides.
     - It is computed **before the flush, from the intent** (only
       association rows change), in the write's transaction, after locking
       the affected group and user rows (`FOR UPDATE`, primary-key order).
     - A refusal is `403 forbidden`, before the account guard.
     - A conservative closed form keeps the query count fixed: for
       `group.permissions`, the added codenames must be within the actor's;
       for `user.groups` / `user.permissions`, `(perms(added groups) ∪ added
       codenames) − effective_before(u)` must be within the actor's. This is
       slightly stricter than "no user may gain", which is documented.
     - Removals are never escalation. The guard capability supplies the
       affected models and the resolver, so core stays contrib-agnostic.
7. **Guard (ADR-0009, now public).**
   - "Admin" is defined by flags only; group-granted permissions do not
     count.
   - `FlagAccountGuard(model, pk_field, flags)` is the shared public helper.
   - There are no new refusal codes; permission denials are always
     `403 forbidden`, never `WriteRefused`.
8. **`faststudio.contrib.auth`:**
   - `AuthModels(Base, table_prefix="faststudio_")` declares
     `FastStudioUser`, `FastStudioGroup`, `FastStudioPermission` and three
     association tables. Calling it twice on the same `Base` raises
     `ConfigurationError`.
   - `DatabaseAuthBackend` reuses core hashing, dummy verification and
     `auth_version` (`password_hash | is_active | is_superuser |
     session_token`).
   - New users get an unusable hash.
   - Password validators live in core (`faststudio.auth.validators`) and are
     re-exported by contrib.
9. **Contract versioning.** New keys and enum values are additive and keep
   `schema_version "1"`. Clients must ignore unknown keys and treat unknown
   `FieldType` values as `unsupported`. Removing, renaming or changing a
   meaning requires `"2"`.

## Alternatives considered

- **Duck-typed capability methods** (ADR-0009's private form): risk of
  accidental matches and failing open.
- **Permissions in core with core-owned tables:** contradicts ADR-0004 for
  `ModelUserBackend` users.
- **Django action names** (`add`, `change`): inconsistent with the
  contract.

## Consequences

- `ModelUserBackend` users see no behaviour change and no new HTTP write
  path. The HTTP password endpoints are opt-in for that backend
  (`password_endpoints=False` by default), because every one of its admins
  holds `ALL`. Responses gain only additive keys:
  - in `/meta`: `permissions.view`, `capabilities`, `account.set_password`
    (false unless opted in) and `account.admin_flag`;
  - on detail rows: `many_labels` and `truncated`, empty without M2M
    fields.
- With the `user_admin` and `session_revocation` capabilities, FastStudio
  may write to the host's user table, but only through capabilities the
  backend explicitly provides. Threat model T2 is amended accordingly.
- Permission changes take effect on the next request; group changes don't
  revoke sessions.

## Implementation notes (M17, approved 2026-11-25)

Decisions the plan left open, approved with the M17 plan:

1. **Escalation logic lives in core.** The backend declares where users,
   groups and permissions live with `BackendCapabilities.permission_schema`
   (`PermissionSchema`: models, codename attribute, relationship names of
   each writable side). It needs `permissions` and an `account_guard` that
   covers its user model. (§6 says "the guard capability declares"; after
   the architect review the schema moved to `BackendCapabilities`, so the
   account guard keeps only account-safety concerns such as `admin_flag`.) Core reads and locks
   the association tables with its own many-to-many introspection
   (ADR-0010). The backend only resolves accounts
   (`PermissionBackend.resolve_accounts`). Core refuses to register a mapping
   of a declared association table, or a writable many-to-many over one that
   the schema does not declare. Renaming a permission's codename counts as
   granting the new codename to its holders.
2. **Removing links on the other side** when a record is deleted needs only
   the delete permission on that record's model (removals never escalate).
3. **Link counts** (`GET .../links`) leave out fields of models the admin may
   not view.
4. **Relations to models the admin may not view** are readonly for them:
   `/meta` marks them readonly, and writing one is `422 extra_forbidden`,
   before the existence check.
5. **The SPA** shows one "Not found or no access" page for models missing
   from `/meta` and for `403` answers.

Also: creates reach the account guard (`WriteIntent.action == "create"`);
`ModelUserBackend` provides its guard as `FlagAccountGuard` through
`faststudio_capabilities`, and its private 0.1.1 guard methods are removed.

**Protocol evolution (approved 2026-11-25).** Released capability protocols
(`AccountGuard`, `PermissionBackend`) are frozen: adding a member to a
`runtime_checkable` protocol breaks every third-party implementation. New
behaviour arrives as a new optional `BackendCapabilities` field, or as a
method with a documented default that core probes for. `BackendCapabilities`
and `PermissionSchema` are keyword-only dataclasses, so new fields with
defaults are additive.

**Security review fixes (M17).** Other mappings of the user, group and
permission tables are refused at `register()`; the codename is read through
its mapped attribute; an account `resolve_accounts` does not report counts
as holding `ALL` when it is the target; the target account is re-read under
a lock before the flag and `ALL` checks; the object-level view hook also
applies to edit, delete and link counts (404).

## Implementation notes (M18a, approved 2026-11-25)

- **Names.** The capability called `user_admin` in §1 and in the
  Consequences shipped as `BackendCapabilities.accounts`, protocol
  `AccountManager` (`password_validators`, `user_inputs`, `check_password`,
  `set_password`; accounts named by the `AuthenticatedUser.id` string). The
  HTTP password endpoints are switched on by a separate
  `BackendCapabilities.password_endpoints` (off for `ModelUserBackend`
  unless `password_endpoints=True`), because the CLI always uses `accounts`.
  M19 adds `find_account`, `required_fields` and `create_admin` before
  0.2.0 is tagged.
- **Validators** live in core (`faststudio.auth.validators`). A
  common-password list is bundled and on by default (A5, resolved in v0.2
  item 4: Dropbox zxcvbn, MIT; see `faststudio/auth/data/NOTICE`).
- **Setting another account's password** needs every permission *and* the
  model's edit hooks (`can_edit`, `has_edit_permission(obj)`); a record
  hidden by `has_view_permission(obj)` is a 404, as on retrieve.

## Implementation notes (M18b, approved 2026-11-25)

- **Secret fields.** `AccountGuard.secret_fields(model)` (new, before the
  protocol is released) names columns that must never be shown;
  `Admin.register()` fails unless they are excluded. `contrib.auth` declares
  `password_hash` and `session_token`; `ModelUserBackend` declares none, so
  v0.1 apps keep starting (with the existing warning).
- **`BackendCapabilities.register_admins`** (keyword-only, additive) is
  called with the `Admin` at the end of its construction. `contrib.auth`
  registers its users, groups and permissions admins unless
  `DatabaseAuthBackend(register_admins=False)`; the default admin classes
  are public factories (`user_admin`, `group_admin`, `permission_admin`) to
  subclass.
- **Usernames.** A `username_normalized` column (NFKC + case-fold, kept in
  sync on assignment) with a plain unique index replaces the functional
  `lower(username)` index: same behaviour on SQLite, PostgreSQL and MySQL,
  and clean Alembic autogenerate.
- **Lock order across chunks** (M17 follow-up): only matters above 500
  keys in one write; the worst case is a deadlock, which is a documented
  `409`. A PostgreSQL test pins "409, never 500" for concurrent writes on
  admin accounts.
- **Codename count (A3).** The warning when codenames exceed 10 000 moves to
  `syncpermissions` (M19): only there are all registered models known.
- **Password helpers are public** (`faststudio.auth.passwords.__all__`):
  `hash_password`, `hash_password_async`, `verify_password_async`,
  `dummy_verify_async`, `is_password_hash`, `prepare_dummy_hash`. Contrib
  depends only on public core API; custom backends need the same helpers.

## Public API at 0.2.0 (freeze review, maintainer-approved 2026-11-29)

The architect's freeze review (docs/plans/v0.2.md, item 6) found no renames.
Frozen at 0.2.0, in addition to everything public in v0.1.1:

- **Protocols:** `AccountGuard`, `PermissionBackend`, `AccountManager`,
  `UsernameAudit`, `SessionRevocation`, `PasswordValidator` (and v0.1's
  `AuthBackend`, `RateLimiter`).
- **Keyword-only dataclasses:** `BackendCapabilities`, `PermissionSchema`,
  `AuditedAccount`, `WriteIntent`, `CliIO` (its fields; its methods are
  private).
- **Other names:** `ALL`, `AllPermissions`, `Permissions`, `FlagAccountGuard`,
  `WriteRefused`, `RefusalCode`, `WriteAction`, `PostWriteCheck`, `has_perm`,
  the four validators, `DEFAULT_VALIDATORS`, `validate_password`, the six
  password helpers, `new_session_token`, `faststudio.cli.main`, and
  `contrib.auth`'s `AuthModels`, `DatabaseAuthBackend`, `user_admin`,
  `group_admin`, `permission_admin`, `normalize_username`, and in
  `contrib.auth.models` also `MAX_USERNAME_LENGTH` and the mixins (for type
  hints).
- **Options:** `Admin(session_max_age=int | timedelta, session_idle_timeout,
  sync_permissions_on_startup)`; `ModelAdmin.many_to_many`,
  `many_to_many_limits`, `extra_permissions` and the four
  `has_*_permission` hooks; `ModelUserBackend(password_validators,
  password_endpoints, session_token_field)`; `DatabaseAuthBackend(...,
  register_admins)`.
- **CLI:** `createadmin`, `changepassword`, `syncpermissions`, `checkusers`,
  `--app`, exit codes 0, 1, 2 and 130.
- **HTTP contract** (`schema_version` "1"): the additions in plan §5.

Rule: in a public module (listed in docs/architecture.md, "Public API") the
public names are exactly its `__all__`, pinned by
`tests/unit/test_package.py`. `faststudio.api` and the Python module
`faststudio.schemas.contract` are private; `RateLimiter` keys are opaque.

## Public API at 0.3.0 (freeze review, maintainer-approved 2026-12-06)

The architect's freeze review (docs/plans/v0.3.md §10) found no renames.
Frozen at 0.3.0, in addition to everything public in 0.2:

- **Modules and names:** `faststudio.actions` (`action`, `ActionRefused`),
  `faststudio.audit` (`AuditEvent`, `AuditSink`, `visible_events`),
  `faststudio.sessions` (`SessionStore`, `StoredSession`, `StoreUnavailable`,
  `InMemorySessionStore`), `faststudio.fields` (`FieldAdapter`, `TIME`),
  `faststudio.RateLimiterUnavailable`, `faststudio.auth.permissions.current_admin`,
  and the contrib packages `audit`, `sessions` and `redis` (ADR-0014–0019).
- **Options:** `Admin(max_action_keys, audit_log, session_store,
  client_rate_limiter, field_adapters)`; `ModelAdmin.visible_rows`,
  `actions`, `audit_redact`, `widgets`.
- **Values, signatures and tables:** as listed in docs/plans/v0.3.md §10,
  including the frozen string values, the constructor signatures and the
  `faststudio_audit_event` / `faststudio_session` columns.
- **Evolution:** `AuditSink` and `SessionStore` grow only through documented
  optional members that FastStudio looks for; `AuditEvent` and
  `StoredSession` gain fields only with defaults.

`tests/unit/test_package.py` pins every `__all__`.

## Public API at 0.4.0 (freeze review, maintainer-approved 2026-12-10)

The architect's release review (M41) found no new public modules or names
and no renames. Frozen at 0.4.0, in addition to everything public in 0.3:

- **Options:** `ModelAdmin.related` (ADR-0021), `ModelAdmin.can_export` and
  `ModelAdmin.export_fields` (ADR-0022); `Admin(max_export_rows)`, 1 to
  1,000,000, default 10,000.
- **Extra:** `faststudio[excel]` (openpyxl, imported only to build a
  workbook).
- **Values:** the composite-key wire form (ADR-0020 §2: each part encoded
  and escaped for `%`, `,` and `/`, parts joined by `,`); the permission
  codename `"<identity>.export"`; the audit action `export` with the
  `changes` keys `format`, `rows`, `filters` and `search`; the error code
  `export_too_large`; the export formats `csv` and `xlsx`; the list
  parameters `related_to` and `parent`.
- **HTTP contract** (`schema_version` "1"): `ModelMeta.pk_fields`,
  `related` and `export_formats`, `RelatedMeta`,
  `MetaResponse.max_export_rows`, and `GET /models/{identity}/export`.
- **Evolution:** a `has_export_permission` hook, more export formats or
  composite-key parents for related panels would be additive.

## Public API at 0.5.0 (freeze review, maintainer-approved 2026-12-14)

The architect's release review (M49, on `release/0.5.0rc1`, head
`d280eeb`) found two new public modules, exactly as ADR-0023 and ADR-0024
name them, no other new public name, and no rename or removal of 0.4 API.
No new required runtime dependency and no new extra. Frozen at 0.5.0, in
addition to everything public in 0.4:

- **Modules and names** (pinned in `FROZEN_MODULES`):
  `faststudio.storage` (exactly `Storage`, `LocalStorage`, `Upload`,
  `StorageUnavailable`) and `faststudio.dashboard` (exactly `Metric`,
  `RecentRecords`, `Chart`). The top-level `faststudio.__all__` is
  unchanged.
- **Signatures:**
  - `Upload(*, kind="file", max_bytes=10 * 2**20, accept=None)`, a frozen
    keyword-only dataclass; `kind` `"file"` or `"image"`, `max_bytes` 1 to
    2**30, `accept` normalized to a tuple.
  - `Storage`, a `runtime_checkable` protocol of three coroutines:
    `save(key, chunks)`, `open(key)` (raises `FileNotFoundError` when
    awaited, before any byte) and `delete(key)` (missing is not an error);
    the optional `keys()` yielding `(key, aware UTC datetime)`.
    `Admin(storage=...)` requires `save`, `open` and `delete` to be
    `async def` methods.
  - `StorageUnavailable(FastStudioError)`: routes answer `503
    service_unavailable`.
  - `LocalStorage(root)`: public members are exactly `save`, `open`,
    `delete` and `keys`; no public `root` or other attribute.
  - `Metric(model, title, *, aggregate="count", field=None, where=None)`,
    `RecentRecords(model, title, *, ordering, fields=None, limit=5)`,
    `Chart(model, title, *, group_by, bucket=None, aggregate="count",
    field=None, where=None, kind="bar", limit=12)`: frozen dataclasses,
    every argument after `title` keyword-only, the arguments readable as
    normalized attributes, equality and hashing by identity (ADR-0024,
    amendment M46).
- **Options:** `Admin(storage=None, dashboard=())` (at most 24 widgets);
  `ModelAdmin.uploads` (default empty), in `OPTION_NAMES`.
- **CLI:** `pruneuploads --app ... --older-than DAYS [--dry-run] [--yes]`
  (DAYS 1 to 36500); exit code 2 without a storage or without `keys()`, 1
  when aborted or when a delete failed, under the 0.2 exit codes.
- **Values:**
  - the stored key `<32 lowercase hex>/<safe name>`, validated by
    `^[0-9a-f]{32}/[A-Za-z0-9][A-Za-z0-9._-]{0,99}$` (at most 133
    characters, hence `String(133)` or longer); the safe-name rules of
    ADR-0023 §2 and its M43 amendment; keys are not secrets but never leave
    the server;
  - the field types `file` and `image`; a file field reads as `{"name":
    str}` or null and is written as an upload token, null (clear) or
    omitted (unchanged); upload tokens are opaque and valid for one hour;
  - the request header `X-FastStudio-Filename` (percent-encoded UTF-8, at
    most 1024 characters) and the query parameter `inline` (absent or `1`);
  - the validation issue types `filename`, `file_type`, `inline`,
    `upload_invalid` and `upload_in_use`;
  - downloads: `Content-Disposition` attachment (inline only for sniffed
    PNG, JPEG, GIF or WebP with `inline=1`), `X-Content-Type-Options:
    nosniff`, `Cache-Control: private, no-store` and the policy `sandbox;
    default-src 'none'; frame-ancestors 'none'; base-uri 'none';
    form-action 'none'`, set by the security headers middleware and never
    taken from a response. The behaviour is frozen; the Python constant
    `DOWNLOAD_CSP` stays private;
  - script-capable types are never accepted or served as themselves; the
    type table only grows (an `accept` entry valid in 0.5 stays valid);
  - the audit action `cli:pruneuploads` with the `changes` keys
    `older_than` and `deleted`; file field changes recorded as `{"name":
    ...}`, never the key or the token;
  - widget kinds `metric`, `records`, `chart`; aggregates `count`, `sum`,
    `avg`, `min`, `max`; buckets `day`, `week` (ISO, Monday), `month`, in
    UTC, with keys `YYYY-MM-DD` / `YYYY-MM`; chart kinds `bar`, `line`;
    limits 1–20 records and 1–60 points; the number table of ADR-0024 §5;
    the "Other" (`other: true`, `key: null`) and "(none)" points; `where`
    values as list-filter wire values.
- **HTTP contract** (`schema_version` "1", additive): `FieldMeta.upload`
  (`UploadMeta`, default null), `UploadResponse`,
  `MetaResponse.dashboard` (`WidgetMeta`, default empty), `WidgetData`
  (`MetricData`, `RecordsData`, `ChartData`, `ChartPoint`), and the routes
  `POST /models/{identity}/fields/{field}/upload` (`201`),
  `GET /models/{identity}/items/{pk}/files/{field}` and
  `GET /dashboard/{id}`. No new error code (`413`, `429`, `503` reuse
  existing codes). `WidgetMeta.id` is an opaque string to clients (today
  the declaration position).
- **Forward compatibility** (extends §9): clients skip widgets whose `kind`
  they do not know, and ignore unknown `chart_kind`, `bucket`, `aggregate`
  values, `ValidationIssue.type` values and `UploadMeta.accept` entries.
  docs/api-contract.md, "Forward compatibility", states this before the tag.
- **Not public:** `faststudio._files` (type table, key and safe-name
  helpers), `faststudio._dashboard`, `faststudio.api.uploads`,
  `faststudio.api.dashboard`, `faststudio.security.headers`, and every
  name in `faststudio.storage` or `faststudio.dashboard` outside `__all__`.
- **Evolution:** these would be additive: optional `Storage` members
  (signed URLs, `exists`, `size`) that FastStudio looks for; per-field
  storage (`Upload(storage=...)`); contrib or extra storages (S3);
  thumbnails behind an extra; new file types in the table; new widget kinds,
  aggregates or buckets; a keyword `period=` on `Metric`; host widget data
  functions on the same `WidgetData` schema; uploads on account and
  permission models.
