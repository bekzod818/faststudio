# ADR-0029: Stability promise, deprecation policy and support window

- **Status:** Accepted (2026-12-24, maintainer approval of PR #116 with the
  v1.0 plan). Proposed in M66.
- **Date:** 2026-12-24.
- **Builds on:**
  - ADR-0003 (schema-driven UI, `schema_version`);
  - ADR-0007 (contract codegen);
  - ADR-0011: the freeze reviews "Public API at 0.2.0" through "at 0.5.0",
    and its rules for Protocols and dataclasses;
  - ADR-0023 (storage), ADR-0025 §5 and ADR-0026 §1 (the v0.6 names);
  - ADR-0027 (sync engines).

  Plan: docs/plans/v1.0.md.
- **Amends:**
  - ADR-0003 and ADR-0011, on how a breaking HTTP change is shipped
    (§1.2);
  - CONTRIBUTING.md, on pins (M67, done) and on deprecations (M69, done).
- **Maintainer decisions (2026-12-24):** the support window, the
  deprecation rule, the path to 1.0 and the scope of the promise (plan
  §1). This ADR turns them into rules and changes no code.
- **Locked decisions are kept.** Python ≥ 3.11, SQLAlchemy 2.0 async and
  Pydantic v2 stay locked. §4 says when changing them could be considered.
  Each such change still needs its own ADR, or an amendment to this one,
  and the maintainer's approval.
