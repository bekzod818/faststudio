# ADR-0028: Tortoise ORM and Beanie evaluation

- Status: Proposed (M62; the maintainer accepts or rejects it in the PR)
- Date: 2026-12-23
- Builds on: ADR-0003 (schema-driven UI), ADR-0004 (auth), ADR-0014
  (row-level visibility), ADR-0016 (audit log), ADR-0019 (field adapters),
  ADR-0027 (synchronous engines). Plan: docs/plans/v0.7.md
- **Locked decision kept: "SQLAlchemy 2.0 async".** This ADR only
  recommends. Option A below would change that decision and therefore
  needs the maintainer's explicit approval and its own ADR.

## Context

ROADMAP v0.7 asks whether FastStudio should support Tortoise ORM and
Beanie. The two libraries differ in kind:

- **Tortoise ORM** 1.2.0 (2026-12-19, Python >= 3.10): an async,
  Django-style relational ORM with its own query builder. It does not use
  SQLAlchemy.
- **Beanie** 2.2.0 (2026-08-07, Python >= 3.10, < 3.14): a MongoDB ODM on
  Pydantic models. Beanie 2.x moved from Motor to PyMongo's own async API
  (pymongo 4.20.3, 2026-12-10); Motor 3.7.1 (2025-05) is no longer updated.
  MongoDB has no SQL, no relational joins, no foreign keys, and uses
  documents with `ObjectId` keys.

Some other admin projects support several backends. That prior art shows
the idea is possible; it says nothing about the cost in this codebase, and
FastStudio copies nothing from them (CLAUDE.md).

### What is SQLAlchemy-native today (measured 2026-12-23, `main` at `377777e`)

`src/faststudio` has 113 Python files and 22 499 lines. **49 files
(14 160 lines, 63 %) import SQLAlchemy**, with 143 import statements. Line
counts are whole files, so they are an upper bound for code that must
change; but files without an import also depend on SQLAlchemy semantics
through the session (`api/passwords.py`, `api/sessions.py`,
`auth/passwords.py` call `flush`, `run_sync` or `begin_nested`).

| Group | Files | Lines | What depends on SQLAlchemy |
|---|---|---|---|
| Model layer: `introspection/`, `query/`, `schemas/_dynamic.py`, `registry.py`, `model_admin.py`, `fields.py` | 15 | 3 978 | column types to `FieldType`, writability (autoincrement, identity, computed, `onupdate`, dialect type probes), relationship and association-table detection, mapper validation at `register()`, every list, choices, label, dashboard and action statement |
| `api/`: write path, relations and links, actions, export, dashboard, escalation, scope, audit wiring, startup and permission sync, `_db_errors` | 18 | 4 795 | flush/refresh/commit/rollback ordering, `with_for_update`, session events (`before_flush`), `stream_scalars` + `yield_per`, per-dialect `INSERT ... ON CONFLICT` in permission sync, DBAPI error codes through `StatementError.orig` |
| Auth, audit, actions, `contrib/`, CLI: `auth/model_backend.py`, `auth/guard.py`, `auth/capabilities.py`, `audit.py`, `actions.py`, `contrib/auth`, `contrib/audit`, `contrib/sessions`, `cli/` | 14 | 3 071 | mapper checks, locking reads for the last-admin rule, `visible_events` criterion, declarative table mixins, `async_sessionmaker` |
| Engine plumbing: `admin.py`, `_sync_engine.py` | 2 | 2 316 | `AsyncEngine`/`Engine`/session factories; ADR-0027's wrapper is SQLAlchemy internals by design |

Row locks: 8 `with_for_update` sites in 6 files (`api/write.py`,
`api/_escalation.py` (2), `api/_permission_sync.py`, `auth/guard.py` (2),
`query/_actions.py`, `query/_many.py`).

Tests: 194 files, 45 334 lines, about 1 840 test functions (3 882 runs
with parametrization), all against SQLAlchemy models, plus PostgreSQL,
MySQL and sync-driver CI jobs. A second backend reruns all of it.

### Public API that exposes SQLAlchemy types

Of the 17 names in `faststudio/__init__.py`, five carry SQLAlchemy types
in their signatures or contracts:

- `Admin(engine: AsyncEngine | Engine, session_maker:
  async_sessionmaker | sessionmaker)` (`admin.py:120-121`).
- `ModelAdmin`: `model` must be a mapped class, and
  `visible_rows(request) -> ColumnElement[bool] | None`
  (`model_admin.py:115`). Option names are field-name strings, but
  `many_to_many` and `related` are defined in terms of `relationship()`,
  association tables and foreign keys.
