# Architecture

> Status: v1.1.0 released: the public API is frozen and follows the
> stability promise (see [stability](stability.md)).
> v0.1 milestones are listed below; later ones are in
> the release plans ([v0.2](plans/v0.2.md), [v0.3](plans/v0.3.md),
> [v0.4](plans/v0.4.md), [v0.5](plans/v0.5.md), [v0.6](plans/v0.6.md),
> [v0.7](plans/v0.7.md), [v1.0](plans/v1.0.md), [v1.1](plans/v1.1.md)).
> Guides: [languages](i18n.md), [theming](theming.md),
> [synchronous engines](sync-engines.md), [SQLModel](sqlmodel.md).

## Overview

```
Browser ──► {base_url}/            SPA shell (index.html + config JSON)  ┐
        ──► {base_url}/assets/*    hashed static assets (immutable)      │ isolated FastAPI
        ──► {base_url}/branding/*  theme files (public, immutable)       │ sub-application
        ──► {base_url}/api/v1/*    JSON API (auth, meta, CRUD, files)    │ (ADR-0006)
                                                                         ┘
            Host FastAPI app  ── unchanged; FastStudio only adds one mount
```

FastStudio is two halves joined by a versioned JSON contract:

1. **Python package** (`src/faststudio`): introspects SQLAlchemy mappers,
   validates `ModelAdmin` declarations at startup, serves the API and the SPA.
2. **React SPA** (`frontend/`, built into `src/faststudio/static`): a generic
   UI that renders any model from metadata (ADR-0003). It has no per-model code.

## Request lifecycle

1. `Admin(app, ...)` validates configuration (secret strength, base_url) and
   mounts a sub-application at `base_url`.
2. `admin.register(SomeAdmin)` validates every option against the mapper,
   introspects fields (`introspection/`) and generates Pydantic input models
   (`schemas/_dynamic.py`). Misconfiguration raises `ConfigurationError` at
   import time, never at request time.
3. Requests pass the security-headers middleware, which also picks the
   request's locale from `Accept-Language` (ADR-0025), then the CSRF check (unsafe
   methods), then the session dependency (all routes except login). Model
   routes then resolve the admin's permissions once (`api/_authz.py`, one
   query with a permission backend, none without) and ask the `ModelAdmin`
   hooks before the body is read; writes to users, groups and permissions
   also pass the escalation rules (`api/_escalation.py`) and the account
   guard (ADR-0009, ADR-0011; [auth.md](auth.md)).
4. List queries are built only in `query/` from allowlisted field names
   mapped to SQLAlchemy column objects. User input never becomes SQL text.
   Every builder that reads rows takes the model's `visible_rows` criterion
   (ADR-0014); the few unscoped internal reads are listed in a structure
   test.
5. The upload and download routes (ADR-0023) run every database check
   first, then close the request's database session before any file byte
   moves; files go through the admin's `Storage`, never a public URL.
   Downloads get a sandboxing CSP from the security-headers middleware.
6. Dashboard widgets (ADR-0024) are declared on `Admin`, checked by the
   `register()` of their model, and computed per request through
   `query/_dashboard.py` within the admin's scope.
7. Host labels given per locale are checked and resolved once per configured
   locale at startup; the request locale only selects among them. Server
   messages come from the catalogs in `_i18n/` (ADR-0025).
8. A `Theme` (ADR-0026) is checked and its files read when it is created;
   `Admin` builds the fixed map of content-hashed branding files and
   `theme.css` once, and the public branding route serves only those.

## Package layout

