# Public API audit for 1.0

This is the M68 audit of the v1.0 plan (docs/plans/v1.0.md §2.1). Every
item that the M67 stability pins record, and every shape, property and enum
value of the frozen contract baseline, gets one verdict here. ADR-0030
("Public API at 1.0") turns the verdicts into decisions. ADR-0029 says what
the stability promise covers.

## How to read it

- **Items.** An item is a stable id built by `tests/stability/_audit.py`
  from the committed tables in `tests/stability/tables/` and from
  `tests/stability/contract/baseline.schema.json`, for example
  `py:faststudio.admin.Admin(engine)`, `route:GET /api/v1/meta` or
  `contract:FieldMeta.help_text`. The `hook` family holds the scenarios of
  `http_hook_exceptions.json`: how an exception raised by host code maps to
  an HTTP answer.
- **Rows.** A row names one item or a pattern in which `*` matches any
  text. The most specific matching row decides: the one with the most
  literal characters, then the fewest `*`. Broad `keep` patterns come
  first in each section; the rows after them override single items.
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
- **Checks applied** (plan §2.1): naming patterns (`has_*`, `*_fields`,
  `*_permission`, `Admin` arguments against `ModelAdmin` options), one
  concept with two names, private or SQLAlchemy-internal types in public
  signatures (ADR-0028), `Any` in public signatures, mutable defaults and
  boolean traps, exceptions without a documented trigger, contract keys
  whose meaning differs between routes, Literal and enum sets that should
  be declared open, the status of `faststudio.exceptions`, and `contrib`
  schema details that would hurt once frozen.

## Result

The audit finds no rename and nothing to make private. 1.0 is a promise
about stability, not about perfect naming (plan §5). The candidates that
were considered and rejected are listed in ADR-0030, "Alternatives".

- **fix (11 items):**
  - four exceptions that hosts raise from hooks gain `FastStudioError` as a
    base;
  - `WriteRefused` refuses a code outside `RefusalCode`;
  - `Theme` declares the keyword-only fields it already has;
  - the endpoint table states the logout rule correctly;
  - a failure after a committed password change or sign-in no longer
    answers `503` (ADR-0030 §2);
  - an `ActionRefused` whose message is not a string is logged.
- **document (36 items):**
  - `faststudio.exceptions` becomes a listed public module;
  - three response enums and the audit `source` are declared open sets;
  - the docs gain: undocumented issue types, routes missing from the
    endpoint table, the `faststudio:theme` storage key, identity
    derivation, the CLI audit `changes` keys, where `WriteRefused` is
    honoured, best-effort session and storage cleanup, and `503` without
    `Retry-After`.
- **keep:** everything else, plus the new `ModelAdmin.help_texts` option
  (new in 0.8, ADR-0030).

`tests/stability/test_audit.py` checks that every pinned item has exactly
one deciding row, that no row is stale, and that every verdict other than
`keep` has a migration line.

<!-- audit:begin -->

## Python names (py)

