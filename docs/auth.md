# Users, permissions and sessions

This guide explains who can sign in to FastStudio and what each admin may
do. Option-by-option reference lives in
[configuration.md](configuration.md); the security reasoning in
[threat-model.md](threat-model.md); the decisions in ADR-0004, ADR-0009,
ADR-0011 and ADR-0013.

## Choose an authentication backend

| Backend | Who signs in | Permissions | Use it when |
|---|---|---|---|
| `ModelUserBackend(User)` | rows of your own user model with `is_admin` (and `is_active`) | none: every admin may do everything the `ModelAdmin` flags allow (v0.1 behaviour) | a few trusted administrators |
| `faststudio.contrib.auth` | staff accounts in tables FastStudio declares on your `Base` | users, groups and per-model permissions, edited in the admin | several people need different access |
| your own `AuthBackend` | whatever you check | optional, through `faststudio_capabilities` | you already have users and roles elsewhere |

All three get the same sign-in protection: signed session cookies, CSRF
tokens and login rate limiting. The **account guard** (an admin cannot lock
themselves out, and the last active admin cannot be removed) comes with
`ModelUserBackend` and `contrib.auth`; your own backend has it only if it
returns an `AccountGuard` (for example `FlagAccountGuard`) from
`faststudio_capabilities`.

> **contrib.auth accounts are admin staff, not your application's users.**
> Every active user in those tables can sign in to the admin. Never store
> customers or members there.

## Set up `contrib.auth`

