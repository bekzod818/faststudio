"""Building and recording audit events (ADR-0016; private).

Data events are recorded in the change's session and fail closed
(`record_change`); authentication events use a fresh session and fail open
(`record_auth_event`). Values come from the model's registered fields only,
in their API form, with secret and `audit_redact` fields redacted and the
whole `changes` capped at `MAX_CHANGES_BYTES`.
"""

from __future__ import annotations

import asyncio
import getpass
import hashlib
import json
import logging
import socket
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import event
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio.api._serialize import Key, encode_field, encode_key, encode_pk, encode_value
from faststudio.api.errors import ApiError
from faststudio.audit import REDACTED, TRUNCATED, AuditEvent, AuditSink, Effect

if TYPE_CHECKING:
    from sqlalchemy.orm import Session
    from starlette.requests import Request

    from faststudio.api._context import AdminContext
    from faststudio.auth.backend import AuthenticatedUser
    from faststudio.auth.guard import AccountGuard
    from faststudio.introspection._fields import FieldSpec
    from faststudio.registry import RegisteredModel, Registry

logger = logging.getLogger("faststudio.audit")

#: Largest `changes` of one event, measured as compact JSON (UTF-8 bytes).
MAX_CHANGES_BYTES = 64 * 1024
#: Longest wait for a sign-in or sign-out event's sink (B5: never block a session).
AUTH_EVENT_TIMEOUT = 5.0
ANONYMOUS = "[anonymous]"
UNKNOWN = "[unknown]"

Snapshot = dict[str, Any]


@dataclass(frozen=True, slots=True)
class _Hidden:
    """A redacted value in a snapshot: its digest, compared in memory, never emitted.

    Changes to redacted fields are still recorded, as `["[redacted]", "[redacted]"]`.
    """

    #: Never printed: a guessable value could be recovered from its hash.
    digest: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _File:
    """A file field in a snapshot: compared by stored value, recorded as `{"name": ...}`.

    Replacing `photo.png` with another `photo.png` changes the key, so it is
    recorded although the names match (ADR-0023 §12). A value that is not a
    key reads as null but is still compared, so clearing it is recorded. The
    stored value itself is never emitted.
    """

    stored: object = field(repr=False)
    wire: object


def _hidden(value: object) -> _Hidden:
    text = json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)
    return _Hidden(hashlib.sha256(text.encode()).hexdigest())


def _public(value: object) -> object:
    if isinstance(value, _File):
        return value.wire
    return REDACTED if isinstance(value, _Hidden) else value


def _context(request: Request) -> AdminContext:
    from faststudio.api.auth import get_context  # noqa: PLC0415 - avoids an import cycle

    return get_context(request)


def sink_of(request: Request) -> AuditSink | None:
    """Return the configured sink, or None when the audit log is off."""
    return _context(request).audit_log


def redacted_fields(context: AdminContext, registered: RegisteredModel) -> frozenset[str]:
    """Fields recorded as "[redacted]": the backend's secrets and `audit_redact`."""
    guard = context.capabilities.account_guard
    secret = set(guard.secret_fields(registered.model)) if guard is not None else set()
    return frozenset(secret | set(registered.audit_redact))


def _recorded_fields(registered: RegisteredModel) -> list[str]:
    """Return the registered column fields, minus deferred columns and unsupported types."""
    props = sa_inspect(registered.model).column_attrs
    return [
        name
        for name, spec in registered.field_specs.items()
        if spec.type != "unsupported" and not (name in props and props[name].deferred)
    ]


def _snapshot_sync(registered: RegisteredModel, redact: frozenset[str], obj: object) -> Snapshot:
    values: Snapshot = {}
    for name in _recorded_fields(registered):
        raw = getattr(obj, name)
        spec = registered.field_specs[name]
        if name in redact:
            values[name] = _hidden(raw if spec.upload is not None else _fingerprint(spec, raw))
        elif spec.upload is not None:
            values[name] = _File(stored=raw, wire=encode_field(spec, raw))
        else:
            values[name] = encode_field(spec, raw)
    return values


def _fingerprint(spec: FieldSpec, raw: object) -> object:
    """Return a stable form of a redacted value, only compared in memory (never emitted).

    Built-in fields use their wire form. An adapted field uses its adapter's
    `to_wire` when that works, else `repr`: a failing adapter must not turn a
    write into a 500 for a value that is hidden anyway.
    """
    if spec.adapter is None:
        return encode_field(spec, raw)
    if raw is None:
        return None
    try:
        return spec.adapter.to_wire(raw)
    except Exception:
        return repr(raw)


