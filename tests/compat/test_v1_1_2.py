"""v1.1.2 apps keep working unchanged on every 1.x (ADR-0029 §5, compat snapshots).

`tests/compat/v1_1_2/` is a frozen copy of the v1.1.2 README and
`examples/basic` (see SNAPSHOT.md), the snapshot of the 1.1 minor. These
tests run that code, as released, against the current FastStudio:

- the README quickstart runs unchanged and emits no warning;
- `examples/basic` keeps what 1.1 added to it: localized enum choice labels
  (`choice_labels`, ADR-0033) and relation and range list filters
  (ADR-0032), with wire values that never change;
- the 1.1 controls the v1.1.2 README documents as `Admin` and
  `LocalStorage` options (ADR-0031), and
  `ModelUserBackend(protected_usernames=)`, documented in docs/auth.md
  (ADR-0031 §2), switched on for that same example: `login_notice`,
  protected accounts (`409 protected_account`), write and export rate
  limits (`429 rate_limited` with `Retry-After`) and the upload quota
  (`507 storage_full`).

Its assertions are public assertions (ADR-0029 §5): they change only
through an ADR. Error message wording is not covered (docs/stability.md),
so only codes and statuses are checked; labels are the example's own text.
"""

from __future__ import annotations

import asyncio
import csv
import functools
import hashlib
import io
import json
import logging
import re
import secrets
import sys
import types
import warnings
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import faststudio
from faststudio import Admin, InMemoryRateLimiter, ModelUserBackend, cli
from faststudio.storage import LocalStorage

