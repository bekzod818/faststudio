"""Rate limits for writes and exports (ADR-0031 §3, #137; threat model T2, T15).

`Admin(write_rate_limiter=, export_rate_limiter=)`: off by default; when set,
every write route and the export route count one hit per authenticated,
CSRF-checked request before any of the route's own database work.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import AsyncExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import APIRoute
from sqlalchemy import String, event, func, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from starlette.requests import Request

from faststudio import (
    Admin,
    ConfigurationError,
    InMemoryRateLimiter,
    ModelAdmin,
    ModelUserBackend,
    RateLimitDecision,
    RateLimiterUnavailable,
)
from faststudio.actions import action
from faststudio.storage import LocalStorage, Upload
from tests.factories.models import AdminUser, Base
from tests.integration.security._accounts import HASH, ORIGIN, PASSWORD

API = "/admin/api/v1"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40
SEEDED = 20


class LimitBase(DeclarativeBase):
    pass


class Gizmo(LimitBase):
    __tablename__ = "wl_gizmos"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(40))
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)


@action(label="Rename", permission="edit")
async def rename(request: Request, session: AsyncSession, objects: Sequence[Gizmo]) -> None:
    del request, session
    for gizmo in objects:
        gizmo.name = "renamed"


class GizmoAdmin(ModelAdmin, model=Gizmo):
    identity = "gizmos"
    list_display = ("id", "name", "photo")
    can_export = True
    export_fields = ("id", "name")
    actions = ("delete_selected", rename)
    uploads = {"photo": Upload(kind="image", max_bytes=1024)}  # noqa: RUF012


class AdminUserAdmin(ModelAdmin, model=AdminUser):
    identity = "admin_users"
    list_display = ("id", "username")
    exclude = ("password_hash",)


class Limiter:
    """Records the keys it is asked about; `down` fails like an unreachable Redis."""

    def __init__(self, *, down: bool = False) -> None:
        self.down = down
        self.hits: list[str] = []

    async def hit(self, key: str) -> RateLimitDecision:
        if self.down:
            msg = "redis at 10.0.0.7:6379 refused"
            raise RateLimiterUnavailable(msg)
        self.hits.append(key)
        return RateLimitDecision(allowed=True)

    async def reset(self, key: str) -> None:
        del key


@pytest.fixture
async def db(tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/limits.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=[Base.metadata.tables["admin_users"]])
        await conn.run_sync(LimitBase.metadata.create_all)
    async with async_sessionmaker(engine)() as session:
        session.add_all(
            [
                AdminUser(id=1, username="alice", password_hash=HASH, is_admin=True),
                AdminUser(id=2, username="bob", password_hash=HASH, is_admin=True),
            ]
        )
        session.add_all(Gizmo(id=i, name=f"g{i}") for i in range(1, SEEDED + 1))
        await session.commit()
    yield engine
    await engine.dispose()


Mount = Callable[..., Admin]


@pytest.fixture
def mount(app: FastAPI, db: AsyncEngine, secret_key: str, tmp_path: Path) -> Mount:
    def _mount(**options: Any) -> Admin:
        files = tmp_path / "files"
        files.mkdir(exist_ok=True)
        admin = Admin(
            app,
            engine=db,
            auth_backend=ModelUserBackend(AdminUser, password_endpoints=True),
            secret_key=secret_key,
            storage=LocalStorage(files),
            **options,
        )
        admin.register(AdminUserAdmin)
        admin.register(GizmoAdmin)
        return admin

    return _mount


class Client:
    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    def headers(self, *, csrf: bool = True) -> dict[str, str]:
        token = self.http.cookies.get("faststudio_csrftoken")
        return (
            {"x-faststudio-csrf": token, "origin": ORIGIN} if csrf and token else {"origin": ORIGIN}
        )


Open = Callable[..., Awaitable[Client]]


@pytest.fixture
async def open_client(app: FastAPI) -> AsyncIterator[Open]:
    """A client (signed in as alice unless `sign_in=False`), from `client=(host, port)`."""
    async with AsyncExitStack() as stack:

        async def _open(*, sign_in: bool = True, client: tuple[str, int] | None = None) -> Client:
            transport = (
                httpx.ASGITransport(app)
                if client is None
                else httpx.ASGITransport(app, client=client)
            )
            http = await stack.enter_async_context(
                httpx.AsyncClient(transport=transport, base_url=ORIGIN)
            )
            await http.get(f"{API}/auth/me")
            if sign_in:
                response = await http.post(
                    f"{API}/auth/login",
                    json={"username": "alice", "password": PASSWORD},
                    headers={
                        "x-faststudio-csrf": http.cookies["faststudio_csrftoken"],
                        "origin": ORIGIN,
                    },
                )
                assert response.status_code == 200, response.text
            return Client(http)

        yield _open


# --------------------------------------------------------------------------- the routes


@dataclass(frozen=True)
class Call:
    """One limited route: `send(client, n, csrf)` makes the n-th (1-based) request."""

    name: str
    limiter: str
    ok: int
    send: Callable[[Client, int, bool], Awaitable[httpx.Response]]


async def _create(c: Client, n: int, csrf: bool) -> httpx.Response:
    body = {"id": 100 + n, "name": f"new {n}"}
    return await c.http.post(f"{API}/models/gizmos/items", json=body, headers=c.headers(csrf=csrf))


async def _update(c: Client, n: int, csrf: bool) -> httpx.Response:
    url = f"{API}/models/gizmos/items/1"
    return await c.http.patch(url, json={"name": f"v{n}"}, headers=c.headers(csrf=csrf))


async def _delete(c: Client, n: int, csrf: bool) -> httpx.Response:
    return await c.http.delete(f"{API}/models/gizmos/items/{n}", headers=c.headers(csrf=csrf))


async def _rename(c: Client, n: int, csrf: bool) -> httpx.Response:
    url = f"{API}/models/gizmos/actions/rename"
    return await c.http.post(url, json={"pks": [str(n)]}, headers=c.headers(csrf=csrf))


async def _delete_selected(c: Client, n: int, csrf: bool) -> httpx.Response:
    url = f"{API}/models/gizmos/actions/delete_selected"
    return await c.http.post(url, json={"pks": [str(n)]}, headers=c.headers(csrf=csrf))


async def _upload(c: Client, n: int, csrf: bool) -> httpx.Response:
    headers = {
        **c.headers(csrf=csrf),
        "content-type": "image/png",
        "x-faststudio-filename": "a.png",
    }
    del n
    return await c.http.post(
        f"{API}/models/gizmos/fields/photo/upload", content=PNG, headers=headers
    )


async def _set_password(c: Client, n: int, csrf: bool) -> httpx.Response:
    url = f"{API}/models/admin_users/items/2/password"
    body = {"new_password": f"a brand new passphrase {n}"}
    return await c.http.post(url, json=body, headers=c.headers(csrf=csrf))


async def _export(c: Client, n: int, csrf: bool) -> httpx.Response:
    del n, csrf  # a GET: no CSRF check
    return await c.http.get(f"{API}/models/gizmos/export", params={"format": "csv"})


WRITES = [
    Call("create", "write_rate_limiter", 201, _create),
    Call("update", "write_rate_limiter", 200, _update),
    Call("delete", "write_rate_limiter", 204, _delete),
    Call("action", "write_rate_limiter", 200, _rename),
    Call("delete_selected", "write_rate_limiter", 200, _delete_selected),
    Call("upload", "write_rate_limiter", 201, _upload),
    Call("set_password", "write_rate_limiter", 204, _set_password),
]
EXPORT = Call("export", "export_rate_limiter", 200, _export)
CALLS = [*WRITES, EXPORT]


class Statements:
    """SQL statements the engine runs while `recording`."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.seen: list[str] = []

    def __enter__(self) -> Statements:
        event.listen(self.engine.sync_engine, "before_cursor_execute", self._record)
        return self

    def __exit__(self, *exc: object) -> None:
        event.remove(self.engine.sync_engine, "before_cursor_execute", self._record)

    def _record(self, *args: object) -> None:
        self.seen.append(str(args[2]))


