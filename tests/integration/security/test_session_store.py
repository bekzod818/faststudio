"""Server-side sessions: revocation, fixation, lazy resolution, outages (ADR-0017, M28).

Runs with the in-memory store and `contrib.sessions` on SQLite.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import Boolean, String, update
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.pool import StaticPool

from faststudio import Admin, ConfigurationError, ModelAdmin, ModelUserBackend, hash_password
from faststudio.auth.session import SessionManager, StoreTokens
from faststudio.contrib.sessions import DatabaseSessionStore, SessionModels
from faststudio.sessions import InMemorySessionStore, StoredSession, StoreUnavailable
from tests.integration.security._accounts import ORIGIN, PASSWORD

API = "/admin/api/v1"
NEW_PASSWORD = "an entirely new passphrase 7"


class _Base(DeclarativeBase):
    pass


class Staff(_Base):
    __tablename__ = "store_staff"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=True)
    session_token: Mapped[str | None] = mapped_column(String(64), nullable=True)


class StaffAdmin(ModelAdmin, model=Staff):
    identity = "staff"
    exclude = ("password_hash", "session_token")


SESSIONS = SessionModels(_Base)


class CountingStore(InMemorySessionStore):
    """Counts lookups and can be switched off (an outage)."""

    def __init__(self) -> None:
        super().__init__()
        self.gets = 0
        self.down = False
        self.revoke_down = False

    def _check(self) -> None:
        if self.down:
            msg = "store at 10.0.0.1 is down"
            raise StoreUnavailable(msg)

    async def get(self, token_hash: str) -> StoredSession | None:
        self._check()
        self.gets += 1
        return await super().get(token_hash)

    async def create(self, token_hash: str, **kwargs: Any) -> None:
        self._check()
        await super().create(token_hash, **kwargs)

    async def revoke(self, token_hash: str) -> None:
        if self.down or self.revoke_down:
            msg = "store is down"
            raise StoreUnavailable(msg)
        await super().revoke(token_hash)


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine("sqlite+aiosqlite://", poolclass=StaticPool)
    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
    async with AsyncSession(engine) as session:
        hashed = hash_password(PASSWORD)
        session.add_all(
            [
                Staff(id=1, username="ann", password_hash=hashed, session_token="a"),
                Staff(id=2, username="bob", password_hash=hashed, session_token="b"),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


Mount = Callable[..., Admin]


@pytest.fixture(params=["memory", "database"])
def mount(  # noqa: PLR0917 - fixtures
    request: pytest.FixtureRequest,
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    static_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Mount:
    def build(store: Any = None) -> Admin:
        monkeypatch.setattr("faststudio.admin._STATIC_DIR", static_dir)
        if store is None:
            store = (
                InMemorySessionStore()
                if request.param == "memory"
                else DatabaseSessionStore(SESSIONS, async_sessionmaker(engine))
            )
        admin = Admin(
            app,
            engine=engine,
            auth_backend=ModelUserBackend(
                Staff, password_endpoints=True, session_token_field="session_token"
            ),
            secret_key=secret_key,
            session_store=store,
        )
        admin.register(StaffAdmin)
        return admin

    return build


def _headers(http: httpx.AsyncClient) -> dict[str, str]:
    return {"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN}


class Clients:
    def __init__(self, stack: AsyncExitStack, app: FastAPI) -> None:
        self.stack, self.app = stack, app

    async def new(self) -> httpx.AsyncClient:
        http = await self.stack.enter_async_context(
            httpx.AsyncClient(transport=httpx.ASGITransport(self.app), base_url=ORIGIN)
        )
        await http.get(f"{API}/auth/me")
        return http

    async def login(
        self, username: str, http: httpx.AsyncClient | None = None, password: str = PASSWORD
    ) -> httpx.AsyncClient:
        http = http or await self.new()
        response = await http.post(
            f"{API}/auth/login",
            json={"username": username, "password": password},
            headers=_headers(http),
        )
        assert response.status_code == 200, response.text
        return http


@pytest.fixture
async def clients(app: FastAPI) -> AsyncIterator[Clients]:
    async with AsyncExitStack() as stack:
        yield Clients(stack, app)


async def _copy(clients: Clients, http: httpx.AsyncClient) -> httpx.AsyncClient:
    """A second browser holding a copy of `http`'s cookies (a stolen cookie)."""
    thief = await clients.new()
    thief.cookies.clear()
    for name in ("faststudio_session", "faststudio_csrftoken"):
        thief.cookies.set(name, http.cookies[name], domain="testserver.local", path="/admin")
    return thief


