# ADR-0027: Synchronous SQLAlchemy engines

- Status: Accepted (2026-12-19, maintainer approval of PR #94, after the
  M58 architect review, docs/plans/v0.7.md §8). The maintainer chose this
  approach on 2026-12-19, after the feasibility spike in
  docs/plans/v0.7.md §2.
- Date: 2026-12-19
- Amended: 2026-12-20 (M59, maintainer approval of carrying the M58
  security review into M59): cap slots are released only when the worker
  returns the connection; the wait always has a finite bound; worker calls
  run in the request's context; a custom `get_bind` and a host
  `async_sessionmaker` are settled (§2, §3, §5).
- Amended: 2026-12-20 (M59, maintainer decision): `DatabaseSessionStore`
  stays async-only. `contrib` may use only the public API, and the
  wrapper is private, so the store cannot wrap a sync factory without a
  new public name or a boundary exception. A sync-engine app uses the
  in-memory or Redis session store (§1).
- Builds on: ADR-0006 (isolated sub-app), ADR-0012 (CLI), ADR-0017
  (server-side session store). Plan: docs/plans/v0.7.md
- Amends: ADR-0012 §6: the CLI disposes FastStudio's wrapper engine,
  never the host's sync `Engine`. (ADR-0017 §12 is unchanged: the
  database session store still takes an `async_sessionmaker`.)
- **Locked decision kept: "SQLAlchemy 2.0 async".** The core stays async;
  only the accepted input types widen. The project description in
  `CLAUDE.md` and `docs/configuration.md` will say "async or sync engine"
  (the maintainer edits `CLAUDE.md`).

## Context

FastStudio's core is asynchronous end to end:
- It takes `Admin(engine=AsyncEngine)` or
  `Admin(session_maker=async_sessionmaker)`.
- Every database call goes through `AsyncSession`.

Many FastAPI applications, though, use a synchronous `Engine` with a sync
driver: `psycopg2`, psycopg 3, `pymysql` or the standard library's
`sqlite3`. Today they must install a second, async driver and build a
second engine just for the admin.

`AsyncSession` is also part of FastStudio's public contract. Host code
receives one in:
- `ActionFunction` (`actions.py`);
- `AuditSink.record` (`audit.py`);
- the account capability methods (`auth/capabilities.py`);
- `AccountGuard` (`auth/guard.py`).

The core uses most of the `AsyncSession` surface:
- `execute`, `scalars`, `get`, `add`, `delete`, `flush`, `refresh`,
  `commit`, `rollback`, `begin_nested`;
- `run_sync`, `stream_scalars` with `yield_per`, `get_bind()`;
- `sync_session` with session events (`before_flush`, `before_commit`);
- `with_for_update`.

### The spike

The spike compared two designs on 2026-12-19. The prototype lives
outside the repository.

**(a) A facade over a sync `Session`: rejected.** This would be an object
shaped like `AsyncSession` that runs each sync `Session` call in a worker
thread.
- It would re-implement most of `AsyncSession`: `sync_session`,
  `run_sync`, `stream_scalars`, `begin_nested` and the context managers.
- Host hooks would receive something that is not an `AsyncSession`, which
  breaks the public types above.

**(b) A thread-backed DBAPI behind a real `AsyncEngine`.** The host's sync
`Engine` is wrapped so that SQLAlchemy sees an async engine. Each DBAPI
call runs on a worker thread and is awaited through SQLAlchemy's own
greenlet bridge, the mechanism behind `aiosqlite` and `asyncpg`.

- **Test suite.** Every test engine was swapped for a sync `pysqlite`
  engine behind the wrapper, with no test edits. The suite passed: 3882
  passed and 1380 skipped, the same count as the async run, in about the
  same time.
- **Demo against the repository's test models.** These worked:
  - filters and pagination;
  - rollback on `IntegrityError`, and `SAVEPOINT`;
  - `run_sync`, session events, `stream_scalars` and `get_bind()`;
  - the host's pool `connect` events (for example `PRAGMA foreign_keys`);
  - 20 concurrent queries without blocking the event loop;
  - cancellation that rolls back safely;
  - the host's own sync `Session` on the same pool.

## Decision

### 1. Public API (additive)

`Admin` accepts both kinds of engine and session factory:

```python
Admin(
    app,
    engine: AsyncEngine | Engine | None = None,
    session_maker: async_sessionmaker[Any] | sessionmaker[Any] | None = None,
    ...
)
```

