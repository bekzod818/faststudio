# ADR-0016: Audit log

- Status: Proposed (2026-12-02; plan approved for M23 with amendments
  B1–B10, ADR pending architect review and maintainer approval)
- Date: 2026-12-02
- Builds on: ADR-0011, ADR-0012, ADR-0014, ADR-0015. Plan: docs/plans/v0.3.md

## Context

FastStudio logs failures but not successful changes (threat model: "No
audit log"). Teams need to answer "who changed this, when, and from what".
The record must not become a second copy of secrets, must not leak data to
admins who cannot see it, and must not let a change happen unrecorded.

## Decision

### Events and the sink

1. **A core protocol.** `faststudio.audit.AuditSink` has one method:
   `async def record(self, session: AsyncSession, event: AuditEvent) -> None`.
   It is configured with `Admin(audit_log=sink)`; the default `None` keeps
   0.2 behaviour.
2. **`AuditEvent`** is a frozen, keyword-only dataclass:
   - `occurred_at` (UTC);
   - `source`: `"http"` or `"cli"`;
   - `actor_id` and `actor_label` (the admin's id and username; for the
     CLI, `None` and the OS user);
   - `client`: the client address for HTTP, the hostname for the CLI (B7);
   - `action`: one of `create`, `update`, `delete`, `action:<name>`,
     `set_password`, `sign_out_everywhere`, `login`, `login_failed`,
     `logout`, `cli:<command>`;
   - `model` (identity) and `key` (wire form), or `None`;
   - `changes`: `{field: [old, new]}`, with M2M fields as
     `{"added": […], "removed": […]}`.
3. **Redaction.** These fields are always stored as `"[redacted]"`:
   - fields in `ModelAdmin.exclude`;
   - the backend's secret fields (password hash, session token);
   - fields in the new `ModelAdmin.audit_redact`.

   Values use the API wire form (`encode_value`). An event's `changes` are
   capped at 64 KiB: larger values are cut and marked `"[truncated]"`.

### Data events fail closed

4. **Data events fail closed.** Writes call the sink inside `writing()`,
   after the post-write check and before commit, in the same session.
   - If the sink raises, the change is rolled back and the answer is
     `500`. The log line names the sink failure, never values.
   - A change is therefore never committed without its event.
   - This covers create, update, delete (with M2M), set-password, sign out
     everywhere, and each object of an action.
5. **Actions (B6).**
   - After the host function returns and before the flush, FastStudio reads
     each selected object's attribute history (SQLAlchemy's
     `inspect(obj).attrs[...].history`, the session's dirty state) and
     records one event per object: `update` changes, or `delete` for
     objects marked deleted.
   - Changes the function makes to other objects, or through Core
     statements, are not attributed. docs/auth.md says so; hosts can call
     the sink themselves for those.
6. **CLI events (B7).**
   - `createadmin`, `changepassword`, `syncpermissions --prune` and
     `checkusers --fix` record events in their transaction, with
     `source="cli"`.
   - The OS user comes from `getpass.getuser()`, `"unknown"` if it fails.
     The hostname comes from `socket.gethostname()`.

### Authentication events fail open (B5)

7. **The events.** `login` (success), `login_failed` and `logout`.
   - A failure records only the submitted username, truncated to 150
     characters, never the password.
   - Attempts refused by the rate limiter are not recorded one by one;
     they are already logged.
8. **Why they fail open.** They are written in their own short
   transaction. If the sink fails, the sign-in or sign-out still completes
   and an error is logged without values.
   - **Logout must never be blocked.** Refusing to end a session because an
     audit table is down would keep sessions alive.
   - **Failing closed on login adds little.** With the sink down, every
     data write already fails closed, so an attacker who signs in during
     the outage cannot change anything unrecorded. Reads are not audited
     in either case.
   - **Failed-login events are attacker-triggered.** Making them fail
     closed would turn an audit outage into a lockout for everyone.

### Storage and viewing: `contrib.audit`

9. **`AuditModels(Base)`** declares one table on the host's `Base` (default
   name `faststudio_audit_event`), with indexes on time, on (model, key)
   and on actor. FastStudio never creates it.
   - `DatabaseAuditSink(models)` writes rows through the given session.
   - `contrib.audit` uses only public API.
10. **A read-only admin, "Audit log", is registered.**
    - `can_create`, `can_edit` and `can_delete` are False, the registry
      refuses to turn them on for this model, and it has no actions.
    - Viewing needs `ALL` (superuser) or `faststudio_audit_event.view`.
11. **Confidentiality (B2).** The audit admin's `visible_rows` (ADR-0014)
    narrows what a viewer sees:
    - only events whose `model` the viewer may view (model-level
      permission);
    - for a model whose own `visible_rows` scopes the viewer, only events
      whose `key` is in that scope today. Events for rows outside it,
      including deleted rows, are **hidden**, not shown redacted. This is
      the maintainer's choice: hiding reveals neither values nor that the
      row existed;
    - `login_failed` events and events without a model only for `ALL`;
    - `login` and `logout` events with the user model's view permission
      and scope.
    A holder of `ALL` whose scopes are all `None` sees everything.
12. **Retention.** `faststudio pruneaudit --older-than DAYS` deletes older
    events. It prompts, `--yes` skips the prompt, and it records its own
    `cli:pruneaudit` event.

## Alternatives considered

- **A logging-only sink.** It is easy, but the event cannot be committed
  in the same transaction, so a change could happen unrecorded.
- **Field names without values.** Less useful for investigations; the
  maintainer chose values with redaction.
- **Showing hidden events redacted (B2).** Reveals that a row exists and
  when it changed.
- **Auth events fail closed.** See point 8.

## Consequences

- **Public names:**
  - `faststudio.audit` (`AuditSink`, `AuditEvent`);
  - `Admin(audit_log=…)`;
  - `ModelAdmin.audit_redact`;
  - `faststudio.contrib.audit` (`AuditModels`, `DatabaseAuditSink`);
  - the `pruneaudit` command.
- **Availability.** With the audit log on, a broken audit table stops all
  admin writes. This is documented with a monitoring note.
- **Privacy.** Stored values are personal data. Hosts should redact more
  and prune. The threat model gains **T10**: privacy, tampering (no write
  path through the admin, though database administrators can edit) and
  availability.
- **Tests:**
  - a failing sink rolls back each write path;
  - redaction for each source of secrets, and the 64 KiB cap;
  - the audit model has no write route;
  - B2: a viewer with `audit.view` cannot see events of a model they may
    not view, or of rows outside their scope;
  - auth events fail open; CLI events carry the OS user and hostname;
  - Alembic autogenerate sees the table.
