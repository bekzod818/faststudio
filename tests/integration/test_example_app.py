"""The example app (examples/basic) works end to end on the source tree."""

from __future__ import annotations

import json
import re
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from examples.basic.app import BRANDING, create_app
from examples.basic.db import PRODUCT_COUNT, TAG_NAMES, create_or_update_admin
from faststudio.introspection._fields import humanize

ORIGIN = "https://testserver"
USERNAME = "demo-admin"
PASSWORD = "a long demo passphrase"


@pytest.fixture
def secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    return f"sqlite+aiosqlite:///{tmp_path}/example.db"


@asynccontextmanager
async def _started(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client,
    ):
        yield client


async def _sign_in(client: httpx.AsyncClient, password: str = PASSWORD) -> httpx.Response:
    await client.get("/admin/api/v1/auth/me")
    token = client.cookies["faststudio_csrftoken"]
    return await client.post(
        "/admin/api/v1/auth/login",
        json={"username": USERNAME, "password": password},
        headers={"x-faststudio-csrf": token, "origin": ORIGIN},
    )


@pytest.mark.usefixtures("secret")
async def test_bootstrapped_admin_can_use_every_model(database_url: str) -> None:
    app = create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))
    async with _started(app) as client:
        assert (await client.get("/")).headers["location"] == "/admin/"
        assert (await _sign_in(client)).status_code == 200
        meta = (await client.get("/admin/api/v1/meta")).json()
        identities = [m["identity"] for m in meta["models"]]
        assert identities == [
            "users",
            "categories",
            "products",
            "tasks",
            "tags",
            "stock_levels",
            "task_assignments",
        ]
        users = next(m for m in meta["models"] if m["identity"] == "users")
        assert "password_hash" not in {f["name"] for f in users["fields"]}
        assert users["permissions"]["create"] is False
        products = (await client.get("/admin/api/v1/models/products/items")).json()
        assert products["total"] == PRODUCT_COUNT
        assert products["items"][0]["labels"] == {"category_id": "Hardware"}

        token = client.cookies["faststudio_csrftoken"]
        headers = {"x-faststudio-csrf": token, "origin": ORIGIN}
        created = await client.post(
            "/admin/api/v1/models/tasks/items",
            json={"title": "Write docs", "category_id": 2},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        refused = await client.delete("/admin/api/v1/models/categories/items/1", headers=headers)
        assert refused.status_code == 409  # products still reference it

        # Many-to-many: tasks carry tags (seeded, more than one page of choices).
        first = (await client.get("/admin/api/v1/models/tasks/items/1")).json()
        assert first["data"]["tags"] == [1, 2]
        assert first["many_labels"]["tags"] == {"1": "urgent", "2": "restock"}
        choices = (await client.get("/admin/api/v1/models/tasks/fields/tags/choices")).json()
        assert choices["total"] == len(TAG_NAMES) > len(choices["items"])
        tagged = await client.patch(
            f"/admin/api/v1/models/tasks/items/{created.json()['pk']}",
            json={"tags": [3, 4]},
            headers=headers,
        )
        assert tagged.status_code == 200, tagged.text
        assert tagged.json()["data"]["tags"] == [3, 4]
        links = (await client.get("/admin/api/v1/models/tags/items/3/links")).json()
        assert links["items"] == [
            {"identity": "tasks", "field": "tags", "label": "Tags", "count": 2}
        ]

        # Composite keys: one escaped key string per record (ADR-0020).
        stock = (await client.get("/admin/api/v1/models/stock_levels/items")).json()
        assert [row["pk"] for row in stock["items"]] == [
            "1,50%25",
            "1,A%2F1",
            "1,Main",
            "2,north%2Ceast",
            "2,x%252Fy",
        ]
        level = await client.get("/admin/api/v1/models/stock_levels/items/1%2CA%252F1")
        assert level.json()["data"] == {"product_id": 1, "warehouse": "A/1", "quantity": 4}
        stocked = await client.delete("/admin/api/v1/models/products/items/1", headers=headers)
        assert stocked.status_code == 409  # stock levels still reference it

        # Related panels (ADR-0021): a category's products, a task's assignments.
        categories = next(m for m in meta["models"] if m["identity"] == "categories")
        assert categories["related"] == [
            {
                "name": "products",
                "label": "Products",
                "target_identity": "products",
                "fk_field": "category_id",
            }
        ]
        books = (
            await client.get(
                "/admin/api/v1/models/products/items",
                params={"related_to": "categories.products", "parent": "2", "page_size": 10},
            )
        ).json()
        assert books["total"] == PRODUCT_COUNT // 2
        assert {row["data"]["category_id"] for row in books["items"]} == {2}
        me = (await client.get("/admin/api/v1/auth/me")).json()["user"]
        assigned = await client.post(
            "/admin/api/v1/models/task_assignments/items",
            json={"task_id": 1, "user_id": int(me["id"]), "role": "REVIEWER"},
            headers=headers,
        )
        assert assigned.status_code == 201, assigned.text
        assert assigned.json()["pk"] == f"1,{me['id']}"
        panel = (
            await client.get(
                "/admin/api/v1/models/task_assignments/items",
                params={"related_to": "tasks.assignments", "parent": "1"},
            )
        ).json()
        assert [row["data"]["role"] for row in panel["items"]] == ["REVIEWER"]
        busy = await client.delete("/admin/api/v1/models/tasks/items/1", headers=headers)
        assert busy.status_code == 409  # an assignment still references it


@pytest.mark.usefixtures("secret")
async def test_dashboard_widgets_show_the_demo_data(database_url: str) -> None:
    """The example's dashboard (ADR-0024): one request per widget."""
    app = create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))
    async with _started(app) as client:
        await _sign_in(client)
        widgets = (await client.get("/admin/api/v1/meta")).json()["dashboard"]
        assert [(w["kind"], w["title"]) for w in widgets] == [
            ("metric", "Products"),
            ("metric", "In stock"),
            ("metric", "Average price"),
            ("records", "Latest products"),
            ("chart", "Products by category"),
            ("chart", "Products by status"),
            ("chart", "Products added per month"),
        ]
        data = [(await client.get(f"/admin/api/v1/dashboard/{w['id']}")).json() for w in widgets]
        assert [d["value"] for d in data[:3]] == [PRODUCT_COUNT, 20, "78.49"]
        assert [row["pk"] for row in data[3]["rows"]] == ["30", "29", "28", "27", "26"]
        assert widgets[3]["fields"] == ["name", "price", "status", "category_id"]
        by_category = [(p["label"], p["value"]) for p in data[4]["points"]]
        assert by_category == [("Hardware", 15), ("Books", 15)]
        by_status = {(p["key"], p["value"]) for p in data[5]["points"]}
        assert by_status == {("DRAFT", 7), ("PUBLISHED", 8), ("ARCHIVED", 8), (None, 7)}
        assert widgets[6]["chart_kind"] == "line"
        assert len(data[6]["points"]) == 36  # the last 36 months, empty ones included


