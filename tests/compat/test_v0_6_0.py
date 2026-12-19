"""v0.6.0 apps keep working unchanged (v0.7 plan, hard constraint 1).

`tests/compat/v0_6_0/` is a frozen copy of the v0.6.0 README and
`examples/basic` (see SNAPSHOT.md): three locales with labels per locale,
a `Theme` with logos and a favicon, file and image uploads, and dashboard
widgets. These tests run that code, as released, against the current
FastStudio: an app that opts into nothing new behaves as it did in 0.6.0.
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
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

SNAPSHOT = Path(__file__).parent / "v0_6_0"
BRANDING = SNAPSHOT / "basic" / "branding"
ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("compat-admin", "a long compat passphrase")
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
IMMUTABLE = "public, max-age=31536000, immutable"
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
#: The full v0.6.0 shell config at its defaults (one locale, no theme).
V0_6_CONFIG: dict[str, Any] = {
    "api_url": "/admin/api/v1",
    "base_url": "/admin",
    "locale": "en",
    "locales": ["en"],
    "logo_dark_url": None,
    "logo_url": None,
    "max_list_offset": 10000,
    "schema_version": "1",
    "title": "FastStudio",
    "titles": {},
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


def _config(page: httpx.Response) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', page.text)
    assert found is not None, page.text
    config: dict[str, Any] = json.loads(found.group(1))
    return config


def _vary(response: httpx.Response) -> set[str]:
    return {
        token.strip().lower()
        for value in response.headers.get_list("vary")
        for token in value.split(",")
        if token.strip()
    }


def _hashed(stem: str, path: Path) -> str:
    """The content-hashed name v0.6.0 served a branding file under (ADR-0026 §3)."""
    return f"{stem}.{hashlib.sha256(path.read_bytes()).hexdigest()[:16]}.{path.suffix[1:]}"


# --------------------------------------------------------------------------- README quickstart


def test_v0_6_0_readme_quickstart_runs_unchanged(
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
    exec(compile(main_code, "v0.6.0 README:main.py", "exec"), main.__dict__)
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
            # One locale, no theme: English and unbranded, whatever the browser asks for.
            page = await s.client.get("/admin/", headers={"accept-language": "ru-RU,ru;q=0.9"})
            assert page.status_code == 200, page.text
            assert '<html lang="en">' in page.text
            assert "/branding/" not in page.text
            assert 'rel="icon"' not in page.text
            assert page.text.count('rel="stylesheet"') == 1  # the bundle's only
            assert "accept-language" not in _vary(page)
            assert "content-language" not in page.headers
            assert _config(page) == V0_6_CONFIG
            branding = await s.client.get("/admin/branding/x")
            assert branding.status_code == 404
            assert branding.json()["error"]["code"] == "not_found"

            assert await s.sign_in("admin", "a long passphrase") == 200
            meta = await s.client.get(f"{API}/meta", headers={"accept-language": "uz"})
            assert meta.status_code == 200, meta.text
            assert "content-language" not in meta.headers
            assert "accept-language" not in _vary(meta)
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
            assert "content-language" not in missing.headers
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
    from tests.compat.v0_6_0.basic.app import create_app  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(INDEX, encoding="utf-8")
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static)
    app: FastAPI = create_app(
        f"sqlite+aiosqlite:///{tmp_path}/basic.db",
        bootstrap_admin=ADMIN,
        uploads_dir=str(tmp_path / "uploads"),
    )
    return app


@pytest.mark.parametrize(
    ("accept_language", "locale"),
    [
        (None, "en"),
        ("ru-RU,ru;q=0.9", "ru"),
        ("uz", "uz"),
        ("de-DE,de;q=0.9", "en"),  # no match: the first configured locale
    ],
)
async def test_v0_6_0_shell_is_localized_and_themed(
    basic_app: FastAPI, accept_language: str | None, locale: str
) -> None:
    logo = f"/admin/branding/{_hashed('logo', BRANDING / 'logo.svg')}"
    logo_dark = f"/admin/branding/{_hashed('logo-dark', BRANDING / 'logo-dark.svg')}"
    favicon = _hashed("favicon", BRANDING / "favicon.png")
    headers = {} if accept_language is None else {"accept-language": accept_language}
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        page = await s.client.get("/admin/", headers=headers)
        assert page.status_code == 200, page.text
        assert f'<html lang="{locale}">' in page.text
        assert page.headers["content-language"] == locale
        assert "accept-language" in _vary(page)
        assert _config(page) == {
            **V0_6_CONFIG,
            "locale": locale,
            "locales": ["en", "uz", "ru"],
            "logo_url": logo,
            "logo_dark_url": logo_dark,
        }
        # The theme's links come after the bundle's stylesheet, so its tokens win.
        links = re.findall(r'<link rel="(stylesheet|icon)" href="\./branding/([^"]+)">', page.text)
        assert len(links) == 2
        assert links[1] == ("icon", favicon)
        assert re.fullmatch(r"theme\.[0-9a-f]{16}\.css", links[0][1]), links
        assert page.text.index("index-compat.css") < page.text.index(links[0][1])


async def test_v0_6_0_branding_files_are_public_and_immutable(basic_app: FastAPI) -> None:
    """Served before sign-in, byte for byte, cacheable forever, never a session."""
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        page = await s.client.get("/admin/", headers={"accept-language": "ru"})
        stylesheet = re.search(r'href="\./branding/(theme\.[0-9a-f]{16}\.css)"', page.text)
        assert stylesheet is not None
        config = _config(page)
        expected = {
            config["logo_url"]: ((BRANDING / "logo.svg").read_bytes(), "image/svg+xml"),
            config["logo_dark_url"]: ((BRANDING / "logo-dark.svg").read_bytes(), "image/svg+xml"),
            f"/admin/branding/{_hashed('favicon', BRANDING / 'favicon.png')}": (
                (BRANDING / "favicon.png").read_bytes(),
                "image/png",
            ),
        }
        s.client.cookies.clear()
        for url, (body, media_type) in expected.items():
            served = await s.client.get(url, headers={"accept-language": "ru"})
            assert served.status_code == 200, (url, served.text)
            assert served.content == body
            assert served.headers["content-type"].split(";")[0] == media_type
            assert served.headers["cache-control"] == IMMUTABLE
            assert served.headers["x-content-type-options"] == "nosniff"
            assert "set-cookie" not in served.headers
            assert "content-language" not in served.headers
            assert "accept-language" not in _vary(served)

        css = await s.client.get(f"/admin/branding/{stylesheet.group(1)}")
        assert css.status_code == 200, css.text
        assert css.headers["content-type"].split(";")[0] == "text/css"
        assert css.headers["cache-control"] == IMMUTABLE
        assert "set-cookie" not in css.headers
        assert "--fs-primary: #0f766e;" in css.text
        assert "--fs-primary: #2dd4bf;" in css.text

        unknown = await s.client.get("/admin/branding/x")
        assert unknown.status_code == 404
        assert unknown.json()["error"]["code"] == "not_found"
        assert unknown.headers["cache-control"] == "no-store"


async def test_v0_6_0_api_speaks_the_negotiated_locale(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        meta = await s.client.get(f"{API}/meta", headers={"accept-language": "ru"})
        assert meta.status_code == 200, meta.text
        assert meta.headers["content-language"] == "ru"
        assert "accept-language" in _vary(meta)
        body = meta.json()
        assert [m["name_plural"] for m in body["models"]] == [
            "Пользователи",
            "Категории",
            "Товары",
            "Задачи",
            "Теги",
            "Остатки",
            "Назначения",
        ]
        assert [w["title"] for w in body["dashboard"]][:3] == [
            "Товары",
            "В наличии",  # noqa: RUF001 - Russian text
            "Средняя цена",
        ]
        stock = next(m for m in body["models"] if m["identity"] == "stock_levels")
        assert stock["actions"] == [
            {
                "name": "delete_selected",
                "label": "Удалить выбранные",
                "placement": "bulk",
                "confirm": "Удалить выбранные записи? Это действие нельзя отменить.",
                "destructive": True,
            }
        ]

        invalid = await s.client.patch(
            f"{API}/models/products/items/1",
            json={"price": "abc"},
            headers={**s.headers, "accept-language": "ru"},
        )
        assert invalid.status_code == 422, invalid.text
        assert invalid.headers["content-language"] == "ru"
        assert invalid.json() == {
            "error": {
                "code": "validation_error",
                "message": "Некорректные данные.",
                "details": [
                    {
                        "loc": ["price"],
                        "msg": "Значение должно быть десятичным числом",
                        "type": "decimal_parsing",
                    }
                ],
            }
        }
        missing = await s.client.get(
            f"{API}/models/users/items/999", headers={"accept-language": "uz"}
        )
        assert missing.status_code == 404
        assert missing.headers["content-language"] == "uz"
        assert missing.json()["error"]["message"] == "Topilmadi."

        english = await s.client.get(f"{API}/models/users/items/999")
        assert english.headers["content-language"] == "en"
        assert english.json()["error"]["message"] == "Not found."


async def test_v0_6_0_uploads_round_trip(basic_app: FastAPI) -> None:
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

        download = await s.client.get(
            f"{API}/models/products/items/1/files/photo", headers={"accept-language": "ru"}
        )
        assert download.status_code == 200, download.text
        assert download.content == PNG
        assert download.headers["content-disposition"].startswith("attachment;")
        assert download.headers["content-security-policy"].startswith("sandbox;")
        assert "content-language" not in download.headers
        assert "accept-language" not in _vary(download)

        refused = await s.client.post(
            f"{API}/models/products/fields/photo/upload",
            content=b"%PDF-1.7\n",
            headers={**s.headers, "x-faststudio-filename": "photo.png"},
        )
        assert refused.status_code == 422, refused.text


async def test_v0_6_0_dashboard_widgets_compute(basic_app: FastAPI) -> None:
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
