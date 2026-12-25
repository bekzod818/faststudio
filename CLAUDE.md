# CLAUDE.md — FastStudio

## Project identity

- Brand / display name: **FastStudio**
- PyPI distribution: `faststudio` (`pip install faststudio`)
- Python import package: `faststudio` (`from faststudio import Admin`)
- npm package (frontend, private, not published): `@faststudio/ui`
- GitHub: github.com/bekzod818/faststudio
- Author / maintainer: Bekzod (bekzod818)
- License: MIT, copyright "2026 Bekzod"
- Tagline: "A modern, beautiful admin studio for FastAPI."
- Short description: "Plug-and-play admin panel for FastAPI and SQLAlchemy 2.0 with a modern React UI."
- Status: Stable 1.x line. SemVer and ADR-0029 apply: a 1.x release never breaks anything covered (API, wire names, stored data); deprecate before removing, remove only in 2.0 (exceptions: ADR-0029 §1.7 vulnerability fixes, §1.8 security-default hardening). What is covered: docs/stability.md (ADR-0029 §1.1–1.5 as amended by ADR-0030); the 1.0 review: ADR-0030; the pins: `tests/unit/test_package.py`, `tests/stability`, `tests/compat`
- Default mount path `/admin` (`base_url`); default UI title "FastStudio"

## Purpose

Installable library that adds a Django-Admin-style panel to any FastAPI app on
SQLAlchemy 2.0 async. Declarative `ModelAdmin` classes; a generic,
schema-driven React SPA pre-built into the wheel (users never need Node).
Secure by default, typed end to end, fully tested.

## Architecture (see docs/architecture.md, docs/adr/)

- `Admin` mounts an **isolated FastAPI sub-app** at `base_url` (ADR-0006):
  SPA at `{base_url}/`, JSON API at `{base_url}/api/v1`.
- `register()` validates `ModelAdmin` options against the mapper and fails
  loudly at startup (`ConfigurationError`).
- `introspection/` maps SQLAlchemy columns → `FieldMeta`; `schemas/` holds the
  Pydantic contract (exported to JSON Schema → TS, ADR-0007); `query/` is the
  **only** place list SQL is built; `auth/` + `security/` own sessions, CSRF,
  rate limiting, headers.
- SPA reads runtime config from a JSON block injected into index.html
  (ADR-0005) and renders everything from `/api/v1/meta` (ADR-0003).
- Auth: core owns signed stateless session cookie + CSRF; `AuthBackend` only
  authenticates/loads users; `ModelUserBackend` uses the host's user model (ADR-0004).

## Commands

```bash
uv sync                                    # install Python env + dev tools
pnpm -C frontend install                   # install frontend deps
uv run pytest --cov                        # tests + coverage (fail_under 90)
uv run ruff check . && uv run ruff format --check .   # lint/format
uv run mypy                                # mypy --strict (src, tests, scripts)
uv run bandit -c pyproject.toml -r src     # security lint
pnpm -C frontend lint | typecheck | test | build      # frontend checks / build SPA
pnpm -C frontend test:e2e                  # Playwright
uv build && uv run python scripts/verify_wheel.py dist/*.whl   # wheel with SPA
uv run python scripts/export_contract.py && pnpm -C frontend gen:contract  # contract sync (M4+)
uv run python -m examples.basic                   # example app (see examples/basic/README.md)
uv run pre-commit run --all-files          # all hooks
```

## Conventions

- Python ≥ 3.11, src layout, full annotations, `mypy --strict`, ruff (line 100).
- Public API = names exported in `faststudio/__init__.py`. Everything else is
  private (`_` prefix for modules/functions not meant for users).
- SQLAlchemy 2.0 async style only; Pydantic v2 only.
- Tests first. Unit in `tests/unit`, HTTP in `tests/integration` (httpx
  `AsyncClient` + aiosqlite), security in `tests/integration/security`.
- Conventional Commits; small reviewable commits; Keep a Changelog
  ("Unreleased"); SemVer.
- All code, comments, docs and commit messages in English.

### Naming

| Thing | Convention |
|---|---|
| Env vars | `FASTSTUDIO_` prefix (`FASTSTUDIO_SECRET_KEY`) |
| Session cookie | `faststudio_session` |
| CSRF cookie / header | `faststudio_csrftoken` / `X-FastStudio-CSRF` |
| Logger | `faststudio` (children: `faststudio.api`, `faststudio.auth`, ...) |
| Exceptions | subclass `FastStudioError` (`faststudio.exceptions`) |
| Browser storage keys | `faststudio:` prefix (`faststudio:theme`) |
| CSS custom properties | `--fs-` prefix |
| API base | `{base_url}/api/v1` |
| Metadata schema version | `"1"` |

