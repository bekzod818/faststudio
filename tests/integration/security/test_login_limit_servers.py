"""Login rate limiting per matched account on real servers (threat model T2).

MySQL's default collation (utf8mb4_0900_ai_ci) signs in look-alikes such as
"🅐lice" as "alice", which `rate_limit_username` does not fold. The per
account key makes every spelling the database matches share one bucket.
PostgreSQL compares exactly, so there the look-alike is simply unknown.
Each test DROPS and recreates the ``admin_users`` table (see tests/_databases.py).
"""

from __future__ import annotations

from collections.abc import AsyncIterator

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from faststudio import Admin, InMemoryRateLimiter, ModelUserBackend
from tests._databases import MYSQL_URL, POSTGRES_URL, mysql_param, postgres_param, throwaway
from tests.factories.models import AdminUser, Base
from tests.integration.security._accounts import HASH, ORIGIN, PASSWORD

TABLES = [Base.metadata.tables["admin_users"]]
LOGIN = "/admin/api/v1/auth/login"
LOOK_ALIKE = "\U0001f150lice"  # SQUARED LATIN CAPITAL LETTER A + "lice"


@pytest.fixture(params=[postgres_param("postgres"), mysql_param("mysql")])
def server(request: pytest.FixtureRequest) -> str:
    value: str = request.param
    return value


@pytest.fixture
async def db(server: str) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(throwaway(POSTGRES_URL if server == "postgres" else MYSQL_URL))
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all, tables=TABLES)
        await conn.run_sync(Base.metadata.create_all, tables=TABLES)
    async with async_sessionmaker(engine)() as session:
        session.add(AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True))
        await session.commit()
    try:
        yield engine
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all, tables=TABLES)
        await engine.dispose()


@pytest.fixture
async def http(app: FastAPI, db: AsyncEngine, secret_key: str) -> AsyncIterator[httpx.AsyncClient]:
    Admin(
        app,
        engine=db,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client:
        yield client


async def _login(http: httpx.AsyncClient, username: str, password: str) -> int:
    await http.get("/admin/api/v1/auth/me")
    token = http.cookies["faststudio_csrftoken"]
    response = await http.post(
        LOGIN,
        json={"username": username, "password": password},
        headers={"x-faststudio-csrf": token, "origin": ORIGIN},
    )
    return response.status_code


async def test_collation_look_alikes_share_the_account_bucket(
    http: httpx.AsyncClient, server: str
) -> None:
    look_alike_signs_in = server == "mysql"
    # Not vacuous: on MySQL the look-alike really is the same account.
    assert await _login(http, LOOK_ALIKE, PASSWORD) == (200 if look_alike_signs_in else 401)
    http.cookies.clear()
    for _ in range(2):
        assert await _login(http, "alice", "wrong") == 401
    # MySQL: the same account, whose bucket is full, so even the right
    # password is refused (as a plain 401, never a 429 that would reveal the
    # account). PostgreSQL: an unknown username.
    assert await _login(http, LOOK_ALIKE, PASSWORD) == 401


async def test_throttled_logins_never_reach_the_database(
    http: httpx.AsyncClient, db: AsyncEngine
) -> None:
    """The in-memory checks come first: a 429 costs no query (security review)."""
    for _ in range(2):
        assert await _login(http, "alice", "wrong") == 401
    statements: list[str] = []

    def record(*args: object) -> None:
        statements.append(str(args[2]))

    event.listen(db.sync_engine, "before_cursor_execute", record)
    try:
        assert await _login(http, "alice", PASSWORD) == 429
    finally:
        event.remove(db.sync_engine, "before_cursor_execute", record)
    assert statements == []
