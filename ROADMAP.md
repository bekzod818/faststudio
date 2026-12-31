# Roadmap

FastStudio follows small, focused releases. Dates are not promised; order may
change based on feedback. Items marked *(ADR)* need an architecture decision
record before work starts.

## v0.1.0 — MVP (released)

Admin mounting, `ModelAdmin` options, SQLAlchemy introspection, versioned
metadata contract, CRUD API with search/filter/sort/pagination, built-in
session authentication with CSRF, React SPA (login, dashboard, list, forms,
dark mode), `examples/basic`. See the milestones in `docs/architecture.md`.

## v0.1.1 — Hardening (released)

Admin self-lockout and last-admin protection (ADR-0009), lock races answered
with 409, a configurable list offset cap (`max_list_offset`), a test-suite
leak guard, and a clearer threat model for sessions.

## v0.2 — Relationships, users and permissions (released)

- Many-to-many fields (simple association tables) with a searchable
  multi-select *(ADR)*
- `faststudio.contrib.auth`: Django-style users, groups and permissions next
  to `ModelUserBackend`; permission checks on every route and per-model
  `has_*_permission` hooks *(ADR)*
- `faststudio` CLI: `createadmin`, `changepassword`, `syncpermissions` *(ADR)*
- Session improvements: optional idle timeout and "sign out everywhere"
  (still stateless) *(ADR)*

## v0.3 — Actions, extensibility and auditing (released)

Plan: [docs/plans/v0.3.md](docs/plans/v0.3.md).

- Row-level visibility: a `visible_rows` hook applied to lists, counts,
  choices, labels and writes *(ADR-0014)*
- Custom bulk and row actions *(ADR-0015)*
- Audit log of admin changes and sign-ins *(ADR-0016)*
- Optional server-side session store (revocable sessions; memory, database
  and Redis) *(ADR-0017)*
- Shared rate limiter backends (Redis, as the `faststudio[redis]` extra),
  including the per-client login budget *(ADR-0018)*
- Public extension points: field type adapters and built-in widget hints
  *(ADR-0019)*

## v0.4 — Data workflows (released)

Plan: [docs/plans/v0.4.md](docs/plans/v0.4.md).

- Composite primary keys *(ADR-0020)* (moved from v0.3)
- Association objects and one-to-many children as related panels on the
  record page *(ADR-0021)* (moved from v0.3)
- Opt-in export to CSV, and to Excel with the `faststudio[excel]` extra
  *(ADR-0022)*

## v0.5 — Data workflows II (released)

Plan: [docs/plans/v0.5.md](docs/plans/v0.5.md).

- File and image uploads with pluggable storage *(ADR-0023)* (moved from v0.4)
- Dashboard widgets and charts *(ADR-0024)* (moved from v0.4)

## v0.6 — Internationalization and theming (released)

Plan: [docs/plans/v0.6.md](docs/plans/v0.6.md).

- i18n: English, Uzbek (Latin) and Russian; locale from `Accept-Language`
  with an in-app switcher; host labels per locale *(ADR-0025)*
- Theming API: primary colors, logo, favicon and font under the
  unchanged CSP *(ADR-0026)*

## v0.7 — Ecosystem (released)

Plan: [docs/plans/v0.7.md](docs/plans/v0.7.md).

- Synchronous SQLAlchemy engines: `Admin(engine=Engine)` with your sync
  driver, the core staying async *(ADR-0027)*
- SQLModel support: tests, fixes, example and guide
- Evaluate Tortoise ORM / Beanie support *(ADR-0028, no code)*: done;
  recommendation: SQLAlchemy only through v1.0, Beanie never in core,
  Tortoise only as a possible post-1.0 separate package
- Documentation website (MkDocs Material on GitHub Pages)

Follow-up after 0.7.0, *done in 0.7.1*: disposing the host engine stops the
sync engine wrapper's idle worker threads (no public API change; ADR-0027
amendment).

## v1.0 — Stable public API (released; [docs/plans/v1.0.md](docs/plans/v1.0.md))

- Public API audit: every public name, `Admin` argument, `ModelAdmin`
  option, HTTP route, CLI command and wire name gets a verdict *(ADR-0030)*
- Stability promise and deprecation policy: warnings for at least one
  minor, removal only in a major in 1.x *(ADR-0029)*
- Support window: the latest 1.x minor gets all fixes, the previous one
  security fixes for 6 months *(ADR-0029)*
- Compat snapshots for every minor (v0.7.1 first) and CI pins for the
  promise
- Path: 0.8.0 (released) ships the audit's fixes, `help_texts` and the
  deprecation machinery, with no deprecations; then 1.0.0rc1 and 1.0.0

## v1.1 — Accessible, and safe to run in public (released; [docs/plans/v1.1.md](docs/plans/v1.1.md))

- Accessibility to WCAG 2.2 AA: contrast tokens, page titles, focus on
  navigation, skip link, disabled selects, a conformance statement
- Controls for public deployments, each off by default: a sign-in notice,
  protected accounts, rate limits for writes and exports, an upload quota
  *(ADR-0031)*
- Relation, date, datetime and number range list filters *(ADR-0032)*
- Localized labels for enum choices *(ADR-0033)*
- Patches 1.1.1 and 1.1.2: foreign-key and decimal fixes (#179–#181,
  #191)

## v1.2 — Keys that work, large tables, richer actions (proposed: [docs/plans/v1.2.md](docs/plans/v1.2.md))

- Enum and Boolean primary keys that open, edit and pick (#175), and
  MySQL `UNSIGNED` integer bounds in `/meta` (#197)
- Search on large tables without a second full scan (#150) *(ADR)*
- Higher upload-quota throughput (#184) *(ADR-0031 §4 amendment)*
- Parameters for actions (#139) *(ADR-0034)*
- Several files per upload field, or batch uploads in related panels
  (#140) *(ADR-0035)*
- Dashboard widgets over adapted fields, and "top N" charts without
  "Other" (#142) *(ADR-0036)*

## Post-1.0 (not planned)

- Tortoise ORM as a separate package (`faststudio-tortoise`), only after
  user demand, a spike and an ADR for a public backend protocol
  *(ADR-0028)*. Beanie / MongoDB is out of scope.
