"""faststudio.contrib.redis on a real Redis or Valkey (ADR-0017 §13, ADR-0018).

Needs ``FASTSTUDIO_TEST_REDIS_URL`` pointing at a throwaway database number
other than 0: it is flushed before and after each test.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from faststudio import (
    Admin,
    ConfigurationError,
    ModelAdmin,
    ModelUserBackend,
    RateLimiterUnavailable,
)
from faststudio.contrib.redis import RedisRateLimiter, RedisSessionStore
from faststudio.sessions import StoreUnavailable
from tests._databases import REDIS_URL, redis_marks
from tests.factories.models import AdminUser, Base, Team
from tests.integration.security._accounts import HASH, ORIGIN, PASSWORD

pytestmark = redis_marks

SECRET = hmac.new(b"x" * 48, b"faststudio.rate-limit", hashlib.sha256).digest()
LOGIN = "/admin/api/v1/auth/login"


async def _close(client: Any) -> None:
    """Close a client on every supported redis-py: `aclose()` arrived in 5.0.1.

    5.0.0, the extra's floor, has only `close()`; later releases deprecate it.
    """
    closer = getattr(client, "aclose", None) or client.close
    await closer()


@pytest.fixture
async def redis() -> AsyncIterator[Any]:
    from redis.asyncio import Redis  # noqa: PLC0415

    client = Redis.from_url(REDIS_URL)
    database = int(client.connection_pool.connection_kwargs.get("db", 0))
    assert database != 0, "FASTSTUDIO_TEST_REDIS_URL must name a throwaway database, not 0"
    await client.flushdb()
    try:
        yield client
    finally:
        await client.flushdb()
        await _close(client)


def _limiter(redis: Any, *, max_attempts: int = 3, **options: Any) -> RedisRateLimiter:
    return RedisRateLimiter(
        redis, max_attempts=max_attempts, window_seconds=900, key_secret=SECRET, **options
    )


async def _down() -> Any:
    from redis.asyncio import Redis  # noqa: PLC0415
    from redis.asyncio.retry import Retry  # noqa: PLC0415
    from redis.backoff import NoBackoff  # noqa: PLC0415

    # Nothing listens on port 1; no retries, so the test fails fast.
    return Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.2, retry=Retry(NoBackoff(), 0))


# --------------------------------------------------------------------------- limiter


async def test_the_window_allows_max_attempts_and_never_records_refusals(redis: Any) -> None:
    limiter = _limiter(redis)
    decisions = [await limiter.hit("1.2.3.4|ann") for _ in range(6)]
    assert [d.allowed for d in decisions] == [True, True, True, False, False, False]
    assert all(1 <= d.retry_after <= 900 for d in decisions[3:])
    (window,) = [k for k in await redis.keys("faststudio:rl:*") if not k.endswith(b":n")]
    assert await redis.zcard(window) == 3  # refused attempts were not added
    assert 0 < await redis.ttl(window) <= 900
    await limiter.reset("1.2.3.4|ann")
    assert (await limiter.hit("1.2.3.4|ann")).allowed
    assert (await limiter.hit("other")).allowed  # keys are independent


async def test_concurrent_attempts_never_exceed_the_limit(redis: Any) -> None:
    limiter = _limiter(redis, max_attempts=5)
    decisions = await asyncio.gather(*(limiter.hit("burst") for _ in range(50)))
    assert sum(d.allowed for d in decisions) == 5
    (window,) = [k for k in await redis.keys("faststudio:rl:*") if not k.endswith(b":n")]
    # Attempts in the same microsecond are distinct members (time + counter).
    assert await redis.zcard(window) == 5


async def test_attempts_at_one_frozen_instant_stay_distinct(redis: Any) -> None:
    """The server clock is frozen: the counter alone keeps members distinct (ADR-0018 §4)."""
    from faststudio.contrib.redis import _limiter  # noqa: PLC0415

    limiter = _limiter_with_script(
        redis, _limiter._WINDOW.replace("redis.call('TIME')", "{'1796299615','408721'}")
    )
    decisions = await asyncio.gather(*(limiter.hit("frozen") for _ in range(50)))
    assert sum(d.allowed for d in decisions) == 5
    (window,) = [k for k in await redis.keys("faststudio:rl:*") if not k.endswith(b":n")]
    assert await redis.zcard(window) == 5
    members = await redis.zrange(window, 0, -1)
    assert all(m.startswith(b"1796299615.408721:") for m in members)


def _limiter_with_script(redis: Any, script: str) -> RedisRateLimiter:
    limiter = _limiter(redis, max_attempts=5)
    limiter._script = redis.register_script(script)  # test-only: freeze the server clock
    return limiter


async def test_keys_are_hmac_hashed_and_bounded(redis: Any) -> None:
    limiter = _limiter(redis)
    await limiter.hit("203.0.113.9|alice" + "x" * 5000)
    keys = [k.decode() for k in await redis.keys("*")]
    assert keys
    assert all("alice" not in k and "203.0.113.9" not in k for k in keys)
    assert all(len(k) < 100 for k in keys)
    other = RedisRateLimiter(redis, max_attempts=3, window_seconds=900, key_secret=b"y" * 32)
    await other.hit("203.0.113.9|alice" + "x" * 5000)
    assert len(await redis.keys("*")) == 4  # another secret, other keys


def test_the_limiter_validates_its_settings(redis: Any) -> None:
    bad: list[dict[str, Any]] = [
        {"key_secret": b"short"},
        {"key_secret": 42},
        {"max_attempts": 0},
        {"window_seconds": True},
        {"prefix": 7},
    ]
    for options in bad:
        settings = {"max_attempts": 3, "window_seconds": 900, "key_secret": SECRET, **options}
        with pytest.raises(ConfigurationError):
            RedisRateLimiter(redis, **settings)
    limiter = RedisRateLimiter(redis, max_attempts=1, window_seconds=1, key_secret="z" * 32)
    assert isinstance(limiter, RedisRateLimiter)


async def test_an_unreachable_redis_is_unavailable_not_unlimited() -> None:
    down = await _down()
    limiter = _limiter(down)
    with pytest.raises(RateLimiterUnavailable):
        await limiter.hit("k")
    with pytest.raises(RateLimiterUnavailable):
        await limiter.reset("k")
    store = RedisSessionStore(down)
    calls = [
        store.get("x"),
        store.create(
            "x",
            session_id="s",
            account_id="1",
            auth_version="v",
            created_at=1,
            expires_at=2,
            idle_timeout=None,
        ),
        store.touch("x", 1),
        store.revoke("x"),
        store.revoke_account("1"),
    ]
    for call in calls:
        with pytest.raises(StoreUnavailable):
            await call
    await _close(down)


# --------------------------------------------------------------------------- two servers


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/shared.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
    async with async_sessionmaker(engine)() as session:
        session.add(AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True))
        await session.commit()
    yield engine
    await engine.dispose()


def _server(engine: AsyncEngine, redis: Any, secret_key: str) -> FastAPI:
    app = FastAPI()
    Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        rate_limiter=_limiter(redis, max_attempts=5),
        client_rate_limiter=_limiter(redis, max_attempts=30, prefix="faststudio:rlc:"),
        session_store=RedisSessionStore(redis),
    )
    return app


async def _login(app: FastAPI, password: str) -> httpx.Response:
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http:
        await http.get("/admin/api/v1/auth/me")
        return await http.post(
            LOGIN,
            json={"username": "alice", "password": password},
            headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )


async def test_two_servers_share_one_login_budget_and_sessions(
    engine: AsyncEngine,
    redis: Any,
    secret_key: str,
) -> None:
    first, second = _server(engine, redis, secret_key), _server(engine, redis, secret_key)
    statuses = [(await _login(app, "wrong")).status_code for app in [first, second] * 3]
    assert statuses == [401, 401, 401, 401, 401, 429]
    # A session started on one server is valid on the other, and ends on both.
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(first), base_url=ORIGIN) as one,
        httpx.AsyncClient(transport=httpx.ASGITransport(second), base_url=ORIGIN) as two,
    ):
        await redis.flushdb()  # a fresh budget
        await one.get("/admin/api/v1/auth/me")
        response = await one.post(
            LOGIN,
            json={"username": "alice", "password": PASSWORD},
            headers={"x-faststudio-csrf": one.cookies["faststudio_csrftoken"], "origin": ORIGIN},
        )
        assert response.status_code == 200
        for name in ("faststudio_session", "faststudio_csrftoken"):
            two.cookies.set(name, one.cookies[name], domain="testserver.local", path="/admin")
        assert (await two.get("/admin/api/v1/auth/me")).status_code == 200
        headers = {"x-faststudio-csrf": one.cookies["faststudio_csrftoken"], "origin": ORIGIN}
        assert (await one.post("/admin/api/v1/auth/logout", headers=headers)).status_code == 204
        assert (await two.get("/admin/api/v1/auth/me")).status_code == 401


# --------------------------------------------------------------------------- session store


async def test_the_session_store_round_trip(redis: Any) -> None:
    import time  # noqa: PLC0415

    store = RedisSessionStore(redis)
    now = int(time.time())
    for token, account in (("a" * 64, "1"), ("b" * 64, "1"), ("c" * 64, "2")):
        await store.create(
            token,
            session_id=f"sid-{token[0]}",
            account_id=account,
            auth_version="v",
            created_at=now,
            expires_at=now + 3600,
            idle_timeout=600 if token[0] == "a" else None,
        )
    found = await store.get("a" * 64)
    assert found is not None
    assert (found.session_id, found.account_id, found.idle_timeout, found.seen) == (
        "sid-a",
        "1",
        600,
        now,
    )
    assert 3500 < await redis.ttl("faststudio:session:s:" + "a" * 64) <= 3600
    await store.touch("a" * 64, now + 60)
    await store.touch("a" * 64, now)  # never backwards
    await store.touch("gone" * 16, now)  # never recreates a session
    found = await store.get("a" * 64)
    assert found is not None
    assert found.seen == now + 60
    assert await store.get("gone" * 16) is None
    await store.revoke_account("1", keep="a" * 64)
    assert await store.get("b" * 64) is None
    assert await store.get("a" * 64) is not None
    await store.revoke("a" * 64)
    assert await store.get("a" * 64) is None
    assert await store.get("c" * 64) is not None
    assert await redis.smembers("faststudio:session:a:1") == set()
    await store.revoke("unknown")  # nothing to end
    await store.revoke_account("nobody")


def test_the_session_store_validates_its_prefix(redis: Any) -> None:
    bad: Any = 7
    with pytest.raises(ConfigurationError, match="prefix"):
        RedisSessionStore(redis, prefix=bad)


# ---------------------------------------------------------------- write and export limits


class TeamAdmin(ModelAdmin, model=Team):
    list_display = ("id", "name")
    can_export = True


@pytest.fixture
async def team_engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/teams.db")
    tables = [Base.metadata.tables["admin_users"], Base.metadata.tables["teams"]]
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=tables)
    async with async_sessionmaker(engine)() as session:
        session.add(AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True))
        session.add(Team(id=1, name="first"))
        await session.commit()
    yield engine
    await engine.dispose()


def _limited_server(engine: AsyncEngine, secret_key: str, writes: Any, exports: Any) -> FastAPI:
    app = FastAPI()
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(AdminUser),
        secret_key=secret_key,
        write_rate_limiter=writes,
        export_rate_limiter=exports,
    )
    admin.register(TeamAdmin)
    return app


async def _signed_in(app: FastAPI) -> httpx.AsyncClient:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
    await http.get("/admin/api/v1/auth/me")
    response = await http.post(
        LOGIN,
        json={"username": "alice", "password": PASSWORD},
        headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    assert response.status_code == 200
    return http


async def _rename_team(http: httpx.AsyncClient, name: str) -> httpx.Response:
    return await http.patch(
        "/admin/api/v1/models/teams/items/1",
        json={"name": name},
        headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )


async def _export_teams(http: httpx.AsyncClient) -> httpx.Response:
    return await http.get("/admin/api/v1/models/teams/export", params={"format": "csv"})


async def test_two_servers_share_one_write_and_one_export_budget(
    team_engine: AsyncEngine, redis: Any, secret_key: str
) -> None:
    """ADR-0031 §3: a shared limiter counts writes and exports across workers."""
    writes = _limiter(redis, max_attempts=3, prefix="faststudio:rlw:")
    exports = _limiter(redis, max_attempts=2, prefix="faststudio:rle:")
    servers = [_limited_server(team_engine, secret_key, writes, exports) for _ in range(2)]
    first, second = [await _signed_in(app) for app in servers]
    try:
        statuses = [
            (await _rename_team(http, f"n{i}")).status_code
            for i, http in enumerate([first, second, first, second])
        ]
        assert statuses == [200, 200, 200, 429]
        refused = await _rename_team(first, "late")
        assert refused.json()["error"]["code"] == "rate_limited"
        assert 1 <= int(refused.headers["retry-after"]) <= 900
        # Exports keep their own budget, also shared.
        exported = [(await _export_teams(http)).status_code for http in [second, first, second]]
        assert exported == [200, 200, 429]
    finally:
        await first.aclose()
        await second.aclose()
    keys = [k.decode() for k in await redis.keys("faststudio:rl*")]
    assert keys
    assert all("127.0.0.1" not in k and "write" not in k for k in keys)  # HMAC-hashed


async def test_an_unreachable_redis_refuses_writes_and_exports(
    team_engine: AsyncEngine, secret_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    down = await _down()
    app = _limited_server(team_engine, secret_key, _limiter(down), _limiter(down))
    http = await _signed_in(app)
    try:
        for response in (await _rename_team(http, "never"), await _export_teams(http)):
            assert response.status_code == 503
            assert response.json()["error"]["code"] == "service_unavailable"
            assert "127.0.0.1:1" not in response.text
    finally:
        await http.aclose()
        await _close(down)
    assert "127.0.0.1:1" not in caplog.text
    async with async_sessionmaker(team_engine)() as session:
        team = await session.get(Team, 1)
        assert team is not None
        assert team.name == "first"