async def _gizmos(db: AsyncEngine) -> int:
    async with AsyncSession(db) as session:
        return (await session.execute(select(func.count()).select_from(Gizmo))).scalar_one()


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c.name)
async def test_each_route_answers_429_with_retry_after_once_its_budget_is_spent(
    mount: Mount, open_client: Open, db: AsyncEngine, call: Call
) -> None:
    mount(**{call.limiter: InMemoryRateLimiter(max_attempts=2, window_seconds=60)})
    client = await open_client()
    for n in (1, 2):
        response = await call.send(client, n, True)
        assert response.status_code == call.ok, response.text
    before = await _gizmos(db)
    with Statements(db) as statements:
        refused = await call.send(client, 3, True)
    assert refused.status_code == 429
    assert refused.json()["error"]["code"] == "rate_limited"
    assert refused.json()["error"]["message"] == "Too many requests."
    assert 1 <= int(refused.headers["retry-after"]) <= 60
    # Only the session's user lookup ran: none of the route's own work.
    assert len(statements.seen) == 1
    assert "FROM admin_users" in statements.seen[0]
    assert await _gizmos(db) == before


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c.name)
async def test_an_unavailable_limiter_fails_closed(
    mount: Mount,
    open_client: Open,
    db: AsyncEngine,
    call: Call,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mount(**{call.limiter: Limiter(down=True)})
    client = await open_client()
    before = await _gizmos(db)
    with Statements(db) as statements:
        response = await call.send(client, 1, True)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"
    assert "retry-after" not in response.headers
    assert "10.0.0.7" not in response.text
    assert "10.0.0.7" not in caplog.text
    assert len(statements.seen) == 1  # the session's user lookup only
    assert await _gizmos(db) == before


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c.name)
async def test_each_request_counts_once_under_its_own_key(
    mount: Mount, open_client: Open, call: Call
) -> None:
    limiter = Limiter()
    mount(**{call.limiter: limiter})
    client = await open_client()
    assert (await call.send(client, 1, True)).status_code == call.ok
    prefix = "export" if call is EXPORT else "write"
    assert limiter.hits == [f"{prefix}:127.0.0.1/32"]


