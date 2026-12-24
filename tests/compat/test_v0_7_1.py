"""v0.7.1 apps keep working unchanged (v1.0 plan, hard constraint "no behaviour change on upgrade").

`tests/compat/v0_7_1/` is a frozen copy of the v0.7.1 README and of the two
examples v0.7 added (see SNAPSHOT.md): `examples/sync`, an existing sync
SQLAlchemy app (`create_engine`) adopting FastStudio, and `examples/sqlmodel`,
SQLModel table models on an async engine. These tests run that code, as
released, against the current FastStudio.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import sys
import threading
import time
import types
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Engine
from sqlalchemy.ext.asyncio import AsyncEngine

from faststudio import cli
from faststudio._sync_engine import THREAD_NAME_PREFIX, wrap_engine

SNAPSHOT = Path(__file__).parent / "v0_7_1"
ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("compat-admin", "a long compat passphrase")
#: How long disposed sync-engine workers may take to exit (they exit on their own thread).
WORKER_EXIT_DEADLINE = 5.0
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
#: The v0.7.1 shell config keys this snapshot relies on (one locale, no
#: theme). The block as a whole is outside the stability promise (ADR-0029
#: §1.2), so new keys may appear; these must keep their values.
V0_7_CONFIG: dict[str, Any] = {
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
    assert set(recorded) == {
        "README.md",
        "sync/__init__.py",
        "sync/app.py",
        "sync/models.py",
        "sqlmodel/__init__.py",
        "sqlmodel/app.py",
        "sqlmodel/models.py",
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


@asynccontextmanager
async def _running(app: FastAPI) -> AsyncIterator[_Session]:
    async with app.router.lifespan_context(app), _client(app) as s:
        yield s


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


async def _shell_and_sign_in(s: _Session, username: str, password: str) -> None:
    """The SPA shell is served, the API refuses anonymous calls, then sign in."""
    page = await s.client.get("/admin/")
    assert page.status_code == 200, page.text
    assert '<html lang="en">' in page.text
    config = _config(page)
    assert {key: config.get(key) for key in V0_7_CONFIG} == V0_7_CONFIG
    anonymous = await s.client.get(f"{API}/meta")
    assert anonymous.status_code == 401, anonymous.text
    assert (await s.client.get(f"{API}/auth/me")).status_code == 401
    assert await s.sign_in(username, "not the password") == 401
    assert await s.sign_in(username, password) == 200


def _new_sync_workers(before: set[threading.Thread]) -> set[threading.Thread]:
    return {
        t
        for t in threading.enumerate()
        if t.is_alive() and t.name.startswith(THREAD_NAME_PREFIX) and t not in before
    }


# --------------------------------------------------------------------------- README quickstart


def test_v0_7_1_readme_quickstart_runs_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """main.py, create_tables(), `faststudio createadmin --app main:admin`, sign in.

    The v0.7.1 README shows the quickstart on an async engine only; the sync
    engine is covered by its example (`test_v0_7_1_sync_example_quickstart`).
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
    exec(compile(main_code, "v0.7.1 README:main.py", "exec"), main.__dict__)
    engine = main.__dict__["engine"]
    assert isinstance(engine, AsyncEngine)
    try:
        asyncio.run(main.__dict__["create_tables"]())

        out: list[str] = []
        # username, then the email column; the password twice
        cli_io = _cli_io(["admin", "admin@example.com"], ["a long passphrase"] * 2, out)
        assert cli.main(["createadmin", "--app", "main:admin"], io=cli_io) == 0, out

        app = main.__dict__["app"]
        assert isinstance(app, FastAPI)
        asyncio.run(_quickstart_admin_works(app, engine))
    finally:
        asyncio.run(engine.dispose())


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
            listed = (await s.client.get(f"{API}/models/users/items")).json()
            assert [item["data"]["username"] for item in listed["items"]] == ["admin"]
            assert [item["data"]["email"] for item in listed["items"]] == ["admin@example.com"]
            assert "password_hash" not in str(listed)
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- examples/sync


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))


def _sync_engine(app: FastAPI) -> Engine:
    engine = app.state.engine
    assert isinstance(engine, Engine)
    return engine


def _close_sync_app(app: FastAPI) -> None:
    """Belt and braces: the example's lifespan already disposes its engine."""
    engine = _sync_engine(app)
    wrap_engine(engine).sync_engine.dispose()
    engine.dispose()


@pytest.fixture
def sync_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: None) -> Iterator[FastAPI]:
    from tests.compat.v0_7_1.sync.app import create_app  # noqa: PLC0415

    _serve_spa_shell(tmp_path, monkeypatch)
    app = create_app(f"sqlite:///{tmp_path}/sync.db", bootstrap_admin=ADMIN)
    yield app
    _close_sync_app(app)


