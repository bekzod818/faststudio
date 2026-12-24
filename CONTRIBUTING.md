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
  reviewers.

## Releasing

Maintainers follow the `release` procedure in `.claude/skills/release/SKILL.md`
(TestPyPI first, then PyPI via a signed `vX.Y.Z` tag).