- **Exactly one is required.** One of `engine` and `session_maker` must
  still be given. This is checked at runtime. There are no overloads:
  they would reject callers such as `engine=e if cond else None`.
- **`Any` type parameters.** `sessionmaker` is invariant in its session
  type. So `sessionmaker(class_=MySession)` (a SQLModel `Session`, for
  example) is not a `sessionmaker[Session]` under mypy. The same is true
  today of `async_sessionmaker[AsyncSession]`.
- **The session store stays async-only.**
  `contrib.sessions.DatabaseSessionStore` still takes an
  `async_sessionmaker`.
  - `contrib` may import only the public API (a test enforces it), and
    the wrapper is private.
  - Accepting a sync factory would need a new public name or an exception
    to that rule. The maintainer chose neither (2026-12-20).
  - A sync-engine app keeps the default in-memory session store or uses
    `RedisSessionStore`; the docs say so.
  - This can be revisited in a later ADR if users ask for it.
- **No new exported names.** Every hook keeps receiving an `AsyncSession`.
  Host code that wants sync helpers calls `await session.run_sync(fn)`, as
  it does today.
- **No deprecation needed.** Widening the types is additive.

### 2. The wrapper (private: `faststudio/_sync_engine.py`)

**Dialect.**
- At runtime, FastStudio builds a subclass of the host dialect's class
  with `is_async = True` and the host dialect's initialized state.
- This keeps the dialect name, so every per-dialect branch keeps working.
- It also keeps the type processors, the JSON serializers, the server
  version and the isolation level.

**Engine settings copied from the host (M59).**
- The settings are:
  - `hide_parameters`;
  - `echo` and `echo_pool`;
  - `logging_name`;
  - `insertmanyvalues_page_size`;
  - `query_cache_size`;
  - `enable_from_linting`.
- `hide_parameters` matters most. It keeps bound values, such as password
  hashes and tokens, out of exception text and logs.
- A test proves `hide_parameters` carries over.
- Engine `execution_options` and engine events (`before_cursor_execute`,
  `begin` and the like, used by tracing tools) are forwarded in M60. If
  SQLAlchemy 2.0.30 offers no supported way to forward events, M60 stops
  and asks the maintainer.

**Pool.**
- The wrapper's own pool is a `NullPool`.
- Each of its connections is checked out from the host `Engine`'s pool
  with `host.raw_connection()`. So the host's pool size, `connect_args`,
  custom `creator`, pool events, pre-ping and recycle all apply.
- Connections go back to the host pool.

**One wrapper per host engine.**
- Cap state is memoised per host pool, and wrapper engines per host
  `Engine`, both in weak-keyed caches.
- So `Admin(engine=e)` and `Admin(session_maker=sm)` over the same
  engine, in one process, share one wrapper and one concurrency cap.
- The cap state is shared per pool. Copied settings and wrapper engines
  are per host `Engine`, so `engine.execution_options(...)` variants keep
  their own settings.
- Cache values reference the host only weakly, so an entry is freed with
  its engine.

**Threads.**
- Each checkout is pinned to one worker thread for its whole life, so a
  connection is never used from two threads at once. Under `StaticPool`,
  all checkouts share the one connection's thread.
- A cancelled statement's rollback is queued behind the running statement
  on that same thread, never run next to it.
- Workers are daemon threads. They are reused while idle and exit after an
  idle timeout. Reuse lands in M60.
- FastStudio does not use anyio's shared thread limiter, so it never takes
  tokens from password hashing or from the host's sync endpoints.
- **Worker calls run in the request's context.** Every call handed to a
  worker runs under `contextvars.copy_context()` taken from the awaiting
  task, so a host pool `checkout` event sees the request's context
  variables, as `asyncio.to_thread` does.
  - A `connect` event fires once per new DBAPI connection, in whichever
    request opened it, and pooled connections are reused across requests.
    So per-request database state, such as a PostgreSQL row-level-security
    tenant set with `SET app.tenant_id`, belongs in a `checkout` event,
    never in `connect`. The docs and the threat model say so.
  - A test pins this: a `checkout` listener reads a context variable set
    by the request.

**Concurrency cap.** Checkouts per wrapper are capped by the host pool's
class:

