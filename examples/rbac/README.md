# Example: users, groups and permissions (`contrib.auth`)

A FastAPI app with one model, `Article`, and FastStudio's optional
`contrib.auth`: admin staff accounts, groups and per-model permissions stored
in your own database. It shows a view-only group, a custom permission
(`articles.publish`) checked in a `ModelAdmin` hook and granted to an action,
row-level visibility (admins who may neither edit nor publish see only
published articles)
and the audit log (`contrib.audit`).

## Run it

From the repository root:

```bash
# In a clone of the repository (the example is not part of the package).
# `uv sync` installs faststudio from source, so build the UI once:
uv sync
pnpm -C frontend install && pnpm -C frontend build

export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
uv run python -m examples.rbac   # first start creates the tables and demo articles; Ctrl-C
uv run faststudio createadmin --app examples.rbac.app:create_app --username admin
uv run faststudio syncpermissions --app examples.rbac.app:create_app
uv run python -m examples.rbac   # http://127.0.0.1:8000/admin
```

`createadmin` asks for the password twice and creates a superuser.
`syncpermissions` creates the permission rows; the example also passes
`sync_permissions_on_startup=True`, so the first admin request does it too.
The database is `./rbac-example.db`; set `FASTSTUDIO_EXAMPLE_DATABASE_URL` to
use another one (any SQLAlchemy async URL). The example creates its tables at
startup to stay short; a real application uses its migrations
([docs/auth.md](../../docs/auth.md)).

`uv run python -m examples.rbac --ephemeral` uses a throwaway database and
creates the superuser named by `FASTSTUDIO_EXAMPLE_ADMIN_USERNAME` and
`FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD` (demos and the E2E suite only).

## Try it

Signed in as the superuser:

1. **Groups → Add group**: name it "Readers" and pick only `articles.view`.
2. **Users → Add user**: username `reader`, group "Readers", "Is superuser"
   left off. On the new user's page, **Set password**.
3. Sign in as `reader` (another browser profile or a private window): only
   Articles is listed (published ones only: drafts are hidden by
   `ArticleAdmin.visible_rows`), there is no "Add" button, and each article
   says "Editing articles is disabled." Writes sent to the API directly get
   `403`.
4. Give a group `articles.edit` instead: its members can edit drafts, but a
   published article also needs `articles.publish`
   (`ArticleAdmin.has_edit_permission` in `app.py`).
5. **Articles**: tick some rows, choose **Publish** in the action menu and
   confirm. **Audit log** then shows who published what, and each sign-in.
   Only admins with `articles.publish` see that action; it refuses
   articles without a body. **Delete selected** needs `articles.delete`. An
   article's page has a **Publish** button too.

## What to look at

- `models.py`: `AuthModels(Base)` declares the user, group and permission
  tables, and `AuditModels(Base)` the audit table, on the app's own `Base`.
- `app.py`: `DatabaseAuthBackend(auth)` signs admins in from those tables and
  registers their admin pages; `ArticleAdmin` adds the custom
  `articles.publish` permission and checks it with `has_perm`; `publish` is
  an action (`faststudio.actions`) granted by that same codename;
  `visible_rows` hides drafts from admins with neither `articles.edit` nor
  `articles.publish`; and
  `DatabaseAuditSink` with `audit_admin` records and shows changes.
- `tests/integration/test_rbac_example.py`, `frontend/e2e/rbac.spec.ts` and
  `frontend/e2e/actions.spec.ts` run this example end to end.
