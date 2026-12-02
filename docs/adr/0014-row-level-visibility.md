# ADR-0014: Row-level visibility (`visible_rows`)

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Refines: ADR-0011. Plan: docs/plans/v0.3.md

## Context

ADR-0011 added model-level permissions and object-level hooks
(`has_view_permission(request, obj)` and friends). The object hooks run on
retrieve, edit and delete only; lists, counts, choices and labels are
filtered by model-level permission alone (docs/auth.md, "Custom rules").
A host that wants "editors see only their own articles" can refuse a single
record, but the record still appears in the list, the count, the FK
dropdowns and the labels of other records.

Every read of a registered model goes through a small set of statements:
the list page and its count (`query/_list.py`), choices, FK and M2M labels,
`load_or_404` (retrieve, links, update, delete, set-password) and the
write-side existence checks for FK and M2M targets (`api/write.py`).

## Decision

1. **The hook.** `ModelAdmin.visible_rows(request) -> ColumnElement[bool] | None`
   is an async classmethod. The default returns `None`, which means every
   row. It returns a SQL criterion, not a statement, so a host cannot change
   the selected columns or join rows in. Rules about related tables use
   `EXISTS` or `IN (subquery)`.
   - It is called at most once per request and model, and the result is
     cached on the request like `viewable()` (`api/_authz.py`).
   - It is validated at registration like the other hooks (an async
     classmethod).
2. **`current_admin(request) -> AuthenticatedUser`** becomes public in
   `faststudio.auth.permissions`, next to `has_perm`. Owner rules need the
   signed-in admin's id, and hooks cannot get it today.
3. **One helper applies it everywhere.** `scoped(registered, request)`
   returns the criterion (or `true()`), and every row read uses it:
   - **List page and count.** Both statements share `where`.
   - **Choices.** The *target* model's hook applies.
   - **FK and M2M labels.** A target row outside the scope is labelled with
     its raw key, exactly like a target model the admin may not view (A1).
   - **Single records.** `load_or_404` becomes
     `select(model).where(pk == key, criterion)` instead of `session.get`.
     A row outside the scope is `404` on retrieve, links, update, delete and
     set-password, indistinguishable from a missing row.
   - **Write-side existence checks.** An FK or M2M key that points to a row
     outside the target's scope is `422 foreign_key`, the same answer as a
     key that does not exist. This leaves no existence oracle.
   - **Action targets** (ADR-0015).
   - `has_view_permission(request, obj)` still runs after the scope check.
4. **Writes may not leave the scope (B1).**
   - After a create or update, and after an action has run, the row is
     checked against the acting admin's scope inside the same transaction,
     after the flush and before commit:
     `select(exists().where(pk == key, criterion))`.
   - This includes M2M link writes, because a criterion may depend on
     links.
   - If the row is no longer visible, the transaction is rolled back and
     the response is `403` with the new error code `out_of_scope`. This
     stops an admin from handing a row to another owner by editing the
     scoped column, and from creating rows they could not see.
   - When `visible_rows` returns `None` for the acting admin (typically a
     superuser), there is no check. Superusers are exempt only in that
     case: a hook that also scopes superusers is enforced for them too.
   - Deletes are not re-checked; the row no longer exists.
5. **Not filtered.**
   - Link counts on the delete confirmation keep counting association rows.
     They already leave out models the admin may not view; this is
     documented.
   - Internal reads keep reading every row: escalation checks, the account
     guard, permission sync and the CLI.

## Alternatives considered

- **A hook that returns a whole `Select` (Django's `get_queryset`).** A
  statement can change columns, add joins that duplicate rows, or drop the
  PK. Every call site would have to re-validate the shape. A criterion
  composes with the existing statements unchanged.
- **Filtering only lists.** Choices, labels and existence checks would
  still reveal hidden rows, and an admin could link to rows they cannot
  see.
- **No re-check after writes (B1).** An admin with `edit` could move rows
  out of their own scope into someone else's, or create rows owned by
  another admin.

## Consequences

- Row-level rules finally apply to lists and dropdowns, and docs/auth.md,
  docs/api-contract.md and threat-model T9 drop "do not filter lists or
  choices".
- A host whose hook depends on a column the admin can edit gets
  `403 out_of_scope` on writes that would leave the scope. This is new
  behaviour only for hosts that opt in.
- A slow criterion slows every list. The docs recommend indexed columns,
  and the query-budget tests keep the number of statements unchanged.
- **Public names:** `ModelAdmin.visible_rows`, `current_admin`, and the
  `ErrorCode` value `out_of_scope` (additive; `schema_version` stays "1").
- **Tests:**
  - one test per read path (list, count, choices, FK and M2M labels,
    retrieve, links, update, delete, set-password, FK and M2M write
    targets);
  - B1 tests for create, update, M2M writes and actions;
  - a test that `session.get(` and `select(<registered model>)` appear in
    the API layer only inside `scoped()` callers.
