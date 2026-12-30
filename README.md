<p align="center"><strong>FastStudio</strong></p>

<p align="center"><em>A modern, beautiful admin studio for FastAPI.</em></p>

<p align="center">
  <a href="https://github.com/bekzod818/faststudio/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/bekzod818/faststudio/actions/workflows/ci.yml/badge.svg"></a>
  <a href="https://codecov.io/gh/bekzod818/faststudio"><img alt="Coverage" src="https://codecov.io/gh/bekzod818/faststudio/branch/main/graph/badge.svg"></a>
  <a href="https://pypi.org/project/faststudio/"><img alt="PyPI" src="https://img.shields.io/pypi/v/faststudio"></a>
  <a href="https://pypi.org/project/faststudio/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/faststudio"></a>
  <a href="https://github.com/bekzod818/faststudio/blob/main/LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue"></a>
  <a href="https://github.com/astral-sh/ruff"><img alt="Code style: ruff" src="https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json"></a>
</p>

> **Status: stable from 1.0.** The public API follows Semantic Versioning: a
> 1.x release never removes or breaks covered API; a deprecated name keeps
> working, with a warning, until 2.0 (security fixes aside). What is
> covered, how deprecations work and how long each release gets fixes is in
> [Stability and support](https://bekzod818.github.io/faststudio/stability/).

**Documentation:** https://bekzod818.github.io/faststudio/

FastStudio adds a polished, Django-Admin-style admin panel to any FastAPI
application backed by SQLAlchemy 2.0, on an async or a sync engine (SQLModel
table models included). Register your models with a few
lines of declarative Python and get a fast React UI for browsing, searching,
filtering and editing your data. No Node.js required: the UI ships pre-built
inside the Python wheel.

<p align="center">
  <img alt="The products list in FastStudio: search, filters, sortable columns and pagination" src="https://raw.githubusercontent.com/bekzod818/faststudio/v1.1.0/docs/assets/screenshot-list.png" width="860">
</p>

## Features

- **pip install and go**: the React SPA is bundled in the wheel.
- **Declarative `ModelAdmin`**: `list_display`, `search_fields`, `list_filter`,
  `ordering`, `readonly_fields`, `exclude`, `can_create` / `can_edit` / `can_delete`.
- **Schema-driven UI**: tables and forms are generated from your SQLAlchemy
  models. No per-model frontend code.
- **Server-side everything**: pagination, sorting, search and filters run in
  the database through SQLAlchemy expressions, never string-built SQL.
- **Secure by default**: argon2 password hashing, signed HTTP-only session
  cookies, CSRF protection, login rate limiting, strict security headers and CSP.
- **Permissions and row-level visibility**: per-model permission hooks,
  `contrib.auth` users and groups, and `visible_rows` to hide rows from lists,
  choices, records and writes.
- **Actions and an audit log**: bulk and row actions with confirmation, and
  an optional audit log of who changed what (`contrib.audit`).
- **Data workflows**: composite primary keys, related panels that show a
  record's children (association objects included), and opt-in CSV and Excel
  export (`faststudio[excel]`) with its own permission and a row cap.
- **Files and a dashboard**: file and image fields with pluggable storage
  (served only through the admin, with permissions and row visibility), and
  home-page metrics, recent records and accessible SVG charts declared in
  Python.
- **Production options**: server-side sessions with real logout, shared rate
  limits and sessions in Redis or Valkey (`faststudio[redis]`), and field
  adapters for custom column types.
- **Typed end to end**: `mypy --strict` clean, ships `py.typed`; the
  frontend's API types are generated from the backend's Pydantic contract.
- **Languages and branding**: the admin in English, Uzbek and Russian with
  a language switcher and your labels per language, and your primary color,
  logo, favicon and font, under the same strict CSP.
- Light and dark mode, responsive layout, accessible components.

<p align="center">
  <img alt="Signing in to the examples/rbac admin, searching the articles, publishing a draft with an action and reading the audit log" src="https://raw.githubusercontent.com/bekzod818/faststudio/v1.1.0/docs/assets/demo-rbac.gif" width="720">
  <br><sub><code>examples/rbac</code>: search, a bulk action with confirmation, and the audit log
  (recorded with <code>scripts/record_demo_gif.py</code>).</sub>
</p>

## Quickstart

```bash
pip install faststudio aiosqlite uvicorn   # aiosqlite: or asyncpg / "aiomysql[rsa]>=0.3"
```

Tested in CI with SQLite (Python 3.11–3.14, `aiosqlite`), PostgreSQL 17
(`asyncpg`) and MySQL 8.4 LTS (`aiomysql[rsa]`), and with the sync drivers
`sqlite3`, `psycopg2`, psycopg 3 and `pymysql`; see
[Databases](https://github.com/bekzod818/faststudio/blob/main/docs/configuration.md#databases).

Save as `main.py`:

```python
from fastapi import FastAPI
from sqlalchemy import String
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio import Admin, ModelAdmin, ModelUserBackend


class Base(DeclarativeBase):
    pass


class User(Base):  # your own model: FastStudio signs admins in from it
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=False)


engine = create_async_engine("sqlite+aiosqlite:///app.db")
app = FastAPI()
# secret_key defaults to the FASTSTUDIO_SECRET_KEY environment variable
admin = Admin(app, engine=engine, auth_backend=ModelUserBackend(User))


@admin.register
class UserAdmin(ModelAdmin, model=User):
    list_display = ["id", "username", "email", "is_active", "is_admin"]
    search_fields = ["username", "email"]
    list_filter = ["is_active", "is_admin"]
    exclude = ["password_hash"]  # never show or accept credentials
    can_create = False  # accounts are created with `faststudio createadmin`


async def create_tables() -> None:  # in a real project, use your migrations
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    await engine.dispose()
```

Then create the table and your first admin, and start the app:

```bash
export FASTSTUDIO_SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(48))')"
python -c "import asyncio, main; asyncio.run(main.create_tables())"
faststudio createadmin --app main:admin   # asks for the username, email and password
uvicorn main:app
# open http://127.0.0.1:8000/admin
```

The [getting-started guide](https://github.com/bekzod818/faststudio/blob/main/docs/getting-started.md) explains each
step, and [`examples/basic`](https://github.com/bekzod818/faststudio/blob/main/examples/basic/README.md) is a complete
app covering every field type:

<p align="center">
  <img alt="Editing a product: typed inputs, a related-record picker and a JSON field" src="https://raw.githubusercontent.com/bekzod818/faststudio/v1.1.0/docs/assets/screenshot-form.png" width="420">
  <img alt="The products list in dark mode with an active filter" src="https://raw.githubusercontent.com/bekzod818/faststudio/v1.1.0/docs/assets/screenshot-list-dark.png" width="420">
</p>

## Configuration

| Option (`Admin(...)`) | Env var | Default | Notes |
|---|---|---|---|
| `secret_key` | `FASTSTUDIO_SECRET_KEY` | required | ≥ 32 chars, random. Startup fails if missing or weak. |
| `base_url` | – | `/admin` | Mount path. The UI works under any path. |
| `title` | – | `"FastStudio"` | Shown in the header and browser tab; a str, or a mapping per locale such as `{"en": "Shop", "ru": "Магазин"}` (`LocalizedText`). |
| `session_max_age` | – | 8 hours | Absolute session lifetime (int seconds or `timedelta`). |
| `session_idle_timeout` | – | off | Also end sessions after this long without a request; active sessions slide. |
| `secure_cookies` | – | `True` | Chrome and Firefox accept secure cookies on `http://localhost` and `127.0.0.1`; elsewhere serve over HTTPS. |
| `max_page_size` | – | `100` | Upper bound for any list request and for `ModelAdmin.page_size`. |
| `max_list_offset` | – | `10_000` | Lists stop paging after this many rows (deep `OFFSET`s are slow); search, filter or sort to reach older rows. |
| `max_action_keys` | – | `min(100, max_page_size)` | Most records one bulk action may select. |
| `max_export_rows` | – | `10000` | Most rows one export may hold (1 to 1,000,000). |
| `audit_log` | – | `None` | Audit log sink, e.g. `faststudio.contrib.audit.DatabaseAuditSink`. |
| `session_store` | – | `None` | Server-side sessions, e.g. `faststudio.contrib.sessions.DatabaseSessionStore` (logout revokes copies of a cookie). |
| `field_adapters` | – | `()` | Make other column types editable (`faststudio.fields`; `TIME` for `Time` columns). |
| `storage` | – | `None` | Where uploaded files are kept, e.g. `faststudio.storage.LocalStorage(root)` (optionally with a total size, `quota_bytes=`). |
| `dashboard` | – | `()` | Home page widgets (`faststudio.dashboard`: `Metric`, `RecentRecords`, `Chart`), at most 24. |
| `locales` | – | `("en",)` | UI and API languages, from `"en"`, `"uz"` and `"ru"`, as a tuple; each request uses the best match for `Accept-Language` (ADR-0025). |
| `default_locale` | – | `None` | The locale used when none matches; one of `locales`. `None` means the first. |
| `theme` | – | `None` | Brand color, logo, favicon and font, a `faststudio.theme.Theme` (ADR-0026); checked at startup, served at `{base_url}/branding/`. |
| `login_notice` | – | `None` | Plain text above the sign-in form (demo credentials, a legal notice), one string or one per locale, 1–500 characters each; public, so never put secrets in it (ADR-0031). |
| `rate_limiter` | – | in-memory | Use a shared limiter when running several workers. |
| `client_rate_limiter` | – | in-memory, 30 / 15 min | Per-client budget across usernames; share it with several workers (`faststudio[redis]`). |
| `write_rate_limiter`, `export_rate_limiter` | – | `None` | Per-client limits on writes and on exports (`429` with `Retry-After`), for public or partner-facing admins; off by default (ADR-0031). |
| `show_powered_by` | – | `True` | "Powered by FastStudio" footer. |
| `sync_permissions_on_startup` | – | `False` | Create missing permissions on the first admin request (backends with a permission schema, e.g. `contrib.auth`); never deletes. |

Full reference: [docs/configuration.md](https://github.com/bekzod818/faststudio/blob/main/docs/configuration.md).
Guides: [languages](https://github.com/bekzod818/faststudio/blob/main/docs/i18n.md) (locales, the switcher, labels per
language), [theming](https://github.com/bekzod818/faststudio/blob/main/docs/theming.md) (colors, logo, favicon, font),
[SQLModel](https://github.com/bekzod818/faststudio/blob/main/docs/sqlmodel.md) (table models, sessions, caveats) and
[synchronous engines](https://github.com/bekzod818/faststudio/blob/main/docs/sync-engines.md) (your app's sync `Engine`, pool
sizing, per-request state).

## Users and permissions

Out of the box every admin you sign in with `ModelUserBackend` may do
everything. For staff with different access, `faststudio.contrib.auth` adds
users, groups and per-model permissions stored in your database, edited in
the admin. [docs/auth.md](https://github.com/bekzod818/faststudio/blob/main/docs/auth.md) explains the options, and
[`examples/rbac`](https://github.com/bekzod818/faststudio/blob/main/examples/rbac/README.md) is a runnable app with a
view-only group, row-level visibility, a "Publish" action and the audit
log. Upgrading: [docs/upgrading.md](https://github.com/bekzod818/faststudio/blob/main/docs/upgrading.md)
(no changes required from 0.1 or 0.2).

## Security

FastStudio treats the admin as a high-value target. Every API route except
login requires a session; state-changing requests require a CSRF token; search,
filter and sort parameters are validated against the fields you declared;
writes respect `readonly_fields` and `exclude`; logins are throttled per
account and per client, and writes and exports can be too
(`write_rate_limiter`, `export_rate_limiter`). Run behind a proxy with trusted proxy headers
(`uvicorn --proxy-headers --forwarded-allow-ips=...`) so client addresses are
real, and mount the admin on its own subdomain if the host serves untrusted
content. Read the
[threat model](https://github.com/bekzod818/faststudio/blob/main/docs/threat-model.md) and report vulnerabilities privately as
described in [SECURITY.md](https://github.com/bekzod818/faststudio/blob/main/SECURITY.md).

## How it compares

FastStudio stands on the shoulders of excellent existing projects:

- **[SQLAdmin](https://github.com/aminalaee/sqladmin)** is a mature, widely used
  admin for SQLAlchemy built on Starlette with server-rendered Jinja2
  templates. It supports sync and async engines and offers many more features
  than FastStudio does today.
- **[Starlette-Admin](https://github.com/jowilf/starlette-admin)** is a flexible
  admin framework supporting several ORMs/ODMs (SQLAlchemy, SQLModel,
  MongoEngine, ODMantic, Beanie), with file handling and data export, using
  server-rendered templates.

FastStudio takes a different approach: a **single-page React application**
driven by a versioned JSON metadata contract, with a typed REST API between
them. It is narrower in scope (SQLAlchemy 2.0 only) and younger. If you
need a proven tool today, both projects above are great choices.

## Roadmap

See [ROADMAP.md](https://github.com/bekzod818/faststudio/blob/main/ROADMAP.md). v0.7 added synchronous
SQLAlchemy engines, SQLModel support and the
[documentation website](https://bekzod818.github.io/faststudio/); next is
v1.0, a stable public API.

## Contributing

Contributions are welcome. Start with [CONTRIBUTING.md](https://github.com/bekzod818/faststudio/blob/main/CONTRIBUTING.md) and
the [architecture overview](https://github.com/bekzod818/faststudio/blob/main/docs/architecture.md).

## License

[MIT](https://github.com/bekzod818/faststudio/blob/main/LICENSE) © 2026 Bekzod. The bundled common-password list comes from
Dropbox zxcvbn (MIT); see
[THIRD_PARTY_NOTICES](https://github.com/bekzod818/faststudio/blob/main/THIRD_PARTY_NOTICES).