async def test_without_limiters_nothing_changes(mount: Mount, open_client: Open) -> None:
    """Off by default: many writes and exports, no 429 and no limiter."""
    admin = mount()
    context = admin._sub_app.state.faststudio
    assert context.write_rate_limiter is None
    assert context.export_rate_limiter is None
    client = await open_client()
    for n in range(1, 13):
        assert (await _update(client, n, True)).status_code == 200
        assert (await _export(client, n, True)).status_code == 200


async def test_writes_share_one_budget_apart_from_exports(mount: Mount, open_client: Open) -> None:
    shared = InMemoryRateLimiter(max_attempts=3, window_seconds=60)
    mount(write_rate_limiter=shared, export_rate_limiter=shared)
    client = await open_client()
    assert (await _create(client, 1, True)).status_code == 201
    assert (await _update(client, 2, True)).status_code == 200
    assert (await _rename(client, 3, True)).status_code == 200
    assert (await _delete(client, 4, True)).status_code == 429  # one budget for every write
    assert (await _upload(client, 5, True)).status_code == 429
    for n in range(3):  # exports have their own key, even on the same limiter
        assert (await _export(client, n, True)).status_code == 200
    assert (await _export(client, 3, True)).status_code == 429
    # Reads are never counted.
    assert (await client.http.get(f"{API}/models/gizmos/items")).status_code == 200


async def test_sign_in_password_changes_and_logout_are_not_counted(
    mount: Mount, open_client: Open
) -> None:
    writes, exports = Limiter(), Limiter()
    mount(write_rate_limiter=writes, export_rate_limiter=exports)
    client = await open_client()
    changed = await client.http.post(
        f"{API}/auth/password",
        json={"current_password": PASSWORD, "new_password": "a brand new passphrase 7"},
        headers=client.headers(),
    )
    assert changed.status_code == 204
    logout = await client.http.post(f"{API}/auth/logout", headers=client.headers())
    assert logout.status_code == 204
    assert writes.hits == exports.hits == []


@pytest.mark.parametrize("call", CALLS, ids=lambda c: c.name)
async def test_unauthenticated_requests_do_not_use_the_budget(
    mount: Mount, open_client: Open, call: Call
) -> None:
    limiter = Limiter()
    mount(**{call.limiter: limiter})
    anonymous = await open_client(sign_in=False)
    response = await call.send(anonymous, 1, True)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"
    assert limiter.hits == []


@pytest.mark.parametrize("call", WRITES, ids=lambda c: c.name)
async def test_requests_failing_csrf_do_not_use_the_budget(
    mount: Mount, open_client: Open, call: Call
) -> None:
    limiter = Limiter()
    mount(write_rate_limiter=limiter)
    client = await open_client()
    response = await call.send(client, 1, False)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"
    assert limiter.hits == []


async def test_an_ended_session_does_not_use_the_budget(mount: Mount, open_client: Open) -> None:
    limiter = Limiter()
    mount(write_rate_limiter=limiter)
    client = await open_client()
    client.http.cookies.set(
        "faststudio_session", "tampered", domain="testserver.local", path="/admin"
    )
    response = await _create(client, 1, True)
    assert response.status_code == 401
    assert limiter.hits == []


@pytest.mark.parametrize(
    ("client", "key"),
    [
        (("::ffff:198.51.100.7", 4000), "write:198.51.100.7/32"),
        (("2001:db8:5:6:7::8", 4000), "write:2001:db8:5:6::/64"),
        (("fe80::1%eth0", 4000), "write:fe80::/64"),
        (("testclient", 4000), "write:testclient"),
    ],
    ids=["ipv4-mapped", "ipv6", "zone-id", "not-an-address"],
)
async def test_the_key_is_the_normalized_client(
    mount: Mount, open_client: Open, client: tuple[str, int], key: str
) -> None:
    limiter = Limiter()
    mount(write_rate_limiter=limiter)
    signed_in = await open_client(client=client)
    assert (await _update(signed_in, 1, True)).status_code == 200
    assert limiter.hits == [key]


