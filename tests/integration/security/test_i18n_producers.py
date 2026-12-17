"""Built-in `Text` behind public `str` APIs reaches the client translated (ADR-0025 §4, §8).

Each producer (password validators and limits, the password routes and
`FlagAccountGuard`) is checked end to end in `ru`. Each test replaces the
catalog entries it reads, so it checks the lookup, not the wording.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Awaitable, Callable

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from faststudio import Admin, FlagAccountGuard, InMemoryRateLimiter, ModelUserBackend
from faststudio._i18n import CATALOGS
from faststudio.auth.capabilities import BackendCapabilities
from tests.factories.models import AdminUser, Base
from tests.integration.security._accounts import HASH, PASSWORD, AdminUserAdmin, Client

RUSSIAN = {
    "password.min_length": dict.fromkeys(
        ("one", "few", "many", "other"), "Ne menee {count} simvolov."
    ),
    "password.common": "Slishkom prostoy.",
    "password.numeric": "Ne tolko tsifry.",
    "password.similar": "Pokhozh na imya.",
    "password.nul": "Uberite NUL.",
    "issue.current_incorrect": "Nevernyy tekushchiy parol.",
    "issue.password_reused": "Parol uzhe ispolzovalsya.",
    "error.set_own": "Ispolzuyte POST /auth/password.",
    "guard.delete_self": "Nelzya udalit sebya.",
    "guard.own_status": "Nelzya menyat svoy status.",
    "error.last_admin": "Nuzhen khotya by odin administrator.",
}


class _Backend(ModelUserBackend):
    """Non-admins may sign in; the guard still protects the `is_admin` flag."""

    @property
    def faststudio_capabilities(self) -> BackendCapabilities:
        guard = FlagAccountGuard(AdminUser, "id", ("is_active", "is_admin"), admin_flag="is_admin")
        return dataclasses.replace(super().faststudio_capabilities, account_guard=guard)


@pytest.fixture
async def db(tmp_path: object) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
    async with async_sessionmaker(engine)() as session:
        session.add_all(
            [
                AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True),
                AdminUser(id=2, username="carol", password_hash=HASH, is_admin=False),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
def _admin(app: FastAPI, db: AsyncEngine, secret_key: str, monkeypatch: pytest.MonkeyPatch) -> None:
    for message_id, text in RUSSIAN.items():
        monkeypatch.setitem(CATALOGS["ru"], message_id, text)
    backend = _Backend(AdminUser, is_admin_field=None, password_endpoints=True)
    admin = Admin(
        app,
        engine=db,
        auth_backend=backend,
        secret_key=secret_key,
        locales=("en", "ru"),
        rate_limiter=InMemoryRateLimiter(max_attempts=50, window_seconds=60),
    )
    admin.register(AdminUserAdmin)


async def _russian(sign_in: Callable[[str], Awaitable[Client]], username: str) -> Client:
    client = await sign_in(username)
    client.http.headers["accept-language"] = "ru"
    return client


async def _change(client: Client, current: str, new: str) -> list[str]:
    response = await client.http.post(
        "/admin/api/v1/auth/password",
        json={"current_password": current, "new_password": new},
        headers=client._headers(),
    )
    assert response.status_code == 422, response.text
    assert response.headers["content-language"] == "ru"
    return [issue["msg"] for issue in response.json()["error"]["details"]]


async def test_password_validators_and_routes(
    sign_in: Callable[[str], Awaitable[Client]],
) -> None:
    carol = await _russian(sign_in, "carol")
    assert await _change(carol, "wrong but long enough", "x" * 20) == ["Nevernyy tekushchiy parol."]
    assert await _change(carol, PASSWORD, "short") == ["Ne menee 12 simvolov.", "Slishkom prostoy."]
    assert await _change(carol, PASSWORD, "839201746592013") == ["Ne tolko tsifry."]
    assert await _change(carol, PASSWORD, "carol-is-the-admin") == ["Pokhozh na imya."]
    assert await _change(carol, PASSWORD, "a long one\x00with NUL") == ["Uberite NUL."]
    assert await _change(carol, PASSWORD, PASSWORD) == ["Parol uzhe ispolzovalsya."]
    own = await carol.http.post(
        "/admin/api/v1/models/admin_users/items/2/password",
        json={"new_password": "a new long passphrase"},
        headers=carol._headers(),
    )
    assert own.status_code == 403
    assert own.json()["error"]["message"] == "Ispolzuyte POST /auth/password."


async def test_english_stays_unchanged(sign_in: Callable[[str], Awaitable[Client]]) -> None:
    carol = await sign_in("carol")
    carol.http.headers["accept-language"] = "en"
    response = await carol.http.post(
        "/admin/api/v1/auth/password",
        json={"current_password": PASSWORD, "new_password": "short"},
        headers=carol._headers(),
    )
    assert [issue["msg"] for issue in response.json()["error"]["details"]] == [
        "Use at least 12 characters.",
        "This password is too common.",
    ]


async def test_account_guard_refusals(sign_in: Callable[[str], Awaitable[Client]]) -> None:
    carol = await _russian(sign_in, "carol")
    deleted = await carol.delete("admin_users", 2)
    assert (deleted.status_code, deleted.json()["error"]["message"]) == (
        409,
        "Nelzya udalit sebya.",
    )
    status = await carol.patch("admin_users", 2, {"is_active": False})
    assert (status.status_code, status.json()["error"]["message"]) == (
        409,
        "Nelzya menyat svoy status.",
    )
    last = await carol.delete("admin_users", 1)
    assert last.status_code == 409
    assert last.json()["error"] == {
        "code": "last_admin",
        "message": "Nuzhen khotya by odin administrator.",
        "details": None,
    }