- **Amendments:** §4 Python, 2026-12-24 (PR #118). §2 type checkers,
  2026-12-24 (maintainer approval, PR #120). ADR-0030 (Accepted) amends
  §1.1 and §1.3. §3 0.x fixes before 1.0.0, 2026-12-24 (maintainer
  approval, PR #125).
- **Erratum (M72, PR #125, approved by the maintainer):** §3 "a
  `release/1.N` branch is cut at the `v1.N.0` tag" means the latest
  `v1.N.x` tag, so patches already released from `main` are kept. No
  decision changes.
- **Erratum (M73, PR #126, approved by the maintainer):** §3 "embargoed security
  fixes": they skip TestPyPI, which would publish the patched wheel during
  the embargo, and are merged, tagged and published to PyPI in one
  sitting, before the advisory. No decision changes.

## Context

FastStudio is Alpha (`Development Status :: 3 - Alpha`). The README says
the public API may change in any 0.x release until 1.0. `SECURITY.md`
supports only the latest 0.x minor. ROADMAP v1.0 asks for three things: a
stable public API, a deprecation policy, and long-term support for the
latest minor.

Some of this already exists informally:
- **Python names.**
  - In a public module, the public names are exactly its `__all__`.
  - `tests/unit/test_package.py` pins the modules (`FROZEN_MODULES`: 29
    modules, 94 names) and the 17 top-level exports
    (`test_public_api_is_explicit`). Measured on `main` at `844990a`.
  - The 0.5 signatures are pinned too (`V0_5_SIGNATURES`).
  - Every change so far went through a freeze review (ADR-0011) or a
    feature ADR.
  - ADR-0011 already freezes released Protocols. They may grow only through
    optional members that FastStudio probes for.
- **HTTP API.**
  - `/api/v1` is documented in `docs/api-contract.md`.
  - `schemas/contract` is exported to JSON Schema and TypeScript, and CI
    fails when the generated files drift from the models (ADR-0007). That
    check catches drift, not compatibility: removing a field regenerates
    cleanly and stays green.
  - Metadata carries `schema_version "1"`.
- **No rule for taking anything away.**
  - Nothing public has been removed since 0.1.
  - `src/` has no `warnings.warn`; `admin.py` reports host misuse through
    `logger.warning`.
  - There is no deprecation warning class, no removal window, and no rule
    for raising the Python or dependency floors.
  - `pyproject.toml` already turns every warning into an error in the test
    suite (`filterwarnings = ["error"]`).

A 1.0 release is a promise. Without written rules, every later change
re-opens the questions "is this breaking, and how do we ship it?".

## Decision

### 1. What the stability promise covers (from 1.0.0)

"Covered" means a breaking change is allowed only in a major release (2.0),
except under the security exception in §1.7 and the hardening rule in
§1.8.

#### 1.1 The Python API

- **Names.** The public names of the public modules are covered: exactly
  each module's `__all__`, as pinned in `tests/unit/test_package.py` and
  listed in `docs/architecture.md` "Public API". The audit (plan M68)
  settles which modules are public, including `faststudio.exceptions`. The
  documented behaviour of those names is covered too.
- **Signatures** of public callables, `Admin` included:
  - the names, order and kinds of the existing positional parameters are
    frozen;
  - a new parameter is keyword-only and has a default;
  - a default value does not change;
  - accepting fewer types or a narrower range is breaking, and accepting
    more is not;
  - return types may only narrow.
- **`ModelAdmin`.** The class attributes and hooks documented in
  `docs/configuration.md` are covered, with the same rules. Two more rules
  apply:
  - **Host methods.** FastStudio may add public hooks to `ModelAdmin` in a
    1.x minor, and `register()` accepts any public callable on a subclass.
    So host helper methods on a `ModelAdmin` subclass must start with `_`.
    The docs say so from 0.8 on.
  - **A renamed option** raises `ConfigurationError` when both the old and
    the new name are set.
- **Protocols that hosts implement** (`AuthBackend`, `RateLimiter`,
  `Storage`, `SessionStore`, `AuditSink`, `AccountGuard`, the capability
  protocols):
  - their required members are frozen;
  - they grow only through optional members that FastStudio detects, each
    with a documented default (the ADR-0011 rule, now 1.x policy).
- **Dataclasses that hosts construct or receive:**
  - a positional dataclass (for example `AuthenticatedUser` and
    `RateLimitDecision`) gains fields only at the end, each with a default;
  - a keyword-only dataclass gains fields only with defaults;
  - fields are never removed or renamed.
- **Literal and enum types passed to host code** (for example
  `WriteAction` and `RefusalCode`) may gain values only where their docs
  say the set is open.
- **Exceptions.** Covered are:
  - the documented exception classes and their base classes;
  - the cases that raise them;
  - the exceptions hosts raise from hooks (`ActionRefused`,
    `WriteRefused`, `StorageUnavailable`, `StoreUnavailable`,
    `RateLimiterUnavailable`), together with their HTTP mapping.

  A new exception raised on an existing path must subclass the one raised
  there before.
- **Hook argument types** are covered, for example `AsyncSession` in every
  hook (ADR-0027).

#### 1.2 The HTTP API, `{base_url}/api/v1`

- **What is covered** is everything `docs/api-contract.md` documents:
  - the routes and methods, and the status codes they answer with;
  - query parameter names;
  - request and response JSON;
  - the headers it documents (today `Content-Disposition`,
    `X-FastStudio-Filename` and the CSRF header);
  - error `code` and issue `type` values;
  - the limits it documents (today the `q` length and the page-size cap);
  - `schema_version "1"`.

  Behaviour that is real but not yet in `api-contract.md` is documented
  there in M67, before it is pinned. That covers `Vary: Accept-Language`
  and `Content-Language` with several locales (ADR-0025), and the list
  offset cap (`max_list_offset`) with its `400`. Only from then on is it
  covered.
- **Additive changes are not breaking:**
  - new routes and new optional request fields or parameters;
  - new response fields;
  - new values in sets that `api-contract.md` "Forward compatibility"
    declares open;
  - a new error `code` for a new failure mode.

  Clients handle an unknown error `code` by its HTTP status;
  `api-contract.md` says so from M66.
- **Breaking changes:** removing or renaming anything, changing a meaning
  or a status code, adding a required request field, narrowing an accepted
  type or enum, and tightening a limit. These need a new path,
  `/api/v2`, with `schema_version "2"`, and only in a major release.
  - This amends ADR-0003 and ADR-0011, which required only `"2"`.
  - The ADR for 2.0 decides whether 2.0 still serves `/api/v1`.
  - Security limits may still tighten in a 1.x minor under §1.8. They keep
    their documented status and error `code` (for example
    `400 invalid_query`, `413 payload_too_large`, `422 export_too_large`
    or `429`), so no new status code appears without notice.
- **Not covered:**
  - the human-readable `message` and `msg` texts, which are localized
    (ADR-0025);
  - the generated JSON Schema and TypeScript files themselves: their
    `$defs` names and how Pydantic formats them. The wire format is what
    is promised.
  - the SPA config block (`SpaConfig`), because the backend and the SPA
    ship in the same wheel. `api-contract.md` says so from M66.

#### 1.3 CLI, configuration and wire names

These are covered:
- the `faststudio` commands, with their documented flags and exit codes;
- the `FASTSTUDIO_` environment variables (today `FASTSTUDIO_SECRET_KEY`);
- the cookie names (`faststudio_session`, `faststudio_csrftoken`);
- the CSRF header (`X-FastStudio-CSRF`);
- the browser storage keys (the `faststudio:` prefix);
- the default mount path `/admin`.

The contents of cookies and tokens are opaque. A change that signs every
user out (a new token format) is allowed in a minor release, with a
CHANGELOG entry.

#### 1.4 Supported Python and dependency versions

The supported versions change only as §4 says.

#### 1.5 Data in the host's database and storage

- **The table schemas of the `contrib` models** (`contrib.auth`,
  `contrib.audit`, `contrib.sessions`).
  - A 1.x minor may add a table, or add a column that is nullable or has a
    server default; the CHANGELOG then gives the DDL.
  - Removing or renaming a table or column, or tightening a constraint, is
    breaking.
- **The values FastStudio writes and reads back:**
  - how a model's identity is derived, and the permission codenames
    `<identity>.<action>`.
    - A change here would silently revoke access (existing grants stop
      matching) or grant it (a new or renamed model inherits a stale
      codename), so it is security-relevant.
    - Any such change, under §1.7 or in a major release, must either fail
      loudly at startup or ship a data migration.
  - the audit `action` values and `changes` keys, as frozen in ADR-0011's
    0.3–0.5 freeze reviews. Hosts build alerts and SIEM rules on them, so
    a silent change would blind those rules.
  - the stored upload key format;
  - password hashes.
    - The hash parameters may change, and hashes may be upgraded when a
      user signs in.
    - Every hash that was valid before must still verify, except under
      §1.7, for example to retire a broken scheme.

#### 1.6 Not covered

These may change in any minor release. The CHANGELOG still says when they
do.
- Private modules and names, and anything with a `_` prefix. That includes
  `faststudio.api` and `faststudio.schemas.contract` as Python modules.
- The SPA: its layout, look, components, the `--fs-` CSS custom properties
  and the generated TypeScript. The `Theme` options (ADR-0026) are Python
  API and are covered.
- The wording of log records, error messages and CLI output. `RateLimiter`
  keys are opaque, as already documented.

#### 1.7 Security exception

- **Scope.** A minor or patch release, a backport included, may break a
  covered use only to close a vulnerability.
  - **What counts:** a GitHub security advisory (GHSA, draft or published)
    or a CVE that the maintainer confirms is a vulnerability.
  - **Who decides:** the maintainer. The security review is input to that
    decision, not the decision itself.
  - **Coordinated disclosure:** the fixed releases usually ship before the
    advisory is published.
- **What is not a vulnerability:** a change of protocol or format, such
  as switching cookie names to the `__Secure-` prefix. It goes through
  deprecation (§2). Security defaults may still tighten in a minor release
  under §1.8.
- **How it breaks.** It prefers a loud failure, a `ConfigurationError` at
  startup, over a silent change in behaviour.
- **What it may do to dependency floors.** It may raise a dependency floor
  in a patch release when the fix needs it.
- **Warnings in a patch release.** A patch under this section may add a
  warning about an insecure configuration (for example
  `secure_cookies=False`), although §2 otherwise lands deprecation
  warnings only in minor releases.
  - The warning is a `faststudio` log record, as `admin.py` already
    reports host misuse with `logger.warning`.
  - It is never a `warnings.warn`: that would fail every host test suite
    that runs with `-W error`, which is a break in a patch.
- **Records.** The CHANGELOG marks it **Security** and says what to change,
  and `SECURITY.md` states the exception.

#### 1.8 Security hardening of defaults

§1.1 and §1.2 freeze defaults, accepted ranges and limits. Under them, no
security default could tighten until 2.0. This section is the exception
for defaults that exist to protect the host.

- **What it covers.** These may tighten in a 1.x minor release:
  - the security headers and the CSP;
  - cookie attributes;
  - session lifetime and idle timeouts;
  - password-hash cost;
  - the documented secret-strength rule, that is, the minimum length of
    `FASTSTUDIO_SECRET_KEY`. The constants that implement it stay private.
  - rate limits;
  - size and length limits: the `q` length, the list offset cap, upload
    and import sizes, and the built-in ceiling on `max_page_size`. A
    value the host sets explicitly is Python API under §1.1 and is never
    lowered behind the host's back.
- **Conditions:**
  - It ships only in a minor release, never in a patch, except under §1.7.
  - It has a CHANGELOG **Security** entry that names the old and the new
    value.
  - It keeps a documented way to restore the old value where that is
    feasible and safe (an `Admin` argument or a `ModelAdmin` option).
  - It fails loudly when a host's configuration can no longer start, for
    example a secret that is now too short.
  - **Warning first.** When the tightened value would stop a configuration
    that starts today, the previous minor release warns first, through the
    `faststudio` logger at startup. Examples are a secret that becomes too
    short, or a cookie-attribute option whose least strict value is no
    longer accepted. §1.7 skips this step.
  - **Changes that let the app still start** keep only the conditions
    above. Examples are headers, CSP, session lifetime and hash cost.
- **What it does not cover.** Renaming or removing a name, a route or a
  wire name. Those still follow §2.

### 2. Deprecation policy

- **Warning class.** A deprecated name, argument, option, flag or
  behaviour keeps working and emits `FastStudioDeprecationWarning`.
  - **The class.** It is new and public, defined in
    `faststudio.exceptions` and re-exported from `faststudio`.
  - **What it subclasses.** It subclasses `DeprecationWarning`, as
    SQLAlchemy's and Pydantic's deprecation warnings do. It does not
    subclass `FastStudioError`.
  - **When it is shown.** Under PEP 565 a `DeprecationWarning` is shown
    only for code in `__main__`, under pytest, or with
    `-W default::DeprecationWarning`. The upgrade guides tell users to run
    their tests that way.
  - **Its message** names what is deprecated, the replacement and the
    removal version, for example: "…; use X instead. Removed in 2.0."
  - **`stacklevel`** points at the caller's line.
  - **Startup-time options** (`ModelAdmin` attributes, `Admin` arguments)
    warn once, at `register()` or `Admin()`.
  - **Repeated warnings** for other calls are left to Python's warning
    filters.
  - **Type checkers** (amended 2026-12-24, PR #120). A deprecation never
    turns type-checked host code into an error under the checkers' default
    settings: a mypy or pyright error in host code that used the old name
    is a break under §1.1. Where PEP 702 applies (functions, methods,
    classes, overloads, module aliases), type checkers also see the old
    name as deprecated:
    - a renamed keyword keeps the old parameter, or adds an overload
      marked `@deprecated`;
    - a deprecated callable is marked `@deprecated`;
    - a deprecated alias has a `TYPE_CHECKING` declaration marked
      `@deprecated`.

    Renamed `ModelAdmin` options and CLI flags need only the runtime
    warning.
- **When a deprecation lands.** Deprecations land only in minor releases,
  never in patches.
- **Window.** The warning ships in at least one minor release published
  before the release that removes the thing. The deprecating minor counts.
  - **In 1.x,** a deprecated thing is removed only in the next major
    release (2.0), so no public name is removed in a 1.x release. That
    holds whichever 1.x minor deprecated it.
  - **Before 1.0,** what the API audit retires is deprecated in 0.8.0
    (the deprecating minor) and removed in 1.0.0, so 1.0 starts without
    legacy shims.
- **Behaviour changes** follow the same path:
  - the old behaviour stays the default and warns when someone relies on
    it;
  - the new behaviour is opt-in;
  - the default flips only in a major release, except a security default
    under §1.8 or a change under §1.7.
- **What every deprecation must have:**
  - a CHANGELOG **Deprecated** entry with the migration;
  - a row in `docs/deprecations.md`: what, since, removed in,
    replacement;
  - a test that asserts the exact warning with `pytest.warns`;
  - a test that the old path still works.
- **No silent breaks.** A change these rules call breaking is not merged
  into a 1.x branch, whatever the reviewer verdicts are. A change under
  §1.7 or §1.8 that meets its conditions is not breaking for this rule.

### 3. Support window and branches

- **The latest 1.x minor** gets all fixes, released as patch versions.
- **Each earlier 1.x minor** gets security fixes only, until 6 months
  after its immediate successor's release.
  - For example, 1.0 is supported until 6 months after 1.1 ships, even if
    1.2 ships before then.
  - In practice there are at most two security-only minors at a time, and
    usually one.
- **0.x** is unsupported from the day 1.0.0 is released, 0.8 included.
  Until then the latest 0.x minor gets fixes, as today, while `main` is on
  0.x. *(Amended 2026-12-24, PR #125.)* Once `main` carries a 1.0.0
  pre-release, there are no 0.x patch releases: a fix found before 1.0.0
  ships in the next 1.0.0 pre-release or in 1.0.0, because `release.yml`
  builds only `main` or a `release/1.N` branch.
- **Branches:**
  - Patches come from `main` while `main` has nothing unreleased beyond the
    patch.
  - Otherwise a `release/1.N` branch is cut at the latest `v1.N.x` tag
    *(erratum, PR #125)*. The fix is
    cherry-picked onto it, it goes through the usual gate and TestPyPI, and
    it is tagged from that branch.
  - The release skill and `release.yml` take the ref as a parameter, not a
    hard-coded `main`.
  - `release.yml` refuses to build any ref other than `main` or a
    `release/1.N` branch. Tags are checked as today.
  - Protecting `release/*` branches is a GitHub settings change that the
    maintainer makes. It must be in place before the first release from a
    `release/*` branch; until then such a release is not made.
  - **Embargoed security fixes** are prepared in the GHSA's private fork,
    not in a public PR. They are released on every supported line at the
    same time, before the advisory is published. They skip TestPyPI and
    are merged, tagged and published to PyPI in one sitting *(erratum,
    PR #126)*.
- **Where the dates are published.** `SECURITY.md` carries the table and
  the dates from 1.0.0 on. The ADR for 2.0 sets the 1.x end-of-life date.

### 4. Python and dependency versions

§4 sets the earliest point and the conditions only. Each change below still
needs its own ADR amendment or ADR, and the maintainer's approval, because
the versions are locked decisions.

- **Python.**
  - A version is dropped only in a minor release, and only after its
    upstream end of life. Python 3.11 reaches end of life in 2027-10.
  - A new Python version is added in a minor or patch release, once CI
    tests it and the classifiers list it.
  - **Amendment, 2026-12-24 (maintainer decision, PR #118):** Python 3.14
    is added to CI and the classifiers. 1.0 keeps Python 3.11; dropping it
    after its end of life (2027-10) needs a further amendment in a 1.x
    minor. Python 3.15 is not added yet.
- **Runtime dependency floors** (FastAPI, Starlette, SQLAlchemy, Pydantic
  and the optional extras):
  - A floor is raised only in a minor release, with a CHANGELOG
    **Changed** entry. The exception is §1.7, which may raise one in a
    patch.
  - The upper bounds on SQLAlchemy and Pydantic (`<3`) stay.
  - A new major of either could be considered in a 1.x minor only if the
    public API stays the same for users. Otherwise it waits for a
    FastStudio major.
- **Floors are tested.** The `lowest dependencies` CI job tests the core
  floors, and the Redis job tests redis-py 5.0, the `redis` extra's floor.
  - No job combined redis 5.0 with the core floors, because the lowest job
    installed only the `excel` extra. M67 closed that gap: the lowest job
    now installs both extras at their floors and runs against Redis.

### 5. How the promise is enforced

Before 1.0, the plan adds tests that turn the promise into CI failures
(plan M67). They include at least the following; plan §2.1 has the full
list.
- the existing `FROZEN_MODULES` and top-level-export pins;
- a signature snapshot that records each parameter's kind and default, for
  `Admin`, `ModelAdmin` and every public function and dataclass,
  extending `V0_5_SIGNATURES`;
- the Protocol members;
- a frozen 1.0 baseline of `contract.schema.json`, with a test that allows
  only additive changes:
  - no removed properties;
  - no new required request fields;
  - no narrowed types or enums on request models;
- a table of HTTP routes, status codes and error codes;
- a CLI command and flag table;
- the wire-name constants;
- the public exception classes and their bases, and the values of public
  Literal types;
- the `contrib` table schemas and the stored values in §1.5.

Changing a pin is a reviewed public API change, as `FROZEN_MODULES` is
today (CONTRIBUTING.md).

- **Compat snapshots.** Every minor release adds one: a frozen copy of the
  README and the examples, run against `main` in `tests/compat/`.
  - **Within a major,** snapshots of supported versions never go red.
  - **What is frozen** is the vendored files and the public behaviour the
    snapshot asserts. Its test harness may use private FastStudio helpers,
    for example `faststudio._sync_engine.THREAD_NAME_PREFIX`, and follows
    their refactors. Changing a public assertion is a change to the
    promise.
  - **They assert only covered behaviour.** The one exception is the few
    `SpaConfig` keys the SPA needs; they never check the whole block.
  - **When they use deprecated API,** a snapshot asserts the exact
    expected `FastStudioDeprecationWarning`s with `pytest.warns`. It does
    not filter them out.
  - **At a major release,** the major's ADR names the snapshots it retires
    or rewrites. For 1.0 that is ADR-0030.
- **The release skill** gains a step: a 1.x minor or patch has no
  **Removed** entry and no breaking **Changed** entry in the CHANGELOG.
  The exceptions are **Security**-marked entries under §1.7 or §1.8.

## Alternatives considered

- **Support only the latest minor (the 0.x rule).** This costs the least,
  but it leaves an app that cannot upgrade at once without security fixes.
  The maintainer rejected it (2026-12-24).
- **A designated LTS minor with 12 months of support.** This needs
  long-lived backport branches, which is too much for one maintainer now.
  It could come later with its own ADR.
- **Removal in any 1.x minor after one minor of warnings.** That breaks
  what a SemVer major version means. Rejected.
- **Per-version warning classes**, Django style. These are not needed
  while removals happen only at majors and the message names the version.
- **`FutureWarning`.** It is aimed at end users, not developers, and would
  show in production logs. Rejected.
- **Freezing the SPA look and the `--fs-` tokens.** That would block design
  work, and theming is already covered by `Theme`. Rejected.
- **Going straight to 1.0 without a 0.8 deprecation release.** The audit's
  renames would land with no warning period. The maintainer rejected it in
  favour of an 0.8 cleanup release.

## Consequences

- **Users** get a written contract: what they can rely on, how long a
  release gets fixes, and how much warning comes before a removal. That
  warning is at least one minor release, and in 1.x removal happens only
  in a major release.
- **0.8 gets no security window after 1.0.0 ships.** Users on 0.8 must
  move to 1.0, which removes only what 0.8 warned about.
- **Maintenance cost:**
  - security backports to one or two earlier minors, for 6 months each;
  - deprecated code kept until 2.0;
  - the rest is mechanical: pins, snapshots and the release checklist.
- **A higher bar for new public API.** Every new name, Protocol member or
  stored value is a promise until 2.0. That is why the audit (plan M68)
  comes before 1.0: it is the last cheap chance to rename things or make
  them private.
- **Host code may need a small change.** Helper methods on `ModelAdmin`
  subclasses must start with `_` (§1.1), which the 0.8 upgrade guide calls
  out.
- **The SPA stays free to change.** Theming is stable through `Theme`.
