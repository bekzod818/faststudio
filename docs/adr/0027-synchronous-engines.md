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
- Amended: 2026-12-20 (M59 reviews: security, architect, code): engine
  `execution_options` carry over in M59 (pulled forward from M60; engine
  connection events stay in M60); an invalidated connection is invalidated
  in the host pool; driver objects never leave the worker; the cap survives
  `host.dispose()`; posted calls never stop a worker; a hand-off to a closed
  event loop is reclaimed; a dropped connection goes back in its checkout's
  context; the deviations and every SQLAlchemy internal relied on are
  recorded (§2, §3, §4, §5). Second review round: every give-back path
  restores the connection settings the wrapper changed (isolation level
  and other connection characteristics), and the psycopg 3
  `connection.info` gap is recorded (§2, §4). Third round: a give-back
  always rolls back, whatever the host's `pool_reset_on_return`; driver
  attributes written through the wrapper are put back; a worker no longer
  keeps its last call alive (§2, Limits).
- Amended: 2026-12-22 (M60): the server drivers run the whole suite in CI;
  psycopg's `connection.info` gets a read-only proxy; SQLite streams
  through a lazily fetched cursor; workers are reused and exit when idle;
  the give-back rollback is measured (§2, §4, Limits). Engine connection
  events are forwarded: no public SQLAlchemy API does it on 2.0.30, so the
  question went to the maintainer, as §2 required, and the maintainer chose
  (2026-12-22) to build the wrapper engine on SQLAlchemy's internal
  `OptionEngine` (§2, §4). M60 reviews (security, architect, code):
  driver errors are sanitized on the worker and handed back without
  traceback, so no driver object reaches the caller or a `handle_error`
  listener (§2); a forked child resets the cap states and workers it
  inherited (§2, Limits); per-request state in pool events belongs in
  context variables, not thread-locals (§2, Limits).
- Amended: 2026-12-23 (0.7.1, maintainer's choice to follow up after
  0.7.0): disposing the host engine, or any `execution_options()` variant
  of it, stops the idle workers too, through an `engine_disposed` listener
  on the root engine; in a forked child it does nothing until the fork
  reset has run (security review). A variant first wrapped after a
  dispose shares the root's cap state, and a variant without
  `OptionEngine._proxied` is refused. No public API change (§2, §4).
- Amended: 2026-12-26 (1.1, M76, maintainer approval; the SQLAlchemy floor
  stays 2.0.30): four SQLAlchemy event internals, used outside
  `_sync_engine.py` by the protected-accounts statement watch (ADR-0031
  §2). Recorded in §4. No decision changes.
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
  - `query_cache_size` (since M60 the host's compiled cache itself is
    shared; cache keys include the dialect, so entries never mix);
  - `enable_from_linting`.
- `hide_parameters` matters most. It keeps bound values, such as password
  hashes and tokens, out of exception text and logs.
- A test proves `hide_parameters` carries over.
- **Engine `execution_options` (M59; mechanism since M60).** The wrapper
  engine is an `OptionEngine` over the host (below, and §4), so it
  inherits the host's `_execution_options`: `schema_translate_map`,
  `isolation_level` and the like apply to admin queries. Connection
  characteristics (`isolation_level`, `postgresql_readonly`, ...) are
  applied by the `engine_connect` listener SQLAlchemy registers on the
  host, which the wrapper shares. `host.get_execution_options()` (public
  API) is read only at checkout, to record which characteristics the
  give-back must restore. An `engine.execution_options(...)` variant
  passed as `engine=` gets its own wrapper and keeps its own options. An
  isolation level set this way is reset before the connection goes back
  to the host pool, as SQLAlchemy does for its own connections; a test
  pins both. Options set on the host after the wrapper is built reach it
  as they reach any `execution_options()` variant: characteristics do
  (through the shared listener); other options, such as a
  `schema_translate_map` set later, do not.
- **Dialect events already fire.** The wrapper's dialect shares the host
  dialect's state (`__dict__`), including its event dispatcher, so host
  `DialectEvents` (`do_execute`, `do_connect`, ...) fire for admin queries.
