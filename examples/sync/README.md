# Example: a sync SQLAlchemy app

An existing FastAPI app on a **synchronous** SQLAlchemy engine adopting
FastStudio, without moving to an async driver: a small lending library with
authors, books and loans, plus the admin accounts. The models are plain
SQLAlchemy 2.0 declarative classes with a foreign key, an enum, a bool and
dates. The app's own `def` endpoints and the admin share one engine and one
connection pool. On first start the database is filled with demo data.

The guide is [docs/sync-engines.md](../../docs/sync-engines.md).

## Run it

From the repository root:

```bash
# In a clone of the repository (the example is not part of the package).
# `uv sync` installs faststudio from source, so build the UI once:
uv sync
pnpm -C frontend install && pnpm -C frontend build

export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python -m examples.sync   # first start creates the tables and demo data; Ctrl-C
uv run faststudio createadmin --app examples.sync.app:create_app --username admin
uv run python -m examples.sync   # http://127.0.0.1:8000/admin
```

The database is `./sync-example.db`; set `FASTSTUDIO_EXAMPLE_DATABASE_URL`
to use another one with any sync driver, for example
`postgresql+psycopg2://app@localhost/library` (install the driver first).
The example creates its tables at startup to stay short; a real application
uses its migrations.

`uv run python -m examples.sync --ephemeral` uses a throwaway SQLite file and
creates the admin named by `FASTSTUDIO_EXAMPLE_ADMIN_USERNAME` and
`FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD` (demos only). It is a file in a
temporary directory, not in-memory SQLite, whose default pool FastStudio
refuses.

## What to look at

- `build_engine()` in `app.py` creates the app's one engine with
  `create_engine(...)`, with no special options: a file SQLite database
  is already opened with `check_same_thread=False`, which FastStudio's
  worker threads need (an in-memory one is refused at startup).
- `Admin(app, engine=engine, ...)` takes that sync engine. Passing
  `session_maker=` a sync `sessionmaker` bound to it works too.
- `GET /api/books` is the app's own sync `def` route, with a plain
  `Session` from the same engine. Books you add in the admin show up there.
  It is public in this example; FastStudio's sign-in does not cover your
  app's own routes, so protect real ones with your own authentication.
- The `connect` listener that sets `PRAGMA foreign_keys=ON` is registered on
  the engine itself, so admin connections get it too. Books have no `loans`
  relationship, so only the database refuses to delete a book that is still
  on loan, and the admin answers 409.
- The "Mark returned" action on loans gets an `AsyncSession`, as every hook
  does, and calls the app's plain sync `return_loans()` with
  `await session.run_sync(...)`.
- The lifespan creates the tables with `Base.metadata.create_all(engine)`
  and disposes the engine on shutdown.
- An author's page lists their books (`related = ("books",)`).