@pytest.mark.usefixtures("secret")
async def test_the_example_speaks_three_languages(database_url: str) -> None:
    """English keeps FastStudio's own labels; uz and ru translate every one (ADR-0025)."""
    app = create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))
    async with _started(app) as client:
        await _sign_in(client)
        metas = {
            locale: (
                await client.get("/admin/api/v1/meta", headers={"accept-language": locale})
            ).json()
            for locale in ("en", "uz", "ru")
        }
        english = metas["en"]["models"]
        for model in english:
            for field in model["fields"]:
                name = field["name"]
                default = "SKU" if name == "sku" else humanize(name, strip_id=name.endswith("_id"))
                assert field["label"] == default, (model["identity"], name)
                for choice in field["choices"] or ():  # `choice_labels` (ADR-0033)
                    assert choice["label"] == humanize(choice["value"]), (name, choice)
        assert [m["name_plural"] for m in metas["ru"]["models"]] == [
            "Пользователи",
            "Категории",
            "Товары",
            "Задачи",
            "Теги",
            "Остатки",
            "Назначения",
        ]
        assert [w["title"] for w in metas["uz"]["dashboard"]][:3] == [
            "Mahsulotlar",
            "Mavjud",
            "Oʻrtacha narx",  # noqa: RUF001 - Uzbek letter
        ]
        for locale in ("uz", "ru"):
            for model, translated in zip(english, metas[locale]["models"], strict=True):
                assert translated["name"] != model["name"]
                for field, other in zip(model["fields"], translated["fields"], strict=True):
                    if field["label"] not in {"ID", "SKU"}:
                        assert other["label"] != field["label"], (locale, field["name"])
                    pairs = zip(field["choices"] or (), other["choices"] or (), strict=True)
                    for choice, translated_choice in pairs:
                        assert translated_choice["value"] == choice["value"]  # wire unchanged
                        assert translated_choice["label"] != choice["label"], (locale, choice)