async def test_a_mapped_address_and_its_ipv4_share_one_budget(
    mount: Mount, open_client: Open
) -> None:
    mount(write_rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60))
    mapped = await open_client(client=("::ffff:198.51.100.7", 4000))
    plain = await open_client(client=("198.51.100.7", 4001))
    other = await open_client(client=("198.51.100.8", 4002))
    assert (await _update(mapped, 1, True)).status_code == 200
    assert (await _update(plain, 2, True)).status_code == 200
    assert (await _update(mapped, 3, True)).status_code == 429
    assert (await _update(other, 4, True)).status_code == 200  # its own budget


async def test_one_ipv6_64_shares_one_budget(mount: Mount, open_client: Open) -> None:
    mount(write_rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60))
    first = await open_client(client=("2001:db8:5:6::1", 4000))
    second = await open_client(client=("2001:db8:5:6:ffff::2", 4001))
    elsewhere = await open_client(client=("2001:db8:5:7::1", 4002))
    assert (await _update(first, 1, True)).status_code == 200
    assert (await _update(second, 2, True)).status_code == 200
    assert (await _update(first, 3, True)).status_code == 429
    assert (await _update(elsewhere, 4, True)).status_code == 200


@pytest.mark.parametrize("name", ["write_rate_limiter", "export_rate_limiter"])
def test_the_limiters_are_validated(mount: Mount, name: str) -> None:
    bad: list[Any] = [object(), InMemoryRateLimiter, "limiter", 5]
    for limiter in bad:
        with pytest.raises(ConfigurationError, match=f"{name} must implement RateLimiter"):
            mount(**{name: limiter})


def test_a_valid_limiter_is_kept(mount: Mount) -> None:
    writes, exports = Limiter(), InMemoryRateLimiter()
    context = mount(write_rate_limiter=writes, export_rate_limiter=exports)._sub_app.state
    assert context.faststudio.write_rate_limiter is writes
    assert context.faststudio.export_rate_limiter is exports


# --------------------------------------------------------------------------- route coverage


def _all_routes(routes: list[Any]) -> list[Any]:
    """Flatten routers included with `include_router` (FastAPI may nest them)."""
    flat: list[Any] = []
    for route in routes:
        nested = getattr(route, "original_router", None)
        flat.extend(_all_routes(list(nested.routes)) if nested is not None else [route])
    return flat


def _depends_on(dependant: Any, target: object) -> bool:
    return any(d.call is target or _depends_on(d, target) for d in dependant.dependencies)


UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}
#: Unsafe routes that are not writes of records: sign-in and password changes
#: keep their own limiters; logout and sign-out-everywhere end sessions.
NOT_WRITES = {
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/auth/password",
    "/api/v1/auth/sign-out-everywhere",
}
EXPORT_PATH = "/api/v1/models/{identity}/export"
LIMITED_WRITES = {
    ("POST", "/api/v1/models/{identity}/items"),
    ("PATCH", "/api/v1/models/{identity}/items/{pk}"),
    ("DELETE", "/api/v1/models/{identity}/items/{pk}"),
    ("POST", "/api/v1/models/{identity}/actions/{name}"),
    ("POST", "/api/v1/models/{identity}/fields/{field}/upload"),
    ("POST", "/api/v1/models/{identity}/items/{pk}/password"),
}


def test_every_write_route_and_only_those_count_against_a_limit(mount: Mount) -> None:
    """A new write route cannot forget the limit: every unsafe model route has it.

    The check sits right after authentication and before the permissions are
    resolved (the first database work of a model route).
    """
    from faststudio.api._authz import resolve_permissions  # noqa: PLC0415
    from faststudio.api._limits import export_limit, write_limit  # noqa: PLC0415
    from faststudio.api.auth import current_user  # noqa: PLC0415

    limited: set[tuple[str, str]] = set()
    exported: list[str] = []
    for route in _all_routes(mount()._sub_app.routes):
        if not isinstance(route, APIRoute):
            continue
        calls = [d.call for d in route.dependant.dependencies]
        methods = (route.methods or set()) & UNSAFE
        if methods and route.path not in NOT_WRITES:
            assert calls[:3] == [current_user, write_limit, resolve_permissions], route.path
            assert not _depends_on(route.dependant, export_limit), route.path
            limited.update((m, route.path) for m in methods)
        elif route.path == EXPORT_PATH:
            assert calls[:3] == [current_user, export_limit, resolve_permissions]
            assert not _depends_on(route.dependant, write_limit)
            exported.append(route.path)
        else:
            assert not _depends_on(route.dependant, write_limit), route.path
            assert not _depends_on(route.dependant, export_limit), route.path
    assert limited == LIMITED_WRITES
    assert exported == [EXPORT_PATH]