async def _me(http: httpx.AsyncClient) -> int:
    return (await http.get(f"{API}/auth/me")).status_code


# --------------------------------------------------------------------------- revocation


async def test_logout_revokes_a_copied_cookie(mount: Mount, clients: Clients) -> None:
    mount()
    ann = await clients.login("ann")
    thief = await _copy(clients, ann)
    assert await _me(thief) == 200
    assert (await ann.post(f"{API}/auth/logout", headers=_headers(ann))).status_code == 204
    assert await _me(thief) == 401  # closed: T1's copied-cookie limitation


async def test_sign_out_everywhere_revokes_every_session(mount: Mount, clients: Clients) -> None:
    mount()
    first, second = await clients.login("ann"), await clients.login("ann")
    bob = await clients.login("bob")
    response = await first.post(f"{API}/auth/sign-out-everywhere", headers=_headers(first))
    assert response.status_code == 204
    assert [await _me(first), await _me(second), await _me(bob)] == [401, 401, 200]


async def test_own_password_change_keeps_only_a_new_session(mount: Mount, clients: Clients) -> None:
    mount()
    here, other = await clients.login("ann"), await clients.login("ann")
    thief = await _copy(clients, here)
    response = await here.post(
        f"{API}/auth/password",
        json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
        headers=_headers(here),
    )
    assert response.status_code == 204, response.text
    assert [await _me(here), await _me(other), await _me(thief)] == [200, 401, 401]
    assert (await here.post(f"{API}/auth/logout", headers=_headers(here))).status_code == 204


async def test_setting_another_accounts_password_revokes_its_sessions(
    mount: Mount, clients: Clients
) -> None:
    mount()
    ann, bob = await clients.login("ann"), await clients.login("bob")
    response = await ann.post(
        f"{API}/models/staff/items/2/password",
        json={"new_password": NEW_PASSWORD},
        headers=_headers(ann),
    )
    assert response.status_code == 204, response.text
    assert [await _me(ann), await _me(bob)] == [200, 401]


async def test_changes_outside_the_admin_end_sessions_on_the_next_request(
    mount: Mount, clients: Clients, engine: AsyncEngine
) -> None:
    """A CLI `changepassword` or a deactivation changes auth_version."""
    mount()
    ann, bob = await clients.login("ann"), await clients.login("bob")
    async with AsyncSession(engine) as session:
        await session.execute(
            update(Staff).where(Staff.id == 1).values(password_hash=hash_password(NEW_PASSWORD))
        )
        await session.execute(update(Staff).where(Staff.id == 2).values(is_active=False))
        await session.commit()
    assert [await _me(ann), await _me(bob)] == [401, 401]


async def test_login_never_reuses_a_presented_token(mount: Mount, clients: Clients) -> None:
    """Session fixation (B8): signing in revokes the session the browser presented."""
    mount()
    ann = await clients.login("ann")
    planted = await _copy(clients, ann)  # the attacker keeps this copy
    victim = await _copy(clients, ann)
    await clients.login("bob", http=victim)
    assert victim.cookies["faststudio_session"] != planted.cookies["faststudio_session"]
    assert await _me(planted) == 401
    assert await _me(victim) == 200


# --------------------------------------------------------------------------- cookies


async def test_cookies_of_the_other_mode_are_refused(
    mount: Mount, clients: Clients, secret_key: str
) -> None:
    mount()
    stateless, _ = SessionManager(secret_key, max_age=3600).issue(user_id="1", auth_version="x")
    http = await clients.new()
    http.cookies.set("faststudio_session", stateless)
    assert await _me(http) == 401
    store_value, _token = StoreTokens(secret_key).new()
    assert SessionManager(secret_key, max_age=3600).load(store_value) is None


async def test_the_cookie_carries_only_a_signed_token(mount: Mount, clients: Clients) -> None:
    mount()
    ann = await clients.login("ann")
    value = ann.cookies["faststudio_session"]
    assert "ann" not in value
    assert value.count(".") == 1  # payload.signature, the payload being the token


