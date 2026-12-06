"""The RBAC example (examples/rbac) works end to end on the source tree."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from examples.rbac.app import DEMO_ARTICLES, create_app

ORIGIN = "https://testserver"
API = "/admin/api/v1"
SUPERUSER = ("demo-superuser", "a long demo passphrase")
READER_PASSWORD = "quiet harbour lamp 731"
EDITOR_PASSWORD = "amber canyon kite 482"


@pytest.fixture(autouse=True)
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(f"sqlite+aiosqlite:///{tmp_path}/rbac.db", bootstrap_superuser=SUPERUSER)


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client:
        yield client


async def _sign_in(client: httpx.AsyncClient, username: str, password: str) -> None:
    await client.get(f"{API}/auth/me")
    response = await client.post(
        f"{API}/auth/login",
        json={"username": username, "password": password},
        headers=_headers(client),
    )
    assert response.status_code == 200, response.text


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _permission_ids(client: httpx.AsyncClient) -> dict[str, int]:
    response = await client.get(
        f"{API}/models/faststudio_permission/items", params={"page_size": 100}
    )
    assert response.status_code == 200, response.text
    return {row["data"]["codename"]: int(row["pk"]) for row in response.json()["items"]}


async def _staff_member(
    admin: httpx.AsyncClient, username: str, password: str, codenames: list[str]
) -> None:
    """A user in a group holding exactly `codenames`, with a password."""
    ids = await _permission_ids(admin)
    group = await admin.post(
        f"{API}/models/faststudio_group/items",
        json={"name": f"{username} group", "permissions": [ids[c] for c in codenames]},
        headers=_headers(admin),
    )
    assert group.status_code == 201, group.text
    user = await admin.post(
        f"{API}/models/faststudio_user/items",
        json={"username": username, "groups": [int(group.json()["pk"])]},
        headers=_headers(admin),
    )
    assert user.status_code == 201, user.text
    pk = user.json()["pk"]
    response = await admin.post(
        f"{API}/models/faststudio_user/items/{pk}/password",
        json={"new_password": password},
        headers=_headers(admin),
    )
    assert response.status_code == 204, response.text


async def test_superuser_sees_contrib_admins_and_synced_permissions(app: FastAPI) -> None:
    async with app.router.lifespan_context(app), _client(app) as admin:
        await _sign_in(admin, *SUPERUSER)
        meta = (await admin.get(f"{API}/meta")).json()
        assert [m["identity"] for m in meta["models"]] == [
            "faststudio_user",
            "faststudio_group",
            "faststudio_permission",
            "articles",
            "faststudio_audit_event",
        ]
        codenames = set(await _permission_ids(admin))
        assert {"articles.view", "articles.edit", "articles.publish"} <= codenames
        articles = (await admin.get(f"{API}/models/articles/items")).json()
        assert articles["total"] == len(DEMO_ARTICLES)


async def test_a_view_only_group_gets_a_read_only_admin(app: FastAPI) -> None:
    async with app.router.lifespan_context(app), _client(app) as admin, _client(app) as reader:
        await _sign_in(admin, *SUPERUSER)
        await _staff_member(admin, "reader", READER_PASSWORD, ["articles.view"])
        await _sign_in(reader, "reader", READER_PASSWORD)

        meta = (await reader.get(f"{API}/meta")).json()
        assert [(m["identity"], m["permissions"]) for m in meta["models"]] == [
            ("articles", {"view": True, "create": False, "edit": False, "delete": False})
        ]
        assert (await reader.get(f"{API}/models/articles/items/1")).status_code == 200
        # visible_rows: without articles.edit, drafts do not exist for this admin.
        listed = (await reader.get(f"{API}/models/articles/items")).json()
        assert [row["data"]["published"] for row in listed["items"]] == [True, True]
        assert (await reader.get(f"{API}/models/articles/items/2")).status_code == 404
        refused = [
            await reader.patch(
                f"{API}/models/articles/items/1", json={"title": "x"}, headers=_headers(reader)
            ),
            await reader.post(
                f"{API}/models/articles/items", json={"title": "x"}, headers=_headers(reader)
            ),
            await reader.delete(f"{API}/models/articles/items/1", headers=_headers(reader)),
            await reader.get(f"{API}/models/faststudio_user/items"),
        ]
        assert [r.status_code for r in refused] == [403, 403, 403, 403]


async def test_published_articles_need_the_publish_permission(app: FastAPI) -> None:
    async with app.router.lifespan_context(app), _client(app) as admin, _client(app) as editor:
        await _sign_in(admin, *SUPERUSER)
        await _staff_member(admin, "editor", EDITOR_PASSWORD, ["articles.edit"])
        await _sign_in(editor, "editor", EDITOR_PASSWORD)
        draft, published = 2, 1  # DEMO_ARTICLES order
        ok = await editor.patch(
            f"{API}/models/articles/items/{draft}", json={"title": "y"}, headers=_headers(editor)
        )
        assert ok.status_code == 200, ok.text
        refused = await editor.patch(
            f"{API}/models/articles/items/{published}",
            json={"title": "y"},
            headers=_headers(editor),
        )
        assert refused.status_code == 403

        # Granting "articles.publish" (to the user directly) lifts the refusal.
        ids = await _permission_ids(admin)
        users = (await admin.get(f"{API}/models/faststudio_user/items")).json()["items"]
        pk = next(u["pk"] for u in users if u["data"]["username"] == "editor")
        grant = await admin.patch(
            f"{API}/models/faststudio_user/items/{pk}",
            json={"permissions": [ids["articles.publish"]]},
            headers=_headers(admin),
        )
        assert grant.status_code == 200, grant.text
        allowed = await editor.patch(
            f"{API}/models/articles/items/{published}",
            json={"title": "y"},
            headers=_headers(editor),
        )
        assert allowed.status_code == 200, allowed.text


async def test_publish_action_needs_the_publish_permission(app: FastAPI) -> None:
    async with app.router.lifespan_context(app), _client(app) as admin, _client(app) as editor:
        await _sign_in(admin, *SUPERUSER)
        await _staff_member(admin, "editor", EDITOR_PASSWORD, ["articles.view", "articles.edit"])
        await _sign_in(editor, "editor", EDITOR_PASSWORD)
        draft = 2  # DEMO_ARTICLES order: the only unpublished one
        editor_meta = (await editor.get(f"{API}/meta")).json()
        articles = next(m for m in editor_meta["models"] if m["identity"] == "articles")
        assert articles["actions"] == []  # neither "articles.publish" nor "articles.delete"
        refused = await editor.post(
            f"{API}/models/articles/actions/publish",
            json={"pks": [str(draft)]},
            headers=_headers(editor),
        )
        assert refused.status_code == 403

        meta = (await admin.get(f"{API}/meta")).json()
        actions = next(m for m in meta["models"] if m["identity"] == "articles")["actions"]
        assert [a["name"] for a in actions] == ["publish", "delete_selected"]
        response = await admin.post(
            f"{API}/models/articles/actions/publish",
            json={"pks": [str(draft)]},
            headers=_headers(admin),
        )
        assert response.json() == {"count": 1, "message": "1 article published."}
        item = (await admin.get(f"{API}/models/articles/items/{draft}")).json()
        assert item["data"]["published"] is True

        empty = await admin.post(
            f"{API}/models/articles/items", json={"title": "Empty"}, headers=_headers(admin)
        )
        refused = await admin.post(
            f"{API}/models/articles/actions/publish",
            json={"pks": [empty.json()["pk"]]},
            headers=_headers(admin),
        )
        assert refused.status_code == 409
        assert refused.json()["error"]["code"] == "action_refused"


async def test_the_audit_log_records_changes_for_the_superuser(app: FastAPI) -> None:
    async with app.router.lifespan_context(app), _client(app) as admin:
        await _sign_in(admin, *SUPERUSER)
        response = await admin.post(
            f"{API}/models/articles/actions/publish", json={"pks": ["2"]}, headers=_headers(admin)
        )
        assert response.status_code == 200, response.text
        events = (await admin.get(f"{API}/models/faststudio_audit_event/items")).json()["items"]
        actions = [(e["data"]["action"], e["data"]["model"], e["data"]["key"]) for e in events]
        assert ("action:publish", "articles", "2") in actions
        assert any(action == "login" for action, _, _ in actions)
