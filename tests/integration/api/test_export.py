"""CSV export over HTTP (ADR-0022, M38).

Runs on SQLite, and on PostgreSQL / MySQL when their throwaway URLs are set.
"""

from __future__ import annotations

import asyncio
import csv
import io
import tempfile
import tracemalloc
import zipfile
from collections.abc import AsyncIterator, Awaitable, Callable, MutableMapping
from contextlib import AsyncExitStack
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import IO, Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ColumnElement, ForeignKey, Numeric, String, Text, insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio._i18n import CATALOGS
from faststudio.api import _export as _export_module
from faststudio.api import _serialize
from faststudio.api import export as export_route
from faststudio.audit import AuditEvent
from faststudio.auth.permissions import current_admin
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import AuthBase, AuthPermission, AuthUser, PermBackend
from tests.factories.auth_models import user_permissions as perm_links
from tests.integration.security.test_session_idle import Clock, _session_headers, _with_clock

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"


class ExBase(DeclarativeBase):
    pass


class Region(ExBase):
    """Not registered: a foreign key to it gets no label column."""

    __tablename__ = "ex_regions"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)


class Shop(ExBase):
    __tablename__ = "ex_shops"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40))
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    region_id: Mapped[int | None] = mapped_column(ForeignKey("ex_regions.id"), nullable=True)
    # An eager collection: exports must not load it (yield_per refuses joined eager loads).
    items: Mapped[list[Item]] = relationship(lazy="joined", back_populates="shop")


class Item(ExBase):
    __tablename__ = "ex_items"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    amount: Mapped[int] = mapped_column(default=0)
    price: Mapped[Decimal] = mapped_column(Numeric(8, 2), default=Decimal("0"))
    flag: Mapped[bool] = mapped_column(default=False)
    shop_id: Mapped[int | None] = mapped_column(ForeignKey("ex_shops.id"), nullable=True)
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    secret: Mapped[str] = mapped_column(String(20), default="s3cret")
    # An eager relation: exports must not run its query on the cursor's connection.
    shop: Mapped[Shop | None] = relationship(lazy="selectin", back_populates="items")


class Plain(ExBase):
    """A model without export."""

    __tablename__ = "ex_plain"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)


def _hidden(column: Any, request: Request) -> ColumnElement[bool] | None:
    return None if current_admin(request).username == "root" else column != "secret"


class ShopAdmin(ModelAdmin, model=Shop):
    identity = "shops"
    list_display = ("id",)
    export_fields = ("id", "name", "region_id")  # beyond list_display
    can_export = True

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _hidden(Shop.owner, request)


class ItemAdmin(ModelAdmin, model=Item):
    identity = "items"
    list_display = ("id", "name", "note", "amount", "price", "flag", "shop_id")
    search_fields = ("name",)
    list_filter = ("flag",)
    exclude = ("secret",)
    column_labels = {"note": "=Note", "shop_id": "@Shop"}  # noqa: RUF012
    can_export = True

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return _hidden(Item.owner, request)


class PlainAdmin(ModelAdmin, model=Plain):
    identity = "plain"


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "scoped": ("items.view", "items.export", "shops.view"),
    "noshops": ("items.view", "items.export"),
    "viewonly": ("items.view",),
    "exportonly": ("items.export",),
}
SHOPS = ((1, "=Main", "alice"), (2, "Hidden shop", "secret"))
ITEMS: tuple[tuple[Any, ...], ...] = (
    # id, name, note, amount, price, flag, shop_id, owner
    (1, "apple", "=HYPERLINK(1)", -5, Decimal("-1.50"), True, 1, "alice"),
    (2, "banana", "+cmd", 3, Decimal("2.00"), False, 2, "alice"),
    (3, "cherry", "-x", 0, Decimal("0.00"), True, None, "alice"),
    (4, "@date", "\tTab", 7, Decimal("9.99"), False, 1, "alice"),
    (5, "hidden", "secret row", 1, Decimal("1.00"), True, 1, "secret"),
)


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/export.db")
    async with engine.begin() as conn:
        for base in (ExBase, AuthBase):
            await conn.run_sync(base.metadata.drop_all)
            await conn.run_sync(base.metadata.create_all)
    codenames = sorted({c for granted in USERS.values() for c in granted})
    async with AsyncSession(engine) as session:
        session.add_all(AuthPermission(id=i, codename=c) for i, c in enumerate(codenames, 1))
        ids = {c: i for i, c in enumerate(codenames, 1)}
        password_hash = hash_password(PASSWORD)
        session.add_all(
            AuthUser(id=i, username=name, password_hash=password_hash, is_superuser=name == "root")
            for i, name in enumerate(USERS, 1)
        )
        session.add_all(Shop(id=i, name=n, owner=o) for i, n, o in SHOPS)
        await session.flush()
        session.add_all(
            Item(id=i, name=n, note=no, amount=a, price=p, flag=f, shop_id=s, owner=o)
            for i, n, no, a, p, f, s, o in ITEMS
        )
        names = list(USERS)
        await session.execute(
            insert(perm_links),
            [
                {"user_id": names.index(user) + 1, "permission_id": ids[c]}
                for user, granted in USERS.items()
                for c in granted
            ],
        )
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            for base in (ExBase, AuthBase):
                await conn.run_sync(base.metadata.drop_all)
        await engine.dispose()