The short version (the full, tested steps are in
[configuration.md, "First setup"](configuration.md#users-groups-and-permissions-contribauth)):

```python
auth = AuthModels(Base)  # faststudio_user, faststudio_group, faststudio_permission, ...
admin = Admin(app, engine=engine, auth_backend=DatabaseAuthBackend(auth))
```

1. Create the tables with your migrations (Alembic autogenerate sees them,
   because they live on your `Base`). Keep database credentials out of
   `alembic.ini`.
2. `faststudio createadmin --app main:admin` creates the first superuser.
3. `faststudio syncpermissions --app main:admin` creates one permission per
   model and action. Run it again after adding models, or pass
   `sync_permissions_on_startup=True`.
4. Sign in as the superuser and build groups for everyone else.

[`examples/rbac`](https://github.com/bekzod818/faststudio/blob/main/examples/rbac/README.md) is a runnable app that does all
of this, including a custom permission.

## How permissions work

A **permission** is a codename `"<identity>.<action>"`, for example
`articles.view`. Every registered model has four actions: `view`, `create`,
`edit` and `delete`. `ModelAdmin.extra_permissions` adds your own
(`{"publish": "Publish articles"}` gives `articles.publish`), checked in your
code with `faststudio.has_perm(request, "articles.publish")`.

- **Superusers** hold every permission, including ones created later.
- **Other users** hold the permissions granted to them directly plus those of
  their groups. They are resolved once per request, with one query.
- **`edit` implies `view`.** The others are independent.
- Permissions combine with the `ModelAdmin` flags and hooks: `can_create =
  False` turns creating off for everyone, and `has_edit_permission(request,
  obj)` can refuse a single record (see "Custom rules" below).
- Changes take effect on the next request. They do not end sessions.

### What each grant allows

| Grant | API | Admin UI |
|---|---|---|
| `view` | list and retrieve; the choices of its `relation` list filters (ADR-0032 §3) | The model appears in the sidebar; its records are read-only ("Editing … is disabled."). |
| `edit` | implies `view`; `PATCH` | The edit form and Save. |
| `create` + `view` | `POST` returns the full record | "Add …"; after saving, the new record opens. |
| `create` without `view` | `POST` → `201` with a **minimal row**: the primary key and the submitted fields only (no labels, no server-generated values) | Nothing: the model is not listed, so creating is API-only. |
| `delete` + `view` | `DELETE` | A Delete button on the record page, with a confirmation listing the links it removes. |
| `delete` without `view` | `DELETE` → `204` when the record exists and the hook allows it, `404` when it does not exist, `403` when `has_delete_permission(obj)` refuses | Nothing: records cannot be reached. API-only. |
| no permission | `403` on every route of the model | The model is not listed. |

A model identity is not secret: a model the admin may not view answers
`403`, an unknown one `404`. A record that `has_view_permission(request, obj)`
refuses answers `404` on retrieve, edit, delete and link counts, like a
record that does not exist.

### Related models

An admin who may not `view` a model also loses access to it through other
models:

- foreign-key and many-to-many fields pointing to it show the **key instead
  of the label**, and are **read-only** for that admin (writing them is
  refused like any read-only field, so nobody can probe which keys exist);
- its choices (the dropdowns, and the pickers of `relation` list filters)
  answer `403`. The filters still work on keys: they compare a key the
  admin already sees;
- delete confirmations leave out its links. Deleting still removes them:
  deleting needs only the delete permission on the record's own model;
- related panels (`ModelAdmin.related`) of its children are absent. A panel
  never widens access: it lists children through the child model's own list
  (permission and `visible_rows` included), and a parent the admin cannot
  open answers `404`.

### Export

`ModelAdmin.can_export = True` adds the permission `"<identity>.export"`
(ADR-0022). Exporting needs it **and** `view`; `export` alone allows
nothing, and `view` alone does not allow exporting. An export holds only the
rows the admin can see (`visible_rows`), with labels following the rules
above, and each one is recorded in the audit log before the file is sent.
Grant it only to groups that may take the data out of the admin. Like any
extra permission, `"export"` can also be named as an action's `permission`.

### Files and the dashboard

Uploads and dashboard widgets add no permission of their own:

- **Uploading** a file (ADR-0023) needs `create` or `edit` on the model;
  saving it on a record is an ordinary create or edit, with every check.
  **Downloading** needs what opening the record needs: `view`, the
  `has_view_permission(request, obj)` hook and `visible_rows`. A record the
  admin cannot open answers `404` for its files too.
- **Dashboard widgets** (ADR-0024) appear only for admins who may view their
  model (`view` and `has_view_permission` without an object). Their numbers
  are computed within the model's `visible_rows`, so scoped admins see
  numbers of their own rows. Like list totals, they do not apply the
  per-object `has_view_permission(request, obj)` hook: use `visible_rows`
  to hide rows from widgets.

### Escalation rules

When users, groups or permissions are edited in the admin, FastStudio
refuses (`403`) any write by an admin who does not hold every permission
(`ALL`) if it would:

- change a superuser flag, or edit or delete an account that holds `ALL`;
- give anyone a codename the admin does not hold, from either side of a
  relationship: granting a permission to a user or a group, adding a user to
  a group, adding a group to a user, renaming a permission.

The check is deliberately conservative: adding a codename the admin lacks to
a group is refused even if every member already holds it. Only superusers
can hand out what they hold without limit. The last active superuser cannot
be deactivated, demoted or deleted, and nobody can do that to their own
account (`409`).

### Custom rules

The four `has_*_permission` hooks are async classmethods on your
`ModelAdmin`. Each defaults to the static flag **and** the permission;
call `super()` to keep that and add your own condition:

```python
from faststudio import ModelAdmin, has_perm


class ArticleAdmin(ModelAdmin, model=Article):
    extra_permissions = {"publish": "Publish articles"}

    @classmethod
    async def has_edit_permission(cls, request, obj=None) -> bool:
        if obj is not None and obj.published and not await has_perm(request, "articles.publish"):
            return False
        return await super().has_edit_permission(request, obj)
```

Object-level checks (`obj`) run on retrieve, edit and delete. **They do not
filter lists or choices**: to hide rows, use `visible_rows` (below). The one
exception is the choices endpoint's `value` lookup (the label of a selected
filter value): it applies the target's view hook, and a hidden row is `404`.

### Row-level visibility

`visible_rows` returns a SQL criterion selecting the rows an admin may see,
or `None` for every row:

```python
from faststudio import ModelAdmin
from faststudio.auth.permissions import current_admin, has_perm


class ArticleAdmin(ModelAdmin, model=Article):
    @classmethod
    async def visible_rows(cls, request):
        if await has_perm(request, "articles.publish"):
            return None  # editors-in-chief see everything
        return Article.owner_id == int(current_admin(request).id)
```

- It applies to every read: lists and their counts, choices, labels in other
  models, single records (`404` otherwise) and relation keys sent in writes
  (`422`, the same answer as a key that does not exist).
- Writes are checked by difference: keys a record already has are not
  re-checked, and links to rows the admin cannot see are kept when a
  many-to-many field is saved.
- A create or update that would leave the record outside the criterion (for
  example handing an article to another owner) is refused with
  `403 out_of_scope`. A hook that returns `None` (here: for publishers) is
  not checked.
- Only the model's own tables may appear at the top level of the criterion;
  rules about other tables go in `EXISTS` or `IN` subqueries. Anything else
  is a server error, never a guess; so is a non-boolean expression. Untyped
  raw SQL (`literal_column`, `text`-based functions) is accepted, so give it
  `type_=Boolean`. `current_admin(request).id` is a string:
  convert it for typed columns. `current_admin` works only during an admin
  API request (anywhere else it raises `ConfigurationError`).
- The hook runs once per request and model. Keep the criterion on indexed
  columns: it is part of every list query.
- When the criterion reads another model (for example "articles in folders I
  own"), give that model its own `visible_rows` too: editing the folder is
  not re-checked against the articles' scope.
- Some things can still hint at hidden rows: unique-constraint conflicts,
  the "related records still reference this record" refusal, and link counts
  on the delete confirmation. See threat model T9.

### Actions

Actions run your code on records an admin selects (ADR-0015):

```python
from faststudio import ModelAdmin
from faststudio.actions import ActionRefused, action


@action(label="Publish", permission="publish", confirm="Publish now? Readers will see it.")
async def publish(request, session, objects):
    if any(not article.body for article in objects):
        raise ActionRefused("Empty articles cannot be published.")
    for article in objects:
        article.published = True
    return f"{len(objects)} articles published."


class ArticleAdmin(ModelAdmin, model=Article):
    extra_permissions = {"publish": "Publish articles"}
    actions = (publish, "delete_selected")
```

- An action runs all or nothing: the admin needs view on the model and the
  action's permission (`edit`, `delete` or the codename); the selected records
  are loaded within `visible_rows` and locked in primary-key order; every
  record must pass `has_view_permission` (else `404`) and, for `edit` and
  `delete` actions, the matching object hook (else `403`); then your function
  runs in one transaction and the records are re-checked against
  `visible_rows` (`403 out_of_scope`).
- For a codename action (`permission="publish"`) no `has_edit_permission`
  runs: put per-record rules in the function and refuse with
  `ActionRefused`, which rolls everything back (`409 action_refused`).
- Messages are shown as plain text (at most 500 characters). `label` and
  `confirm` may be mappings per locale (see
  [configuration.md, "Localized text"](configuration.md#localized-text)).
- `"delete_selected"` reports `Deleted: <count>` in the request locale.
- In the admin UI, actions placed `"bulk"` or `"both"` appear in a menu
  above the list once its rows can be selected (the current page only, up to
  `max_action_keys` rows); `"row"` and `"both"` appear as buttons on a
  record's page. Destructive actions, and actions with a `confirm` text, ask
  before they run (the same `confirm` text for both placements, so word it
  for one record or many); a row action also asks when the page has unsaved
  changes, which it discards. The result is shown in a notification.
- `"delete_selected"` deletes each record exactly like the Delete button,
  including the account guard and the escalation rules. Custom actions are
  refused on the admin account, group and permission models.
- At most `max_action_keys` records per run (default `min(100, max_page_size)`).
- Your function must not commit: FastStudio commits after the visibility
  re-check, and a commit inside the function is refused (`500`). Rolling
  back discards everything the action did so far.
- Every row of a registered model the function adds or changes through the
  session is re-checked against that model's `visible_rows`, not only the
  selection, including rows whose many-to-many links change. Changes to admin
  account, group or permission rows (through any class mapped onto those
  tables), and any link through a permission
  association table (granting a permission or a group membership, from either
  side), are refused (`500`): those go through the account guard and the
  escalation rules only.
  This covers deletes too, also ORM `cascade="delete"`. These row checks
  follow ORM writes only: Core statements (`session.execute(update(...))`,
  `delete(...)`) and database-side `ON DELETE CASCADE` are not tracked by
  them. Links to protected accounts are watched per statement instead (see
  [Protected accounts](#protected-accounts)).
- Lost lock races are retried before your function runs (at most 5 attempts
  in about 2 seconds). Each wait is still bounded by the database:
  `innodb_lock_wait_timeout` on MySQL (50 s by default) and `lock_timeout` on
  PostgreSQL (unset by default).

## Audit log

The audit log records who changed what, when, and from what (ADR-0016).
`contrib.audit` stores events in your database and shows them in a
read-only "Audit log" page:

```python
from faststudio.contrib.audit import AuditModels, DatabaseAuditSink, audit_admin

audit = AuditModels(Base)  # table faststudio_audit_event; create it with your migrations
admin = Admin(app, engine=engine, auth_backend=backend, audit_log=DatabaseAuditSink(audit))
admin.register(audit_admin(audit))


class PatientAdmin(ModelAdmin, model=Patient):
    audit_redact = ("ssn", "diagnosis")  # recorded as "[redacted]"
```

- **Recorded:** creates, updates and deletes (`{field: [old, new]}`,
  many-to-many fields as `{"added": [...], "removed": [...]}`), each record
  an action ran on (`action:<name>`), password changes, sign-ins, failed
  sign-ins, sign-outs, "sign out everywhere", and the CLI commands that
  change accounts or permissions (`cli:<command>`, with the OS user and the
  hostname, which are claimed values). Reads are never recorded.
- **Values:** only the fields the admin exposes, in their API form.
  Excluded fields are never recorded; the auth backend's secret fields and
  `audit_redact` fields are `"[redacted]"`. One event's `changes` are cut to
  64 KiB (the largest values become `"[truncated]"`). A many-to-many field
  with more links than its `max_items` is recorded as `"[truncated]"` by
  actions and deletes, since a partial list would name wrong keys. Columns decrypted by a
  type decorator would be recorded in plain text: list them in
  `audit_redact`.
- **Fails closed for data:** the event is written in the change's own
  transaction. While the sink fails, every admin data change, and the CLI
  commands that record events, fail (`500`, rolled back). Monitor the
  `faststudio.audit` logger. To recover, fix the audit table first, or run
  the CLI with an app that does not set `audit_log`.
- **Fails open for sign-ins:** sign-in, failed sign-in, sign-out and "sign
  out everywhere" events use their own transaction; if the sink fails the
  error is logged and the request completes, so an audit outage never keeps
  sessions alive or locks admins out.
- **Failed sign-ins** name the targeted account (its id, and the
  username as typed) as the subject, never as the actor. The username typed for an unknown account is stored only with
  `DatabaseAuditSink(audit, record_unknown_usernames=True)`: people often
  type a password into the username field.
- **Who sees what:** the audit page needs every permission or
  `faststudio_audit_event.view`. A viewer sees only events of models they
  may view and, where `visible_rows` limits them, events of rows in their
  scope today (integer and string keys; events of scoped models with other
  key types are hidden). This shows a row's whole history, also from before
  it entered the viewer's scope. Failed sign-ins and events without a model
  need every permission. Without a permission backend every admin sees
  every event. Events cannot be created, edited or deleted in the admin;
  database administrators can still change them.
  - Object-level `has_view_permission(request, obj)` is not applied to the
    audit log: hide rows with `visible_rows`, which it follows.
  - Many-to-many keys in an event are those the acting admin could see. A
    viewer with a narrower scope on the target model can therefore see
    target keys (never their values or labels) that the record's own page
    hides from them, as with foreign-key values.
  - Record keys longer than 255 characters are stored empty, never cut (a
    cut key could match another record); only admins whom `visible_rows`
    does not limit see such events.
  - On MySQL, keys are compared as bytes: a key column in a character set
    other than `utf8mb4` can compare equal to a different key. Use
    `utf8mb4` key columns on scoped models.
  - Register one audit model per admin: two models whose `visible_rows`
    both use `visible_events` refer to each other and fail (`500`).
  - In your own audit model's `visible_rows`, call
    `visible_events(request, model_column=..., key_column=...)` with the
    model's mapped `model` and `key` attributes (or column expressions of
    them); `contrib.audit`'s `audit_admin()` does this for you.
- **Not attributed:** changes an action makes to records it was not run
  on, and changes made with Core statements (`update()`, `delete()`). Call
  the sink yourself for those.
- **Your own sink** implements `faststudio.audit.AuditSink`
  (`async record(session, event)`) and records into the session it is
  given: it must not commit or roll back (refused with `500`), and its rows
  must not use deferred constraints, which would fail at commit as a `409`.
  Optional members FastStudio looks for: `record_unknown_usernames = True`
  and `async prune(session, older_than) -> int` (for `pruneaudit`). Accept
  `action` values, `source` values and event fields you do not know: later
  versions may add them. `source` is an open set of at most 8 characters,
  the width of `faststudio_audit_event.source`. Sign-in events wait at most
  5 seconds for the sink. A sink cannot refuse a write: any exception it
  raises, `WriteRefused` included, fails the change with `500`.
- **What each event records** (frozen from 1.0, ADR-0030 §6):

  | `action` | `effect` | `changes` |
  |---|---|---|
  | `create`, `update`, `delete` | `created`, `updated`, `deleted` | the create, update or delete form above |
  | `action:<name>` | `updated`, `deleted` or none | the update or delete form, for each record the action ran on |
  | `cli:createadmin` | `created` | `{}` |
  | `cli:changepassword` | none | `{}` |
  | `cli:syncpermissions` | none | `deleted`: list of the codenames removed |
  | `cli:checkusers` | none | `repaired`: list of account ids |
  | `cli:pruneaudit` | none | `older_than`: ISO 8601 cutoff; `deleted`: count |
  | `cli:pruneuploads` | none | `older_than`; `deleted`: count |
  | `cli:clearsessions` | none | `deleted`: count |

  `deleted` is a list in one event and a count in the others: read
  `changes` keys per `action`.
- **Retention:** values are personal data. Delete old events with
  `faststudio pruneaudit --older-than DAYS`; it asks first (`--yes` skips
  the question) and records its own event.

## Passwords

Passwords are hashed with argon2id. New passwords set through FastStudio
(the HTTP endpoints and the CLI) must pass the backend's validators.
`DEFAULT_VALIDATORS` requires at least 12 characters, not similar to the
username or email, not only digits, and not one of 20 000 common passwords.
See [configuration.md, "Passwords"](configuration.md#passwords) to change
them.

**The bundled common-password list** is the 20 000 most frequent entries of
Dropbox zxcvbn's `data/passwords.txt`:

- source: <https://github.com/dropbox/zxcvbn>, commit
  `67c4ece9efc40c9d0a1d7d995b2b22a91be500c2`;
- licence: MIT (the zxcvbn repository's licence). zxcvbn credits Mark
  Burnett's 10M password corpus, reported as released to the public domain;
- it holds passwords only (no usernames or other personal data), and is
  rebuilt reproducibly by `scripts/build_common_passwords.py`.

The full provenance and licence text are in `faststudio/auth/data/NOTICE`
(shipped in the package) and `THIRD_PARTY_NOTICES`.

Where passwords are set:

| Who | How |
|---|---|
| the first superuser, any account from a terminal | `faststudio createadmin`, `faststudio changepassword USERNAME` (asked twice, interactively; never from arguments or environment variables) |
| a signed-in admin, their own | "Change password" in the header (needs the current password) |
| a superuser, someone else's | "Set password" on the user's page |

New `contrib.auth` users get an unusable password and cannot sign in until
one is set. Setting a password signs that account out everywhere. With
`ModelUserBackend` the HTTP password endpoints are off unless
`password_endpoints=True`, because there every admin holds every permission
and could reset any other admin's password.

## Sessions and sign-in protection

- **Sessions** are signed cookies, valid for `session_max_age` (8 hours by
  default) after sign-in. `session_idle_timeout` also ends them after a
  period without requests.
- **Sign out everywhere** (a header button) ends every session of the
  signed-in admin in every browser. `contrib.auth` supports it;
  `ModelUserBackend` needs `session_token_field`.
- Changing a password, deactivating an account or removing admin rights ends
  that account's sessions on their next request.
- **Login rate limiting:** 5 attempts per 15 minutes per client address and
  username, and per client address and matched account (so spellings the
  database treats as the same account share one budget); a successful
  sign-in resets both. Each client address also gets at most 30 attempts
  per 15 minutes across all usernames. Password changes count against the
  same budgets. The default limiter is in memory, per process:
  with several workers pass a shared `rate_limiter`.

Details: [configuration.md, "Sessions"](configuration.md#sessions).

### Server-side sessions

By default the session lives only in its signed cookie, so logout clears
the browser's copy but cannot end a copy taken from it. A session store
keeps sessions on the server (ADR-0017):

```python
from faststudio.contrib.sessions import DatabaseSessionStore, SessionModels

sessions = SessionModels(Base)  # table faststudio_session; create it with your migrations
admin = Admin(
    app,
    session_maker=session_maker,
    auth_backend=backend,
    session_store=DatabaseSessionStore(sessions, session_maker),
)
```

- **The cookie** then holds only a random 256-bit token, signed; the store
  keeps the token's SHA-256, so a leaked table or backup holds no usable
  cookie.
- **Ended on the server:** logout ends that session (also its copies),
  "sign out everywhere" every session of the account, a password change
  the account's other sessions (this browser gets a new session), and an
  admin setting another account's password every session of that account.
  Deactivation, CLI `changepassword` and other changes end sessions on
  their next request, as before. Signing in always starts a new session and
  ends the one the browser presented (no session fixation).
- **Stores:** `faststudio.sessions.InMemorySessionStore()` keeps sessions in
  one process: use it for development or a single worker only (FastStudio
  warns when it detects `uvicorn --workers`; pre-fork servers such as
  gunicorn are not detected). It caps sessions per account (20) and in all
  (10 000). `DatabaseSessionStore` is shared by every worker; run
  `faststudio clearsessions` now and then to delete expired rows.
- **Outages:** while the store cannot be reached, signed-in requests and
  sign-ins answer `503`. Logout still clears the browser's cookies, and
  answers `503` because the session could not be ended on the server.
  Steps after a change is saved are best-effort and logged (ADR-0030 §2):
  - "Sign out everywhere", a password change and an admin setting another
    account's password still succeed when the store fails after the
    change was saved. The account's sessions then end at their next
    request (its `auth_version` changed) instead of at once.
  - Your own password change answers `204` even when the new session
    could not be stored (from 0.8): the response ends this browser's
    session, and the admin page asks you to sign in with the new password.
  - A shared rate limiter that cannot reset the attempt counter after a
    successful sign-in or password change is logged without keys or
    usernames; the request still succeeds, and the counter expires on its
    own.
- **Settings:** a lower `session_max_age` or `session_idle_timeout` (or an
  idle timeout turned on) also applies to sessions that already exist.
- `DatabaseSessionStore` needs account ids and `auth_version` values of at
  most 255 characters.
- **Turning a store on signs everyone out once.** Turning it off makes old
  stateless cookies valid again until they expire: rotate
  `FASTSTUDIO_SECRET_KEY` when you do.
- Your own store implements `faststudio.sessions.SessionStore` and raises
  `StoreUnavailable` when its backend is unreachable. Its optional member
  `async clear_expired() -> int` (for `clearsessions`) is used when it is a
  coroutine function.

### `auth_version` in your own backend

The session cookie carries the account's `auth_version`, and a session
whose version no longer matches is refused. A custom `AuthBackend` must
change `auth_version` when the password changes and when
`rotate_session_token` runs. That is what ends an account's other sessions
when the session store fails after a password change, a set password or
"sign out everywhere", and it is the only thing that ends them without a
store. `ModelUserBackend` and `contrib.auth` do this. From 0.8, those three
endpoints compare `auth_version` before and after the change and log an
error on the `faststudio` logger when it did not change. Offering
`session_revocation` does not by itself change `auth_version`.

## Protected accounts

Shared accounts (a public demo's `viewer`, a kiosk account in an internal
deployment) must not have their password changed or their sessions ended
by whoever signs in with them. `protected_usernames` marks them (ADR-0031
§2):

```python
admin = Admin(
    app,
    engine=engine,
    auth_backend=DatabaseAuthBackend(auth, protected_usernames=("viewer",)),
)
```

`ModelUserBackend(User, protected_usernames=(...))` works the same way.
Names compare through NFKC and case folding; a bare string is refused.

**What is refused** (`409 protected_account`, nothing written), checked on
the server whatever the UI shows:

| Request | Refused when |
|---|---|
| update of an account (`PATCH .../items/{pk}`) | the account is protected: any field, the active and admin flags, its groups and direct permissions. Renaming it out of the list is refused too: the check reads the stored row |
| delete, and `delete_selected` | the account is protected; `delete_selected` refuses the whole request before anything is deleted |
| create, update or delete of **another** record | it adds or removes a many-to-many link to a protected account, from either side: a group's `users` field adding or removing it, deleting a group or a permission it is linked to |
| a custom action (`@action`) on another model | any `INSERT`, `UPDATE` or `DELETE` it issues through its session's connections on a link table (the association table of a many-to-many relationship to the account model, from either side) adds, removes or repoints a row of a protected account: relationship collections with or without a backref (for example `project.members.remove(viewer)`), deleting a linked record (also when the database removes the link rows: `ON DELETE CASCADE`, `SET NULL` or `SET DEFAULT` on the link table's foreign key), delete-orphan, association-class rows (whatever class or registry maps them, many-to-one relationships included), ORM-enabled and legacy bulk operations, and Core `insert()`, `update()` and `delete()`. The whole action is rolled back. A statement touching a link table or a table a link cascades from (as its target, in a `FROM`, a subquery or a `SET` key, or through an alias; matched by table name, case-insensitively and whatever the schema) is analysed only in plain form: one `INSERT`, `UPDATE` or `DELETE` on the registered `Table` itself, setting columns of that table only. Another `Table` object for a watched table (reflected into another `MetaData`, or declared twice) fails closed. Aliases, prefixes such as `OR REPLACE`, CTEs and other nested DML, multi-table `SET`, `INSERT ... FROM SELECT` and upserts fail closed with `500`, as do a SQL expression as a value, an account value left to a default or an `onupdate`, parameters given with a multi-row `VALUES`, and an account with a composite key. Other tables read in a plain statement's `WHERE` stay allowed. A parameter named after an account column is checked as well as a literal value, since it overrides the literal. An `INSERT` or `UPDATE` on a link or cascading table whose model declares SQLite `ON CONFLICT REPLACE` (`sqlite_on_conflict*="REPLACE"` on a constraint or column) fails closed, as it may delete rows. An `UPDATE` or `DELETE` on a link table that changes another number of rows than its pre-read matched (a volatile `WHERE` such as `random()`, or a `WHERE` join that repeats rows) fails closed where the driver reports a reliable row count. The pre-read uses the statement's `schema_translate_map`. |
| `POST .../items/{pk}/password` | the account is protected (after the permission, visibility and "not your own" checks) |
| `POST /auth/password` | the signed-in account is protected |
| `POST /auth/sign-out-everywhere` | the signed-in account is protected |

**What stays allowed:** signing in and signing out of the current session;
the CLI (`faststudio changepassword` is how an operator on the server
recovers a protected account); and editing the permissions of a group a
protected account belongs to. What a group grants is a permission question
(ADR-0011): give shared accounts no group permissions they should not use.
Refusing those edits would lock real administrators out of their own groups
in a mixed deployment.

**What is not followed:** in custom actions, textual SQL (`text()`,
`exec_driver_sql()`), statements run on another connection or engine than
the action's session, and what the database does beyond a link table's own
`ON DELETE` foreign keys: triggers, `ON UPDATE CASCADE`, cascades through
another table, and SQLite `ON CONFLICT REPLACE` present only in the
database's DDL, not declared in the SQLAlchemy model. Nor is a volatile
`WHERE` that matches as many other rows as its pre-read, a count the driver
does not report reliably (`RETURNING` on SQLite, `executemany` on drivers
without a reliable multi-row count), or a volatile `WHERE` on a `DELETE`
whose rows cascade to a link table. Keep link writes on the action's
session, as SQLAlchemy statements.

**What the SPA shows:** rows of protected accounts carry
`account_protected: true`, and the UI hides edit, delete, set-password and
selection for them with a "Protected account" badge. Signed in as a
protected account, `/meta` reports `change_password: false` and
`sign_out_everywhere: false`, so those header buttons are hidden and the
password page is not found. A list's "select the page" box skips protected
rows. A refusal the page could not foresee (it was loaded before the
account became protected, or a group's `users` field adds one) shows the
server's localized `protected_account` message, like other refusals.

### Protected accounts in your own backend

Protection is a member of the account guard. An `AccountGuard` may define
the optional

```python
async def protected_accounts(
    self, session: AsyncSession, account_ids: Collection[str]
) -> Collection[str]: ...
```

It receives account ids as strings (the form of `AuthenticatedUser.id`) and
returns the protected subset. FastStudio calls it once per check with every
id the request touches (a list page, the link keys of a write, a whole
`delete_selected` selection), never once per row, and raises the `409`
itself (`RefusalCode` stays closed). A successful write to an account row
asks twice: once to refuse, once for the response row's flag.

- Without the member, no account is protected (guards written for 1.0 keep
  working).
- It must be a coroutine function: anything else under that name fails
  startup with `ConfigurationError`.
- It fails closed: if it raises, or returns anything but a collection of
  `str` (a bare `str`, `None`, a list of integers, an iterator), the
  request fails with `500` and nothing is written. Only ids it returns, and
  that were asked about, count as protected, so return them in the
  spelling they were asked in.
- Once a guard can protect anyone, `/meta` calls it for every signed-in
  user, so a guard that raises makes the whole SPA answer `500` (it fails
  closed).

`FlagAccountGuard(..., protected=predicate)` implements it with a
synchronous predicate on the account row, called on rows loaded with
`WHERE pk IN (...)` (500 ids per query). It returns every id asked in a
spelling of a protected row's key (an upper-case UUID included); a loaded
row whose key matches none of the asked ids (a case-insensitive collation)
fails the request closed. The predicate must not do I/O or
trigger lazy loads. Both bundled backends build theirs from
`protected_usernames`.

## Command line

| Command | Does |
|---|---|
| `faststudio createadmin --app main:admin` | creates a superuser (`contrib.auth`) or an active admin (`ModelUserBackend`) |
| `faststudio changepassword USERNAME --app main:admin` | sets a new password and signs the account out everywhere |
| `faststudio syncpermissions --app main:admin [--dry-run] [--prune]` | creates missing permissions; `--prune` deletes stale ones after confirmation |
| `faststudio checkusers --app main:admin [--fix]` | `contrib.auth`: finds usernames whose normalized form drifted, and collisions |
| `faststudio pruneaudit --app main:admin --older-than DAYS` | deletes audit events older than DAYS days, after confirmation |
| `faststudio clearsessions --app main:admin` | deletes expired server-side sessions (`contrib.sessions`) |
| `faststudio pruneuploads --app main:admin --older-than DAYS` | deletes stored files no record references, after confirmation (`--dry-run` lists them); exit code 1 can follow a partial deletion |

Exit codes: 0 success, 1 refused or failed (nothing changed), 2 usage
error, 130 interrupted. Full reference:
[configuration.md, "Command line"](configuration.md#command-line-faststudio).

## Your own permission backend

A backend adds permissions by returning a `BackendCapabilities` from a
`faststudio_capabilities` property: `permissions` resolves a user to `ALL` or
a set of codenames, and `permission_schema` tells FastStudio where users,
groups and permissions are stored, so the escalation rules can check edits
to them. Without a schema, grants edited in the admin are not checked
(startup logs a warning); `syncpermissions` needs the schema too. The
other optional capabilities: `accounts` enables `createadmin`,
`changepassword`, the password endpoints and the per-account rate limit;
`session_revocation` enables "Sign out everywhere"; `username_audit`
enables `checkusers`. See
[configuration.md, "Permissions"](configuration.md#permissions) and
ADR-0011; `faststudio.contrib.auth` is a complete implementation that uses
only the public API.

The user, group and permission models of a `permission_schema`, and the
models an `AccountGuard` guards, need a single-column primary key.
Composite keys are supported elsewhere (ADR-0020), but these models are
refused at startup when their key spans several columns, and so is a
composite-key model whose key references two of them (an association class
over a user–group or other schema link that the schema does not declare).

**Your own `AccountGuard`:** `guards(model)` says which model holds the
admin accounts, and `check_model(model)` refuses other mappings of its
table at registration (a second class mapped onto the user table would
otherwise bypass the guard). If your `check_model` does nothing, only
`guards()` protects the accounts: register no other mapping of that table,
and keep custom actions off it (they are refused on guarded models).