async def snapshot(
    session: AsyncSession, request: Request, registered: RegisteredModel, obj: object
) -> Snapshot:
    """Return the object's recorded field values now, in wire form.

    Runs synchronously inside the session, so expired attributes (server
    defaults after a flush) are loaded instead of failing.
    """
    redact = redacted_fields(_context(request), registered)

    def take(_: Session) -> Snapshot:
        return _snapshot_sync(registered, redact, obj)

    return await session.run_sync(take)


def diff(before: Snapshot, after: Snapshot) -> dict[str, object]:
    """`{field: [old, new]}` for the fields whose value changed."""
    return {
        name: [_public(before.get(name)), _public(value)]
        for name, value in after.items()
        if before.get(name) != value
    }


def created(after: Snapshot) -> dict[str, object]:
    """`{field: [None, new]}` for every recorded field of a new record."""
    return {name: [None, _public(value)] for name, value in after.items()}


def deleted(before: Snapshot) -> dict[str, object]:
    """`{field: [old, None]}` for every recorded field of a deleted record."""
    return {name: [_public(value), None] for name, value in before.items()}


#: Links of one many-to-many field, or None when there are too many to list.
Links = Mapping[str, Iterable[object] | None]


def link_changes(
    request: Request, registered: RegisteredModel, added: Links, removed: Links
) -> dict[str, object]:
    """`{field: {"added": [...], "removed": [...]}}` for many-to-many fields that changed.

    A field read only in part (`None`: more than `max_items` links) is
    recorded as "[truncated]": a partial list would name wrong keys.
    """
    redact = redacted_fields(_context(request), registered)
    changes: dict[str, object] = {}
    for name in dict.fromkeys([*added, *removed]):
        plus, minus = added.get(name, ()), removed.get(name, ())
        if name in redact and (plus is None or minus is None or [*plus, *minus]):
            changes[name] = REDACTED
            continue
        if plus is None or minus is None:
            changes[name] = TRUNCATED
            continue
        plus, minus = list(plus), list(minus)
        if not plus and not minus:
            continue
        value_type = registered.many_to_many[name].link.value_type
        changes[name] = {
            "added": [encode_value(value_type, key) for key in plus],
            "removed": [encode_value(value_type, key) for key in minus],
        }
    return changes


def link_delta(
    before: Links, after: Links
) -> tuple[dict[str, list[object] | None], dict[str, list[object] | None]]:
    """Keys each field gained and lost between two `audit_links` reads.

    A field read only in part, before or after, has no reliable delta: `None`
    (recorded as "[truncated]" when the field's links may have changed).
    """
    added: dict[str, list[object] | None] = {}
    removed: dict[str, list[object] | None] = {}
    for name in dict.fromkeys([*before, *after]):
        old, new = before.get(name, ()), after.get(name, ())
        if old is None or new is None:
            added[name] = removed[name] = None
            continue
        old, new = list(old), list(new)
        added[name] = [key for key in new if key not in old]
        removed[name] = [key for key in old if key not in new]
    return added, removed


def _size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":"), default=str).encode())


def capped(changes: Mapping[str, object]) -> dict[str, object]:
    """Cut the largest values to "[truncated]" until `changes` fits the cap.

    Applied after redaction, so a redacted value is never cut back into view.
    Each `[old, new]` side and each many-to-many entry is cut on its own.
    """
    result: dict[str, object] = {name: _copy(value) for name, value in changes.items()}
    while _size(result) > MAX_CHANGES_BYTES:
        parts = list(_parts(result))
        if not parts:
            break
        size, container, slot = max(parts, key=lambda part: part[0])
        if size <= _size(TRUNCATED):
            break  # nothing left to cut: only field names remain
        container[slot] = TRUNCATED
    return result


def _copy(value: object) -> object:
    if isinstance(value, list):
        return [*value]
    if isinstance(value, dict):
        return {key: _copy(item) for key, item in value.items()}
    return value


def _parts(changes: dict[str, object]) -> Iterable[tuple[int, Any, Any]]:
    """(size, container, slot) of every value that may be cut."""
    for name, value in changes.items():
        if isinstance(value, list):
            for index, item in enumerate(value):
                yield _size(item), value, index
        elif isinstance(value, dict):
            for key, item in value.items():
                yield _size(item), value, key
        else:
            yield _size(value), changes, name


def _event_key(key: Key | str | None) -> str | None:
    """Return a record key's wire form: a `key_of` tuple, or a single value (ADR-0020 §6)."""
    if key is None:
        return None
    if isinstance(key, tuple):
        return encode_key(key)
    return encode_pk(key)


