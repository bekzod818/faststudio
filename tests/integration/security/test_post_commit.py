"""Steps after a commit are best-effort (ADR-0030 §2, H3 and H1; M70).

- A failed `RateLimiter.reset` after a verified sign-in or a committed
  password change is logged without the keys or the username; the request
  succeeds. `hit` still fails closed.
- A lost session store while issuing the new session after a committed
  password change answers `204` with the session ended.
- Login records its audit event only once the session exists.
- `change_password`, `set_password` and `sign_out_everywhere` log a backend
  whose `auth_version` did not change with the commit (H1).
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Boolean, String
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool
from starlette.requests import Request

from faststudio import (
    Admin,
    AuthenticatedUser,
    ModelAdmin,
    ModelUserBackend,
    RateLimitDecision,
    RateLimiterUnavailable,
    hash_password,
)
from faststudio.audit import AuditEvent
from faststudio.sessions import InMemorySessionStore, StoreUnavailable
from tests.integration.security._accounts import ORIGIN, PASSWORD

API = "/admin/api/v1"
NEW_PASSWORD = "an entirely new passphrase 7"
#: The username: it must never appear in a log record of a failed reset.
USERNAME = "annabel"
#: Part of the log message naming the contract a custom backend breaks (H1).
CONTRACT = "must change auth_version"


class _Base(DeclarativeBase):
    pass


class Staff(_Base):
    __tablename__ = "post_commit_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    session_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StaffAdmin(ModelAdmin, model=Staff):
    identity = "staff"
    exclude = ("password_hash", "session_token")


class FlakyStore(InMemorySessionStore):
    """An in-memory store whose methods can fail one by one, like a lost backend."""

    def __init__(self) -> None:
        super().__init__()
        self.down: set[str] = set()

    def _check(self, method: str) -> None:
        if method in self.down:
            msg = "store at 10.0.0.1 is down"
            raise StoreUnavailable(msg)

    async def create(self, token_hash: str, **kwargs: Any) -> None:
        self._check("create")
        await super().create(token_hash, **kwargs)

    async def revoke(self, token_hash: str) -> None:
        self._check("revoke")
        await super().revoke(token_hash)

    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        self._check("revoke_account")
        await super().revoke_account(account_id, keep=keep)


class Limiter:
    """A limiter that allows everything; `reset` can fail."""

    def __init__(self) -> None:
        self.reset_error: Exception | None = None
        self.resets: list[str] = []

    async def hit(self, key: str) -> RateLimitDecision:
        del key
        return RateLimitDecision(allowed=True)

    async def reset(self, key: str) -> None:
        if self.reset_error is not None:
            raise self.reset_error
        self.resets.append(key)


class ListSink:
    def __init__(self) -> None:
        self.events: list[AuditEvent] = []

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        del session
        self.events.append(event)


class StaticVersionBackend(ModelUserBackend):
    """Breaks the H1 contract: `auth_version` never changes."""

    async def authenticate(
        self, request: Request, username: str, password: str
    ) -> AuthenticatedUser | None:
        user = await super().authenticate(request, username, password)
        return None if user is None else dataclasses.replace(user, auth_version="static")

    async def get_user(self, request: Request, user_id: str) -> AuthenticatedUser | None:
        user = await super().get_user(request, user_id)
        return None if user is None else dataclasses.replace(user, auth_version="static")


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    async with AsyncSession(engine) as session:
        hashed = hash_password(PASSWORD)
        session.add_all(
            [
                Staff(id=1, username=USERNAME, password_hash=hashed, session_token="a"),
                Staff(id=2, username="bob", password_hash=hashed, session_token="b"),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


@dataclasses.dataclass
class Site:
    app: FastAPI
    store: FlakyStore | None
    limiter: Limiter
    sink: ListSink
    stack: AsyncExitStack

    async def new(self, *, raise_errors: bool = True) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(self.app, raise_app_exceptions=raise_errors)
        http = await self.stack.enter_async_context(
            httpx.AsyncClient(transport=transport, base_url=ORIGIN)
        )
        await http.get(f"{API}/auth/me")
        return http

    async def login(
        self, username: str = USERNAME, password: str = PASSWORD, **kwargs: bool
    ) -> httpx.AsyncClient:
        http = await self.new(**kwargs)
        response = await _login(http, username, password)
        assert response.status_code == 200, response.text
        return http


async def _login(http: httpx.AsyncClient, username: str, password: str) -> httpx.Response:
    return await http.post(
        f"{API}/auth/login",
        json={"username": username, "password": password},
        headers=_headers(http),
    )


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


async def _me(http: httpx.AsyncClient) -> int:
    return (await http.get(f"{API}/auth/me")).status_code


async def _change(http: httpx.AsyncClient) -> httpx.Response:
    return await http.post(
        f"{API}/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_headers(http),
    )


async def _copy(site: Site, http: httpx.AsyncClient) -> httpx.AsyncClient:
    """A second browser holding a copy of `http`'s cookies (the presented session)."""
    copy = await site.new()
    copy.cookies.clear()
    for name in ("faststudio_session", "faststudio_csrftoken"):
        copy.cookies.set(name, http.cookies[name], domain="testserver.local", path="/admin")
    return copy