SNAPSHOT = Path(__file__).parent / "v1_1_2"
FASTSTUDIO_PACKAGE = Path(faststudio.__file__).parent
ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("compat-admin", "a long compat passphrase")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
# A built SPA shell like the wheel's (the Python jobs do not build the SPA).
INDEX = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <!-- faststudio:head -->
    <title>FastStudio</title>
    <script type="module" crossorigin src="./assets/index-compat.js"></script>
    <link rel="stylesheet" crossorigin href="./assets/index-compat.css">
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
"""
#: The v1.1.2 shell config keys this snapshot relies on (one locale, no
#: theme). The block as a whole is outside the stability promise (ADR-0029
#: §1.2), so new keys may appear; these must keep their values.
V1_1_CONFIG: dict[str, Any] = {
    "api_url": "/admin/api/v1",
    "base_url": "/admin",
    "locale": "en",
    "schema_version": "1",
    "title": "FastStudio",
}
#: The example's `login_notice` in this snapshot's opt-in run, one per locale.
NOTICE = {
    "en": "Demo data resets every 30 minutes.",
    "uz": "Demo maʼlumotlar har 30 daqiqada tiklanadi.",  # noqa: RUF001 - Uzbek text
    "ru": "Демо-данные сбрасываются каждые 30 минут.",
}


def test_snapshot_is_unchanged() -> None:
    """The snapshot must stay byte-identical to what SNAPSHOT.md recorded."""
    table = (SNAPSHOT / "SNAPSHOT.md").read_text(encoding="utf-8")
    recorded = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", table))
    assert set(recorded) == {
        "README.md",
        "basic/__init__.py",
        "basic/app.py",
        "basic/db.py",
        "basic/models.py",
        "basic/branding/favicon.png",
        "basic/branding/logo-dark.svg",
        "basic/branding/logo.svg",
    }
    for name, digest in recorded.items():
        assert hashlib.sha256((SNAPSHOT / name).read_bytes()).hexdigest() == digest, name


def test_the_readme_documents_the_1_1_options() -> None:
    """The opt-in run below uses only options the v1.1.2 README documents."""
    readme = (SNAPSHOT / "README.md").read_text(encoding="utf-8")
    for row in (
        "| `login_notice` |",
        "| `write_rate_limiter`, `export_rate_limiter` |",
        "`faststudio.storage.LocalStorage(root)` (optionally with a total size, `quota_bytes=`)",
    ):
        assert row in readme, row


# --------------------------------------------------------------------------- helpers


class _Session:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    @property
    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.client.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def sign_in(self, username: str, password: str) -> int:
        await self.client.get(f"{API}/auth/me")
        response = await self.client.post(
            f"{API}/auth/login",
            json={"username": username, "password": password},
            headers=self.headers,
        )
        return response.status_code

    async def send(self, method: str, path: str, body: Any = None) -> httpx.Response:
        return await self.client.request(method, f"{API}{path}", json=body, headers=self.headers)

    async def upload(self, content: bytes) -> httpx.Response:
        return await self.client.post(
            f"{API}/models/products/fields/photo/upload",
            content=content,
            headers={**self.headers, "x-faststudio-filename": "photo.png"},
        )


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[_Session]:
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        yield _Session(client)


def _python_block_after(marker: str, text: str) -> str:
    assert marker in text, marker
    return text.split(marker, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


def _config(page: httpx.Response) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', page.text)
    assert found is not None, page.text
    config: dict[str, Any] = json.loads(found.group(1))
    return config


def _serve_spa_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(INDEX, encoding="utf-8")
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static)


def _createadmin(username: str, email: str, password: str) -> None:
    """`faststudio createadmin --app main:admin`: username, then email, password twice."""
    lines, passwords, out = [username, email], [password] * 2, list[str]()
    cli_io = cli.CliIO(
        read_line=lambda prompt: lines.pop(0),
        read_password=lambda prompt: passwords.pop(0),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    assert cli.main(["createadmin", "--app", "main:admin"], io=cli_io) == 0, out


def _describe(caught: list[warnings.WarningMessage]) -> list[str]:
    return [f"{w.category.__name__}: {w.message} ({w.filename}:{w.lineno})" for w in caught]


def _code(response: httpx.Response) -> str:
    code: str = response.json()["error"]["code"]
    return code


def _ids(response: httpx.Response) -> list[int]:
    assert response.status_code == 200, response.text
    return sorted(item["data"]["id"] for item in response.json()["items"])


def _model(meta: dict[str, Any], identity: str) -> dict[str, Any]:
    found: dict[str, Any] = next(m for m in meta["models"] if m["identity"] == identity)
    return found


def _field(model: dict[str, Any], name: str) -> dict[str, Any]:
    found: dict[str, Any] = next(f for f in model["fields"] if f["name"] == name)
    return found


# --------------------------------------------------------------------------- README quickstart


def test_v1_1_2_readme_quickstart_runs_unchanged_and_warning_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """main.py, create_tables(), `faststudio createadmin --app main:admin`, sign in, use it.

    Every warning of the whole run is recorded (`simplefilter("always")`), so
    none can be hidden by a filter or by Python's once-per-location registry.
    """
    readme = (SNAPSHOT / "README.md").read_text(encoding="utf-8")
    assert "faststudio createadmin --app main:admin" in readme
    main_code = _python_block_after("Save as `main.py`", readme)
    url = "sqlite+aiosqlite:///app.db"
    assert url in main_code
    main_code = main_code.replace(url, f"sqlite+aiosqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    _serve_spa_shell(tmp_path, monkeypatch)

    main = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", main)
    caplog.set_level(logging.WARNING, logger="faststudio")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        exec(compile(main_code, "v1.1.2 README:main.py", "exec"), main.__dict__)
        engine = main.__dict__["engine"]
        assert isinstance(engine, AsyncEngine)
        try:
            asyncio.run(main.__dict__["create_tables"]())
            _createadmin("admin", "admin@example.com", "a long passphrase")
            _createadmin("operator", "ops@example.org", "another long passphrase")
            app = main.__dict__["app"]
            assert isinstance(app, FastAPI)
            asyncio.run(_quickstart_admin_works(app))
        finally:
            asyncio.run(engine.dispose())

    logged = [r for r in caplog.records if r.name.split(".")[0] == "faststudio"]
    assert logged == [], [r.getMessage() for r in logged]
    deprecations = [
        w for w in caught if issubclass(w.category, faststudio.FastStudioDeprecationWarning)
    ]
    assert deprecations == [], _describe(deprecations)
    from_faststudio = [w for w in caught if Path(w.filename).is_relative_to(FASTSTUDIO_PACKAGE)]
    assert from_faststudio == [], _describe(from_faststudio)
    assert caught == [], _describe(caught)


async def _quickstart_admin_works(app: FastAPI) -> None:
    async with _client(app) as s:
        page = await s.client.get("/admin/")
        assert page.status_code == 200, page.text
        config = _config(page)
        assert {key: config.get(key) for key in V1_1_CONFIG} == V1_1_CONFIG
        assert "login_notice" not in config  # no notice unless the host sets one
        assert (await s.client.get(f"{API}/meta")).status_code == 401
        assert await s.sign_in("admin", "not the password") == 401
        assert await s.sign_in("admin", "a long passphrase") == 200

        users = _model((await s.client.get(f"{API}/meta")).json(), "users")
        assert users["list_display"] == ["id", "username", "email", "is_active", "is_admin"]
        assert [(f["field"], f["kind"], f["choices"]) for f in users["list_filter"]] == [
            ("is_active", "boolean", []),
            ("is_admin", "boolean", []),
        ]
        listed = await s.client.get(f"{API}/models/users/items", params={"q": "oper"})
        assert listed.status_code == 200, listed.text
        (operator,) = listed.json()["items"]
        assert operator["account_protected"] is False  # nothing is protected by default
        assert "password_hash" not in listed.text

        # No write limit by default: more writes than any limiter here allows.
        item = f"/models/users/items/{operator['pk']}"
        for n in range(12):
            changed = await s.send("PATCH", item, {"is_active": n % 2 == 0})
            assert changed.status_code == 200, changed.text
        deleted = await s.send("DELETE", item)
        assert deleted.status_code == 204, deleted.text


# --------------------------------------------------------------------------- examples/basic


BasicApp = Callable[..., FastAPI]


@pytest.fixture
def basic_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> BasicApp:
    """The v1.1.2 example; keywords switch on the documented 1.1 options.

    `admin=` adds `Admin(...)` keywords, `protected_usernames=` goes to its
    `ModelUserBackend(User)` and `quota_bytes=` to its `LocalStorage(root)`:
    the snapshot's module names are wrapped, its code is not changed.
    """
    from tests.compat.v1_1_2.basic import app as basic  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    _serve_spa_shell(tmp_path, monkeypatch)

    def build(
        *,
        admin: dict[str, Any] | None = None,
        protected_usernames: tuple[str, ...] | None = None,
        quota_bytes: int | None = None,
    ) -> FastAPI:
        if admin:
            monkeypatch.setattr(basic, "Admin", functools.partial(Admin, **admin))
        if protected_usernames is not None:
            backend = functools.partial(ModelUserBackend, protected_usernames=protected_usernames)
            monkeypatch.setattr(basic, "ModelUserBackend", backend)
        if quota_bytes is not None:
            storage = functools.partial(LocalStorage, quota_bytes=quota_bytes)
            monkeypatch.setattr(basic, "LocalStorage", storage)
        app: FastAPI = basic.create_app(
            f"sqlite+aiosqlite:///{tmp_path}/basic.db",
            bootstrap_admin=ADMIN,
            uploads_dir=str(tmp_path / "uploads"),
        )
        return app

    return build


@asynccontextmanager
async def _signed_in(app: FastAPI) -> AsyncIterator[_Session]:
    async with app.router.lifespan_context(app), _client(app) as s:
        assert await s.sign_in(*ADMIN) == 200
        yield s


STATUS_LABELS = {
    "en": ["Draft", "Published", "Archived"],
    "uz": ["Qoralama", "Nashr qilingan", "Arxivlangan"],
    "ru": ["Черновик", "Опубликован", "В архиве"],  # noqa: RUF001 - Russian text
}
ROLE_LABELS = {
    "en": ["Owner", "Reviewer", "Watcher"],
    "uz": ["Egasi", "Tekshiruvchi", "Kuzatuvchi"],
    "ru": ["Владелец", "Рецензент", "Наблюдатель"],
}


@pytest.mark.parametrize("locale", ["en", "uz", "ru"])
async def test_v1_1_2_choice_labels_follow_the_locale(basic_app: BasicApp, locale: str) -> None:
    async with _signed_in(basic_app()) as s:
        response = await s.client.get(f"{API}/meta", headers={"accept-language": locale})
        assert response.status_code == 200, response.text
        meta = response.json()
        statuses = list(zip(["DRAFT", "PUBLISHED", "ARCHIVED"], STATUS_LABELS[locale], strict=True))
        for identity in ("products", "tasks"):
            model = _model(meta, identity)
            choices = _field(model, "status")["choices"]
            assert [(c["value"], c["label"]) for c in choices] == statuses
            (status_filter,) = [f for f in model["list_filter"] if f["field"] == "status"]
            assert [(c["value"], c["label"]) for c in status_filter["choices"]] == statuses
        # Keyed by member name in the example; the wire values are the names.
        roles = _field(_model(meta, "task_assignments"), "role")["choices"]
        assert [(c["value"], c["label"]) for c in roles] == list(
            zip(["OWNER", "REVIEWER", "WATCHER"], ROLE_LABELS[locale], strict=True)
        )

        # The example's sixth widget: "Products by status".
        assert [w["kind"] for w in meta["dashboard"]][5] == "chart"
        chart = await s.client.get(f"{API}/dashboard/5", headers={"accept-language": locale})
        assert chart.status_code == 200, chart.text
        labelled = {p["key"]: p["label"] for p in chart.json()["points"] if p["key"] is not None}
        assert labelled == dict(statuses)


async def test_v1_1_2_choice_labels_never_change_wire_values(basic_app: BasicApp) -> None:
    async with _signed_in(basic_app()) as s:
        ru = {"accept-language": "ru"}
        product = await s.client.get(f"{API}/models/products/items/1", headers=ru)
        assert product.status_code == 200, product.text
        assert product.json()["data"]["status"] == "PUBLISHED"  # statuses[1 % 4]
        published = await s.client.get(
            f"{API}/models/products/items",
            params={"filter[status]": "PUBLISHED", "page_size": "50"},
            headers=ru,
        )
        assert _ids(published) == list(range(1, 31, 4))
        by_label = await s.client.get(
            f"{API}/models/products/items", params={"filter[status]": "Опубликован"}
        )
        assert by_label.status_code == 400, by_label.text
        assert _code(by_label) == "invalid_query"

        archived = await s.send("PATCH", "/models/products/items/1", {"status": "ARCHIVED"})
        assert archived.status_code == 200, archived.text
        assert archived.json()["data"]["status"] == "ARCHIVED"
        refused = await s.send("PATCH", "/models/products/items/1", {"status": "Archived"})
        assert refused.status_code == 422, refused.text
        assert _code(refused) == "validation_error"


async def test_v1_1_2_relation_and_range_filters(basic_app: BasicApp) -> None:
    async with _signed_in(basic_app()) as s:
        meta = (await s.client.get(f"{API}/meta")).json()
        assert [(f["field"], f["kind"]) for f in _model(meta, "products")["list_filter"]] == [
            ("in_stock", "boolean"),
            ("status", "choice"),
            ("category_id", "relation"),
            ("created_at", "datetime_range"),
            ("price", "number_range"),
        ]
        assert [(f["field"], f["kind"]) for f in _model(meta, "tasks")["list_filter"]] == [
            ("done", "boolean"),
            ("status", "choice"),
            ("due", "date_range"),
        ]

        async def products(**params: str) -> list[int]:
            query = {f"filter[{k.replace('__', '][')}]": v for k, v in params.items()}
            return _ids(
                await s.client.get(
                    f"{API}/models/products/items", params={**query, "page_size": "50"}
                )
            )

        # Hardware (1) holds the odd ids, Books (2) the even ones.
        assert await products(category_id="2") == list(range(2, 31, 2))
        # Prices are i * 5 + 0.99; both bounds are inclusive.
        assert await products(price__gte="10", price__lte="20") == [2, 3]
        assert await products(price__gte="10.99", price__lte="15.99") == [2, 3]
        assert await products(category_id="1", price__lte="20") == [1, 3]
        # Created on 2026-01-01 plus i days (UTC).
        assert await products(
            created_at__gte="2026-01-05T00:00:00Z", created_at__lte="2026-01-07T23:59:59Z"
        ) == [4, 5, 6]
        assert await products(created_at__gte="2026-01-05T05:00:00+05:00", price__lte="25") == [4]

        tasks = await s.client.get(
            f"{API}/models/tasks/items",
            params={"filter[due][gte]": "2026-02-01", "filter[due][lte]": "2026-02-01"},
        )
        assert tasks.status_code == 200, tasks.text
        assert [t["data"]["title"] for t in tasks.json()["items"]] == ["Restock widgets"]

        for params in (
            {"filter[price][gte]": "abc"},
            {"filter[category_id]": "one"},
            {"filter[created_at][gte]": "yesterday"},
        ):
            refused = await s.client.get(f"{API}/models/products/items", params=params)
            assert refused.status_code == 400, (params, refused.text)
            assert _code(refused) == "invalid_query"
        bad_date = await s.client.get(
            f"{API}/models/tasks/items", params={"filter[due][lte]": "2026-13-01"}
        )
        assert bad_date.status_code == 400, bad_date.text
        assert _code(bad_date) == "invalid_query"

        # The relation filter's values come from the choices endpoint.
        choices = await s.client.get(f"{API}/models/products/fields/category_id/choices")
        assert choices.status_code == 200, choices.text
        assert sorted(c["value"] for c in choices.json()["items"]) == ["1", "2"]
        one = await s.client.get(
            f"{API}/models/products/fields/category_id/choices", params={"value": "2"}
        )
        assert one.status_code == 200, one.text
        assert [c["value"] for c in one.json()["items"]] == ["2"]
        missing = await s.client.get(
            f"{API}/models/products/fields/category_id/choices", params={"value": "999"}
        )
        assert missing.status_code == 404, missing.text

        # Exports take the same filters.
        exported = await s.client.get(
            f"{API}/models/products/export",
            params={"format": "csv", "filter[category_id]": "2", "filter[price][lte]": "30"},
        )
        assert exported.status_code == 200, exported.text
        # A header row, then one row per record in export_fields order (`id` first).
        rows = list(csv.reader(io.StringIO(exported.text.lstrip("\ufeff"))))
        assert sorted(int(row[0]) for row in rows[1:]) == [2, 4]


# --------------------------------------------------------------------------- 1.1 opt-ins


async def test_v1_1_2_login_notice(basic_app: BasicApp) -> None:
    app = basic_app(admin={"login_notice": NOTICE})
    async with app.router.lifespan_context(app), _client(app) as s:
        for locale in ("en", "uz", "ru"):
            page = await s.client.get("/admin/", headers={"accept-language": locale})
            assert page.status_code == 200, page.text
            config = _config(page)
            assert config["locale"] == locale
            assert config["login_notice"] == NOTICE  # public, before sign-in


async def test_v1_1_2_shared_login_is_protected(basic_app: BasicApp) -> None:
    async with _signed_in(basic_app(protected_usernames=(ADMIN[0],))) as s:
        meta = (await s.client.get(f"{API}/meta")).json()
        capabilities = meta["capabilities"]
        assert capabilities["change_password"] is False
        assert capabilities["sign_out_everywhere"] is False
        users = await s.client.get(f"{API}/models/users/items")
        (row,) = users.json()["items"]
        assert row["account_protected"] is True
        item = f"/models/users/items/{row['pk']}"
        for method, body in (("PATCH", {"is_admin": False}), ("DELETE", None)):
            refused = await s.send(method, item, body)
            assert refused.status_code == 409, (method, refused.text)
            assert _code(refused) == "protected_account"
        assert (await s.client.get(f"{API}/auth/me")).status_code == 200
        # Other records stay editable.
        changed = await s.send("PATCH", "/models/products/items/2", {"in_stock": False})
        assert changed.status_code == 200, changed.text


async def test_v1_1_2_write_and_export_rate_limits(basic_app: BasicApp) -> None:
    app = basic_app(
        admin={
            "write_rate_limiter": InMemoryRateLimiter(max_attempts=2, window_seconds=60),
            "export_rate_limiter": InMemoryRateLimiter(max_attempts=1, window_seconds=60),
        }
    )
    async with _signed_in(app) as s:
        for n in range(2):
            changed = await s.send("PATCH", "/models/products/items/2", {"in_stock": n == 0})
            assert changed.status_code == 200, changed.text
        for refused in (
            await s.send("PATCH", "/models/products/items/2", {"in_stock": True}),
            await s.upload(PNG),
        ):
            assert refused.status_code == 429, refused.text
            assert _code(refused) == "rate_limited"
            assert 1 <= int(refused.headers["retry-after"]) <= 60

        export = f"{API}/models/products/export"
        assert (await s.client.get(export, params={"format": "csv"})).status_code == 200
        refused = await s.client.get(export, params={"format": "csv"})
        assert refused.status_code == 429, refused.text
        assert _code(refused) == "rate_limited"
        assert 1 <= int(refused.headers["retry-after"]) <= 60
        # Reading is not limited.
        assert (await s.client.get(f"{API}/models/products/items")).status_code == 200


async def test_v1_1_2_upload_quota(basic_app: BasicApp) -> None:
    async with _signed_in(basic_app(quota_bytes=len(PNG) * 2 + 10)) as s:
        for _ in range(2):
            assert (await s.upload(PNG)).status_code == 201
        full = await s.upload(PNG)
        assert full.status_code == 507, full.text
        assert _code(full) == "storage_full"
