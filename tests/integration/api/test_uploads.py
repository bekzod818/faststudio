"""Uploads: the upload route, saving tokens, reads, audit and export (ADR-0023, M43).

Runs on SQLite, and on PostgreSQL and MySQL when their URLs are set.
"""

from __future__ import annotations

import asyncio
import csv
import io
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ColumnElement, String, Text, event, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request

from faststudio import Admin, ModelAdmin, hash_password
from faststudio._files import KEY_PATTERN
from faststudio._i18n import CATALOGS
from faststudio.actions import action
from faststudio.api import _uploads
from faststudio.audit import AuditEvent
from faststudio.auth.permissions import current_admin
from faststudio.storage import LocalStorage, StorageUnavailable, Upload
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.auth_models import AuthBase, AuthPermission, AuthUser, PermBackend
from tests.factories.auth_models import user_permissions as perm_links

ORIGIN = "https://testserver"
API = "/admin/api/v1"
PASSWORD = "a long test passphrase"

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SVG = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
PDF = b"%PDF-1.7\n" + b"x" * 40


class UpBase(DeclarativeBase):
    pass


class Product(UpBase):
    __tablename__ = "up_products"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40))
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    manual: Mapped[str | None] = mapped_column(Text, nullable=True)
    scan: Mapped[str | None] = mapped_column(String(200), nullable=True)


@action(label="Forget photos", permission="edit")
async def forget(request: Request, session: AsyncSession, objects: Sequence[Product]) -> None:
    """A custom action: its changes leave files to pruneuploads (ADR-0023 §7)."""
    del request, session
    for product in objects:
        product.photo = None


class ProductAdmin(ModelAdmin, model=Product):
    identity = "products"
    list_display = ("id", "name", "photo")
    readonly_fields = ("scan",)
    can_export = True
    export_fields = ("id", "photo")
    actions = ("delete_selected", forget)
    uploads = {  # noqa: RUF012
        "photo": Upload(kind="image", max_bytes=1024),
        "manual": Upload(accept=("application/pdf",), max_bytes=4096),
        "scan": Upload(),
    }

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else Product.owner != "secret"


USERS: dict[str, tuple[str, ...]] = {
    "root": (),
    "editor": (
        "products.view",
        "products.create",
        "products.edit",
        "products.export",
        "shelves.view",
        "shelves.edit",
        "shelves.delete",
    ),
    "other": ("products.view", "products.create", "products.edit"),
    "viewer": ("products.view",),
    "creator": ("products.create",),
    "deleter": ("products.view", "products.delete"),
    "updater": ("products.view", "products.edit"),
}


class Shelf(UpBase):
    """A composite-key model with an upload field (ADR-0020 x ADR-0023)."""

    __tablename__ = "up_shelves"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    slot: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    owner: Mapped[str] = mapped_column(String(20), default="alice")
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)


class ShelfAdmin(ModelAdmin, model=Shelf):
    identity = "shelves"
    list_display = ("code", "slot", "photo")
    actions = ("delete_selected",)
    uploads = {"photo": Upload(kind="image", max_bytes=1024)}  # noqa: RUF012

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        return None if current_admin(request).username == "root" else Shelf.owner != "secret"


PRODUCTS = ((1, "Widget", "alice"), (2, "Gadget", "alice"), (3, "Hidden", "secret"))
#: Composite keys with a "/" in a part, so the wire key needs its escapes.
SHELVES = (("a/b", 1, "alice"), ("a/b", 2, "secret"))


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/uploads.db")
    async with engine.begin() as conn:
        for base in (UpBase, AuthBase):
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
        session.add_all(Product(id=i, name=n, owner=o) for i, n, o in PRODUCTS)
        session.add_all(Shelf(code=c, slot=n, owner=o) for c, n, o in SHELVES)
        await session.flush()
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
            for base in (UpBase, AuthBase):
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
def storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "files"
    root.mkdir()
    return LocalStorage(root)