| Item | Verdict | Notes |
|---|---|---|
| `py:faststudio.__version__` | keep | |
| `py:faststudio.actions.*` | keep | |
| `py:faststudio.actions.ActionRefused` | fix | Bases are inconsistent: `StorageUnavailable` subclasses `FastStudioError`, the other hook exceptions do not. Adding a base is additive (`except Exception` still catches it). Migration: `ActionRefused` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your action code should not catch it. |
| `py:faststudio.admin.Admin*` | keep | `async_sessionmaker[Any]` and SQLAlchemy engine types are the accepted SQLAlchemy surface (ADR-0028). |
| `py:faststudio.audit.*` | keep | `AuditEvent.changes` uses a private default factory: the empty-mapping default is covered, the factory is not. |
| `py:faststudio.audit.visible_events(*_column)` | document | Annotated `Any`. Narrowing the annotation would break type-checked host code for no runtime gain, so the accepted values are documented instead. Migration: none; the docs now state that `model_column` and `key_column` are the audit model's mapped `model` and `key` attributes (or string column expressions). |
| `py:faststudio.auth.backend.*` | keep | Defined in a module that is not public; the covered path is the re-export `faststudio.AuthBackend` / `faststudio.AuthenticatedUser` (ADR-0030). |
| `py:faststudio.auth.capabilities.*` | keep | `type[Any]` for mapped classes is the accepted SQLAlchemy surface. |
| `py:faststudio.auth.guard.*` | keep | `WriteIntent.obj` is the ORM instance and stays `Any`. |
| `py:faststudio.auth.guard.WriteRefused` | fix | Same base inconsistency as `ActionRefused`. Migration: `WriteRefused` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your guard should not catch it. |
| `py:faststudio.auth.guard.WriteRefused(code)` | fix | The code is copied into the response's `code` without a check, so a host can send a value outside the contract's closed `ErrorCode` set. Migration: `WriteRefused(code, message)` now raises `ValueError` unless `code` is `"last_admin"` or `"self_lockout"`, the values its signature already allows. |
| `py:faststudio.auth.guard.WriteRefused(message)` | document | Honoured (409, the host's code and text) only from the hooks that run inside a write: the account guard and its post-write check, actions, `AccountManager.set_password`, `rotate_session_token` and the audit sink. Raised anywhere else it is an unexpected error (`500 internal_error`). Migration: none; auth.md now lists where `WriteRefused` is honoured. |
| `py:faststudio.auth.model_backend.*` | keep | Covered path is `faststudio.ModelUserBackend` (module not public). |
| `py:faststudio.auth.passwords.*` | keep | `hash_password` also at `faststudio.hash_password`; both paths are covered. |
| `py:faststudio.auth.permissions.*` | keep | `has_perm` also at `faststudio.has_perm`; both paths are covered. |
| `py:faststudio.auth.session.*` | keep | |
| `py:faststudio.auth.validators.*` | keep | Also re-exported from `faststudio.contrib.auth`; both paths are covered. |
| `py:faststudio.cli._io.CliIO*` | keep | Covered path is `faststudio.cli.CliIO`. Its fields are covered, its methods and the private default callables are not (ADR-0011, 0.2 review). |
| `py:faststudio.cli.main*` | keep | |
| `py:faststudio.contrib.audit.*` | keep | Mixin attributes are for type hints; the table schema is covered through the `contrib:` rows. |
| `py:faststudio.contrib.auth.*` | keep | Admin factories also in `contrib.auth.admins`; both paths are covered. |
| `py:faststudio.contrib.redis.*` | keep | Covered path is `faststudio.contrib.redis`. `redis: Any` stays: the extra is optional and the type is documented as a `redis.asyncio.Redis`. |
| `py:faststudio.contrib.sessions.*` | keep | |
| `py:faststudio.dashboard.*` | keep | The private Literal aliases and `_WhereValue` in field annotations are not covered; their values are. |
| `py:faststudio.exceptions.*` | document | CLAUDE.md points users here but the "Public API" table does not list the module and it has no `__all__`. Migration: none; `faststudio.exceptions` is now a documented public module exporting `FastStudioError` and `ConfigurationError` (and `FastStudioDeprecationWarning` from 0.8). |
| `py:faststudio.fields.*` | keep | `TIME`'s converter functions are private; its behaviour is covered. |
| `py:faststudio.i18n.*` | keep | |
| `py:faststudio.model_admin.ModelAdmin*` | keep | Option names follow the `*_fields`, `has_*_permission` and `can_*` patterns; `exclude` keeps its Django name. |
| `py:faststudio.model_admin.ModelAdmin.help_texts` | keep | New in 0.8 (maintainer decision 2026-12-24, ADR-0030 §5): opt-in per-field form help text, beats the column comment; at most 500 characters, checked at `register()`. |
| `py:faststudio.security.rate_limit.*` | keep | Covered paths are the top-level re-exports (module not public). |
| `py:faststudio.security.rate_limit.RateLimiterUnavailable` | fix | Same base inconsistency. Migration: `RateLimiterUnavailable` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your limiter should not catch it. |
| `py:faststudio.sessions.*` | keep | |
| `py:faststudio.sessions.SessionStore.clear_expired` | document | Optional member documented only in configuration.md and ADR-0017, not in the Protocol docstring. Migration: none; the `SessionStore` docstring and auth.md now list `async clear_expired() -> int` as an optional member. |
| `py:faststudio.sessions.StoreUnavailable` | fix | Same base inconsistency. Migration: `StoreUnavailable` now also subclasses `FastStudioError`; nothing to change unless a broad `except FastStudioError` in your store should not catch it. |
| `py:faststudio.storage.*` | keep | |
| `py:faststudio.storage.Storage.keys` | document | Optional members are detected differently: `prune` and `clear_expired` must be coroutine functions, `keys` only callable (it is an async generator). Migration: none; the docs now state how each optional member is detected. |
| `py:faststudio.theme.*` | keep | |
| `py:faststudio.theme.Theme` | fix | `@dataclass(init=False)` with a keyword-only `__init__`: `dataclasses.fields()` reports the fields as positional, which ADR-0029 §1.1 treats differently. Migration: none; `Theme` was and stays keyword-only, and now declares it (`kw_only=True`). |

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
| `hook:RateLimiterUnavailable from RateLimiter.reset, *` | fix | The reset runs after the password is committed or the credentials are verified, yet the answer is `503`: the user cannot tell whether the password changed, and a correct sign-in fails. A missed reset only leaves a counter that expires. Migration: a rate limiter that fails to reset after a successful sign-in or password change is now logged, and the request succeeds instead of answering `503`. |
| `hook:StoreUnavailable from SessionStore.create, change password` | fix | The new password is committed and the old session already ended, but the answer is `503`. Migration: when the session store fails after a committed password change, the answer is now `204` with the session cookie cleared, so the admin signs in again with the new password; it was `503`. |
| `hook:StoreUnavailable from SessionStore.revoke_account, *` | document | Swallowed by design (`revoke_after_commit`): the committed change already rotated the account's `auth_version`, so the other sessions are refused at their next request. This holds only if a backend's `auth_version` changes with the password and with `rotate_session_token`. Migration: none; auth.md now states that a custom `AuthBackend` must change `auth_version` on a password change and on session-token rotation, and that a store outage after the change is logged, not reported. |
| `hook:StorageUnavailable from Storage.delete, replacing a file` | document | The record is committed; deleting the replaced file is best-effort and logged (`_lifecycle.release`), and `pruneuploads` removes the orphan. Migration: none; configuration.md now says a storage outage while replacing or clearing a file leaves the old file for `pruneuploads`. |
| `hook:StorageUnavailable while streaming a download` | document | The status is sent before the first chunk, so a mid-stream outage cannot become a `503`; the response is aborted, as an export is. Migration: none; api-contract.md now says a download that fails after it started is cut off, and clients must treat an incomplete body as a failure. |

## Limits and headers (limit, header)

| Item | Verdict | Notes |
|---|---|---|
| `limit:*` | keep | Covered where api-contract.md documents them; security limits tighten only under ADR-0029 §1.8. |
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
| `contract:ActionMeta.placement` | document | Closed enum in a response; a new placement would need `/api/v2`. Declared open. Migration: none; api-contract.md now says clients skip an action whose `placement` they do not know. |
| `contract:ActionRequest.pks` | keep | No `maxItems`: the cap is per `Admin` and published as `MetaResponse.max_action_keys`. |
| `contract:FieldMeta.help_text` | keep | Meaning unchanged; from 0.8 its source is `ModelAdmin.help_texts`, then the column comment (ADR-0030 §5). Many-to-many fields can now carry it too. |
| `contract:FilterMeta.kind` | document | Closed enum (`boolean`, `choice`); range and date filters are likely. Declared open. Migration: none; api-contract.md now says clients skip a list filter whose `kind` they do not know. |
| `contract:ModelMeta.export_formats` | document | Closed enum (`csv`, `xlsx`); ADR-0011 already calls more formats additive. Declared open. Migration: none; api-contract.md now says clients ignore an export format they do not know. |
| `contract:SpaConfig*` | keep | Not covered: the SPA config block ships with the SPA (ADR-0029 §1.2). |

<!-- audit:end -->
