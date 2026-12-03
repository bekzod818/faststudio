"""Session stores: caps, expiry, revocation, outages (ADR-0017 §11-12, B8)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, MappedAsDataclass
from sqlalchemy.pool import StaticPool

from faststudio import ConfigurationError
from faststudio.contrib.sessions import DatabaseSessionStore, SessionModels
from faststudio.sessions import InMemorySessionStore, SessionStore, StoreUnavailable


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


async def _add(store: Any, token: str, account: str, *, now: int, idle: int | None = None) -> None:
    await store.create(
        token,
        session_id=f"sid-{token}",
        account_id=account,
        auth_version="v",
        created_at=now,
        expires_at=now + 3600,
        idle_timeout=idle,
    )


def test_in_memory_store_is_a_session_store() -> None:
    assert isinstance(InMemorySessionStore(), SessionStore)
    bad: list[Any] = [0, -1, True, "5"]
    for value in bad:
        with pytest.raises(ValueError, match="positive int"):
            InMemorySessionStore(max_sessions=value)
        with pytest.raises(ValueError, match="positive int"):
            InMemorySessionStore(max_sessions_per_account=value)
    with pytest.raises(ValueError, match="at least max_sessions_per_account"):
        InMemorySessionStore(max_sessions=5, max_sessions_per_account=6)


async def test_one_account_cannot_push_other_accounts_out() -> None:
    clock = Clock()
    store = InMemorySessionStore(max_sessions=100, max_sessions_per_account=2, clock=clock)
    now = int(clock.now)
    await _add(store, "b1", "bob", now=now)
    for i in range(5):
        await _add(store, f"a{i}", "ann", now=now)
    assert len(store) == 3
    assert await store.get("b1") is not None
    assert [await store.get(f"a{i}") is not None for i in range(5)] == [False] * 3 + [True] * 2


async def test_the_global_cap_ends_the_least_recently_used_session() -> None:
    clock = Clock()
    store = InMemorySessionStore(max_sessions=2, max_sessions_per_account=1, clock=clock)
    now = int(clock.now)
    await _add(store, "old", "ann", now=now)
    await _add(store, "used", "bob", now=now)
    await store.get("old")  # now "used" is the least recently used
    await _add(store, "new", "cid", now=now)
    assert [await store.get(t) is not None for t in ("old", "used", "new")] == [True, False, True]


async def test_expired_sessions_are_dropped_on_access_and_when_full() -> None:
    clock = Clock()
    store = InMemorySessionStore(max_sessions=2, max_sessions_per_account=1, clock=clock)
    now = int(clock.now)
    await _add(store, "idle", "ann", now=now, idle=60)
    await _add(store, "live", "bob", now=now)
    clock.now += 120
    assert await store.get("idle") is None  # idle for longer than its timeout
    await _add(store, "idle2", "cid", now=now, idle=60)  # already idle: swept when full
    await _add(store, "fresh", "dan", now=int(clock.now))
    assert await store.get("live") is not None
    assert await store.get("fresh") is not None
    clock.now += 4000
    assert await store.get("live") is None  # past expires_at


async def test_touch_and_revocation() -> None:
    clock = Clock()
    store = InMemorySessionStore(clock=clock)
    now = int(clock.now)
    for token in ("a", "b", "c"):
        await _add(store, token, "ann", now=now, idle=60)
    await _add(store, "z", "zed", now=now)
    clock.now += 50
    await store.touch("a", int(clock.now))
    await store.touch("a", now)  # never backwards
    clock.now += 50
    found = await store.get("a")
    assert found is not None
    assert found.seen == now + 50
    await store.revoke("missing")
    await store.revoke_account("ann", keep="a")
    assert await store.get("a") is not None
    await store.revoke_account("ann")
    assert await store.get("a") is None
    assert await store.get("z") is not None
    await store.touch("gone", now)


# --------------------------------------------------------------------------- contrib.sessions


class _Base(DeclarativeBase):
    pass


MODELS = SessionModels(_Base)


@pytest.fixture
async def maker() -> Any:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    yield async_sessionmaker(engine)
    await engine.dispose()


async def test_database_store_round_trip(maker: Any) -> None:
    clock = Clock()
    store = DatabaseSessionStore(MODELS, maker, clock=clock)
    assert isinstance(store, SessionStore)
    now = int(clock.now)
    await _add(store, "a" * 64, "1", now=now, idle=60)
    await _add(store, "b" * 64, "1", now=now)
    await _add(store, "c" * 64, "2", now=now)
    found = await store.get("a" * 64)
    assert found is not None
    assert (found.account_id, found.session_id, found.idle_timeout) == ("1", "sid-" + "a" * 64, 60)
    await store.touch("a" * 64, now + 30)
    await store.touch("a" * 64, now)  # never backwards
    found = await store.get("a" * 64)
    assert found is not None
    assert found.seen == now + 30
    await store.revoke_account("1", keep="a" * 64)
    assert await store.get("b" * 64) is None
    assert await store.get("a" * 64) is not None
    clock.now += 200  # "a" idle for 170 s > 60
    assert await store.clear_expired() == 1
    assert await store.get("c" * 64) is not None
    clock.now += 4000
    assert await store.clear_expired() == 1
    await store.revoke("c" * 64)
    assert await store.get("unknown") is None


async def test_database_store_outages_are_store_unavailable() -> None:
    class Down:
        def __call__(self) -> Any:
            raise OperationalError("SELECT", {}, Exception("connection refused"))

    maker: Any = async_sessionmaker(create_async_engine("sqlite+aiosqlite://"))
    store = DatabaseSessionStore(MODELS, maker)
    store._maker = Down()  # type: ignore[assignment]
    with pytest.raises(StoreUnavailable):
        await store.get("x")

    def raising(invalidated: bool) -> Any:
        error = DBAPIError("SELECT", {}, Exception("x"), connection_invalidated=invalidated)

        def maker() -> Any:
            raise error

        return maker

    store._maker = raising(invalidated=True)
    with pytest.raises(StoreUnavailable):
        await store.get("x")
    store._maker = raising(invalidated=False)
    with pytest.raises(DBAPIError):
        await store.get("x")

    def socket_error() -> Any:
        raise ConnectionRefusedError(111, "Connection refused")  # what asyncpg raises

    store._maker = socket_error  # type: ignore[assignment]
    with pytest.raises(StoreUnavailable):
        await store.get("x")


async def test_a_missing_table_is_a_bug_not_an_outage() -> None:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    store = DatabaseSessionStore(MODELS, async_sessionmaker(engine))  # no create_all
    with pytest.raises(OperationalError, match="no such table"):
        await store.get("x")
    await engine.dispose()


def test_database_store_and_models_validate_their_arguments() -> None:
    bad: Any = object()
    with pytest.raises(ConfigurationError, match="async_sessionmaker"):
        DatabaseSessionStore(MODELS, bad)
    with pytest.raises(ConfigurationError, match="declarative base"):
        SessionModels(bad)
    with pytest.raises(ConfigurationError, match="table_name"):
        SessionModels(_Base, table_name="Bad")
    with pytest.raises(ConfigurationError, match="already called"):
        SessionModels(_Base)

    class Dataclassy(MappedAsDataclass, DeclarativeBase):
        pass

    with pytest.raises(ConfigurationError, match="MappedAsDataclass"):
        SessionModels(Dataclassy)