@pytest.fixture
def options() -> dict[str, Any]:
    """Extra `Admin(...)` options; tests override it with `parametrize`."""
    return {}


@pytest.fixture
def admin(  # noqa: PLR0917 - pytest fixtures
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    sink: MemorySink,
    storage: LocalStorage,
    options: dict[str, Any],
) -> Admin:
    instance = Admin(
        app,
        engine=db,
        auth_backend=PermBackend(),
        secret_key=secret_key,
        audit_log=sink,
        storage=storage,
        **options,
    )
    instance.register(ProductAdmin)
    instance.register(ShelfAdmin)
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
            response = await http.post(
                f"{API}/auth/login",
                json={"username": username, "password": PASSWORD},
                headers=_headers(http),
            )
            assert response.status_code == 200, response.text
            return http

        yield _sign_in


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _upload(
    http: httpx.AsyncClient,
    field: str,
    body: bytes | AsyncIterator[bytes],
    name: str | None = "photo.png",
    *,
    model: str = "products",
) -> httpx.Response:
    headers = _headers(http)
    if name is not None:
        headers["x-faststudio-filename"] = quote(name)
    return await http.post(
        f"{API}/models/{model}/fields/{field}/upload", content=body, headers=headers
    )


async def _token(http: httpx.AsyncClient, field: str = "photo", body: bytes = PNG) -> str:
    name = "photo.png" if field == "photo" else "manual.pdf"
    response = await _upload(http, field, body, name)
    assert response.status_code == 201, response.text
    token = response.json()["token"]
    assert isinstance(token, str)
    return token


async def _patch(http: httpx.AsyncClient, pk: int, **data: object) -> httpx.Response:
    return await http.patch(f"{API}/models/products/items/{pk}", json=data, headers=_headers(http))


async def _stored(db: AsyncEngine, pk: int, field: str = "photo") -> str | None:
    async with AsyncSession(db) as session:
        value: str | None = await session.scalar(
            select(getattr(Product, field)).where(Product.id == pk)
        )
        return value


def _files(storage: LocalStorage) -> list[str]:
    return sorted(
        p.relative_to(storage._root).as_posix() for p in storage._root.rglob("*") if p.is_file()
    )


def _no_keys(text: str) -> None:
    assert re.search(r"[0-9a-f]{32}/", text) is None, "a storage key leaked"


# ---------------------------------------------------------------------- metadata


