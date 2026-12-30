# ADR-0031: Controls for public deployments

- Status: Accepted (2026-12-25, maintainer approval of PR #162 at
  `e528723`, after the M74 architect review, docs/plans/v1.1.md);
  erratum M76, amendment M81, see the end
- Date: 2026-12-25
- Issues: #135, #136, #137, #138

## Context

The maintainer decided on 2026-12-25 that the Silk Road demo will run
publicly on FastStudio 1.1.0. Building it on 1.0's public API showed four
gaps. Each was worked around outside the library:

- the sign-in page has no place for host text (#135);
- shared accounts can have their password changed or their sessions ended
  by any visitor (#136);
- writes and exports have no rate limit (#137);
- uploads have no total quota (#138).

None of these is demo-specific. A kiosk account in an internal deployment,
an admin exposed to partners, or a small shared host has the same needs.
So the library gets four general options and no "demo mode".

The four options share one design:
- each is off by default, so a 1.0 app behaves the same after an upgrade;
- each is enforced on the server, and the SPA only reflects it;
- each refusal uses the existing error paths, with an error `code` that is
  new but additive. `docs/stability.md` lets a client handle an unknown
  code by its HTTP status.

## Decision

### 1. Sign-in notice (#135)

- **Option:** `Admin(login_notice: str | Mapping[str, str] | None = None)`.
  - The mapping form follows the localized-label rules of ADR-0025:
    built-in locales only, and a text for the default locale.
- **Plain text only.**
  - Each text is 1 to 500 characters.
  - No control characters other than `\n`.
  - No format characters (Unicode category `Cf`): bidi controls,
    zero-width characters, the BOM and tag characters.
  - No surrogates (category `Cs`).
  - These are the same rules the existing label checks apply.
  - Anything else raises `ConfigurationError` at startup.
- **Delivery.** It reaches the sign-in page through `SpaConfig.login_notice`,
  a mapping from each enabled locale to its text.
  - Switching the language on the sign-in page changes the notice too,
    without a reload.
  - A locale with no text falls back as ADR-0025 does: `default_locale`,
    then `en`.
  - `SpaConfig` is not covered (ADR-0030), so adding the key is not a
    contract change.
- **Display.**
  - The text is shown above the form as a text node, with `white-space:
    pre-line`. React escapes it, it is never parsed as markup, and links are
    not made clickable.
  - The CSP is unchanged.
- **Visibility.** The notice is public: anyone who can load the sign-in
  page reads it. The docs say not to put secrets in it. Demo credentials
  for a read-only demo are the host's choice.

### 2. Protected accounts (#136)

- **Options:**
  - `DatabaseAuthBackend(..., protected_usernames: Collection[str] = ())`;
  - `ModelUserBackend(..., protected_usernames: Collection[str] = ())`.
  - Each entry is a non-empty string. A bare `str` is refused with
    `ConfigurationError`, because `"demo"` would otherwise protect "d",
    "e", "m" and "o". `password_validators` already works this way.
  - For both backends, protection compares the stored username and each
    entry through `normalize_username` (NFKC, then case-folded).
    `DatabaseAuthBackend` signs in with the same form.
    `ModelUserBackend` signs in by column equality, which follows the
    database's collation. So a name its collation treats as different but
    that normalizes the same is protected too, which is the safe
    direction.
  - A username with no account yet is allowed, and is protected once it
    exists.
- **Protocol.** `AccountGuard` gains an optional member that FastStudio
  probes for (ADR-0030, "Evolution"):
  `async def protected_accounts(self, session: AsyncSession, account_ids:
  Collection[str]) -> Collection[str]`.
  - It returns the subset of `account_ids` that is protected. It is one
    call per request, never one per row: the list's `account_protected`
    flags and the link checks below each make a single batch call.
  - Without it, no account is protected.
  - It is detected as a coroutine function. Unlike `AuditSink.prune` and
    `SessionStore.clear_expired`, which are ignored when they are not one,
    anything else under this name is refused at startup, in the same guard
    validation as the required members.
  - `FlagAccountGuard` gains `protected: Callable[[Any], bool] | None =
    None`, a predicate on the account row.
    - Its `protected_accounts` loads the rows with one `WHERE pk IN (...)`
      query and calls the predicate on each.
    - The predicate is synchronous. It must not do I/O or trigger lazy
      loads, and the docs say so.
    - The two backends build that predicate from `protected_usernames`.
  - A custom guard may use any rule.
- **Refused for a protected account.** FastStudio answers
  `409 protected_account`.
  - It raises that refusal itself, through an internal path, and does not
    raise `WriteRefused`.
  - `RefusalCode` stays closed, as ADR-0030 §2 requires: hosts branch on
    it, and an exhaustive `match` must not break.

  It refuses:
  - any update of its row: fields, the active and admin flags, groups and
    direct permissions;
  - its deletion. That includes `delete_selected`: the whole request is
    refused before anything is deleted;
  - any create, update or delete of **another** model that adds or removes
    a many-to-many link to it. This covers the reverse side of a link:
    - a `GroupAdmin` or `PermissionAdmin` with a `users` many-to-many field
      that adds it to a group, or removes it from one;
    - deleting a group or a permission that it is linked to, which drops
      the link rows.

    The write path checks the keys that `_apply_links` and `_delete_links`
    would add or remove, for every link whose target is the guarded model;
  - setting its password (`POST .../items/{pk}/password`);
  - changing its own password (`POST /auth/password`) while signed in as
    it;
  - "sign out everywhere" (`POST /auth/sign-out-everywhere`) while signed
    in as it.
- **Where it is checked.**
  - **Writes** run it in the existing guard path in `api/write.py`, after
    the escalation check and before the flush.
    - Create, update, delete and `delete_selected` all pass through there.
    - It runs on the **stored** state, before any `setattr`, so renaming a
      protected account to escape the list is itself refused. A test pins
      this.
  - **The password and session routes** call the same member after every
    permission, scope and visibility check, and before they change
    anything. So a `409` reveals nothing that an earlier `403` or `404`
    would hide.
  - **Custom actions** already cannot change account rows (ADR-0015 and the
    M70 rules).
  - **Failure handling.** An id counts as protected only if the call
    returns it. Both of these fail closed, with `500` and nothing written:
    - an exception from `protected_accounts`;
    - a result that is not a collection of `str`, which is a host bug and
      is never read as "nothing protected". A test covers it.
- **Not refused:**
  - signing in, and signing out of the current session;
  - the CLI (`changepassword` and the rest). The operator on the server is
    the recovery path, and the docs say so;
  - changes to the permissions of a group that a protected account
    belongs to. The account's own links are refused (above), but what a
    group grants is a permission question (ADR-0011): a deployment with
    shared accounts gives them no group permissions. Refusing those edits
    would lock real administrators out of their own groups in a mixed
    deployment.
- **Shown in the SPA, enforced on the server:**
  - item and list rows of a model the guard covers get
    `account_protected: true`. It is an additive response field and
    defaults to false;
  - for a signed-in protected account, `/meta` `capabilities` reports
    `change_password: false` and `sign_out_everywhere: false`;
  - the SPA hides edit, delete, set-password and row selection for
    protected rows, and shows a "Protected account" badge.

### 3. Rate limits for writes and exports (#137)

- **Options:**
  - `Admin(write_rate_limiter: RateLimiter | None = None,
    export_rate_limiter: RateLimiter | None = None)`;
  - `None`, the default, means off;
  - they are validated like `rate_limiter`;
  - any `RateLimiter` works. `RedisRateLimiter` shares the budget across
    workers.
- **What counts.** The limit is a FastAPI dependency attached to each
  route below. It is not path matching in middleware, so path spelling
  cannot avoid it. Each route has its own `429` test:
  - **writes:** create, update, delete, actions (including
    `delete_selected`), upload and set-password;
  - **exports:** `GET /models/{identity}/export`.
  - Sign-in and password changes keep their own limiters.
- **Key:** `write:<client>` or `export:<client>`.
  - `<client>` starts from `request.client.host`, as login does. A host
    behind a proxy must configure its proxy headers, as for login.
  - Unlike login's key, which uses the raw address, it is then normalized
    with `ipaddress`:
    - an IPv4-mapped IPv6 address (`::ffff:a.b.c.d`, as seen on a
      dual-stack listener) is unwrapped to IPv4;
    - a zone id is dropped;
    - IPv4 is keyed as /32;
    - IPv6 is keyed as its /64, because one host usually holds a whole
      /64;
    - a value that is not an IP address is used as it is. A missing
      `request.client` falls into one shared `unknown` bucket, and the docs
      say so.
  - A test covers the mapped-address case.
  - Clients behind one NAT share a budget, and the docs say so.
- **When it counts.** One `hit` per request, after authentication and the
  CSRF check, before the route's own database work. Requests that are not
  authenticated get a `401` and do not use the budget.
- **Answers:**
  - when the limit is reached: `429 rate_limited` with `Retry-After`, the
    same as login;
  - when the limiter is unavailable: `503 service_unavailable`. The check
    fails closed, as login does.

### 4. Upload quota per storage (#138)

- **Options and names:**
  - `LocalStorage(root, *, quota_bytes: int | None = None)`. `None`, the
    default, means no quota. Otherwise it must be a positive `int`.
  - A new exception, `StorageFull(StorageUnavailable)`, which the upload
    route answers with `507 storage_full`.
  - Because it subclasses `StorageUnavailable`, an existing
    `except StorageUnavailable` still catches it.
  - Host storages, such as an object store, may raise it for their own
    quota.
- **What counts.** The total size of the files under `root`, including
  files still being written.
- **How it is enforced: per-chunk reservations.**
  - **The ledger.** The usage lives in `root/.faststudio-usage`.
  - **The lock.** Changes to it happen under an exclusive lock that is held
    only for the read, add and write of one reservation, never while
    waiting on the network:
    - an `asyncio.Lock` inside the process;
    - plus `fcntl.flock(LOCK_EX | LOCK_NB)` on
      `root/.faststudio-quota.lock` across processes on the same host;
    - the lock is retried for a bounded time (2 seconds), then the request
      gets `503 service_unavailable`.

    So a slow or stalled upload never blocks other uploads, and no thread
    waits on `flock` indefinitely.
  - **Before a chunk is written**, its size is reserved.
    - `LocalStorage.save` first cuts each incoming chunk into pieces of at
      most 64 KiB (`_CHUNK_SIZE`), whatever size the ASGI server delivers.
      A test in M78 pins this.
    - If a reservation would pass the quota, the save stops, the temporary
      file is removed and `StorageFull` is raised.
  - **Giving reservations back.** On any failure or cancellation, what the
    save reserved is given back in a shielded `finally`.
  - **The bound.** Concurrent uploads never exceed the quota, with one
    exception: during a rescan (below), by at most one 64 KiB piece per
    upload in flight in another process. That is well within the
    maintainer's "at most one file over".
  - **`delete`** lowers the usage by the `lstat` size of a file it actually
    removed, never below 0.
  - **`faststudio pruneuploads`** deletes through `Storage.delete`, so it
    uses the same lock and ledger.
- **Integrity of the ledger and the lock file:**
  - both are opened relative to the root directory handle with
    `O_NOFOLLOW`, as `LocalStorage.save` does through `_open_dir`, so a
    planted symlink fails;
  - the ledger is written atomically: a temporary file, `fsync`, then
    `rename`;
  - a missing, unparseable, negative or non-integer ledger is rebuilt by a
    rescan. It is never read as 0;
  - the rescan uses `lstat`, does not follow symlinks, and skips the two
    control files;
  - the rescan runs under the lock, and adds the open reservations of its
    own process. Another process's in-flight upload is counted by its
    bytes on disk. So after a rescan the usage can be under by at most one
    64 KiB piece per upload that was in flight in other processes, until
    the next rescan. T15 states this.
  - A rescan happens only when the ledger is missing or unusable, so this
    is rare;
  - deleting the ledger forces a rescan.
- **Limits, documented:**
  - several hosts sharing one network filesystem are not supported,
    because `flock` there is unreliable;
  - where `fcntl` is not available (Windows), `quota_bytes` raises
    `ConfigurationError` instead of silently counting per process;
  - files removed outside FastStudio make the usage over-count until the
    next rescan. That is the safe direction. The same goes for the
    temporary files a crash leaves behind;
  - `keys()` and the rescan skip the root-level `.faststudio-*` control
    files;
  - a slow upload holds its reserved bytes until it ends or times out.
    Upload slots are per worker process (`AccountSlots`), so one account
    holds at most `max_bytes` per worker at a time. T15 states this bound.
    A public deployment sets a request body timeout at its proxy, and the
    deployment guide shows how.
- **In the SPA:** "Storage is full" for `507 storage_full`, instead of the
  generic "unavailable" message.

## Public API added

All of these are additive and go through the architect review.

**Python API:**
- the keywords `Admin(login_notice=, write_rate_limiter=,
  export_rate_limiter=)`;
- `DatabaseAuthBackend(protected_usernames=)`,
  `ModelUserBackend(protected_usernames=)` and
  `FlagAccountGuard(protected=)`;
- `LocalStorage(quota_bytes=)`;
- `StorageFull`, added to `faststudio.storage.__all__` next to
  `StorageUnavailable`;
- the optional `AccountGuard.protected_accounts`.

**HTTP.** Each new status answers a new failure mode that only a new
opt-in option enables (ADR-0029 §1.2):
- `409 protected_account` on create, update, delete, the actions route, set
  password, `POST /auth/password` and `POST /auth/sign-out-everywhere`;
- `429 rate_limited` and `503 service_unavailable` on the write routes and
  the export route;
- `507 storage_full` on the upload route. It is mapped before that
  route's `StorageUnavailable` `503` branch;
- the response field `account_protected`.

**Pins that grow** in `tests/stability`:
- the route and status table;
- `http_hook_exceptions.json`, for a `StorageFull` raised by a host
  storage;
- `python_signatures.json`;
- `python_protocols.json`, for the optional member;
- `FROZEN_MODULES`, for `faststudio.storage`.

`schema_version` stays `"1"`. Each item adds tests for both the allowed
and the refused path.

## Consequences

- The demo drops its landing page, its backend wrapper, its middleware and
  its storage wrapper in favour of these options (plan M82).
- The threat model gains T15, "Public deployments", covering:
  - the notice as public text;
  - protected accounts and their limits (the CLI, group edits);
  - limiter keys behind proxies and NAT;
  - the quota's lock, its trust in the filesystem and the
    network-filesystem caveat.
- A deployment guide (`docs/public-deployment.md`) lists the settings a
  public admin should use: read-only permissions, protected accounts,
  limits, quota, Redis, proxy headers and a reset job.

## Alternatives considered

- **A `demo_mode=True` switch.** Rejected by the maintainer: it couples
  unrelated controls and helps nobody else.
- **A `RefusalCode` value raised by host guards.** Rejected, because
  ADR-0030 §2 keeps `RefusalCode` closed. FastStudio raises the refusal
  itself, from the ids that `protected_accounts` returns.
- **A per-id `is_protected(account_id)` member.** Rejected: list flags
  and link checks would cost one query per row. The batch form costs one
  query per request.
- **Reserving `Upload.max_bytes` up front** instead of counting while
  streaming.
  - Simpler, but large per-file caps would refuse uploads long before the
    disk is full.
  - Counting while streaming is exact.
- **A quota wrapper usable around any storage.** A host storage knows its
  own backend better. `StorageFull` lets it report the same error.

## Amendments and errata

- **Erratum (M76, approved by the maintainer on 2026-12-26):** three
  places in §2 did not match how the decision has to work. No refusal is
  added or removed, and no public name changes.
  1. **Deletes, "Where it is checked".** A delete and `delete_selected`
     check protection on the stored state at the start of the delete,
     before the link rows are removed and before the escalation check,
     because the ids touched have to be read before those rows go.
     `delete_selected` checks every selected key in one call before it
     deletes anything. Creates and updates check after the escalation
     check, as written. A delete refused by both rules answers
     `409 protected_account`, as the dependents `409` (`still_referenced`)
     already does.
  2. **Link mechanism.** The keys that `_apply_links` and `_delete_links`
     would add or remove are checked on every opted-in many-to-many field
     where either the owning model or the target model is covered by the
     guard, not only where the target is. The actions route, already listed
     under `409 protected_account`, applies the same rule to the
     many-to-many changes a custom action flushes, in both directions:
     "Custom actions already cannot change account rows" covered the rows,
     not their links.
  3. **"One call per request".** Read it as one batch call per check. A
     request makes a fixed number of calls, never one per row. For
     example, an update of a guarded row asks once to refuse and once for
     the response's `account_protected` flag, because a rename may make the
     row protected.

- **Amendment (M81, approved by the maintainer on 2026-12-30, the M81 PR):** §4 "Limits,
  documented" is extended with the limits the M78 implementation has and
  T15 and configuration.md already state. No option, name, status or
  bound changes; each limit fails closed or over-counts, the safe
  direction.
  1. **A busy lock.** For an upload (a reservation, or the commit that
     finishes the file), the 2-second bounded retry on the quota lock ends
     in `503 service_unavailable`, as does a filesystem where `flock` fails
     outright. A give-back that cannot take the lock over-counts (item 4).
     A delete that cannot take it removes nothing: the file and its count
     stay, the write's clean-up and the upload route log it, and
     `pruneuploads` reports it.
  2. **Rescan depth.** The rescan descends at most 64 directories. A deeper
     tree under the root fails it closed with `503`, never under-counted
     and never an unbounded walk. FastStudio itself writes one level.
  3. **Cancelled saves wait for their give-back.** A failed or cancelled
     save gives its reservation back before it ends: a cancelled save
     waits for the give-back (a repeated cancellation does not cut the
     wait short) and then re-raises the cancellation. The wait is bounded
     per waiter: queued behind the in-process lock, up to the 2-second
     lock retry, plus a rescan. An error the give-back raises after a
     cancellation is logged by exception type only.
  4. **Give-backs left counted.** A give-back that cannot take the lock,
     and one still waiting for the in-process lock when the event loop is
     torn down, leave their bytes counted until the next rescan
     (an over-count). Delete the ledger to force a rescan.
  5. **Turning the quota off and on.** A `LocalStorage` without
     `quota_bytes` never updates the ledger, so files written meanwhile
     (or by another writer without the quota) are missing from it. The
     docs say to delete the ledger after any run without the quota.
     FastStudio does not detect this (a storage without a quota touches no
     file under the root but its own uploads, as in 1.0).
  6. **Everything under the root counts.** Files that are not stored keys
     count against the quota and are never removed by `pruneuploads`.
  7. **Not fair allocation.** Uploads reserve piece by piece, so several
     large uploads near the quota can each be refused when together they
     would pass it, even if one alone would fit.
  8. **Cost.** Each 64 KiB piece takes one `flock` and one rewrite of the
     ledger with `fsync`, serialized across the host's uploads, and
     finishing a file takes one more lock. The M81 benchmark (plan §4,
     docs/performance.md "Upload quota") measured a ceiling on the host's
     total upload rate of about 170 MiB/s on APFS, 50 MiB/s on ext4 and
     20–30 MiB/s on NFS, and `503` answers from the 2-second lock retry:
     4–7 % on NFS with 16 or more concurrent uploads, and 1 of 320 on ext4
     at 32. The count stayed exact
     in every run. The maintainer kept §4 unchanged for 1.1; reserving in
     larger blocks is tracked in #184 (v1.2).
