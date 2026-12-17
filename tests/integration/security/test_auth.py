"""Login, sessions, CSRF and rate limiting over HTTP (threat model T1-T3)."""

from __future__ import annotations

import re
from dataclasses import replace
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from starlette.routing import Mount

from faststudio import (
    Admin,
    AuthenticatedUser,
    InMemoryRateLimiter,
    ModelUserBackend,
    hash_password,
)
from faststudio.api._paths import LOGIN_PATH
from faststudio.auth.capabilities import BackendCapabilities
from faststudio.security.rate_limit import CLIENT_MAX_ATTEMPTS
from faststudio.theme import Theme
from tests._theme_files import PNG
from tests.factories.models import AdminUser
from tests.integration.security._accounts import AuthAdminFactory

CSRF_COOKIE = "faststudio_csrftoken"
SESSION_COOKIE = "faststudio_session"
CSRF_HEADER = "X-FastStudio-CSRF"
LOGIN = f"/admin{LOGIN_PATH}"
LOGOUT = "/admin/api/v1/auth/logout"
ME = "/admin/api/v1/auth/me"
PASSWORD = "/admin/api/v1/auth/password"
INVALID = {
    "error": {
        "code": "invalid_credentials",
        "message": "Invalid username or password.",
        "details": None,
    }
}


@pytest.fixture
def admin(make_auth_admin: AuthAdminFactory) -> Admin:
    result: Admin = make_auth_admin()
    return result


async def _csrf(client: httpx.AsyncClient) -> str:
    """Load the SPA shell like a browser would and return the CSRF cookie value."""
    await client.get("/admin/")
    token = client.cookies.get(CSRF_COOKIE)
    assert token
    return token


async def _login(
    client: httpx.AsyncClient, username: str = "admin", password: str = "pw-admin"
) -> httpx.Response:
    token = await _csrf(client)
    return await client.post(
        LOGIN, json={"username": username, "password": password}, headers={CSRF_HEADER: token}
    )


def _replace_cookie(client: httpx.AsyncClient, name: str, value: str) -> None:
    """Overwrite a cookie the way a browser would (same domain and path)."""
    domain, path = "testserver.local", "/admin"
    for cookie in client.cookies.jar:
        if cookie.name == name:
            domain, path = cookie.domain, cookie.path
    client.cookies.delete(name)
    client.cookies.set(name, value, domain=domain, path=path)


def _set_cookies(response: httpx.Response) -> dict[str, SimpleCookie]:
    cookies: dict[str, SimpleCookie] = {}
    for header in response.headers.get_list("set-cookie"):
        parsed = SimpleCookie()
        parsed.load(header)
        for name in parsed:
            cookies[name] = parsed
    return cookies


def _attrs(response: httpx.Response, name: str) -> str:
    header = next(h for h in response.headers.get_list("set-cookie") if h.startswith(f"{name}="))
    return header.lower()


# --------------------------------------------------------------------------- happy path


@pytest.mark.usefixtures("admin")
async def test_spa_shell_issues_csrf_cookie(https_client: httpx.AsyncClient) -> None:
    response = await https_client.get("/admin/")
    attrs = _attrs(response, CSRF_COOKIE)
    assert "secure" in attrs
    assert "samesite=lax" in attrs
    assert "path=/admin" in attrs
    assert "httponly" not in attrs  # the SPA must read it


@pytest.mark.usefixtures("admin")
async def test_login_me_logout(https_client: httpx.AsyncClient) -> None:
    anon_token = await _csrf(https_client)
    response = await https_client.post(
        LOGIN, json={"username": "admin", "password": "pw-admin"}, headers={CSRF_HEADER: anon_token}
    )
    assert response.status_code == 200
    assert response.json() == {"user": {"id": "1", "username": "admin"}}
    session_attrs = _attrs(response, SESSION_COOKIE)
    for flag in ("httponly", "secure", "samesite=lax", "path=/admin", "max-age=28800"):
        assert flag in session_attrs
    bound_token = https_client.cookies.get(CSRF_COOKIE)
    assert bound_token
    assert bound_token != anon_token  # rotated on login

    me = await https_client.get(ME)
    assert me.status_code == 200
    assert me.json() == {"user": {"id": "1", "username": "admin"}}

    out = await https_client.post(LOGOUT, headers={CSRF_HEADER: bound_token})
    assert out.status_code == 204
    assert "max-age=0" in _attrs(out, SESSION_COOKIE) or "expires=thu, 01 jan 1970" in _attrs(
        out, SESSION_COOKIE
    )
    assert https_client.cookies.get(CSRF_COOKIE) not in {None, bound_token}  # rotated again
    assert (await https_client.get(ME)).status_code == 401


