"""The upload quota on the upload route (ADR-0031 §4, #138; threat model T15).

`LocalStorage(quota_bytes=)` refuses an upload that would pass the quota
with `507 storage_full`, mapped before the `StorageUnavailable` `503`; a host
storage may raise `StorageFull` for its own quota; a busy quota lock is a
`503`; replacing a file through the admin lowers the usage again.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import String
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import faststudio.storage as storage_module
from faststudio import Admin, ModelAdmin, ModelUserBackend
from faststudio._i18n import CATALOGS
from faststudio.storage import _CHUNK_SIZE, LocalStorage, Storage, StorageFull, Upload
from tests.factories.models import AdminUser, Base
from tests.integration.security._accounts import HASH, ORIGIN, PASSWORD

API = "/admin/api/v1"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
LEDGER = ".faststudio-usage"
LOCK = ".faststudio-quota.lock"


class QuotaBase(DeclarativeBase):
    pass


class Crate(QuotaBase):
    __tablename__ = "uq_crates"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    blob: Mapped[str | None] = mapped_column(String(200), nullable=True)


class CrateAdmin(ModelAdmin, model=Crate):
    identity = "crates"
    list_display = ("id", "photo")
    uploads = {  # noqa: RUF012
        "photo": Upload(kind="image", max_bytes=1024),
        "blob": Upload(max_bytes=2**20),
    }


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/quota.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
        await conn.run_sync(QuotaBase.metadata.create_all)
    async with async_sessionmaker(engine)() as session:
        session.add(AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True))
        session.add_all(Crate(id=i) for i in (1, 2))
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    folder = tmp_path / "files"
    folder.mkdir()
    return folder


Connect = Callable[[Storage], Awaitable[httpx.AsyncClient]]


@pytest.fixture
async def connect(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[Connect]:
    """Mount the admin on `storage`, then sign in as alice."""
    async with AsyncExitStack() as stack:

        async def _connect(storage: Storage) -> httpx.AsyncClient:
            admin = Admin(
                app,
                engine=db,
                auth_backend=ModelUserBackend(AdminUser),
                secret_key=secret_key,
                storage=storage,
                locales=("en", "ru", "uz"),
            )
            admin.register(CrateAdmin)
            client = await stack.enter_async_context(
                httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
            )
            await client.get(f"{API}/auth/me")
            response = await client.post(
                f"{API}/auth/login",
                json={"username": "alice", "password": PASSWORD},
                headers=_csrf(client),
            )
            assert response.status_code == 200, response.text
            return client

        yield _connect


def _csrf(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _upload(
    client: httpx.AsyncClient,
    body: bytes,
    field: str = "photo",
    name: str = "a.png",
    *,
    locale: str | None = None,
) -> httpx.Response:
    headers = {**_csrf(client), "x-faststudio-filename": name}
    if locale is not None:
        headers["accept-language"] = locale
    return await client.post(
        f"{API}/models/crates/fields/{field}/upload", content=body, headers=headers
    )


def _ledger(root: Path) -> int:
    return int((root / LEDGER).read_text(encoding="ascii"))


def _temps(root: Path) -> list[Path]:
    return list(root.glob("*/.tmp-*"))


def _dot_files(root: Path) -> list[str]:
    return [p.name for p in root.iterdir() if p.name.startswith(".")]


def _stored(root: Path) -> list[Path]:
    return [p for p in root.glob("*/*") if p.is_file()]


async def test_an_upload_over_the_quota_is_507_storage_full(connect: Connect, root: Path) -> None:
    http = await connect(LocalStorage(root, quota_bytes=len(PNG) * 2 + 10))
    assert (await _upload(http, PNG)).status_code == 201
    assert (await _upload(http, PNG)).status_code == 201
    response = await _upload(http, PNG)
    assert response.status_code == 507
    assert response.json() == {
        "error": {
            "code": "storage_full",
            "message": CATALOGS["en"]["error.storage_full"],
            "details": None,
        }
    }
    assert _ledger(root) == len(PNG) * 2
    assert len(_stored(root)) == 2  # nothing of the refused upload remains
    assert _temps(root) == []


@pytest.mark.parametrize("locale", ["ru", "uz"])
async def test_storage_full_is_translated(connect: Connect, root: Path, locale: str) -> None:
    http = await connect(LocalStorage(root, quota_bytes=10))
    response = await _upload(http, PNG, locale=locale)
    assert response.status_code == 507
    assert response.json()["error"]["message"] == CATALOGS[locale]["error.storage_full"]


class HostStorage:
    """A host storage (an object store) with its own quota."""

    def __init__(self, error: Exception) -> None:
        self.error = error
        self.deleted: list[str] = []

    async def save(self, key: str, chunks: AsyncIterator[bytes]) -> None:
        del key
        async for _ in chunks:
            raise self.error

    async def open(self, key: str) -> AsyncIterator[bytes]:  # pragma: no cover - not used
        raise FileNotFoundError(key)

    async def delete(self, key: str) -> None:
        self.deleted.append(key)


class BucketFull(StorageFull):
    """A host's own subclass."""


