"""v1.0.1 apps keep working unchanged on every 1.x (ADR-0029 §5, compat snapshots).

`tests/compat/v1_0_1/` is a frozen copy of the v1.0.1 README (see
SNAPSHOT.md), the snapshot of the 1.0 minor; no example changed since 0.8,
so the earlier snapshots cover them. These tests run the README's
quickstart, as released, against the current FastStudio and check that it
emits no warning (a warning-free 1.0 app runs unchanged on 1.x). They also
exercise what the quickstart's `UserAdmin` declares (`search_fields`,
`list_filter`, `exclude`, `can_create = False`) through the public HTTP API.
Its assertions are public assertions (ADR-0029 §5): they change only
through an ADR.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sys
import types
import warnings
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import faststudio
from faststudio import cli

SNAPSHOT = Path(__file__).parent / "v1_0_1"
FASTSTUDIO_PACKAGE = Path(faststudio.__file__).parent
ORIGIN = "https://testserver"
API = "/admin/api/v1"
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
#: The v1.0.1 shell config keys this snapshot relies on (one locale, no
#: theme). The block as a whole is outside the stability promise (ADR-0029
#: §1.2), so new keys may appear; these must keep their values.
V1_0_CONFIG: dict[str, Any] = {
    "api_url": "/admin/api/v1",
    "base_url": "/admin",
    "locale": "en",
    "schema_version": "1",
    "title": "FastStudio",
}


def test_snapshot_is_unchanged() -> None:
    """The snapshot must stay byte-identical to what SNAPSHOT.md recorded."""
    table = (SNAPSHOT / "SNAPSHOT.md").read_text(encoding="utf-8")
    recorded = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", table))
    assert set(recorded) == {"README.md"}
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


def _serve_spa_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(INDEX, encoding="utf-8")
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static)


def _cli_io(lines: list[str], passwords: list[str], out: list[str]) -> cli.CliIO:
    return cli.CliIO(
        read_line=lambda prompt: lines.pop(0),
        read_password=lambda prompt: passwords.pop(0),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )


def _createadmin(username: str, email: str, password: str) -> None:
    """`faststudio createadmin --app main:admin`: username, then email, password twice."""
    out: list[str] = []
    cli_io = _cli_io([username, email], [password] * 2, out)
    assert cli.main(["createadmin", "--app", "main:admin"], io=cli_io) == 0, out


async def _shell_and_sign_in(s: _Session, username: str, password: str) -> None:
    """The SPA shell is served, the API refuses anonymous calls, then sign in."""
    page = await s.client.get("/admin/")
    assert page.status_code == 200, page.text
    assert '<html lang="en">' in page.text
    config = _config(page)
    assert {key: config.get(key) for key in V1_0_CONFIG} == V1_0_CONFIG
    anonymous = await s.client.get(f"{API}/meta")
    assert anonymous.status_code == 401, anonymous.text
    assert (await s.client.get(f"{API}/auth/me")).status_code == 401
    assert await s.sign_in(username, "not the password") == 401
    assert await s.sign_in(username, password) == 200


def _describe(caught: list[warnings.WarningMessage]) -> list[str]:
    return [f"{w.category.__name__}: {w.message} ({w.filename}:{w.lineno})" for w in caught]


def _issues(response: httpx.Response) -> list[tuple[list[Any], str]]:
    body = response.json()
    assert body["error"]["code"] == "validation_error", body
    return [(issue["loc"], issue["type"]) for issue in body["error"]["details"]]


# --------------------------------------------------------------------------- README quickstart


def test_v1_0_1_readme_quickstart_runs_unchanged_and_warning_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """main.py, create_tables(), `faststudio createadmin --app main:admin`, sign in, use it.

    The whole run, from executing main.py to the last request, emits no
    warning: the suite already turns warnings into errors, but here every
    warning is recorded (`simplefilter("always")`), so none can be hidden by
    a filter or by Python's once-per-location registry.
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
    # Startup warnings (e.g. public ModelAdmin helpers) go to the logger.
    caplog.set_level(logging.WARNING, logger="faststudio")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        exec(compile(main_code, "v1.0.1 README:main.py", "exec"), main.__dict__)
        engine = main.__dict__["engine"]
        assert isinstance(engine, AsyncEngine)
        try:
            asyncio.run(main.__dict__["create_tables"]())
            _createadmin("admin", "admin@example.com", "a long passphrase")
            _createadmin("operator", "ops@example.org", "another long passphrase")

            app = main.__dict__["app"]
            assert isinstance(app, FastAPI)
            asyncio.run(_quickstart_admin_works(app, engine))
        finally:
            asyncio.run(engine.dispose())

    logged = [r for r in caplog.records if r.name.split(".")[0] == "faststudio"]
    assert logged == [], [r.getMessage() for r in logged]
    # The two narrower checks only give a clearer failure message than the last one.
    deprecations = [
        w for w in caught if issubclass(w.category, faststudio.FastStudioDeprecationWarning)
    ]
    assert deprecations == [], _describe(deprecations)
    from_faststudio = [w for w in caught if Path(w.filename).is_relative_to(FASTSTUDIO_PACKAGE)]
    assert from_faststudio == [], _describe(from_faststudio)
    assert caught == [], _describe(caught)