def http_event(
    request: Request,
    user: AuthenticatedUser | None,
    action: str,
    *,
    effect: Effect | None = None,
    model: str | None = None,
    key: Key | str | None = None,
    changes: Mapping[str, object] | None = None,
    subject_id: str | None = None,
    subject_label: str | None = None,
    submitted_username: str | None = None,
) -> AuditEvent:
    """Return an event caused by an admin request."""
    from faststudio.api.auth import client_address  # noqa: PLC0415 - avoids an import cycle

    return AuditEvent(
        occurred_at=datetime.now(UTC),
        source="http",
        actor_id=None if user is None else user.id,
        actor_label=ANONYMOUS if user is None else user.username,
        client=client_address(request),
        action=action,
        effect=effect,
        subject_id=subject_id,
        subject_label=subject_label,
        submitted_username=submitted_username,
        model=model,
        key=_event_key(key),
        changes=capped(changes or {}),
    )


async def record_change(session: AsyncSession, sink: AuditSink, event: AuditEvent) -> None:
    """Record a data event in the change's transaction; any failure is a 500.

    The sink's rows are flushed here, so its database errors are never
    mistaken for the change's own (409 or 422). Nothing is logged with values.
    """
    transaction = session.sync_session.get_transaction()
    try:
        with _no_commit(session):
            await sink.record(session, event)
        if session.sync_session.get_transaction() is not transaction:
            msg = "the sink ended the change's transaction"
            raise RuntimeError(msg)
        await session.flush()
    except Exception as exc:
        logger.error(
            "Audit sink %s failed on %s %s: %s; the change was rolled back.",
            type(sink).__name__,
            event.action,
            event.model or "",
            type(exc).__name__,
        )
        raise ApiError(500, "internal_error") from None


async def record_auth_event(context: AdminContext, event: AuditEvent) -> None:
    """Record an authentication event in its own transaction; failures are only logged."""
    sink = context.audit_log
    if sink is None:
        return
    try:
        async with asyncio.timeout(AUTH_EVENT_TIMEOUT):
            async with context.session_maker() as session, session.begin():
                await sink.record(session, event)
    except Exception as exc:
        logger.error(
            "Audit sink %s failed on %s: %s; the event was not recorded.",
            type(sink).__name__,
            event.action,
            type(exc).__name__,
        )


@contextmanager
def _no_commit(session: AsyncSession) -> Iterator[None]:
    """Refuse commits by a sink: it records into the caller's transaction."""

    def refuse(_: object) -> None:
        msg = "an audit sink may not commit"
        raise RuntimeError(msg)

    sync = session.sync_session
    event.listen(sync, "before_commit", refuse)
    try:
        yield
    finally:
        event.remove(sync, "before_commit", refuse)


def account_identity(context: AdminContext) -> str | None:
    """Return the identity of the registered model holding the admins' accounts, if any."""
    return account_identity_in(context.capabilities.account_guard, context.registry)


def account_identity_in(guard: AccountGuard | None, registry: Registry) -> str | None:
    """Return the identity of the registered model `guard` guards, if any."""
    if guard is None:
        return None
    for registered in registry:
        if guard.guards(registered.model):
            return registered.identity
    return None


def _hostname() -> str:
    try:
        return socket.gethostname()
    except OSError:
        return "unknown"


def _os_user() -> str:
    try:
        return getpass.getuser()
    except Exception:
        return "unknown"


def cli_event(
    command: str,
    *,
    effect: Effect | None = None,
    model: str | None = None,
    key: Key | str | None = None,
    subject_id: str | None = None,
    subject_label: str | None = None,
    changes: Mapping[str, object] | None = None,
) -> AuditEvent:
    """Return an event of a `faststudio` command (B7): the OS user is a claimed value."""
    return AuditEvent(
        occurred_at=datetime.now(UTC),
        source="cli",
        actor_id=None,
        actor_label=_os_user(),
        client=_hostname(),
        action=f"cli:{command}",
        effect=effect,
        subject_id=subject_id,
        subject_label=subject_label,
        model=model,
        key=_event_key(key),
        changes=capped(changes or {}),
    )


class AuditFailedError(Exception):
    """The sink could not record a CLI event; the command's change is rolled back."""


async def record_cli_event(
    session: AsyncSession, sink: AuditSink | None, event: AuditEvent
) -> None:
    """Record a CLI event in the command's transaction; any failure fails the command."""
    if sink is None:
        return
    transaction = session.sync_session.get_transaction()
    try:
        with _no_commit(session):
            await sink.record(session, event)
        if session.sync_session.get_transaction() is not transaction:
            msg = "the sink ended the command's transaction"
            raise RuntimeError(msg)
        await session.flush()
    except Exception as exc:
        logger.error(
            "Audit sink %s failed on %s: %s", type(sink).__name__, event.action, type(exc).__name__
        )
        raise AuditFailedError(type(exc).__name__) from None


def unknown_usernames_allowed(sink: AuditSink) -> bool:
    """Whether the sink opted in to storing unknown usernames (ADR-0016 §7)."""
    return getattr(sink, "record_unknown_usernames", False) is True
