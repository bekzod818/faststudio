# ADR-0015: Bulk and row actions

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Builds on: ADR-0009, ADR-0011, ADR-0014. Plan: docs/plans/v0.3.md

## Context

Admins can create, edit and delete one record at a time. Common tasks such
as "publish these ten articles" or "deactivate these accounts" need an
operation that runs host code on a selection, under the same permission,
visibility, guard and transaction rules as single writes.

## Decision

1. **Declaring actions.** A host decorates an async function:

   ```python
   from faststudio.actions import action


   @action(label="Publish", permission="publish", confirm="Publish the selected articles?")
   async def publish(request, session, objects):
       for article in objects:
           article.published = True
       return f"{len(objects)} articles published."
   ```

   - The decorator takes `label`, `permission`, `confirm=None`,
     `destructive=False` and `scope="bulk" | "row" | "both"` (default
     `"both"`).
   - `permission` is one of `edit`, `delete` or a codename action from
     `extra_permissions`.
   - The function receives the request, the request's `AsyncSession` and
     the selected objects, in primary-key order. It returns an optional
     message.
   - `ModelAdmin.actions = (publish, "delete_selected")` lists them. At
     registration FastStudio checks that each entry is an `@action`
     coroutine function or a built-in name, that names (the function name)
     are unique, and that the permission is known.
2. **Built-in `"delete_selected"`** (opt-in). Each object goes through
   exactly the single-delete path:
   - the delete object hook;
   - the dependents check (`409`);
   - link removal;
   - a `WriteIntent(action="delete")` for the account guard;
   - the escalation rules.
3. **Endpoint.** `POST /api/v1/models/{identity}/actions/{name}`, with the
   body `{"pks": ["…", …]}` (1 to `max_page_size` keys).
   - Duplicate or malformed keys give `422`.
   - The route is in the protected router (`current_user`,
     `resolve_permissions`), so CSRF applies.
   - The response is `ActionResponse{message, count}`.
4. **Checks, all or nothing.**
   1. The model-level permission for the action. Otherwise `403`.
   2. **Locking (B9).** Rows are loaded through `scoped()` (ADR-0014) with
      `SELECT … FOR UPDATE`, ordered by primary key, as M2M writes and
      ADR-0009 lock rows. A key that is missing or outside the scope gives
      `404`.
   3. The object hook for the action's permission runs on every row
      (`has_edit_permission` or `has_delete_permission`, and
      `has_edit_permission` for extra codenames). Any refusal gives `403`
      and nothing runs.
   4. The function runs inside one `writing()` transaction. FastStudio
      then flushes and re-checks every selected row that still exists
      against the scope (ADR-0014 B1). If any check fails, everything is
      rolled back.
   5. Errors map as for single writes (`409` conflicts, `422` data
      errors).
5. **Bounded retry (B9).** A deadlock or lock timeout while acquiring the
   row locks (step 2) is retried with the jittered backoff already used by
   the startup permission sync (`api/_startup_sync.py`: at most 5 attempts
   within about 2 seconds), then answers `409`. Once the host function has
   started, FastStudio never retries: a conflict then rolls back and
   answers `409`, so host side effects such as e-mails are never repeated
   by FastStudio.
6. **Safety.**
   - Custom actions are refused at registration on a model that the
     account guard guards (ADR-0009), or that belongs to the backend's
     `permission_schema` (users, groups, permissions). Arbitrary host code
     there would bypass the guard and the escalation rules (ADR-0011).
   - Only `delete_selected` is allowed on those models, because it goes
     through both.
7. **Messages are plain text (B9).** The server trims a message to 500
   characters and removes control characters. The SPA renders it as text,
   never as HTML or Markdown.
8. **Contract (additive).**
   - `ModelMeta.actions: list[ActionMeta{name, label, scope, confirm,
     destructive}]`, containing only the actions the admin may run.
   - `ActionRequest` and `ActionResponse` are added to the exported
     contract.
9. **UI.**
   - Row selection appears in the list only when the model has a bulk
     action; selection is limited to the current page.
   - An action menu in the toolbar, a confirmation dialog (always for
     `destructive`, otherwise when `confirm` is set), and a toast with the
     message.
   - Row actions appear on the record page.
   - List, choices and links queries are invalidated after a run.

## Alternatives considered

- **"Select all matching the filter".** It needs a server-side query
  re-run with the visibility rules and a limit; deferred. A page holds at
  most `max_page_size` rows.
- **Retrying the whole action on deadlock.** It would repeat host side
  effects.
- **Allowing custom actions on account models with a warning.** A single
  action could demote the last superuser or grant `ALL`.

## Consequences

- **Public names:** `faststudio.actions.action`, `ModelAdmin.actions`, the
  built-in name `"delete_selected"`, the action route, and `ActionMeta`,
  `ActionRequest` and `ActionResponse`.
- Actions are audited per object (ADR-0016).
- **Tests:**
  - the 403 matrix and the route-enumeration test gain the action route;
  - all-or-nothing behaviour for a refused hook and for a scope escape;
  - lock order and the retry on PostgreSQL and MySQL;
  - `delete_selected` runs the guard and the escalation rules;
  - registration refusals on guarded and schema models;
  - the message is shown as text (vitest).