- **Engine connection events fire (M60).** `ConnectionEvents` registered
  on the host `Engine` (`before_cursor_execute`, `after_cursor_execute`,
  `begin`, `commit`, `rollback` and the like, used by tracing tools) fire
  for admin queries. The wrapper engine is built the way
  `host.execution_options()` builds a variant: it is a subclass of
  SQLAlchemy's `OptionEngine` over the host, with its own pool and
  dialect. So it shares the host's listeners, including those added after
  it is built (`event.remove` on the host stops them), and `retval=True`
  listeners rewrite statements and parameters. `Engine` class-level
  listeners fire once, as for any variant; an `engine.execution_options()`
  variant passed as `engine=` brings its own listeners and its parent's.
  No public API offers this on 2.0.30; the maintainer chose this internal
  (2026-12-22, §4). Listeners run where SQLAlchemy runs them, in the
  request's greenlet on the event loop with the request's context (as on
  the async path), and receive the wrapped connection and cursor, never
  driver objects (nor errors holding them, below). A listener's exception
  propagates to the caller unchanged, as on an async engine; the
  connection is still given back. Disposing the wrapper does not fire the
  host's `engine_disposed`. If `OptionEngine` is missing, or no longer
  shares the host's listeners, wrapping a sync engine raises
  `ConfigurationError`: events are never dropped silently. Pool events
  always apply: they belong to the host pool.

**Pool.**
- The wrapper's own pool is a `NullPool`.
- Each of its connections is checked out from the host `Engine`'s pool
  with `host.raw_connection()`. So the host's pool size, `connect_args`,
  custom `creator`, pool events, pre-ping and recycle all apply.
- Connections go back to the host pool. **A give-back always rolls back
  first, on the worker, whatever the host's `pool_reset_on_return`** (M59
  reviews, third round). SQLAlchemy skips its own rollback when it
  terminates a connection (cancellation, garbage collection), and a host
  pool with `pool_reset_on_return=None` would not roll back either; a
  cancelled admin write, flushed but not committed (the ADR-0014 §5
  post-write visibility check and the ADR-0016 §4 audit both flush, then roll
  back on failure), would then be committed by the host's next `commit()`
  on that connection, and its locks held meanwhile. If the rollback, or
  any restore below, fails in any way (even a `BaseException`), the
  connection is invalidated in the host pool instead of returned.
- **Driver attribute writes are undone (third round).** SQLAlchemy's
  dialects set `isolation_level`, `autocommit`, `readonly` and the like as
  attributes of the driver connection, so such writes cannot be refused.
  Every attribute written through the wrapped connection records its
  value before the first write, and the give-back puts it back (after the
  rollback, before the characteristic resets below).
- **A worker keeps no call alive (third round).** A worker drops each call
  once it has run. Otherwise the last call, waiting for the next, kept its
  objects alive: a dropped connection's last cursor call pinned the
  connection, so its finalizer never gave it back.
- **Terminate is a give-back, not a close (M59 reviews).** SQLAlchemy
  terminates a connection on cancellation, invalidation and garbage
  collection. The wrapper then returns the host connection to the host
  pool, which resets it; it does not close the DBAPI connection itself.
