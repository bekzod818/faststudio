# Security Policy

FastStudio guards administrative access to application data, so we take
security reports seriously.

## Supported versions

Today and from 1.0.0 (ADR-0029 §3, [docs/stability.md](docs/stability.md)):

| Version | Supported | Until |
|---|---|---|
| latest `1.x` minor | all fixes, as patch releases | its successor ships, then as below |
| earlier `1.x` minor | security fixes only | 6 months after its immediate successor ships |
| `0.8` | no: upgrade to 1.0 (no 0.8.x patches) | ended 2026-12-25 |
| older `0.x` | no (please upgrade) | — |

Releases and the dates they end, filled in as minors ship:

| Release | Released | Security fixes end |
|---|---|---|
| 1.1 | 2026-12-30 | 6 months after 1.2 ships |
| 1.0 | 2026-12-25 | 2027-06-30 (6 months after 1.1.0); 1.0.x gets security fixes only from 1.1.0 |
| 0.8 | 2026-12-24 | ended 2026-12-25 with 1.0.0; no 0.8.x patches were made (upgrade to 1.0) |

Fixes for an earlier minor ship from its `release/1.N` branch. Embargoed
security fixes are released on every supported line at the same time,
before the advisory is published.

## Reporting a vulnerability

**Do not open a public issue.** Use GitHub's private vulnerability reporting:
<https://github.com/bekzod818/faststudio/security/advisories/new>

Please include affected version, a description, reproduction steps or a
proof of concept, and the impact you believe it has.

What to expect:

- Acknowledgement within **3 business days**.
- An initial assessment within **7 days**.
- A fix and coordinated disclosure, normally within **90 days**; we credit
  reporters in the advisory unless you prefer otherwise.

## Scope

In scope: authentication, session and CSRF handling, authorization of admin
API routes, SQL/query injection, mass assignment, XSS in the admin UI,
security headers, and the integrity of published packages.

Out of scope: vulnerabilities in applications that misconfigure FastStudio
against documented guidance (for example `secure_cookies=False` in production),
and issues in third-party dependencies already tracked upstream.

See [docs/threat-model.md](docs/threat-model.md) for the protections FastStudio
provides and their limits.
