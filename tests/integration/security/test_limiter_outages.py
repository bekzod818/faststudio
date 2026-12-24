"""Shared limiters: `client_rate_limiter` and `503` when a limiter is down (ADR-0018 §1-2)."""

from __future__ import annotations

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
    InMemoryRateLimiter,
    ModelUserBackend,
    RateLimitDecision,
    RateLimiterUnavailable,
)
from tests.factories.models import AdminUser, Base
from tests.integration.security._accounts import HASH, ORIGIN, PASSWORD

API = "/admin/api/v1"


class Limiter:
    """A limiter whose `hit` or `reset` can fail like an unreachable Redis."""

    def __init__(self, *, hit_down: bool = False, reset_down: bool = False) -> None:
        self.hit_down, self.reset_down = hit_down, reset_down
        self.hits: list[str] = []

    async def hit(self, key: str) -> RateLimitDecision:
        if self.hit_down:
            msg = "redis at 10.0.0.7:6379 refused"
            raise RateLimiterUnavailable(msg)
        self.hits.append(key)
        return RateLimitDecision(allowed=True)

    async def reset(self, key: str) -> None:
        if self.reset_down:
            msg = "redis at 10.0.0.7:6379 refused"
            raise RateLimiterUnavailable(msg)


@pytest.fixture
async def engine(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/limits.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
    async with async_sessionmaker(engine)() as session:
        session.add(AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True))
        await session.commit()
    yield engine
    await engine.dispose()


def _mount(app: FastAPI, engine: AsyncEngine, secret_key: str, **limiters: Any) -> None:
    Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(AdminUser, password_endpoints=True),
        secret_key=secret_key,
        **limiters,
    )


async def _login(app: FastAPI) -> tuple[httpx.Response, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN)
    await http.get(f"{API}/auth/me")
    response = await http.post(
        f"{API}/auth/login",
        json={"username": "alice", "password": PASSWORD},
        headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    return response, http


@pytest.mark.parametrize(
    "limiters",
    [
        {"rate_limiter": Limiter(hit_down=True)},
        {"client_rate_limiter": Limiter(hit_down=True)},
    ],
)
async def test_login_never_runs_unlimited(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    limiters: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _mount(app, engine, secret_key, **limiters)
    response, http = await _login(app)
    await http.aclose()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert "10.0.0.7" not in response.text
    assert "10.0.0.7" not in caplog.text
    assert not any(
        c.startswith("faststudio_session=") for c in response.headers.get_list("set-cookie")
    )


async def test_a_reset_outage_after_verified_credentials_signs_in(
    app: FastAPI, engine: AsyncEngine, secret_key: str, caplog: pytest.LogCaptureFixture
) -> None:
    """ADR-0030 §2 (H3): `reset` runs after the credentials are verified, so it is
    best-effort; `hit` ran first and still fails closed (above)."""
    _mount(app, engine, secret_key, rate_limiter=Limiter(reset_down=True))
    response, http = await _login(app)
    await http.aclose()
    assert response.status_code == 200
    assert "10.0.0.7" not in caplog.text
    assert any(c.startswith("faststudio_session=") for c in response.headers.get_list("set-cookie"))


async def _stored_hash(engine: AsyncEngine) -> str:
    async with async_sessionmaker(engine)() as session:
        user = await session.get(AdminUser, 1)
        assert user is not None
        return user.password_hash


@pytest.mark.parametrize("which", ["rate_limiter", "client_rate_limiter"])
@pytest.mark.parametrize("down", [True, False], ids=["limiter-down", "limiter-up"])
async def test_password_changes_need_the_limiter_too(
    app: FastAPI, engine: AsyncEngine, secret_key: str, which: str, *, down: bool
) -> None:
    """H7: with either limiter down, the change answers 503 before anything is
    committed, so the old password still verifies; with it up, the change applies."""
    limiter = Limiter()
    _mount(app, engine, secret_key, **{which: limiter})
    response, http = await _login(app)
    assert response.status_code == 200
    limiter.hit_down = down
    changed = await http.post(
        f"{API}/auth/password",
        json={"current_password": PASSWORD, "new_password": "a brand new passphrase 9"},
        headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    await http.aclose()
    if down:
        assert changed.status_code == 503
        assert changed.json()["error"]["code"] == "service_unavailable"
        assert await _stored_hash(engine) == HASH
        limiter.hit_down = False
        again, http = await _login(app)
        await http.aclose()
        assert again.status_code == 200  # the old password still signs in
    else:
        assert changed.status_code == 204
        assert await _stored_hash(engine) != HASH


async def test_the_per_client_budget_is_configurable(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    client = Limiter()
    _mount(app, engine, secret_key, client_rate_limiter=client)
    response, http = await _login(app)
    await http.aclose()
    assert response.status_code == 200
    assert client.hits == ["127.0.0.1"]  # the client address, across usernames


def test_the_client_limiter_is_validated(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    bad: list[Any] = [object(), InMemoryRateLimiter, "limiter"]
    for limiter in bad:
        with pytest.raises(ConfigurationError, match="client_rate_limiter must implement"):
            _mount(app, engine, secret_key, client_rate_limiter=limiter)