# --------------------------------------------------------------------------- credentials


@pytest.mark.usefixtures("admin")
@pytest.mark.parametrize(
    ("username", "password"),
    [("admin", "wrong"), ("nobody", "pw"), ("staff", "pw-staff"), ("gone", "pw-gone")],
)
async def test_failed_logins_are_indistinguishable(
    https_client: httpx.AsyncClient, username: str, password: str
) -> None:
    response = await _login(https_client, username, password)
    assert response.status_code == 401
    assert response.json() == INVALID
    assert SESSION_COOKIE not in _set_cookies(response)


@pytest.mark.usefixtures("admin")
@pytest.mark.parametrize(
    "body",
    [
        {"username": "admin"},
        {"username": "admin", "password": "pw-admin", "is_admin": True},
        {"username": "", "password": "x"},
        {"username": "admin\nINFO forged", "password": "x"},
        {"username": "admin", "password": "SECRET-" + "x" * 2000},
    ],
)
async def test_login_body_is_validated_without_echoing_input(
    https_client: httpx.AsyncClient, body: dict[str, Any]
) -> None:
    token = await _csrf(https_client)
    response = await https_client.post(LOGIN, json=body, headers={CSRF_HEADER: token})
    assert response.status_code == 422
    assert "SECRET-" not in response.text
    assert "pw-admin" not in response.text


