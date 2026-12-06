# Upgrading

## 0.2.x → 0.3

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.2 starts and behaves as
before: the same routes and responses (apart from new keys, below), the same
session cookie, the same database schema, no new required dependency, and
`Time` columns stay read-only. `tests/compat/` runs a frozen copy of the
v0.2.1 README quickstart and `examples/rbac` against the current code on
every change, and checks that the session cookie keeps the 0.1/0.2 format.

### Check these if they apply to you

- **API clients** (not the bundled UI) may see new, additive things:
  - `/meta` gains `max_action_keys`, `ModelMeta.actions` and
    `FieldMeta.widget` (null unless a model sets `widgets`);
  - the field type `time`, only for `Time` columns of an app that opts in
    with `fields.TIME`;
  - the error codes `403 out_of_scope` (a write that would leave the
    admin's `visible_rows`), `409 action_refused` and
    `503 service_unavailable` (a session store or shared rate limiter that
    cannot be reached). None of them occur unless you use the matching
    feature.
- **A custom `RateLimiter`** may raise the new
  `faststudio.RateLimiterUnavailable` when its backend is down: sign-in and
  the password routes then answer `503` instead of `500`. Nothing changes if it does not.
- **Imports from private modules** stay private; the new public modules are
  listed in [architecture.md, "Public API"](architecture.md#public-api).

### New in 0.3, all opt-in

| Feature | Turn it on | Read |
|---|---|---|
| Row-level visibility | `ModelAdmin.visible_rows(request)` returns a criterion | [auth.md](auth.md#row-level-visibility) |
| Bulk and row actions | `@faststudio.actions.action` functions in `ModelAdmin.actions`, `"delete_selected"` | [auth.md](auth.md#actions) |
| Audit log | `audit = AuditModels(Base)`; `Admin(audit_log=DatabaseAuditSink(audit))`; `admin.register(audit_admin(audit))` | [auth.md](auth.md#audit-log) |
| Server-side sessions | `Admin(session_store=...)` (`InMemorySessionStore`, `contrib.sessions`, `contrib.redis`) | [auth.md](auth.md#server-side-sessions) |
| Shared rate limits | `Admin(rate_limiter=..., client_rate_limiter=...)`, `pip install "faststudio[redis]"` | [configuration.md](configuration.md#redis-and-valkey) |
| Field adapters, `time`, widgets | `Admin(field_adapters=[...])`, `fields.TIME`, `ModelAdmin.widgets` | [configuration.md](configuration.md#field-adapters-and-widgets) |
| New commands | `faststudio pruneaudit`, `faststudio clearsessions` | [auth.md](auth.md#command-line) |

### Before you turn things on

- **New tables.** `contrib.audit` and `contrib.sessions` declare their
  tables on your `Base`; FastStudio never creates them. Generate a migration
  (Alembic autogenerate sees them) or run `Base.metadata.create_all`.
- **A session store signs everyone out once.** Stateless cookies are not
  accepted in store mode. Turning the store off again makes older stateless
  cookies valid until they expire: rotate `FASTSTUDIO_SECRET_KEY` then.
- **The audit log fails closed.** While the sink cannot write, admin data
  changes answer `500` and are rolled back, and so do the CLI commands that
  record events. Monitor the `faststudio.audit` logger.
- **Redis** needs Redis 7.0+ or Valkey 7.2+, a single server or a replica
  set (not Redis Cluster for sessions), and `maxmemory-policy noeviction`.
- **`visible_rows` replaces object-level hiding for lists.** Rows hidden only
  by `has_view_permission(request, obj)` still appear in lists, choices and
  the audit log; move such rules into `visible_rows`.

## 0.1.x → 0.2

```bash
pip install -U faststudio
```

**No changes are required.** An app written for 0.1 starts and behaves as
before: its admins keep every permission, its database schema is untouched,
and signed-in admins stay signed in (the session cookie format is unchanged
unless you turn on the new idle timeout). This is tested on every change:
`tests/compat/` runs a frozen copy of the v0.1.0 README quickstart and
example app against the current code, including a session cookie issued the
v0.1 way. The upgrade from 0.1.1 to 0.2 with the unchanged v0.1 quickstart
was also checked by hand before the release.

### Check these if they apply to you

Most apps are not affected. The full list is under "Changed" in
[CHANGELOG.md](../CHANGELOG.md).

- **A custom auth backend that overrode `ModelUserBackend`'s private guard
  methods** (`guards`, `before_write`, `check_model`, `protected_fields`):
  those methods are gone, and a backend that still implements 0.1.1's
  private account-guard methods without `faststudio_capabilities` now fails
  at startup instead of silently losing its guard. Move the rules into an
  `AccountGuard` (or use `FlagAccountGuard`) returned from
  `faststudio_capabilities` ([auth.md](auth.md#your-own-permission-backend)).
  Creates now reach the guard too (`WriteIntent.action == "create"`).
- **A custom `RateLimiter`** sees an extra kind of key (per client and
  matched account). Treat keys as opaque strings; the protocol is unchanged.
- **API clients** (not the bundled UI): a write sent with an expired session
  cookie now gets `401 not_authenticated` instead of `403 csrf_failed`.
  When only an account's login budget is used up (another spelling of the
  same account was throttled), login answers `401 invalid_credentials`
  rather than `429`.
- **Imports from private modules:** in a public module the public names are
  exactly its `__all__`; everything else, and `faststudio.api` as a whole,
  is private ([architecture.md, "Public API"](architecture.md#public-api)).

### New in 0.2, all opt-in

| Feature | Turn it on |
|---|---|
| Many-to-many fields | `ModelAdmin.many_to_many = ("tags",)` ([configuration.md](configuration.md#many-to-many-fields)) |
| Users, groups and permissions | `faststudio.contrib.auth` ([auth.md](auth.md)) |
| Per-model permission hooks | `has_view_permission` and friends on a `ModelAdmin` |
| Command line | `faststudio createadmin`, `changepassword`, `syncpermissions`, `checkusers` |
| Idle timeout | `Admin(..., session_idle_timeout=1800)` (a 5-item cookie; older cookies stay valid) |
| Sign out everywhere | built into `contrib.auth`; `ModelUserBackend(..., session_token_field="session_token")` (signs everyone out once when turned on) |
| Password endpoints | built into `contrib.auth`; `ModelUserBackend(..., password_endpoints=True)` |

### Moving from `ModelUserBackend` to `contrib.auth`

There is no automatic migration: the two keep accounts in different tables.

1. Add `AuthModels(Base)` and create its tables with your migrations.
2. Switch the `Admin` to `DatabaseAuthBackend(auth)`, then run
   `faststudio createadmin` and `faststudio syncpermissions`.
3. Recreate the other admins in the admin UI and set their passwords there
   ("Set password"). If you prefer a script, copy only the rows that were
   active admins (every active `contrib.auth` user can sign in), create them
   through the ORM (so the normalized username is set) and copy their
   argon2id hashes. Make superusers deliberately and put everyone else in
   groups. Copied hashes skip the password validators; ask for a new
   password later if that matters.
4. Remove the old user model's `ModelAdmin` if it was only there for admin
   accounts.
