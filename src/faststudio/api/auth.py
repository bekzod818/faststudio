"""Authentication routes and the session dependency (ADR-0004)."""

from __future__ import annotations

import hmac
import logging
import unicodedata
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response

from faststudio._spa import admin_cookie_path
from faststudio.api import _audit
from faststudio.api._context import AdminContext
from faststudio.api._paths import API_PREFIX
from faststudio.api._session_refresh import offer_refresh
from faststudio.api._session_state import (
    effective_idle,
    forget,
    resolve,
    start_store_session,
)
from faststudio.api.errors import ApiError
from faststudio.auth.backend import AuthenticatedUser
from faststudio.auth.cookies import (
    csrf_cookie,
    expired_session_cookie,
    session_cookie,
    single_cookie,
)
from faststudio.auth.passwords import dummy_verify_async
from faststudio.auth.permissions import remember_admin
from faststudio.auth.session import SESSION_COOKIE
from faststudio.schemas.contract import LoginRequest, UserMeta, UserResponse
from faststudio.security.rate_limit import RateLimiterUnavailable
from faststudio.sessions import StoreUnavailable

logger = logging.getLogger("faststudio.auth")


def get_context(request: Request) -> AdminContext:
    """Return the admin context of the current sub-application."""
    context: AdminContext = request.app.state.faststudio
    return context


def cookie_path(request: Request) -> str:
    """Path for admin cookies: the admin's mount point (proxy prefix included)."""
    return admin_cookie_path(request.scope)


def ended_session_cookies(request: Request) -> list[str]:
    """`Set-Cookie` values ending a session: no session, a fresh anonymous CSRF token.

    Used by logout, sign out everywhere and every 401 for a dead session, so
    the next login works with the anonymous token.
    """
    context = get_context(request)
    path, secure = cookie_path(request), context.settings.secure_cookies
    return [
        expired_session_cookie(path=path, secure=secure),
        csrf_cookie(context.csrf.issue(session_id=None), path=path, secure=secure),
    ]


async def current_user(request: Request) -> AuthenticatedUser:
    """Require a valid session whose user may still sign in (401 otherwise).

    With a session store, an `auth_version` that changed since sign-in (a new
    password, deactivation, a rotated session token) also revokes the stored
    session; the store's `StoreUnavailable` answers 503.
    """
    context = get_context(request)
    raw = single_cookie(request.scope, SESSION_COOKIE)
    session = await resolve(request.scope, context)
    user = await context.auth_backend.get_user(request, session.user_id) if session else None
    if (
        session is None
        or user is None
        or not hmac.compare_digest(user.auth_version.encode(), session.auth_version.encode())
    ):
        if session is not None and session.token_hash is not None and context.session_store:
            await context.session_store.revoke(session.token_hash)
            forget(request.scope)
        # Clear the dead session and its session-bound CSRF token together.
        cookies = ended_session_cookies(request) if raw is not None else []
        raise ApiError(401, "not_authenticated", set_cookies=cookies)
    sessions = context.sessions
    # Activity is recorded at the time the session was validated, never after
    # the user lookup: a slow lookup must not extend the idle timeout.
    checked_at = session.checked_at
    if session.stored is not None and session.token_hash is not None:
        # Store mode: the cookie never changes; activity is recorded in the
        # store at most once per refresh window (ADR-0017 §5).
        store = context.session_store
        idle = effective_idle(session.stored.idle_timeout, sessions.idle_timeout)
        if store is not None and sessions.refresh_due_since(
            session.stored.seen, idle, now=checked_at
        ):
            await store.touch(session.token_hash, int(checked_at))
    elif session.data is not None and sessions.refresh_due(session.data, now=checked_at):
        # Sliding idle timeout: same session id (CSRF stays bound) and issue
        # time, so the absolute expiry is unchanged; Max-Age is what is left.
        offer_refresh(
            request.scope,
            session_cookie(
                sessions.refresh(session.data, now=checked_at),
                path=cookie_path(request),
                max_age=sessions.remaining(session.data),
                secure=context.settings.secure_cookies,
            ),
        )
    remember_admin(request, user)
    return user


