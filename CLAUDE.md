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
- Status: Stable 1.x line. SemVer and ADR-0029 apply: a 1.x release never removes or breaks covered API; deprecate before removing, remove only in 2.0 (exceptions: ADR-0029 §1.7 vulnerability fixes, §1.8 security-default hardening). What is covered: docs/stability.md; the 1.0 review: ADR-0030; the pins: `tests/unit/test_package.py` and `tests/stability`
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

A change takes the **full path** if any of these holds; otherwise the
**light path**. When unsure, take the full path.

1. **It changes covered behaviour:** a public signature or default,
   documented behaviour, wire output, or anything else docs/stability.md
   "What is covered" (ADR-0029 §1.1–1.5) lists: Python API, protocols,
   exceptions and the HTTP mapping of hook exceptions, the HTTP API, CLI
   commands, flags and exit codes, `FASTSTUDIO_` env vars, cookie, header
   and storage-key names, the `/admin` default, the `faststudio` logger,
   `contrib` schemas and stored values, model identities and permission
   codenames. A fix that restores documented behaviour without changing
   any of these is not covered by this rule.
2. **It touches a security-relevant area**, whatever the size:
   - `auth/`, `security/`, `query/`, `contrib/`, uploads and file serving,
     `introspection/` and `register()` validation, error responses and
     exception handlers, exports (CSV);
   - sessions, CSRF, headers, CSP, rate limiting, secrets;
   - permissions: RBAC, `has_*_permission`, action allowlists, the
     search/filter/sort allowlists, `readonly_fields` / `exclude` /
     `extra="forbid"` on writes;
   - stored data: migrations, stored values, upload keys, password
     hashes, the audit log;
   - the SPA's sign-in and sign-out flows, its rendering of server or user
     data, and the config block injected into index.html.
3. **It changes the supply chain or the pipeline:** anything under
   `.github/`, `pyproject.toml` build or dependency settings, lockfiles,
   `frontend/package.json`, pre-commit hooks, `scripts/verify_wheel.py`,
   `release.yml`.
4. **It changes policy:** ADRs, `SECURITY.md`, `docs/threat-model.md`,
   `docs/stability.md`, security or deployment guidance, `CLAUDE.md`,
   `.claude/` agents and skills.
5. **It regenerates contract files** (JSON Schema or the generated
   TypeScript; use `api-contract-sync`).
6. **It is a backport** to a `release/1.N` branch (release skill §6).

- **Light path:** `code-reviewer` APPROVE. The author still runs the
  `security-checklist` skill. `code-reviewer` also confirms the path.
- **Full path:** `code-reviewer` APPROVE and `security-reviewer` SIGN-OFF
  on the exact head; plus `architect` APPROVE when rule 1, 4 or 5 applies
  or an ADR'd decision changes.
- The PR description names the path and the rule numbers that put it
  there (or "none: light path").

### Backports (ADR-0029 §3)

- **Latest 1.x minor:** gets every bug and security fix as a patch
  release. While `main` has nothing unreleased beyond the patch, the patch
  is released from `main`. Otherwise the fix goes to `release/1.N` for
  that minor.
- **Earlier 1.x minors** (until 6 months after their immediate successor
  ships; see the SECURITY.md table): **security fixes only**, on
  `release/1.N`. No bug, docs or performance backports. A regression that
  exists only in an earlier minor is not backported.
- **Order:** a fix lands on `main` first, then is cherry-picked
  (`git cherry-pick -x`) to `release/1.N`, except for embargoed fixes
  (below) and bugs that exist only on the release branch.
- **What a patch may contain** (ADR-0029 §1.8 and §2, release skill §6.3,
  `scripts/check_changelog_policy.py`): no new public API, no deprecations,
  no security-default tightening, and nothing under **Removed** or
  **Breaking** unless it is a **Security** entry with a GHSA or CVE id.
- **Maintainer confirmation** is needed for cutting `release/1.N` (at the
  latest `v1.N.x` tag), the TestPyPI run, the tag and the PyPI publish.
- **Embargoed security fixes** go through the GHSA private fork, never a
  public PR. They ship on every supported line at once and skip TestPyPI
  (ADR-0029 §3 erratum, release skill §7).
- A bug that affects released users is fixed on `main` first. Then tell
  the maintainer whether it needs a patch release and a `release/1.N`
  branch.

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