## Security rules (non-negotiable; see docs/threat-model.md)

- Every API route except login requires an authenticated session.
- CSRF validation on POST/PUT/PATCH/DELETE (login included).
- Never build SQL with string formatting; search/filter/sort fields only from
  ModelAdmin allowlists; cap page_size.
- Rate-limit login; constant-time secret comparisons; generic auth errors.
- Security headers + strict CSP on all admin responses; no inline scripts.
- No secrets in the repo; weak/missing `FASTSTUDIO_SECRET_KEY` fails startup.
- Writes honour `readonly_fields` / `exclude` (`extra="forbid"`).
- Every protection has tests for allowed and rejected paths.

## Workflow per change

tests first → implement → ruff, mypy, pytest (+ frontend checks) →
reviews (below) → fix → docs + CHANGELOG → commit → short summary + next
step. Use skills in `.claude/skills/` (`security-checklist`,
`api-contract-sync`, `add-field-type`, `add-modeladmin-option`, `release`).

### Review path (1.x)

The **light path** (code review only) is an allowlist. A change takes it
only if **every** changed file is in the list below **and** none of the
full-path conditions holds. Anything else takes the **full path**. When
unsure, take the full path.

**Light-path files** (only additions or edits as described; the
`code-reviewer` reads the diff of each file):
- `CHANGELOG.md`; `README.md` and `docs/*.md` pages that are not policy
  pages (condition 5), as long as the edit changes no security or
  deployment guidance, no support window or backport statement, and no
  documented behaviour of a covered name. Security or deployment guidance
  means anything that docs/threat-model.md T1–T14 touches, for example
  secrets, cookies, sessions, CSRF, auth, permissions and row scope,
  proxies, rate limiting, headers and CSP, uploads and downloads, export,
  audit, branding, locale negotiation, sync engines, production settings,
  and README's Security section;
- `examples/`, except any security or deployment setup (as for docs);
- Python tests: new test files, test functions or assertions only. Not
  shared test infrastructure (`conftest.py`, any `_`-prefixed module
  under `tests/` other than an empty `__init__.py`,
  `tests/factories/`), not the gate tests (`tests/_gate.py`,
  `tests/unit/test_import_boundaries.py`,
  `tests/unit/test_no_test_hooks.py`, `tests/unit/test_leak_guard.py`),
  and not protected tests (condition 3). Frontend tests
  (`frontend/src/**/*.test.ts(x)`, `frontend/src/test/`, and every file
  under `frontend/e2e/`) take the full path through condition 2;
- SPA: `frontend/src/index.css` and the i18n catalogs
  `frontend/src/i18n/{en,ru,uz}.ts` (text only).

**Full-path conditions** (any one is enough):
1. **Covered behaviour changes:** anything docs/stability.md "What is
   covered" lists, or its "Python and dependency versions" section
   (ADR-0029 §1.1–1.5, §4). A
   fix that makes internal behaviour match its documentation is still
   covered if it changes a signature, a default, a wire name, or an HTTP
   status, error code or JSON shape. `architect` reviews.
2. **Any file under `src/faststudio/`, `frontend/src/` or
   `frontend/e2e/`**, test files included, other than the SPA files on the
   allowlist. (Security controls are spread across `src/faststudio/` and
   `frontend/src/`: sessions, CSRF, routes and their dependencies, row
   scope, escalation rules, serialization and exclude/readonly handling,
   URL sanitizing, uploads, export, branding, locale negotiation, sync
   engines, logging and the CLI. No module is clean enough to name.)
3. **Protected tests:** removing, skipping or loosening any test; any
   change under `tests/integration/security/`, `tests/unit/security/`,
   `tests/stability/`, `tests/compat/`, `tests/unit/test_package.py`; any
   change to a file that docs/threat-model.md cites or that lies in a
   directory it cites (this overrides the "new tests" allowlist entry);
   shared test infrastructure and the gate tests. Stability pins and compat
   snapshots also need `architect` (ADR-0029 §5).
4. **Supply chain and gates:** `.github/`, `pyproject.toml` (any part:
   build, dependencies, ruff, mypy, bandit, coverage, pytest settings),
   lockfiles, `frontend/package.json` and the frontend build, lint and test
   config (`vite`, `tsconfig`, eslint, Playwright, `frontend/index.html`),
   `.pre-commit-config.yaml`, anything under `scripts/`.
