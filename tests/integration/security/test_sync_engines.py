"""Sync engines: resource bounds and request context (ADR-0027 §2, §5; threat model T14).

- Cancelling more requests than the cap, during slow statements, never leaves
  more live worker threads or checked-out host connections than the cap.
- A cap timeout in the session store answers 503, as an exhausted async pool does.
- A host `checkout` event sees the request's context variables.
- No worker thread outlives a test (the autouse guard in tests/conftest.py).
"""

from __future__ import annotations

import asyncio
import contextvars
import secrets
import threading
import time
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Boolean, Engine, String, create_engine, event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column
from starlette.types import ASGIApp, Receive, Scope, Send

from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password
from faststudio._sync_engine import wrap_engine
from faststudio.contrib.sessions import DatabaseSessionStore, SessionModels
from tests._leaks import sync_workers
from tests.integration.security._accounts import ORIGIN, PASSWORD

API = "/admin/api/v1"
CAP = 2


class _Base(DeclarativeBase):
    pass


class Staff(_Base):
    __tablename__ = "sync_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)


class StaffAdmin(ModelAdmin, model=Staff):
    identity = "staff"
    exclude = ("password_hash",)


SESSIONS = SessionModels(_Base)


def _slow(seconds: float) -> float:
    time.sleep(seconds)
    return seconds


@pytest.fixture
def host(tmp_path: Path) -> Iterator[Engine]:
    engine = create_engine(
        f"sqlite:///{tmp_path}/sync.sqlite", pool_size=CAP, max_overflow=0, pool_timeout=0.3
    )

    @event.listens_for(engine, "connect")
    def _register(dbapi_connection: Any, _record: Any) -> None:
        dbapi_connection.create_function("slow", 1, _slow)

    _Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        session.add(Staff(id=1, username="ann", password_hash=hash_password(PASSWORD)))
    yield engine
    engine.dispose()


class _Sampler:
    """Samples live workers and checked-out host connections from a separate thread."""

    def __init__(self, host: Engine) -> None:
        self.host = host
        self.max_workers = self.max_checked_out = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="sampler", daemon=True)

    def _run(self) -> None:
        while not self._stop.is_set():
            self.max_workers = max(self.max_workers, len(sync_workers()))
            checked_out = self.host.pool.checkedout()  # type: ignore[attr-defined]
            self.max_checked_out = max(self.max_checked_out, checked_out)
            time.sleep(0.001)

    def __enter__(self) -> _Sampler:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stop.set()
        self._thread.join()


async def _drained(host: Engine) -> None:
    deadline = time.monotonic() + 5
    while sync_workers() or host.pool.checkedout():  # type: ignore[attr-defined]
        assert time.monotonic() < deadline, (sync_workers(), host.pool.status())
        await asyncio.sleep(0.01)


async def test_cancelled_requests_never_exceed_the_cap(host: Engine) -> None:
    engine = wrap_engine(host)
    requests = 4 * CAP

    async def slow_request() -> None:
        async with AsyncSession(engine) as session, session.begin():
            session.add(Staff(username=secrets.token_hex(8), password_hash="x"))
            await session.flush()
            await session.execute(select(func.slow(0.3)))

    with _Sampler(host) as sampler:
        for _ in range(3):  # cancel while running, while queued, and while checking out
            tasks = [asyncio.create_task(slow_request()) for _ in range(requests)]
            await asyncio.sleep(0.05)
            for task in tasks:
                task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)
            assert all(isinstance(r, asyncio.CancelledError) for r in results), results
            assert len(sync_workers()) <= CAP
        await _drained(host)
    assert 1 <= sampler.max_workers <= CAP
    assert 1 <= sampler.max_checked_out <= CAP
    assert not sync_workers()
    async with AsyncSession(engine) as session:  # every slot came back; nothing was committed
        assert await session.scalar(select(func.count(Staff.id))) == 1


async def test_timed_out_waiters_never_exceed_the_cap(host: Engine) -> None:
    engine = wrap_engine(host)

    async def request() -> object:
        async with AsyncSession(engine) as session:
            return await session.scalar(select(func.slow(0.6)))

    with _Sampler(host) as sampler:
        results = await asyncio.gather(*(request() for _ in range(3 * CAP)), return_exceptions=True)
        await _drained(host)
    timeouts = [r for r in results if type(r).__name__ == "TimeoutError"]
    assert len(timeouts) == 2 * CAP  # the wait (0.3 s) ended before a slot came free
    assert sampler.max_workers <= CAP
    assert sampler.max_checked_out <= CAP


# --------------------------------------------------------------------------- HTTP


tenant: contextvars.ContextVar[str] = contextvars.ContextVar("tenant", default="<unset>")


class TenantMiddleware:
    """A host middleware putting per-request state into a context variable."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = dict(scope["headers"])
            tenant.set(headers.get(b"x-tenant", b"<none>").decode())
        await self.app(scope, receive, send)


@pytest.fixture
async def http(
    host: Engine, secret_key: str, static_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[httpx.AsyncClient]:
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
    app = FastAPI()
    app.add_middleware(TenantMiddleware)
    admin = Admin(
        app,
        engine=host,
        auth_backend=ModelUserBackend(Staff),
        secret_key=secret_key,
        session_store=DatabaseSessionStore(SESSIONS, async_sessionmaker(wrap_engine(host))),
    )
    admin.register(StaffAdmin)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as client:
        await client.get(f"{API}/auth/me")
        yield client


async def _login(http: httpx.AsyncClient, tenant_name: str = "acme") -> None:
    response = await http.post(
        f"{API}/auth/login",
        json={"username": "ann", "password": PASSWORD},
        headers={
            "x-faststudio-csrf": http.cookies["faststudio_csrftoken"],
            "origin": ORIGIN,
            "x-tenant": tenant_name,
        },
    )
    assert response.status_code == 200, response.text


async def test_checkout_events_see_the_requests_context(
    host: Engine, http: httpx.AsyncClient
) -> None:
    seen: list[str] = []

    @event.listens_for(host, "checkout")
    def _checkout(*_: Any) -> None:
        seen.append(tenant.get())

    await _login(http, "acme")
    assert seen
    assert set(seen) == {"acme"}
    seen.clear()
    response = await http.get(f"{API}/models/staff/items", headers={"x-tenant": "globex"})
    assert response.status_code == 200
    assert seen
    assert set(seen) == {"globex"}


async def test_a_cap_timeout_in_the_session_store_answers_503(
    host: Engine, http: httpx.AsyncClient
) -> None:
    await _login(http)
    engine = wrap_engine(host)
    async with AsyncSession(engine) as first, AsyncSession(engine) as second:
        await first.execute(text("select 1"))
        await second.execute(text("select 1"))  # every slot is taken
        response = await http.get(f"{API}/auth/me")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert (await http.get(f"{API}/auth/me")).status_code == 200  # and back once they are free