| Host pool | Cap |
|---|---|
| `QueuePool` (the default) | `size() + max_overflow` |
| `QueuePool` with `max_overflow=-1`, or `NullPool` | 32 |
| `StaticPool` | 32; every checkout shares the single connection's one worker thread, so calls are queued as with `aiosqlite`. Development and tests only |
| `SingletonThreadPool`, `AssertionPool` | refused (§3) |
| any other pool class | 32, with a startup warning |

- **The wait always has a finite bound.** It is the host pool's `timeout`
  when that is a positive finite number. It is 30 s when the pool has no
  usable timeout: `NullPool`, `StaticPool`, other pool classes, or a
  `QueuePool` with `timeout=None`. The caller then gets
  `sqlalchemy.exc.TimeoutError`, as an exhausted async pool gives today.
- **A slot is released only when the worker is done with it.** That
  means the worker has finished its statement and returned the
  connection to the host pool. Cancelling the awaiting request does not
  free the slot early. So cancelled requests can never leave more running
  threads or checked-out connections than the cap.
- A database session store over an exhausted pool maps that error to
  `StoreUnavailable`, which becomes a 503, as it does for async pools. A
  test pins this over the wrapper.
- A request can hold two checkouts at once:
  - an export holds the request session and the label session;
  - the audit log and the session store each open a second session.
  So a waiting caller always times out rather than waiting forever.
- There is no configurable cap in 0.7. At pool capacity the admin can
  starve the host's own sync endpoints, which is also true of a shared
  async pool today. A lower admin-only cap would need a future ADR.

**Cursors.**
- Rows are buffered after each `execute`.
- Server-side cursors are fetched lazily. They serve exports with
  `yield_per`, on PostgreSQL and MySQL, and on SQLite from M60.
- So the CSV and Excel export keeps its streaming memory bound.

**Session factories.** A sync `sessionmaker` is turned into an
`async_sessionmaker`:
- its `bind` or its `binds` values are wrapped;
- `sync_session_class=maker.class_` keeps a custom `Session` class;
- its other keyword options are kept;
- `expire_on_commit=False` is forced, as it is today for `engine=`.

Effects:
- **The host's own factory is unchanged.** Forcing `expire_on_commit`
  affects only FastStudio's sessions; a test checks that the host maker's
  `kw` is unchanged.
- **Listeners carry over.** `sessionmaker` builds a private subclass as
  `maker.class_`, and listeners registered on the maker attach to that
  class. So listeners on the host's `sessionmaker` and on its `Session`
  class both apply, and a host `before_flush` hook runs on admin writes. A
  test covers this.
- **A host `async_sessionmaker` is used as it is,** as today: it is
  already async, so nothing is wrapped. The docs say so, and a test pins
  it. Its `sync_session_class` cannot reach a sync engine, because its
  binds are async engines.

**Ownership and disposal.**
- The wrapper belongs to FastStudio. The host `Engine` stays the host's.
- Mounted sub-apps get no lifespan events, so there is no shutdown hook.
  Disposing the wrapper engine stops its idle workers.
- The CLI's existing dispose loop disposes the wrapper and never the host
  `Engine`.

**Coverage.** `_sync_engine.py` guards against resource exhaustion, so it
has a 100 % branch coverage target, like `auth/`, `security/` and `query/`.

### 3. Refused configurations (startup `ConfigurationError`)

- **A host pool of class `SingletonThreadPool` or `AssertionPool`.**
  `SingletonThreadPool` (the default for SQLite `:memory:`) binds
  connections to threads, so each worker would see its own empty
  database. The message says to use `poolclass=StaticPool` with
  `connect_args={"check_same_thread": False}`, or a file database.
- **`check_same_thread=True` passed explicitly to SQLite.** Checkouts
  move between worker threads.
- **An `Engine` whose dialect is already async.** For example
  `create_engine("postgresql+asyncpg://")`. The message says to use
  `create_async_engine`. When the engine is an `AsyncEngine`'s
  `.sync_engine`, the message says to pass the `AsyncEngine` itself.
- **A sessionmaker whose `bind`, or any value in its `binds`, is a sync
  `Connection` rather than an `Engine`.**
- **A sessionmaker whose `binds` mix `Engine` and `AsyncEngine`.**
- **A sessionmaker with neither `bind` nor `binds`.** A routing
  `get_bind` override would return the unwrapped host engine. The docs
  point to `binds=`.
