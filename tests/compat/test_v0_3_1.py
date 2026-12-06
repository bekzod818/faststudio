"""v0.3.1 apps keep working unchanged (v0.4 plan, hard constraint 1; M33).

`tests/compat/v0_3_1/` is a frozen copy of the v0.3.1 README and
`examples/rbac` (see SNAPSHOT.md): row-level visibility, actions and the
audit log. These tests run that code, as released,
against the current FastStudio: an app that opts into nothing new behaves as
it did in 0.3.1.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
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
from itsdangerous import URLSafeSerializer
from sqlalchemy.ext.asyncio import AsyncEngine

SNAPSHOT = Path(__file__).parent / "v0_3_1"
ORIGIN = "https://testserver"
API = "/admin/api/v1"
SUPERUSER = ("demo-superuser", "a long demo passphrase")
READER_PASSWORD = "quiet harbour lamp 731"
EDITOR_PASSWORD = "amber canyon kite 482"


def test_snapshot_is_unchanged() -> None:
    """The snapshot must stay byte-identical to what SNAPSHOT.md recorded."""
    table = (SNAPSHOT / "SNAPSHOT.md").read_text(encoding="utf-8")
    recorded = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", table))
    assert set(recorded) == {
        "README.md",
        "rbac/__init__.py",
        "rbac/app.py",
        "rbac/models.py",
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


def _cookie_serializer() -> URLSafeSerializer:
    """How v0.1 to v0.3 sign the session cookie without a store (ADR-0004, ADR-0013)."""
    return URLSafeSerializer(
        os.environ["FASTSTUDIO_SECRET_KEY"],
        salt="faststudio.session",
        signer_kwargs={"digest_method": hashlib.sha256},
    )


# --------------------------------------------------------------------------- README quickstart


def test_v0_3_1_readme_quickstart_runs_unchanged(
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
    exec(compile(main_code, "v0.3.1 README:main.py", "exec"), main.__dict__)
    asyncio.run(main.__dict__["create_tables"]())

    lines = iter(["admin", "admin@example.com"])  # username, then the email column
    passwords = iter(["a long passphrase", "a long passphrase"])
    out: list[str] = []
    io = cli.CliIO(
        read_line=lambda prompt: next(lines),
        read_password=lambda prompt: next(passwords),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    assert cli.main(["createadmin", "--app", "main:admin"], io=io) == 0, out

    app, engine = main.__dict__["app"], main.__dict__["engine"]
    assert isinstance(app, FastAPI)
    assert isinstance(engine, AsyncEngine)
    asyncio.run(_quickstart_admin_works(app, engine))


async def _quickstart_admin_works(app: FastAPI, engine: AsyncEngine) -> None:
    try:
        async with _client(app) as s:
            assert await s.sign_in("admin", "a long passphrase") == 200
            # Without session_idle_timeout the cookie keeps the 4-item layout.
            payload = _cookie_serializer().loads(s.client.cookies["faststudio_session"])
            assert len(payload) == 4

            meta = (await s.client.get(f"{API}/meta")).json()
            assert meta["schema_version"] == "1"
            users = next(m for m in meta["models"] if m["identity"] == "users")
            assert users["permissions"] == {
                "view": True,
                "create": False,  # can_create = False in the v0.3.1 README
                "edit": True,
                "delete": True,
            }
            listed = (await s.client.get(f"{API}/models/users/items")).json()
            assert [item["data"]["username"] for item in listed["items"]] == ["admin"]
            assert "password_hash" not in str(listed)
            edited = await s.client.patch(
                f"{API}/models/users/items/1", json={"email": "new@example.com"}, headers=s.headers
            )
            assert edited.status_code == 200, edited.text
            assert edited.json()["data"]["email"] == "new@example.com"
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- examples/rbac


@pytest.fixture
def rbac_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    from tests.compat.v0_3_1.rbac.app import create_app  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    app: FastAPI = create_app(
        f"sqlite+aiosqlite:///{tmp_path}/rbac.db", bootstrap_superuser=SUPERUSER
    )
    return app


async def _permission_ids(s: _Session) -> dict[str, int]:
    response = await s.client.get(
        f"{API}/models/faststudio_permission/items", params={"page_size": 100}
    )
    assert response.status_code == 200, response.text
    return {row["data"]["codename"]: int(row["pk"]) for row in response.json()["items"]}


async def _staff_member(admin: _Session, username: str, password: str, codenames: list[str]) -> str:
    """A user in a group holding exactly `codenames`, with a password; returns its pk."""
    ids = await _permission_ids(admin)
    group = await admin.client.post(
        f"{API}/models/faststudio_group/items",
        json={"name": f"{username} group", "permissions": [ids[c] for c in codenames]},
        headers=admin.headers,
    )
    assert group.status_code == 201, group.text
    user = await admin.client.post(
        f"{API}/models/faststudio_user/items",
        json={"username": username, "groups": [int(group.json()["pk"])]},
        headers=admin.headers,
    )
    assert user.status_code == 201, user.text
    pk: str = user.json()["pk"]
    response = await admin.client.post(
        f"{API}/models/faststudio_user/items/{pk}/password",
        json={"new_password": password},
        headers=admin.headers,
    )
    assert response.status_code == 204, response.text
    return pk


async def test_v0_3_1_rbac_superuser_sees_everything(rbac_app: FastAPI) -> None:
    from tests.compat.v0_3_1.rbac.app import DEMO_ARTICLES  # noqa: PLC0415

    async with rbac_app.router.lifespan_context(rbac_app), _client(rbac_app) as admin:
        assert await admin.sign_in(*SUPERUSER) == 200
        meta = (await admin.client.get(f"{API}/meta")).json()
        assert [m["identity"] for m in meta["models"]] == [
            "faststudio_user",
            "faststudio_group",
            "faststudio_permission",
            "articles",
            "faststudio_audit_event",
        ]
        assert meta["capabilities"]["sign_out_everywhere"] is True
        articles = next(m for m in meta["models"] if m["identity"] == "articles")
        assert articles["permissions"] == {
            "view": True,
            "create": True,
            "edit": True,
            "delete": True,
        }
        assert [a["name"] for a in articles["actions"]] == ["publish", "delete_selected"]
        audit = next(m for m in meta["models"] if m["identity"] == "faststudio_audit_event")
        assert audit["permissions"] == {
            "view": True,
            "create": False,
            "edit": False,
            "delete": False,
        }
        assert {"articles.view", "articles.edit", "articles.publish"} <= set(
            await _permission_ids(admin)
        )
        listed = (await admin.client.get(f"{API}/models/articles/items")).json()
        assert listed["total"] == len(DEMO_ARTICLES)
        assert [row["pk"] for row in listed["items"]] == ["1", "2", "3"]


async def test_v0_3_1_rbac_reader_sees_only_published_articles(rbac_app: FastAPI) -> None:
    async with (
        rbac_app.router.lifespan_context(rbac_app),
        _client(rbac_app) as admin,
        _client(rbac_app) as reader,
    ):
        assert await admin.sign_in(*SUPERUSER) == 200
        await _staff_member(admin, "reader", READER_PASSWORD, ["articles.view"])
        assert await reader.sign_in("reader", READER_PASSWORD) == 200

        meta = (await reader.client.get(f"{API}/meta")).json()
        assert [(m["identity"], m["permissions"], m["actions"]) for m in meta["models"]] == [
            ("articles", {"view": True, "create": False, "edit": False, "delete": False}, [])
        ]
        # visible_rows: the draft (pk 2) does not exist for this admin.
        listed = (await reader.client.get(f"{API}/models/articles/items")).json()
        assert [row["pk"] for row in listed["items"]] == ["1", "3"]
        missing = await reader.client.get(f"{API}/models/articles/items/2")
        assert (missing.status_code, missing.json()["error"]["code"]) == (404, "not_found")
        refused = [
            await reader.client.patch(
                f"{API}/models/articles/items/1", json={"title": "x"}, headers=reader.headers
            ),
            await reader.client.post(
                f"{API}/models/articles/items", json={"title": "x"}, headers=reader.headers
            ),
            await reader.client.delete(f"{API}/models/articles/items/1", headers=reader.headers),
            await reader.client.post(
                f"{API}/models/articles/actions/publish",
                json={"pks": ["1"]},
                headers=reader.headers,
            ),
            await reader.client.get(f"{API}/models/faststudio_user/items"),
        ]
        codes = [(r.status_code, r.json()["error"]["code"]) for r in refused]
        assert codes == [(403, "forbidden")] * 5


async def test_v0_3_1_rbac_publish_action_is_audited(rbac_app: FastAPI) -> None:
    async with rbac_app.router.lifespan_context(rbac_app), _client(rbac_app) as admin:
        assert await admin.sign_in(*SUPERUSER) == 200
        draft = 2  # DEMO_ARTICLES order: the only unpublished one
        response = await admin.client.post(
            f"{API}/models/articles/actions/publish",
            json={"pks": [str(draft)]},
            headers=admin.headers,
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"count": 1, "message": "1 article published."}
        item = (await admin.client.get(f"{API}/models/articles/items/{draft}")).json()
        assert item["data"]["published"] is True

        events = (await admin.client.get(f"{API}/models/faststudio_audit_event/items")).json()
        seen = [
            (e["data"]["action"], e["data"]["model"], e["data"]["key"]) for e in events["items"]
        ]
        assert ("action:publish", "articles", str(draft)) in seen
        assert any(action == "login" for action, _, _ in seen)


async def test_v0_3_1_rbac_publish_rule_and_sign_out_everywhere(rbac_app: FastAPI) -> None:
    async with (
        rbac_app.router.lifespan_context(rbac_app),
        _client(rbac_app) as admin,
        _client(rbac_app) as editor,
    ):
        assert await admin.sign_in(*SUPERUSER) == 200
        await _staff_member(admin, "editor", EDITOR_PASSWORD, ["articles.edit"])
        assert await editor.sign_in("editor", EDITOR_PASSWORD) == 200
        draft, published = 2, 1  # DEMO_ARTICLES order
        ok = await editor.client.patch(
            f"{API}/models/articles/items/{draft}", json={"title": "y"}, headers=editor.headers
        )
        assert ok.status_code == 200, ok.text
        refused = await editor.client.patch(
            f"{API}/models/articles/items/{published}", json={"title": "y"}, headers=editor.headers
        )
        assert refused.status_code == 403

        ended = await editor.client.post(f"{API}/auth/sign-out-everywhere", headers=editor.headers)
        assert ended.status_code == 204, ended.text
        assert (await editor.client.get(f"{API}/auth/me")).status_code == 401


async def test_v0_3_1_rbac_audit_log_hides_events_of_hidden_rows(rbac_app: FastAPI) -> None:
    """visible_events with single-column keys (ADR-0016 B2): scoped viewers miss hidden rows."""
    async with (
        rbac_app.router.lifespan_context(rbac_app),
        _client(rbac_app) as admin,
        _client(rbac_app) as auditor,
    ):
        assert await admin.sign_in(*SUPERUSER) == 200
        draft, published = 2, 1  # DEMO_ARTICLES order
        for pk in (draft, published):
            edited = await admin.client.patch(
                f"{API}/models/articles/items/{pk}", json={"title": f"t{pk}"}, headers=admin.headers
            )
            assert edited.status_code == 200, edited.text
        await _staff_member(
            admin, "auditor", READER_PASSWORD, ["articles.view", "faststudio_audit_event.view"]
        )
        assert await auditor.sign_in("auditor", READER_PASSWORD) == 200

        events = (await auditor.client.get(f"{API}/models/faststudio_audit_event/items")).json()
        seen = {
            (e["data"]["action"], e["data"]["model"], e["data"]["key"]) for e in events["items"]
        }
        assert ("update", "articles", str(published)) in seen
        assert ("update", "articles", str(draft)) not in seen  # the draft is outside the scope
        assert {model for _, model, _ in seen} == {"articles"}  # no user, group or login events

        everything = (await admin.client.get(f"{API}/models/faststudio_audit_event/items")).json()
        all_seen = {(e["data"]["action"], e["data"]["key"]) for e in everything["items"]}
        assert ("update", str(draft)) in all_seen
