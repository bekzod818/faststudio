# ADR-0016: Audit log

- Status: Accepted (2026-12-02, maintainer approval of PR #37, with
  amendments B1–B10 and the M23 review changes); amended 2026-12-03 (M27,
  maintainer approval): `visible_events` is async, and the read-only admin
  factory is `faststudio.contrib.audit.audit_admin`
- Date: 2026-12-02
- Builds on: ADR-0011, ADR-0012, ADR-0014, ADR-0015. Plan: docs/plans/v0.3.md

## Context

FastStudio logs failures, but not successful changes (threat model: "No
audit log"). Teams need to answer "who changed this, when, and from what".

The record has three constraints:
- it must not become a second copy of secrets;
- it must not leak data to admins who cannot see that data;
- it must not let a data change happen unrecorded.

## Decision

### Events and the sink

1. **A core protocol.** `faststudio.audit.AuditSink` has one method:
   `async def record(self, session: AsyncSession, event: AuditEvent) -> None`.
   It is configured with `Admin(audit_log=sink)`. The default `None` keeps
   0.2 behaviour.
2. **`AuditEvent`** is a frozen, keyword-only dataclass with these fields:
   - `occurred_at`: an aware UTC datetime.
   - `source`: `"http"` or `"cli"`.
   - `actor_id: str | None` and `actor_label: str`.
     - HTTP: the admin's id and username.
     - CLI: `None` and the OS user (B7). The OS user comes from
       `getpass.getuser()`, which reads `LOGNAME` or `USER`. It is a
       claimed value, and `"unknown"` when it cannot be read.
   - `client: str | None`: the client address for HTTP, the hostname
     (`socket.gethostname()`) for the CLI (B7).
   - `action`: one of `create`, `update`, `delete`, `action:<name>`,
     `set_password`, `change_password`, `sign_out_everywhere`, `login`,
     `login_failed`, `logout`, or `cli:<command>`.
   - `effect: "created" | "updated" | "deleted" | None`, the effect on the
     row. Actions need it, because one `action:<name>` can update some rows
     and delete others.
   - `subject_id: str | None` and `subject_label: str | None`: the account
     an authentication event is about, when that is not the actor. For
     `login_failed` the actor fields are `None`/`"[anonymous]"` and the
     subject fields name the targeted account, so the actor index never
     attributes an attacker's attempts to the victim.
   - `submitted_username: str | None`: only for `login_failed` with an
     unknown name, and only when the sink opts in (point 7).
   - `model` (identity) and `key` (wire form), or `None`.
   - `changes: Mapping[str, object]`:
     - `update`: `{field: [old, new]}` for fields that changed;
     - `create`: `{field: [None, new]}`;
     - `delete`: `{field: [old, None]}`;
     - M2M fields: `{"added": […], "removed": […]}`;
     - `set_password`, `change_password` and `sign_out_everywhere`: `{}`.
3. **Fields come from an allowlist.** An event contains only the model's
   registered fields (`registered.fields`, the fields the API exposes).
   - These are excluded entirely: unexposed columns, deferred columns and
     unsupported types.
   - These are recorded as `"[redacted]"`:
     - the backend's secret fields. Core learns them from the account
       guard capability (`AccountGuard.secret_fields(model)`), which
       `ModelUserBackend` and `contrib.auth` already implement. They cover
       the password hash and the session-token column. A custom backend
       without a guard declares none;
     - the fields listed in the new `ModelAdmin.audit_redact`.
   - Values use the API wire form (`encode_value`).
   - An event's `changes` are capped at 64 KiB. Truncation happens after
     redaction, and a cut value is marked `"[truncated]"`.
   - Adapters that decrypt columns (ADR-0019) would put plaintext into
     `changes`, so the docs recommend `audit_redact` for them.

### Data events fail closed

4. **Recording happens inside `writing()`,** after the post-write check
   and before commit, in the request's session.
   - If the sink raises anything, the change is rolled back and the answer
     is `500 internal_error`. The sink call is wrapped, so a sink
     `IntegrityError` or `DataError` cannot be mistaken for a `409` or a
     `422` on the write.
   - The log line names the sink failure and never contains values.
   - **Covered writes:** create, update and delete (with M2M links),
     `set_password` by an admin on another account, own `change_password`
     (`/auth/password`), and each object of an action.
5. **How changes are captured (B6).** A snapshot of each affected object's
   allowlisted field values, in wire form, is taken before the change:
   - before `setattr` in an update;
   - before the delete;
   - before the host function runs, for actions.

   After the flush, FastStudio diffs the snapshot against the current
   values. Deletes are detected with `inspect(obj).deleted` or
   `was_deleted`.
   - This works under autoflush, unlike reading attribute history after
     the change. A query or `flush()` inside a host function resets
     history.
   - **Not attributed:** an action's changes to objects outside the
     selection, and changes made through Core statements. docs/auth.md says
     so, and hosts can call the sink themselves for those.
6. **CLI events (B7).** These commands record events in their own
   transaction, with `source="cli"`:
   - `createadmin`, `changepassword`;
   - `syncpermissions --prune`, `checkusers --fix`;
   - `pruneaudit` and `clearsessions`.

   They fail closed, so while the audit table is broken the emergency
   commands (`changepassword`, `checkusers --fix`) fail too. The docs give
   the recovery order: fix the table first, or unset the sink temporarily
   in the CLI's app.

### Session and authentication events fail open (B5)

7. **The events:** `login` (success), `login_failed`, `logout` and
   `sign_out_everywhere`.
   - `login_failed` records the account the submitted name resolves to in
     `subject_id` and `subject_label`. Otherwise `subject_label` is
     `"[unknown]"`.
   - The raw submitted name of an unknown account goes into
     `submitted_username` only when the sink opts in.
     - Core reads the documented optional attribute
       `record_unknown_usernames` on the configured sink, defaulting to
       False.
     - `DatabaseAuditSink(record_unknown_usernames=True)` sets it.
     - The reason for the default: users often type a password into the
       username field.
     - *This narrows the B5 wording ("submitted username"). The maintainer
       approved it with PR #37 on 2026-12-02.*
   - Attempts refused by the rate limiter are not recorded one by one,
     because they are already logged. Failed-login rows still grow by up to
     30 per client address per 15 minutes; `pruneaudit` is the remedy.
8. **These events are written in their own short transaction,** using a
   fresh session from the admin's `session_maker`, never the request's
   session.
   - If the sink fails, the operation still completes and an error is
     logged without values.
   - **Why fail open:**
     - **Never block ending a session.** Refusing a logout, or a sign out
       everywhere, because an audit table is down would keep sessions
       alive.
     - **Failing closed on login adds little.** With the sink down, every
       data write already fails closed, so an attacker who signs in during
       the outage cannot change anything unrecorded. Reads are never
       audited either way.
     - **Failed-login events are attacker-triggered.** If they failed
       closed, an audit outage would lock everyone out.
   - `sign_out_everywhere` moved here from the data events (security
     review): the B5 reasoning about never blocking revocation applies to
     it too.

### Storage and viewing: `contrib.audit`

9. **`AuditModels(Base)`** declares one table, `faststudio_audit_event` by
   default, on the host's `Base`. FastStudio never creates it.
   - Indexes: on time, on (model, key), and on actor.
   - `DatabaseAuditSink(models)` writes rows through the session it is
     given.
   - It also offers `async prune(session, older_than: datetime) -> int`.
     `older_than` is an aware cutoff, and the method returns the number of
     rows deleted. The CLI looks for that method on `Admin.audit_log` (see
     point 12).
   - `contrib.audit` uses only public API.
10. **A read-only "Audit log" admin.** `contrib.audit` provides a
    `ModelAdmin` factory whose create, edit and delete hooks always return
    False, and which has no actions. Core does not special-case it.
    Viewing needs `ALL` (superuser) or `faststudio_audit_event.view`.
11. **Confidentiality (B2).** Core provides the public helper
    `async faststudio.audit.visible_events(request, *, model_column,
    key_column) -> ColumnElement[bool]` (async: it awaits the view checks
    and `visible_rows` hooks; amendment, M27). The audit admin's `visible_rows` (ADR-0014)
    returns its criterion, which shows a viewer:
    - only events whose `model` the viewer may view, at model level;
    - for a model that `visible_rows` scopes for the viewer, only events
      whose `key` matches a row in that scope today:
      `key IN (SELECT <wire cast of pk> FROM <table> WHERE <criterion>)`.
      - The wire cast is defined and tested only for integer and string
        primary keys, on SQLite, PostgreSQL and MySQL. String keys are
        compared as bytes, so the comparison is case- and pad-sensitive:
        - MySQL and MariaDB: `CAST(… AS BINARY)` on both sides.
          `utf8mb4_bin` is PAD SPACE there, so it is not used.
        - SQLite: `COLLATE BINARY`.
        - PostgreSQL: the default comparison, which is already pad- and
          case-sensitive for deterministic collations.

        An event for a hidden row `"ABC"` therefore never matches a visible
        row `"abc"` or `"abc "`.
      - For any other primary-key type, every event of a scoped model is
        hidden. This fails closed.
      - Events for rows outside the scope, including deleted rows, are
        **hidden**, not shown redacted. This is the maintainer's choice:
        hiding reveals neither values nor that the row existed.
      - "In scope today" also shows a row's history from before it entered
        the viewer's scope. This is documented.
    - `login_failed` events, and events without a model, only to holders
      of `ALL`;
    - `login`, `logout` and `sign_out_everywhere` events under the user
      model's identity (model-level view, plus that model's scope). If the
      user model is not registered, they have no model and only `ALL` sees
      them.

    Without a permission backend every admin holds `ALL`. Each admin then
    sees every event, except those hidden by a `visible_rows` hook that
    scopes `ALL` holders. Threat model T10 says so.
