# ADR-0030: Public API at 1.0

- **Status:** Proposed
- **Date:** 2026-12-24
- **Plan:** docs/plans/v1.0.md §2.1 (milestone M68).
- **Related:** ADR-0029 (stability promise, deprecation policy, support
  window); ADR-0011 (the freeze reviews "Public API at 0.2.0" to "at
  0.5.0"); ADR-0013, ADR-0016, ADR-0017, ADR-0023, ADR-0028.
- **Amends:** ADR-0029 §1.1 (which modules are public) and §1.3 (the
  covered wire names), see Decision §4.
- **Audit:** docs/api-audit-1.0.md, checked by
  `tests/stability/test_audit.py`.

## Context

ADR-0029 makes 1.0 a promise: covered API breaks only in 2.0, and what the
audit retires is deprecated in 0.8.0 and removed in 1.0.0. M67 pinned the
public surface in committed tables (`tests/stability/tables/*.json`) and a
frozen contract baseline. M68 added one more pin,
`http_hook_exceptions.json`. It records 33 scenarios of exceptions raised
by host code (status, `code`, and whether the host's message reaches the
client). Together they yield 1033 item ids, `ModelAdmin.help_texts`
included.

M68 gives each id a verdict (keep, rename, make private, document, fix) in
docs/api-audit-1.0.md, applying the checks of plan §2.1. The M67 pin agents
and reviewers left 42 numbered findings and a few unnumbered ones. The hook
pin's test engineer reported seven more (H1 to H7). Each is disposed of in
§7.

This is the last cheap point to rename or retire anything (ADR-0029,
Consequences). It is also where every rename costs users a migration, and
plan §5 says 1.0 promises stability, not perfect naming.

## Decision

### 1. No renames and nothing made private

The audit finds no name whose problem is real and lasting enough to make
every user migrate. 0.8 therefore deprecates nothing that the audit names,
and 1.0 removes nothing. The candidates considered and rejected are under
"Alternatives considered".

Consequences for M69 to M72:
- M69 still ships the deprecation machinery (ADR-0029 §2); the 1.x line
  needs it.
- M70 applies the `fix` and `document` verdicts below. It adds no
  deprecated alias and no `FastStudioDeprecationWarning` call site.
- M72 has nothing to remove.

### 2. Changes by kind

Each change is additive, a bug fix allowed before 1.0, or a documentation
change. None needs a deprecation cycle.

**fix: exception bases (findings 1, 33).** `ActionRefused`,
`WriteRefused`, `RateLimiterUnavailable` and `StoreUnavailable` gain
`FastStudioError` as a base, as `StorageUnavailable` already has.
- All four get it, the host-raised ones too, so that the rule is one
  sentence: every exception FastStudio defines subclasses
  `FastStudioError`.
- 0.8: the base is added. Adding a base is additive: `except Exception`
  and `except <the class>` still catch them, and `src/` has no
  `except FastStudioError` that would start catching them.
- 1.0: no action. The pinned MRO in `python_exceptions.json` changes in
  M70 with this ADR as its review.
- Upgrade note: a host's broad `except FastStudioError` now also catches
  these when they are raised inside it.

**fix: `WriteRefused(code)` is checked (H5).** Today the code is copied
into the response `code` unchecked, so a host can put a value outside the
contract's closed `ErrorCode` set on the wire.
- From 0.8, `WriteRefused.__init__` raises `ValueError` unless the code is
  in `RefusalCode` (`last_admin`, `self_lockout`).
- This is a bug fix: the signature has always said `RefusalCode`, and an
  unknown code breaks every typed client.
- A host that raised an unchecked code now gets `ValueError`, which ends
  as a logged `500`. The write is still refused and rolled back, so
  nothing becomes less safe.

**fix: failures after a commit no longer answer `503` (H3).** The rule:
a step that can fail runs before the commit when its failure must stop the
change. A step after the commit is best-effort: it is logged, and the
answer reports what was committed.
- `RateLimiter.reset` after a correct sign-in or a password change: on
  `RateLimiterUnavailable` it is logged, and the request succeeds. The
  security check is `hit`, which still runs first and still fails closed
  with `503`. A missed reset only leaves a counter that expires.
- `SessionStore.create` after a committed password change: the answer is
  `204` with the session cookie cleared, instead of `503`. The admin signs
  in again with the new password. Before, a `503` suggested that nothing
  had changed, while the password had changed and the old session was
  stale.
- `SessionStore.create` on login stays `503`: nothing was committed but
  `last_login` and the audit event, and no session exists.

**fix: `ActionRefused` with a non-string message (H6).** It keeps the
generic text for the client and now logs a warning, as an action that
returns a non-string already does.

**fix: `Theme` (finding 7).** The decorator gets `kw_only=True`, so
`dataclasses.fields()` reports what `__init__` already enforces. ADR-0029
§1.1 then treats `Theme` as a keyword-only dataclass. 0.8: code only; 1.0:
nothing.

**fix: logout in the endpoint table (findings 13, 29).** api-contract.md
says logout needs a session only without a session store; with one, a
logout without a session cookie answers `204` (ADR-0017 §10). 0.8: docs
only.

**document: `faststudio.exceptions` (findings 2, 34).** It becomes a listed
public module (§3).

**document: open sets (finding 18, and the Literal check of plan §2.1).**
These are declared open in api-contract.md "Forward compatibility" and in
the docstrings:
- `ModelMeta.export_formats`: clients ignore a format they do not know.
- `FilterMeta.kind`: clients skip a list filter whose kind they do not
  know.
- `ActionMeta.placement`: clients skip an action whose placement they do
  not know.
- `AuditEvent.source` (`faststudio.audit.Source`) and the stored audit
  `source`: sinks accept values they do not know. A new value is at most 8
  characters, the width of `faststudio_audit_event.source`.

Kept closed: `WriteAction`, `RefusalCode` and `Effect`. Hosts branch on
them, and a new value would change what an existing guard or sink must
handle. The host-input Literals (`Placement`, the dashboard aliases,
`Upload.kind`, `AdaptedType`, `Operation`) may gain values in a 1.x minor
anyway: accepting more is not breaking (ADR-0029 §1.1).

**document: hook exceptions (H1, H2, H4, H5).** These are deliberate
behaviours that the docs did not state:
- **`StoreUnavailable` (H1).** Before a commit, it is `503
  service_unavailable` with no cookie change, except on logout, where the
  `503` also clears the session cookie (ADR-0017 §10). After a committed
  password change, a set password or "sign out everywhere", a failed
  `revoke_account` is logged and the answer stays `204`. The commit already
  changed the account's `auth_version`, so the other sessions end at their
  next request. auth.md states the condition this rests on: a custom
  `AuthBackend` must change `auth_version` when the password changes and
  when `rotate_session_token` runs. ("Sign out everywhere" is offered only
  with `SessionRevocation`, so it always rotates.)
- **`StorageUnavailable` (H2).**
  - Before the response starts (save, open, first chunk) it is `503`.
  - Mid-stream, the status is already sent, so the response is aborted, as
    an export is. Clients treat an incomplete body as a failure.
  - Deleting a replaced or cleared file is best-effort and logged
    (`_lifecycle.release` catches every exception by design, since the
    record is committed). `pruneuploads` removes the orphan.
- **`Retry-After` (H4).** No `503` carries it, because the length of an
  outage is unknown. Adding it later is additive.
- **Where `WriteRefused` is honoured (H5).** Only from host code that runs
  inside a write: the account guard and its post-write check, actions,
  `AccountManager.set_password`, `rotate_session_token` and the audit
  sink. It answers `409` with the host's code and text. Raised anywhere
  else, it is an unexpected error (`500 internal_error`).

**document: other missing docs.** 0.8 docs only, no code change:
- issue types `invalid` (wrong `current_password`) and `too_long` /
  `value_error` on action requests (findings 14, 38);
- `POST /auth/sign-out-everywhere` and `POST /models/{identity}/actions/{name}`
  in the endpoint table (finding 13);
- the download route's query rules: unknown parameters are ignored, and a
  bad `inline` is `422` (finding 17);
- `invalid_query` as the fallback for an unmapped 4xx (finding 19);
- `SessionStore.clear_expired` in the Protocol docstring, and how each
  optional Protocol member is detected (findings 5, 6);
- `visible_events`' `model_column` and `key_column` (finding 9);
- the `faststudio:theme` storage key (finding 24);
- identity derivation, including schema-qualified tables and single-table
  inheritance (finding 22);
- the effects and `changes` of `action:<name>` events and of every
  `cli:<command>` event (findings 26, 37; frozen in §6).

### 3. The status of `faststudio.exceptions`

`faststudio.exceptions` is a public module:
- `__all__ = ["ConfigurationError", "FastStudioError"]`;
- listed in docs/architecture.md "Public API" and in `FROZEN_MODULES`;
- `FastStudioDeprecationWarning` joins `__all__` in M69 (ADR-0029 §2).

M69 adds `__all__`, the `FROZEN_MODULES` entry and the warning class in one
change, so the module is settled before the warning lands (finding 34).
Both top-level and module paths are covered.

The other modules that define top-level names stay unlisted:
`faststudio.auth.backend`, `faststudio.auth.model_backend`,
`faststudio.security.rate_limit`, `faststudio.cli._io`,
`faststudio.contrib.redis._limiter` and `._sessions` (finding 3). The
covered path of each name is its re-export (`faststudio`, `faststudio.cli`,
`faststudio.contrib.redis`). Making these modules public would freeze
their layout for no user gain.

### 4. Amendments to ADR-0029

- **§1.1:** `faststudio.exceptions` is a public module (§3).
- **§1.3**, the covered wire names, now also include:
  - the request header `X-FastStudio-Filename`, which ADR-0011's 0.5
    review froze and §1.2 already lists (findings 23, 36);
  - the name of the root `faststudio` logger. The warnings of §1.7 and
    §1.8 are delivered through it (finding 32). Child logger names, such
    as `faststudio.audit`, are not covered: a handler on `faststudio` sees
    their records. Record wording is not covered either (§1.6). A one-line
    pin lands in M69.
- **§1.3, environment variables:** these are the variables the installed
  package reads at runtime. `FASTSTUDIO_ALLOW_MISSING_FRONTEND` is a
  build-time switch for contributors (ADR-0002) and is not covered
  (finding 25).

### 5. New option: `ModelAdmin.help_texts` (maintainer decision 2026-12-24)

Implemented in commit 6eb325b.

- **Shape:** `help_texts: ClassVar[Mapping[str, LocalizedText]]`, default
  an empty mapping, listed in `OPTION_NAMES`.
- **Which fields it accepts:** each key is a field the admin exposes,
  including the many-to-many fields listed in `many_to_many`, as for
  `column_labels`. `register()` refuses these with `ConfigurationError`:
  - an unknown field;
  - an excluded field;
  - a relationship that is not in `many_to_many`.
- **Why opt-in.** SQLModel keeps `Field(description=...)` only on the
  Pydantic model, not on the SQLAlchemy column. `FieldMeta.help_text` is
  published to every signed-in admin's browser. Authors write a
  description for API docs or for internal readers, not for that audience.
  So FastStudio never reads `model_fields` (or any Pydantic metadata) by
  itself. A host that wants descriptions as help text maps them explicitly
  in `help_texts`.
- **Precedence:** a `help_texts` entry, then the column `comment`, then
  `null`. A many-to-many field has no comment, so its help text comes only
  from `help_texts`. A plain column comment is published byte for byte as
  before.
- **Localization:** values are `LocalizedText`, resolved per request locale
  like `column_labels` (ADR-0025). The fallback is the request locale, then
  `default_locale`, then `en`. A locale mapping must contain text for
  `default_locale` or `en`, the same rule as for labels.
- **Validation:** at `register()`, through the same checker as labels:
  - text is stripped;
  - blank or empty text is refused, so an empty string cannot hide the
    column comment;
  - control and format characters (Unicode Cc and Cf, `\n` and `\t`
    included) are refused.
- **Length cap:** at most 500 characters per text. Exceeding it is a
  `ConfigurationError` at `register()`; nothing is truncated. Labels keep
  their own cap of 100.
- **Rendering:** the SPA shows help text as plain text, never as HTML, as
  it does for column comments.
- **Contract:** unchanged. `FieldMeta.help_text` keeps its meaning (the
  field's help text). api-contract.md's row names both sources and notes
  that many-to-many fields can now carry one.
- **Stability:** covered from 1.0 under ADR-0029 §1.1, like every
  documented `ModelAdmin` option. The 500 cap counts as a length limit:
  it may only loosen in 1.x.

### 6. Freeze review of values outside earlier reviews

The CLI audit events (findings 26, 37). The keys and value types below are
frozen from 1.0:

| `action` | `effect` | `changes` |
|---|---|---|
| `cli:createadmin` | `created` | `{}` |
| `cli:changepassword` | none | `{}` |
| `cli:syncpermissions` | none | `deleted`: list of the codenames removed |
| `cli:checkusers` | none | `repaired`: list of account ids |
| `cli:pruneaudit` | none | `older_than`: ISO 8601 cutoff; `deleted`: count |
| `cli:pruneuploads` | none | `older_than`, `deleted`, as frozen in 0.5 |
| `cli:clearsessions` | none | `deleted`: count |

`deleted` is a list in one event and a count in the others. The `changes`
keys are read per `action`, so this stays as it is. Renaming would leave
two shapes in every existing audit table.

`action:<name>` events may have effect `updated`, `deleted` or none, with
`changes` in the update or delete form (ADR-0016); this is now documented
and covered.

The hook-exception mapping is frozen as pinned in
`http_hook_exceptions.json`, with the M70 changes of §2.

### 7. Disposition of the M68 audit inputs

| # | Finding | Disposition |
|---|---|---|
| 1 | Exception bases inconsistent | fix (§2) |
| 2 | `faststudio.exceptions` has no `__all__`, not frozen | document (§3) |
| 3 | Public names defined in non-public modules | keep; covered paths are the re-exports (§3) |
| 4 | Literal aliases not exported, mixed naming | keep; values covered, alias names private; exporting later is additive |
| 5 | `SessionStore.clear_expired` not in the docstring | document |
| 6 | Optional-member detection differs | document; `keys` is an async generator, so "callable" is the right test |
| 7 | `Theme` reports positional fields | fix (§2) |
| 8 | Defaults point at private functions | keep; the default behaviour is covered, the function identity is not |
| 9 | `Any` in public signatures | `visible_events`: document. `redis: Any` (optional extra), `type[Any]` for mapped classes and `async_sessionmaker[Any]`: keep (accepted SQLAlchemy surface, ADR-0028) |
| 10 | No positional bool defaults or mutable defaults | confirmed; nothing to do |
| 11 | Duplicate public paths | keep; the same objects, both paths covered; docs use the shorter one |
| 12 | Mixin columns pinned as `MappedColumn` | keep; mixins are for type hints, the schema is covered through `contrib:` |
| 13 | Endpoint table omits two routes; logout rule | document and fix (§2) |
| 14 | Undocumented issue types | document |
| 15 | Upload token max length undocumented | keep, not covered: tokens are opaque (ADR-0029 §1.3) |
| 16 | `ActionRequest` has no `maxItems` | keep; the cap is per `Admin` and published in `MetaResponse.max_action_keys` |
| 17 | Download ignores unknown parameters; bad `inline` is 422 | document; tightening would break clients, and 422 was frozen in 0.5 |
| 18 | Closed response enums | document as open (§2) |
| 19 | Unmapped 4xx maps to `invalid_query` | document |
| 20 | `/favicon.svg` caching | keep; SPA caching headers are not covered |
| 21 | No import feature | not an audit item. ADR-0029 §1.8's "import sizes" stays as forward wording |
| 22 | Identity derivation edge cases | document; changing it would move codenames silently (ADR-0029 §1.5) |
| 23 | `X-FastStudio-Filename` not in ADR-0029 §1.3 | amendment (§4) |
| 24 | `faststudio:theme` undocumented | document |
| 25 | `FASTSTUDIO_ALLOW_MISSING_FRONTEND` | not covered (§4) |
| 26 | `action:<name>` effect, CLI `changes` keys | document and freeze (§6) |
| 27 | Two `API_PREFIX` constants | keep; private duplication, M70 may merge them |
| 28 | CLI exit codes only in prose | keep; documented values are covered, a constant adds nothing |
| 29 | Logout row in the endpoint table | fix (§2) |
| 30 | Baseline replaced wholesale could hide a break | not an audit item; M69 (release skill and CONTRIBUTING: `check` output lists only the cited narrowings) |
| 31 | Checker allows opening a closed request model | not an audit item; M69 adds a security test that every request shape keeps `additionalProperties: false` |
| 32 | Root logger name | amendment (§4): root only; pin in M69 |
| 33 | Adding `FastStudioError` is additive | recorded (§2) |
| 34 | `exceptions.__all__` before M69 | §3: M69 settles both in one change |
| 35 | Tables keyed by defining module | accept the cost: moving a private module is a reviewed pin change, not an API change |
| 36 | ADR-0029 §1.3 amendment line | §4 |
| 37 | CLI `changes` keys need a freeze review | §6 |
| 38 | Undocumented issue types: document or make private | document |
| 39 | Hook-exception HTTP mapping not pinned | done in M68: `http_hook_exceptions.json` pins 33 scenarios (the `hook` family of the audit). It is no longer a precondition of this ADR |
| 40 | Stability helpers duplicated | not an audit item; M69 test hygiene (`tests/stability/_source.py`) |
| 41 | `_http` limits read a private default | not an audit item; M69 test hygiene |
| 42 | `CommonPasswordValidator` state renders `{}` | keep; its public state is the `passwords` property. M69 may pin it |
| – | Computed lookups keyed by expression text | not an audit item; M69 names the feeding constants or pins the tuples |
| – | Final M67 review minors 17 to 21 (`_python_api` callables and slots, list-form `items`, `anyOf` defaults, `AuditEvent` alias guard, `getattr` probing) | not audit items; M69 test hygiene and CONTRIBUTING |
| – | "Deferral 9" (hook-exception mapping pin) | done, same as 39 |
| – | #118 review nits (plan wording, CHANGELOG line, ADR-0029 header amendment line) | not audit items; plan, CHANGELOG and ADR-0029 header edits in the M68 PR |
| H1 | `StoreUnavailable` behaves three ways | document (§2); each behaviour is deliberate (ADR-0017 §8 to §10) |
| H2 | `StorageUnavailable` behaves three ways | document (§2); 503 before the response, abort mid-stream, best-effort delete |
| H3 | `503` after a committed change | fix (§2): post-commit steps are best-effort; a lost session after a password change answers `204` and clears the cookie |
| H4 | No `Retry-After` on `503` | document; adding it later is additive |
| H5 | `WriteRefused` mapped by context; code unchecked | document where it is honoured; fix: `ValueError` for a code outside `RefusalCode` (§2) |
| H6 | Non-string `ActionRefused` message is silent | fix: log a warning (§2) |
| H7 | Not pinned: `SessionStore.touch`, the account-bucket limiter hit | no item to judge; M69 extends the hook pin with a configuration that has an idle timeout and with the account bucket. The behaviour is expected to be the same: `503` before anything is committed |

### 8. Compat snapshots at 1.0

ADR-0029 §5 says the major's ADR names the snapshots it retires or
rewrites. 1.0 removes nothing (§1), so:
- **Retired:** none.
- **Rewritten:** none. `test_v0_1_0.py`, `test_v0_2_1.py`,
  `test_v0_3_1.py`, `test_v0_4_0.py`, `test_v0_5_0.py`, `test_v0_6_0.py`
  and `test_v0_7_1.py` must pass unchanged against 1.0.0 and assert no
  `FastStudioDeprecationWarning`.
- **Kept in 1.x:** they stay in the suite as regression tests although 0.x
  is unsupported after 1.0 (ADR-0029 §3). They are cheap, and each guards
  real user code. Retiring one in 1.x needs an ADR amendment, because it
  removes protection.
- **Added:** `tests/compat/v0_8_0/` and `test_v0_8_0.py` in M72.

If M70 finds a fix that a snapshot observes (for example an exception's
MRO, or a `503` that becomes a `204`), the snapshot keeps its assertion
unless the assertion is the bug being fixed. Any change to a public
assertion comes back to this ADR.

### 9. The 0.8 upgrade guide (docs/upgrading.md, M70)

- **Host helper methods on `ModelAdmin` subclasses must start with `_`**
  (ADR-0029 §1.1). From 1.x, FastStudio may add public hooks in a minor
  release, and `register()` treats any public callable as a possible hook.
  Rename `def make_slug(...)` to `def _make_slug(...)`.
  From 0.8, `register()` logs a warning naming each such method.
- `except FastStudioError` now also catches `ActionRefused`,
  `WriteRefused`, `RateLimiterUnavailable` and `StoreUnavailable`.
- `WriteRefused` accepts only `"last_admin"` and `"self_lockout"`.
- `faststudio.exceptions` is a documented module. Import from it or from
  `faststudio`.
- A custom `AuthBackend` must change `auth_version` when the password
  changes and when the session token rotates (this was already required
  for stateless sessions; it now also backs the store-outage rule).
- `ModelAdmin.help_texts` is new: opt-in help text per field, up to 500
  characters, which beats the column comment. FastStudio never copies
  SQLModel `Field(description=...)` by itself.
- Custom API clients must tolerate unknown `export_formats`,
  `FilterMeta.kind` and `ActionMeta.placement` values. Custom `AuditSink`s
  must accept unknown `source` values.
- During an outage of the session store after a password change, the
  answer is `204` and the session ends; sign in with the new password.
- Run your tests with `-W default::DeprecationWarning` (or under pytest)
  to see FastStudio deprecations (ADR-0029 §2). 0.8 itself deprecates
  nothing.

## Alternatives considered

- **Rename for consistency.** Each candidate was considered and rejected;
  none is wrong, only uneven:
  - `exclude` to `excluded_fields`: Django users know the name.
  - `many_to_many_limits` to match `FieldMeta.max_items`.
  - `Admin(rate_limiter)` to `login_rate_limiter`.
  - `Admin(audit_log)` to `audit_sink`.
  - `changes.deleted` (a list for `syncpermissions`, a count elsewhere).
- **Make duplicate paths private** (finding 11). This would break imports
  that the docs show, for no safety gain.
- **Narrow `Any` annotations** (`visible_events`, `redis`). This is a
  type-checking break for hosts with no runtime gain, and for `redis` it
  would import an optional extra.
- **Make `CliIO.confirm` / `need_terminal` private now.** ADR-0011 already
  says the methods are private, so a rename is internal and needs no
  deprecation. It is left to M70's discretion.
- **Export the Literal aliases** (`Source`, `Effect`, `Placement`, ...).
  This is additive, so it can come in any 1.x minor when a host asks.
- **Include the schema in derived identities.** That changes codenames for
  existing schema-qualified models, which silently revokes grants
  (ADR-0029 §1.5). It is documented instead, with an explicit `identity`
  recommended.
- **Answer `503` for every post-commit failure, documented as "may have
  changed".** It is honest but useless: the client cannot act on it, and
  retrying a password change with the old password fails. Rejected for the
  rule in §2.
- **Map an unknown `WriteRefused` code to `409 conflict`.** This would hide
  a host bug behind a plausible answer. Refusing the code at construction
  surfaces it in the host's own tests.
- **Send `Retry-After` on every `503`.** Any fixed value would be a guess.
  It can be added later without a break.

## Consequences

- 0.8 is mostly documentation plus small additive fixes and pre-1.0 bug
  fixes. Users migrate only host helper names on `ModelAdmin` subclasses
  and, rarely, a `WriteRefused` code outside `RefusalCode`.
- 1.0.0 equals 0.8 minus nothing. M72's removal step is empty.
- Three response enums and the audit `source` become open. This is the
  cheapest time to declare them: from 1.0 a closed enum could only grow
  under `/api/v2`.
- The promise grows by one module (`faststudio.exceptions`), one header
  name, the `faststudio` logger name, the CLI audit `changes` keys and the
  hook-exception mapping.
- A sign-in or password change no longer fails because a limiter reset or
  a post-commit session write failed. Admins see the true outcome.
- The pins and the audit stay in sync through `test_audit.py`. A new
  pinned item without a verdict fails CI, so every later API addition gets
  an explicit verdict row.

## Maintainer decisions (2026-12-24)

The architect's three open questions were put to the maintainer, who
accepted each recommendation:

1. **Shape of 0.8: accepted.** 0.8 deprecates nothing (§1). Its code
   changes are the `FastStudioError` base on the four hook exceptions and
   the `WriteRefused` code check. The rename candidates stay rejected, as
   listed under "Alternatives".
2. **Post-commit failures (H3): accepted.** A step after the commit is
   best-effort and logged, and the answer reports what was committed (§2).
   A limiter reset that fails after a successful sign-in or password
   change is logged and the request succeeds. A lost session after a
   committed password change answers `204` with the session cookie
   cleared. The limiter check before the attempt still fails closed.
3. **Public callables on `ModelAdmin` subclasses: yes.** From 0.8,
   `register()` logs one warning per public callable on a subclass that is
   not a FastStudio hook or option, through the `faststudio` logger and not
   `warnings.warn` (ADR-0029 §1.7 keeps `warnings.warn` for deprecations).
   M70 implements it and tests both the warned and the silent paths.

Settled in this ADR and not put to the maintainer:
- root-logger-only coverage (§4);
- keeping the 0.x snapshots (§8);
- the `help_texts` cap (500, from the implementation, §5);
- the permission codename width: `faststudio_permission.codename` is
  `String(100)`. M70 checks that `register()` refuses a longer codename; if
  it does not, that is a bug fix in M70.

No locked decision is affected.

## Public API at 1.0 (freeze review)

The architect's audit (M68, docs/api-audit-1.0.md) found no renames and
nothing to make private. Frozen at 1.0.0, in addition to everything public
in 0.7.1 and subject to ADR-0029:

- **Modules and names** (pinned in `FROZEN_MODULES`; final pin "at 1.0.0"
  in M72): every module in docs/architecture.md "Public API", plus
  `faststudio.exceptions` (`FastStudioError`, `ConfigurationError`,
  `FastStudioDeprecationWarning`). The top-level `faststudio.__all__` gains
  `FastStudioDeprecationWarning` (M69) and nothing else.
- **Exceptions:**
  - `FastStudioError` is the base of `ConfigurationError`,
    `StorageUnavailable`, `StoreUnavailable`, `RateLimiterUnavailable`,
    `ActionRefused` and `WriteRefused`;
  - the hook exceptions keep the mapping pinned in
    `http_hook_exceptions.json`, with the M70 changes of §2:
    - `409 action_refused`, and `409 last_admin` / `self_lockout`;
    - `503 service_unavailable` before a commit, without `Retry-After`;
    - best-effort, logged steps after a commit.
- **Protocols:** required members as pinned in `python_protocols.json`.
  Optional members, each with its detection rule and documented default:
  - `AuthBackend.faststudio_capabilities`;
  - `AuditSink.prune` and `record_unknown_usernames`;
  - `SessionStore.clear_expired`;
  - `Storage.keys`.
- **Dataclasses:**
  - positional: `AuthenticatedUser` and `RateLimitDecision`; `Chart`,
    `Metric` and `RecentRecords` take `model, title` positionally;
  - keyword-only: everything else, `Theme` included.
- **Options:**
  - every `Admin` keyword as pinned;
  - every `ModelAdmin` option in `OPTION_NAMES`, including `help_texts`
    (new in 0.8, at most 500 characters per text), and the hooks
    `has_view_permission`, `has_create_permission`,
    `has_edit_permission`, `has_delete_permission` and `visible_rows`.
- **CLI:** the seven commands with their flags, and exit codes 0, 1, 2 and
  130.
- **Wire names:**
  - cookies `faststudio_session` and `faststudio_csrftoken`;
  - headers `X-FastStudio-CSRF` and `X-FastStudio-Filename`;
  - `FASTSTUDIO_SECRET_KEY`;
  - the storage keys `faststudio:locale` and `faststudio:theme`;
  - `/admin`, `/api/v1` and `schema_version "1"`;
  - the root `faststudio` logger name.
- **Values:**
  - identity derivation and the permission codenames;
  - audit `action` values and `changes` keys (§6 for the CLI events). The
    `action` set and the `source` set are open; `effect` is closed;
  - the upload key format and argon2id hashes.
- **HTTP contract** (`schema_version "1"`): the baseline in
  `tests/stability/contract/baseline.schema.json`, additive-only.
- **Forward compatibility** (extends ADR-0011 §9 and the 0.5 review):
  clients ignore unknown `export_formats` entries and skip filters and
  actions whose `kind` or `placement` they do not know, in addition to the
  sets that are already open.
- **Not public:**
  - the defining modules of re-exported names (`faststudio.auth.backend`,
    `.auth.model_backend`, `.security.rate_limit`, `.cli._io`,
    `.contrib.redis._*`);
  - `CliIO`'s methods;
  - the private Literal aliases;
  - `SpaConfig`;
  - upload token format and length;
  - SPA caching headers;
  - constraint names in `contrib` tables;
  - `FASTSTUDIO_ALLOW_MISSING_FRONTEND`;
  - child logger names.
- **Evolution:** these would be additive in a 1.x minor:
  - exporting the Literal aliases;
  - new optional Protocol members that FastStudio probes for;
  - new values in the open sets;
  - `Retry-After` on `503`;
  - new `ModelAdmin` hooks (hence the `_` rule for host helpers).
