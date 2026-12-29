"""Routes that load records by a `Numeric(10, 2)` primary key (#173).

A key the column cannot hold exactly is a 404 before any SQL, like a missing
one: bound with the column's own type it would be rounded onto another row
(PostgreSQL) or fail in the driver (a 500). Runs on SQLite, and on PostgreSQL /
MySQL when their throwaway URLs are set (tests/_databases.py); with
`-p tests._sync_engines` on the sync drivers too.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Mapping, Sequence
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import ForeignKey, Numeric, String, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from faststudio import (
    Admin,
    BackendCapabilities,
    FlagAccountGuard,
    ModelAdmin,
    ModelUserBackend,
    hash_password,
)
from faststudio._files import new_key
from faststudio.auth.validators import PasswordValidator
from faststudio.storage import LocalStorage, Upload
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.filter_models import FilterBase, Lot
from tests.factories.models import AdminUser, Base

ORIGIN = "https://testserver"
API = "/admin/api/v1/models/lots"
MODELS = "/admin/api/v1/models"

#: Keys `Numeric(10, 2)` cannot hold, or that are no number at all.
BAD_KEYS = ["12.501", "123456789", "1E+999999", "0E+999999", "NaN"]
#: The stored file of the `12.50` chest.
FILE_KEY = new_key("vault.txt")


class LotAdmin(ModelAdmin, model=Lot):
    identity = "lots"
    list_display = ("ref", "title")
    actions = ("delete_selected",)


class DkBase(DeclarativeBase):
    pass


class Vault(DkBase):
    """A decimal-keyed account model with a related panel."""

    __tablename__ = "dk_vaults"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)
    title: Mapped[str] = mapped_column(String(50))
    coins: Mapped[list[Coin]] = relationship()


class Chest(DkBase):
    """A decimal-keyed model with a stored file (accounts take no uploads)."""

    __tablename__ = "dk_chests"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)


class Coin(DkBase):
    __tablename__ = "dk_coins"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    vault_ref: Mapped[Decimal] = mapped_column(ForeignKey("dk_vaults.ref"))
    name: Mapped[str] = mapped_column(String(50))


class VaultAdmin(ModelAdmin, model=Vault):
    identity = "vaults"
    related = ("coins",)


class ChestAdmin(ModelAdmin, model=Chest):
    identity = "chests"
    uploads = {"photo": Upload()}  # noqa: RUF012


class CoinAdmin(ModelAdmin, model=Coin):
    identity = "coins"


class _VaultAccounts:
    """Records the passwords set; enough for the password route (ADR-0011)."""

    def __init__(self) -> None:
        self.passwords: dict[str, str] = {}

    @property
    def password_validators(self) -> Sequence[PasswordValidator]:
        return ()

    async def user_inputs(self, session: AsyncSession, account_id: str) -> Sequence[str]:
        return ()

    async def check_password(self, session: AsyncSession, account_id: str, password: str) -> bool:
        return False

    async def set_password(self, session: AsyncSession, account_id: str, password: str) -> None:
        self.passwords[account_id] = password

    async def find_account(self, session: AsyncSession, username: str) -> str | None:
        return None

    def required_fields(self) -> Sequence[str]:
        return ()

    async def create_admin(
        self, session: AsyncSession, *, username: str, password: str, fields: Mapping[str, str]
    ) -> str:
        raise NotImplementedError


class _VaultBackend(ModelUserBackend):
    """Signs in `AdminUser`s, and guards and manages `Vault` accounts."""

    def __init__(self, accounts: _VaultAccounts) -> None:
        super().__init__(AdminUser, password_endpoints=True)
        self._vaults = accounts

    @property
    def faststudio_capabilities(self) -> BackendCapabilities:
        return dataclasses.replace(
            super().faststudio_capabilities,
            account_guard=FlagAccountGuard(Vault, "ref", ()),
            accounts=self._vaults,
        )


@pytest.fixture(params=["sqlite", postgres_param("postgres"), mysql_param("mysql")])
async def db(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    if request.param == "postgres":
        engine = create_async_engine(throwaway(POSTGRES_URL))
    elif request.param == "mysql":
        engine = create_async_engine(throwaway(MYSQL_URL))
    else:
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/keys.db")
    tables = [Base.metadata.tables["admin_users"]]
    async with engine.begin() as conn:
        await conn.run_sync(DkBase.metadata.drop_all)
        await conn.run_sync(FilterBase.metadata.drop_all)
        await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await conn.run_sync(FilterBase.metadata.create_all)
        await conn.run_sync(DkBase.metadata.create_all)
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with AsyncSession(engine) as session:
        session.add(
            AdminUser(username="admin", password_hash=hash_password("pw-admin"), is_admin=True)
        )
        session.add_all(
            [Lot(ref=Decimal("12.50"), title="Twelve"), Lot(ref=Decimal("0.00"), title="Zero")]
        )
        # Zero rows too: on SQLite `0E+999999` reached them before #173.
        for ref in (Decimal("12.50"), Decimal("0.00")):
            session.add(Vault(ref=ref, title=str(ref)))
            session.add(Chest(ref=ref, photo=FILE_KEY))
        await session.flush()
        session.add(Coin(id=1, vault_ref=Decimal("12.50"), name="penny"))
        session.add(Coin(id=2, vault_ref=Decimal("0.00"), name="nil"))
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(DkBase.metadata.drop_all)
            await conn.run_sync(FilterBase.metadata.drop_all)
            await conn.run_sync(Base.metadata.drop_all, tables=tables)
        await engine.dispose()


@pytest.fixture
def accounts() -> _VaultAccounts:
    return _VaultAccounts()


@pytest.fixture
async def storage(tmp_path: Path) -> LocalStorage:
    root = tmp_path / "files"
    root.mkdir()
    storage = LocalStorage(root)

    async def body() -> AsyncIterator[bytes]:
        yield b"hello"

    await storage.save(FILE_KEY, body())
    return storage


@pytest.fixture
async def api(  # noqa: PLR0917 - fixtures
    app: FastAPI,
    db: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    accounts: _VaultAccounts,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    admin = Admin(
        app,
        engine=db,
        auth_backend=_VaultBackend(accounts),
        secret_key=secret_key,
        storage=storage,
    )
    for admin_class in (LotAdmin, VaultAdmin, ChestAdmin, CoinAdmin):
        admin.register(admin_class)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        await client.get("/admin/api/v1/auth/me")
        response = await client.post(
            "/admin/api/v1/auth/login",
            json={"username": "admin", "password": "pw-admin"},
            headers=_headers(client),
        )
        assert response.status_code == 200
        yield client


def _headers(client: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": client.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _titles(db: AsyncEngine) -> dict[Decimal, str]:
    async with AsyncSession(db) as session:
        return {lot.ref: lot.title for lot in (await session.scalars(select(Lot))).all()}


def _not_found(response: httpx.Response) -> None:
    assert response.status_code == 404, response.text
    assert response.json()["error"]["code"] == "not_found"


@pytest.mark.parametrize("key", ["12.50", "12.5", "1.25E+1"])
async def test_canonical_and_equal_keys_reach_the_row(api: httpx.AsyncClient, key: str) -> None:
    response = await api.get(f"{API}/items/{key}")
    assert response.status_code == 200, response.text
    assert response.json()["pk"] == "12.50"


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_get_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, key: str
) -> None:
    _not_found(await api.get(f"{API}/items/{key}"))
    _not_found(await api.get(f"{API}/items/{key}/links"))


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_patch_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    response = await api.patch(f"{API}/items/{key}", json={"title": "x"}, headers=_headers(api))
    _not_found(response)
    assert await _titles(db) == {Decimal("12.50"): "Twelve", Decimal("0.00"): "Zero"}


@pytest.mark.parametrize("key", BAD_KEYS)
async def test_delete_with_a_key_the_column_cannot_hold_is_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    _not_found(await api.delete(f"{API}/items/{key}", headers=_headers(api)))
    assert len(await _titles(db)) == 2


@pytest.mark.parametrize("key", ["12.501", "123456789", "1E+999999", "0E+999999"])
async def test_actions_with_a_key_the_column_cannot_hold_are_404(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    response = await api.post(
        f"{API}/actions/delete_selected", json={"pks": [key]}, headers=_headers(api)
    )
    _not_found(response)
    assert len(await _titles(db)) == 2


async def test_patch_and_delete_with_an_equal_key_reach_the_row(
    api: httpx.AsyncClient, db: AsyncEngine
) -> None:
    response = await api.patch(f"{API}/items/12.5", json={"title": "New"}, headers=_headers(api))
    assert response.status_code == 200, response.text
    assert (await _titles(db))[Decimal("12.50")] == "New"
    response = await api.delete(f"{API}/items/0", headers=_headers(api))
    assert response.status_code == 204, response.text
    assert list(await _titles(db)) == [Decimal("12.50")]


@pytest.mark.parametrize("key", ["12.5", "1.25E+1"])
async def test_actions_with_an_equal_key_reach_the_row(
    api: httpx.AsyncClient, db: AsyncEngine, key: str
) -> None:
    response = await api.post(
        f"{API}/actions/delete_selected", json={"pks": [key]}, headers=_headers(api)
    )
    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1
    assert list(await _titles(db)) == [Decimal("0.00")]


async def _password(api: httpx.AsyncClient, key: str) -> httpx.Response:
    return await api.post(
        f"{MODELS}/vaults/items/{key}/password",
        json={"new_password": "a-long-new-pass-phrase-73"},
        headers=_headers(api),
    )


async def _file(api: httpx.AsyncClient, key: str) -> httpx.Response:
    return await api.get(f"{MODELS}/chests/items/{key}/files/photo")


async def _panel(api: httpx.AsyncClient, key: str) -> httpx.Response:
    params = {"related_to": "vaults.coins", "parent": key}
    return await api.get(f"{MODELS}/coins/items", params=params)


async def test_other_routes_reach_the_row_by_an_equal_key(
    api: httpx.AsyncClient, accounts: _VaultAccounts
) -> None:
    response = await _password(api, "12.5")
    assert response.status_code == 204, response.text
    assert list(accounts.passwords) == ["12.50"]
    response = await _file(api, "12.5")
    assert response.status_code == 200, response.text
    assert response.content == b"hello"
    response = await _panel(api, "12.5")
    assert response.status_code == 200, response.text
    assert [row["data"]["name"] for row in response.json()["items"]] == ["penny"]


@pytest.mark.parametrize("route", ["password", "file", "panel"])
@pytest.mark.parametrize("key", BAD_KEYS)
async def test_other_routes_with_a_key_the_column_cannot_hold_are_404(
    api: httpx.AsyncClient, accounts: _VaultAccounts, route: str, key: str
) -> None:
    send = {"password": _password, "file": _file, "panel": _panel}[route]
    _not_found(await send(api, key))
    assert accounts.passwords == {}
