"""Bulk and row actions: `POST /models/{identity}/actions/{name}` (ADR-0015).

All or nothing: the model-level permission, then the selected rows loaded
within the admin's visibility and locked in primary-key order, then the
object-level hooks on every row, then the action and the visibility re-check
in one transaction.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import ValidationError
from sqlalchemy import ColumnElement, Connection, event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstanceState, RelationshipProperty, Session
from sqlalchemy.orm.exc import StaleDataError

from faststudio._i18n import Text, scope_locale
from faststudio.actions import ActionRefused
from faststudio.api import _action_links, _audit, _lifecycle, _protected
from faststudio.api._authz import allowed, resolve_permissions, viewable
from faststudio.api._db_errors import backoff_delay, is_lock_conflict
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._escalation import EscalationRules
from faststudio.api._limits import write_limit
from faststudio.api._many import bind_to
from faststudio.api._paths import API_PREFIX
from faststudio.api._scope import Scope
from faststudio.api._serialize import Key, key_fits, key_of, parse_key_string
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.errors import ApiError, Issue, plain_message, validation_issues
from faststudio.api.write import (
    _read_body,
    audit_links,
    delete_protection_ids,
    delete_record,
    refusal_error,
    writing,
)
from faststudio.audit import AuditSink, Effect
from faststudio.auth.guard import AccountGuard, PostWriteCheck, WriteRefused
from faststudio.auth.permissions import has_perm
from faststudio.exceptions import ConfigurationError
from faststudio.query._actions import selected_rows_statement, touch_rows_statement
from faststudio.registry import RegisteredModel, Registry, ResolvedAction
from faststudio.schemas.contract import (
    ActionRequest,
    ActionResponse,
    PermissionsMeta,
)

logger = logging.getLogger("faststudio.api")
# Every route resolves the admin's permissions first (ADR-0011 §5; route test), right
# after counting the write (ADR-0031 §3; route test).
router = APIRouter(
    prefix=API_PREFIX,
    dependencies=[Depends(current_user), Depends(write_limit), Depends(resolve_permissions)],
)

#: Attempts to take the row locks when a concurrent writer wins (B9).
LOCK_ATTEMPTS = 5
#: No new attempt starts later than this many seconds after the first one.
LOCK_BUDGET = 2.0
# Module-level references, so a test can replace the retry timing locally.
_sleep = asyncio.sleep
_monotonic = time.monotonic


async def action_allowed(
    request: Request,
    registered: RegisteredModel,
    found: ResolvedAction,
    permissions: PermissionsMeta | None = None,
) -> bool:
    """Return whether the admin may run `found` (model level; listed in `/meta`).

    `permissions` (from `/meta`) avoids asking the hooks again.
    """
    if found.permission == "edit":
        return permissions.edit if permissions else await allowed(request, registered, "edit")
    if found.permission == "delete":
        return permissions.delete if permissions else await allowed(request, registered, "delete")
    return await has_perm(request, f"{registered.identity}.{found.permission}")


class HostCommitError(RuntimeError):
    """Raised when action code commits the request's transaction (it must not)."""


def _invalid(issues: list[Issue]) -> ApiError:
    return ApiError(422, "validation_error", details=issues)


async def _selected_keys(request: Request, registered: RegisteredModel) -> list[Key]:
    """Parse `{"pks": [...]}`: 1 to `max_action_keys` distinct, well-formed keys."""
    body = await _read_body(request)
    try:
        payload = ActionRequest.model_validate_json(body)
    except ValidationError as exc:
        # `ctx` only translates the message; `validation_issues` never sends it.
        errors = exc.errors(include_input=False, include_url=False)
        raise _invalid(validation_issues(errors)) from None
    limit = get_context(request).settings.max_action_keys
    if len(payload.pks) > limit:
        msg = Text("issue.too_many_keys", count=limit)
        raise _invalid([Issue(loc=["pks"], msg=msg, type="too_long")])
    keys: list[Key] = []
    for index, raw in enumerate(payload.pks):
        key = parse_key_string(registered, raw)
        if key is None:
            issue = Issue(loc=["pks", index], msg=Text("issue.invalid_key"), type="value_error")
            raise _invalid([issue])
        keys.append(key)
    if len(set(keys)) != len(keys):  # parsed: "1" and "01" are the same record
        msg = Text("issue.duplicate_selection")
        raise _invalid([Issue(loc=["pks"], msg=msg, type="value_error")])
    return keys


