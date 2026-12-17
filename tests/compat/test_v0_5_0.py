"""v0.5.0 apps keep working unchanged (v0.6 plan, hard constraint 1; M50).

`tests/compat/v0_5_0/` is a frozen copy of the v0.5.0 README and
`examples/basic` (see SNAPSHOT.md): file and image uploads with
`LocalStorage`, and dashboard widgets. These tests run that code, as
released, against the current FastStudio: an app that opts into nothing new
behaves as it did in 0.5.0 (one locale, English, no theme).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import sys
import types
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

SNAPSHOT = Path(__file__).parent / "v0_5_0"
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
#: The v0.5.0 shell config; later releases may only add keys at their defaults.
V0_5_CONFIG = {
    "api_url": "/admin/api/v1",
    "base_url": "/admin",
    "max_list_offset": 10000,
    "schema_version": "1",
    "title": "FastStudio",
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
    }
    for name, digest in recorded.items():
        assert hashlib.sha256((SNAPSHOT / name).read_bytes()).hexdigest() == digest, name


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


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[_Session]:
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        yield _Session(client)


def _python_block_after(marker: str, text: str) -> str:
    assert marker in text, marker
    return text.split(marker, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


# --------------------------------------------------------------------------- README quickstart


def test_v0_5_0_readme_quickstart_runs_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main.py, create_tables(), `faststudio createadmin --app main:admin`, sign in."""
    from faststudio import cli  # noqa: PLC0415

    readme = (SNAPSHOT / "README.md").read_text(encoding="utf-8")
    assert "faststudio createadmin --app main:admin" in readme
    main_code = _python_block_after("Save as `main.py`", readme)
    url = "sqlite+aiosqlite:///app.db"
    assert url in main_code
    main_code = main_code.replace(url, f"sqlite+aiosqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(INDEX, encoding="utf-8")
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static)

    main = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", main)
    exec(compile(main_code, "v0.5.0 README:main.py", "exec"), main.__dict__)
    asyncio.run(main.__dict__["create_tables"]())

    lines = iter(["admin", "admin@example.com"])  # username, then the email column
    passwords = iter(["a long passphrase", "a long passphrase"])
    out: list[str] = []
    cli_io = cli.CliIO(
        read_line=lambda prompt: next(lines),
        read_password=lambda prompt: next(passwords),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    assert cli.main(["createadmin", "--app", "main:admin"], io=cli_io) == 0, out

    app, engine = main.__dict__["app"], main.__dict__["engine"]
    assert isinstance(app, FastAPI)
    assert isinstance(engine, AsyncEngine)
    asyncio.run(_quickstart_admin_works(app, engine))


async def _quickstart_admin_works(app: FastAPI, engine: AsyncEngine) -> None:
    try:
        async with _client(app) as s:
            # The page stays English and unbranded, whatever the browser asks for.
            page = await s.client.get("/admin/", headers={"accept-language": "ru-RU,ru;q=0.9"})
            assert page.status_code == 200, page.text
            assert '<html lang="en">' in page.text
            assert "/branding/" not in page.text
            assert "accept-language" not in page.headers.get("vary", "").lower()
            assert "content-language" not in page.headers
            found = re.search(r'id="fs-config">(.*?)</script>', page.text)
            assert found is not None
            config = json.loads(found.group(1))
            assert {key: config[key] for key in V0_5_CONFIG} == V0_5_CONFIG
            assert config.get("locale", "en") == "en"
            assert config.get("locales", ["en"]) == ["en"]
            assert config.get("logo_url") is None
            assert config.get("logo_dark_url") is None
            assert config.get("titles", {}) == {}
            assert set(config) <= set(V0_5_CONFIG) | {
                "locale",
                "locales",
                "titles",
                "logo_url",
                "logo_dark_url",
            }
            assert page.text.count('rel="stylesheet"') == 1  # the bundle's only
            # The one documented change (ADR-0026 §3): v0.5 served the shell here.
            branding = await s.client.get("/admin/branding/x")
            assert branding.status_code == 404
            assert branding.json()["error"]["code"] == "not_found"

            assert await s.sign_in("admin", "a long passphrase") == 200
            meta = await s.client.get(f"{API}/meta", headers={"accept-language": "uz"})
            assert meta.status_code == 200, meta.text
            assert "content-language" not in meta.headers
            assert "accept-language" not in meta.headers.get("vary", "").lower()
            body = meta.json()
            assert body["schema_version"] == "1"
            assert body["title"] == "FastStudio"
            assert body["dashboard"] == []
            users = next(m for m in body["models"] if m["identity"] == "users")
            assert users["name"] == "User"
            assert users["name_plural"] == "Users"
            listed = (await s.client.get(f"{API}/models/users/items")).json()
            assert [item["data"]["username"] for item in listed["items"]] == ["admin"]
            assert "password_hash" not in str(listed)
            missing = await s.client.get(
                f"{API}/models/users/items/999", headers={"accept-language": "ru"}
            )
            assert missing.status_code == 404
            assert missing.json()["error"] == {
                "code": "not_found",
                "message": "Not found.",
                "details": None,
            }
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- examples/basic


@pytest.fixture
def basic_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from tests.compat.v0_5_0.basic.app import create_app  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    app: FastAPI = create_app(
        f"sqlite+aiosqlite:///{tmp_path}/basic.db",
        bootstrap_admin=ADMIN,
        uploads_dir=str(tmp_path / "uploads"),
    )
    return app


async def test_v0_5_0_uploads_round_trip(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        meta = (await s.client.get(f"{API}/meta")).json()
        products = next(m for m in meta["models"] if m["identity"] == "products")
        photo = next(f for f in products["fields"] if f["name"] == "photo")
        assert photo["upload"] is not None

        uploaded = await s.client.post(
            f"{API}/models/products/fields/photo/upload",
            content=PNG,
            headers={**s.headers, "x-faststudio-filename": "photo.png"},
        )
        assert uploaded.status_code == 201, uploaded.text
        saved = await s.client.patch(
            f"{API}/models/products/items/1",
            json={"photo": uploaded.json()["token"]},
            headers=s.headers,
        )
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["photo"] == {"name": "photo.png"}

        download = await s.client.get(f"{API}/models/products/items/1/files/photo")
        assert download.status_code == 200, download.text
        assert download.content == PNG
        assert download.headers["content-disposition"].startswith("attachment;")
        assert download.headers["content-security-policy"].startswith("sandbox;")

        refused = await s.client.post(
            f"{API}/models/products/fields/photo/upload",
            content=b"%PDF-1.7\n",
            headers={**s.headers, "x-faststudio-filename": "photo.png"},
        )
        assert refused.status_code == 422, refused.text


async def test_v0_5_0_dashboard_widgets_compute(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        widgets = (await s.client.get(f"{API}/meta")).json()["dashboard"]
        assert [(w["id"], w["kind"], w["title"]) for w in widgets] == [
            ("0", "metric", "Products"),
            ("1", "metric", "In stock"),
            ("2", "metric", "Average price"),
            ("3", "records", "Latest products"),
            ("4", "chart", "Products by category"),
            ("5", "chart", "Products by status"),
            ("6", "chart", "Products added per month"),
        ]
        products = await s.client.get(f"{API}/dashboard/0")
        assert products.status_code == 200, products.text
        assert products.json()["kind"] == "metric"
        assert products.json()["value"] == 30
        in_stock = (await s.client.get(f"{API}/dashboard/1")).json()
        assert in_stock["value"] == 20  # every third demo product is out of stock
        by_status = await s.client.get(f"{API}/dashboard/5")
        assert by_status.status_code == 200, by_status.text
        labels = [point["label"] for point in by_status.json()["points"]]
        assert labels == ["Archived", "Published", "Draft", "(none)"]


async def test_v0_5_0_built_in_texts_stay_english(basic_app: FastAPI) -> None:
    """One configured locale: the browser's language changes no text."""
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        s.client.headers["accept-language"] = "ru-RU,ru;q=0.9,uz;q=0.8"
        assert await s.sign_in(*ADMIN) == 200
        meta = (await s.client.get(f"{API}/meta")).json()
        stock = next(m for m in meta["models"] if m["identity"] == "stock_levels")
        assert stock["actions"] == [
            {
                "name": "delete_selected",
                "label": "Delete selected",
                "placement": "bulk",
                "confirm": "Delete the selected records? This cannot be undone.",
                "destructive": True,
            }
        ]
        invalid = await s.client.patch(
            f"{API}/models/products/items/1", json={"price": "abc"}, headers=s.headers
        )
        assert invalid.status_code == 422, invalid.text
        assert invalid.json() == {
            "error": {
                "code": "validation_error",
                "message": "Invalid input.",
                "details": [
                    {
                        "loc": ["price"],
                        "msg": "Input should be a valid decimal",
                        "type": "decimal_parsing",
                    }
                ],
            }
        }