- **Every give-back restores the host's connection settings (M59 reviews,
  second round).** `execution_options` such as `isolation_level` (and
  PostgreSQL's `postgresql_readonly`/`postgresql_deferrable`) change the
  driver connection itself. SQLAlchemy undoes them on a normal check-in,
  but not when it terminates a connection, so a cancelled request would
  return, say, an AUTOCOMMIT connection to the host pool, where the host's
  `rollback()` would no longer undo anything. The wrapper records every
  such setting: the engine's at checkout, a connection's own through its
  dialect's `set_connection_execution_options`, before it is applied. On
  every give-back path (close, cancellation, garbage collection) the
  worker rolls back, puts back written driver attributes, then resets each
  recorded setting with the host dialect on the driver connection, to the
  host's default. If that fails, the connection is invalidated in the host
  pool instead of returned.
- **Invalidation reaches the host pool (M59 reviews).** The wrapper pool's
  `invalidate` event is recorded on the connection. A connection
  invalidated by a disconnect or an explicit `invalidate()` is then
  invalidated in the host pool too (`proxied.invalidate(e)`), so the host
  never reuses it. One invalidated by an exit exception (cancellation) is
  only returned, and the host pool's reset rolls it back.
- **Driver objects stay on the worker (M59 reviews).** The wrapped DBAPI
  connection and cursor forward driver attributes and methods to the
  worker, but only data (numbers, strings, bytes, dates and containers of
  them) comes back. `execute`/`executemany` on the connection (the
  `sqlite3` shortcuts) return wrapped cursors. Methods known to return
  driver objects (`executescript`, `iterdump`, `backup`, `blobopen`,
  `lobject`, `xid`, `pipeline`, `copy`, `stream`, `notifies`,
  `transaction`) are refused before they run; any other method or
  attribute giving a driver object is refused when it returns. A driver
  object used from the event loop, or after its connection went back to
  the host pool, would act on a connection serving another checkout.
  psycopg 3's `connection.info` is a driver object too, read by
  SQLAlchemy's psycopg dialect in `get_isolation_level` and two-phase.
  Since M60 the wrapped connection's `info` is a read-only proxy exposing
  only `transaction_status`, the one attribute that dialect reads (in
  2.0.30 and 2.1, checked by reading their source; CI runs the server
  drivers on the latest SQLAlchemy only), read on the worker and checked
  to be data; other names and writes are refused, and the general check
  is not loosened. A wrapped cursor's `connection` is the wrapped
  connection (M60): `psycopg2`'s dialect reads its notices from it.
- **Errors carry no driver objects (M60 reviews).** An exception raised on
  the worker is sanitized there before it is handed back:
  - its traceback is cut (the worker's frames hold the driver cursor and
    connection in their locals); it is first logged at debug level as
    frames only, without the message or values;
  - an exception holding a driver object in its fields (`args`, instance
    attributes, slots and C members, such as `psycopg2.Error.cursor` or
    psycopg 3's result and connection) is replaced by a copy without it,
    made through the driver's pickling support: the class, message,
    SQLSTATE/`pgcode`/`pgerror`/errno stay, so SQLAlchemy's exception
    mapping and `api/_db_errors.py` work unchanged (`psycopg2` keeps
    `pgcode` and `pgerror` but not `diag`, which reads from the dropped C
    result). One that cannot be copied clean becomes an error of the
    nearest class in its MRO that can be built from the message, the
    driver's DBAPI class first; its cause and context chain are treated
    the same way. If sanitizing itself fails, the caller gets a
    `RuntimeError` naming the error type, never the original.
  - The data-only check runs on the worker too: a refused value never
    leaves it, a driver method is called there by name (no bound method
    reaches the event loop), and results cross to the greenlet boxed, so
    SQLAlchemy's `greenlet_spawn` frame does not hold a raw cursor.
  The proxies still hold their driver objects in private slots
  (`_Cursor._cursor`, `_Connection._dbapi`), touched only on the worker;
  reaching them through private attributes is out of scope, as for any
  private API.

**One wrapper per host engine.**
- Cap state is memoised per host pool, and wrapper engines per host
  `Engine`, both in weak-keyed caches. `host.dispose()` replaces the host
  pool; the new pool inherits the engine's cap state, so connections still
  out from the old pool keep counting (M59 reviews).
- So `Admin(engine=e)` and `Admin(session_maker=sm)` over the same
  engine, in one process, share one wrapper and one concurrency cap.
- The cap state is shared per pool. Copied settings and wrapper engines
  are per host `Engine`, so `engine.execution_options(...)` variants keep
  their own settings.
- Cache values are weak references to the wrapper, and keys are weak, so
  the caches keep nothing alive; but a live wrapper keeps its host engine
  alive (M59 reviews).

**Threads.**
- Each checkout is pinned to one worker thread for its whole life, so a
  connection is never used from two threads at once. Under `StaticPool`,
  all checkouts share the one connection's thread.
- A cancelled statement's rollback is queued behind the running statement
  on that same thread, never run next to it.
- Workers are daemon threads. **They are reused while idle and exit after
  an idle timeout (M60).** A worker frees its checkout's slot as the last
  step of the give-back, then waits idle, holding no slot, for the next
  checkout of that host pool, which takes the most recently used idle
  worker. After 30 s unused (`WORKER_IDLE_TIMEOUT`) it exits; disposing a
  wrapper over the pool, or the host engine or any `execution_options()`
  variant of it (an `engine_disposed` listener on the root engine, which
  variants' events include; it holds no wrapper, and in a forked child does
  nothing before the fork reset; 0.7.1), stops the idle ones at once.
  Variants share their root's pool, so they share its cap state too, also
  when a variant is first wrapped after a dispose (0.7.1). A worker still
  serving a checkout finishes it and exits after the idle timeout. A new
  thread starts only when no worker is idle, so live threads (busy, idle
  or exiting) never outnumber the cap. A reused worker is reused only if its thread is
  alive.
- **Fork (M60 reviews).** A forked child (gunicorn `--preload`, Celery
  prefork, `multiprocessing` with fork) has none of its parent's threads.
  `os.register_at_fork(after_in_child=...)` resets every cap state in the
  child: new locks, no idle, exiting or shared worker, no waiters, and
  `in_use = 0`. Checkouts in flight at the fork can never be given back in
  the child, so their slots are freed; their parent workers are marked
  stopped, so their wrapped connections refuse every call instead of
  waiting forever. Their driver connections belong to the parent: as
  SQLAlchemy documents for any engine, the child calls
  `host.dispose(close=False)` before using the engine, so the host pool
  never hands them out. Tests fork for real (POSIX), with an idle worker,
  a `StaticPool` and a checkout in flight at a cap of 1, and simulate dead
  idle and shared workers.
- **Thread-locals carry over between checkouts (M60 reviews).** A reused
  worker runs many requests' calls, so `threading.local` state set in a
  host pool event (or a thread-scoped `scoped_session`) is seen by the
  next request on that thread. Per-request state belongs in context
  variables, which each call gets from its request.
- **Exited workers are joined before a new one starts (M59 reviews).**
  `lease` joins them while holding the cap state's lock, so the count
  above holds at every instant. A new checkout may therefore briefly block
  the event loop until they exit (they only have to return). An idle
  worker whose timeout ends only *tries* that lock (M60): if `lease` holds
  it, joining another thread, the worker stays idle and asks again after
  the next timeout; once listed as exiting, it never takes the lock again.
- **Calls posted without waiting never stop a worker (M59 reviews).** Any
  error, even a `BaseException`, in a posted call (a cursor close, a
  give-back) is logged and dropped, so the calls queued after it still
  run; a `StaticPool` worker is shared by every checkout.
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
  - A connection dropped without being closed is given back by a
    finalizer that runs in the context captured at checkout, not in
    whatever context triggered garbage collection (M59 reviews). The
    finalizer does not run at interpreter exit (`atexit = False`): the
    daemon workers are gone by then.

**Concurrency cap.** There is one cap per host pool, shared by every
wrapper over it. It depends on the host pool's class:

| Host pool | Cap |
|---|---|
| `QueuePool` (the default) | `size() + max_overflow` |
| `QueuePool` with `max_overflow=-1` (also `pool_size=0`, which SQLAlchemy treats as unbounded), or `NullPool` | 32 |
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
- An exhausted cap surfaces as `sqlalchemy.exc.TimeoutError`, as an
  exhausted async pool does. The session store's 503 mapping is pinned
  over the wrapper as a regression guard, not a supported configuration:
  the store takes only an `async_sessionmaker` (§1).
- **A hand-off survives a closed event loop (M59 reviews).** A freed slot
  is handed to the oldest waiter on that waiter's loop. If that loop is
  closed before the hand-off runs (sequential `asyncio.run()` calls over
  one host pool), the next acquire or release reclaims the slot. A loop
  that stops without closing keeps its slot until it is closed.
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
  `yield_per`, on PostgreSQL and MySQL, and on SQLite (M60): `pysqlite` has
  no server-side cursors, so the wrapper's dialect declares them for SQLite
  and opens a plain `sqlite3` cursor that it fetches lazily, as aiosqlite
  does. A `psycopg2` named cursor's `description` is read again after each
  fetch: it is set only after the first.
- So the CSV and Excel export keeps its streaming memory bound. A
  100 000-row export peaks under 8 MiB of traced memory (`tracemalloc`) on
  every supported driver: 2.6 to 2.7 MiB measured, against 20.3 MiB on
  SQLite with every row buffered (M60, docs/plans/v0.7.md §10).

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
  Disposing the wrapper engine stops its idle workers. Disposing the host
  engine, or a variant of it, stops them too (an `engine_disposed` listener
  on the root engine, 0.7.1); disposing the wrapper never fires the host's
  `engine_disposed`.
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
- **An effective `check_same_thread=True` for SQLite**, as
  `create_engine` passes it to `sqlite3.connect`: given explicitly in
  `connect_args` or the URL, or SQLite's default for an in-memory database
  under `StaticPool`. Checkouts move between worker threads. An engine
  built with `creator=` hides its connect arguments and is not inspected:
  its creator must pass `check_same_thread=False` itself (the docs say so).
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

The wrapper relies on parts of SQLAlchemy that are not public API. This
is the complete list (M59 reviews):
- the dialect `is_async` contract;
- the dialect `has_terminate`/`do_terminate` contract: SQLAlchemy calls
  `do_terminate` on cancellation, invalidation and garbage collection;
- sharing the host dialect's `__dict__` with a runtime subclass instance
  (which is also why host `DialectEvents` fire);
- `util.concurrency.await_only` (renamed `await_` in 2.1, the old name
  removed in 2.2) and `util.concurrency.in_greenlet`, resolved with
  `getattr`: without them `import faststudio` and async engines still
  work, and only wrapping a sync engine raises `ConfigurationError`;
- `util.is_exit_exception`, to tell a cancellation from a disconnect;
- `DefaultDialect.connection_characteristics` and each characteristic's
  `reset_characteristic(dialect, dbapi_connection)`, to restore settings
  at give-back (`getattr`; a dialect without them has none to restore),
  and overriding `Dialect.set_connection_execution_options` to record a
  connection's own settings;
- the cursor's `_async_soft_close`, which the async result calls from
  2.0.44 on;
- for SQLite streaming (M60): the dialect's `supports_server_side_cursors`
  and `execution_ctx_cls`, and an execution context subclass overriding
  `create_server_side_cursor` that reads the context's
  `_dbapi_connection`;
- `QueuePool._max_overflow`, for the cap (`getattr`, default unbounded);
- the closure of the pool creator that `create_engine` builds
  (`pool._creator.__closure__`, its `cparams` cell), to read the
  effective `check_same_thread` (`getattr`; an unreadable one counts as
  not set);
- `AsyncEngine._retrieve_proxy_for_target`, only to word the refusal of
  an `AsyncEngine`'s `.sync_engine` (`getattr`; without it the generic
  async-driver message is given);
- `sqlalchemy.engine.base.OptionEngine` (M60, the maintainer's choice):
  the wrapper engine subclasses it, calls its `__init__(host, {})` (which
  joins the host's event dispatch, and copies the URL, logging, echo,
  `hide_parameters`, compiled cache and execution options), overrides its
  `pool` property, `update_execution_options` and `dispose`, and replaces
  its `dialect`. Resolved with `getattr`; at wrap time the joined dispatch
  (`dispatch.parent`) and the `_has_events` property are checked, and a
  `ConfigurationError` is raised if either is missing;
- `OptionEngine._proxied` (0.7.1): an `execution_options()` variant's
  parent, followed to the root engine to put the `engine_disposed`
  listener there and to share the root's cap state. Read with `getattr`;
  a variant without it raises `ConfigurationError` (SQLAlchemy's own
  `OptionEngine.pool` reads it too). It exists on 2.0.30 and 2.1, and the
  variant tests fail if it goes;
- an `AsyncEngine` built around that engine.

Amendment (2026-12-26, M76): SQLAlchemy before 2.0.38 refuses a
per-connection listener on a connection of this wrapper engine or of any
`execution_options()` variant, because the connection's dispatch is joined
twice. The protected-accounts watch (`api/_action_links.py`) therefore
uses `sqlalchemy.event.registry._EventKey`,
`sqlalchemy.event.base._Dispatch`, `_JoinedDispatcher` and
`_Dispatch._events`. They are imported lazily, and only after the public
`event.listen`/`event.remove` raise `InvalidRequestError` on such a
connection, so `import faststudio` never needs them and 2.0.38 or later
never reaches them. If they are missing, the original refusal is raised
and the action fails closed. Pinned by
`tests/unit/test_action_links.py::test_the_sqlalchemy_event_internals_of_the_fallback_keep_their_shape`.

How the coupling is contained:
- **One module.** All of it lives in `_sync_engine.py`, behind small shims
  chosen by feature detection, never by version string. The one exception
  is the event-listener fallback in `api/_action_links.py` (amendment
  above).
- **Shims land with the module (M59).** `_async_soft_close` is provided
  whether or not the running SQLAlchemy calls it.
- **No safe fallback for an old version.** If a supported version below
  2.0.44 has no safe fallback, a sync engine on it raises a
  `ConfigurationError` that names the minimum version. The async floor
  (`>=2.0.30`) does not move.
- **CI from M59.** The sync suite runs in the lowest-dependencies job
  (SQLAlchemy 2.0.30, on SQLite) and on the latest SQLAlchemy. The server
  drivers run on the latest SQLAlchemy only; what they rely on in 2.0.30
  (psycopg's `transaction_status`) was checked by reading its source.
- **Drivers, each running the whole suite in CI:**
  - PostgreSQL with `psycopg2` and with psycopg 3 in sync mode (M60);
  - MySQL with `pymysql` (M60);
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
  - the wait timeout for each pool class in the cap table, surfacing as
    `sqlalchemy.exc.TimeoutError`;
  - the session store's 503 on that timeout, pinned over the wrapper as a
    regression guard only (the store is async-only, §1);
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
- Admin statements share the host's compiled cache (`query_cache_size`,
  M60): their entries can evict the host's own, so a host with a small
  cache may compile more often.
- About four more CI jobs: sync SQLite, PostgreSQL with `psycopg2` and
  psycopg 3, and MySQL.
- `psycopg2-binary`, `psycopg[binary]` and `pymysql` become dev
  dependencies. There is no new runtime dependency.

**Limits, documented:**
- A timeout or cancellation takes effect only when the running statement
  returns, as with `aiosqlite`.
- Under `StaticPool`, statements run one at a time on one thread, and
  checkouts share one transaction state, as with `aiosqlite`. Because every
  give-back rolls back, one checkout's give-back also rolls back another
  checkout's open transaction on that shared connection, and can undo its
  raw driver attribute writes. `StaticPool` is for development and tests
  only.
- Every give-back rolls back, so with the host pool's default
  `pool_reset_on_return="rollback"` a normal close calls the driver's
  `rollback()` three times where the host's own `Connection` calls it once:
  SQLAlchemy's own rollback, the give-back's, and the host pool's reset
  (which a host `Connection` skips after its own rollback). The M60 load
  test counts it. `psycopg2`, psycopg 3 and `sqlite3` skip a rollback with
  no transaction open, so the two extra calls send nothing; `pymysql`
  always sends one, so an admin checkout on MySQL costs two extra round
  trips (docs/plans/v0.7.md §10).
- Per-request database state belongs in `checkout` events, not `connect`
  events, because pooled connections are reused across requests; and in
  context variables, not `threading.local` (or a thread-scoped
  `scoped_session`), because workers are reused across requests.
- After `os.fork()`, the child must call `host.dispose(close=False)`
  before using the engine (SQLAlchemy's recipe); the wrapper resets its
  own state at the fork (§2).
- `psycopg2` errors reach the caller without `diag` (§2).
- There is no admin-specific concurrency cap.
- **Session-level `SET` statements are not undone.** State changed with
  SQL (`SET search_path`, `SET SESSION ...`, `set_config(..., false)`) on
  a connection the admin used goes back to the host pool as it is, as
  with SQLAlchemy's own connections. FastStudio's core never runs such
  statements; host code that does (in hooks or pool events) owns undoing
  them, for example in a `checkin` or `reset` pool event. Driver
  attribute writes and `execution_options` settings, by contrast, are put
  back (§2).

## Alternatives considered

- **A facade over sync `Session`:** rejected; see Context (a).
- **Asking for the async driver.** FastStudio would build an `AsyncEngine`
  from the sync engine's URL with the matching async driver. Rejected:
  hosts must still install and configure a second driver, and pool
  settings and events would not carry over.
- **Two code paths, one sync and one async, in the core.** Rejected: it
  doubles the core and every test for no user-visible gain.
