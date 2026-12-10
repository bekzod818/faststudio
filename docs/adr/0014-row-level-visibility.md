# ADR-0014: Row-level visibility (`visible_rows`)

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes)
- Date: 2026-12-02
- Refines: ADR-0011. Plan: docs/plans/v0.3.md

## Context

ADR-0011 added model-level permissions and object-level hooks
(`has_view_permission(request, obj)` and friends). The object hooks run on
retrieve, edit and delete only. Lists, counts, choices and labels are
filtered by model-level permission alone (docs/auth.md, "Custom rules").

A host that wants "editors see only their own articles" can refuse a single
record, but the record still appears in the list, in the count, in FK
dropdowns and in the labels of other records.

Every read of a registered model goes through a small set of statement
builders in `query/` and in `api/write.py`:
- the list page and its count;
- choices;
- FK and M2M labels;
- `load_or_404`, used by retrieve, links, update, delete and set-password;
- the write-side existence checks for FK and M2M targets.

## Decision

### The hook

1. **`ModelAdmin.visible_rows(request) -> ColumnElement[bool] | None`** is
   an async classmethod. It is validated at registration like the other
   hooks. The default returns `None`, meaning every row.
   - **It returns a SQL criterion, not a statement**, so a host cannot
     change the selected columns or join extra rows in.
   - **Only the mapper's own tables (`mapper.tables`, which includes
     joined-table inheritance) may appear at the top level.** Rules about
     related tables go inside `EXISTS` or `IN (subquery)`. The check uses
     the public `select(pk).where(criterion).get_final_froms()`.
   - **The result is validated on every call.**
     - Anything other than `None` or a `ColumnElement` raises `TypeError`,
       which answers `500` and fails closed. Python `True` and `False` are
       never coerced.
     - A criterion whose top-level FROM list contains any other table is
       refused the same way. An uncorrelated `Team.owner_id == me` would
       otherwise become a cartesian filter that exposes rows.
   - **Caching:** it is called at most once per request and model, and the
     result is cached on the request.
2. **`current_admin(request) -> AuthenticatedUser`** becomes public in
   `faststudio.auth.permissions`, next to `has_perm`.
   - `current_user` stores the resolved user on the request, and
     `current_admin` reads it.
   - Outside an admin request it raises `ConfigurationError`, like
     `has_perm`.
   - `AuthenticatedUser.id` is a `str`, so owner rules convert it, for
     example `Article.owner_id == int(current_admin(request).id)`.

### Applying it

3. **Every row-reading statement builder takes a required `criterion`.**
   `scoped(registered, request)` returns the model's criterion, or `true()`.
   Every API read passes it:
   - **List page and count.** Both statements share `where`.
   - **Choices.** The *target* model's criterion applies.
   - **FK and M2M labels.** A target row outside the scope is labelled with
     its raw key, exactly like a target model the admin may not view (A1).
   - **Single records.** `load_or_404` becomes
     `select(model).where(pk == key, criterion)` instead of `session.get`.
     A row outside the scope is `404` on retrieve, links, update, delete
     and set-password, the same as a missing row.
   - **Write-side existence checks** (see point 4).
   - **Action targets** (ADR-0015).

   `has_view_permission(request, obj)` still runs after the scope check.

   **Structural test.** Every builder in `query/` that reads rows of a
   registered model must take the `criterion` parameter, except those on an
   explicit allowlist: internal reads such as escalation, the account guard,
   permission sync and the CLI. The API layer must not call `session.get`
   on a registered model.
4. **FK and M2M writes are checked by difference.**
   - Only *added* M2M keys and *changed* FK values are checked against the
     target's scope. The check runs after `_current_links` has taken the
     record lock. A key outside the scope is `422 foreign_key`, the same as
     a key that does not exist.
   - Keys that are already linked, or an FK value that is unchanged, are
     not re-checked. Hidden targets are shown by raw key, so the SPA sends
     them back, and an edit must not fail because a target has since left
     the scope.
   - **Links to targets outside the scope are kept.** Replace semantics
     would otherwise remove links the admin cannot see, so a write that
     omits them leaves them in place. Such an admin cannot remove a hidden
     link by editing the field. Deleting the record still removes all of its
     links, hidden ones included (ADR-0010); T9 lists this.

### Writes may not leave the scope (B1)

5. **The re-check.** After a create or update, and after an action, every
   affected row is checked against the acting admin's scope, inside the
   same transaction, after the flush and before commit:
   `select(exists().where(pk == key, criterion))`.
   - **Affected rows:** the written row, plus, for M2M writes, the
     counterpart rows of added and removed links, because a criterion may
     depend on links. This covers writes made from the reverse side of a
     relationship.
   - **On failure:** the transaction is rolled back and the answer is `403`
     with the new error code `out_of_scope`. This stops an admin from
     handing a row to another owner by editing the scoped column, and from
     creating rows they could not see.
   - **Creates without view:** B1 applies even when the admin may create
     but not view the model. Hosts must therefore write criteria that do
     not depend on the model-level view permission.
   - **Superusers:** there is no check when `visible_rows` returns `None`
     for the acting admin, typically a superuser. Superusers are exempt only
     in that case; a hook that also scopes superusers is enforced for them.
   - **Deletes** are not re-checked, because the row no longer exists.
