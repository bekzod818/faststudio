# ADR-0015: Bulk and row actions

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes); amended 2026-12-03 (M26,
  maintainer approval): `MetaResponse.max_action_keys`
- Date: 2026-12-02
- Builds on: ADR-0009, ADR-0011, ADR-0014. Plan: docs/plans/v0.3.md

## Context

Admins can create, edit and delete one record at a time. Common tasks such
as "publish these ten articles" or "deactivate these accounts" need an
operation that runs host code on a selection, under the same rules as
single writes: permission, visibility, the account guard and transactions.

## Decision

### Declaring actions

1. **The decorator.** A host decorates an async function:

   ```python
   from faststudio.actions import ActionRefused, action


   @action(label="Publish", permission="publish", confirm="Publish the selected articles?")
   async def publish(request, session, objects):
       if any(not article.body for article in objects):
           raise ActionRefused("Empty articles cannot be published.")
       for article in objects:
           article.published = True
       return f"{len(objects)} articles published."
   ```

   - **Arguments:** `label`, `permission`, `confirm=None`,
     `destructive=False` and `placement="bulk" | "row" | "both"` (default
     `"both"`).
   - **`permission`** is `edit`, `delete`, or an action codename from
     `extra_permissions`.
   - **The function** receives the request, the request's `AsyncSession`
     and the selected objects in primary-key order, and returns an optional
     message.
2. **Refusing with a message.** `faststudio.actions.ActionRefused(message)`
   refuses the whole action. Everything is rolled back, and the answer is
   `409` with the new error code `action_refused` and the message. The
   message follows the plain-text rules in point 9. Any other exception
   from the function is a `500`, logged without values.
3. **Registration.**
   - `ModelAdmin.actions = (publish, "delete_selected")` lists the actions.
   - Each entry must be an `@action` coroutine function or a built-in name.
   - Names are the function names. They must be unique, and a host
     function may not be named `delete_selected`.
   - The permission must be known.
4. **Built-in `"delete_selected"`** is opt-in. Each object goes through
   exactly the single-delete path:
   - the view and delete object hooks;
   - the dependents check (`409`);
   - link removal;
   - a `WriteIntent(action="delete")` for the account guard;
   - the escalation rules.

### The endpoint

5. **Route.** `POST /api/v1/models/{identity}/actions/{name}` with the body
   `{"pks": ["…", …]}`.
   - The body holds 1 to `max_action_keys` keys. This is a new `Admin`
     option whose default is `min(100, max_page_size)`. A configured value
     above `max_page_size` is a `ConfigurationError`.
   - Duplicate or malformed keys are `422`.
   - The route is in the protected router (`current_user`,
     `resolve_permissions`), so CSRF applies.
   - The response is `ActionResponse{message, count}`.

### Checks, all or nothing

6. **Order.**
   1. **Model level.** The model must be viewable (`viewable()`), so a
      codename alone cannot be used to probe keys blindly. Then:
      - `edit` and `delete` actions need `has_edit_permission(request)` or
        `has_delete_permission(request)`, the static flag plus the
        permission;
      - codename actions need `has_perm("<identity>.<codename>")`.

      Otherwise the answer is `403`.
   2. **Locking (B9).** Rows are loaded through `scoped()` (ADR-0014),
      ordered by primary key, with `SELECT … FOR UPDATE`.
      - SQLite has no row locks, so the database write lock is taken first
        with a no-op `UPDATE … WHERE pk IN (…) AND <criterion>`. The touch
        is limited to the scoped keys, so triggers never fire on rows the
        admin cannot see.
      - It keeps `touch_record_statement`'s handling of `onupdate` columns,
        which sets them to themselves.
      - With joined-table inheritance, it targets the base table.
      - `_lock_record` today targets an M2M link's `local_pk`, so M25 adds
        this generic touch for models without M2M fields.

      A missing key, or a key outside the scope, is `404`.
   3. **Object level.** `has_view_permission(request, obj)` runs on every
      row, and a refusal is `404`, the same as missing, as in
      `_require_visible`. Then the action's object hook runs on every row:
      - `has_edit_permission(request, obj)` for `edit`;
      - `has_delete_permission(request, obj)` for `delete`;
      - for codename actions, nothing more. The codename is the grant, and
        the function is trusted host code that decides what it changes.
        `has_edit_permission(obj)` does not run for them, so object rules
        for a codename action belong in the function, which refuses with
        `ActionRefused`. docs/auth.md says so.

      An edit or delete refusal is `403`, and nothing runs.
   4. **Run.** The function runs inside one `writing()` transaction.
      FastStudio then flushes and re-checks every affected row that still
      exists against the scope (ADR-0014 B1). Any failure rolls everything
      back.
   5. **Errors.** They map as for single writes: `409` for conflicts,
      `422` for data errors.