| Module | Responsibility |
|---|---|
| `admin.py` | `Admin`: configuration, mounting, registration entry point |
| `config.py` | validated `Settings`, `base_url` normalization (private) |
| `exceptions.py` | `FastStudioError` hierarchy (`ConfigurationError`, ...) |
| `model_admin.py` | `ModelAdmin` declarative options |
| `actions.py`, `audit.py`, `sessions.py`, `fields.py` | v0.3 public building blocks: `@action` (ADR-0015), audit events and sinks (ADR-0016), session stores (ADR-0017), field adapters (ADR-0019) |
| `storage.py`, `_files.py` | v0.5: the `Storage` protocol, `LocalStorage`, `Upload`, `StorageUnavailable` (ADR-0023); keys, safe names and the fixed file type table (private) |
| `dashboard.py`, `_dashboard.py` | v0.5: the widgets `Metric`, `RecentRecords`, `Chart` (ADR-0024); their per-model checks and resolution at `register()` (private) |
| `i18n.py`, `_i18n/` | v0.6: `LocalizedText` and `request_locale` (ADR-0025); the private catalogs (`en.py`, `uz.py`, `ru.py`), `Accept-Language` negotiation (`negotiate.py`), CLDR plural rules (`plural.py`), the `Text` str subclass and lookup (`text.py`), `LocalizedText` checks and resolution (`labels.py`) and the Pydantic issue table (`issues.py`) |
| `theme.py`, `_branding.py` | v0.6: `Theme` with its validation and file reading (ADR-0026); the content-hashed file map and `theme.css` built from it (private) |
| `_sync_engine.py` | v0.7: a sync `Engine` or `sessionmaker` behind a private `AsyncEngine` (ADR-0027): connections from the host's pool, driver calls on reused worker threads, a per-pool checkout cap, the give-back rollback and restore, driver objects wrapped and errors sanitized, the host's connection events forwarded. Imported only when an `Admin` gets a sync engine (private) |
| `registry.py` | validates `ModelAdmin` classes into frozen `RegisteredModel`s; identity → model (private) |
| `introspection/` | SQLAlchemy column → `FieldSpec` (`_types.py` type mapping, `_fields.py` flags, `_filters.py` the list filter kind of a field, ADR-0032; see `api-contract.md`) |
| `schemas/` | Pydantic API contract `contract.py` (exported to JSON Schema / TypeScript) and `_meta.py` (registered model → `ModelMeta`) |
| `query/` | strict parameter parsing (`_params.py`, key values in `_keys.py`) and statement building (`_list.py`, widget aggregates and buckets in `_dashboard.py`, the upload reference check in `_files.py`); the only place request input meets SQL |
| `api/` | sub-app factory (`_app.py`), shared deps, routers `auth.py` (login/logout/me), `models.py` (meta, list with related-panel filtering, retrieve, choices, link counts), `write.py` (create, update, delete), `actions.py`, `export.py` (the streamed CSV/Excel download, built by `_export.py`, ADR-0022), `uploads.py` (upload and download, tokens in `_uploads.py`, file deletion after commit in `_lifecycle.py`, ADR-0023), `dashboard.py` (widget data, numbers normalized in `_dashboard.py`, ADR-0024), `_branding.py` (the public `GET /branding/{name}` route, ADR-0026), authorization (`_authz.py`) and escalation rules (`_escalation.py`), serialization, error handling |
| `cli/` | the `faststudio` command (`argparse`): createadmin, changepassword, syncpermissions, checkusers, pruneaudit, clearsessions, pruneuploads |
| `contrib/auth/` | optional: `AuthModels`, `DatabaseAuthBackend`, default admins. Core never imports it, and it uses only the public API (a test checks both) |
| `contrib/audit/`, `contrib/sessions/`, `contrib/redis/` | optional: the audit table and read-only admin, the database session store, and Redis rate limiting and sessions (the `redis` extra, imported lazily); the same import rules |
| `auth/` | `AuthBackend` protocol, `ModelUserBackend`, passwords, session, CSRF; backend capabilities (`capabilities.py`), the account guard (`guard.py`, ADR-0009/0011) and `has_perm` (`permissions.py`) |
| `security/` | security headers (and the download CSP), same-origin API guard, secret validation, rate limiting |
| `_spa.py` | index.html rendering, runtime config injection (locale, titles, logo URLs), `<html lang>` and the theme links, history fallback |

