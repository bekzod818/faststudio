# ADR-0031: Controls for public deployments

- Status: Proposed (docs/plans/v1.1.md, M74)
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
  - No control characters other than `\n`, and no bidi controls.
  - Anything else raises `ConfigurationError` at startup.
- **Delivery.** It reaches the sign-in page through `SpaConfig.login_notice`,
  resolved for the page's locale.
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
  - Each entry is a non-empty string.
  - Usernames are compared in the same normalized form as at sign-in
    (NFKC, then case-folded).
  - A username with no account yet is allowed, and is protected once it
    exists.
- **Protocol.** `AccountGuard` gains an optional member that FastStudio
  probes for (ADR-0030, "Evolution"):
  `async def is_protected(self, session, account_id: str) -> bool`.
  - Without it, no account is protected.
  - `FlagAccountGuard` gains `protected: Callable[[Any], bool] | None =
    None`, a predicate on the account row.
    - Its `is_protected` loads the row by `pk_field` and calls the
      predicate.
    - The two backends build that predicate from `protected_usernames`.
  - A custom guard may use any rule.
- **Refused for a protected account.** FastStudio answers
  `409 protected_account`, raised as `WriteRefused` with the new
  `RefusalCode` value `"protected_account"`, and refuses:
  - any update of its row: fields, the active and admin flags, groups and
    direct permissions;
  - its deletion. That includes `delete_selected`: the whole request is
    refused before anything is deleted;
  - setting its password (`POST .../items/{pk}/password`);
  - changing its own password (`POST /auth/password`) while signed in as
    it;
  - "sign out everywhere" (`POST /auth/sign-out-everywhere`) while signed
    in as it.
- **Where it is checked.**
  - Writes run it in the existing guard path in `api/write.py`, after the
    escalation check and before the flush. Create, update, delete and
    `delete_selected` all pass through there.
  - The password and session routes call the same member before they
    change anything.
  - Custom actions already cannot change account rows (ADR-0015 and the M70
    rules).
- **Not refused:**
  - signing in, and signing out of the current session;
  - the CLI (`changepassword` and the rest). The operator on the server is
    the recovery path, and the docs say so;
  - changes to a group that a protected account belongs to. Who may change
    groups is a permission question (ADR-0011): a deployment with shared
    accounts gives them no group permissions. Refusing group edits would
    lock real administrators out of their own groups in a mixed deployment.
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
- **What counts:**
  - **writes:** every `POST`, `PUT`, `PATCH` and `DELETE` under
    `/models/`, which covers create, update, delete, actions (including
    `delete_selected`), uploads and set-password;
  - **exports:** `GET /models/{identity}/export`.
  - Sign-in and password changes keep their own limiters.
- **Key:** `write:<client>` or `export:<client>`.
  - `<client>` is the address that login uses (`request.client`, so a host
    behind a proxy must configure its proxy headers, as for login).
  - For IPv6 it is the /64 prefix, because one host usually holds a whole
    /64.
  - Clients behind one NAT share a budget, and the docs say so.
- **When it counts.** One `hit` per request, after authentication and the
  CSRF check, before any database work. Requests that are not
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
- **How it is enforced.**
  - A save to a storage with a quota runs under an exclusive lock:
    - an `asyncio.Lock` inside the process;
    - plus `fcntl.flock` on `root/.faststudio-quota.lock` across processes
      on the same host.
  - The usage lives in `root/.faststudio-usage`.
    - It is read under the lock.
    - It is rebuilt by scanning `root` when it is missing.
    - Deleting that file forces a rescan.
  - Bytes are counted as they stream.
    - When the next chunk would pass the quota, the save stops, the
      temporary file is removed and `StorageFull` is raised.
    - So concurrent uploads never exceed the quota at all. The maintainer
      asked for at most one file over.
  - `delete` lowers the usage under the same lock.
- **Limits, documented:**
  - uploads to a storage with a quota are serialized across workers on one
    host. This only applies when the quota is turned on, and each account
    already uploads one file at a time;
  - several hosts sharing one network filesystem are not supported,
    because `flock` there is unreliable;
  - where `fcntl` is not available (Windows), `quota_bytes` raises
    `ConfigurationError` instead of silently counting per process;
  - files removed outside FastStudio make the usage over-count until the
    next rescan. That is the safe direction.
- **In the SPA:** "Storage is full" for `507 storage_full`, instead of the
  generic "unavailable" message.

## Public API added

All of these are additive, go through the architect review and are pinned
in `tests/stability`:
- the keywords `Admin(login_notice=, write_rate_limiter=,
  export_rate_limiter=)`;
- `DatabaseAuthBackend(protected_usernames=)`,
  `ModelUserBackend(protected_usernames=)` and
  `FlagAccountGuard(protected=)`;
- `LocalStorage(quota_bytes=)`;
- `StorageFull`, added to `faststudio.storage.__all__` next to
  `StorageUnavailable`, with the `FROZEN_MODULES` pin updated;
- the optional `AccountGuard.is_protected`;
- the `RefusalCode` value `"protected_account"`;
- the error codes `protected_account` and `storage_full`, and `507` on the
  upload route;
- the response field `account_protected`.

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
- **Protected accounts as a callable on the user row.**
  - Rejected for 1.1: the password and session routes would need to load
    the row only to call it.
  - The optional guard member already gives custom rules, and a username
    list covers shared accounts.
- **Reserving `Upload.max_bytes` up front** instead of counting while
  streaming.
  - Simpler, but large per-file caps would refuse uploads long before the
    disk is full.
  - Counting while streaming is exact.
- **A quota wrapper usable around any storage.** A host storage knows its
  own backend better. `StorageFull` lets it report the same error.
