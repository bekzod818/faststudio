"""Bulk and row actions: `POST /models/{identity}/actions/{name}` (ADR-0015).

All or nothing: the model-level permission, then the selected rows loaded
within the admin's visibility and locked in primary-key order, then the
object-level hooks on every row, then the action and the visibility re-check
in one transaction.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
import unicodedata
from collections.abc import Sequence
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy import ColumnElement
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from faststudio.actions import ActionRefused
from faststudio.api._authz import allowed, resolve_permissions, viewable
from faststudio.api._db_errors import is_lock_conflict
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._many import bind_to
from faststudio.api._paths import API_PREFIX
from faststudio.api._scope import Scope
from faststudio.api._serialize import parse_pk
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.errors import ApiError, validation_issues
from faststudio.api.write import _read_body, delete_record, writing
from faststudio.auth.guard import PostWriteCheck, WriteRefused
from faststudio.auth.permissions import has_perm
from faststudio.query._actions import selected_rows_statement, touch_rows_statement
from faststudio.registry import RegisteredModel, ResolvedAction
from faststudio.schemas.contract import ActionRequest, ActionResponse, ValidationIssue

logger = logging.getLogger("faststudio.api")
# Every route resolves the admin's permissions first (ADR-0011 §5; route test).
router = APIRouter(
    prefix=API_PREFIX, dependencies=[Depends(current_user), Depends(resolve_permissions)]
)

#: Attempts to take the row locks when a concurrent writer wins (B9).
LOCK_ATTEMPTS = 5
#: No new attempt starts later than this many seconds after the first one.
LOCK_BUDGET = 2.0
#: Longest message shown to the admin (characters).
MAX_MESSAGE_LENGTH = 500
# Module-level references, so a test can replace the retry timing locally.
_sleep = asyncio.sleep
_monotonic = time.monotonic


async def action_allowed(
    request: Request, registered: RegisteredModel, found: ResolvedAction
) -> bool:
    """Return whether the admin may run `found` (model level; listed in `/meta`)."""
    if found.permission in {"edit", "delete"}:
        return await allowed(request, registered, found.permission)  # type: ignore[arg-type]
    return await has_perm(request, f"{registered.identity}.{found.permission}")


def plain_message(message: str | None) -> str | None:
    """Remove control and formatting characters (bidi overrides too); at most 500 chars."""
    if message is None:
        return None
    cleaned = "".join(ch for ch in message if unicodedata.category(ch) not in {"Cc", "Cf"})
    cleaned = cleaned.strip()[:MAX_MESSAGE_LENGTH]
    return cleaned or None


def _invalid(issues: list[ValidationIssue]) -> ApiError:
    return ApiError(422, "validation_error", details=issues)


async def _selected_keys(request: Request, registered: RegisteredModel) -> list[object]:
    """Parse `{"pks": [...]}`: 1 to `max_action_keys` distinct, well-formed keys."""
    body = await _read_body(request)
    try:
        payload = ActionRequest.model_validate_json(body)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_context=False, include_url=False)
        raise _invalid(validation_issues(errors)) from None
    limit = get_context(request).settings.max_action_keys
    if len(payload.pks) > limit:
        msg = f"At most {limit} records per action."
        raise _invalid([ValidationIssue(loc=["pks"], msg=msg, type="too_long")])
    if len(set(payload.pks)) != len(payload.pks):
        msg = "Each record may be selected once."
        raise _invalid([ValidationIssue(loc=["pks"], msg=msg, type="value_error")])
    keys: list[object] = []
    for index, raw in enumerate(payload.pks):
        key = parse_pk(registered, raw)
        if key is None:
            issue = ValidationIssue(loc=["pks", index], msg="Not a valid key.", type="value_error")
            raise _invalid([issue])
        keys.append(key)
    return keys


async def _load_locked(
    session: AsyncSession,
    registered: RegisteredModel,
    keys: Sequence[object],
    criterion: ColumnElement[bool],
) -> list[object]:
    bind = bind_to(registered.model)
    if session.get_bind(mapper=bind["mapper"]).dialect.name == "sqlite":
        # No row locks on SQLite: take the database write lock with a no-op UPDATE.
        await session.execute(
            touch_rows_statement(registered, keys, criterion), bind_arguments=bind
        )
        statement = selected_rows_statement(registered, keys, criterion, lock=False)
    else:
        statement = selected_rows_statement(registered, keys, criterion, lock=True)
    return list((await session.scalars(statement)).all())


async def _lock_selected(
    session: AsyncSession,
    registered: RegisteredModel,
    keys: Sequence[object],
    criterion: ColumnElement[bool],
) -> list[object]:
    """Load and lock the selected rows, retrying a lost lock race (B9).

    Only this step is retried, in a fresh transaction: the host function has
    not run yet, so nothing it does is ever repeated.
    """
    attempt, started = 1, _monotonic()
    while True:
        try:
            return await _load_locked(session, registered, keys, criterion)
        except StatementError as exc:
            delay = 0.05 * 2 ** (attempt - 1) * (1 + secrets.randbelow(1000) / 1000)
            over_budget = _monotonic() + delay - started > LOCK_BUDGET
            if attempt >= LOCK_ATTEMPTS or over_budget or not is_lock_conflict(exc):
                raise
            await session.rollback()
            await _sleep(delay)
            attempt += 1


async def _authorize_rows(
    request: Request, registered: RegisteredModel, found: ResolvedAction, objects: list[object]
) -> None:
    """Object-level checks on every row: view (404), then edit or delete (403)."""
    for obj in objects:
        if not await allowed(request, registered, "view", obj):
            raise ApiError(404, "not_found")
    if found.permission in {"edit", "delete"}:
        for obj in objects:
            if not await allowed(request, registered, found.permission, obj):  # type: ignore[arg-type]
                raise ApiError(403, "forbidden")


async def _delete_selected(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    objects: list[object],
    user: Any,  # noqa: ANN401 - AuthenticatedUser, passed through to the guard
) -> str:
    checks: list[PostWriteCheck] = []
    for obj in objects:
        check = await delete_record(request, session, registered, obj, user)
        if check is not None:
            checks.append(check)
    await session.flush()
    for check in checks:
        await check()
    noun = registered.name if len(objects) == 1 else registered.name_plural
    return f"{len(objects)} {noun} deleted."


async def _run_host_action(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    found: ResolvedAction,
    objects: list[object],
) -> str | None:
    function = found.function
    if function is None:  # pragma: no cover - only custom actions reach here
        raise ApiError(500, "internal_error")
    try:
        result: object = await function(request, session, objects)
    except ActionRefused as exc:
        raw: object = exc.message  # host code may pass anything
        message = plain_message(raw if isinstance(raw, str) else None)
        raise ApiError(409, "action_refused", message) from None
    except (ApiError, WriteRefused, StatementError, StaleDataError):
        raise  # mapped by `writing`
    except Exception as exc:
        logger.warning(
            "Action %s on %s failed: %s", found.name, registered.identity, type(exc).__name__
        )
        raise ApiError(500, "internal_error") from None
    if result is not None and not isinstance(result, str):
        logger.warning(
            "Action %s on %s returned %s, not a message.",
            found.name,
            registered.identity,
            type(result).__name__,
        )
        raise ApiError(500, "internal_error")
    return plain_message(result)


@router.post("/models/{identity}/actions/{name}", response_model=ActionResponse)
async def run_action(
    request: Request, registered: ModelDep, name: str, session: DbSession, user: CurrentUser
) -> ActionResponse:
    """Run a bulk or row action on the selected records, all or nothing."""
    found = registered.actions.get(name)
    if found is None:
        raise ApiError(404, "not_found")
    # Model view first: a codename alone must not let an admin probe keys blindly.
    if registered.identity not in await viewable(request) or not await action_allowed(
        request, registered, found
    ):
        raise ApiError(403, "forbidden")
    keys = await _selected_keys(request, registered)
    scope = Scope(request)
    async with writing(session, registered.identity, f"action {name}"):
        objects = await _lock_selected(session, registered, keys, await scope.where(registered))
        if len(objects) != len(keys):
            raise ApiError(404, "not_found")  # missing or outside the admin's visibility
        await _authorize_rows(request, registered, found, objects)
        if found.function is None:
            message: str | None = await _delete_selected(
                request, session, registered, objects, user
            )
        else:
            message = await _run_host_action(request, session, registered, found, objects)
            await session.flush()
            remaining = [
                getattr(obj, registered.pk_field)
                for obj in objects
                if not (sa_inspect(obj).deleted or sa_inspect(obj).was_deleted)
            ]
            await scope.require_contains(session, registered, remaining)  # B1
    return ActionResponse(message=message, count=len(objects))
