# Contributing to FastStudio

Thanks for helping! This guide covers setup, workflow and the quality bar.

## Prerequisites

- Python 3.11+ and [uv](https://docs.astral.sh/uv/)
- Node.js 22 or 24 LTS and [pnpm](https://pnpm.io/) (only needed to work on the UI or build wheels)

## Setup

```bash
git clone https://github.com/bekzod818/faststudio && cd faststudio
uv sync                                 # Python env + dev tools
pnpm -C frontend install                # frontend deps
uv run pre-commit install               # git hooks (incl. commit-msg)
pnpm -C frontend build                  # build the SPA into src/faststudio/static
```

## Everyday commands

| Task | Command |
|---|---|
| Python tests + coverage | `uv run pytest --cov` |
| PostgreSQL tests (throwaway database; skipped without the variable) | `FASTSTUDIO_TEST_POSTGRES_URL=postgresql+asyncpg://user@localhost/faststudio_test uv run pytest -m postgres` |
| MySQL tests (throwaway MySQL 8.4 database; skipped without the variable) | `FASTSTUDIO_TEST_MYSQL_URL=mysql+aiomysql://user:password@127.0.0.1/faststudio_test uv run pytest -m mysql` |
| Lint / format | `uv run ruff check . && uv run ruff format .` |
| Type check | `uv run mypy` |
| Frontend lint / test | `pnpm -C frontend lint && pnpm -C frontend test` |
| Frontend dev server | `pnpm -C frontend dev` |
| E2E | `pnpm -C frontend build && pnpm -C frontend test:e2e` (starts `examples/basic --ephemeral`) |
| Example app | `uv run python -m examples.basic` (see `examples/basic/README.md`) |
| Build wheel | `pnpm -C frontend build && uv build && uv run python scripts/verify_wheel.py dist/*.whl` |
| Docs website preview (http://127.0.0.1:8000) | `uv run --only-group docs mkdocs serve` |
| Docs website check (as CI) | `uv run --only-group docs mkdocs build --strict && uv run --only-group docs python scripts/check_docs_site.py site` |

## Test databases

SQLite always runs. PostgreSQL and MySQL tests run when their URL is set
(tables are dropped and recreated, so the database name must end in
`_test`; see `tests/_databases.py`). CI runs `-m postgres` against
PostgreSQL 17 and `-m mysql` against MySQL 8.4 LTS, and fails if any of
those tests is skipped.

- **MySQL driver: `aiomysql[rsa]`** (dev dependency only). We chose it over
  `asyncmy` because it is pure Python on top of PyMySQL (wheels on every
  platform and Python version, no compiler), is maintained under aio-libs,
  and is a dialect SQLAlchemy documents and tests (`mysql+aiomysql`). The
  `rsa` extra brings `cryptography`, which MySQL 8.4's default
  `caching_sha2_password` authentication needs.
- One MySQL test creates a trigger. With binary logging on (the default), a
  user without SUPER may not. **Only on a throwaway local test server**, run
  `SET GLOBAL log_bin_trust_function_creators = 1` as root (or start the
  container with `--log-bin-trust-function-creators=1`); the CI job does the
  same on its throwaway service. Never change this on a server holding real
  data: FastStudio itself never needs it.
- Do not share one `*_test` database between test runs that execute at the
  same time: each run drops the tables.

## Workflow

1. Open or pick an issue; for anything touching the public API, discuss first.
   Breaking or architectural changes need an ADR in `docs/adr/`.
2. Branch from `main` (`feat/...`, `fix/...`, `docs/...`).
3. **Write tests first**, then the implementation.
4. Keep commits small and use [Conventional Commits](https://www.conventionalcommits.org/)
   (`feat(api): add choices endpoint`). The commit-msg hook enforces this.
5. Update docs and `CHANGELOG.md` under **Unreleased**.
6. Open a PR using the template. CI must be green.

## Quality bar

- `mypy --strict` clean, no `type: ignore` without an error code and a reason.
- Backend coverage ≥ 90 %; security-relevant code is tested for both the
  allowed and the rejected path.
- Never weaken a security check or skip a test to make CI pass.
- `tests/compat/v0_1_0/` is a frozen copy of the v0.1.0 README quickstart and
  `examples/basic`. Never edit it: `tests/compat/test_v0_1_0.py` checks its
  hashes and proves that v0.1 apps keep working unchanged.
- `tests/stability/` pins the covered surface (ADR-0029 §5): committed
  tables under `tests/stability/tables/` of the Python API (signatures,
  Protocols, exceptions, `Literal` values), the HTTP API (routes, error
  codes, limits, headers), the CLI, wire names, the `contrib` table
  schemas and stored values, plus a frozen copy of the contract schema
  (`tests/stability/contract/`). When a test there fails, the change is a
  change to what users rely on. If it is intended and ADR-0029 allows it,
  run `uv run python -m tests.stability --write` (and, for an additive
  contract change, `uv run python -m tests.stability.contract_baseline
  --write`, which refuses a breaking one), and say so in the PR.
  - The baseline is never replaced wholesale. Run
    `uv run python -m tests.stability.contract_baseline` first and quote
    its output in the PR: the reviewer checks that every listed difference
    is additive or cited under ADR-0029 §1.7 or §1.8.
  - Optional members of host protocols are probed only with `getattr` or
    `hasattr` (the stability ratchet reads those); a new probe needs an
    entry in `tests/stability/_python_api.py` with its reason.
- `docs/api-audit-1.0.md` gives every pinned item a verdict
  (`tests/stability/test_audit.py`). A new pinned item needs its own row,
  without `*`. `tests/stability/audit_items.txt`, the item list frozen at
  M68, changes only through `uv run python -m tests.stability._audit
  --write`; that is a reviewed public-API change, and the reviewer checks
  every added id.
- Tests dispose every engine and close every connection they open; engine
  fixtures are function-scoped and dispose the engine in their teardown. A
  guard in `tests/conftest.py` (`tests/_leaks.py`) fails the test that leaves
  an aiosqlite connection open, instead of a random later test.
- Never commit `src/faststudio/static/` (built output).
- Every text the admin UI shows comes from `frontend/src/i18n/en.ts`, read
  with `t()`, `plural()` or `rich()` from `useI18n()` (or `translate()`
  outside React). Add the key to `en.ts` and the same key, placeholders and
  plural forms to `uz.ts` and `ru.ts` (in a plural entry, `{name}` and
  `{plural}` are one host-noun slot: a locale may use either throughout);
  `catalogs.test.ts` checks them and
  `literals.test.ts` fails on hard-coded English.
- Public API changes are deliberate. The public modules are listed in
  `docs/architecture.md` ("Public API"); in a public module the public names
  are exactly its `__all__`, everything else (and every other module, such as
  `faststudio.api`) is private. `tests/unit/test_package.py` pins each
  `__all__`; renaming or removing a public name needs an ADR.
- Helper methods on a `ModelAdmin` subclass start with `_`: a later minor
  release may add a hook with the same name (ADR-0029 §1.1).

## Stability rules (from 1.0)

[Stability and support](docs/stability.md) is the user-facing summary of
ADR-0029. When a change touches anything it covers:

- **Deprecate, don't break** (§2). The old name, argument, option or flag
  keeps working and warns with `FastStudioDeprecationWarning` through the
  private helper in `faststudio/_deprecation.py`, which names the
  replacement and the removal version and points at the caller's line.
  Every deprecation needs:
  - a CHANGELOG **Deprecated** entry with the migration;
  - a row in `docs/deprecations.md`;
  - a test asserting the exact warning with `pytest.warns`;
  - a test that the old path still works.

  A deprecation must not turn type-checked host code into an error under
  the checkers' default settings, and where PEP 702 applies (functions,
  methods, classes, overloads, module aliases) type checkers must also see
  the old name as deprecated (§2, amended in PR #120). The helper does not
  do that yet, and it has other known limits; deal with the one that
  applies before the first real deprecation of that kind:
  - `deprecated()` does not yet apply `typing_extensions.deprecated`, so
    type checkers see the callable as a normal one; wrap it before first
    use;
  - `renamed_keyword` exposes only the new signature, so a host type
    checker reports the old keyword as unknown. Keep the old parameter
    (keyword-only, sentinel default) or add an overload marked
    `@deprecated`;
  - an `alias_getattr` module `__getattr__` makes type checkers accept any
    attribute of that module. Declare each alias under `TYPE_CHECKING`,
    marked `@deprecated`, and define `__getattr__` only when not
    type checking;
  - `@deprecated` needs `typing_extensions` on Python 3.11 and 3.12, which
    FastStudio gets only through Pydantic and FastAPI today: declare
    `typing_extensions>=4.5` as a direct dependency (or import it only
    under `TYPE_CHECKING` where that is enough) with the first use;
  - `Renamed` is a plain rename: an option whose value also changes needs
    a conversion step;
  - only a plain option may be renamed through `_OPTIONS`; a permission
    hook or `visible_rows` is read from the class at request time, so
    deprecate it with `deprecated()` or a shim on `ModelAdmin`
    (`tests/unit/test_deprecation.py` enforces this);
  - argparse abbreviations of a renamed CLI flag are not recognised;
  - the `faststudio` console script prints a deprecated flag's warning to
    stderr, outside the warning filters.

  Deprecations land only in minor releases. In 1.x, removal waits for the
  next major release. A behaviour change keeps the old default, warns, and
  flips only in a major release.
- **No silent breaks.** A change that ADR-0029 calls breaking is not merged
  into a 1.x branch, whatever the review verdicts say, unless it meets
  §1.7 or §1.8.
- **Security exception** (§1.7): only for a GitHub security advisory or a
  CVE the maintainer confirms. Prefer a startup `ConfigurationError` to a
  silent change. A warning about an insecure configuration in a patch is a
  `faststudio` log record, never `warnings.warn`. The CHANGELOG entry is
  marked **Security** and says what to change.
- **Tighter security defaults** (§1.8): minor releases only, a
  **Security** CHANGELOG entry naming the old and the new value, a way to
  restore the old value where safe, never lowering a value the host set,
  and a startup log warning one minor earlier when the new value would
  stop an app that starts today.
- **Enforcement** (§5): the stability pins, the contract baseline, the
  API audit and the compat snapshots in `tests/compat/` must stay green.
  Every minor release adds a compat snapshot; a snapshot that uses
  deprecated API asserts the exact warnings instead of filtering them.
  The release skill runs `scripts/check_changelog_policy.py`. In a 1.x
  minor or patch it refuses a **Removed** entry or a **Breaking** one
  unless the entry starts with **Security**; in a patch, such an entry
  must also cite its GHSA or CVE id, and a **Deprecated** entry is
  refused.

## Recommended branch protection for `main`

Maintainers should configure (Settings → Rules → Rulesets):

- Require a pull request before merging, with at least 1 approval and
  dismissal of stale approvals on new commits.
- Require status checks to pass: `Lint (Python)`, `Typecheck (mypy --strict)`,
  `Test (Python 3.11/3.12/3.13/3.14)`, `Security scans`, `Frontend (lint, test, build)`,
  `Build wheel + sdist`, `Wheel smoke (...)`, `E2E (Playwright)`, `Analyze (...)`.
- Require branches to be up to date before merging.
- Require conversation resolution and linear history (squash or rebase merges).
- Block force pushes and deletions; include administrators.
- Restrict who can push tags matching `v*` (release tags publish to PyPI).
- Protect the `pypi` and `testpypi` deployment environments with required
  reviewers, and limit `testpypi` to `main` and `release/1.*` (today only
  `pypi` has reviewers; the `release.yml` ref check guards TestPyPI).
- Protect `release/*` branches (ADR-0029 §3) before the first release from
  one.

## Releasing

Maintainers follow the `release` procedure in `.claude/skills/release/SKILL.md`
(TestPyPI first, then PyPI via an annotated `vX.Y.Z` tag).
