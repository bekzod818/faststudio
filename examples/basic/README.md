# Example: a small shop back office

A FastAPI app with seven SQLAlchemy 2.0 models (users, categories, products,
tasks, tags, stock levels, task assignments) that between them use every
field type FastStudio maps: strings, text, integers, decimals, booleans,
enums, dates, timezone-aware datetimes, JSON, UUIDs, foreign keys and a
many-to-many field. Stock levels and task assignments have composite primary
keys. On first start the
database is filled with demo data.

## Run it

From the repository root:

```bash
# In a clone of the repository (the example is not part of the package).
# `uv sync` installs faststudio from source, so build the UI once:
uv sync
pnpm -C frontend install && pnpm -C frontend build

export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python -m examples.basic   # first start creates the tables and demo data; Ctrl-C
uv run faststudio createadmin --app examples.basic.app:create_app --username admin
uv run python -m examples.basic   # http://127.0.0.1:8000/admin
```

The CLI finds the `Admin` mounted on the app that `create_app()` returns.
`faststudio changepassword admin --app examples.basic.app:create_app` sets a
new password. To restore a locked-out account (re-enable it, give back admin
rights and optionally reset its password), use
`uv run python -m examples.basic.create_admin admin`.

`uv run uvicorn examples.basic.app:create_app --factory --reload` works too. The database is
`./example.db`; set `FASTSTUDIO_EXAMPLE_DATABASE_URL` to use another one
(any SQLAlchemy async URL, e.g. `postgresql+asyncpg://...`).

## What to look at

- Languages: the admin runs in English, Uzbek and Russian
  (`Admin(locales=LOCALES)`). The first visit follows the browser's
  language; the switcher in the account bar changes it. Model names, column
  labels, enum choices (`choice_labels`) and dashboard titles are given per
  locale with `_t(en, uz, ru)`; the English texts are the labels FastStudio
  would derive anyway. See the
  [languages guide](../../docs/i18n.md).
- Theme (`theme()` in `app.py`, passed as `Admin(theme=...)`): a teal
  primary color for each mode (`#0f766e` on light, `#2dd4bf` on dark; each
  passes 4.5:1 against its background), the logo in the header and on the
  login page, a separate dark-mode logo and a favicon. The files are in
  `branding/` and were made for this example. The logos are SVG with
  presentation attributes (`fill="..."`) rather than a `<style>` element.
  No font is set, so the system font stays. See the
  [theming guide](../../docs/theming.md).

- `app.py`: one `ModelAdmin` per model. `UserAdmin` excludes the password
  hash and disables creating users from the admin (accounts come from
  `faststudio createadmin`); `ProductAdmin` shows search, filters (yes/no,
  status, a category picker, and created-at and price ranges), default
  ordering and page size; `TaskAdmin` filters by a due-date range, opts its
  `tags` relationship in with `many_to_many` and caps it at 20 tags per task
  with `many_to_many_limits`.
- `StockLevelAdmin` registers a model whose primary key is
  `(product_id, warehouse)`. Each record has one key string: the warehouse
  `A/1` of product 1 is `1,A%2F1` (`%`, `,` and `/` in a part are escaped).
  Key columns are set on create and read-only afterwards; "Delete selected"
  picks rows by these keys. The seeded warehouse codes contain the escaped
  characters on purpose. Demo rows are only seeded into an empty database:
  with an `example.db` from an older version, delete it (or use
  `--ephemeral`) to get them. Deleting a product that has stock levels is
  refused (`409`), like a category with products.
- Related panels (`related`): a category's page lists its products, a
  product's its stock levels, and a task's its assignments. A task assignment
  is an association object: a user linked to a task with a `role`, which a
  plain many-to-many table cannot hold. "Add" in a panel opens the child's
  create form with the parent filled in and locked. Deleting a task that
  still has assignments is refused (`409`). Demo rows have no assignments
  (users come from `faststudio createadmin`); add one from a task's page.
- Uploads (`uploads`, `Admin(storage=LocalStorage(...))`): a product has a
  `photo` (an image, up to 2 MB, previewed on its page) and a `manual` (a
  PDF, up to 5 MB). Files are kept in `./example-uploads`
  (`FASTSTUDIO_EXAMPLE_UPLOADS` overrides it; `--ephemeral` uses a
  throwaway folder); the list and the record page link their downloads.
  The columns are new: with an `example.db` from an older version, delete it
  to get them.
- Export (`can_export`, `export_fields`): the products list has "Export CSV"
  and, with `pip install "faststudio[excel]"`, "Export Excel" buttons. They
  download every row of the current search, filters and ordering, not just
  the page shown.
- Dashboard (`dashboard()` in `app.py`, passed as `Admin(dashboard=...)`):
  the home page shows three metrics (the number of products, those in stock
  with `where={"in_stock": True}`, and the average price, a decimal), the
  five latest products, products per category and per status (products
  without a status are the "(none)" bar) and a line of products added per
  month over the last 36 months. The demo products are dated January 2026,
  so after December 2028 the line shows only empty months. Each chart has a
  "Show as table" button.
- Deleting a tag removes it from every task; the confirmation says how many
  links go.
- `models.py`: the admin's sign-in uses the app's own `User` model through
  `ModelUserBackend` (`username`, `password_hash`, `is_active`, `is_admin`).
- Deleting a category that still has products is refused (`409`): FastStudio
  never lets ORM cascades change rows of other models.
- All admins are equal here: any admin can activate, deactivate, promote or
  delete accounts (including their own; `examples.basic.create_admin` restores
  access). For a
  stricter setup add `"is_admin"` and `"is_active"` to `UserAdmin.readonly_fields`.
- Session cookies are `Secure`. Browsers accept them on `http://127.0.0.1`
  and `http://localhost`; anywhere else, serve the app over HTTPS rather than
  turning `secure_cookies` off.

## Throwaway mode

```bash
FASTSTUDIO_EXAMPLE_ADMIN_USERNAME=demo FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD='a long passphrase' \
  uv run python -m examples.basic --ephemeral
```

`--ephemeral` uses a temporary database that is deleted on exit and creates
the admin from those variables. The Playwright suite runs the example this
way. Never use `--ephemeral` or its variables for real deployments.