@pytest.mark.usefixtures("secret")
async def test_the_example_serves_its_theme(
    database_url: str, static_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The example's theme (ADR-0026): stylesheet, favicon and both logos, public."""
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    app = create_app(database_url)
    async with _started(app) as client:
        page = await client.get("/admin/")
        assert page.status_code == 200
        links = dict(
            re.findall(r'<link rel="(stylesheet|icon)" href="\./branding/([^"]+)">', page.text)
        )
        assert set(links) == {"stylesheet", "icon"}
        found = re.search(r'id="fs-config">(.*?)</script>', page.text, re.DOTALL)
        assert found is not None
        config = json.loads(found.group(1))
        assert config["logo_url"].startswith("/admin/branding/logo.")
        assert config["logo_dark_url"].startswith("/admin/branding/logo-dark.")

        # Signed out: the login page is branded, so every file is public.
        css = await client.get(f"/admin/branding/{links['stylesheet']}")
        assert css.status_code == 200
        assert "--fs-primary: #0f766e" in css.text
        assert "--fs-primary: #2dd4bf" in css.text
        icon = await client.get(f"/admin/branding/{links['icon']}")
        assert (icon.status_code, icon.headers["content-type"]) == (200, "image/png")
        assert icon.content == (BRANDING / "favicon.png").read_bytes()
        for key, file in (("logo_url", "logo.svg"), ("logo_dark_url", "logo-dark.svg")):
            logo = await client.get(config[key])
            assert logo.status_code == 200
            assert logo.headers["content-type"].startswith("image/svg+xml")
            assert logo.content == (BRANDING / file).read_bytes()


@pytest.mark.usefixtures("secret")
async def test_demo_data_is_seeded_once(database_url: str) -> None:
    for _ in range(2):
        app = create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))
        async with _started(app) as client:
            await _sign_in(client)
            total = (await client.get("/admin/api/v1/models/products/items")).json()["total"]
            assert total == PRODUCT_COUNT


@pytest.mark.usefixtures("secret")
async def test_without_bootstrap_nobody_can_sign_in(database_url: str) -> None:
    async with _started(create_app(database_url)) as client:
        assert (await _sign_in(client)).status_code == 401


@pytest.mark.parametrize(
    ("username", "message"),
    [
        ("", "empty"),
        (" admin", "spaces"),
        ("a" * 151, "at most 150"),
        ("ad\u202emin", "invalid characters"),
        ("ad\x00min", "invalid characters"),
    ],
)
async def test_create_admin_rejects_usernames_login_cannot_match(
    database_url: str, username: str, message: str
) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415

    engine = create_async_engine(database_url)
    try:
        with pytest.raises(ValueError, match=message):
            await create_or_update_admin(async_sessionmaker(engine), username, PASSWORD)
    finally:
        await engine.dispose()


async def test_create_admin_rejects_short_passwords(database_url: str) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine  # noqa: PLC0415

    engine = create_async_engine(database_url)
    try:
        with pytest.raises(ValueError, match="at least 12"):
            await create_or_update_admin(async_sessionmaker(engine), USERNAME, "short")
    finally:
        await engine.dispose()


@pytest.mark.usefixtures("secret")
async def test_demo_data_is_not_reinserted_into_a_used_database(database_url: str) -> None:
    """Products whose categories were all removed must not trigger a re-seed."""
    async with _started(create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))) as client:
        await _sign_in(client)
        headers = {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}
        for pk in range(1, PRODUCT_COUNT + 1):
            response = await client.patch(
                f"/admin/api/v1/models/products/items/{pk}",
                json={"category_id": None},
                headers=headers,
            )
            assert response.status_code == 200
        for pk in (1, 2):
            response = await client.delete(
                f"/admin/api/v1/models/categories/items/{pk}", headers=headers
            )
            assert response.status_code == 204
    # Restarting must not try to insert products 1..30 again.
    async with _started(create_app(database_url, bootstrap_admin=(USERNAME, PASSWORD))) as client:
        await _sign_in(client)
        categories = (await client.get("/admin/api/v1/models/categories/items")).json()
        assert categories["total"] == 0


