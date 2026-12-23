"""The sync-engine example (examples/sync) works end to end on the source tree."""

from __future__ import annotations

import asyncio
import secrets
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine

from examples.sync import app as example_app
from examples.sync.app import create_app
from faststudio._sync_engine import wrap_engine

ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("demo-admin", "a long demo passphrase")
#: Demo rows per model (examples/sync/app.py).
ROWS = {"authors": 3, "books": 5, "loans": 3}


@pytest.fixture(autouse=True)
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))


@pytest.fixture
def app(tmp_path: Path) -> Iterator[FastAPI]:
    app = create_app(f"sqlite:///{tmp_path}/sync.db", bootstrap_admin=ADMIN)
    yield app
    # The example disposes its own engine on shutdown; FastStudio's wrapper keeps
    # idle worker threads for 30 s unless it is disposed too (tests/_leaks.py).
    wrap_engine(_engine(app)).sync_engine.dispose()


def _engine(app: FastAPI) -> Engine:
    engine = app.state.engine
    assert isinstance(engine, Engine)
    return engine


@asynccontextmanager
async def _running(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client,
    ):
        yield client


@asynccontextmanager
async def _signed_in(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with _running(app) as client:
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


async def _items(client: httpx.AsyncClient, identity: str, **params: str) -> list[Any]:
    response = await client.get(f"{API}/models/{identity}/items", params=params)
    assert response.status_code == 200, response.text
    items: list[Any] = response.json()["items"]
    return items


async def test_every_model_is_listed_with_no_unsupported_field(app: FastAPI) -> None:
    async with _signed_in(app) as client:
        meta = (await client.get(f"{API}/meta")).json()
        assert [m["identity"] for m in meta["models"]] == ["authors", "books", "loans"]
        for model in meta["models"]:
            unsupported = [f["name"] for f in model["fields"] if f["type"] == "unsupported"]
            assert unsupported == [], model["identity"]
            response = await client.get(f"{API}/models/{model['identity']}/items")
            assert response.status_code == 200, response.text
            assert response.json()["total"] == ROWS[model["identity"]]
        books = await _items(client, "books", q="dune")
        assert [row["data"]["title"] for row in books] == ["Dune", "Dune Messiah"]


async def test_create_edit_and_delete_a_book(app: FastAPI) -> None:
    async with _signed_in(app) as client:
        body = {
            "title": "The Left Hand of Darkness",
            "author_id": 2,
            "genre": "FICTION",
            "published_on": "1969-03-01",
        }
        created = await client.post(
            f"{API}/models/books/items", json=body, headers=_headers(client)
        )
        assert created.status_code == 201, created.text
        data = created.json()["data"]
        assert data["in_print"] is True  # the column default
        url = f"{API}/models/books/items/{created.json()['pk']}"
        edited = await client.patch(url, json={"in_print": False}, headers=_headers(client))
        assert edited.status_code == 200, edited.text
        assert edited.json()["data"]["in_print"] is False
        assert (await client.delete(url, headers=_headers(client))).status_code == 204
        assert (await client.get(url)).status_code == 404


async def test_mark_returned_runs_the_apps_sync_helper(app: FastAPI) -> None:
    """The action calls a plain sync function through `await session.run_sync(...)`."""
    async with _signed_in(app) as client:
        meta = (await client.get(f"{API}/meta")).json()
        loans_meta = next(m for m in meta["models"] if m["identity"] == "loans")
        assert [a["name"] for a in loans_meta["actions"]] == ["mark_returned"]

        loans = await _items(client, "loans")
        open_pks = [row["pk"] for row in loans if row["data"]["returned_on"] is None]
        assert len(open_pks) == 2
        response = await client.post(
            f"{API}/models/loans/actions/mark_returned",
            json={"pks": [row["pk"] for row in loans]},  # one of them is already returned
            headers=_headers(client),
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"message": "2 loans marked returned.", "count": 3}
        today = datetime.now(UTC).date().isoformat()
        after = {row["pk"]: row["data"]["returned_on"] for row in await _items(client, "loans")}
        assert all(after[pk] == today for pk in open_pks)
        assert len(set(after.values())) == 2  # the old return date is kept


async def test_the_host_endpoint_shares_the_engine(app: FastAPI) -> None:
    """The app's own sync route reads what the admin writes: one engine, one pool."""
    async with _signed_in(app) as client:
        response = await client.get("/api/books")
        assert response.status_code == 200, response.text
        books = response.json()
        assert len(books) == ROWS["books"]
        dune = next(book for book in books if book["title"] == "Dune")
        assert dune == {
            "id": dune["id"],
            "title": "Dune",
            "author": "Frank Herbert",
            "on_loan": True,
        }

        # Frank Herbert is author 1 in the demo data.
        body = {"title": "Children of Dune", "author_id": 1, "genre": "FICTION"}
        created = await client.post(
            f"{API}/models/books/items", json=body, headers=_headers(client)
        )
        assert created.status_code == 201, created.text
        titles = [book["title"] for book in (await client.get("/api/books")).json()]
        assert "Children of Dune" in titles


async def test_sqlite_enforces_foreign_keys_on_admin_connections(app: FastAPI) -> None:
    """The `connect` listener on the host engine sets the pragma on every pool connection."""
    async with _signed_in(app) as client:
        with _engine(app).connect() as connection:
            assert connection.exec_driver_sql("PRAGMA foreign_keys").scalar() == 1

        # Books have no `loans` relationship, so FastStudio's own related-rows
        # check does not see them: only the database refuses this delete, and
        # only with the pragma on (otherwise it would leave dangling loans).
        loans = await _items(client, "loans")
        book_pk = loans[0]["data"]["book_id"]
        response = await client.delete(
            f"{API}/models/books/items/{book_pk}", headers=_headers(client)
        )
        assert response.status_code == 409, response.text
        assert response.json()["error"]["code"] == "conflict"
        assert len(await _items(client, "loans")) == ROWS["loans"]


async def test_a_dangling_reference_is_refused_before_the_database(app: FastAPI) -> None:
    """FastStudio checks the referenced row itself, pragma or not."""
    async with _signed_in(app) as client:
        response = await client.post(
            f"{API}/models/loans/items",
            json={"book_id": 999, "borrower": "Nobody", "loaned_on": "2026-12-01"},
            headers=_headers(client),
        )
        assert response.status_code == 422, response.text
        assert len(await _items(client, "loans")) == ROWS["loans"]


async def test_createadmin_works_on_the_sync_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`faststudio createadmin --app examples.sync.app:create_app` (README)."""
    from faststudio.cli import CliIO, main  # noqa: PLC0415

    url = f"sqlite:///{tmp_path}/cli.db"
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_DATABASE_URL", url)
    first = create_app()
    async with _running(first):
        pass  # the first start creates the tables and the demo data
    wrap_engine(_engine(first)).sync_engine.dispose()

    passwords = [ADMIN[1], ADMIN[1]]
    out: list[str] = []
    io = CliIO(
        read_line=lambda _prompt: "",
        read_password=lambda _prompt: passwords.pop(0),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    argv = ["createadmin", "--app", "examples.sync.app:create_app", "--username", "cli-admin"]
    # The CLI disposes FastStudio's wrapper, never the app's engine (whose
    # lifespan it does not run): record the engines it builds, to close them.
    built: list[Engine] = []
    build = example_app.build_engine

    def recording_build(url: str) -> Engine:
        built.append(build(url))
        return built[-1]

    monkeypatch.setattr(example_app, "build_engine", recording_build)
    # main() runs its own event loop: keep it off this test's loop.
    try:
        code = await asyncio.to_thread(main, argv, io=io)
    finally:
        for engine in built:
            engine.dispose()
    assert built
    assert code == 0, out
    assert out[-1].startswith("Created admin 'cli-admin'")

    second = create_app()
    try:
        async with _running(second) as client:
            await client.get(f"{API}/auth/me")
            response = await client.post(
                f"{API}/auth/login",
                json={"username": "cli-admin", "password": ADMIN[1]},
                headers=_headers(client),
            )
            assert response.status_code == 200, response.text
    finally:
        wrap_engine(_engine(second)).sync_engine.dispose()


def test_main_runs_ephemeral_with_bootstrap_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from examples.sync import __main__ as cli  # noqa: PLC0415

    calls: list[dict[str, object]] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: calls.append(options))
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME", ADMIN[0])
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD", ADMIN[1])
    assert cli.main(["--ephemeral", "--port", "4321"]) == 0
    assert calls == [{"host": "127.0.0.1", "port": 4321, "log_level": "warning"}]


def test_main_warns_when_ephemeral_has_no_admin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from examples.sync import __main__ as cli  # noqa: PLC0415

    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    monkeypatch.delenv("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME", raising=False)
    assert cli.main(["--ephemeral"]) == 0
    assert "nobody can sign in" in capsys.readouterr().err
