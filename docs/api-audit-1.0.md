# Public API audit for 1.0

This is the M68 audit of the v1.0 plan (docs/plans/v1.0.md §2.1). Every
item that the M67 and M68 stability pins record, and every shape, property
and enum value of the frozen contract baseline, gets one verdict here.
ADR-0030 ("Public API at 1.0") turns the verdicts into decisions. ADR-0029
says what the stability promise covers.

## How to read it

- **Items.** An item is a stable id built by `tests/stability/_audit.py`
  from the committed tables in `tests/stability/tables/` and from
  `tests/stability/contract/baseline.schema.json`. There are 1211 of them:
  the 1198 of the M68 audit, 10 pinned in M69 and 3 in M70.
  Examples, by kind:
  - Python names: `py:faststudio.admin.Admin(engine)`, and re-export paths
    such as `py:faststudio.Admin`, which are items of their own;
  - Literal aliases and fields, and each of their values:
    `literal:faststudio.storage.Upload.kind=image`;
  - routes and serving rules: `route:GET /api/v1/meta`;
  - error codes, and the code each `HTTPException` status maps to:
    `error:http 404`;
  - headers, and the pinned header scenarios: `header:scenario download`;
  - hook exceptions (the scenarios of `http_hook_exceptions.json`, how an
    exception raised by host code maps to an HTTP answer):
    `hook:ActionRefused from an action`;
  - CLI commands, arguments and exit codes, and whether a command is
    required: `cli:command_required`;
  - wire names, and the SPA's constants:
    `wire:spa frontend/src/api/client.ts#CSRF_COOKIE`;
  - contract shapes, properties and enum values:
    `contract:FieldMeta.help_text`.
- **Rows.** A row names one item or a pattern in which `*` matches any
  text. The most specific matching row decides: the one with the most
  literal characters, then the fewest `*`. Broad `keep` patterns come
  first in each section; the rows after them override single items. Two
  equally specific best rows for one item, and a row that decides no item,
  are errors.
- **The frozen list.** `tests/stability/audit_items.txt` holds the 1198
  items this audit was written against, plus the 10 pinned in M69 and the
  3 in M70, each decided by its own row. Wildcards decide only items on that
  list. An item pinned after M68 must be decided by a row of its own,
  without `*`, so a broad `keep` never accepts a new name silently. After
  adding the row, regenerate the list with
  `uv run python -m tests.stability._audit --write` and review the diff.
- **Verdicts:**
  - **keep:** no change for 1.0. Where an item is pinned but not covered by
    ADR-0029 (the pins record more than the promise), the note says so.
  - **rename:** a new name, with the old one as a deprecated alias in 0.8,
    removed in 1.0.
  - **make private:** deprecated in 0.8 and removed in 1.0.
  - **document:** real and relied on, but not (fully) documented. The docs
    change in 0.8; the code does not.
  - **fix:** the code and its docs disagree, or the code is inconsistent
    with its own family. One of them changes in 0.8. A code fix is additive
    or a bug fix.
- **Migration.** Every verdict other than `keep` carries a `Migration:` line
  that can go into the CHANGELOG as written.

## Checks and results

The checks of plan §2.1, and what each found:

- **Naming patterns** (`has_*`, `*_fields`, `*_permission`, `Admin`
  arguments against `ModelAdmin` options): uneven in places (`exclude`,
  `many_to_many_limits`, `Admin(rate_limiter)`, `Admin(audit_log)`), but
  nothing worth a rename. These are listed in ADR-0030, "Alternatives".
- **One concept, two names:**
  - two import paths for one object (`faststudio.hash_password`, the
    re-exported validators, the `contrib` admin factories): keep; both
    paths are covered;
  - `register_admins` is a flag on `DatabaseAuthBackend` and the callback
    in `BackendCapabilities`: keep, because the flag decides whether the
    callback is set.
- **Private or SQLAlchemy-internal types** (ADR-0028):
  - private Literal aliases and `_WhereValue` appear in field annotations:
    keep; their values are covered;
  - mixin columns pin as `MappedColumn`: keep; the schema is covered
    through `contrib:`;
  - SQLAlchemy engine, session and column types are the accepted surface.
- **`Any` in public signatures:**
  - `visible_events`: document;
  - `redis: Any`, `type[Any]` for mapped classes, `async_sessionmaker[Any]`
    and `WriteIntent.obj`: keep.