CurrentUser = Annotated[AuthenticatedUser, Depends(current_user)]

#: Routes that work without a session (only login).
public_router = APIRouter(prefix=API_PREFIX)
#: Every other API route: a session is required for all of them.
protected_router = APIRouter(prefix=API_PREFIX, dependencies=[Depends(current_user)])


#: Letters MySQL's utf8mb4_0900_ai_ci equates with plain ones although Unicode
#: gives them no decomposition (stroke letters, ligatures).
_FOLDED_LETTERS = str.maketrans(
    {
        "ø": "o",
        "ł": "l",
        "đ": "d",
        "ð": "d",
        "ħ": "h",
        "ŧ": "t",
        "æ": "ae",
        "œ": "oe",
    }
)
#: Mapped before NFKD, which would split them into a letter and a middle dot.
_PRE_FOLDED = str.maketrans({"ŀ": "l", "Ŀ": "L"})
#: Dropped from rate-limit keys: marks, including spacing signs such as the
#: Devanagari visarga (accents, iota subscript, combining grapheme joiner),
#: and format characters (soft hyphen, zero-width space and joiners, bidi
#: marks), which accent-insensitive collations ignore.
_DROPPED_CATEGORIES = frozenset({"Mn", "Mc", "Me", "Cf"})
#: Other characters that collation ignores: Arabic tatweel and tail
#: fragment, NKo and Samaritan modifiers, Mongolian nirugu, Vedic signs.
_IGNORED = frozenset("\u0640\u07fa\u0824\u0828\u180a\u1cd3\u1cf2\u1cf3\ufe73")
_COMBINING_LETTER = "COMBINING LATIN SMALL LETTER "


def _fold_char(char: str) -> str:
    """One NFKD character as it counts for the rate-limit key ("" to drop it)."""
    name = unicodedata.name(char, "")
    if name.startswith(_COMBINING_LETTER):
        # The collation weighs e.g. U+0364 as the letter e ("josͤ" = "jose").
        letter = name.removeprefix(_COMBINING_LETTER).split(" ", 1)[0]
        return letter.lower() if len(letter) == 1 else ""
    if char in _IGNORED or unicodedata.category(char) in _DROPPED_CATEGORIES:
        return ""
    if unicodedata.category(char) == "Nd":
        return str(unicodedata.decimal(char))  # e.g. Arabic-Indic one (U+0661) = "1"
    return char


def rate_limit_username(username: str) -> str:
    """Normalize a username for rate-limit keys.

    Spellings that a supported database's collation may sign in as one
    account should share one bucket. This approximates MySQL's default
    utf8mb4_0900_ai_ci for the cases that matter: case and width ("Admin",
    full-width letters), accents ("José" / "jose"), invisible and ignorable
    characters (soft hyphen, zero-width space, Indic visarga), other-script
    digits, and stroke letters or ligatures ("bjørn" / "bjorn"). It is not a
    full collation table; the per-client budget caps what remains. Folding
    more only ever makes the limit stricter; PostgreSQL compares exactly.
    """
    # Marks go before casefold, which would expand some of them (the Greek
    # iota subscript into a full iota); stroke letters are mapped after it.
    decomposed = unicodedata.normalize("NFKD", username.translate(_PRE_FOLDED))
    kept = "".join(_fold_char(c) for c in decomposed)
    folded = unicodedata.normalize("NFKC", kept).casefold()
    return folded.translate(_FOLDED_LETTERS).strip()


def client_address(request: Request) -> str:
    """Return the client address the login limiters count against."""
    return request.client.host if request.client else "unknown"


