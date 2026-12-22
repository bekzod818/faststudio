"""The SQLModel example (examples/sqlmodel) works end to end on the source tree."""

from __future__ import annotations

import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest

pytest.importorskip("sqlmodel")

from fastapi import FastAPI

from examples.sqlmodel.app import create_app

ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("demo-admin", "a long demo passphrase")
#: Demo rows per model (examples/sqlmodel/app.py).
ROWS = {"heroes": 3, "teams": 2, "powers": 3}


@pytest.fixture(autouse=True)
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))


@pytest.fixture
def app(tmp_path: Path) -> FastAPI:
    return create_app(f"sqlite+aiosqlite:///{tmp_path}/sqlmodel.db", bootstrap_admin=ADMIN)


@asynccontextmanager
async def _signed_in(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client,
    ):
        await client.get(f"{API}/auth/me")
        response = await client.post(
            f"{API}/auth/login",
            json={"username": ADMIN[0], "password": ADMIN[1]},
            headers=_headers(client),
        )
        assert response.status_code == 200, response.text
        yield client


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def test_every_model_is_listed_and_every_field_is_editable(app: FastAPI) -> None:
    async with _signed_in(app) as client:
        meta = (await client.get(f"{API}/meta")).json()
        assert [m["identity"] for m in meta["models"]] == ["heroes", "teams", "powers"]
        for model in meta["models"]:
            unsupported = [f["name"] for f in model["fields"] if f["type"] == "unsupported"]
            assert unsupported == [], model["identity"]
            response = await client.get(f"{API}/models/{model['identity']}/items")
            assert response.status_code == 200, response.text
            assert response.json()["total"] == ROWS[model["identity"]]
        heroes = (await client.get(f"{API}/models/heroes/items", params={"q": "parq"})).json()
        assert [row["data"]["name"] for row in heroes["items"]] == ["Spider-Boy"]


async def test_create_edit_and_delete_a_hero(app: FastAPI) -> None:
    async with _signed_in(app) as client:
        body = {"name": "Captain North", "rank": "VETERAN", "powers": [1, 3]}
        created = await client.post(
            f"{API}/models/heroes/items", json=body, headers=_headers(client)
        )
        assert created.status_code == 201, created.text
        data = created.json()["data"]
        assert data["created_at"]  # default_factory, through the example's adapter
        assert sorted(data["powers"]) == [1, 3]
        url = f"{API}/models/heroes/items/{created.json()['pk']}"
        edited = await client.patch(
            url, json={"created_at": "2026-01-02T03:04:05"}, headers=_headers(client)
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["data"]["created_at"] == "2026-01-02T03:04:05"
        assert (await client.delete(url, headers=_headers(client))).status_code == 204


async def test_a_team_panel_lists_its_heroes(app: FastAPI) -> None:
    async with _signed_in(app) as client:
        teams = await client.get(f"{API}/models/teams/items", params={"q": "z-force"})
        [team] = teams.json()["items"]
        response = await client.get(
            f"{API}/models/heroes/items",
            params={"related_to": "teams.heroes", "parent": team["pk"]},
        )
        assert response.status_code == 200, response.text
        assert [row["data"]["name"] for row in response.json()["items"]] == ["Deadpond"]