async def test_meta_describes_upload_fields(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    meta = (await http.get(f"{API}/meta")).json()
    fields = {f["name"]: f for f in meta["models"][0]["fields"]}
    assert fields["photo"]["type"] == "image"
    assert fields["photo"]["upload"] == {"max_bytes": 1024, "accept": None}
    assert fields["photo"]["max_length"] is None
    assert fields["manual"]["type"] == "file"
    assert fields["manual"]["upload"] == {"max_bytes": 4096, "accept": ["application/pdf"]}
    assert fields["scan"]["readonly"] is True
    assert fields["name"]["upload"] is None


# ------------------------------------------------------------- upload and save


async def test_upload_save_read_audit_and_export(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage, sink: MemorySink
) -> None:
    http = await sign_in("editor")
    response = await _upload(http, "photo", PNG, "My Photo.png")
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["name"] == "My_Photo.png"
    _no_keys(response.text)
    [stored] = _files(storage)
    assert stored.endswith("/My_Photo.png")
    assert (storage._root / stored).read_bytes() == PNG

    saved = await _patch(http, 1, photo=body["token"])
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["photo"] == {"name": "My_Photo.png"}
    _no_keys(saved.text)
    assert await _stored(db, 1) == stored

    listed = await http.get(f"{API}/models/products/items")
    assert {"name": "My_Photo.png"} in [row["data"]["photo"] for row in listed.json()["items"]]
    _no_keys(listed.text)

    [event] = [e for e in sink.events if e.action == "update"]
    assert event.changes == {"photo": [None, {"name": "My_Photo.png"}]}
    _no_keys(repr(event))

    exported = await http.get(f"{API}/models/products/export", params={"format": "csv"})
    rows = list(csv.reader(io.StringIO(exported.content.decode("utf-8")[1:])))
    assert ["1", "My_Photo.png"] in rows


async def test_create_with_uploads(sign_in: SignIn, db: AsyncEngine, sink: MemorySink) -> None:
    http = await sign_in("editor")
    photo, manual = await _token(http), await _token(http, "manual", PDF)
    created = await http.post(
        f"{API}/models/products/items",
        json={"id": 10, "name": "New", "owner": "alice", "photo": photo, "manual": manual},
        headers=_headers(http),
    )
    assert created.status_code == 201, created.text
    assert created.json()["data"]["manual"] == {"name": "manual.pdf"}
    assert KEY_PATTERN.fullmatch(await _stored(db, 10, "manual") or "")
    [event] = [e for e in sink.events if e.action == "create"]
    assert event.changes["photo"] == [None, {"name": "photo.png"}]
    _no_keys(repr(event))


async def test_replacing_a_file_with_the_same_name_is_audited(
    sign_in: SignIn, sink: MemorySink
) -> None:
    http = await sign_in("editor")
    assert (await _patch(http, 1, photo=await _token(http))).status_code == 200
    assert (await _patch(http, 1, photo=await _token(http))).status_code == 200
    updates = [e for e in sink.events if e.action == "update"]
    assert updates[-1].changes == {"photo": [{"name": "photo.png"}, {"name": "photo.png"}]}


async def test_clearing_and_omitting(sign_in: SignIn, db: AsyncEngine) -> None:
    http = await sign_in("editor")
    assert (await _patch(http, 1, photo=await _token(http))).status_code == 200
    kept = await _patch(http, 1, name="Renamed")  # omitted: unchanged
    assert kept.json()["data"]["photo"] == {"name": "photo.png"}
    cleared = await _patch(http, 1, photo=None)
    assert cleared.json()["data"]["photo"] is None
    assert await _stored(db, 1) is None


async def test_the_read_form_is_never_accepted(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    for value in ({"name": "photo.png"}, ["x"], 42, ""):
        response = await _patch(http, 1, photo=value)
        assert response.status_code == 422, value


async def test_read_only_upload_fields_are_not_writable(sign_in: SignIn) -> None:
    http = await sign_in("root")
    assert (await _upload(http, "scan", b"hello", "a.txt")).status_code == 404
    response = await _patch(http, 1, scan=await _token(http))
    assert response.status_code == 422


async def test_hand_written_values_read_as_no_file(sign_in: SignIn, db: AsyncEngine) -> None:
    async with AsyncSession(db) as session:
        await session.execute(update(Product).where(Product.id == 2).values(photo="../../etc"))
        await session.commit()
    http = await sign_in("editor")
    row = (await http.get(f"{API}/models/products/items/2")).json()
    assert row["data"]["photo"] is None


@pytest.mark.parametrize("redact", [False, True])
async def test_clearing_a_hand_written_value_is_audited(
    sign_in: SignIn,
    db: AsyncEngine,
    sink: MemorySink,
    monkeypatch: pytest.MonkeyPatch,
    redact: bool,
) -> None:
    """The value is not a key, so it reads as null, but clearing it is a change."""
    from faststudio.api import _audit  # noqa: PLC0415

    if redact:
        monkeypatch.setattr(_audit, "redacted_fields", lambda *_: frozenset({"photo"}))
    async with AsyncSession(db) as session:
        await session.execute(update(Product).where(Product.id == 2).values(photo="legacy.png"))
        await session.commit()
    http = await sign_in("editor")
    assert (await _patch(http, 2, photo=None)).status_code == 200
    assert await _stored(db, 2) is None
    updates = [e for e in sink.events if e.action == "update"]
    shown = ["[redacted]", "[redacted]"] if redact else [None, None]
    assert [e.changes for e in updates] == [{"photo": shown}]
    assert "legacy" not in repr(updates)


# ------------------------------------------------------------------ the route


async def test_upload_needs_create_or_edit(sign_in: SignIn) -> None:
    http = await sign_in("viewer")
    assert (await _upload(http, "photo", PNG)).status_code == 403
    http = await sign_in("deleter")
    assert (await _upload(http, "photo", PNG)).status_code == 403


@pytest.mark.parametrize("username", ["creator", "updater"])
async def test_create_or_edit_alone_may_upload(sign_in: SignIn, username: str) -> None:
    http = await sign_in(username)
    response = await _upload(http, "photo", PNG)
    assert response.status_code == 201, response.text
    assert response.json()["name"] == "photo.png"


@pytest.mark.parametrize("field", ["name", "missing", "id"])
async def test_only_upload_fields_take_uploads(sign_in: SignIn, field: str) -> None:
    http = await sign_in("editor")
    assert (await _upload(http, field, PNG)).status_code == 404


async def test_upload_needs_csrf(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    response = await http.post(
        f"{API}/models/products/fields/photo/upload",
        content=PNG,
        headers={"origin": ORIGIN, "x-faststudio-filename": "a.png"},
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"


async def test_upload_needs_a_session(app: FastAPI, admin: Admin) -> None:
    del admin
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get(f"{API}/auth/me")  # the CSRF cookie: only the session is missing
        response = await http.post(
            f"{API}/models/products/fields/photo/upload",
            content=PNG,
            headers={**_headers(http), "x-faststudio-filename": "a.png"},
        )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


@pytest.mark.parametrize("name", [None, "", "%FF%FE.png", "x" * 1025, "%D1.png"])
async def test_the_filename_header_is_required(
    sign_in: SignIn, storage: LocalStorage, name: str | None
) -> None:
    http = await sign_in("editor")
    headers = _headers(http)
    if name is not None:
        headers["x-faststudio-filename"] = name  # not percent-encoded here
    response = await http.post(
        f"{API}/models/products/fields/photo/upload", content=PNG, headers=headers
    )
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"][0]["loc"] == ["header", "X-FastStudio-Filename"]
    assert _files(storage) == []


async def test_unicode_names_become_ascii(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    response = await _upload(http, "photo", PNG, "фото.png")
    assert response.json()["name"] == "file.png"


@pytest.mark.parametrize(
    ("field", "body", "name"),
    [
        ("photo", SVG, "a.svg"),
        ("photo", SVG, "a.png"),
        ("photo", PDF, "a.png"),
        ("photo", b"", "a.png"),
        ("manual", b"<html><script>", "a.pdf"),
        ("manual", PNG, "a.png"),
        ("manual", b"hello", "notes.txt"),
    ],
)
async def test_types_are_checked(
    sign_in: SignIn, storage: LocalStorage, field: str, body: bytes, name: str
) -> None:
    http = await sign_in("editor")
    response = await _upload(http, field, body, name)
    assert response.status_code == 422, response.text
    assert response.json()["error"]["details"][0]["type"] == "file_type"
    assert _files(storage) == []


async def test_the_size_cap_on_content_length(sign_in: SignIn, storage: LocalStorage) -> None:
    http = await sign_in("editor")
    response = await _upload(http, "photo", PNG + b"\x00" * 1024)
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert _files(storage) == []


async def test_the_size_cap_while_streaming(sign_in: SignIn, storage: LocalStorage) -> None:
    async def body() -> AsyncIterator[bytes]:  # no Content-Length
        yield PNG
        for _ in range(10):
            yield b"\x00" * 200

    http = await sign_in("editor")
    response = await _upload(http, "photo", body())
    assert response.status_code == 413
    assert _files(storage) == []
    assert list(storage._root.rglob("*")) == []  # no directory or temporary file either


async def test_exactly_max_bytes_is_accepted(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    response = await _upload(http, "photo", PNG + b"\x00" * (1024 - len(PNG)))
    assert response.status_code == 201


async def test_no_connection_is_held_while_bytes_move(sign_in: SignIn, db: AsyncEngine) -> None:
    checked_out: list[int] = [0]

    def _checkout(*_: Any) -> None:
        checked_out[0] += 1

    def _checkin(*_: Any) -> None:
        checked_out[0] -= 1

    http = await sign_in("editor")
    pool = db.sync_engine.pool
    event.listen(pool, "checkout", _checkout)
    event.listen(pool, "checkin", _checkin)
    seen: list[int] = []

    async def body() -> AsyncIterator[bytes]:
        yield PNG[:20]
        seen.append(checked_out[0])
        yield PNG[20:]
        seen.append(checked_out[0])

    try:
        response = await _upload(http, "photo", body())
    finally:
        event.remove(pool, "checkout", _checkout)
        event.remove(pool, "checkin", _checkin)
    assert response.status_code == 201, response.text
    assert seen == [0, 0]


async def test_one_upload_at_a_time_per_admin(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    started, release = asyncio.Event(), asyncio.Event()

    async def slow() -> AsyncIterator[bytes]:
        yield PNG
        started.set()
        await release.wait()
        yield b"\x00"

    first = asyncio.create_task(_upload(http, "photo", slow()))
    await started.wait()
    second = await _upload(http, "photo", PNG)
    assert second.status_code == 429
    assert "retry-after" not in second.headers  # the SPA retries only a 429 without it
    other = await sign_in("other")  # another account is not held up
    assert (await _upload(other, "photo", PNG)).status_code == 201
    release.set()
    assert (await first).status_code == 201
    assert (await _upload(http, "photo", PNG)).status_code == 201  # the slot is free again


@pytest.mark.parametrize(
    ("error", "status"), [(StorageUnavailable(), 503), (OSError("disk full"), 500)]
)
async def test_storage_failures(
    sign_in: SignIn,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int,
) -> None:
    original = storage.save

    async def failing(key: str, chunks: AsyncIterator[bytes]) -> None:
        await original(key, chunks)
        raise error

    monkeypatch.setattr(storage, "save", failing)
    http = await sign_in("editor")
    response = await _upload(http, "photo", PNG)
    assert response.status_code == status
    assert _files(storage) == []  # FastStudio deletes what a failed save left


# ------------------------------------------------------------------- tokens


async def test_tokens_are_bound_to_the_admin_model_and_field(sign_in: SignIn) -> None:
    editor, other = await sign_in("editor"), await sign_in("other")
    photo = await _token(editor)
    manual = await _token(editor, "manual", PDF)
    assert (await _patch(other, 1, photo=photo)).status_code == 422  # another admin
    assert (await _patch(editor, 1, manual=photo)).status_code == 422  # another field
    assert (await _patch(editor, 1, photo=manual)).status_code == 422
    tampered = photo[:-2] + ("AA" if not photo.endswith("AA") else "BB")
    response = await _patch(editor, 1, photo=tampered)
    assert response.status_code == 422
    [issue] = response.json()["error"]["details"]
    assert (issue["loc"], issue["type"]) == (["photo"], "upload_invalid")
    assert (await _patch(editor, 1, photo=photo)).status_code == 200


async def test_tokens_expire(sign_in: SignIn, monkeypatch: pytest.MonkeyPatch) -> None:
    http = await sign_in("editor")
    token = await _token(http)
    monkeypatch.setattr(_uploads, "TOKEN_MAX_AGE", -1)
    assert (await _patch(http, 1, photo=token)).status_code == 422


async def test_one_key_one_row(sign_in: SignIn, db: AsyncEngine) -> None:
    http = await sign_in("editor")
    token = await _token(http)
    assert (await _patch(http, 1, photo=token)).status_code == 200
    again = await _patch(http, 1, photo=token)  # a retried PATCH: unchanged
    assert again.status_code == 200
    assert again.json()["data"]["photo"] == {"name": "photo.png"}
    response = await _patch(http, 2, photo=token)
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["type"] == "upload_in_use"
    assert await _stored(db, 2) is None


async def test_a_key_held_by_a_hidden_row_is_in_use(sign_in: SignIn, db: AsyncEngine) -> None:
    """The check is unscoped: rows the admin cannot see count too."""
    editor = await sign_in("editor")
    token = await _token(editor)
    assert (await _patch(editor, 1, photo=token)).status_code == 200
    key = await _stored(db, 1)
    async with AsyncSession(db) as session:  # move the key to a row the editor cannot see
        await session.execute(update(Product).where(Product.id == 1).values(photo=None))
        await session.execute(update(Product).where(Product.id == 3).values(photo=key))
        await session.commit()
    response = await _patch(editor, 2, photo=token)
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["type"] == "upload_in_use"


async def test_a_first_chunk_over_the_cap(sign_in: SignIn, storage: LocalStorage) -> None:
    async def body() -> AsyncIterator[bytes]:  # one chunk, no Content-Length
        yield PNG + b"\x00" * 2000

    http = await sign_in("editor")
    assert (await _upload(http, "photo", body())).status_code == 413
    assert _files(storage) == []


async def test_a_file_shorter_than_the_sniffed_bytes(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    response = await _upload(http, "manual", b"%PDF-1.7", "tiny.pdf")
    assert response.status_code == 201, response.text


async def test_a_failing_clean_up_keeps_the_original_error(
    sign_in: SignIn,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def failing_save(key: str, chunks: AsyncIterator[bytes]) -> None:
        del key, chunks
        raise StorageUnavailable

    async def failing_delete(key: str) -> None:
        del key
        raise OSError

    monkeypatch.setattr(storage, "save", failing_save)
    monkeypatch.setattr(storage, "delete", failing_delete)
    http = await sign_in("editor")
    assert (await _upload(http, "photo", PNG)).status_code == 503
    assert "Could not delete a failed upload: OSError" in caplog.text


async def test_a_client_that_disconnects_leaves_nothing(storage: LocalStorage) -> None:
    from starlette.requests import ClientDisconnect  # noqa: PLC0415

    from faststudio.api import uploads  # noqa: PLC0415

    class _Request:
        async def stream(self) -> AsyncIterator[bytes]:
            yield PNG
            raise ClientDisconnect

    request = cast("Request", _Request())  # only `stream()` is used
    with pytest.raises(ClientDisconnect):
        await uploads._store(request, storage, Upload(kind="image"), "a.png")
    assert _files(storage) == []


async def test_a_wrapped_size_cap_is_still_413(
    sign_in: SignIn, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = storage.save

    async def wrapping(key: str, chunks: AsyncIterator[bytes]) -> None:
        try:
            await original(key, chunks)
        except Exception as exc:  # like an SDK wrapping the iterator's error
            raise StorageUnavailable from exc

    async def body() -> AsyncIterator[bytes]:
        yield PNG
        yield b"\x00" * 2000

    monkeypatch.setattr(storage, "save", wrapping)
    http = await sign_in("editor")
    assert (await _upload(http, "photo", body())).status_code == 413
    assert _files(storage) == []


async def test_redacted_file_changes_are_recorded_without_names(
    sign_in: SignIn, sink: MemorySink, monkeypatch: pytest.MonkeyPatch
) -> None:
    from faststudio.api import _audit  # noqa: PLC0415

    monkeypatch.setattr(_audit, "redacted_fields", lambda *_: frozenset({"photo"}))
    http = await sign_in("editor")
    assert (await _patch(http, 1, photo=await _token(http))).status_code == 200
    assert (await _patch(http, 1, photo=await _token(http))).status_code == 200  # same name
    updates = [e for e in sink.events if e.action == "update"]
    assert [e.changes for e in updates] == [{"photo": ["[redacted]", "[redacted]"]}] * 2
    _no_keys(repr(updates))


async def test_one_key_one_row_on_create(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    token = await _token(http)
    assert (await _patch(http, 1, photo=token)).status_code == 200
    created = await http.post(
        f"{API}/models/products/items",
        json={"id": 11, "name": "Copy", "owner": "alice", "photo": token},
        headers=_headers(http),
    )
    assert created.status_code == 422
    assert created.json()["error"]["details"][0]["type"] == "upload_in_use"


async def test_create_without_view_returns_the_name_only(sign_in: SignIn) -> None:
    http = await sign_in("creator")
    created = await http.post(
        f"{API}/models/products/items",
        json={"id": 12, "name": "Blind", "owner": "alice", "photo": await _token(http)},
        headers=_headers(http),
    )
    assert created.status_code == 201, created.text
    assert created.json()["data"].get("photo") in (None, {"name": "photo.png"})
    _no_keys(created.text)


async def test_a_cancelled_upload_leaves_nothing(storage: LocalStorage) -> None:
    from faststudio.api import uploads  # noqa: PLC0415

    started = asyncio.Event()

    class _Request:
        async def stream(self) -> AsyncIterator[bytes]:
            yield PNG
            started.set()
            await asyncio.Event().wait()  # the client stalls until the server cancels
            yield b""

    request = cast("Request", _Request())  # only `stream()` is used
    task = asyncio.create_task(uploads._store(request, storage, Upload(kind="image"), "a.png"))
    await started.wait()
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert list(storage._root.rglob("*")) == []


# --------------------------------------------------------------------------- locales (ADR-0025)

_RUSSIAN = {
    "issue.filename_header": "Ukazhite imya fayla.",
    "issue.file_empty": "Fayl pust.",
    "issue.not_an_image": "Eto ne izobrazhenie.",
    "issue.file_content_mismatch": "Soderzhimoe ne sovpadaet s rasshireniem.",
    "issue.file_type_refused": "Etot tip fayla zdes ne prinimaetsya.",
    "issue.upload_invalid": "Zagruzka nedeystvitelna.",
}


@pytest.mark.parametrize("options", [{"locales": ("en", "ru")}])
async def test_upload_texts_are_translated(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    for message_id, text in _RUSSIAN.items():
        monkeypatch.setitem(CATALOGS["ru"], message_id, text)
    monkeypatch.setitem(
        CATALOGS["ru"],
        "error.file_too_large",
        dict.fromkeys(("one", "few", "many", "other"), "Ne bolee {count} bayt."),
    )
    http = await sign_in("editor")
    http.headers["accept-language"] = "ru"
    cases: list[tuple[bytes, str | None, str, str]] = [
        (PNG, None, "photo", "issue.filename_header"),
        (b"", "a.png", "photo", "issue.file_empty"),
        (b"plain text", "a.png", "photo", "issue.not_an_image"),
        (PNG, "a.pdf", "manual", "issue.file_content_mismatch"),
        (PNG, "a.png", "manual", "issue.file_type_refused"),
    ]
    for body, name, field, message_id in cases:
        response = await _upload(http, field, body, name)
        assert response.status_code == 422, (message_id, response.text)
        assert response.headers["content-language"] == "ru"
        error = response.json()["error"]
        assert error["message"] == _RUSSIAN[message_id]
        assert error["details"][0]["msg"] == _RUSSIAN[message_id]
    too_large = await _upload(http, "photo", PNG + b"\x00" * 2048)
    assert too_large.status_code == 413
    assert too_large.json()["error"]["message"] == "Ne bolee 1024 bayt."
    response = await _patch(http, 1, photo="not-a-token")
    assert response.json()["error"]["details"][0]["msg"] == "Zagruzka nedeystvitelna."
    http.headers["accept-language"] = "en"
    response = await _upload(http, "photo", b"plain text", "a.png")
    assert response.json()["error"]["message"] == "The file is not a PNG, JPEG, GIF or WebP image."
    too_large = await _upload(http, "photo", PNG + b"\x00" * 2048)
    assert too_large.json()["error"]["message"] == "The file must be at most 1024 bytes."