def rate_limit_keys(client: str, username: str, account_id: str | None) -> list[str]:
    """Keys for the configured rate limiter: per username and per matched account.

    The username key (``client|name``) uses `rate_limit_username`. The
    account key (``client#id``) is added once the backend has matched the
    username to an account, so every spelling the database signs in as that
    account (case, accents, any collation look-alike) shares one bucket. The
    client part is an address or "unknown", never "|" or "#", so the two
    kinds of keys cannot collide.
    """
    keys = [f"{client}|{rate_limit_username(username)}"]
    if account_id is not None:
        keys.append(_account_key(client, account_id))
    return keys


def _account_key(client: str, account_id: str) -> str:
    return f"{client}#{account_id}"


async def _login_account(context: AdminContext, username: str) -> str | None:
    """Return the account `username` signs in as (the `accounts` capability)."""
    accounts = context.capabilities.accounts
    if accounts is None:  # custom backend without it: per-username keys only
        return None
    async with context.session_maker() as session:
        return await accounts.find_account(session, username)


async def _check_account_limit(
    context: AdminContext, client: str, account_id: str, password: str
) -> None:
    """Count a login against the matched account's bucket.

    When only this bucket is full, the answer is a plain `401
    invalid_credentials` after a dummy verification (same time as a wrong
    password), not a 429: a 429 here would tell whether a look-alike
    spelling belongs to an existing account. The password is never checked.
    (An unknown spelling also runs `authenticate`'s indexed lookup, far
    below the variance of argon2.)
    """
    if not (await context.rate_limiter.hit(_account_key(client, account_id))).allowed:
        logger.warning("Login rate limit reached for an account from client %s", client)
        await dummy_verify_async(password)
        raise ApiError(401, "invalid_credentials")


async def check_rate_limits(
    context: AdminContext, client: str, keys: list[str], action: str
) -> None:
    """Count one attempt against the per-client budget and every key (429 if over)."""
    decision = await context.client_rate_limiter.hit(client)
    for key in keys:
        if not decision.allowed:
            break
        decision = await context.rate_limiter.hit(key)
    if not decision.allowed:
        logger.warning("%s rate limit reached for client %s", action, client)
        raise ApiError(429, "rate_limited", headers={"Retry-After": str(decision.retry_after)})


async def reset_rate_limits(context: AdminContext, keys: list[str]) -> None:
    """Forget the attempts of `keys` after a success (the per-client budget stays).

    Best-effort (ADR-0030 §2, H3): it runs after verified credentials or a
    committed password change, so an unreachable limiter is only logged, and
    the counters expire on their own. The check that matters, `hit`, ran
    first and failed closed. Any other exception still fails the request.
    The first failed reset ends the loop: the limiter is down, so the other
    keys would fail the same way.
    """
    try:
        for key in dict.fromkeys(keys):
            await context.rate_limiter.reset(key)
    except RateLimiterUnavailable:
        # Neither the keys (client and username) nor the error's text (the
        # backend's address) are logged.
        logger.error(
            "Rate limiter unavailable after a successful sign-in or password change: "
            "its attempt counters were not reset and expire on their own"
        )


def _user_response(user: AuthenticatedUser) -> UserResponse:
    return UserResponse(user=UserMeta(id=user.id, username=user.username))


@public_router.post("/auth/login", response_model=UserResponse)
async def login(body: LoginRequest, request: Request) -> Response:
    """Verify credentials, start a session and rotate the CSRF token."""
    context = get_context(request)
    client = client_address(request)
    # The cheap in-memory checks come first: a throttled client never reaches
    # the database.
    keys = rate_limit_keys(client, body.username, None)
    await check_rate_limits(context, client, keys, "Login")
    account_id = await _login_account(context, body.username)
    if account_id is not None:
        await _check_account_limit(context, client, account_id, body.password)
    user = await context.auth_backend.authenticate(request, body.username, body.password)
    if user is None:
        logger.info("Failed login attempt from client %s", client)
        await _record_failed_login(request, context, body.username, account_id)
        raise ApiError(401, "invalid_credentials")
    # Only this account's buckets: the typed spelling, its own username, itself.
    await reset_rate_limits(context, [*keys, *rate_limit_keys(client, user.username, user.id)])
    # A store outage here answers 503: no session exists, so no sign-in is recorded.
    value, session_id = await issue_session(request, user)
    await _audit.record_auth_event(
        context,
        _audit.http_event(
            request, user, "login", model=_audit.account_identity(context), key=user.id
        ),
    )
    secure = context.settings.secure_cookies
    path = cookie_path(request)
    response = JSONResponse(_user_response(user).model_dump(mode="json"))
    response.headers.append(
        "set-cookie",
        session_cookie(value, path=path, max_age=context.sessions.max_age, secure=secure),
    )
    response.headers.append(
        "set-cookie",
        csrf_cookie(context.csrf.issue(session_id=session_id), path=path, secure=secure),
    )
    return response