async def _load_locked(
    session: AsyncSession,
    registered: RegisteredModel,
    keys: Sequence[Key],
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
    keys: Sequence[Key],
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
            delay = backoff_delay(attempt)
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
        action: Literal["edit", "delete"] = "edit" if found.permission == "edit" else "delete"
        for obj in objects:
            if not await allowed(request, registered, action, obj):
                raise ApiError(403, "forbidden")


async def _delete_selected(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    objects: list[object],
    user: Any,  # noqa: ANN401 - AuthenticatedUser, passed through to the guard
) -> str:
    # One question for the whole selection, on the stored state, before anything
    # is deleted: a protected account anywhere refuses the request (ADR-0031 §2).
    ids: set[str] = set()
    for obj in objects:
        pk = getattr(obj, registered.pk_field)
        ids |= await delete_protection_ids(request, session, registered, pk)
    await _protected.refuse_protected(request, session, ids)
    checks: list[PostWriteCheck] = []
    for obj in objects:
        check = await delete_record(
            request, session, registered, obj, user, protection_checked=True
        )
        if check is not None:
            checks.append(check)
    await session.flush()
    for check in checks:
        await check()
    result = Text("action.delete_selected.result", count=len(objects))
    return result.render(scope_locale(request.scope))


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
        with _no_commit(session):
            result: object = await function(request, session, objects)
    except ActionRefused as exc:
        # Host code may pass anything, or subclass without calling `__init__`.
        raw: object = getattr(exc, "message", None)
        if not isinstance(raw, str):  # H6 (ADR-0030 §2): generic text, and the host is told
            logger.warning(
                "Action %s on %s raised ActionRefused with a %s message, not a str; "
                "the admin sees the generic text.",
                found.name,
                registered.identity,
                type(raw).__name__,
            )
        locale = scope_locale(request.scope)
        message = plain_message(raw if isinstance(raw, str) else None, locale)
        raise ApiError(409, "action_refused", message) from None
    except WriteRefused as exc:
        # Mapped here (code checked, message cleaned); `writing` then receives
        # the ApiError, not the WriteRefused, and rolls the action back.
        raise refusal_error(exc) from None
    except (ApiError, StatementError, StaleDataError):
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
    return plain_message(result, scope_locale(request.scope))


@contextmanager
def _no_commit(session: AsyncSession) -> Iterator[None]:
    """Refuse commits by action code: the visibility re-check must run first (500)."""

    def refuse(_: object) -> None:
        raise HostCommitError

    sync = session.sync_session
    event.listen(sync, "before_commit", refuse)
    try:
        yield
    finally:
        event.remove(sync, "before_commit", refuse)


def _changed_links(state: InstanceState[Any]) -> list[RelationshipProperty[Any]]:
    """Many-to-many relationships of `state` whose links change (association rows)."""
    return [
        prop
        for prop in state.mapper.relationships
        if prop.secondary is not None
        and (history := state.attrs[prop.key].history)
        and (history.added or history.deleted)
    ]


@contextmanager
def _tracking(
    session: AsyncSession,
    seen: dict[InstanceState[Any], object],
    forbidden_tables: frozenset[Any],
    refused: list[str],
) -> Iterator[None]:
    """Collect every object flushed as new, changed or deleted (autoflushes included).

    Keyed by instance state, because objects may be unhashable (e.g.
    `MappedAsDataclass` models); the values keep the objects alive, since the
    session's identity map holds them only weakly. A "dirty" object counts
    when its own columns or its many-to-many links change: a one-to-many
    backref (e.g. `user.articles` after `article.author = user`) writes no
    row of its own and does not count. A link through a table in
    `forbidden_tables` (the permission association tables) is recorded in
    `refused`, whichever side made it.
    """

    def track(flushing: Session, _context: object, _instances: object) -> None:
        dirty = set(map(id, flushing.dirty))
        for obj in [*flushing.new, *flushing.deleted, *flushing.dirty]:
            state = sa_inspect(obj)
            links = _changed_links(state)
            refused.extend(p.key for p in links if p.secondary in forbidden_tables)
            if (
                id(obj) in dirty
                and not links
                and not flushing.is_modified(obj, include_collections=False)
            ):
                continue  # only a backref collection changed
            seen[state] = obj

    sync = session.sync_session
    event.listen(sync, "before_flush", track)
    try:
        yield
    finally:
        event.remove(sync, "before_flush", track)


async def _link_watch(
    request: Request, session: AsyncSession, registered: RegisteredModel
) -> tuple[_action_links.LinkWatch | None, list[Connection]]:
    """Watch the link tables when the guard can protect anyone (ADR-0031 §2).

    Returns the watch and the session's connections to the link tables'
    databases (each begun if needed); none without protection.
    """
    context = get_context(request)
    guard = context.capabilities.account_guard
    if guard is None or _protected.probe_of(request) is None:
        return None, []
    found = context.action_links.of(guard, [r.model for r in context.registry])
    mappers = {sa_inspect(registered.model), *found.mappers}
    begun = [await session.connection(bind_arguments={"mapper": m}) for m in mappers]
    connections = {c.sync_connection for c in begun if c.sync_connection is not None}
    return _action_links.LinkWatch(found), list(connections)


@contextmanager
def _watching(
    session: AsyncSession, watch: _action_links.LinkWatch | None, connections: list[Connection]
) -> Iterator[None]:
    """Pass every statement on the session's connections to `watch` while the action runs.

    A connection the session begins meanwhile (another engine) is watched
    too, from its first statement; one begun again (a savepoint) is watched
    once. Every listener is removed, whatever the action raised.
    """
    if watch is None:
        yield
        return
    watched: set[Connection] = set()

    def attach(connection: Connection) -> None:
        if connection not in watched:
            watch.listen(connection)
            watched.add(connection)

    def begun(_session: Session, _transaction: object, connection: Connection) -> None:
        attach(connection)

    for connection in connections:
        attach(connection)
    sync = session.sync_session
    event.listen(sync, "after_begin", begun)
    try:
        yield
    finally:
        event.remove(sync, "after_begin", begun)
        for connection in watched:
            watch.remove(connection)


def _registered_for(registry: Registry, obj: object) -> RegisteredModel | None:
    """Return the registered model of `obj`: its own class, else the closest base."""
    candidates = [r for r in registry if isinstance(obj, r.model)]
    if not candidates:
        return None
    return max(candidates, key=lambda r: len(r.model.__mro__))  # the most derived class


def _protected_row(
    state: InstanceState[Any],
    guard: AccountGuard | None,
    rules: EscalationRules | None,
    protected: set[Any],
) -> bool:
    """Return whether `state` is a row of an account, group or permission table.

    Checked by mapped table, not only by class: another class mapped onto the
    same tables (an association object, a read model) writes the same rows.
    """
    model = state.mapper.class_
    if set(state.mapper.tables) & protected:
        return True
    if rules is not None and rules.side_of(model) is not None:
        return True
    if guard is None:
        return False
    if guard.guards(model):
        return True
    try:
        guard.check_model(model)  # refuses other mappings of the account table
    except ConfigurationError:
        return True
    return False


async def _check_affected(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    found: ResolvedAction,
    *,
    affected: dict[InstanceState[Any], object],
    refused: list[str],
    linked: _action_links.LinkWatch | None,
    scope: Scope,
) -> None:
    """Re-check every row the action added or changed (B1); refuse account rows.

    Rows of the admin account, group and permission models must change only
    through the account guard and the escalation rules (500: a host bug).
    Links to protected accounts (`linked`, both directions) are refused with
    ``409 protected_account`` (ADR-0031 §2); a link-table statement the watch
    cannot analyse is a ``500`` (fails closed).
    """
    context = get_context(request)
    guard, rules = context.capabilities.account_guard, context.escalation
    if refused:
        logger.warning(
            "Action %s on %s changed permission links; refused.", found.name, registered.identity
        )
        raise ApiError(500, "internal_error")
    if linked is not None:
        if linked.unnamed:
            logger.warning(
                "Action %s on %s issued a link-table statement FastStudio cannot analyse; refused.",
                found.name,
                registered.identity,
            )
            raise ApiError(500, "internal_error")
        await _protected.refuse_protected(request, session, linked.ids)
    protected: set[Any] = set()
    if rules is not None:
        protected.update(rules.tables)
        for side_model in rules.models.values():
            protected.update(sa_inspect(side_model).tables)
    keys: dict[str, tuple[RegisteredModel, list[Key]]] = {}
    for state, obj in affected.items():
        # First, also for deletes: account rows change only through the guard.
        if _protected_row(state, guard, rules, protected):
            logger.warning(
                "Action %s on %s changed an account or permission row; refused.",
                found.name,
                registered.identity,
            )
            raise ApiError(500, "internal_error")
        if state.deleted or state.was_deleted or state.transient:
            continue  # gone: nothing left to re-check
        target = _registered_for(context.registry, obj)
        if target is not None:
            keys.setdefault(target.identity, (target, []))[1].append(key_of(target, obj))
    for target, pks in keys.values():
        await scope.require_contains(session, target, pks)


@router.post("/models/{identity}/actions/{name}", response_model=ActionResponse)
async def run_action(
    request: Request, registered: ModelDep, name: str, session: DbSession, user: CurrentUser
) -> ActionResponse:
    """Run a bulk or row action on the selected records, all or nothing."""
    # Model view first: no probing of action names or keys on a model one cannot view.
    if registered.identity not in await viewable(request):
        raise ApiError(403, "forbidden")
    found = registered.actions.get(name)
    if found is None:
        raise ApiError(404, "not_found")
    if not await action_allowed(request, registered, found):
        raise ApiError(403, "forbidden")
    keys = await _selected_keys(request, registered)
    if not all(key_fits(registered, key) for key in keys):
        raise ApiError(404, "not_found")  # no row can have it: a missing key, before any SQL
    scope = Scope(request)
    released: _lifecycle.Held = []
    async with writing(session, registered.identity, f"action {name}"):
        objects = await _lock_selected(session, registered, keys, await scope.where(registered))
        if len(objects) != len(keys):
            raise ApiError(404, "not_found")  # missing or outside the admin's visibility
        await _authorize_rows(request, registered, found, objects)
        sink = _audit.sink_of(request)
        before = (
            []
            if sink is None
            else [
                (
                    key_of(registered, o),
                    await _audit.snapshot(session, request, registered, o),
                    await audit_links(
                        session, request, registered, getattr(o, registered.pk_field)
                    ),
                )
                for o in objects
            ]
        )
        if found.function is None:
            released = [pair for o in objects for pair in _lifecycle.held(registered, o)]
            message: str | None = await _delete_selected(
                request, session, registered, objects, user
            )
        else:
            affected: dict[InstanceState[Any], object] = {sa_inspect(o): o for o in objects}
            refused: list[str] = []
            rules = get_context(request).escalation
            tables = rules.tables if rules is not None else frozenset()
            linked, connections = await _link_watch(request, session, registered)
            with (
                _tracking(session, affected, tables, refused),
                _watching(session, linked, connections),
            ):
                message = await _run_host_action(request, session, registered, found, objects)
                await session.flush()
            await _check_affected(
                request,
                session,
                registered,
                found,
                affected=affected,
                refused=refused,
                linked=linked,
                scope=scope,
            )
        if sink is not None:
            await _record_objects(request, session, sink, registered, found, objects, before, user)
    # Only `delete_selected` deletes files; custom actions leave them to pruneuploads.
    await _lifecycle.release(session, get_context(request).storage, registered, released)
    return ActionResponse(message=message, count=len(objects))


async def _record_objects(  # noqa: PLR0917 - one call site
    request: Request,
    session: AsyncSession,
    sink: AuditSink,
    registered: RegisteredModel,
    found: ResolvedAction,
    objects: list[object],
    before: list[tuple[Key, _audit.Snapshot, dict[str, list[object] | None]]],
    user: Any,  # noqa: ANN401 - AuthenticatedUser
) -> None:
    """One event per selected object, from snapshots taken before the action (B6).

    Changes the action made to other objects are not attributed (ADR-0016 §5).
    """
    for obj, (key, old, old_links) in zip(objects, before, strict=True):
        state = sa_inspect(obj)
        effect: Effect | None
        if state.deleted or state.was_deleted:
            changes = {
                **_audit.deleted(old),
                **_audit.link_changes(request, registered, {}, old_links),
            }
            effect = "deleted"
        else:
            added, removed = _audit.link_delta(
                old_links,
                await audit_links(session, request, registered, getattr(obj, registered.pk_field)),
            )
            changes = {
                **_audit.diff(old, await _audit.snapshot(session, request, registered, obj)),
                **_audit.link_changes(request, registered, added, removed),
            }
            effect = "updated" if changes else None
        event = _audit.http_event(
            request,
            user,
            f"action:{found.name}",
            effect=effect,
            model=registered.identity,
            key=key,
            changes=changes,
        )
        await _audit.record_change(session, sink, event)
