# Comparison with SQLAdmin and Starlette-Admin

FastStudio, [SQLAdmin](https://github.com/smithyhq/sqladmin) and
[Starlette-Admin](https://github.com/jowilf/starlette-admin) all add an admin
interface to an ASGI application. This page compares what each one documents,
so you can pick the one that fits. Every statement about another project links
to its own documentation or source; where we found nothing, the cell says so
rather than guessing. The other projects are actively developed: check their
current docs before you decide.

Checked on **2026-12-25** against FastStudio **1.0.1**, SQLAdmin **0.34.0**
(released 2026-12-14) and Starlette-Admin **1.0.5** (released 2026-12-15),
as published on PyPI. Corrections are welcome as an issue or a pull request.

## At a glance

| | FastStudio 1.0.1 | SQLAdmin 0.34.0 | Starlette-Admin 1.0.5 |
|---|---|---|---|
| License | MIT | BSD-3-Clause ([PyPI](https://pypi.org/project/sqladmin/0.34.0/)) | MIT ([PyPI](https://pypi.org/project/starlette-admin/1.0.5/)) |
| Python | 3.11 to 3.14 ([stability](stability.md)) | 3.10 or later ([PyPI](https://pypi.org/project/sqladmin/0.34.0/)) | 3.11 or later ([PyPI](https://pypi.org/project/starlette-admin/1.0.5/)) |
| Web framework | FastAPI | Starlette and FastAPI ([README](https://github.com/smithyhq/sqladmin/blob/0.34.0/README.md)) | Starlette, FastAPI and other ASGI apps ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |
| Data layer | SQLAlchemy 2.0, async or sync engines; SQLModel | SQLAlchemy 2.0, sync or async; SQLModel ([README](https://github.com/smithyhq/sqladmin/blob/0.34.0/README.md), [PyPI](https://pypi.org/project/sqladmin/0.34.0/)) | SQLAlchemy, SQLModel, MongoEngine, Beanie, Tortoise ORM, or your own backend ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |
| User interface | A React single-page app, pre-built in the wheel, over a documented JSON API | Server-rendered templates with Tabler ([README](https://github.com/smithyhq/sqladmin/blob/0.34.0/README.md)) | Server-rendered templates with Tabler ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |

## Security defaults

| | FastStudio | SQLAdmin | Starlette-Admin |
|---|---|---|---|
| Sign-in | Built in: you supply a backend that checks credentials (`ModelUserBackend` uses your user model); FastStudio owns the session cookie | Optional `AuthenticationBackend`: you implement `login`, `logout` and `authenticate`; without one there is no authentication ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/authentication.md)) | Optional `AuthProvider` or `OAuthProvider`; you add Starlette's `SessionMiddleware` ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/auth.md)) |
| CSRF | A token on every write, sign-in included | No token; relies on `SameSite` session cookies ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/configurations.md)) | A signed double-submit token, on by default ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/security.md)) |
| Sign-in rate limiting | Built in: 5 attempts per 15 minutes per client address and username, and 30 per client address. In memory per process by default: with several workers pass a shared limiter, and behind a proxy enable trusted proxy headers ([configuration](configuration.md)) | No documentation found | No documentation found |
| Content-Security-Policy | A strict CSP and security headers on every admin response | No documentation found | No documentation found |
| Spreadsheet formula injection | Always guarded: CSV text that would start a formula gets a `'` prefix; Excel cells are written as text | No documentation found | Escaping available, off by default ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/security.md)) |
| Missing or weak secret key | Refused at startup | No documentation found | A random key with a warning when none is set ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/security.md)) |

"No documentation found" means neither the project's docs nor a GitHub code
search of its repository turned it up; it does not prove the feature is
missing.

## Features

| | FastStudio | SQLAdmin | Starlette-Admin |
|---|---|---|---|
| Permissions | Per-model permission hooks; users, groups and permissions in your database with `contrib.auth` | Per-view flags and hooks; an optional `AuthorizationBackend` and group permissions in `sqladmin.contrib.rbac` ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/authorization.md)) | Per-view and per-field hooks ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/auth.md)) |
| Hiding rows | `visible_rows`: one rule for lists, choices, records and writes | Object rules gate buttons and routes; override `list_query` to filter the list ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/authorization.md)) | Query hooks for lists, counts and details in the SQLAlchemy backend ([source](https://github.com/jowilf/starlette-admin/blob/1.0.5/starlette_admin/contrib/sqla/view.py)) |
| Actions | Bulk and record actions with confirmation and their own permission | Actions with a confirmation dialog ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/configurations.md)) | Bulk, row and link actions, with forms ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/actions.md)) |
| Search and filters | Search across declared fields; filters on boolean and enum columns | Searchable, sortable and filter columns, with filter classes ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/configurations.md)) | Search and a filter builder with AND/OR groups ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |
| Export | Opt-in per model (`can_export`): CSV, and Excel with the `excel` extra; its own permission; a row cap (`max_export_rows`, 10,000 by default) | `export_types` defaults to CSV and JSON (the same page also says only CSV is supported); no row cap by default ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/configurations.md)) | CSV, JSON and TSV; spreadsheets and PDF through extras ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/export-import.md)) |
| Import | No | CSV ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/configurations.md)) | CSV, JSON and Excel, with preview ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/export-import.md)) |
| Files | File and image fields with a storage you choose (`LocalStorage` included), served only through the admin | Through the separate `fastapi-storages` package ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/working_with_files.md)) | Built-in local and S3 storage ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/file-storage.md)) |
| Dashboard | Metrics, recent records and charts declared in Python | Custom views ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/writing_custom_views.md)) | A built-in widget system and custom views ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |
| Audit log | Built in, opt-in (`Admin(audit_log=...)`, `contrib.audit`): changes, actions, exports and sign-ins | Optional backends for create, update and delete ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/cookbook/audit_logging.md)) | Not built in; build it on lifecycle events ([comparison](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/comparison/index.md)) |
| Languages | English, Uzbek and Russian | Seven, including English and Russian ([docs](https://github.com/smithyhq/sqladmin/blob/0.34.0/docs/internationalization.md)) | Eight, including English and Russian ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/i18n.md)) |
| Branding | Primary color, logo, favicon and font | Title, logo, favicon and template overrides ([source](https://github.com/smithyhq/sqladmin/blob/0.34.0/sqladmin/application.py)) | Themes ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/advanced/custom-themes.md)), logo and favicon ([docs](https://github.com/jowilf/starlette-admin/blob/1.0.5/docs/locales/en/content/user-guide/admin.md)) |

## Which one to pick

- **FastStudio** if you run FastAPI on SQLAlchemy 2.0 and want the security
  controls above on by default, a single-page UI driven by a JSON API, one
  `visible_rows` rule applied to lists, choices, records and writes, and the
  1.x [stability policy](stability.md). It does not import data, has no
  visual filter builder, and supports only SQLAlchemy.
- **SQLAdmin** if you want a server-rendered admin with template overrides,
  data import, or Python 3.10 support.
- **Starlette-Admin** if you need NoSQL backends (MongoEngine, Beanie),
  Tortoise ORM, data import, many export formats or a visual filter builder.

This page is a summary; what 1.x promises is in
[Stability and support](stability.md). The FastStudio column describes this release; the
[configuration reference](configuration.md), [auth](auth.md) and the
[threat model](threat-model.md) give the details.