async def issue_session(request: Request, user: AuthenticatedUser) -> tuple[str, str]:
    """Start a session for `user`: return (cookie value, session id for the CSRF token).

    Stateless cookies without a store; otherwise a new store session (B8:
    never the token the request presented).
    """
    context = get_context(request)
    if context.session_store is None:
        value, data = context.sessions.issue(user_id=user.id, auth_version=user.auth_version)
        return value, data.session_id
    return await start_store_session(
        context, request.scope, account_id=user.id, auth_version=user.auth_version
    )


@protected_router.get("/auth/me", response_model=UserResponse)
async def me(user: CurrentUser) -> UserResponse:
    """Return the signed-in admin."""
    return _user_response(user)


async def _record_failed_login(
    request: Request, context: AdminContext, username: str, account_id: str | None
) -> None:
    """Record a failed sign-in about the targeted account, never as its actor (ADR-0016 §7).

    An unknown username is stored only when the sink opts in: people often
    type a password into the username field.
    """
    sink = context.audit_log
    if sink is None:
        return
    unknown = account_id is None
    event = _audit.http_event(
        request,
        None,
        "login_failed",
        subject_id=account_id,
        subject_label=_audit.UNKNOWN if unknown else username,
        submitted_username=username if unknown and _audit.unknown_usernames_allowed(sink) else None,
    )
    await _audit.record_auth_event(context, event)


async def _logout_actor(request: Request, user_id: str) -> AuthenticatedUser | None:
    """Return the admin for the logout's audit event; never fails the logout."""
    if get_context(request).audit_log is None:
        return None
    try:
        return await get_context(request).auth_backend.get_user(request, user_id)
    except Exception as exc:
        logger.error("Could not look up the admin on logout: %s", type(exc).__name__)
        return None


@public_router.post("/auth/logout", status_code=204)
async def logout(request: Request) -> Response:
    """End the session (cookie cleared) and issue a fresh anonymous CSRF token.

    Without a store a valid session is required (401 otherwise, as in 0.2).
    With a store the stored session is revoked first: if the store cannot be
    reached the answer is 503, still clearing the browser's cookies, so the
    UI never claims a revocation that did not happen (ADR-0017 §10).
    """
    context = get_context(request)
    store = context.session_store
    if store is None:
        user: AuthenticatedUser | None = await current_user(request)
    else:
        # Already resolved by the CSRF layer, which answers an outage itself
        # (503, the browser's cookies cleared).
        session = await resolve(request.scope, context)
        user = None
        if session is not None:
            try:
                if session.token_hash is not None:
                    await store.revoke(session.token_hash)
            except StoreUnavailable:
                logger.error("Session store unavailable on logout; the session was not revoked")
                raise ApiError(
                    503, "service_unavailable", set_cookies=ended_session_cookies(request)
                ) from None
            forget(request.scope)
            user = await _logout_actor(request, session.user_id)
    if user is not None:
        await _audit.record_auth_event(
            context,
            _audit.http_event(
                request, user, "logout", model=_audit.account_identity(context), key=user.id
            ),
        )
    response = Response(status_code=204)
    for cookie in ended_session_cookies(request):
        response.headers.append("set-cookie", cookie)
    return response
