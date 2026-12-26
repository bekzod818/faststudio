"""Password endpoints (ADR-0013; threat model T2).

Both are offered only when the auth backend provides `accounts` and enables
`password_endpoints` (404 otherwise). Passwords never appear in responses,
errors or logs.

- `POST /auth/password` changes one's own password. The current password is
  required and checked in constant time; wrong guesses count against the
  login rate limiters. Success revokes every other session of the account
  (the hash is part of `auth_version`) and re-issues the current one.
- `POST /models/{identity}/items/{pk}/password` sets another account's
  password. It needs every permission and is never for one's own account.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from faststudio._i18n import Text
from faststudio.api import _audit
from faststudio.api._authz import allowed, resolve_permissions
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._limits import write_limit
from faststudio.api._paths import API_PREFIX
from faststudio.api._protected import refuse_protected
from faststudio.api._records import load_or_404
from faststudio.api._scope import Scope
from faststudio.api._session_state import (
    auth_version_of,
    check_auth_version_changed,
    resolved_now,
    revoke_after_commit,
)
from faststudio.api.auth import (
    CurrentUser,
    check_rate_limits,
    client_address,
    cookie_path,
    current_user,
    ended_session_cookies,
    get_context,
    issue_session,
    rate_limit_keys,
    reset_rate_limits,
)
from faststudio.api.errors import ApiError, Issue
from faststudio.api.write import writing
from faststudio.auth.capabilities import AccountManager, AllPermissions
from faststudio.auth.cookies import csrf_cookie, session_cookie
from faststudio.auth.permissions import cached_permissions
from faststudio.auth.validators import validate_password
from faststudio.schemas.contract import ChangePasswordRequest, SetPasswordRequest
from faststudio.sessions import StoreUnavailable

logger = logging.getLogger("faststudio.auth")

#: Session only: the account is the signed-in user's own.
own_router = APIRouter(prefix=API_PREFIX, dependencies=[Depends(current_user)])
#: A model route: permissions are resolved like every other (route test), right after
#: counting the write (ADR-0031 §3).
router = APIRouter(
    prefix=API_PREFIX,
    dependencies=[Depends(current_user), Depends(write_limit), Depends(resolve_permissions)],
)


def _accounts(request: Request) -> AccountManager:
    capabilities = get_context(request).capabilities
    if not capabilities.password_endpoints or capabilities.accounts is None:
        raise ApiError(404, "not_found")
    return capabilities.accounts


def _invalid(field: str, messages: list[str], kind: str) -> ApiError:
    # `Issue`, not the Pydantic model, keeps built-in `Text` until it is translated.
    issues = [Issue(loc=[field], msg=message, type=kind) for message in messages]
    return ApiError(422, "validation_error", details=issues)


async def _check_new(
    accounts: AccountManager, session: DbSession, account_id: str, password: str
) -> None:
    inputs = await accounts.user_inputs(session, account_id)
    messages = validate_password(password, accounts.password_validators, user_inputs=inputs)
    if messages:
        raise _invalid("new_password", messages, "password")


@own_router.post("/auth/password", status_code=204)
async def change_password(
    request: Request, body: ChangePasswordRequest, user: CurrentUser, session: DbSession
) -> Response:
    """Change the signed-in admin's password and re-issue their session."""
    accounts = _accounts(request)
    # A protected account keeps its password (ADR-0031 §2): asked before the
    # rate limiters and the password check, so a refusal costs no budget.
    await refuse_protected(request, session, [user.id])
    context = get_context(request)
    client = client_address(request)
    # The same keys as a login as this account, so both share their budget.
    keys = rate_limit_keys(client, user.username, user.id)
    await check_rate_limits(context, client, keys, "Password change")
    if not await accounts.check_password(session, user.id, body.current_password):
        logger.info("Wrong current password on a password change from client %s", client)
        raise _invalid("current_password", [Text("issue.current_incorrect")], "invalid")
    if body.new_password == body.current_password:
        raise _invalid("new_password", [Text("issue.password_reused")], "password")
    await _check_new(accounts, session, user.id, body.new_password)
    # Database errors and lost races map like any write (409, never 500).
    async with writing(session, "accounts", "password change"):
        try:
            await accounts.set_password(session, user.id, body.new_password)
        except LookupError:  # deleted meanwhile
            raise ApiError(404, "not_found") from None
        await session.flush()
        if (sink := _audit.sink_of(request)) is not None:
            event = _audit.http_event(
                request,
                user,
                "change_password",
                model=_audit.account_identity(context),
                key=user.id,
            )
            await _audit.record_change(session, sink, event)
    await reset_rate_limits(context, keys)
    # Every session of this account is now stale (new hash, new auth_version):
    # issue a fresh one, and a CSRF token bound to it.
    renewed = await context.auth_backend.get_user(request, user.id)
    if renewed is None:  # deactivated meanwhile
        raise ApiError(401, "not_authenticated")
    check_auth_version_changed(user.auth_version, renewed.auth_version, "a password change")
    # Other sessions end on the server; this one gets a new token (B8).
    current = resolved_now(request.scope)
    await revoke_after_commit(context, user.id, keep=current.token_hash if current else None)
    response = Response(status_code=204)
    try:
        value, session_id = await issue_session(request, renewed)
    except StoreUnavailable:
        # The password is committed and the presented session is stale (its
        # auth_version changed): end it in the browser too (ADR-0030 §2, H3).
        logger.error(
            "Session store unavailable after a committed password change: the session "
            "ended, and the admin signs in again"
        )
        for cookie in ended_session_cookies(request):
            response.headers.append("set-cookie", cookie)
        return response
    path, secure = cookie_path(request), context.settings.secure_cookies
    response.headers.append(
        "set-cookie",
        session_cookie(value, path=path, max_age=context.sessions.max_age, secure=secure),
    )
    response.headers.append(
        "set-cookie",
        csrf_cookie(context.csrf.issue(session_id=session_id), path=path, secure=secure),
    )
    return response