- **A sync sessionmaker whose `Session` class overrides `get_bind`.** The
  override could return the unwrapped host engine even when `bind` is set,
  and FastStudio cannot wrap what it returns. The message points to
  `binds=` or `engine=`.

### 4. Version coupling, contained

The wrapper relies on parts of SQLAlchemy that are not public API:
- the dialect `is_async` contract;
- `util.concurrency.await_only`, which SQLAlchemy 2.2 renames to
  `await_`;
- the cursor's `_async_soft_close`, which the async result calls from
  2.0.44 on;
- building an `AsyncEngine` around a hand-made `Engine`.

How the coupling is contained:
- **One module.** All of it lives in `_sync_engine.py`, behind small shims
  chosen by feature detection, never by version string.
- **Shims land with the module (M59).** `_async_soft_close` is provided
  whether or not the running SQLAlchemy calls it.
- **No safe fallback for an old version.** If a supported version below
  2.0.44 has no safe fallback, a sync engine on it raises a
  `ConfigurationError` that names the minimum version. The async floor
  (`>=2.0.30`) does not move.
- **CI from M59.** The sync suite runs in the lowest-dependencies job
  (SQLAlchemy 2.0.30) and on the latest SQLAlchemy.
- **Drivers from M60:**
  - PostgreSQL with `psycopg2` and with psycopg 3 in sync mode;
  - MySQL with `pymysql`;
  - SQLite with `pysqlite`, from M59.
  Any other sync driver logs a one-time startup warning that it is
  untested.
- **The upper bound stays.** `pyproject.toml` keeps `sqlalchemy<3`. A new
  SQLAlchemy minor that breaks the wrapper is fixed in a FastStudio patch
  release. The async path is never affected.

### 5. Security

- **SQL building does not change.** The wrapper sits below SQLAlchemy's
  compiler. So allowlists, bound parameters, `page_size` caps and row
  locks (`with_for_update`) behave as on the async path.
- **Resource use.** The per-pool checkout cap, the finite wait and slot
  release only after the worker returns (§2) bound threads and
  connections, including under cancellation. Tests:
  - cancel more requests than the cap during slow statements, and assert
    that live worker threads and checked-out host connections never
    exceed the cap;
  - the wait timeout for each pool class in the cap table;
  - the session store answers 503 on that timeout;
  - no worker threads are left after the cancellation and timeout tests.
  The threat model gains a row for thread exhaustion through the admin.
- **Request context in pool events.** Worker calls carry the request's
  context, and per-request database state belongs in `checkout` events
  (§2). The threat model gains a row for this, because state set in a
  `connect` event from a context variable would leak across requests.
- **Secrets in errors.** `hide_parameters` carries over (§2).
- **Driver errors.** `api/_db_errors.py` already reads driver-neutral
  codes: `sqlite_errorcode`, `pgcode`/`sqlstate`, and MySQL `args[0]`.
  So the generic error mapping and `is_lost_race` keep working. Tests
  cover each tested driver.

## Consequences

**Good:**
- Sync applications use FastStudio with their existing engine and driver.
- The core and every public hook stay async and unchanged.
- One private module carries the whole feature.
- The existing suite proves it: CI reruns it on sync engines without test
  edits.

**Cost:**
- A private module coupled to SQLAlchemy internals, guarded by the
  lowest/latest CI matrix.
- About four more CI jobs: sync SQLite, PostgreSQL with `psycopg2` and
  psycopg 3, and MySQL.
- `psycopg2-binary`, `psycopg[binary]` and `pymysql` become dev
  dependencies. There is no new runtime dependency.

**Limits, documented:**
- A timeout or cancellation takes effect only when the running statement
  returns, as with `aiosqlite`.
- Under `StaticPool`, statements run one at a time on one thread, and
  checkouts share one transaction state, as with `aiosqlite`.
- Per-request database state belongs in `checkout` events, not `connect`
  events, because pooled connections are reused across requests.
- There is no admin-specific concurrency cap.

## Alternatives considered

- **A facade over sync `Session`:** rejected; see Context (a).
- **Asking for the async driver.** FastStudio would build an `AsyncEngine`
  from the sync engine's URL with the matching async driver. Rejected:
  hosts must still install and configure a second driver, and pool
  settings and events would not carry over.
- **Two code paths, one sync and one async, in the core.** Rejected: it
  doubles the core and every test for no user-visible gain.