async def test_rate_limit(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    make_auth_admin(rate_limiter=InMemoryRateLimiter(max_attempts=3, window_seconds=60))
    for _ in range(3):
        assert (await _login(https_client, password="wrong")).status_code == 401
    blocked = await _login(https_client, password="pw-admin")  # even the right password
    assert blocked.status_code == 429
    assert blocked.json()["error"]["code"] == "rate_limited"
    assert int(blocked.headers["retry-after"]) > 0


async def test_successful_login_resets_rate_limit(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    make_auth_admin(rate_limiter=InMemoryRateLimiter(max_attempts=3, window_seconds=60))
    for _ in range(2):
        await _login(https_client, password="wrong")
    assert (await _login(https_client)).status_code == 200
    for _ in range(2):
        assert (await _login(https_client, password="wrong")).status_code == 401


async def test_rate_limit_is_per_username(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    make_auth_admin(rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60))
    for _ in range(2):
        await _login(https_client, "nobody", "x")
    assert (await _login(https_client, "nobody", "x")).status_code == 429
    assert (await _login(https_client)).status_code == 200


@pytest.mark.parametrize(
    "variant",
    ["JOSÉ", " José", "jose\u0301", "\uff4a\uff4f\uff53\uff45"],  # the last: full-width
)
async def test_spellings_one_database_may_match_share_a_bucket(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, variant: str
) -> None:
    """Case, width and accents: MySQL's default collation signs in 'José' as 'jose'."""
    make_auth_admin(rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60))
    for _ in range(2):
        await _login(https_client, "jose", "x")
    assert (await _login(https_client, variant, "x")).status_code == 429


class _LookAlikeBackend(ModelUserBackend):
    """Signs in "4dmin" as "admin": stands in for a collation look-alike that
    `rate_limit_username` does not fold (the database decides, not the key)."""

    @staticmethod
    def _collate(username: str) -> str:
        return username.replace("4", "a")

    async def authenticate(
        self, request: Request, username: str, password: str
    ) -> AuthenticatedUser | None:
        return await super().authenticate(request, self._collate(username), password)

    @property
    def faststudio_capabilities(self) -> BackendCapabilities:
        capabilities = super().faststudio_capabilities
        return replace(capabilities, accounts=_LookAlikeAccounts(capabilities.accounts))


class _LookAlikeAccounts:
    """The `accounts` capability of `_LookAlikeBackend`: the same lookup as sign-in."""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def password_validators(self) -> Any:
        return self._inner.password_validators

    def required_fields(self) -> Any:
        return self._inner.required_fields()

    async def user_inputs(self, *args: Any) -> Any:
        return await self._inner.user_inputs(*args)

    async def check_password(self, *args: Any) -> Any:
        return await self._inner.check_password(*args)

    async def set_password(self, *args: Any) -> Any:
        return await self._inner.set_password(*args)

    async def create_admin(self, *args: Any, **kwargs: Any) -> Any:
        return await self._inner.create_admin(*args, **kwargs)

    async def find_account(self, session: AsyncSession, username: str) -> str | None:
        found: str | None = await self._inner.find_account(
            session, _LookAlikeBackend._collate(username)
        )
        return found


async def test_every_spelling_of_an_account_shares_its_bucket(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    """Keyed on the matched account: look-alikes the folded key misses are caught too."""
    make_auth_admin(
        auth_backend=_LookAlikeBackend(AdminUser),
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )
    assert (await _login(https_client, "4dmin")).status_code == 200  # the look-alike signs in
    for _ in range(2):
        assert (await _login(https_client, "admin", "wrong")).status_code == 401
    # A full account bucket answers like a wrong password (no 429: that would
    # reveal that "4dmin" is an account), and the password is not checked.
    refused = await _login(https_client, "4dmin")
    assert refused.status_code == 401
    assert refused.json() == INVALID
    assert "retry-after" not in refused.headers
    # Unknown usernames keep per-username buckets only.
    for _ in range(2):  # "n4me" collates to the unknown "name": still its own bucket
        assert (await _login(https_client, "name", "x")).status_code == 401
    assert (await _login(https_client, "n4me", "x")).status_code == 401


async def test_a_full_account_bucket_takes_as_long_as_a_wrong_password(
    make_auth_admin: AuthAdminFactory,
    https_client: httpx.AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal runs a dummy verification and never checks the password."""
    backend = _LookAlikeBackend(AdminUser)
    make_auth_admin(
        auth_backend=backend,
        rate_limiter=InMemoryRateLimiter(max_attempts=1, window_seconds=60),
    )
    assert (await _login(https_client, "admin", "wrong")).status_code == 401
    dummies: list[str] = []
    authenticated: list[str] = []

    def dummy(password: str) -> bool:
        dummies.append(password)
        return False

    async def authenticate(*args: Any) -> None:
        authenticated.append("called")

    monkeypatch.setattr("faststudio.auth.passwords.dummy_verify", dummy)
    monkeypatch.setattr(backend, "authenticate", authenticate)
    assert (await _login(https_client, "4dmin", "pw-admin")).json() == INVALID
    assert dummies == ["pw-admin"]
    assert authenticated == []


async def test_a_look_alike_success_resets_the_account_bucket(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    make_auth_admin(
        auth_backend=_LookAlikeBackend(AdminUser),
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )
    assert (await _login(https_client, "admin", "wrong")).status_code == 401
    assert (await _login(https_client, "4dmin")).status_code == 200
    for _ in range(2):  # the "admin" and account buckets both start over
        assert (await _login(https_client, "admin", "wrong")).status_code == 401


async def test_account_bucket_is_per_client(
    make_auth_admin: AuthAdminFactory, app: FastAPI
) -> None:
    """Failed attempts from one address never lock the account for another."""
    make_auth_admin(
        auth_backend=_LookAlikeBackend(AdminUser),
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )

    def client(host: str) -> httpx.AsyncClient:
        transport = httpx.ASGITransport(app, client=(host, 1234))
        return httpx.AsyncClient(transport=transport, base_url="https://testserver")

    async with client("203.0.113.7") as attacker, client("198.51.100.9") as owner:
        for name in ("admin", "4dmin"):
            assert (await _login(attacker, name, "wrong")).status_code == 401
        assert (await _login(attacker, "4dmin")).status_code == 401  # even the right password
        assert (await _login(owner, "4dmin")).status_code == 200


async def test_password_changes_count_against_the_account_bucket(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    """Wrong current passwords fill the account bucket that look-alike logins share."""
    make_auth_admin(
        auth_backend=_LookAlikeBackend(AdminUser, password_endpoints=True),
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )
    assert (await _login(https_client, "4dmin")).status_code == 200
    wrong = {"current_password": "not it", "new_password": "a brand new passphrase"}
    for _ in range(2):
        token = https_client.cookies[CSRF_COOKIE]
        changed = await https_client.post(PASSWORD, json=wrong, headers={CSRF_HEADER: token})
        assert changed.status_code == 422
    https_client.cookies.clear()
    # "4dmin" has its own username bucket, but the account's bucket is full.
    assert (await _login(https_client, "4dmin")).json() == INVALID


class _NoAccountsBackend:
    """A custom backend without capabilities: only "carol" / "pw-carol" signs in."""

    async def authenticate(
        self, request: Request, username: str, password: str
    ) -> AuthenticatedUser | None:
        if (username, password) == ("carol", "pw-carol"):
            return AuthenticatedUser(id="7", username="carol", auth_version="1")
        return None

    async def get_user(self, request: Request, user_id: str) -> AuthenticatedUser | None:
        return None


async def test_backends_without_accounts_keep_the_username_bucket(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient
) -> None:
    make_auth_admin(
        auth_backend=_NoAccountsBackend(),
        rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60),
    )
    assert (await _login(https_client, "carol", "wrong")).status_code == 401
    assert (await _login(https_client, "carol", "pw-carol")).status_code == 200  # resets
    for _ in range(2):
        assert (await _login(https_client, "carol", "wrong")).status_code == 401
    assert (await _login(https_client, "Carol", "pw-carol")).status_code == 429


async def test_one_client_cannot_spray_many_usernames(
    make_auth_admin: AuthAdminFactory, app: FastAPI
) -> None:
    """Rotating usernames from one address is capped too (password spraying)."""
    make_auth_admin()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("203.0.113.7", 1234)),
        base_url="https://testserver",
    ) as attacker:
        for i in range(CLIENT_MAX_ATTEMPTS):
            assert (await _login(attacker, f"user{i}", "guess")).status_code == 401
        assert (await _login(attacker, "someone-else", "guess")).status_code == 429
        assert (await _login(attacker)).status_code == 429  # even the right password
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app, client=("198.51.100.9", 1234)),
        base_url="https://testserver",
    ) as other:
        assert (await _login(other)).status_code == 200  # other clients are unaffected


# --------------------------------------------------------------------------- sessions


@pytest.mark.parametrize("valid_first", [True, False])
async def test_repeated_session_cookie_is_rejected(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, valid_first: bool
) -> None:
    """A cookie planted by a sibling domain must not decide which session is used."""
    make_auth_admin()
    assert (await _login(https_client)).status_code == 200
    session = https_client.cookies[SESSION_COOKIE]
    planted = "planted.by.sibling"
    pair = [session, planted] if valid_first else [planted, session]
    cookie = "; ".join(f"{SESSION_COOKIE}={value}" for value in pair)
    https_client.cookies.clear()
    response = await https_client.get(ME, headers={"cookie": cookie})
    assert response.status_code == 401


async def test_repeated_cookie_is_logged_without_values(
    make_auth_admin: AuthAdminFactory,
    https_client: httpx.AsyncClient,
    caplog: pytest.LogCaptureFixture,
) -> None:
    make_auth_admin()
    cookie = f"{SESSION_COOKIE}=first-SECRET; {SESSION_COOKIE}=second-SECRET"
    with caplog.at_level("WARNING", logger="faststudio.auth"):
        await https_client.get(ME, headers={"cookie": cookie})
    assert f"Refused request cookie {SESSION_COOKIE} sent 2 times" in caplog.text
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize("valid_first", [True, False])
async def test_repeated_csrf_cookie_is_rejected(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, valid_first: bool
) -> None:
    make_auth_admin()
    token = await _csrf(https_client)
    pair = [token, "planted"] if valid_first else ["planted", token]
    cookie = "; ".join(f"{CSRF_COOKIE}={value}" for value in pair)
    https_client.cookies.clear()
    response = await https_client.post(
        LOGIN,
        json={"username": "admin", "password": "pw-admin"},
        headers={"cookie": cookie, CSRF_HEADER: token},
    )
    assert response.status_code == 403


@pytest.mark.usefixtures("admin")
async def test_requests_without_session_are_rejected(https_client: httpx.AsyncClient) -> None:
    response = await https_client.get(ME)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "not_authenticated"


@pytest.mark.usefixtures("admin")
async def test_tampered_session_is_rejected_and_cleared(https_client: httpx.AsyncClient) -> None:
    await _login(https_client)
    value = https_client.cookies.get(SESSION_COOKIE)
    assert value
    _replace_cookie(https_client, SESSION_COOKIE, value[:-3] + "AAA")
    response = await https_client.get(ME)
    assert response.status_code == 401
    assert SESSION_COOKIE in _set_cookies(response)


async def test_expired_session_is_rejected(admin: Admin, https_client: httpx.AsyncClient) -> None:
    await _login(https_client)
    sent: list[bool] = []

    async def record(request: httpx.Request) -> None:
        sent.append(SESSION_COOKIE in request.headers.get("cookie", ""))

    https_client.event_hooks["request"].append(record)
    sessions = admin._sub_app.state.faststudio.sessions
    issued = sessions.load(https_client.cookies.get(SESSION_COOKIE)).issued_at
    sessions._clock = lambda: issued + sessions.max_age - 1
    assert (await https_client.get(ME)).status_code == 200
    sessions._clock = lambda: issued + sessions.max_age + 1
    response = await https_client.get(ME)
    assert sent == [True, True]  # the browser still sends it: the server must refuse
    assert response.status_code == 401


@pytest.mark.usefixtures("admin")
async def test_password_change_revokes_sessions(
    https_client: httpx.AsyncClient, db_engine: AsyncEngine
) -> None:
    await _login(https_client)
    assert (await https_client.get(ME)).status_code == 200
    async with async_sessionmaker(db_engine)() as session:
        user = await session.get(AdminUser, 1)
        assert user is not None
        user.password_hash = hash_password("rotated")
        await session.commit()
    assert (await https_client.get(ME)).status_code == 401


@pytest.mark.usefixtures("admin")
async def test_logout_does_not_revoke_a_copied_cookie(
    https_client: httpx.AsyncClient, db_engine: AsyncEngine
) -> None:
    """Known limitation (threat model, ADR-0004): logout only clears the browser's cookie.

    A copy of the session cookie stays valid until `session_max_age`, unless the
    password or the active/admin flags change. v0.2 adds "sign out everywhere".
    """
    await _login(https_client)
    copied = https_client.cookies.get(SESSION_COOKIE)
    assert copied
    out = await https_client.post(
        LOGOUT, headers={CSRF_HEADER: https_client.cookies.get(CSRF_COOKIE) or ""}
    )
    assert out.status_code == 204
    assert (await https_client.get(ME)).status_code == 401  # this browser is signed out

    _replace_cookie(https_client, SESSION_COOKIE, copied)  # e.g. a stolen copy
    assert (await https_client.get(ME)).status_code == 200  # still valid: no server-side state

    async with async_sessionmaker(db_engine)() as session:
        user = await session.get(AdminUser, 1)
        assert user is not None
        user.password_hash = hash_password("rotated")
        await session.commit()
    assert (await https_client.get(ME)).status_code == 401  # a password change revokes it


@pytest.mark.usefixtures("admin")
@pytest.mark.parametrize("change", [{"is_active": False}, {"is_admin": False}])
async def test_deactivation_revokes_sessions(
    https_client: httpx.AsyncClient, db_engine: AsyncEngine, change: dict[str, bool]
) -> None:
    await _login(https_client)
    async with async_sessionmaker(db_engine)() as session:
        user = await session.get(AdminUser, 1)
        assert user is not None
        for key, value in change.items():
            setattr(user, key, value)
        await session.commit()
    assert (await https_client.get(ME)).status_code == 401


async def test_insecure_cookies_option(
    make_auth_admin: AuthAdminFactory, client: httpx.AsyncClient
) -> None:
    make_auth_admin(secure_cookies=False)
    response = await _login(client)
    assert response.status_code == 200
    assert "secure" not in _attrs(response, SESSION_COOKIE)
    assert (await client.get(ME)).status_code == 200


@pytest.mark.usefixtures("admin")
async def test_cookie_path_follows_proxy_prefix(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app, root_path="/proxy")
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as proxied:
        response = await proxied.get("/proxy/admin/")
        assert "path=/proxy/admin" in _attrs(response, CSRF_COOKIE)


# --------------------------------------------------------------------------- CSRF


@pytest.mark.usefixtures("admin")
@pytest.mark.parametrize("variant", ["missing", "mismatch", "forged", "cookie-only"])
async def test_login_requires_valid_csrf(https_client: httpx.AsyncClient, variant: str) -> None:
    token = await _csrf(https_client)
    headers: dict[str, str] = {}
    if variant == "mismatch":
        headers[CSRF_HEADER] = token[:-1] + ("A" if token[-1] != "A" else "B")
    elif variant == "forged":
        forged = "forgednonce.forgedmac"
        _replace_cookie(https_client, CSRF_COOKIE, forged)
        headers[CSRF_HEADER] = forged
    elif variant == "cookie-only":
        https_client.cookies.delete(CSRF_COOKIE)
        headers[CSRF_HEADER] = token
    response = await https_client.post(
        LOGIN, json={"username": "admin", "password": "pw-admin"}, headers=headers
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "csrf_failed"
    assert SESSION_COOKIE not in _set_cookies(response)


@pytest.mark.usefixtures("admin")
async def test_anonymous_token_rejected_once_signed_in(https_client: httpx.AsyncClient) -> None:
    """Cookie tossing: an attacker-obtained anonymous token must not work for a session."""
    attacker = await _csrf(https_client)
    await _login(https_client)
    _replace_cookie(https_client, CSRF_COOKIE, attacker)
    response = await https_client.post(LOGOUT, headers={CSRF_HEADER: attacker})
    assert response.status_code == 403


@pytest.mark.usefixtures("admin")
async def test_token_from_another_session_is_rejected(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app)
    async with (
        httpx.AsyncClient(transport=transport, base_url="https://testserver") as alice,
        httpx.AsyncClient(transport=transport, base_url="https://testserver") as mallory,
    ):
        await _login(alice)
        await _login(mallory)
        mallory_token = mallory.cookies.get(CSRF_COOKIE)
        assert mallory_token
        _replace_cookie(alice, CSRF_COOKIE, mallory_token)
        response = await alice.post(LOGOUT, headers={CSRF_HEADER: mallory_token})
        assert response.status_code == 403


@pytest.mark.usefixtures("admin")
async def test_safe_methods_do_not_need_csrf(https_client: httpx.AsyncClient) -> None:
    await _login(https_client)
    assert (await https_client.get(ME)).status_code == 200


@pytest.mark.usefixtures("admin")
async def test_invalid_csrf_cookie_is_replaced(https_client: httpx.AsyncClient) -> None:
    _replace_cookie(https_client, CSRF_COOKIE, "garbage")
    await https_client.get("/admin/")
    token = https_client.cookies.get(CSRF_COOKIE)
    assert token
    assert token != "garbage"


@pytest.mark.usefixtures("admin")
async def test_valid_csrf_cookie_is_not_rotated_on_every_request(
    https_client: httpx.AsyncClient,
) -> None:
    first = await _csrf(https_client)
    response = await https_client.get("/admin/models")
    assert CSRF_COOKIE not in _set_cookies(response)
    assert https_client.cookies.get(CSRF_COOKIE) == first


# --------------------------------------------------------------------------- coverage of routes


def _all_routes(routes: list[Any]) -> list[Any]:
    """Flatten routers included with `include_router` (FastAPI may nest them)."""
    flat: list[Any] = []
    for route in routes:
        nested = getattr(route, "original_router", None)
        flat.extend(_all_routes(list(nested.routes)) if nested is not None else [route])
    return flat


#: The only routes that answer without a session (ADR-0026 §3): an explicit allowlist.
PUBLIC_ROUTES = {("POST", LOGIN_PATH), ("GET", "/branding/{name}")}


async def test_every_route_except_the_public_ones_requires_a_session(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, tmp_path: Path
) -> None:
    """Walk every sub-app route, not only the API, with a theme configured."""
    logo = tmp_path / "logo.png"
    logo.write_bytes(PNG)
    admin = make_auth_admin(theme=Theme(primary="#3366ff", logo=logo))
    token = await _csrf(https_client)
    checked: list[tuple[str, str]] = []
    public: set[tuple[str, str]] = set()
    mounts: list[str] = []
    for route in _all_routes(admin._sub_app.routes):
        path = route.path
        if isinstance(route, Mount):
            mounts.append(path)  # the SPA bundle (StaticFiles), never a handler
            continue
        concrete = re.sub(r"\{[^}]+\}", "x", path)
        for method in sorted(route.methods - {"HEAD"}):
            if (method, path) in PUBLIC_ROUTES:
                public.add((method, path))
                continue
            response = await https_client.request(
                method, f"/admin{concrete}", headers={CSRF_HEADER: token}
            )
            assert response.status_code == 401, (method, path, response.text)
            checked.append((method, path))
    assert public == PUBLIC_ROUTES
    assert mounts == ["/assets"]
    assert len(checked) >= 6  # auth/me, auth/logout, meta, items, item, choices
    assert all(path.startswith("/api/") for _, path in checked)


@pytest.mark.usefixtures("admin")
async def test_relogin_with_stale_anonymous_token_rotates_once(
    https_client: httpx.AsyncClient,
) -> None:
    anonymous = await _csrf(https_client)
    await _login(https_client)  # now signed in with a session-bound token
    _replace_cookie(https_client, CSRF_COOKIE, anonymous)
    response = await https_client.post(
        LOGIN,
        json={"username": "admin", "password": "pw-admin"},
        headers={CSRF_HEADER: anonymous},
    )
    assert response.status_code == 200  # login accepts an anonymous token
    csrf_cookies = [
        h for h in response.headers.get_list("set-cookie") if h.startswith(f"{CSRF_COOKIE}=")
    ]
    assert len(csrf_cookies) == 1  # the route's rotation wins; no duplicate from middleware


@pytest.mark.usefixtures("admin")
async def test_relogin_after_revocation_works(
    https_client: httpx.AsyncClient, db_engine: AsyncEngine
) -> None:
    await _login(https_client)
    async with async_sessionmaker(db_engine)() as session:
        user = await session.get(AdminUser, 1)
        assert user is not None
        user.password_hash = hash_password("new-password")
        await session.commit()
    rejected = await https_client.get(ME)
    assert rejected.status_code == 401
    assert CSRF_COOKIE in _set_cookies(rejected)  # fresh anonymous token issued with the 401
    token = https_client.cookies.get(CSRF_COOKIE)
    assert token
    again = await https_client.post(
        LOGIN,
        json={"username": "admin", "password": "new-password"},
        headers={CSRF_HEADER: token},
    )
    assert again.status_code == 200


@pytest.mark.usefixtures("admin")
async def test_session_cookie_path_follows_proxy_prefix(app: FastAPI) -> None:
    transport = httpx.ASGITransport(app=app, root_path="/proxy")
    async with httpx.AsyncClient(transport=transport, base_url="https://testserver") as proxied:
        shell = await proxied.get("/proxy/admin/")
        header = next(
            h for h in shell.headers.get_list("set-cookie") if h.startswith(f"{CSRF_COOKIE}=")
        )
        token = header.split(";", 1)[0].split("=", 1)[1]
        response = await proxied.post(
            "/proxy/admin/api/v1/auth/login",
            json={"username": "admin", "password": "pw-admin"},
            headers={CSRF_HEADER: token, "cookie": f"{CSRF_COOKIE}={token}"},
        )
        assert response.status_code == 200
        assert "path=/proxy/admin" in _attrs(response, SESSION_COOKIE)


@pytest.mark.usefixtures("admin")
async def test_assets_never_set_cookies(https_client: httpx.AsyncClient) -> None:
    response = await https_client.get("/admin/assets/app.js")
    assert response.status_code == 200
    assert "immutable" in response.headers["cache-control"]
    assert response.headers.get_list("set-cookie") == []


@pytest.mark.parametrize("variant", ["ADMIN", " admin ", "Admin", "\uff41dmin"])
async def test_rate_limit_key_is_normalized(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, variant: str
) -> None:
    make_auth_admin(rate_limiter=InMemoryRateLimiter(max_attempts=2, window_seconds=60))
    for _ in range(2):
        await _login(https_client, "admin", "wrong")
    assert (await _login(https_client, variant, "wrong")).status_code == 429