12. **Retention.** `faststudio pruneaudit --older-than DAYS` calls
    `prune(session, older_than)` on `Admin.audit_log` when that method
    exists, and exits with code 2 and a clear message otherwise.
    - It prompts before deleting, and `--yes` skips the prompt.
    - It records its own `cli:pruneaudit` event.
    - `prune` is a documented optional method, not part of the frozen
      protocol (ADR-0011's evolution rule).

## Alternatives considered

- **A logging-only sink.** The event cannot be committed in the change's
  transaction, so a change could happen unrecorded.
- **Field names without values.** Less useful for investigations; the
  maintainer chose values with redaction.
- **A denylist of secret fields.** Unexposed columns would leak into the
  log.
- **Showing hidden events redacted (B2).** That reveals that the row exists
  and when it changed.
- **All auth events fail closed.** Rejected for the reasons in point 8.

## Consequences

- **Public names:**
  - `faststudio.audit`: `AuditSink`, `AuditEvent`, `visible_events`;
  - `Admin(audit_log=…)`;
  - `ModelAdmin.audit_redact`;
  - `faststudio.contrib.audit`: `AuditModels`, `DatabaseAuditSink`,
    `audit_admin` (amendment, M27);
  - the `pruneaudit` command.
- **Availability.** With the audit log on, a broken audit table stops all
  admin data writes and the CLI's recording commands. This is documented,
  with a monitoring note.
- **Privacy.** Stored values are personal data, so hosts should redact more
  and prune.
- **Threat model.** It gains **T10**, covering:
  - allowlist redaction;
  - B2 hiding and the key-cast rules;
  - fail-open versus fail-closed;
  - username handling;
  - tampering: there is no write path through the admin, but database
    administrators can edit rows;
  - availability.
- **Tests:**
  - a failing sink rolls back every data path and answers `500`;
  - session events fail open;
  - snapshot capture with autoflush in host functions;
  - the allowlist and redaction for each source of secrets;
  - the 64 KiB cap after redaction;
  - the read-only admin;
  - B2 on all three databases for integer, string and UUID keys, the last
    hidden, including case-variant and trailing-space string keys;
  - `login_failed` puts the target in the subject fields;
    `submitted_username` is set only when the sink opts in;
  - CLI events carry the OS user and hostname;
  - Alembic autogenerate sees the table.