5. **Policy:** ADRs, plans, `SECURITY.md`, `CONTRIBUTING.md`,
   `docs/threat-model.md`, `docs/stability.md`, `docs/deprecations.md`,
   `docs/api-audit-1.0.md`, `docs/auth.md`, `docs/architecture.md`,
   `docs/api-contract.md`, `docs/support.md` (once it exists),
   `CLAUDE.md`, `.claude/` agents and skills; and security or deployment
   guidance on any page. `architect` reviews
   (`security-reviewer` too, as on every full-path change).
6. **Generated contract files** (JSON Schema, generated TypeScript; use
   `api-contract-sync`). `architect` reviews.
7. **A backport** to a `release/1.N` branch (release skill §6).

**Reviewers:**
- Light path: `code-reviewer` APPROVE. The author still runs the
  `security-checklist` skill. If `code-reviewer` cannot confirm that every
  file and every edit fits the allowlist, the change takes the full path.
- Full path: `code-reviewer` APPROVE and `security-reviewer` SIGN-OFF on the
  exact head; plus `architect` APPROVE where a condition above says so,
  when an ADR'd decision changes, or when the change crosses module
  boundaries.
- The PR description names the path and why: "light: allowlist only",
  "full: conditions N, M", "full: not on the allowlist" or "full: crosses
  modules".

### Backports (ADR-0029 §3)

- **Latest 1.x minor:** gets every bug and security fix as a patch
  release. While `main` has nothing unreleased beyond the patch, the patch
  is released from `main`. Otherwise the fix goes to `release/1.N` for
  that minor.
- **Earlier 1.x minors** (until 6 months after their immediate successor
  ships; see the SECURITY.md table): **security fixes only**, on
  `release/1.N`. No bug, docs or performance backports. A non-security bug
  that exists only in an earlier minor is not fixed; a security issue
  there is fixed on that `release/1.N`.
- **Order:** a non-embargoed fix lands on `main` first, then is
  cherry-picked (`git cherry-pick -x`) to `release/1.N`. Exceptions:
  embargoed fixes (below) and bugs that exist only on the release branch
  (then forward-port anything `main` lacks, release skill §5).
- **What a patch may contain** (ADR-0029 §1.8, §2, §4, release skill §6.3,
  `scripts/check_changelog_policy.py`): no new public API, no deprecations,
  no security-default tightening and no dependency-floor raise (except
  under §1.7), and nothing under **Removed** or **Breaking** unless it is a
  **Security** entry with a GHSA or CVE id.
- **Maintainer confirmation** is needed for cutting `release/1.N` (at the
  latest `v1.N.x` tag), the TestPyPI run, the tag and the PyPI publish. No
  release is made from a `release/*` branch until `release/*` is protected
  (ADR-0029 §3, release skill §0).
- **Embargoed security fixes** (ADR-0029 §3 erratum PR #126, release skill
  §7):
  - prepared per supported line in the GHSA private fork, never in a
    public PR or on public `main`;
  - CI does not run there, so the full local gate (release skill §2) and
    the security review run on each line's fix before anything merges;
  - with the maintainer's OK, they are merged, tagged and published to
    PyPI on every supported line in one sitting, skipping TestPyPI, before
    the advisory is published; the advisory's publication also needs the
    maintainer's OK. The fix is public from the merge on, so keep that
    window as short as possible.
- A non-embargoed bug that affects released users is fixed on `main`
  first. Then tell the maintainer whether it needs a patch release and a
  `release/1.N` branch. For a suspected vulnerability, tell the maintainer
  before writing any public code.

## Definition of done (per change)

- [ ] Tests written first and passing (where code changes); coverage ≥ 90 % (100 % for auth/security/query).
- [ ] ruff, ruff format, mypy --strict, bandit clean; frontend lint/typecheck/test/build clean if touched.
- [ ] Security checklist passed (every change); security-reviewer SIGN-OFF on the full review path.
- [ ] code-reviewer APPROVE; architect APPROVE when the review path requires it.
- [ ] Docs and CHANGELOG updated; ADR if architecture/public API changed.
- [ ] Check results shown before claiming done.

## Never do

- Never commit built static files (`src/faststudio/static/`).
- Never disable, skip, xfail or loosen tests to get green.
- Never weaken a security check to make tests pass.
- Never rename or remove public API without an ADR.
- Never copy code, templates, styles or assets from django-unfold or other admin projects.
- Never publish to PyPI, push tags, or change GitHub settings without the maintainer's explicit confirmation.
- Never hand-edit generated contract files.
- Never change a locked tech decision (see docs/architecture.md and ADRs) without asking.