In the SPA, `frontend/src/i18n/` holds the typed catalogs (`en.ts` is the
source; `uz.ts` and `ru.ts` are checked against it), `t()` and `plural()`,
the active locale and the language switcher; `frontend/src/app/theme/`
holds the light/dark mode and the theme logo.

## Public API

The public names of a public module are exactly its `__all__`; any other
name, and every module not listed here, is private and may change without
notice. `tests/unit/test_package.py` pins each `__all__` (ADR-0011 "Public
API at 0.2.0", "at 0.3.0", "at 0.4.0" and "at 0.5.0"; the v0.6 modules,
`faststudio.i18n` and `faststudio.theme`, are pinned there too and frozen
at 0.6.0). The whole list is frozen at 1.0.0 (ADR-0030 "Public API at
1.0").

| Module | Public names |
|---|---|
| `faststudio` | the top-level exports (`Admin`, `ModelAdmin`, `AuthBackend`, `ModelUserBackend`, `RateLimiter`, `has_perm`, ...) |
| `faststudio.admin`, `faststudio.model_admin` | `Admin`, `ModelAdmin` |
| `faststudio.exceptions` | `FastStudioError`, `ConfigurationError`, `FastStudioDeprecationWarning` (ADR-0030 §3, ADR-0029 §2; listed from 0.8) |
| `faststudio.auth.capabilities` | `BackendCapabilities` and the capability protocols and types |
| `faststudio.auth.guard` | `AccountGuard`, `FlagAccountGuard`, `WriteIntent`, `WriteRefused`, ... |
| `faststudio.auth.validators`, `.passwords`, `.permissions`, `.session` | password validators and helpers, `has_perm`, `current_admin`, `new_session_token` |
| `faststudio.cli` | `main`, `CliIO` (a seam for tests; its methods are private) |
| `faststudio.contrib.auth` (and its `models`, `backend`, `admins`) | `AuthModels`, `DatabaseAuthBackend`, the admin factories, `normalize_username`, the re-exported validators; in `models` also `MAX_USERNAME_LENGTH` and the mixins (for type hints only) |
| `faststudio.actions` | `action`, `ActionRefused` (ADR-0015) |
| `faststudio.audit` | `AuditEvent`, `AuditSink`, `visible_events` (ADR-0016) |
| `faststudio.sessions` | `SessionStore`, `StoredSession`, `StoreUnavailable`, `InMemorySessionStore` (ADR-0017) |
| `faststudio.fields` | `FieldAdapter`, `TIME` (ADR-0019) |
| `faststudio.storage` | `Storage`, `LocalStorage`, `Upload`, `StorageUnavailable` (ADR-0023; frozen at 0.5.0); `StorageFull` (from 1.1, ADR-0031 §4) |
| `faststudio.dashboard` | `Metric`, `RecentRecords`, `Chart` (ADR-0024; frozen at 0.5.0) |
| `faststudio.i18n` | `LocalizedText`, `request_locale` (ADR-0025; frozen at 0.6.0; not re-exported from `faststudio`) |
| `faststudio.theme` | `Theme` (ADR-0026; frozen at 0.6.0; not re-exported from `faststudio`) |
| `faststudio.contrib.audit`, `.contrib.sessions` (and their modules), `.contrib.redis` (the package only) | `AuditModels`, `DatabaseAuditSink`, `audit_admin`, `AuditEventMixin` (type hints); `SessionModels`, `DatabaseSessionStore`, `SessionMixin` (type hints); `RedisRateLimiter`, `RedisSessionStore` |

The HTTP API is public as documented in `api-contract.md`; the Python module
`faststudio.schemas.contract` that defines it is not. `faststudio.api` is
private as a whole. `RateLimiter` keys are opaque strings whose format may
change.

## Extension points

Public (frozen at 1.0.0 under ADR-0029; the 0.2.0 through 0.6.0 surface,
plus `FastStudioDeprecationWarning` and the `faststudio.exceptions` listing
from 0.8.0; 1.0 adds and removes nothing):

- `AuthBackend`: who signs in (`ModelUserBackend`, `contrib.auth`, or yours).
- `BackendCapabilities` returned from `faststudio_capabilities`: permissions
  and their schema, the account guard, account management (the CLI),
  session revocation, username audit (ADR-0011, [auth.md](auth.md)).
- `ModelAdmin` permission hooks (`has_view_permission` and friends) and
  `extra_permissions`; `has_perm` in your own code.
- `PasswordValidator`, `RateLimiter`, `AccountGuard`.
- v0.3: `ModelAdmin.visible_rows` (ADR-0014), `@action` (ADR-0015),
  `AuditSink` (ADR-0016), `SessionStore` (ADR-0017), shared `RateLimiter`s
  and `RateLimiterUnavailable` (ADR-0018), and `FieldAdapter` with
  `ModelAdmin.widgets` (ADR-0019).
- v0.4 adds options, not public names: composite-key models (ADR-0020),
  `ModelAdmin.related` (ADR-0021), and `ModelAdmin.can_export` /
  `export_fields` with `Admin(max_export_rows=...)` and the
  `faststudio[excel]` extra (ADR-0022).
- v0.5: `Storage` with `Admin(storage=...)` and `ModelAdmin.uploads`
  (ADR-0023): hosts plug in their own file backend (object stores, virus
  scanning by wrapping `save`). Like `AuditSink` and `SessionStore`, the
  protocol grows only through optional members (today `keys()`, used by
  `pruneuploads`). Dashboard widgets (ADR-0024) are declarations, not
  hooks: FastStudio computes their data; hosts supply no query or function.
- v0.6 adds options and two small modules, not hooks: `LocalizedText`
  wherever host text is declared and `request_locale` for text made at
  request time (ADR-0025), and `Admin(theme=Theme(...))` (ADR-0026). Hosts
  supply no catalogs, CSS or JavaScript: the theme sets only fixed design
  tokens.
- v0.7 adds no public name: `Admin(engine=, session_maker=)` also take
  sync SQLAlchemy objects (ADR-0027), and the host's own pool and
  connection events are its hooks. SQLAlchemy stays the only ORM
  (ADR-0028); new public API avoids SQLAlchemy types where an ORM-neutral
  one would do.

Not public:

- The built-in type mapping (`introspection/_types.py`): hosts extend it per
  admin with field adapters, never through a global registry, and the SPA
  loads no host JavaScript.
- Row-level visibility is a criterion hook, `ModelAdmin.visible_rows`
  (ADR-0014), not a query hook: hosts never replace FastStudio's statements.
- The metadata payload carries `schema_version` so the SPA and backend can
  evolve independently; additive changes keep version `"1"`.

## Milestones

| # | Milestone | Status |
|---|---|---|
| M0 | Scaffold, tooling, CI | done |
| M1 | Config, exceptions, `Admin` init, secret validation | done |
| M2 | `ModelAdmin` + registry validation | done |
| M3 | Introspection | done |
| M4 | Contract schemas + TypeScript codegen | done |
| M5 | Sub-app mount, SPA serving, security headers | done |
| M6 | Auth, CSRF, rate limiting, `ModelUserBackend` | done |
| M7 | Meta + read API | done |
| M8 | Write API | done |
| M9 | Frontend foundation (layout, login, dashboard) | done |
| M10 | List view | done |
| M11 | Forms, delete, toasts | done |
| M12 | Example app, Playwright E2E, wheel smoke | done |
| M13 | Docs, security sign-off, v0.1.0 release | done |

Each milestone: tests first → implementation → ruff/mypy/pytest → security
and code review → docs/CHANGELOG → commit.