def test_module_has_no_import_side_effects() -> None:
    import examples.basic.app as module  # noqa: PLC0415

    assert not hasattr(module, "app")  # run with: uvicorn ...:create_app --factory


@pytest.mark.usefixtures("secret")
def test_main_runs_ephemeral_with_bootstrap_admin(monkeypatch: pytest.MonkeyPatch) -> None:
    from examples.basic import __main__ as cli  # noqa: PLC0415

    calls: list[dict[str, object]] = []
    monkeypatch.setattr("uvicorn.run", lambda app, **options: calls.append(options))
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME", USERNAME)
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_ADMIN_PASSWORD", PASSWORD)
    assert cli.main(["--ephemeral", "--port", "4321"]) == 0
    assert calls == [{"host": "127.0.0.1", "port": 4321, "log_level": "warning"}]


@pytest.mark.usefixtures("secret")
def test_main_warns_when_ephemeral_has_no_admin(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from examples.basic import __main__ as cli  # noqa: PLC0415

    monkeypatch.setattr("uvicorn.run", lambda app, **options: None)
    monkeypatch.delenv("FASTSTUDIO_EXAMPLE_ADMIN_USERNAME", raising=False)
    assert cli.main(["--ephemeral"]) == 0
    assert "nobody can sign in" in capsys.readouterr().err


def _answers(monkeypatch: pytest.MonkeyPatch, *answers: str) -> None:
    replies = iter(answers)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(replies))


def test_create_admin_cli(
    database_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from examples.basic import create_admin  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_DATABASE_URL", database_url)
    _answers(monkeypatch, PASSWORD, "different passphrase")
    assert create_admin.main([USERNAME]) == 1
    assert "do not match" in capsys.readouterr().err
    _answers(monkeypatch, "short", "short")
    assert create_admin.main([USERNAME]) == 1
    assert "at least 12" in capsys.readouterr().err
    _answers(monkeypatch, PASSWORD, PASSWORD)
    assert create_admin.main([USERNAME]) == 0
    assert "Created admin 'demo-admin'." in capsys.readouterr().out
    _answers(monkeypatch, PASSWORD, PASSWORD)
    assert create_admin.main([USERNAME]) == 0
    out = capsys.readouterr()
    assert "Updated admin" in out.out
    assert PASSWORD not in out.out + out.err  # never echoed


def test_create_admin_cli_reports_database_errors_without_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from examples.basic import create_admin  # noqa: PLC0415

    # A corrupt file, not a missing directory: when aiosqlite fails to *connect*
    # it queues an unawaited stop on its worker thread, which can outlive
    # asyncio.run's loop and raise "Event loop is closed" (aiosqlite 0.22.1).
    # Here the connection opens and the first query fails, so dispose() closes it.
    corrupt = tmp_path / "corrupt.db"
    corrupt.write_bytes(b"this is not an SQLite database file" * 8)
    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_DATABASE_URL", f"sqlite+aiosqlite:///{corrupt}")
    _answers(monkeypatch, PASSWORD, PASSWORD)
    assert create_admin.main([USERNAME]) == 1
    err = capsys.readouterr().err
    assert err.strip() == "Could not save the admin (DatabaseError)."
    assert "not a database" not in err  # the driver's message stays hidden


@pytest.mark.usefixtures("secret")
async def test_the_cli_manages_the_example_through_its_app_factory(
    database_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`faststudio createadmin --app examples.basic.app:create_app` (item 2)."""
    import asyncio  # noqa: PLC0415

    from faststudio.cli import CliIO, main  # noqa: PLC0415

    monkeypatch.setenv("FASTSTUDIO_EXAMPLE_DATABASE_URL", database_url)
    async with _started(create_app(database_url)):
        pass  # the first start creates the tables and the demo data
    passwords = [PASSWORD, PASSWORD]
    out: list[str] = []
    io = CliIO(
        read_line=lambda _prompt: "",
        read_password=lambda _prompt: passwords.pop(0),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    argv = ["createadmin", "--app", "examples.basic.app:create_app", "--username", USERNAME]
    # main() runs its own event loop: keep it off this test's loop.
    code = await asyncio.to_thread(main, argv, io=io)
    assert code == 0, out
    assert out[-1].startswith(f"Created admin {USERNAME!r}")
    async with _started(create_app(database_url)) as client:
        assert (await _sign_in(client)).status_code == 200