6. **Residual disclosure, documented in threat model T9.** These do not
   claim "no oracle". The following can still reveal rows outside the
   scope:
   - **unique-constraint or primary-key conflicts:** `409` on create or
     update when keys are natural or supplied by the client;
   - **the delete dependents check:** `409` when hidden rows reference the
     record;
   - **delete-confirmation link counts:** these count association rows,
     including links to hidden rows. Models the admin may not view are
     left out, as today;
   - **account-guard conflicts**, such as the last-superuser `409`;
   - **timing**, because a costly criterion only runs when the key exists;
   - **B1 itself:** a writer can probe whatever tables the criterion reads.
7. **Internal reads are not filtered:** escalation checks, the account
   guard, permission sync and the CLI keep seeing every row.

## Alternatives considered

- **A hook that returns a whole `Select`, like Django's `get_queryset`.** A
  statement can change the columns, add joins that duplicate rows, or drop
  the primary key, so every call site would have to re-validate its shape.
  A criterion composes with the existing statements unchanged.
- **Filtering only lists.** Choices, labels and existence checks would still
  reveal hidden rows, and admins could link to rows they cannot see.
- **No re-check after writes (B1).** An admin with `edit` could move rows
  out of their own scope into someone else's, or create rows owned by
  another admin.
- **Replace semantics for M2M including hidden links.** Saving a form would
  silently delete links the admin never saw.

## Consequences

- Row-level rules now apply to lists and dropdowns. docs/auth.md,
  docs/api-contract.md and threat model T9 drop "do not filter lists or
  choices" and list the residual disclosure from point 6.
- A host whose criterion depends on a column the admin can edit gets
  `403 out_of_scope` on writes that would leave the scope. This is new
  behaviour only for hosts that opt in.
- A slow criterion slows every list. The docs recommend indexed columns, and
  the query-budget tests keep the number of statements unchanged.
- **Public names:** `ModelAdmin.visible_rows`, `current_admin`, and the
  `ErrorCode` value `out_of_scope` (additive; `schema_version` stays `"1"`).
- **Tests:**
  - one test per read path: list, count, choices, FK and M2M labels,
    retrieve, links, update, delete, set-password, and FK and M2M write
    targets;
  - diff-based M2M checks, including kept hidden links;
  - B1 for create, update, M2M from both sides, and actions;
  - result validation: wrong types and a foreign top-level table;
  - the structural test from point 3.

## Implementation notes (M24, 2026-12-02)

- **v0.2 behaviour is unchanged without a hook.** Every sent FK value and
  M2M key is still checked for existence, as in v0.2. The target's
  criterion is added only for new or changed values. Links to hidden targets
  are kept, and the account guard's `WriteIntent.changes` lists the keys the
  field will hold, kept links included. Without a criterion, the write path
  runs the same queries as before.
- **The hook's result must be a boolean expression.** A non-boolean column
  such as `Doc.level` is refused like any other wrong type, because SQLite
  would treat it as a truthy filter.
- **Statement builders.** `record_statement` and `keys_in_scope_statement`
  (`query/_list.py`) build the scoped single-record load and the B1
  re-check. A structural test (`tests/unit/test_visibility_structure.py`)
  pins three things: the builders' `criterion` parameter, the absence of
  identity-map loads in `api/`, and the list of API modules allowed to build
  inline selects (internal reads only).
- **Known limits, documented in T9:**
  - plain-value foreign keys (non-primary-key or composite targets) are not
    checked or scoped; ADR-0020 keeps foreign keys to composite-key models
    plain values, so this limit still applies to them;
  - edits to a model that another model's criterion reads are not
    re-checked against that other model.
- **Accepted edge cases (low impact, fail closed or stale-only):**
  - The "unchanged FK value" comparison uses the record as loaded before the
    write lock. A concurrent change of that FK can let a stale PATCH put back
    the previous value.
  - The B1 re-check compares primary keys as Python values. A database that
    returns a key in another form (for example a case-insensitive collation)
    refuses the write with `403 out_of_scope` rather than allowing it.

## Cross-references (v0.4)

- **Composite keys (ADR-0020).** `keys_in_scope_statement` and the B1
  re-check compare whole keys (a row-value `IN` for composite keys,
  unchanged for single-column keys). The audit's scoped visibility renders
  each in-scope row's composite key in its canonical wire form in SQL and
  compares it byte for byte with the stored key; a model with a key part
  whose type has no SQL wire form there (as for single keys) keeps its
  events hidden from scoped admins (fail closed).
- **Related panels (ADR-0021).** Children are read through the child's own
  scoped list with `fk == parent key` added; the parent is loaded through
  its own `visible_rows`, so a hidden parent is `404`.
- **Export (ADR-0022).** The exported rows are the scoped list's rows, and
  foreign-key labels in the file follow the target model's `visible_rows`
  (a hidden target shows its key only).
