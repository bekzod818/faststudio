"""v0.4.0 apps keep working unchanged (v0.5 plan, hard constraint 1; M42).

`tests/compat/v0_4_0/` is a frozen copy of the v0.4.0 README and
`examples/basic` (see SNAPSHOT.md): a composite primary key, related panels
and CSV export. These tests run that code, as released, against the current
FastStudio: an app that opts into nothing new behaves as it did in 0.4.0.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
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

SNAPSHOT = Path(__file__).parent / "v0_4_0"
ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("compat-admin", "a long compat passphrase")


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


def test_v0_4_0_readme_quickstart_runs_unchanged(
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

    main = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", main)
    exec(compile(main_code, "v0.4.0 README:main.py", "exec"), main.__dict__)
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
            assert await s.sign_in("admin", "a long passphrase") == 200
            meta = (await s.client.get(f"{API}/meta")).json()
            assert meta["schema_version"] == "1"
            users = next(m for m in meta["models"] if m["identity"] == "users")
            assert users["pk_fields"] == ["id"]
            assert users["related"] == []
            assert users["export_formats"] == []  # export stays off unless turned on
            # Features added after 0.4.0 stay off for an app that does not opt in.
            assert meta.get("dashboard", []) == []
            assert all(field.get("upload") is None for field in users["fields"])
            listed = (await s.client.get(f"{API}/models/users/items")).json()
            assert [item["data"]["username"] for item in listed["items"]] == ["admin"]
            assert "password_hash" not in str(listed)
            export = await s.client.get(f"{API}/models/users/export", params={"format": "csv"})
            assert export.status_code == 403
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- examples/basic


@pytest.fixture
def basic_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from tests.compat.v0_4_0.basic.app import create_app  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    app: FastAPI = create_app(f"sqlite+aiosqlite:///{tmp_path}/basic.db", bootstrap_admin=ADMIN)
    return app


async def test_v0_4_0_composite_keys_keep_their_wire_form(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        meta = (await s.client.get(f"{API}/meta")).json()
        stock = next(m for m in meta["models"] if m["identity"] == "stock_levels")
        assert stock["pk_fields"] == ["product_id", "warehouse"]
        listed = await s.client.get(f"{API}/models/stock_levels/items", params={"page_size": 50})
        assert listed.status_code == 200, listed.text
        pks = {row["pk"] for row in listed.json()["items"]}
        assert pks == {"1,Main", "1,A%2F1", "1,50%25", "2,north%2Ceast", "2,x%252Fy"}
        item = f"{API}/models/stock_levels/items/{'1,A%2F1'.replace('%', '%25')}"
        opened = await s.client.get(item)
        assert opened.status_code == 200, opened.text
        assert opened.json()["data"] == {"product_id": 1, "warehouse": "A/1", "quantity": 4}
        edited = await s.client.patch(item, json={"quantity": 9}, headers=s.headers)
        assert edited.status_code == 200, edited.text
        assert edited.json()["pk"] == "1,A%2F1"
        assert edited.json()["data"]["quantity"] == 9
        product = await s.client.patch(
            f"{API}/models/products/items/1", json={"name": "Widget 01b"}, headers=s.headers
        )
        assert product.status_code == 200, product.text
        assert product.json()["data"]["name"] == "Widget 01b"


async def test_v0_4_0_related_panels_list_children(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        meta = (await s.client.get(f"{API}/meta")).json()
        products = next(m for m in meta["models"] if m["identity"] == "products")
        assert [r["name"] for r in products["related"]] == ["stock_levels"]
        children = await s.client.get(
            f"{API}/models/stock_levels/items",
            params={"related_to": "products.stock_levels", "parent": "1"},
        )
        assert children.status_code == 200, children.text
        assert children.json()["total"] == 3
        missing = await s.client.get(
            f"{API}/models/stock_levels/items",
            params={"related_to": "products.stock_levels", "parent": "999"},
        )
        assert missing.status_code == 404


async def test_v0_4_0_products_export_as_csv(basic_app: FastAPI) -> None:
    async with basic_app.router.lifespan_context(basic_app), _client(basic_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        meta = (await s.client.get(f"{API}/meta")).json()
        products = next(m for m in meta["models"] if m["identity"] == "products")
        assert "csv" in products["export_formats"]
        response = await s.client.get(
            f"{API}/models/products/export", params={"format": "csv", "filter[in_stock]": "true"}
        )
        assert response.status_code == 200, response.text
        assert response.headers["content-disposition"].startswith("attachment;")
        assert response.content.startswith(b"\xef\xbb\xbf")
        header, *rows = csv.reader(io.StringIO(response.content.decode("utf-8-sig")))
        assert header[:3] == ["ID", "SKU", "Name"]
        assert len(rows) == 20  # 30 products, every third one out of stock
