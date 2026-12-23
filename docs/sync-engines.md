# Synchronous engines

FastStudio is async inside, but your application does not have to be. If
your FastAPI app uses a sync SQLAlchemy `Engine` and `Session` (plain `def`
routes, `psycopg2`, `pymysql`, `sqlite3`), pass that engine to `Admin` and
the admin uses it as it is: the same database, the same pool and the same
pool and connection events. You do not need a second, async engine or an
async driver.

This guide shows how to set it up and what to watch for. The full list of
rules is in [Synchronous engines](configuration.md#synchronous-engines)
(configuration reference) and the design is ADR-0027. A runnable app is
[`examples/sync`](https://github.com/bekzod818/faststudio/tree/main/examples/sync).

New applications that can use an async driver (`asyncpg`, `aiomysql`,
`aiosqlite`) should: an `AsyncEngine` avoids the worker threads described
below.

## Setup

Pass your engine:

```python
from fastapi import FastAPI
from sqlalchemy import create_engine

from faststudio import Admin, ModelUserBackend

from myapp.models import User

engine = create_engine("postgresql+psycopg2://app@db/app")  # your app's engine
app = FastAPI()
admin = Admin(app, engine=engine, auth_backend=ModelUserBackend(User))
```

or, to keep your session factory's `Session` class, listeners and options,
your `sessionmaker`:

```python
from sqlalchemy.orm import sessionmaker

SessionLocal = sessionmaker(engine)
admin = Admin(app, session_maker=SessionLocal, auth_backend=ModelUserBackend(User))
```

FastStudio's own sessions always use `expire_on_commit=False`; your
`SessionLocal` itself is not changed.

**Supported drivers**, each tested with the whole suite in CI:

| Database | Driver (URL prefix) |
|---|---|
| SQLite | `pysqlite`, the standard library's `sqlite3` (`sqlite://`) |
| PostgreSQL 17 | `psycopg2` (`postgresql+psycopg2://`) or psycopg 3 (`postgresql+psycopg://`) |
| MySQL 8.4 | `pymysql` (`mysql+pymysql://`) |

Other sync drivers log a one-time warning and are not tested.

**SQLite** works with a file database as it is: SQLAlchemy already opens
file databases with `check_same_thread=False`, which admin queries need,
since they run on worker threads.

```python
engine = create_engine("sqlite:///app.db")
```

Do not pass `check_same_thread=True`. An in-memory database (`sqlite://`)
needs `poolclass=StaticPool` and `connect_args={"check_same_thread": False}`,
and then every request shares one connection: use it for tests only. Turn on
foreign keys with a `connect` listener on your engine:

```python
from sqlalchemy import event


@event.listens_for(engine, "connect")
def _foreign_keys(dbapi_connection, _record):
    dbapi_connection.execute("PRAGMA foreign_keys=ON")
```

## How it works

FastStudio puts your engine behind an `AsyncEngine` of its own. Each admin
request checks a connection out of **your engine's pool** and runs its
driver calls on a worker thread, so the event loop never blocks. Your pool
settings (`pool_size`, `max_overflow`, `pool_timeout`, `pool_pre_ping`,
`pool_recycle`, `connect_args`) and pool events apply to admin queries as
to your own.

When the admin gives a connection back, it rolls it back and restores your
engine's settings, whatever your `pool_reset_on_return`. So an admin request
that is cancelled half way never leaves a transaction open for your next
`commit()`.

Driver objects stay on the worker threads: code in an admin session
(actions, `run_sync`) and your engine's connection event listeners see
wrapped connections and cursors that return data, and driver errors without
traceback. Pool event listeners (`connect`, `checkout`) get the driver
connection itself, on the worker thread, as on any engine. The
[configuration reference](configuration.md#synchronous-engines) lists what
carries over from your engine and what does not.

## Hooks and actions

Actions (and the `AuthBackend` capability methods) still receive an
`AsyncSession`; `visible_rows` and the permission hooks get no session. To reuse
your sync helpers, call them through `run_sync`, which passes them a sync
`Session` on the same connection and transaction:

```python
from datetime import UTC, date, datetime

from sqlalchemy.orm import Session

from faststudio import ModelAdmin
from faststudio.actions import action


def return_loans(session: Session, loans, on: date) -> int:
    """Your existing sync code: mark loans returned on `on`."""
    returned = [loan for loan in loans if loan.returned_on is None]
    for loan in returned:
        loan.returned_on = on
    session.flush()
    return len(returned)


@action(label="Mark returned", permission="edit")
async def mark_returned(request, session, objects):
    count = await session.run_sync(return_loans, objects, datetime.now(UTC).date())
    return f"{count} loans marked returned."


class LoanAdmin(ModelAdmin, model=Loan):
    actions = (mark_returned,)
```

Do not call your own `SessionLocal()` inside a hook: that session would
run on the event loop, block it, and work outside the admin's transaction.

## Sizing the pool

The admin and your app share your pool, so size it for both.

- **Admin checkouts are capped per pool** at `pool_size + max_overflow`
  (32 for a pool without a limit, such as `NullPool`). A request that
  finds the cap reached waits up to the pool's `pool_timeout` (30 s when
  it has none), then fails with `sqlalchemy.exc.TimeoutError`, as an
  exhausted async pool does.
- **At capacity the admin can slow your own endpoints**, since both wait
  for the same connections. If the admin is busy (exports, dashboards),
  raise `max_overflow`, or give the admin its own engine on the same
  database.
- **Worker threads are reused** between requests, at most one per
  checkout, and exit after 30 s unused, or at once when you dispose your
  engine (since 0.7.1).

## Per-request database state

Some apps set connection state per request: a PostgreSQL row-level
security tenant, a `search_path`, an audit user. Three rules apply:

1. Keep per-request values in **context variables** (`contextvars`), never
   in `threading.local` or a thread-scoped `scoped_session`. Pool events
   (`connect`, `checkout`) run on FastStudio's reused worker threads, and
   connection events (`begin`, `before_cursor_execute`, ...) on the event
   loop's thread, shared by all concurrent requests; both run in the
   request's context, so they see its context variables. A thread-local
   would belong to another request.
2. Apply the value in a **`begin` event** (recommended) or a **`checkout`
   event**, never in `connect`. A `connect` listener runs once per new
   connection, and the connection is then reused by other requests.
3. Use a pool that gives each checkout its own connection (the default
   `QueuePool`, or `NullPool`). With `StaticPool`, every checkout shares
   one connection, so per-request state cannot be kept apart.

The examples below set a tenant from a context variable that a middleware
of your app fills in:

```python
from contextvars import ContextVar

tenant: ContextVar[int | None] = ContextVar("tenant", default=None)


@app.middleware("http")
async def tenant_from_request(request, call_next):
    token = tenant.set(tenant_of(request))  # your own lookup
    try:
        return await call_next(request)
    finally:
        tenant.reset(token)
```

Both examples are tested against PostgreSQL with `psycopg2` and psycopg 3,
including a request whose first transaction rolls back and whose next one
runs on the same connection.

### Per transaction (`begin`, recommended)

The value is set at the start of every transaction and ends with it, so
nothing is left on the connection for the next request, whether the
transaction commits or rolls back:

```python
@event.listens_for(engine, "begin")
def _tenant(conn):
    tenant_id = tenant.get(None)
    # true: transaction-local, so the setting ends with the transaction.
    conn.exec_driver_sql(
        "SELECT set_config('app.tenant_id', %s, true)",
        ("" if tenant_id is None else str(tenant_id),),
    )
```

It costs one statement per transaction, and it also runs for your app's
own transactions on that engine. It needs a real transaction: under
`AUTOCOMMIT` (engine-wide or through `execution_options`) the setting ends
with its own statement, so later queries see no tenant (with the policy
below they match no rows). Use the `checkout` listener there.

### Per checkout (`checkout`)

The value is set once per checkout and stays on the connection after it,
so a checkout without a tenant must clear it rather than skip it. The
listener must also **commit** the setting: `psycopg2` and psycopg 3 open a
transaction for the first statement, and PostgreSQL undoes a `SET` made in
a transaction that rolls back. Without the commit, a request whose first
transaction rolls back would run its next transaction on that connection
with the previous request's tenant.

```python
@event.listens_for(engine, "checkout")
def _tenant(dbapi_connection, _record, _proxy):
    tenant_id = tenant.get(None)
    dbapi_connection.rollback()  # start clean: never commit anything left open
    with dbapi_connection.cursor() as cursor:
        if tenant_id is None:  # outside a request (CLI, startup): clear, never inherit
            cursor.execute("RESET app.tenant_id")
        else:
            cursor.execute("SELECT set_config('app.tenant_id', %s, false)", (str(tenant_id),))
    dbapi_connection.commit()  # keep the setting even if the request rolls back
```

After `RESET`, `current_setting('app.tenant_id', true)` returns `''`, not
`NULL`. With either example, write the policies so that `''` matches no
rows, for example
`USING (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)`.

## Event listeners and logging

Your engine's connection events (`before_cursor_execute`,
`after_cursor_execute`, `begin`, `commit`, `rollback`, ...) fire for admin
queries too, also listeners added after the `Admin` is built. So tracing
and query logging cover the admin, and **your listeners see the admin's
statements and parameters**, including values such as password hashes
being written. `hide_parameters=True` on your engine keeps them out of
SQLAlchemy's own logging and error messages only: it does not filter what
your listeners receive. Listeners and tracing tools must not record
parameters, or must redact them.

## Deploying

- **Process managers that fork** (gunicorn with `--preload`, Celery
  prefork): FastStudio resets its own threads in the child. As SQLAlchemy
  documents for any engine, dispose your engine's inherited connections in
  the child before using it:

  ```python
  # gunicorn.conf.py
  def post_fork(server, worker):
      from myapp.db import engine

      engine.dispose(close=False)
  ```

- **Several workers** each have their own pool and threads. Admin sign-ins
  work across workers with the default stateless session cookie. For
  server-side sessions (`session_store=`, ADR-0017) across workers, use
  `RedisSessionStore`: `contrib.sessions.DatabaseSessionStore` still needs
  an `async_sessionmaker`, so it is not available on a sync engine alone,
  and `InMemorySessionStore` is per process.
- **The CLI** (`faststudio createadmin`, ...) works with a sync engine; it
  disposes FastStudio's wrapper, never your engine.
- **Shutting down**: dispose your engine in your app's lifespan as usual.
  FastStudio's worker threads are daemon threads, so they never hold the
  process up. Disposing your engine, or any `execution_options()` variant
  of it, stops the idle ones at once (since 0.7.1); one still serving a
  request finishes it and exits 30 s after its last use.

## Refused at startup

`Admin(...)` fails with `ConfigurationError` and a message saying what to
change when:

| Setup | Why | Fix |
|---|---|---|
| `SingletonThreadPool` (the default for `sqlite://` in memory) or `AssertionPool` | the pool is bound to one thread | `poolclass=StaticPool` (tests only) or a file database |
| SQLite with `check_same_thread=True` (given explicitly, or the default for an in-memory database) | the connection would be used from worker threads | drop it, or `connect_args={"check_same_thread": False}` |
| an async driver in `create_engine()` (`sqlite+aiosqlite://`, ...) | it needs the event loop | `create_async_engine()`, or a sync driver |
| an `AsyncEngine`'s `.sync_engine` | it belongs to that `AsyncEngine` | pass the `AsyncEngine` itself |
| a sync `Connection` | FastStudio needs a pool | pass its `Engine` |
| a `sessionmaker` without a bind, with a `Connection` bind, with sync and async binds mixed, or whose `Session` overrides `get_bind()` | FastStudio cannot tell which engine a query uses | bind it to one `Engine`, or pass `engine=` |
| a sync `sessionmaker` bound to an `AsyncEngine` | its sessions are async | use an `async_sessionmaker` |

A custom `creator=` is not checked: it must call
`sqlite3.connect(..., check_same_thread=False)` itself.