# --------------------------------------------------------------------------- resolution


async def test_assets_and_the_spa_never_look_up_the_session(mount: Mount, clients: Clients) -> None:
    store = CountingStore()
    mount(store)
    ann = await clients.login("ann")
    before = store.gets
    await ann.get("/admin/")
    await ann.get("/admin/assets/app.js")
    await ann.get("/admin/models/staff")
    assert store.gets == before
    await ann.get(f"{API}/auth/me")
    assert store.gets == before + 1  # once, though both CSRF and current_user need it


async def test_loading_the_spa_keeps_the_session_bound_csrf_token(
    mount: Mount, clients: Clients
) -> None:
    mount()
    ann = await clients.login("ann")
    token = ann.cookies["faststudio_csrftoken"]
    page = await ann.get("/admin/")
    assert "faststudio_csrftoken" not in page.headers.get("set-cookie", "")
    assert ann.cookies["faststudio_csrftoken"] == token
    response = await ann.patch(
        f"{API}/models/staff/items/2", json={"username": "bobby"}, headers=_headers(ann)
    )
    assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- outages


async def test_an_unreachable_store_answers_503(mount: Mount, clients: Clients) -> None:
    store = CountingStore()
    mount(store)
    ann = await clients.login("ann")
    other = await clients.new()
    store.down = True
    response = await ann.get(f"{API}/auth/me")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert "10.0.0.1" not in response.text
    write = await ann.patch(
        f"{API}/models/staff/items/2", json={"username": "x"}, headers=_headers(ann)
    )
    assert write.status_code == 503
    login = await other.post(
        f"{API}/auth/login",
        json={"username": "bob", "password": PASSWORD},
        headers=_headers(other),
    )
    assert login.status_code == 503
    assert (await ann.get("/admin/")).status_code == 200  # the SPA itself still loads


async def test_logout_during_an_outage_clears_the_cookies_and_says_503(
    mount: Mount, clients: Clients
) -> None:
    store = CountingStore()
    mount(store)
    ann = await clients.login("ann")
    store.down = True
    response = await ann.post(f"{API}/auth/logout", headers=_headers(ann))
    assert response.status_code == 503
    cookies = response.headers.get_list("set-cookie")
    assert any(c.startswith("faststudio_session=;") for c in cookies)
    store.down = False


# --------------------------------------------------------------------------- configuration


def test_the_store_must_implement_the_protocol(
    app: FastAPI, engine: AsyncEngine, secret_key: str
) -> None:
    bad: list[Any] = [object(), InMemorySessionStore, "store"]
    for store in bad:
        with pytest.raises(ConfigurationError, match="session_store"):
            Admin(
                app,
                engine=engine,
                auth_backend=ModelUserBackend(Staff),
                secret_key=secret_key,
                session_store=store,
            )


# --------------------------------------------------------------------------- expiry


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now


class TouchCounting(InMemorySessionStore):
    def __init__(self, clock: Clock) -> None:
        super().__init__(clock=clock)
        self.touches = 0

    async def touch(self, token_hash: str, seen: int) -> None:
        self.touches += 1
        await super().touch(token_hash, seen)


def _store_admin(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    store: Any,
    clock: Clock,
) -> Admin:
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(Staff),
        secret_key=secret_key,
        session_store=store,
        session_max_age=3600,
        session_idle_timeout=600,
    )
    admin._sub_app.state.faststudio.sessions._clock = clock
    return admin


async def test_idle_and_absolute_expiry_are_checked_by_core(
    app: FastAPI, engine: AsyncEngine, secret_key: str, clients: Clients
) -> None:
    clock = Clock()
    # A store that never expires anything itself: core must re-check (ADR-0017 §5).
    store = TouchCounting(Clock())
    _store_admin(app, engine, secret_key, store, clock)
    ann = await clients.login("ann")
    cookie = ann.cookies["faststudio_session"]
    for _ in range(5):  # activity within the refresh window is recorded once
        clock.now += 60
        assert await _me(ann) == 200
    assert store.touches == 1
    assert ann.cookies["faststudio_session"] == cookie  # the cookie never changes
    clock.now += 601
    assert await _me(ann) == 401  # idle
    assert len(store) == 0  # and revoked
    bob = await clients.login("bob")
    for _ in range(23):  # 3450 s of steady activity
        clock.now += 150
        assert await _me(bob) == 200
    clock.now += 150
    assert await _me(bob) == 401  # 3600 s: past session_max_age, however active