class MemorySink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        del session
        self.events.append(event)


@pytest.fixture
def sink() -> MemorySink:
    return MemorySink()


@pytest.fixture
def no_excel(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the `excel` extra is not installed."""
    monkeypatch.setattr(_export_module, "_has_openpyxl", lambda: False)


@pytest.fixture
def options() -> dict[str, Any]:
    return {}


@pytest.fixture
def admin(
    app: FastAPI, db: AsyncEngine, secret_key: str, sink: MemorySink, options: dict[str, Any]
) -> Admin:
    instance = Admin(
        app,
        engine=db,
        auth_backend=PermBackend(),
        secret_key=secret_key,
        audit_log=sink,
        **options,
    )
    for model_admin in (ShopAdmin, ItemAdmin, PlainAdmin):
        instance.register(model_admin)
    return instance


SignIn = Callable[[str], Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def sign_in(app: FastAPI, admin: Admin) -> AsyncIterator[SignIn]:
    del admin
    async with AsyncExitStack() as stack:

        async def _sign_in(username: str) -> httpx.AsyncClient:
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            headers = {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": PASSWORD},
                headers=headers,
            )
            assert response.status_code == 200, response.text
            return http

        yield _sign_in


async def _export(http: httpx.AsyncClient, model: str = "items", **params: str) -> httpx.Response:
    return await http.get(f"{API}/models/{model}/export", params={"format": "csv", **params})


def _table(response: httpx.Response) -> list[list[str]]:
    assert response.status_code == 200, response.text
    text = response.content.decode("utf-8")
    assert text.startswith("﻿")
    return list(csv.reader(io.StringIO(text[1:])))


HEADER = [
    "ID",
    "Name",
    "'=Note",
    "Amount",
    "Price",
    "Flag",
    "'@Shop",
    "'@Shop (label)",
]


# --------------------------------------------------------------------------- metadata


async def test_meta_lists_formats_only_where_export_is_allowed(sign_in: SignIn) -> None:
    async def formats(username: str) -> dict[str, list[str]]:
        meta = (await (await sign_in(username)).get(f"{API}/meta")).json()
        assert meta["max_export_rows"] == 10_000
        return {m["identity"]: m["export_formats"] for m in meta["models"]}

    both = ["csv", "xlsx"]  # the test environment has the `excel` extra
    assert await formats("root") == {"shops": both, "items": both, "plain": []}
    assert await formats("scoped") == {"shops": [], "items": both}  # no shops.export
    assert await formats("viewonly") == {"items": []}  # no export permission


async def test_without_the_extra_only_csv_is_offered(sign_in: SignIn, no_excel: None) -> None:
    root = await sign_in("root")
    meta = (await root.get(f"{API}/meta")).json()
    assert {m["identity"]: m["export_formats"] for m in meta["models"]}["items"] == ["csv"]


@pytest.mark.parametrize("options", [{"max_export_rows": 3}])
async def test_meta_publishes_the_cap(sign_in: SignIn) -> None:
    meta = (await (await sign_in("root")).get(f"{API}/meta")).json()
    assert meta["max_export_rows"] == 3


# --------------------------------------------------------------------------- the file


async def test_exports_the_list_as_csv(sign_in: SignIn) -> None:
    response = await _export(await sign_in("root"))
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="items-')
    assert disposition.endswith('.csv"')
    assert response.headers["cache-control"] == "no-store"
    rows = _table(response)
    assert rows[0] == HEADER
    assert rows[1:] == [
        # Text that a spreadsheet would run is escaped; numbers are not.
        ["1", "apple", "'=HYPERLINK(1)", "-5", "-1.50", "true", "1", "'=Main"],
        ["2", "banana", "'+cmd", "3", "2.00", "false", "2", "Hidden shop"],
        ["3", "cherry", "'-x", "0", "0.00", "true", "", ""],
        ["4", "'@date", "'\tTab", "7", "9.99", "false", "1", "'=Main"],
        ["5", "hidden", "secret row", "1", "1.00", "true", "1", "'=Main"],
    ]
    assert "s3cret" not in response.text  # excluded fields are never exported


@pytest.mark.parametrize("options", [{"locales": ("en", "uz", "ru")}])
async def test_exports_do_not_vary_by_locale(sign_in: SignIn) -> None:
    http = await sign_in("root")
    response = await _export(http)
    assert response.status_code == 200
    assert "vary" not in response.headers
    assert "content-language" not in response.headers
    refused = await http.get(f"{API}/models/plain/export", params={"format": "csv"})
    assert refused.status_code == 403
    assert "vary" not in refused.headers  # the route's refusals do not vary either
    assert "content-language" not in refused.headers


@pytest.mark.parametrize("options", [{"locales": ("en", "uz", "ru")}])
async def test_export_errors_before_the_route_use_the_default_locale(
    app: FastAPI, admin: Admin, sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    del admin
    monkeypatch.setitem(CATALOGS["ru"], "error.not_authenticated", "Vkhod nuzhen.")
    monkeypatch.setitem(CATALOGS["ru"], "error.not_found", "Ne naydeno.")
    russian = {"accept-language": "ru"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as anon:
        anonymous = await anon.get(f"{API}/models/shops/export", headers=russian)
        assert anonymous.status_code == 401
        assert anonymous.json()["error"]["message"] == "Authentication required."
        assert "vary" not in anonymous.headers
        assert "content-language" not in anonymous.headers
        other = await anon.get(f"{API}/models/shops/items", headers=russian)
        assert other.json()["error"]["message"] == "Vkhod nuzhen."  # only exports are fixed
        assert other.headers["content-language"] == "ru"
    http = await sign_in("root")
    unknown = await http.get(f"{API}/models/nope/export", headers=russian)
    assert unknown.status_code == 404
    assert unknown.json()["error"]["message"] == "Not found."
    assert "vary" not in unknown.headers
    assert "content-language" not in unknown.headers
    longer = await http.get(f"{API}/models/shops/export/extra", headers=russian)
    assert longer.status_code == 404
    assert longer.json()["error"]["message"] == "Ne naydeno."  # exact segments only
    assert longer.headers["content-language"] == "ru"


@pytest.mark.parametrize("options", [{"locales": ("en", "ru"), "max_export_rows": 3}])
async def test_exports_use_the_default_locale(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CATALOGS["ru"], "export.label_column", "{label} (nadpis)")
    monkeypatch.setitem(
        CATALOGS["ru"],
        "error.export_rows",
        dict.fromkeys(("one", "few", "many", "other"), "Ne bolee {limit} strok."),
    )
    http = await sign_in("root")
    http.headers["accept-language"] = "ru"
    header = _table(await _export(http, q="apple"))[0]
    assert header[-1] == "'@Shop (label)"
    refused = await _export(http)
    assert refused.status_code == 422
    assert refused.json()["error"]["message"] == (
        "At most 3 rows can be exported; narrow the list with search or filters."
    )
    assert "content-language" not in refused.headers


@pytest.mark.parametrize(
    "options", [{"locales": ("en", "ru"), "default_locale": "ru", "max_export_rows": 3}]
)
async def test_exports_in_a_russian_default(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(CATALOGS["ru"], "export.label_column", "{label} (nadpis)")
    monkeypatch.setitem(
        CATALOGS["ru"],
        "error.export_rows",
        dict.fromkeys(("one", "few", "many", "other"), "Ne bolee {limit} strok."),
    )
    http = await sign_in("root")
    http.headers["accept-language"] = "en"
    header = _table(await _export(http, q="apple"))[0]
    assert header[-1] == "'@Shop (nadpis)"
    refused = await _export(http)
    assert refused.json()["error"]["message"] == "Ne bolee 3 strok."


async def test_rows_and_labels_follow_the_admins_scope(sign_in: SignIn) -> None:
    rows = _table(await _export(await sign_in("scoped")))
    assert [row[0] for row in rows[1:]] == ["1", "2", "3", "4"]  # row 5 is hidden
    # A label of a shop outside the scope is its key, as in lists (ADR-0014).
    assert rows[2][6:] == ["2", "2"]
    assert rows[1][6:] == ["1", "'=Main"]


async def test_labels_of_a_model_the_admin_cannot_view_are_keys(sign_in: SignIn) -> None:
    rows = _table(await _export(await sign_in("noshops")))
    assert rows[1][6:] == ["1", "1"]


async def test_search_filters_and_ordering_apply(sign_in: SignIn) -> None:
    root = await sign_in("root")
    rows = _table(await _export(root, **{"filter[flag]": "true", "ordering": "-amount"}))
    assert [row[0] for row in rows[1:]] == ["5", "3", "1"]
    rows = _table(await _export(root, q="an"))
    assert [row[1] for row in rows[1:]] == ["banana"]
    # Equal values are ordered by the key (ADR-0022 §6).
    rows = _table(await _export(root, ordering="-flag"))
    assert [row[0] for row in rows[1:]] == ["1", "3", "5", "2", "4"]
    rows = _table(await _export(root, ordering="flag"))
    assert [row[0] for row in rows[1:]] == ["2", "4", "1", "3", "5"]


async def test_an_empty_export_is_the_header_alone(sign_in: SignIn) -> None:
    assert _table(await _export(await sign_in("root"), q="nothing like it")) == [HEADER]


async def test_export_fields_beyond_the_list_and_unregistered_targets(sign_in: SignIn) -> None:
    """`export_fields` loads columns the list does not; an eager collection is not loaded."""
    rows = _table(await _export(await sign_in("root"), "shops"))
    # `region_id` points at an unregistered model: no label column follows it.
    assert rows == [["ID", "Name", "Region"], ["1", "'=Main", ""], ["2", "Hidden shop", ""]]


# --------------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    ("username", "model", "status"),
    [
        ("viewonly", "items", 403),  # no export permission
        ("exportonly", "items", 403),  # export without view
        ("root", "plain", 403),  # export is off for the model
        ("root", "nothing", 404),
    ],
)
async def test_permission_matrix(sign_in: SignIn, username: str, model: str, status: int) -> None:
    response = await _export(await sign_in(username), model)
    assert response.status_code == status, response.text


async def test_the_view_hook_without_a_record_is_required(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(cls: type[ItemAdmin], request: Request, obj: object | None = None) -> bool:
        del cls, request
        return obj is not None

    monkeypatch.setattr(ItemAdmin, "has_view_permission", classmethod(refuse))
    assert (await _export(await sign_in("root"))).status_code == 403


async def test_export_needs_a_session(app: FastAPI, admin: Admin) -> None:
    del admin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        assert (await _export(http)).status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"page": "1"},
        {"page_size": "10"},
        {"related_to": "shops.items", "parent": "1"},
        {"format": "pdf"},
        {"format": ""},
        {"filter[name]": "apple"},
        {"ordering": "secret"},
    ],
)
async def test_invalid_parameters_are_400(sign_in: SignIn, params: dict[str, str]) -> None:
    response = await _export(await sign_in("root"), **params)
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "invalid_query"


async def test_format_is_required(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await root.get(f"{API}/models/items/export")
    assert response.status_code == 400


async def test_xlsx_without_the_extra_is_422(sign_in: SignIn, no_excel: None) -> None:
    response = await _export(await sign_in("root"), format="xlsx")
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert "faststudio[excel]" in error["message"]
    # Like every validation_error, `details` lists the invalid input.
    assert error["details"] == [
        {"loc": ["query", "format"], "msg": error["message"], "type": "extra_required"}
    ]


@pytest.mark.parametrize("options", [{"max_export_rows": 3}])
async def test_over_the_cap_is_refused_and_frees_the_slot(
    sign_in: SignIn, sink: MemorySink
) -> None:
    root = await sign_in("root")
    response = await _export(root)
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "export_too_large"
    assert "3" in body["message"]
    assert [e for e in sink.events if e.action == "export"] == []  # refused before it
    # The refusal released the slot: the next export is not a 429.
    rows = _table(await _export(root, **{"filter[flag]": "true"}))
    assert len(rows) == 4


async def test_one_export_at_a_time_per_admin(sign_in: SignIn, admin: Admin) -> None:
    root = await sign_in("root")
    scoped = await sign_in("scoped")
    slots = admin._sub_app.state.faststudio.export_slots
    me = (await root.get(f"{API}/auth/me")).json()["user"]["id"]
    assert slots.acquire(me)
    try:
        refused = await _export(root)
        assert refused.status_code == 429
        assert refused.json()["error"]["code"] == "rate_limited"
        assert "retry-after" not in refused.headers  # unlike the export rate limit
        assert (await _export(scoped)).status_code == 200  # another admin is not blocked
    finally:
        slots.release(me)
    assert (await _export(root)).status_code == 200


Message = MutableMapping[str, Any]


async def _bulk(db: AsyncEngine, count: int) -> None:
    async with AsyncSession(db) as session:
        await session.execute(
            insert(Item),
            [
                {"id": 100 + i, "name": f"bulk{i:04d}", "shop_id": 1, "owner": "alice"}
                for i in range(count)
            ],
        )
        await session.commit()


def _raw_scope(http: httpx.AsyncClient, query: bytes = b"format=csv") -> dict[str, Any]:
    cookies = "; ".join(f"{k}={v}" for k, v in http.cookies.items())
    return {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "https",
        "server": ("testserver", 443),
        "client": ("127.0.0.1", 1234),
        "root_path": "",
        "path": f"{API}/models/items/export",
        "raw_path": f"{API}/models/items/export".encode(),
        "query_string": query,
        "headers": [(b"host", b"testserver"), (b"cookie", cookies.encode())],
    }


def _receive(*, disconnect: asyncio.Event | None = None) -> Callable[[], Awaitable[Message]]:
    """The request, then a disconnect once `disconnect` is set (or never)."""
    requested = False

    async def receive() -> Message:
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await (disconnect or asyncio.Event()).wait()
        return {"type": "http.disconnect"}

    return receive


async def test_a_failed_send_frees_the_slot(app: FastAPI, sign_in: SignIn) -> None:
    root = await sign_in("root")
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == "http.response.body" and message.get("body"):
            raise OSError("client went away")

    with pytest.raises(OSError, match="client went away"):
        await app(_raw_scope(root), _receive(), send)
    assert sent[0]["status"] == 200
    assert (await _export(root)).status_code == 200  # no 429: the slot was freed


async def test_a_client_disconnect_frees_the_slot_and_closes_the_stream(
    app: FastAPI, sign_in: SignIn, db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _bulk(db, 1200)  # three fetch batches: the client leaves after the first
    root = await sign_in("root")
    gone = asyncio.Event()
    closed: list[int] = []
    labelled: list[int] = []
    real_close = AsyncSession.close
    real_labels = _serialize.relation_labels

    async def close(self: AsyncSession) -> None:
        closed.append(id(self))
        await real_close(self)

    async def relation_labels(session: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        labelled.append(id(session))
        return await real_labels(session, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "close", close)
    monkeypatch.setattr(_export_module, "relation_labels", relation_labels)
    bodies: list[Message] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            bodies.append(message)
            if len(bodies) == 2:
                gone.set()  # the client leaves after the header and the first batch
            await asyncio.sleep(0.01)

    await app(_raw_scope(root), _receive(disconnect=gone), send)
    assert bodies  # the stream started
    assert bodies[-1].get("more_body", False)  # ...and never finished
    # The body generator was closed at once, with its label session.
    assert labelled
    assert set(labelled) <= set(closed)
    monkeypatch.undo()
    assert (await _export(root)).status_code == 200  # no 429: the slot was freed


def _track_workbooks(monkeypatch: pytest.MonkeyPatch) -> list[IO[bytes]]:
    files: list[IO[bytes]] = []
    real = _export_module.xlsx_file

    async def tracked(*args: Any, **kwargs: Any) -> IO[bytes]:
        file = await real(*args, **kwargs)
        files.append(file)
        return file

    monkeypatch.setattr(export_route, "xlsx_file", tracked)
    return files


async def test_an_xlsx_send_failure_closes_the_file_and_frees_the_slot(
    app: FastAPI, sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await sign_in("root")
    files = _track_workbooks(monkeypatch)

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and message.get("body"):
            raise OSError("client went away")

    with pytest.raises(OSError, match="client went away"):
        await app(_raw_scope(root, b"format=xlsx"), _receive(), send)
    [file] = files
    assert file.closed
    assert (await _export(root, format="xlsx")).status_code == 200  # the slot was freed


async def test_an_xlsx_disconnect_closes_the_file_and_frees_the_slot(
    app: FastAPI, sign_in: SignIn, db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _bulk(db, 1200)
    root = await sign_in("root")
    files = _track_workbooks(monkeypatch)
    monkeypatch.setattr(_export_module, "CHUNK_SIZE", 1024)  # many chunks
    gone = asyncio.Event()
    bodies: list[Message] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            bodies.append(message)
            gone.set()  # the client leaves after the first chunk
            await asyncio.sleep(0.01)

    await app(_raw_scope(root, b"format=xlsx"), _receive(disconnect=gone), send)
    assert bodies
    assert bodies[-1].get("more_body", False)  # never finished
    [file] = files
    assert file.closed
    monkeypatch.undo()
    assert (await _export(root, format="xlsx")).status_code == 200  # the slot was freed


async def test_the_request_session_outlives_the_stream(
    app: FastAPI, sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows' session closes only after the last body chunk (ADR-0022 §6)."""
    root = await sign_in("root")
    events: list[tuple[str, int]] = []
    # Keep every session alive so no two of them share an id() during the test.
    seen: list[AsyncSession] = []
    real_stream, real_close = AsyncSession.stream_scalars, AsyncSession.close

    async def stream_scalars(self: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        seen.append(self)
        events.append(("stream", id(self)))
        return await real_stream(self, *args, **kwargs)

    async def close(self: AsyncSession) -> None:
        seen.append(self)
        events.append(("close", id(self)))
        await real_close(self)

    monkeypatch.setattr(AsyncSession, "stream_scalars", stream_scalars)
    monkeypatch.setattr(AsyncSession, "close", close)

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body" and not message.get("more_body", False):
            events.append(("end", 0))

    await app(_raw_scope(root), _receive(), send)
    [rows_session] = [key for name, key in events if name == "stream"]
    closes = [i for i, event in enumerate(events) if event == ("close", rows_session)]
    assert closes, events
    assert closes[0] > events.index(("end", 0)), events


async def test_a_failing_label_scope_hook_is_refused_before_the_response(
    app: FastAPI, sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await sign_in("root")

    async def broken(cls: type[ShopAdmin], request: Request) -> None:
        del cls, request
        raise RuntimeError("visible_rows failed")

    monkeypatch.setattr(ShopAdmin, "visible_rows", classmethod(broken))
    starts: list[Message] = []

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            starts.append(message)

    with pytest.raises(RuntimeError, match="visible_rows failed"):
        await app(_raw_scope(root), _receive(), send)
    assert [m["status"] for m in starts] in ([], [500])  # never a 200 with a broken body
    monkeypatch.undo()
    assert (await _export(root)).status_code == 200  # the slot was freed


# --------------------------------------------------------------------------- audit


async def test_each_export_is_audited_without_values(sign_in: SignIn, sink: MemorySink) -> None:
    root = await sign_in("root")
    _table(await _export(root, q="banana", **{"filter[flag]": "false"}))
    [event] = [e for e in sink.events if e.action == "export"]
    assert event.model == "items"
    assert event.key is None
    assert event.actor_label == "root"
    assert event.changes == {"format": "csv", "rows": 1, "filters": ["flag"], "search": True}
    assert "banana" not in repr(event)


async def test_a_failing_sink_does_not_stop_the_export(
    sign_in: SignIn, sink: MemorySink, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(session: AsyncSession, event: AuditEvent) -> None:
        raise RuntimeError(event.action)

    monkeypatch.setattr(sink, "record", broken)
    assert len(_table(await _export(await sign_in("root")))) == 6


# --------------------------------------------------------------------------- the stack


async def test_cross_site_requests_are_refused(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await root.get(
        f"{API}/models/items/export",
        params={"format": "csv"},
        headers={"sec-fetch-site": "cross-site"},
    )
    assert response.status_code == 403


async def test_security_headers_apply_to_the_stream(sign_in: SignIn) -> None:
    response = await _export(await sign_in("root"))
    assert response.status_code == 200
    assert "default-src" in response.headers["content-security-policy"]
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("options", [{"session_idle_timeout": timedelta(hours=1)}])
async def test_the_stream_carries_a_due_session_refresh(sign_in: SignIn, admin: Admin) -> None:
    clock = Clock()
    _with_clock(admin, clock)
    root = await sign_in("root")
    clock.now += 5 * 60
    response = await _export(root)
    assert response.status_code == 200
    assert len(_session_headers(response)) == 1


async def test_large_exports_stream_in_batches(sign_in: SignIn, db: AsyncEngine) -> None:
    """More rows than one fetch batch, with labels, on the request's own session."""
    await _bulk(db, 1200)
    rows = _table(await _export(await sign_in("scoped"), q="bulk"))
    assert len(rows) == 1201
    assert rows[1][1] == "bulk0000"
    assert rows[-1][1] == "bulk1199"
    assert {row[7] for row in rows[1:]} == {"'=Main"}


async def test_a_failure_mid_stream_breaks_the_download_and_frees_the_slot(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    root = await sign_in("root")

    async def broken(*args: object, **kwargs: object) -> list[dict[str, str]]:
        raise RuntimeError("label lookup failed")

    with monkeypatch.context() as patched:
        patched.setattr("faststudio.api._export.relation_labels", broken)
        with pytest.raises(RuntimeError, match="label lookup failed"):
            await _export(root)  # headers were sent: no JSON error, a broken download
    assert "Export of items failed after 0 rows: RuntimeError" in caplog.text
    assert (await _export(root)).status_code == 200  # the slot was freed


# --------------------------------------------------------------------------- Excel


def _sheet(response: httpx.Response) -> list[list[Any]]:
    assert response.status_code == 200, response.text
    from openpyxl import load_workbook  # noqa: PLC0415

    workbook = load_workbook(io.BytesIO(response.content), read_only=True)
    [sheet] = workbook.worksheets
    return [[c if c is not None else "" for c in row] for row in sheet.iter_rows(values_only=True)]


async def test_exports_the_list_as_xlsx(sign_in: SignIn, sink: MemorySink) -> None:
    response = await _export(await sign_in("root"), format="xlsx")
    assert response.headers["content-type"] == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    disposition = response.headers["content-disposition"]
    assert disposition.startswith('attachment; filename="items-')
    assert disposition.endswith('.xlsx"')
    assert response.headers["cache-control"] == "no-store"
    rows = _sheet(response)
    # Every cell is a string cell: no formula, and no `'` added (ADR-0022 §9).
    assert rows[0] == ["ID", "Name", "=Note", "Amount", "Price", "Flag", "@Shop", "@Shop (label)"]
    assert rows[1] == ["1", "apple", "=HYPERLINK(1)", "-5", "-1.50", "true", "1", "=Main"]
    assert rows[3][2] == "-x"
    assert rows[4][1:3] == ["@date", "\tTab"]
    assert len(rows) == 6
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        sheet_xml = archive.read("xl/worksheets/sheet1.xml").decode()
    assert "<f>" not in sheet_xml
    assert "s3cret" not in sheet_xml
    [event] = [e for e in sink.events if e.action == "export"]
    assert event.changes == {"format": "xlsx", "rows": 5, "filters": [], "search": False}


async def test_xlsx_follows_the_scope_filters_and_labels(sign_in: SignIn) -> None:
    rows = _sheet(await _export(await sign_in("scoped"), format="xlsx", ordering="-flag"))
    assert [row[0] for row in rows[1:]] == ["1", "3", "2", "4"]  # row 5 is hidden
    assert rows[3][6:] == ["2", "2"]  # a hidden shop is labelled with its key


async def test_xlsx_of_many_rows_spans_batches(sign_in: SignIn, db: AsyncEngine) -> None:
    await _bulk(db, 1200)
    rows = _sheet(await _export(await sign_in("scoped"), format="xlsx", q="bulk"))
    assert len(rows) == 1201
    assert rows[-1][1] == "bulk1199"


@pytest.mark.parametrize("options", [{"max_export_rows": 3}])
async def test_xlsx_respects_the_cap(sign_in: SignIn) -> None:
    root = await sign_in("root")
    response = await _export(root, format="xlsx")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "export_too_large"
    assert len(_sheet(await _export(root, format="xlsx", **{"filter[flag]": "true"}))) == 4


async def test_a_failure_while_building_xlsx_is_an_error_and_frees_the_slot(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await sign_in("root")

    async def broken(*args: object, **kwargs: object) -> list[dict[str, str]]:
        raise RuntimeError("label lookup failed")

    with monkeypatch.context() as patched:
        patched.setattr(_serialize, "relation_labels", broken)
        patched.setattr(_export_module, "relation_labels", broken)
        with pytest.raises(RuntimeError, match="label lookup failed"):
            await _export(root, format="xlsx")  # before the response: no partial file
    assert (await _export(root, format="xlsx")).status_code == 200  # the slot was freed


async def test_the_built_workbook_is_closed_after_sending(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    files = _track_workbooks(monkeypatch)
    _sheet(await _export(await sign_in("root"), format="xlsx"))
    [file] = files
    assert file.closed


def _left_over(paths: list[str], before: list[str]) -> list[str]:
    """Temporary files openpyxl created since `before` that still exist."""
    return [p for p in paths if p not in before and Path(p).exists()]


async def test_a_failing_workbook_save_closes_the_file_and_frees_the_slot(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openpyxl import Workbook  # noqa: PLC0415
    from openpyxl.worksheet._writer import ALL_TEMP_FILES  # noqa: PLC0415

    root = await sign_in("root")
    files: list[Any] = []

    def spool(*args: Any, **kwargs: Any) -> Any:
        files.append(tempfile.SpooledTemporaryFile(*args, **kwargs))  # noqa: SIM115
        return files[-1]

    def broken(self: Workbook, filename: object) -> None:
        raise OSError("disk full")

    pending = list(ALL_TEMP_FILES)
    with monkeypatch.context() as patched:
        patched.setattr("faststudio.api._export.SpooledTemporaryFile", spool)
        patched.setattr(Workbook, "save", broken)
        with pytest.raises(OSError, match="disk full"):
            await _export(root, format="xlsx")
    [file] = files
    assert file.closed
    # openpyxl's own temporary file of the sheet is gone too.
    assert _left_over(ALL_TEMP_FILES, pending) == []
    assert (await _export(root, format="xlsx")).status_code == 200


async def test_a_failure_while_reading_rows_removes_the_sheets_temporary_file(
    sign_in: SignIn, db: AsyncEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    from openpyxl.worksheet._writer import ALL_TEMP_FILES  # noqa: PLC0415

    await _bulk(db, 600)  # the failure comes after rows were written
    root = await sign_in("root")
    real = _serialize.relation_labels
    calls = 0

    async def flaky(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("label lookup failed")
        return await real(*args, **kwargs)

    pending = list(ALL_TEMP_FILES)
    with monkeypatch.context() as patched:
        patched.setattr(_export_module, "relation_labels", flaky)
        with pytest.raises(RuntimeError, match="label lookup failed"):
            await _export(root, format="xlsx")
    assert _left_over(ALL_TEMP_FILES, pending) == []
    assert (await _export(root, format="xlsx")).status_code == 200  # the slot was freed


async def test_a_response_that_cannot_be_built_closes_the_workbook(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = await sign_in("root")
    files = _track_workbooks(monkeypatch)

    def broken(*args: object, **kwargs: object) -> None:
        raise RuntimeError("no response")

    with monkeypatch.context() as patched:
        patched.setattr(export_route, "ExportResponse", broken)
        with pytest.raises(RuntimeError, match="no response"):
            await _export(root, format="xlsx")
    [file] = files
    assert file.closed
    assert (await _export(root, format="xlsx")).status_code == 200  # the slot was freed


# --------------------------------------------------------------------------- memory (M60)

#: ADR-0027 (M60): the peak memory traced while exporting `EXPORT_ROWS` rows.
EXPORT_ROWS = 100_000
EXPORT_PEAK_BYTES = 8 * 1024 * 1024


@pytest.mark.load
@pytest.mark.parametrize("options", [{"max_export_rows": EXPORT_ROWS}])
async def test_a_large_export_streams_in_bounded_memory(
    app: FastAPI, sign_in: SignIn, db: AsyncEngine
) -> None:
    """Rows stream through a lazily fetched cursor, `BATCH_SIZE` at a time, on every driver."""
    async with AsyncSession(db) as session:
        for start in range(0, EXPORT_ROWS - len(ITEMS), 10_000):
            stop = min(start + 10_000, EXPORT_ROWS - len(ITEMS))
            await session.execute(
                insert(Item),
                [
                    {"id": 100 + i, "name": f"bulk{i:06d}", "shop_id": 1, "owner": "alice"}
                    for i in range(start, stop)
                ],
            )
        await session.commit()
    root = await sign_in("root")
    lines = [0]

    async def send(message: Message) -> None:
        if message["type"] == "http.response.body":
            lines[0] += message.get("body", b"").count(b"\n")

    tracemalloc.start()
    try:
        await app(_raw_scope(root), _receive(), send)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert lines[0] == EXPORT_ROWS + 1  # the header and every row
    print(f"\n[{db.dialect.name}+{db.dialect.driver}] export peak: {peak / 2**20:.1f} MiB")
    assert peak < EXPORT_PEAK_BYTES