- **Mutable defaults and boolean traps:** none (ADR-0030, finding 10).
  Every boolean argument is keyword-only.
- **Exceptions without a documented trigger:** every exception has one,
  but the hook mapping had gaps:
  - where `WriteRefused` is honoured;
  - best-effort cleanup;
  - `503` after a commit;
  - unchecked refusal codes.

  These are fixed or documented (ADR-0030 H1 to H6).
- **Keys whose meaning differs:**
  - the CLI audit `changes.deleted` is a list for `syncpermissions` and a
    count elsewhere: keep, frozen per action;
  - `204` on `POST /auth/password` means "session renewed" or, after the
    H3 fix, "session ended": document (ADR-0030 §2);
  - the download route ignores unknown query parameters while list, export
    and choices refuse them: document;
  - `invalid_query` is also the fallback for an unmapped 4xx: document.
- **Literal sets that should be open:**
  - declared open: `ModelMeta.export_formats`, `FilterMeta.kind`,
    `ActionMeta.placement` and the audit `source`;
  - kept closed: `WriteAction`, `RefusalCode` and `Effect`.
- **`faststudio.exceptions`:** becomes a listed public module.
- **`contrib` schema details:**
  - `faststudio_audit_event.source` is `String(8)`, which bounds the open
    `source` set;
  - constraint names come from the host's naming convention and are not
    covered;
  - `faststudio_permission.codename` is `String(100)`, and `register()`
    already enforces it (test: `tests/unit/test_permission_options.py`);
  - the audit attribute `key` maps to the column `record_key`.

## Result

The audit finds no rename and nothing to make private. 1.0 is a promise
about stability, not about perfect naming (plan §5).

- **fix (11 items):**
  - four exceptions that hosts raise from hooks gain `FastStudioError` as a
    base;
  - `WriteRefused` refuses a code outside `RefusalCode`;
  - `Theme` declares the keyword-only fields it already has;
  - the endpoint table states the logout rule correctly;
  - a failure after a committed password change, or after a sign-in's
    credentials are verified, no longer answers `503` (ADR-0030 §2);
  - an `ActionRefused` whose message is not a string is logged.
- **document (36 items):**
  - `faststudio.exceptions` becomes a listed public module;
  - three response enums and the audit `source` are declared open sets;
  - the docs gain: undocumented issue types, routes missing from the
    endpoint table, the `faststudio:theme` storage key, identity
    derivation, the CLI audit `changes` keys, where `WriteRefused` is
    honoured, best-effort session and storage cleanup, and `503` without
    `Retry-After`.
- **keep (1164 items):** everything else, including the 17 re-export
  paths and the new `ModelAdmin.help_texts` option (new in 0.8, ADR-0030).
  M69 added 10 items, each with a row of its own: the two paths of
  `FastStudioDeprecationWarning`, the root logger name, the two
  `register()` length caps, and five hook scenarios (H7).
  M70 added 3 hook scenarios, each with a row of its own: the second
  failure point of a password change's new session (H3), and an
  off-contract `WriteRefused` code at each of its two mapping sites (H5).
  M76 (1.1, ADR-0031 §1-2) added 10 items, each with a row of its own:
  `Admin(login_notice)`, `protected_usernames` on both backends,
  `FlagAccountGuard(protected)` and its `protected_accounts`, the optional
  `AccountGuard.protected_accounts`, the error code `protected_account`
  (as an `error:` and a `contract:` item), `Row.account_protected` and
  `SpaConfig.login_notice`.
  M77 (1.1, ADR-0031 §3) added 2 items, each with a row of its own:
  `Admin(write_rate_limiter)` and `Admin(export_rate_limiter)`.
  M78 (1.1, ADR-0031 §4) added 5 items, each with a row of its own:
  `LocalStorage(quota_bytes)`, `StorageFull`, the error code
  `storage_full` (as an `error:` and a `contract:` item) and the hook
  scenario of a `StorageFull` raised by a host storage.
  M79 (1.1, ADR-0032) added 2 items, each with a row of its own: the
  length caps of number and datetime filter bounds. Its other additions
  are not items of their own: the `FilterMeta.kind` values `relation`,
  `date_range`, `datetime_range` and `number_range` (an inline enum,
  declared open; see `contract:FilterMeta.kind`), and the query parameters
  `filter[<field>][gte]`, `filter[<field>][lte]` and the choices endpoint's
  `value` (pinned in `tests/stability/tables/http_routes.json`).
  M80 (1.1, ADR-0033) added 1 item, with a row of its own:
  `ModelAdmin.choice_labels`. Its labels use the existing
  `label_max_length` cap; `ChoiceMeta.label` is unchanged in shape and
  now follows the request locale.