class SeenRecording(InMemorySessionStore):
    def __init__(self, clock: Clock) -> None:
        super().__init__(clock=clock)
        self.seen: list[int] = []

    async def touch(self, token_hash: str, seen: int) -> None:
        self.seen.append(seen)
        await super().touch(token_hash, seen)


async def test_store_activity_is_recorded_at_the_validation_time(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    clients: Clients,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = Clock()
    store = SeenRecording(Clock())
    admin = _store_admin(app, engine, secret_key, store, clock)
    ann = await clients.login("ann")
    backend = admin._sub_app.state.faststudio.auth_backend
    original = backend.get_user

    async def slow(request: object, user_id: str) -> object:  # a slow user lookup
        user = await original(request, user_id)
        clock.now += 120
        return user

    monkeypatch.setattr(backend, "get_user", slow)
    clock.now += 149  # the refresh window (idle 600 s / 4) is not reached
    assert await _me(ann) == 200
    assert store.seen == []  # the lookup's 120 s do not make it due
    clock.now += 31  # 300 s since sign-in by the time of this check
    checked = int(clock.now)
    assert await _me(ann) == 200
    assert store.seen == [checked]
    clock.now = checked + 601
    assert await _me(ann) == 401  # idle from the validation time


async def test_without_a_store_the_cookie_is_the_v0_2_cookie(
    app: FastAPI, engine: AsyncEngine, secret_key: str, clients: Clients
) -> None:
    """The 0.2 layout and salt, so existing sessions survive an upgrade."""
    import hashlib  # noqa: PLC0415

    from itsdangerous import URLSafeSerializer  # noqa: PLC0415

    Admin(app, engine=engine, auth_backend=ModelUserBackend(Staff), secret_key=secret_key)
    ann = await clients.login("ann")
    items = URLSafeSerializer(
        secret_key, salt="faststudio.session", signer_kwargs={"digest_method": hashlib.sha256}
    ).loads(ann.cookies["faststudio_session"])
    assert isinstance(items, list)
    assert len(items) == 4  # [user id, auth_version, session id, issued at]
    assert items[0] == "1"


async def test_a_failed_revoke_on_logout_answers_503_and_clears_cookies(
    mount: Mount, clients: Clients
) -> None:
    store = CountingStore()
    mount(store)
    ann = await clients.login("ann")
    store.revoke_down = True
    response = await ann.post(f"{API}/auth/logout", headers=_headers(ann))
    assert response.status_code == 503
    assert any(
        c.startswith("faststudio_session=;") for c in response.headers.get_list("set-cookie")
    )
    store.revoke_down = False


async def test_writes_with_an_ended_or_unbound_session_are_refused(
    mount: Mount, clients: Clients
) -> None:
    mount()
    ann = await clients.login("ann")
    thief = await _copy(clients, ann)
    assert (await ann.post(f"{API}/auth/logout", headers=_headers(ann))).status_code == 204
    ended = await thief.patch(
        f"{API}/models/staff/items/2", json={"username": "x"}, headers=_headers(thief)
    )
    assert ended.status_code == 401  # not a CSRF failure: the UI can tell
    assert any(c.startswith("faststudio_session=;") for c in ended.headers.get_list("set-cookie"))
    bob = await clients.login("bob")
    forged = await bob.patch(
        f"{API}/models/staff/items/2", json={"username": "x"}, headers={"origin": ORIGIN}
    )
    assert forged.status_code == 403
    assert forged.json()["error"]["code"] == "csrf_failed"


def test_an_in_memory_store_warns_under_several_workers(
    app: FastAPI,
    engine: AsyncEngine,
    secret_key: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr("multiprocessing.parent_process", object)
    Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(Staff),
        secret_key=secret_key,
        session_store=InMemorySessionStore(),
    )
    assert "several workers" in caplog.text


async def test_tightened_limits_apply_to_existing_sessions(
    app: FastAPI, engine: AsyncEngine, secret_key: str, clients: Clients
) -> None:
    clock = Clock()
    store = InMemorySessionStore(clock=clock)
    admin = _store_admin(app, engine, secret_key, store, clock)
    sessions = admin._sub_app.state.faststudio.sessions
    ann = await clients.login("ann")
    sessions.max_age = 1800  # lowered after sign-in (a restart with a new setting)
    clock.now += 1800
    assert await _me(ann) == 401
    bob = await clients.login("bob")
    sessions.idle_timeout = 60  # tighter than the 600 s stored at sign-in
    clock.now += 61
    assert await _me(bob) == 401


class RevokeDown(CountingStore):
    async def revoke_account(self, account_id: str, *, keep: str | None = None) -> None:
        msg = "store is down"
        raise StoreUnavailable(msg)


async def test_changes_committed_before_a_store_outage_still_end_sessions(
    mount: Mount, clients: Clients
) -> None:
    mount(RevokeDown())
    ann, other = await clients.login("ann"), await clients.login("ann")
    response = await ann.post(f"{API}/auth/sign-out-everywhere", headers=_headers(ann))
    assert response.status_code == 204  # the rotation was committed
    assert any(
        c.startswith("faststudio_session=;") for c in response.headers.get_list("set-cookie")
    )
    assert await _me(other) == 401  # through auth_version
    bob = await clients.login("bob")
    admin = await clients.login("ann")
    response = await admin.post(
        f"{API}/models/staff/items/2/password",
        json={"new_password": NEW_PASSWORD},
        headers=_headers(admin),
    )
    assert response.status_code == 204
    assert await _me(bob) == 401


async def test_logout_never_depends_on_the_user_backend(
    mount: Mount, clients: Clients, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = CountingStore()
    mount(store)
    ann = await clients.login("ann")
    thief = await _copy(clients, ann)

    async def broken(self: object, request: object, user_id: str) -> None:
        msg = "user database down"
        raise RuntimeError(msg)

    monkeypatch.setattr(ModelUserBackend, "get_user", broken)
    response = await ann.post(f"{API}/auth/logout", headers=_headers(ann))
    assert response.status_code == 204
    monkeypatch.undo()
    assert await _me(thief) == 401  # revoked


async def test_csrf_tokens_must_be_bound_to_this_session(
    mount: Mount, clients: Clients, secret_key: str
) -> None:
    from faststudio.auth.csrf import CsrfTokens  # noqa: PLC0415

    mount()
    ann, other = await clients.login("ann"), await clients.login("ann")
    csrf = CsrfTokens(secret_key)
    for token in (csrf.issue(session_id=None), other.cookies["faststudio_csrftoken"]):
        ann.cookies.set("faststudio_csrftoken", token, domain="testserver.local", path="/admin")
        response = await ann.patch(
            f"{API}/models/staff/items/2",
            json={"username": "x"},
            headers={"x-faststudio-csrf": token, "origin": ORIGIN},
        )
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "csrf_failed"


async def test_copied_cookies_fail_on_every_kind_of_route_after_logout(
    mount: Mount, clients: Clients
) -> None:
    mount()
    ann = await clients.login("ann")
    thief = await _copy(clients, ann)
    assert (await ann.post(f"{API}/auth/logout", headers=_headers(ann))).status_code == 204
    statuses = [
        (await thief.get(f"{API}/meta")).status_code,
        (await thief.get(f"{API}/models/staff/items")).status_code,
        (
            await thief.post(
                f"{API}/auth/password",
                json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
                headers=_headers(thief),
            )
        ).status_code,
        (await thief.post(f"{API}/auth/sign-out-everywhere", headers=_headers(thief))).status_code,
    ]
    assert statuses == [401, 401, 401, 401]


async def test_a_store_cookie_is_refused_without_a_store(
    app: FastAPI, engine: AsyncEngine, secret_key: str, clients: Clients
) -> None:
    Admin(app, engine=engine, auth_backend=ModelUserBackend(Staff), secret_key=secret_key)
    value, _token = StoreTokens(secret_key).new()
    http = await clients.new()
    http.cookies.set("faststudio_session", value, domain="testserver.local", path="/admin")
    assert await _me(http) == 401