### Retries and safety

7. **Bounded retry (B9).** A deadlock or lock timeout while acquiring the
   locks (step 2) is retried, with the scoped load re-run in a fresh
   transaction. It uses the jittered backoff of the startup permission sync
   (`api/_startup_sync.py`: at most 5 attempts within about 2 seconds) and
   then answers `409`.
   - The bound applies to attempts, not to each lock wait. MySQL's
     `innodb_lock_wait_timeout` (default 50 s) and PostgreSQL's
     `lock_timeout` (unset by default) still decide how long one wait can
     take. This is documented.
   - Once the function has started, FastStudio never retries. A conflict
     then rolls back and answers `409`, so host side effects such as
     e-mails are never repeated by FastStudio.
8. **Guarded and schema models.** Custom actions are refused at
   registration on a model that the account guard guards (ADR-0009), or
   that belongs to the backend's `permission_schema` (users, groups,
   permissions). Arbitrary host code there would bypass the guard and the
   escalation rules (ADR-0011). Only `delete_selected` is allowed on those
   models, because it goes through both.
9. **Messages are plain text (B9).** The server:
   - removes control characters and Unicode format characters, including
     the bidirectional overrides U+202A–U+202E and U+2066–U+2069;
   - trims the message to 500 characters.

   The SPA renders it as text, never as HTML or Markdown.

### Contract and UI

10. **Contract (additive).**
    - `ModelMeta.actions: list[ActionMeta{name, label, placement, confirm,
      destructive}]` lists only the actions the admin may run at model
      level. The SPA ignores unknown `placement` values.
    - `ActionRequest` and `ActionResponse` are new.
    - `MetaResponse.max_action_keys` (amendment, M26) carries
      `Admin(max_action_keys=...)`, so the SPA can limit its selection to
      it (§11).
    - `ErrorCode` gains `action_refused`.
11. **UI.**
    - **Selection:** row selection appears in the list only when the model
      has a bulk action. It is limited to the current page and to
      `max_action_keys` rows.
    - **Running:** an action menu in the toolbar; a confirmation dialog
      (always for `destructive`, otherwise when `confirm` is set); a toast
      with the message, rendered as text.
    - **Row actions** appear on the record page.
    - **After a run,** the list, choices and links queries are invalidated.

## Alternatives considered

- **"Select all matching the filter".** It needs a server-side query that
  re-applies the visibility rules, with a limit. Deferred.
- **Retrying the whole action on deadlock.** Host side effects would be
  repeated.
- **Allowing custom actions on account models with a warning.** A single
  action could demote the last superuser or grant `ALL`.
- **Codename actions that also require `edit`.** The point of a codename
  such as `publish` is to grant exactly that operation.

## Consequences

- **Public names:**
  - `faststudio.actions` (`action`, `ActionRefused`);
  - `ModelAdmin.actions` and the built-in name `"delete_selected"`;
  - `Admin(max_action_keys=…)`;
  - the action route;
  - `ActionMeta`, `ActionRequest`, `ActionResponse` and `action_refused`.
- **Auditing:** actions are audited per object (ADR-0016).
- **Tests:**
  - the 403/404 matrix and the route-enumeration test gain the action
    route, including rows hidden by the view hook (`404`) and a missing
    model view (`403`);
  - all-or-nothing behaviour for a refused hook, for `ActionRefused` and
    for a scope escape;
  - lock order and the retry on PostgreSQL and MySQL;
  - SQLite locking;
  - `delete_selected` runs the guard and the escalation rules;
  - registration refusals;
  - message sanitizing (vitest and pytest).