`tests/stability/test_audit.py` checks:
- that every pinned item has exactly one deciding row, and no tie;
- that no row is stale or decides nothing;
- that items added after the frozen list have rows of their own;
- that every verdict other than `keep` has a migration line;
- that the totals line below matches the computed counts.

<!-- audit:begin -->

Totals: keep 1184, document 36, fix 11, rename 0, make private 0.

## Python names (py)

| Item | Verdict | Notes |
|---|---|---|
| `py:faststudio.__version__` | keep | |
| `py:faststudio.ALL` | keep | Re-export of `faststudio.auth.capabilities.ALL`. |
| `py:faststudio.Admin` | keep | Re-export of `faststudio.admin.Admin`. |
| `py:faststudio.AuthBackend` | keep | The covered path; the defining module `faststudio.auth.backend` is not public. |
| `py:faststudio.AuthenticatedUser` | keep | The covered path; the defining module is not public. |
| `py:faststudio.BackendCapabilities` | keep | Re-export of `faststudio.auth.capabilities.BackendCapabilities`. |
| `py:faststudio.ConfigurationError` | keep | Re-export; also covered at `faststudio.exceptions` from 0.8. |
| `py:faststudio.FastStudioDeprecationWarning` | keep | New in 0.8 (M69): re-export of `faststudio.exceptions.FastStudioDeprecationWarning` (ADR-0029 §2). |
| `py:faststudio.FastStudioError` | keep | Re-export; also covered at `faststudio.exceptions` from 0.8. |
| `py:faststudio.FlagAccountGuard` | keep | Re-export of `faststudio.auth.guard.FlagAccountGuard`. |
| `py:faststudio.InMemoryRateLimiter` | keep | The covered path; `faststudio.security.rate_limit` is not public. |
| `py:faststudio.ModelAdmin` | keep | Re-export of `faststudio.model_admin.ModelAdmin`. |
| `py:faststudio.ModelUserBackend` | keep | The covered path; `faststudio.auth.model_backend` is not public. |
| `py:faststudio.RateLimitDecision` | keep | The covered path; `faststudio.security.rate_limit` is not public. |
| `py:faststudio.RateLimiter` | keep | The covered path; `faststudio.security.rate_limit` is not public. |
| `py:faststudio.RateLimiterUnavailable` | keep | The covered path. The class gains `FastStudioError` as a base (see its defining row). |
| `py:faststudio.cli.CliIO` | keep | The covered path; `faststudio.cli._io` is private. |
| `py:faststudio.has_perm` | keep | Re-export of `faststudio.auth.permissions.has_perm`; both paths are covered. |
| `py:faststudio.hash_password` | keep | Re-export of `faststudio.auth.passwords.hash_password`; both paths are covered. |
| `py:faststudio.actions.*` | keep | |
| `py:faststudio.actions.ActionRefused` | fix | Bases are inconsistent: `StorageUnavailable` subclasses `FastStudioError`, the other hook exceptions do not. Adding a base is additive (`except Exception` still catches it). Migration: `ActionRefused` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your action code should not catch it. |
| `py:faststudio.admin.Admin(login_notice)` | keep | New in 1.1 (M76, ADR-0031 §1): plain text above the sign-in form, off by default. |
| `py:faststudio.admin.Admin(write_rate_limiter)` | keep | New in 1.1 (M77, ADR-0031 §3): a per-client limit on the write routes (`429` with `Retry-After`, `503` when the limiter is down), off by default. |
| `py:faststudio.admin.Admin(export_rate_limiter)` | keep | New in 1.1 (M77, ADR-0031 §3): a per-client limit on the export route, off by default. |
| `py:faststudio.admin.Admin*` | keep | `async_sessionmaker[Any]` and SQLAlchemy engine types are the accepted SQLAlchemy surface (ADR-0028). |
| `py:faststudio.audit.*` | keep | `AuditEvent.changes` uses a private default factory: the empty-mapping default is covered, the factory is not. |
| `py:faststudio.audit.visible_events(*_column)` | document | Annotated `Any`. Narrowing the annotation would break type-checked host code for no runtime gain, so the accepted values are documented instead. Migration: none; the docs now state that `model_column` and `key_column` are the audit model's mapped `model` and `key` attributes (or string column expressions). |
| `py:faststudio.auth.backend.*` | keep | Defined in a module that is not public; the covered paths are the re-exports `faststudio.AuthBackend` and `faststudio.AuthenticatedUser`. |
| `py:faststudio.auth.capabilities.*` | keep | `type[Any]` for mapped classes is the accepted SQLAlchemy surface. |
| `py:faststudio.auth.guard.*` | keep | `WriteIntent.obj` is the ORM instance and stays `Any`. |
| `py:faststudio.auth.guard.AccountGuard.protected_accounts` | keep | New in 1.1 (M76, ADR-0031 §2): optional member, probed with `getattr`; must be a coroutine function (startup refuses anything else); absent means no account is protected. |
| `py:faststudio.auth.guard.FlagAccountGuard(protected)` | keep | New in 1.1 (M76, ADR-0031 §2): a synchronous predicate on the account row; `None` (the default) protects nobody. |
| `py:faststudio.auth.guard.FlagAccountGuard.protected_accounts` | keep | New in 1.1 (M76, ADR-0031 §2): FastStudio's implementation of the optional member (one `WHERE pk IN` query per 500 ids). |
| `py:faststudio.auth.guard.WriteRefused` | fix | Same base inconsistency as `ActionRefused`. Migration: `WriteRefused` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your guard should not catch it. |
| `py:faststudio.auth.guard.WriteRefused(code)` | fix | The code is copied into the response's `code` unchecked, so a host can squat on FastStudio's codes (`forbidden`, `conflict`) with a 409, or send a value outside the closed `ErrorCode` set. Migration: `WriteRefused(code, message)` now raises `ValueError` unless `code` is `"last_admin"` or `"self_lockout"`, the values its signature already allows; an off-contract code from a subclass is answered as a logged `500`. |
| `py:faststudio.auth.guard.WriteRefused(message)` | document | Honoured (409, the host's code and text) only from host code that runs inside a write: the account guard and its post-write check, actions, `AccountManager.set_password` and `rotate_session_token`. Raised anywhere else, an audit sink included, it is an unexpected error (`500 internal_error`): a sink never vetoes a write. Migration: none; auth.md now lists where `WriteRefused` is honoured. |
| `py:faststudio.auth.model_backend.ModelUserBackend(protected_usernames)` | keep | New in 1.1 (M76, ADR-0031 §2): a collection of names (a bare `str` is refused), compared through NFKC and case folding; empty by default. |
| `py:faststudio.auth.model_backend.*` | keep | Covered path is `faststudio.ModelUserBackend` (module not public). |
| `py:faststudio.auth.passwords.*` | keep | |
| `py:faststudio.auth.permissions.*` | keep | |
| `py:faststudio.auth.session.*` | keep | |
| `py:faststudio.auth.validators.*` | keep | Also re-exported from `faststudio.contrib.auth`; both paths are covered. |
| `py:faststudio.cli._io.CliIO*` | keep | Covered path is `faststudio.cli.CliIO`. Its fields are covered, its methods and the private default callables are not (ADR-0011, 0.2 review). |
| `py:faststudio.cli.main*` | keep | |
| `py:faststudio.contrib.audit.*` | keep | Mixin attributes are for type hints; the table schema is covered through the `contrib:` rows. |
| `py:faststudio.contrib.auth.backend.DatabaseAuthBackend(protected_usernames)` | keep | New in 1.1 (M76, ADR-0031 §2): as on `ModelUserBackend`, compared through `normalize_username`; empty by default. |
| `py:faststudio.contrib.auth.*` | keep | Admin factories also in `contrib.auth.admins`; both paths are covered. |
| `py:faststudio.contrib.redis.*` | keep | Covered path is `faststudio.contrib.redis`. `redis: Any` stays: the extra is optional and the type is documented as a `redis.asyncio.Redis`. |
| `py:faststudio.contrib.sessions.*` | keep | |
| `py:faststudio.dashboard.*` | keep | The private Literal aliases and `_WhereValue` in field annotations are not covered; their values are. |
| `py:faststudio.exceptions.*` | document | CLAUDE.md points users here but the "Public API" table does not list the module and it has no `__all__`. Migration: none; `faststudio.exceptions` is now a documented public module exporting `FastStudioError` and `ConfigurationError` (and `FastStudioDeprecationWarning` from 0.8). |
| `py:faststudio.exceptions.FastStudioDeprecationWarning` | keep | New in 0.8 (M69, ADR-0029 §2, ADR-0030 §3): the deprecation warning; subclasses `DeprecationWarning`, not `FastStudioError`. |
| `py:faststudio.fields.*` | keep | `TIME`'s converter functions are private; its behaviour is covered. |
| `py:faststudio.i18n.*` | keep | |
| `py:faststudio.model_admin.ModelAdmin*` | keep | Option names follow the `*_fields`, `has_*_permission` and `can_*` patterns; `exclude` keeps its Django name. |
| `py:faststudio.model_admin.ModelAdmin.choice_labels` | keep | New in 1.1 (M80, ADR-0033): labels for enum choices, a str or a text per locale; keys are members or wire values, checked at `register()`. Labels only: wire values do not change. |
| `py:faststudio.model_admin.ModelAdmin.help_texts` | keep | New in 0.8 (maintainer decision 2026-12-24, ADR-0030 §5): opt-in per-field form help text, beats the column comment; at most 500 characters, checked at `register()`. |
| `py:faststudio.security.rate_limit.*` | keep | Covered paths are the top-level re-exports (module not public). |
| `py:faststudio.security.rate_limit.RateLimiterUnavailable` | fix | Same base inconsistency. Migration: `RateLimiterUnavailable` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your limiter should not catch it. |
| `py:faststudio.sessions.*` | keep | |
| `py:faststudio.sessions.SessionStore.clear_expired` | document | Optional member documented only in configuration.md and ADR-0017, not in the Protocol docstring. Migration: none; the `SessionStore` docstring and auth.md now list `async clear_expired() -> int` as an optional member. |
| `py:faststudio.sessions.StoreUnavailable` | fix | Same base inconsistency. Migration: `StoreUnavailable` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your store should not catch it. |
| `py:faststudio.storage.*` | keep | |
| `py:faststudio.storage.LocalStorage(quota_bytes)` | keep | New in 1.1 (M78, ADR-0031 §4): keyword-only; `None` (the default) means no quota, otherwise a positive `int` (a `bool` is refused); needs `fcntl` (`ConfigurationError` on Windows). |
| `py:faststudio.storage.StorageFull` | keep | New in 1.1 (M78, ADR-0031 §4): subclasses `StorageUnavailable`, so an existing `except StorageUnavailable` still catches it; the upload route answers `507 storage_full`. |
| `py:faststudio.storage.Storage.keys` | document | Optional members are detected differently: `prune` and `clear_expired` must be coroutine functions, `keys` only callable (it is an async generator). Migration: none; the docs now state how each optional member is detected. |
| `py:faststudio.theme.*` | keep | |
| `py:faststudio.theme.Theme` | fix | `@dataclass(init=False)` with a keyword-only `__init__`: `dataclasses.fields()` reports the fields as positional, which ADR-0029 §1.1 treats differently. Migration: `Theme` now declares `kw_only=True`, so `Theme.__match_args__` is empty and a positional pattern such as `case Theme(primary)` raises `TypeError` (ADR-0030 erratum); use keyword patterns such as `case Theme(primary=p)`. Construction is unchanged. |

## Literal types (literal)

| Item | Verdict | Notes |
|---|---|---|
| `literal:faststudio.*` | keep | Values are covered. Alias names outside `__all__` (`Placement`, `Effect`, `AdaptedType`, `Operation`) are private; exporting them later is additive. |
| `literal:faststudio.audit.Source` | document | Passed to host `AuditSink`s; new sources are plausible. Declared open. Migration: none; `AuditEvent.source` is now documented as an open set; sinks must accept values they do not know (at most 8 characters, the column width). |
| `literal:faststudio.audit.AuditEvent.source` | document | See `literal:faststudio.audit.Source`. Migration: none; `AuditEvent.source` is now documented as an open set. |
| `literal:faststudio.dashboard._*` | keep | Private aliases in public field annotations; the values are covered through `Chart` and `Metric`. |
| `literal:faststudio.storage._UploadKind` | keep | Private alias; values covered through `Upload.kind`. |

## Routes, serving and mounts (route, serving, mount)

| Item | Verdict | Notes |
|---|---|---|
| `route:*` | keep | |
| `route:POST /api/v1/auth/logout` | fix | The endpoint table says a session is required; with a `session_store`, logout without a session cookie answers `204` (ADR-0017 §10, intended). Migration: none; api-contract.md now says logout needs a session only without a session store. |
| `route:POST /api/v1/auth/sign-out-everywhere` | document | Documented in prose, missing from the endpoint table. Migration: none; the endpoint table now lists `POST /auth/sign-out-everywhere`. |
| `route:POST /api/v1/models/{identity}/actions/{name}` | document | Documented in prose, missing from the endpoint table. Migration: none; the endpoint table now lists `POST /models/{identity}/actions/{name}`. |
| `route:GET /api/v1/models/{identity}/items/{pk}/files/{field}` | document | Unlike list, export and choices (400 on unknown parameters), the download ignores unknown query parameters, and a bad `inline` is `422` (type `inline`), frozen in 0.5. Migration: none; api-contract.md now states both rules for the download route. |
| `serving:*` | keep | SPA serving is covered as routing and status; caching headers of top-level SPA files (`/favicon.svg`) are not covered. |
| `mount:/assets` | keep | |

## Errors and issue types (error, issue)

| Item | Verdict | Notes |
|---|---|---|
| `error:*` | keep | |
| `error:storage_full` | keep | New in 1.1 (M78, ADR-0031 §4): `507` on the upload route only, when a storage raises `StorageFull` (`LocalStorage(quota_bytes=)` or a host storage's own quota). |
| `error:protected_account` | keep | New in 1.1 (M76, ADR-0031 §2): `409`, raised by FastStudio only (not a `RefusalCode`), and only when protected accounts are configured. |
| `error:invalid_query` | document | Also the fallback for any 4xx that has no code of its own. Migration: none; api-contract.md now says an unmapped 4xx answers `invalid_query` with its own status. |
| `error:service_unavailable` | document | No `503` carries `Retry-After`: the outage length is unknown. Adding the header later is additive. Migration: none; api-contract.md now says `503 service_unavailable` has no `Retry-After` and clients back off on their own. |
| `issue:*` | keep | |
| `issue:invalid` | document | Sent for a wrong `current_password`; undocumented. Migration: none; api-contract.md now lists issue type `invalid` on `POST /auth/password`. |
| `issue:too_long` | document | Documented for many-to-many fields, not for an action selection over `max_action_keys`. Migration: none; api-contract.md now lists `too_long` for action requests. |
| `issue:value_error` | document | Documented for many-to-many fields, not for a repeated or malformed action key. Migration: none; api-contract.md now lists `value_error` for action requests. |

## Hook exceptions (hook)

| Item | Verdict | Notes |
|---|---|---|
| `hook:*` | keep | Mapped as ADR-0029 §1.1 covers: `409 action_refused`, `last_admin` or `self_lockout` with the host's text; `503 service_unavailable` for an unreachable store, limiter or storage, before anything is committed. On logout the `503` also clears the session cookie (ADR-0017 §10). |
| `hook:ActionRefused from an action, message not a str` | fix | Falls back to the generic text without a trace. Migration: none; an `ActionRefused` whose message is not a `str` now logs a warning; the client still gets the generic text. |
| `hook:RateLimiterUnavailable from RateLimiter.reset, *` | fix | On a password change the reset runs after the commit; on a sign-in, after the credentials are verified. Either way the answer is `503`: the user cannot tell whether the password changed, and a correct sign-in fails. A missed reset only leaves a counter that expires. Migration: a rate limiter that fails to reset after a successful sign-in or password change is now logged (without keys or username), and the request succeeds instead of answering `503`. |
| `hook:StoreUnavailable from SessionStore.create, change password` | fix | The new password is committed and the old session already ended, but the answer is `503`. Migration: when the session store fails while issuing the new session after a committed password change, the answer is now `204` with the session and CSRF cookies replaced by ended ones, so the admin signs in again with the new password; it was `503`. |
| `hook:StoreUnavailable from SessionStore.revoke_account, *` | document | Swallowed by design (`revoke_after_commit`): the committed change already rotated the account's `auth_version`, so the other sessions are refused at their next request. This holds only if a backend's `auth_version` changes with the password and with `rotate_session_token`. Migration: none; auth.md now states that a custom `AuthBackend` must change `auth_version` on a password change and on session-token rotation, and that a store outage after the change is logged, not reported. |
| `hook:StorageUnavailable from Storage.delete, replacing a file` | document | The record is committed; deleting the replaced file is best-effort and logged (`_lifecycle.release`), and `pruneuploads` removes the orphan. Migration: none; configuration.md now says a storage outage while replacing or clearing a file leaves the old file for `pruneuploads`. |
| `hook:RateLimiterUnavailable from RateLimiter.hit, change password, client budget` | keep | New in M69 (H7): the client's budget across all usernames, counted before the current password is checked; `503` before anything is committed. |
| `hook:RateLimiterUnavailable from RateLimiter.hit, login, account bucket` | keep | New in M69 (H7): the matched account's bucket, counted before the password is checked; `503` before anything is committed. |
| `hook:RateLimiterUnavailable from RateLimiter.hit, login, client budget` | keep | New in M69 (H7): the client's budget across all usernames, counted first; `503` before anything is committed. |
| `hook:StoreUnavailable from SessionStore.touch, safe request` | keep | New in M69 (H7): pinned on a site with `session_idle_timeout`, the only configuration in which the store records activity; `503` before the route runs. |
| `hook:StoreUnavailable from SessionStore.touch, unsafe request` | keep | New in M69 (H7): as the safe request; the write is not committed (`test_http.py`). |
| `hook:StoreUnavailable from SessionStore.revoke, change password` | keep | New in M70 (H3): revoking the presented session inside `start_store_session`, after the new password is committed. As for `SessionStore.create`, the answer is `204` with the session cookie cleared and an anonymous CSRF cookie; the presented session is refused at its next request because its `auth_version` changed. |
| `hook:WriteRefused subclass with an off-contract code, from AccountGuard.before_write` | keep | New in M70 (H5): a subclass that skips `WriteRefused.__init__` to send a code outside `RefusalCode` gets a logged `500 internal_error` from `writing`, never its own text, and the write is rolled back. |
| `hook:WriteRefused subclass with an off-contract code, from an action` | keep | New in M70 (H5): as from the account guard, checked at `_run_host_action`; the action's changes are rolled back. |
| `hook:StorageFull from Storage.save, upload` | keep | New in 1.1 (M78, ADR-0031 §4): a host storage's own quota; `507 storage_full`, mapped before the `StorageUnavailable` `503`; the host's text is not sent and what the save left is deleted. |
| `hook:StorageUnavailable while streaming a download` | document | The status is sent before the first chunk, so a mid-stream outage cannot become a `503`; the response is aborted, as an export is. Migration: none; api-contract.md now says a download that fails after it started is cut off, and clients must treat an incomplete body as a failure. |

## Limits and headers (limit, header)

| Item | Verdict | Notes |
|---|---|---|
| `limit:*` | keep | Covered where api-contract.md documents them; security limits tighten only under ADR-0029 §1.8. |
| `limit:list.filter_datetime_max_length` | keep | New in 1.1 (M79, ADR-0032 §2): a `datetime_range` bound is at most 40 characters (`400 invalid_query` beyond). A length limit: it may only loosen in 1.x. |
| `limit:list.filter_number_max_length` | keep | New in 1.1 (M79, ADR-0032 §2): a `number_range` bound is at most 40 characters, plain notation, no exponent (`400 invalid_query` beyond). A length limit: it may only loosen in 1.x. |
| `limit:model_admin.help_text_max_length` | keep | New in M69 (ADR-0030 §5): 500 characters per `help_texts` text, counted before stripping, refused at `register()`. A length limit: it may only loosen in 1.x. |
| `limit:model_admin.label_max_length` | keep | New in M69 (ADR-0030 §5): 100 characters per label, `name` or `name_plural` text (from 1.1 also each `choice_labels` text, M80), counted before stripping, refused at `register()`. A length limit: it may only loosen in 1.x. |
| `limit:uploads.token_max_length` | keep | Not covered: upload tokens are opaque (ADR-0029 §1.3), so their length cap stays an internal guard. |
| `header:*` | keep | Security headers and the download CSP may tighten under ADR-0029 §1.8. |

## CLI (cli)

| Item | Verdict | Notes |
|---|---|---|
| `cli:*` | keep | |
| `cli:exit *` | keep | Documented in prose (ADR-0012); no public constant is needed. |

## Wire names (wire)

| Item | Verdict | Notes |
|---|---|---|
| `wire:*` | keep | |
| `wire:api_prefix` | keep | Defined twice internally (`config`, `api._paths`); deduplicating is private. |
| `wire:header x-faststudio-filename` | keep | Covered; ADR-0030 adds it to the ADR-0029 §1.3 list, as ADR-0011's 0.5 review already froze it. |
| `wire:logger faststudio` | keep | New in M69 (ADR-0030 §4, finding 32): the root logger name only; child names and record wording are not covered. |
| `wire:storage faststudio:theme` | document | Only CLAUDE.md names it. Migration: none; configuration.md now documents the `faststudio:theme` browser storage key next to `faststudio:locale`. |

## contrib tables (contrib)

| Item | Verdict | Notes |
|---|---|---|
| `contrib:*` | keep | Constraint names come from the host's `MetaData` naming convention and are not covered; explicit index names are. |
| `contrib:contrib.*` | keep | Mapped-class attribute to column mapping; `key` maps to the column `record_key`. |
| `contrib:faststudio_audit_event.source` | keep | `String(8)` bounds the open `source` set: new values stay at most 8 characters. |

## Stored values (stored)

| Item | Verdict | Notes |
|---|---|---|
| `stored:*` | keep | Audit `action` values are already an open set (auth.md); existing values and their `changes` keys are frozen. |
| `stored:identity` | document | Derivation drops a schema qualifier (`billing.invoice` gives `invoice`), single-table subclasses inherit the parent identity, and uppercase, leading `_` or more than 64 characters need an explicit `identity`. Changing it would silently move permission codenames. Migration: none; configuration.md now states the identity rules and recommends an explicit `identity` for schema-qualified tables. |
| `stored:audit.action action:<name>` | document | May record effect `deleted` and `changes` of the delete form; only ADR-0016 says so. Migration: none; auth.md now lists the effects and `changes` shapes of action events. |
| `stored:audit.action cli:*` | document | `changes` keys outside earlier freeze reviews: `syncpermissions` {deleted: codenames}, `checkusers` {repaired: account ids}, `pruneaudit` and `pruneuploads` {older_than, deleted: count}, `clearsessions` {deleted: count}. Migration: none; auth.md now lists every CLI audit event with its `changes` keys and value types. |
| `stored:audit.sources` | document | Declared open, as `AuditEvent.source`. Migration: none; the audit `source` column is now documented as an open set of at most 8 characters. |

## Contract (contract)

| Item | Verdict | Notes |
|---|---|---|
| `contract:*` | keep | |
| `contract:ErrorCode=protected_account` | keep | New in 1.1 (M76, ADR-0031 §2): additive code; clients handle an unknown code by its status (`409`). |
| `contract:ErrorCode=storage_full` | keep | New in 1.1 (M78, ADR-0031 §4): additive code; clients handle an unknown code by its status (`507`). |
| `contract:Row.account_protected` | keep | New in 1.1 (M76, ADR-0031 §2): additive response field, `false` by default. |
| `contract:ActionMeta.placement` | document | Closed enum in a response; a new placement would need `/api/v2`. Declared open. Migration: none; api-contract.md now says clients skip an action whose `placement` they do not know. |
| `contract:ActionRequest.pks` | keep | No `maxItems`: the cap is per `Admin` and published as `MetaResponse.max_action_keys`. |
| `contract:FieldMeta.help_text` | keep | Meaning unchanged; from 0.8 its source is `ModelAdmin.help_texts`, then the column comment (ADR-0030 §5). Many-to-many fields can now carry it too. |
| `contract:FilterMeta.kind` | document | Closed enum (`boolean`, `choice`); range and date filters are likely. Declared open. Migration: none; api-contract.md now says clients skip a list filter whose `kind` they do not know. 1.1 (M79, ADR-0032) adds `relation`, `date_range`, `datetime_range` and `number_range`; the contract baseline check treats the set as open. |
| `contract:ModelMeta.export_formats` | document | Closed enum (`csv`, `xlsx`); ADR-0011 already calls more formats additive. Declared open. Migration: none; api-contract.md now says clients ignore an export format they do not know. |
| `contract:SpaConfig*` | keep | Not covered: the SPA config block ships with the SPA (ADR-0029 §1.2). |
| `contract:SpaConfig.login_notice` | keep | New in 1.1 (M76, ADR-0031 §1); not covered, like the rest of `SpaConfig`. Absent without a notice. |

<!-- audit:end -->