@pytest.fixture
async def make_site(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[Any]:
    async with AsyncExitStack() as stack:

        def build(
            *, store: bool = True, backend: type[ModelUserBackend] = ModelUserBackend
        ) -> Site:
            monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
            sessions = FlakyStore() if store else None
            limiter, sink = Limiter(), ListSink()
            admin = Admin(
                app,
                engine=engine,
                auth_backend=backend(
                    Staff, password_endpoints=True, session_token_field="session_token"
                ),
                secret_key=secret_key,
                session_store=sessions,
                rate_limiter=limiter,
                audit_log=sink,
            )
            admin.register(StaffAdmin)
            return Site(app, sessions, limiter, sink, stack)

        yield build


def _ended(response: httpx.Response) -> None:
    """The session cookie is cleared and the CSRF cookie replaced (an anonymous token)."""
    cookies = response.headers.get_list("set-cookie")
    assert len(cookies) == 2, cookies
    assert any(c.startswith("faststudio_session=;") for c in cookies), cookies
    assert any(
        c.startswith("faststudio_csrftoken=") and not c.startswith("faststudio_csrftoken=;")
        for c in cookies
    ), cookies


# --------------------------------------------------------------------------- issue_session (H3)


@pytest.mark.parametrize("failing", ["create", "revoke"])
async def test_a_lost_session_after_a_committed_password_change_answers_204_ended(
    make_site: Any, failing: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Both failure points of `issue_session`: `SessionStore.create` and the
    revocation of the presented session inside `start_store_session`."""
    site: Site = make_site()
    assert site.store is not None
    here, other = await site.login(), await site.login()
    presented = await _copy(site, here)
    site.store.down = {failing}
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await _change(here)
    site.store.down = set()
    assert response.status_code == 204, response.text
    _ended(response)
    assert "10.0.0.1" not in caplog.text
    assert [await _me(here), await _me(presented), await _me(other)] == [401, 401, 401]
    # The change was committed: the new password signs in, the old one does not.
    again = await site.new()
    assert (await _login(again, USERNAME, PASSWORD)).status_code == 401
    assert (await _login(again, USERNAME, NEW_PASSWORD)).status_code == 200
    assert await _me(again) == 200


async def test_the_anonymous_csrf_token_of_an_ended_change_signs_in(make_site: Any) -> None:
    site: Site = make_site()
    assert site.store is not None
    here = await site.login()
    site.store.down = {"create"}
    assert (await _change(here)).status_code == 204
    site.store.down = set()
    # The browser's replaced cookies are enough for the next sign-in.
    assert (await _login(here, USERNAME, NEW_PASSWORD)).status_code == 200


async def test_an_own_password_change_whose_revoke_account_fails_ends_other_sessions(
    make_site: Any, caplog: pytest.LogCaptureFixture
) -> None:
    """H1: the other sessions are refused at their next request through auth_version."""
    site: Site = make_site()
    assert site.store is not None
    here, other = await site.login(), await site.login()
    bob = await site.login("bob")
    site.store.down = {"revoke_account"}
    with caplog.at_level(logging.ERROR, logger="faststudio"):
        response = await _change(here)
    site.store.down = set()
    assert response.status_code == 204, response.text
    assert any(
        c.startswith("faststudio_session=") and "Max-Age=0" not in c
        for c in response.headers.get_list("set-cookie")
    )
    assert [await _me(here), await _me(other), await _me(bob)] == [200, 401, 200]
    assert "Session store unavailable after a committed change" in caplog.text
    assert CONTRACT not in caplog.text


async def test_login_with_a_lost_store_stays_503_and_records_no_sign_in(make_site: Any) -> None:
    site: Site = make_site()
    assert site.store is not None
    http = await site.new()
    site.store.down = {"create"}
    response = await _login(http, USERNAME, PASSWORD)
    site.store.down = set()
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert [e.action for e in site.sink.events] == []
    assert (await _login(http, USERNAME, PASSWORD)).status_code == 200
    assert [e.action for e in site.sink.events] == ["login"]


# --------------------------------------------------------------------------- RateLimiter.reset (H3)


def _record_texts(caplog: pytest.LogCaptureFixture) -> str:
    """Every rendered message and every argument of the captured records."""
    parts: list[str] = []
    for record in caplog.records:
        parts.append(record.getMessage())
        args = record.args if isinstance(record.args, tuple) else (record.args,)
        parts.extend(repr(arg) for arg in args)
    return "\n".join(parts)


@pytest.mark.parametrize("store", [True, False], ids=["store", "stateless"])
async def test_a_failed_reset_after_a_sign_in_is_logged_and_the_sign_in_succeeds(
    make_site: Any, caplog: pytest.LogCaptureFixture, *, store: bool
) -> None:
    site: Site = make_site(store=store)
    site.limiter.reset_error = RateLimiterUnavailable("redis at 10.0.0.7:6379 refused")
    http = await site.new()
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await _login(http, USERNAME, PASSWORD)
    assert response.status_code == 200, response.text
    assert await _me(http) == 200
    assert [e.action for e in site.sink.events] == ["login"]
    reset_logs = [r for r in caplog.records if "were not reset" in r.getMessage()]
    assert len(reset_logs) == 1
    assert reset_logs[0].name.startswith("faststudio")
    texts = _record_texts(caplog)
    assert USERNAME not in texts
    assert "127.0.0.1|" not in texts
    assert "127.0.0.1#" not in texts
    assert "10.0.0.7" not in texts


async def test_a_failed_reset_after_a_password_change_is_logged_and_the_change_succeeds(
    make_site: Any, caplog: pytest.LogCaptureFixture
) -> None:
    site: Site = make_site()
    here = await site.login()
    site.limiter.reset_error = RateLimiterUnavailable("redis at 10.0.0.7:6379 refused")
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await _change(here)
    assert response.status_code == 204, response.text
    assert await _me(here) == 200  # the session was renewed
    assert len([r for r in caplog.records if "were not reset" in r.getMessage()]) == 1
    texts = _record_texts(caplog)
    assert USERNAME not in texts
    assert "127.0.0.1|" not in texts
    assert "127.0.0.1#" not in texts
    assert "10.0.0.7" not in texts


async def test_reset_runs_when_the_limiter_is_up(make_site: Any) -> None:
    site: Site = make_site()
    await site.login()
    assert site.limiter.resets == [f"127.0.0.1|{USERNAME}", "127.0.0.1#1"]


async def test_another_reset_error_is_still_a_500(make_site: Any) -> None:
    """Only `RateLimiterUnavailable` is caught: a bug in a limiter is not hidden."""
    site: Site = make_site()
    site.limiter.reset_error = RuntimeError("a bug in the limiter")
    http = await site.new(raise_errors=False)
    response = await _login(http, USERNAME, PASSWORD)
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"


# --------------------------------------------------------------------------- auth_version (H1)


def _contract_logs(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if CONTRACT in r.getMessage()]


async def _set_bobs_password(http: httpx.AsyncClient) -> httpx.Response:
    return await http.post(
        f"{API}/models/staff/items/2/password",
        json={"new_password": NEW_PASSWORD},
        headers=_headers(http),
    )


async def _sign_out_everywhere(http: httpx.AsyncClient) -> httpx.Response:
    return await http.post(f"{API}/auth/sign-out-everywhere", headers=_headers(http))


ROUTES = {
    "change password": _change,
    "set password": _set_bobs_password,
    "sign out everywhere": _sign_out_everywhere,
}


@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize("store", [True, False], ids=["store", "stateless"])
async def test_a_backend_whose_auth_version_does_not_change_is_logged(
    make_site: Any, caplog: pytest.LogCaptureFixture, route: str, *, store: bool
) -> None:
    site: Site = make_site(store=store, backend=StaticVersionBackend)
    here = await site.login()
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await ROUTES[route](here)
    assert response.status_code == 204, response.text  # behaviour otherwise unchanged
    records = _contract_logs(caplog)
    assert len(records) == 1, caplog.text
    assert records[0].levelno == logging.ERROR
    assert records[0].name.startswith("faststudio")
    message = records[0].getMessage()
    assert "rotate_session_token" in message
    assert "password" in message


@pytest.mark.parametrize("route", sorted(ROUTES))
@pytest.mark.parametrize("store", [True, False], ids=["store", "stateless"])
async def test_a_correct_backend_logs_no_contract_violation(
    make_site: Any, caplog: pytest.LogCaptureFixture, route: str, *, store: bool
) -> None:
    site: Site = make_site(store=store)
    here = await site.login()
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await ROUTES[route](here)
    assert response.status_code == 204, response.text
    assert _contract_logs(caplog) == []


async def test_the_check_tolerates_an_account_that_cannot_sign_in(
    make_site: Any, caplog: pytest.LogCaptureFixture, engine: AsyncEngine
) -> None:
    """Setting the password of an account that may not sign in: nothing to compare."""
    site: Site = make_site(backend=StaticVersionBackend)
    here = await site.login()
    async with AsyncSession(engine) as session:
        bob = await session.get(Staff, 2)
        assert bob is not None
        bob.is_active = False
        await session.commit()
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await _set_bobs_password(here)
    assert response.status_code == 204, response.text
    assert _contract_logs(caplog) == []


async def test_a_failing_lookup_for_the_check_never_fails_the_change(
    make_site: Any, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The check is best-effort: a broken `get_user` after the commit is only logged."""
    site: Site = make_site()
    here = await site.login()
    original = ModelUserBackend.get_user
    calls = {"n": 0}

    async def flaky(self: ModelUserBackend, request: Request, user_id: str) -> Any:
        calls["n"] += 1
        if calls["n"] > 1:  # the session's own lookup passes; the check's fails
            msg = "user database at 10.0.0.9 down"
            raise RuntimeError(msg)
        return await original(self, request, user_id)

    monkeypatch.setattr(ModelUserBackend, "get_user", flaky)
    with caplog.at_level(logging.DEBUG, logger="faststudio"):
        response = await _sign_out_everywhere(here)
    assert response.status_code == 204, response.text
    assert "RuntimeError" in caplog.text
    assert "10.0.0.9" not in caplog.text
    assert _contract_logs(caplog) == []
