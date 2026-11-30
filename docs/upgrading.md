# Upgrading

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