- `ModelUserBackend` and `FlagAccountGuard` require a `Mapper`
  (`auth/model_backend.py:130`, `auth/guard.py:152`); the guard's methods
  take `AsyncSession`.
- `BackendCapabilities`: ten capability methods take `AsyncSession`
  (`auth/capabilities.py:94-227`).

Public modules outside the top level do the same: `ActionFunction` takes
`AsyncSession` (`actions.py:39`); `AuditSink.record` takes `AsyncSession`
and `visible_events` returns a `ColumnElement` (`audit.py:109,185`);
`FieldAdapter.match`/`accepts` are `TypeEngine`-based (`fields.py:86,95`);
`contrib.auth`, `contrib.audit` and `contrib.sessions` ship SQLAlchemy
declarative mixins, and `DatabaseSessionStore` takes an
`async_sessionmaker`.

ORM-neutral today: `AuthBackend`, `AuthenticatedUser`, the rate limiters,
`has_perm`, `hash_password`, the exceptions, `SessionStore`, `Storage`,
`Upload`, the dashboard widgets (field names only), `Theme`, i18n, and the
whole HTTP API and metadata contract (ADR-0003). The SPA would need no
change for a relational backend.

### Security guarantees that rest on SQLAlchemy

- **T4 (injection):** bound parameters everywhere; `query/` is the only
  place request input meets SQL; allowlisted field names resolve to column
  objects; `ILIKE` with escaped wildcards; `page_size`, offset and
  ordering caps enforced in the statement builders.
- **T5 (mass assignment):** writability derived fail-closed from column
  metadata, including the M61 dialect type probe; `load_only` keeps
  excluded columns out of reads; M2M written directly to plain association
  tables.
- **T9 / ADR-0014:** `visible_rows` is a `ColumnElement`, checked with
  `get_final_froms()`; the post-write re-check (§5, B1) runs `exists()`
  after the flush and before commit, in the same transaction.
- **T10 / ADR-0016 §4:** data events are recorded in the request's
  transaction and fail closed by rolling it back; `before_flush` and
  `before_commit` session events stop a sink from committing.
- **ADR-0009 / T5:** the last-admin rule locks active admin rows
  `FOR UPDATE` and re-reads them after the flush; the loser of the race
  gets `409`, proven at three isolation levels on PostgreSQL and MySQL.
- **Error mapping:** `409`/`422`/`500` from SQLSTATE, `pgcode`, SQLite and
  MySQL error codes (`api/_db_errors.py`).
- **T11 / T14:** streamed exports through `yield_per`; the sync-engine
  bounds of ADR-0027.

## Options

### (A) Native support in core through a backend abstraction

A private (later public) `DataBackend` layer would own introspection,
statement building, transactions, locks and error mapping; SQLAlchemy
becomes one implementation, Tortoise and Beanie two more.

- **Cost:** most of the 14 160 lines move behind the abstraction or are
  written two more times; the 45 000 lines of tests run per backend; a
  CI matrix per backend and database. Realistically several releases of
  work, comparable to v0.1-v0.4 together.
- **Risk:** every hook typed with `AsyncSession`, `ColumnElement` or
  `TypeEngine` needs a backend-neutral form, which is a breaking change or
  a parallel API. The common denominator of SQL and MongoDB would drop
  features (row locks, M2M tables, composite keys, `exists()` re-checks)
  or force per-backend branches everywhere. ADR-0027 already rejected
  "two code paths in the core" for sync versus async for this reason.
- **Security:** each guarantee above must be re-proven per backend.
  MongoDB adds a different injection class (query operators such as `$ne`
  or `$where` from input), regex search instead of `ILIKE` (escaping and
  ReDoS), no `SELECT ... FOR UPDATE`, and multi-document transactions only
  on replica sets or sharded clusters (assumption to verify against
  current MongoDB docs). The fail-closed audit and the last-admin rule
  would not hold on a standalone MongoDB server.
- **Public API:** breaks or duplicates five top-level names and four
  public modules; changes the locked "SQLAlchemy 2.0 async" decision;
  `sqlalchemy` stays a runtime dependency or becomes an extra (breaking).

### (B) A separate package on a stable extension point

`faststudio-tortoise` (or `-beanie`) would plug a backend into an
unchanged core.

- **Extension point needed:** a public backend protocol covering model
  validation, field introspection to `FieldMeta`, list/count/choices/label
  queries with a scope criterion, single-record load, create/update/delete
  inside a transaction with a post-write scope check and an audit hook,
  M2M links, locking reads for the account guard, streaming for export,
  dashboard aggregates, and error classification. **None of this exists
  as public API today:** `RegisteredModel`, `FieldSpec`, `query/` and
  `api/` are private. It would also need backend-neutral types (or
  per-backend `ModelAdmin`, `visible_rows`, `ActionFunction`, `AuditSink`
  and capability signatures).