def test_v0_7_1_sync_example_quickstart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: None
) -> None:
    """The example's own steps: first start, `faststudio createadmin --app ...:create_app`."""
    from tests.compat.v0_7_1.sync import app as example  # noqa: PLC0415

    assert "faststudio createadmin --app tests.compat.v0_7_1.sync.app:create_app" in str(
        example.__doc__
    )
    _serve_spa_shell(tmp_path, monkeypatch)
    # The documented override of the default ./sync-example.db.
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_DATABASE_URL", f"sqlite:///{tmp_path}/sync.db")

    first = example.create_app()
    try:
        asyncio.run(_start_and_stop(first))  # the first start creates the tables and demo data
    finally:
        _close_sync_app(first)

    # The CLI disposes FastStudio's wrapper, never the app's engine (whose
    # lifespan it does not run): record the engines it builds, to close them.
    built: list[Engine] = []
    build = example.build_engine

    def recording_build(url: str) -> Engine:
        built.append(build(url))
        return built[-1]

    monkeypatch.setattr(example, "build_engine", recording_build)
    out: list[str] = []
    argv = ["createadmin", "--app", "tests.compat.v0_7_1.sync.app:create_app"]
    try:
        code = cli.main([*argv, "--username", "admin"], io=_cli_io([], [ADMIN[1]] * 2, out))
    finally:
        for engine in built:
            wrap_engine(engine).sync_engine.dispose()
            engine.dispose()
    assert built
    assert code == 0, out
    assert out[-1].startswith("Created admin 'admin'"), out
    monkeypatch.setattr(example, "build_engine", build)

    second = example.create_app()
    try:
        asyncio.run(_sync_admin_works(second))
    finally:
        _close_sync_app(second)


async def _start_and_stop(app: FastAPI) -> None:
    async with app.router.lifespan_context(app):
        pass


async def _sync_admin_works(app: FastAPI) -> None:
    async with _running(app) as s:
        await _shell_and_sign_in(s, "admin", ADMIN[1])
        meta = await s.client.get(f"{API}/meta")
        assert meta.status_code == 200, meta.text
        assert [m["identity"] for m in meta.json()["models"]] == ["authors", "books", "loans"]
        listed = await s.client.get(f"{API}/models/books/items", params={"q": "dune"})
        assert listed.status_code == 200, listed.text
        assert [row["data"]["title"] for row in listed.json()["items"]] == [
            "Dune",
            "Dune Messiah",
        ]


