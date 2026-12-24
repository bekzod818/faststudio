# Stability and support

This page says what you can rely on from FastStudio 1.0 onwards, how a
change that would break your app reaches you, and how long each release
gets fixes. The full rules, with their reasons, are in
[ADR-0029](adr/0029-stability-deprecation-and-support.md); the 1.0 review
of every public name is in [ADR-0030](adr/0030-public-api-at-1-0.md) and
the [API audit](api-audit-1.0.md).

1.0 removes only what 0.8 warned about, and the 1.0 API review renamed and
removed nothing, so 0.8 has no deprecation warnings and an app that runs on
0.8 without warnings runs unchanged on 1.0. There are no 0.8.x patch
releases: a fix found before 1.0.0 ships in the next 1.0.0 pre-release or in
1.0.0 (ADR-0029 §3).

## What is covered

From 1.0.0, a covered thing changes in a way that breaks your app only in
a major release (2.0). Two exceptions, both described below, are
vulnerability fixes and the tightening of security defaults.

- **The Python API.**
  - The names in `__all__` of the public modules listed in
    [Architecture](architecture.md) ("Public API"), and their documented
    behaviour. `faststudio.exceptions` is one of those modules.
  - Signatures: a new parameter is keyword-only and has a default, and a
    default value never changes.
  - The `ModelAdmin` options and hooks documented in
    [Configuration](configuration.md).
  - The required members of the protocols you implement (`AuthBackend`,
    `Storage`, `SessionStore`, `RateLimiter`, `AuditSink`, ...). They grow
    only through optional members with a documented default.
  - The exceptions FastStudio raises, and the HTTP answer that each
    exception raised by your hooks turns into.
- **The HTTP API**, `{base_url}/api/v1`, as [API contract](api-contract.md)
  documents it: routes, status codes, request and response JSON, error
  codes and issue types, and the documented headers and limits. New
  routes, new response fields and new values in sets documented as open
  are not breaking, so a client must ignore what it does not know and
  handle an unknown error `code` by its HTTP status.
- **The CLI and wire names:**
  - the `faststudio` commands, flags and exit codes;
  - the documented `FASTSTUDIO_` environment variables;
  - the cookie names and the `X-FastStudio-CSRF` and
    `X-FastStudio-Filename` headers;
  - the `faststudio:` browser storage keys;
  - the default mount path `/admin`;
  - the root logger name `faststudio`, which carries FastStudio's startup
    and security warnings (its child loggers are not covered).
- **Data in your database and storage:** the `contrib` table schemas,
  model identities and permission codenames, audit `action` values and
  `changes` keys, the upload key format, and password hashes. Every hash
  that verified before still verifies.

## What is not covered

These may change in any minor release, and the CHANGELOG says when they
do:
- private modules and names, and anything starting with `_`;
- `faststudio.api` and `faststudio.schemas` as Python modules (the HTTP API
  and its JSON contract are covered), and `SpaConfig`, the configuration
  block the admin page passes to its own frontend;
- child logger names such as `faststudio.api`;
- `FASTSTUDIO_ALLOW_MISSING_FRONTEND`, a development switch;
- the admin UI's layout and look, the `--fs-` CSS custom properties and
  the generated TypeScript (the `Theme` options are covered);
- the wording of log records, error messages and CLI output;
- the contents of cookies and tokens. A new token format that signs
  everyone out may ship in a minor release.

## Your `ModelAdmin` helper methods need a `_` prefix

A 1.x minor release may add a new hook to `ModelAdmin`. If your subclass
already has a public method with that name, FastStudio would call it. So
name helper methods with a leading underscore:

```python
class ArticleAdmin(ModelAdmin, model=Article):
    def _slug_for(self, title: str) -> str:  # not slug_for
        ...
```

## How deprecations work

When something covered is renamed or retired, the old way keeps working
and emits `faststudio.FastStudioDeprecationWarning`, a subclass of
`DeprecationWarning`. The message names the replacement and the release
that removes it, and it points at your line of code. Options and `Admin`
arguments warn once, when the admin starts.

- Deprecations land only in minor releases, never in patches.
- A deprecated thing is removed in the next major release (2.0), never in
  a 1.x release.
- Setting an old option name and its new name together is an error at
  startup.
- Type checkers (mypy, pyright) keep accepting code that uses a deprecated
  name with their default settings. Where Python allows it (functions,
  classes, keyword arguments, module names), they also flag the name as
  deprecated.
- A behaviour change keeps the old behaviour as the default, with a
  warning, until the next major release.

Python shows `DeprecationWarning` only in `__main__` and under test
runners, so run your tests with the warnings turned into errors. Use
pytest's own `-W` option: it imports `faststudio` to find the class.
Python's `python -W` reads its filters before any package is imported, so
it ignores a filter that names `faststudio.FastStudioDeprecationWarning`.

```bash
pytest -W error::faststudio.FastStudioDeprecationWarning
```

or in `pyproject.toml`:

```toml
[tool.pytest.ini_options]
filterwarnings = ["error::faststudio.FastStudioDeprecationWarning"]
```

A deprecated `faststudio` CLI flag prints a `Warning:` line to stderr
instead; warning filters do not apply to it.

[Deprecations](deprecations.md) lists everything currently deprecated, and
[Upgrading](upgrading.md) gives the steps for each release.

## Security exceptions

- **Vulnerability fixes.** To close a vulnerability that the maintainer
  confirms (a GitHub security advisory or a CVE), a minor or patch release
  may break a covered use. Where it can, it fails loudly at startup rather
  than change behaviour silently, and the CHANGELOG marks it **Security**,
  cites the advisory and says what to change.
- **Tighter security defaults.** A 1.x minor release may tighten the
  security headers and CSP, cookie attributes, session lifetimes,
  password-hash cost, the secret-strength rule, rate limits and size
  limits. The CHANGELOG names the old and the new value in a **Security**
  entry, a way to restore the old value is kept where that is safe, and a
  value you set yourself is never lowered behind your back. When the new
  value would stop an app that starts today, the release before warns
  first through the `faststudio` logger.
- **Insecure-configuration warnings in a patch release** are log records
  on the `faststudio` logger, never Python warnings, so they cannot fail
  a test suite that runs with `-W error`.

## Support window

- The latest 1.x minor release gets all fixes, as patch releases.
- Each earlier 1.x minor release gets security fixes for 6 months after
  the next minor release ships.
- 0.x is no longer supported once 1.0.0 is released.

[Security policy](https://github.com/bekzod818/faststudio/security/policy)
explains how to report a vulnerability and carries the table of supported
releases and their dates.

## Python and dependency versions

- A Python version is dropped only in a minor release, after its upstream
  end of life. 1.0 supports Python 3.11 to 3.14.
- A dependency's minimum version is raised only in a minor release, except
  when a security fix needs it.
- SQLAlchemy and Pydantic keep their `<3` upper bounds.