- **Cost:** designing and freezing that protocol is most of (A)'s
  refactor, minus the second implementation; the package then carries its
  own tests, but the core must keep a conformance suite for it.
- **Risk:** freezing today's internals as a public protocol removes the
  freedom that lets the core evolve (ADR-0027 and M61 both changed
  internals freely). A wrong protocol frozen at v1.0 cannot be fixed
  without a major release.
- **Security:** the core's guarantees become the package's obligations,
  checked only as far as a conformance suite can check them; T4, T5, T9
  and T10 would gain "depends on the backend" rows.
- **Public API:** large and new; it needs its own ADR and architect
  sign-off. It can be added after v1.0 as new names (a new module and a
  parallel `ModelAdmin` base in the package) without breaking the
  SQLAlchemy-typed names, so it does not have to land before the freeze.

### (C) No support; document SQLAlchemy and SQLModel

- **Cost:** a short "Other ORMs" docs section.
- **Risk:** Tortoise and Beanie users are not served. A Tortoise app on
  PostgreSQL or MySQL can still map the same tables with SQLAlchemy (or
  SQLModel, M61) for the admin only, using reflection or declarative
  models; the docs can show this.
- **Security:** unchanged.
- **Public API:** unchanged.

### (D) Tortoise only, later

Tortoise is relational, so tables, foreign keys, M2M tables, transactions
and (assumption to verify) `select_for_update` exist. The SPA and the HTTP
contract would carry over unchanged. But every cost in (B) still applies,
because the core is SQLAlchemy-native, not just SQL-native. Tortoise
`Q` objects would replace `ColumnElement` in `visible_rows`, and its field
classes would replace `TypeEngine` in `FieldAdapter`.

## Decision (Proposed)

1. **(C) for v0.x and v1.0.** FastStudio supports SQLAlchemy 2.0 (async
   engines, sync engines per ADR-0027, and SQLModel per M61) only. The docs
   point other users to a SQLAlchemy mapping of the same database.
2. **Beanie and MongoDB: never in core.** A document store breaks the
   relational model that the metadata contract, the write path and the
   security guarantees are built on (foreign keys, M2M tables, row locks,
   transactions). A MongoDB admin would be a different product.
3. **Tortoise: not before v1.0, and then only as a separate package
   (B/D).** It is reconsidered after v1.0 only if all of these hold:
   - sustained user demand (issues or discussions, not a single request);
   - a spike that implements list, retrieve, create, update and delete
     with `visible_rows`, the post-write check, the fail-closed audit and
     the last-admin lock on Tortoise, outside the repository;
   - a separate ADR for a public backend protocol, reviewed as public API.
4. **No extension point before v1.0.** None is designed or reserved now.
   Because (B) can arrive after v1.0 as new names, it does not need an ADR
   before the freeze; freezing an unproven protocol would cost more than
   adding one later.

## Consequences

**Good:**
- The core, the public API and the threat model stay as they are.
- `query/` remains the single place request input meets SQL, so T4 keeps
  one proof instead of one per backend.
- No new dependency, CI matrix or locked-decision change.

**Cost:**
- Tortoise and Beanie users cannot use FastStudio directly; Beanie users
  cannot use it at all.
- The SQLAlchemy-typed hooks are frozen at v1.0. A future backend protocol
  must live beside them, not replace them.

**Guideline until v1.0:** new public API should not add SQLAlchemy types
where an ORM-neutral type works (field names, plain values, `Request`), so
a later protocol has fewer names to mirror. This is a review rule, not a
refactor of existing names.

## Follow-ups

- **M64 (docs):** an "Other ORMs" section in `docs/configuration.md`, next
  to the link to `docs/sqlmodel.md`: SQLAlchemy and SQLModel only; how to
  map an existing Tortoise database with SQLAlchemy for the admin;
  Beanie/MongoDB unsupported.
- **ROADMAP:** v0.7 marks this evaluation done; a "Post-1.0 (not planned)"
  section lists Tortoise as a possible separate package under the
  conditions in Decision 3, and Beanie as out of scope.
- **v1.0 freeze review:** apply the guideline above.

## Alternatives considered

- **(A) Native multi-backend core:** rejected; cost, risk and security
  impact above, and it changes a locked decision.
- **(B) Extension point before v1.0:** rejected; it would freeze today's
  private internals as public API without a second implementation to test
  it against.
- **(D) Tortoise now:** rejected; it carries all of (B)'s cost for one
  backend with no measured demand.