async def test_v0_7_1_sync_example_crud(sync_app: FastAPI) -> None:
    async with _running(sync_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        body = {
            "title": "The Left Hand of Darkness",
            "author_id": 2,
            "genre": "FICTION",
            "published_on": "1969-03-01",
        }
        created = await s.client.post(f"{API}/models/books/items", json=body, headers=s.headers)
        assert created.status_code == 201, created.text
        assert created.json()["data"]["in_print"] is True  # the column default
        url = f"{API}/models/books/items/{created.json()['pk']}"

        read = await s.client.get(url)
        assert read.status_code == 200, read.text
        assert read.json()["data"]["title"] == "The Left Hand of Darkness"
        assert read.json()["data"]["published_on"] == "1969-03-01"

        edited = await s.client.patch(url, json={"in_print": False}, headers=s.headers)
        assert edited.status_code == 200, edited.text
        assert edited.json()["data"]["in_print"] is False

        assert (await s.client.delete(url, headers=s.headers)).status_code == 204
        assert (await s.client.get(url)).status_code == 404
        # The app's own sync route shares the engine: it sees the delete too.
        titles = [book["title"] for book in (await s.client.get("/api/books")).json()]
        assert "The Left Hand of Darkness" not in titles
        assert len(titles) == 5


async def test_v0_7_1_sync_example_run_sync_action(sync_app: FastAPI) -> None:
    """The `mark_returned` action hands the app's sync helper its Session (`run_sync`)."""
    async with _running(sync_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        loans = await s.client.get(f"{API}/models/loans/items")
        assert loans.status_code == 200, loans.text
        rows = loans.json()["items"]
        open_pks = [row["pk"] for row in rows if row["data"]["returned_on"] is None]
        assert open_pks
        response = await s.client.post(
            f"{API}/models/loans/actions/mark_returned",
            json={"pks": open_pks[:1]},
            headers=s.headers,
        )
        assert response.status_code == 200, response.text
        assert response.json() == {"message": "1 loan marked returned.", "count": 1}
        read = await s.client.get(f"{API}/models/loans/items/{open_pks[0]}")
        assert read.json()["data"]["returned_on"] == datetime.now(UTC).date().isoformat()


async def test_v0_7_1_disposing_the_host_engine_stops_the_sync_workers(
    sync_app: FastAPI,
) -> None:
    """The example's lifespan disposes only its own engine: FastStudio's workers exit too."""
    before = {t for t in threading.enumerate() if t.name.startswith(THREAD_NAME_PREFIX)}
    async with _running(sync_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        listed = await s.client.get(f"{API}/models/loans/items")
        assert listed.status_code == 200, listed.text
        workers = _new_sync_workers(before)
        assert workers, "the admin's queries ran on no sync-engine worker"
    # The lifespan's `engine.dispose()` (the host engine) has run; each worker
    # exits on its own thread, so wait for them, with a deadline.
    deadline = time.monotonic() + WORKER_EXIT_DEADLINE
    for worker in workers:
        worker.join(max(0.0, deadline - time.monotonic()))
    assert not _new_sync_workers(before), sorted(t.name for t in _new_sync_workers(before))


# --------------------------------------------------------------------------- examples/sqlmodel

_SQLMODEL_MODELS = "tests.compat.v0_7_1.sqlmodel.models"


def _sqlmodel_create_app() -> Callable[..., FastAPI]:
    """Import the snapshot's SQLModel app, skipping cleanly without SQLModel.

    SQLModel keeps every table model of a process in one registry and
    `SQLModel.metadata`, and `examples/sqlmodel` defines the same tables and
    class names, so the snapshot's models get a registry of their own: what a
    v0.7.1 app, alone in its process, has anyway. The code itself is unchanged.
    Only the mapping is isolated (`__mapper__.registry`, `__table__.metadata`):
    once the patch is undone, `Hero.metadata` resolves to SQLModel's again,
    which the app never reads (it creates its tables from `TABLES`).
    """
    pytest.importorskip("sqlmodel")
    from sqlalchemy.orm import registry  # noqa: PLC0415
    from sqlmodel import SQLModel  # noqa: PLC0415

    if _SQLMODEL_MODELS not in sys.modules:
        isolated = registry()
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(SQLModel, "_sa_registry", isolated)
            mp.setattr(SQLModel, "metadata", isolated.metadata)
            from tests.compat.v0_7_1.sqlmodel import models  # noqa: F401, PLC0415
    # Imported first through `app` (not through the patch above), the models
    # would map into SQLModel's registry and clash with examples/sqlmodel.
    snapshot_models = sys.modules[_SQLMODEL_MODELS]
    assert snapshot_models.Hero.__mapper__.registry is not SQLModel._sa_registry
    from tests.compat.v0_7_1.sqlmodel.app import create_app  # noqa: PLC0415

    return create_app


@pytest.fixture
def sqlmodel_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secret: None) -> FastAPI:
    create_app = _sqlmodel_create_app()
    _serve_spa_shell(tmp_path, monkeypatch)
    # The example's lifespan creates the tables and disposes its engine on exit.
    return create_app(f"sqlite+aiosqlite:///{tmp_path}/sqlmodel.db", bootstrap_admin=ADMIN)


async def test_v0_7_1_sqlmodel_example_meta_lists_its_models(sqlmodel_app: FastAPI) -> None:
    async with _running(sqlmodel_app) as s:
        await _shell_and_sign_in(s, *ADMIN)
        meta = await s.client.get(f"{API}/meta")
        assert meta.status_code == 200, meta.text
        models = {m["identity"]: m for m in meta.json()["models"]}
        assert list(models) == ["heroes", "teams", "powers"]
        heroes = {f["name"]: f for f in models["heroes"]["fields"]}
        # The example's FieldAdapter maps SQLModel's UTCDateTime to an editable datetime.
        assert heroes["created_at"]["type"] == "datetime"
        assert not any(f["type"] == "unsupported" for f in heroes.values())


async def test_v0_7_1_sqlmodel_example_list_and_create(sqlmodel_app: FastAPI) -> None:
    async with _running(sqlmodel_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        heroes = await s.client.get(f"{API}/models/heroes/items")
        assert heroes.status_code == 200, heroes.text
        assert sorted(row["data"]["name"] for row in heroes.json()["items"]) == [
            "Deadpond",
            "Rusty-Man",
            "Spider-Boy",
        ]

        created = await s.client.post(
            f"{API}/models/teams/items",
            json={"name": "Avengers", "headquarters": "Stark Tower"},
            headers=s.headers,
        )
        assert created.status_code == 201, created.text
        teams = await s.client.get(f"{API}/models/teams/items", params={"q": "stark"})
        assert teams.status_code == 200, teams.text
        assert [row["data"]["name"] for row in teams.json()["items"]] == ["Avengers"]
