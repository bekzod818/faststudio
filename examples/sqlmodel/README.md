# Example: SQLModel table models

A FastAPI app whose models are [SQLModel](https://sqlmodel.tiangolo.com/)
table models on an async engine: heroes, teams and powers, plus the admin
accounts. Between them they use what SQLModel generates: `str` fields with
and without `max_length`, `int | None` primary keys, an enum, a UUID with a
`default_factory`, a date, a `datetime`, JSON through `sa_column`, a foreign
key with its `Relationship`, and a many-to-many `Relationship` through a link
model. On first start the database is filled with demo data.

The guide is [docs/sqlmodel.md](../../docs/sqlmodel.md).

## Run it

From the repository root (run it as `python -m examples.sqlmodel`, so the
example's package name does not shadow the `sqlmodel` library):

```bash
# In a clone of the repository (the example is not part of the package).
# `uv sync` installs faststudio from source and SQLModel (a dev dependency),
# so build the UI once:
uv sync
pnpm -C frontend install && pnpm -C frontend build

export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python -m examples.sqlmodel   # first start creates the tables and demo data; Ctrl-C
uv run faststudio createadmin --app examples.sqlmodel.app:create_app --username admin
uv run python -m examples.sqlmodel   # http://127.0.0.1:8000/admin
```

The database is `./sqlmodel-example.db`; set `FASTSTUDIO_EXAMPLE_DATABASE_URL`
to use another one (any SQLAlchemy async URL). The example creates its
tables at startup to stay short; a real application uses its migrations.

`uv run python -m examples.sqlmodel --ephemeral` uses a throwaway database and
creates the admin named by `FASTSTUDIO_EXAMPLE_ADMIN_USERNAME` and
`FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD` (demos only).

## What to look at

- `models.py` declares the models with SQLModel only; `app.py` registers
  them with ordinary `ModelAdmin` classes.
- `Admin(engine=...)`: FastStudio's own sessions are SQLAlchemy's
  `AsyncSession`, so SQLModel's deprecation of `execute()` never warns
  ([Sessions](../../docs/sqlmodel.md#sessions)).
- `created_at` is a plain `datetime` field, which SQLModel stores as its
  `UTCDateTime` type. The `UTC_DATETIME` field adapter in `app.py` makes it
  editable, in UTC ([`datetime` fields](../../docs/sqlmodel.md#datetime-fields)).
- Search heroes by name or real name, filter them by rank, and pick their
  powers (a many-to-many field, editable from heroes and from powers).
- A team's page lists its heroes (`related = ("heroes",)`).
- The hero's `bio` has help text from its column comment.