async def _quickstart_admin_works(app: FastAPI, engine: AsyncEngine) -> None:
    try:
        async with _client(app) as s:
            await _shell_and_sign_in(s, "admin", "a long passphrase")
            meta = await s.client.get(f"{API}/meta")
            assert meta.status_code == 200, meta.text
            body = meta.json()
            assert body["schema_version"] == "1"
            assert body["title"] == "FastStudio"
            users = next(m for m in body["models"] if m["identity"] == "users")
            assert users["name"] == "User"
            assert users["name_plural"] == "Users"
            assert users["list_display"] == ["id", "username", "email", "is_active", "is_admin"]
            assert users["search_fields"] == ["username", "email"]
            assert [(f["field"], f["kind"]) for f in users["list_filter"]] == [
                ("is_active", "boolean"),
                ("is_admin", "boolean"),
            ]
            # can_create = False; viewing, editing and deleting stay allowed.
            # Response objects may gain fields (ADR-0029 §1.2): compare these keys only.
            permissions = {k: users["permissions"][k] for k in ("view", "create", "edit", "delete")}
            assert permissions == {"view": True, "create": False, "edit": True, "delete": True}
            # exclude = ["password_hash"]: never shown ...
            assert "password_hash" not in {f["name"] for f in users["fields"]}
            await _users_list_search_and_filter(s)
            await _users_writes_honour_the_options(s)
    finally:
        await engine.dispose()


async def _usernames(s: _Session, params: dict[str, str]) -> list[str]:
    listed = await s.client.get(f"{API}/models/users/items", params=params)
    assert listed.status_code == 200, listed.text
    assert "password_hash" not in listed.text
    return sorted(item["data"]["username"] for item in listed.json()["items"])


async def _users_list_search_and_filter(s: _Session) -> None:
    listed = (await s.client.get(f"{API}/models/users/items")).json()
    assert listed["total"] == 2
    emails = {item["data"]["username"]: item["data"]["email"] for item in listed["items"]}
    assert emails == {"admin": "admin@example.com", "operator": "ops@example.org"}
    assert await _usernames(s, {}) == ["admin", "operator"]
    # search_fields: username and email, case-insensitive contains.
    assert await _usernames(s, {"q": "OPER"}) == ["operator"]
    assert await _usernames(s, {"q": "example.com"}) == ["admin"]
    assert await _usernames(s, {"q": "nobody"}) == []
    # list_filter: is_active / is_admin (both admins start active).
    assert await _usernames(s, {"filter[is_admin]": "true"}) == ["admin", "operator"]
    assert await _usernames(s, {"filter[is_active]": "false"}) == []
    # A field outside the allowlists is refused, not ignored.
    refused = await s.client.get(f"{API}/models/users/items", params={"filter[email]": "x"})
    assert refused.status_code == 400, refused.text


async def _users_writes_honour_the_options(s: _Session) -> None:
    listed = (await s.client.get(f"{API}/models/users/items", params={"q": "operator"})).json()
    (operator,) = listed["items"]
    item = f"{API}/models/users/items/{operator['pk']}"

    # exclude = ["password_hash"]: ... and never accepted.
    sneaked = await s.client.patch(item, json={"password_hash": "x"}, headers=s.headers)
    assert sneaked.status_code == 422, sneaked.text
    assert (["password_hash"], "extra_forbidden") in _issues(sneaked)

    # can_create = False: accounts come from `faststudio createadmin`.
    created = await s.client.post(
        f"{API}/models/users/items",
        json={"username": "x", "email": "x@example.com"},
        headers=s.headers,
    )
    assert created.status_code == 403, created.text
    assert await _usernames(s, {}) == ["admin", "operator"]

    # The listed fields stay editable, and the filter sees the change.
    changed = await s.client.patch(item, json={"is_active": False}, headers=s.headers)
    assert changed.status_code == 200, changed.text
    assert await _usernames(s, {"filter[is_active]": "false"}) == ["operator"]
    assert await _usernames(s, {"filter[is_active]": "true"}) == ["admin"]