@router.post("/models/{identity}/items/{pk}/password", status_code=204)
async def set_password(  # noqa: PLR0917 - FastAPI dependencies
    request: Request,
    registered: ModelDep,
    pk: str,
    body: SetPasswordRequest,
    user: CurrentUser,
    session: DbSession,
) -> Response:
    """Set another account's password (revokes its sessions).

    Needs every permission, and the model's edit hooks (it is an edit of the
    account): `can_edit = False` or an object-level edit refusal blocks it.
    """
    accounts = _accounts(request)
    guard = get_context(request).capabilities.account_guard
    if guard is None or not guard.guards(registered.model):
        raise ApiError(404, "not_found")
    if not isinstance(cached_permissions(request), AllPermissions):
        raise ApiError(403, "forbidden")
    if not await allowed(request, registered, "edit"):
        raise ApiError(403, "forbidden")  # setting a password is an edit of the account
    obj = await load_or_404(session, registered, pk, await Scope(request).where(registered))
    if not await allowed(request, registered, "view", obj):
        raise ApiError(404, "not_found")  # hidden from retrieve: hidden here too
    if not await allowed(request, registered, "edit", obj):
        raise ApiError(403, "forbidden")
    account_id = str(getattr(obj, registered.pk_field))
    if account_id == user.id:
        raise ApiError(403, "forbidden", Text("error.set_own"))
    # After every permission, scope and visibility check (ADR-0031 §2).
    await refuse_protected(request, session, [account_id])
    await _check_new(accounts, session, account_id, body.new_password)
    context = get_context(request)
    before = await auth_version_of(context, request, account_id)
    async with writing(session, registered.identity, "set password"):
        try:
            await accounts.set_password(session, account_id, body.new_password)
        except LookupError:
            raise ApiError(404, "not_found") from None
        await session.flush()
        if (sink := _audit.sink_of(request)) is not None:
            event = _audit.http_event(
                request, user, "set_password", model=registered.identity, key=account_id
            )
            await _audit.record_change(session, sink, event)
    after = await auth_version_of(context, request, account_id)
    check_auth_version_changed(before, after, "a password change")
    # Its sessions end now, not only at their next request.
    await revoke_after_commit(context, account_id)
    return Response(status_code=204)