@pytest.mark.parametrize("error", [StorageFull("bucket quota reached"), BucketFull()])
async def test_a_host_storage_may_raise_storage_full(connect: Connect, error: Exception) -> None:
    storage = HostStorage(error)
    http = await connect(storage)
    response = await _upload(http, PNG)
    assert response.status_code == 507
    assert response.json()["error"]["code"] == "storage_full"
    assert "bucket" not in response.text  # the host's text is not sent
    assert len(storage.deleted) == 1  # what a failed save left is deleted


async def test_storage_unavailable_is_still_503(connect: Connect) -> None:
    http = await connect(HostStorage(storage_module.StorageUnavailable("down")))
    response = await _upload(http, PNG)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"


@contextlib.contextmanager
def _held_lock(root: Path) -> Iterator[None]:
    fcntl = storage_module._FCNTL
    assert fcntl is not None
    fd = os.open(root / LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


async def test_a_busy_quota_lock_is_503(
    connect: Connect, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = await connect(LocalStorage(root, quota_bytes=10**6))
    monkeypatch.setattr(storage_module, "_LOCK_TIMEOUT", 0.2)
    with _held_lock(root):
        response = await _upload(http, PNG)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert _stored(root) == []
    assert (await _upload(http, PNG)).status_code == 201


async def test_a_large_body_is_reserved_in_64_kib_pieces(
    connect: Connect, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = LocalStorage(root, quota_bytes=10**7)
    quota = storage._quota
    assert quota is not None
    reserved: list[int] = []
    reserve = quota.reserve

    async def recording(reservation: Any, size: int) -> None:
        reserved.append(size)
        await reserve(reservation, size)

    monkeypatch.setattr(quota, "reserve", recording)
    http = await connect(storage)
    body = os.urandom(5 * _CHUNK_SIZE + 17)
    response = await _upload(http, body, "blob", "data.bin")  # one ASGI message
    assert response.status_code == 201, response.text
    assert max(reserved) <= _CHUNK_SIZE
    assert sum(reserved) == len(body) == _ledger(root)


async def test_replacing_a_file_lowers_the_usage(connect: Connect, root: Path) -> None:
    http = await connect(LocalStorage(root, quota_bytes=len(PNG) * 2))
    first = (await _upload(http, PNG)).json()["token"]
    patched = await http.patch(
        f"{API}/models/crates/items/1", json={"photo": first}, headers=_csrf(http)
    )
    assert patched.status_code == 200
    second = (await _upload(http, PNG)).json()["token"]
    assert _ledger(root) == len(PNG) * 2
    assert (await _upload(http, PNG)).status_code == 507  # full
    patched = await http.patch(
        f"{API}/models/crates/items/1", json={"photo": second}, headers=_csrf(http)
    )
    assert patched.status_code == 200
    assert _ledger(root) == len(PNG)  # the replaced file was deleted through the storage
    assert (await _upload(http, PNG)).status_code == 201


async def test_without_a_quota_uploads_are_as_in_1_0(connect: Connect, root: Path) -> None:
    http = await connect(LocalStorage(root))
    for _ in range(3):
        assert (await _upload(http, PNG)).status_code == 201
    assert _dot_files(root) == []
