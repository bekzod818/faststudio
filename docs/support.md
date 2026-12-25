# Getting help

Where to ask, what is supported, and what to include so a report can be
acted on.

## Where to ask

| You have | Go to |
|---|---|
| A question, an idea, or "is this the right way to ...?" | [GitHub Discussions](https://github.com/bekzod818/faststudio/discussions) |
| A bug: FastStudio does not do what its docs say | [a bug report](https://github.com/bekzod818/faststudio/issues/new?template=bug_report.yml) |
| A feature request | [a feature request](https://github.com/bekzod818/faststudio/issues/new?template=feature_request.yml) (check the [roadmap](https://github.com/bekzod818/faststudio/blob/main/ROADMAP.md) first) |
| A security vulnerability | **never a public issue**: report it privately as the [security policy](https://github.com/bekzod818/faststudio/security/policy) describes |

FastStudio has one maintainer. There is no paid support and no response
time for issues or discussions; the response times in the security policy
apply to vulnerability reports only.

## What is supported

- **Releases:** the latest 1.x minor release gets all fixes; each earlier
  1.x minor gets security fixes only, for 6 months after its immediate
  successor ships;
  0.x is no longer supported. The
  [security policy](https://github.com/bekzod818/faststudio/security/policy)
  has the table of releases and their dates, and
  [Stability and support](stability.md) says what a 1.x release may and
  may not change.
- **Python:** 1.0 supports 3.11 to 3.14. A version is dropped only in a
  minor release, after its upstream end of life (see
  [Python and dependency versions](stability.md#python-and-dependency-versions)).
- **Databases and drivers:** those tested in CI, listed under
  [Databases](configuration.md#databases) (SQLite, PostgreSQL 17,
  MySQL 8.4 LTS, with their async and sync drivers). Other databases that
  SQLAlchemy 2.0 supports may work, but are not tested; a bug that only
  shows on one of them may not be fixed.
- **Browsers:** the admin UI is tested end to end in Chromium only. It
  targets current browsers, but there is no formal browser support list.

Bug fixes ship only in the latest 1.x minor release, never on an older
line (earlier minors get security fixes only). Before reporting, check
that the bug is still present in the latest release.

## What to include in a bug report

The bug report form asks for these; an issue without a reproduction is
labelled `needs-repro` until one is added:

- the FastStudio version (`python -c "import faststudio; print(faststudio.__version__)"`),
  the Python version, the database and its version, and the driver and its
  version;
- a minimal, runnable reproduction: the smallest FastAPI app with the
  models, `ModelAdmin` and `Admin` setup that shows the problem, and the
  steps to follow;
- what you expected and what happened, with the full traceback or the
  browser console output;
- whether it worked in an earlier version (a regression), and which.

Remove secrets (keys, passwords, tokens, database URLs with credentials)
from everything you paste.
