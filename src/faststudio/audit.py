"""Audit log: who changed what, when, and from what (ADR-0016).

Pass a sink as ``Admin(audit_log=sink)``; :mod:`faststudio.contrib.audit`
provides one that stores events in your database. FastStudio calls
``await sink.record(session, event)``:

- for data changes (create, update, delete, actions, password changes)
  inside the change's own transaction, before the commit. If the sink
  raises, the change is rolled back and the admin gets ``500``;
- for sign-ins, failed sign-ins, sign-outs and "sign out everywhere" in a
  separate short transaction. If the sink raises, the error is logged and
  the request still completes.

Events carry only the fields the admin exposes, in their API form; secret
fields and ``ModelAdmin.audit_redact`` fields are written as ``"[redacted]"``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, Literal, Protocol, runtime_checkable

from sqlalchemy import ColumnElement, Enum, String, and_, cast, false, func, literal, or_, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.elements import ColumnElement as _ColumnElement
from sqlalchemy.sql.functions import FunctionElement
from sqlalchemy.types import Integer

if TYPE_CHECKING:
    from sqlalchemy.sql.compiler import SQLCompiler
    from starlette.requests import Request

__all__ = ["AuditEvent", "AuditSink", "visible_events"]

#: Written in place of secret and `audit_redact` values.
REDACTED = "[redacted]"
#: Written in place of a value cut to keep an event's changes within the cap.
TRUNCATED = "[truncated]"

#: An open set (ADR-0030 §2): a sink must accept a value it does not know.
#: A new value is at most 8 characters, the width of the stored column.
Source = Literal["http", "cli"]
Effect = Literal["created", "updated", "deleted"]


def _no_changes() -> Mapping[str, object]:
    return MappingProxyType({})


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditEvent:
    """One recorded event (ADR-0016 §2).

    Attributes:
        occurred_at: When it happened (aware, UTC).
        source: ``"http"`` (the admin) or ``"cli"`` (the ``faststudio`` command).
            An open set: later versions may add values of at most 8 characters.
        actor_id: The admin's id; ``None`` for the CLI and failed sign-ins.
        actor_label: The admin's username, the OS user for the CLI, or
            ``"[anonymous]"`` for failed sign-ins.
        client: The client address (HTTP) or the hostname (CLI).
        action: ``create``, ``update``, ``delete``, ``action:<name>``,
            ``set_password``, ``change_password``, ``sign_out_everywhere``,
            ``login``, ``login_failed``, ``logout``, ``export`` (a list
            downloaded as a file, ADR-0022; no key) or ``cli:<command>``.
        effect: What happened to the row: ``created``, ``updated``,
            ``deleted``, or ``None`` for events that change no row's fields.
        subject_id: The account an authentication event is about, when that
            is not the actor (failed sign-ins, CLI commands).
        subject_label: That account's username, or ``"[unknown]"``.
        submitted_username: For a failed sign-in with an unknown username,
            only when the sink sets ``record_unknown_usernames = True``.
        model: The model's identity, or ``None``.
        key: The record's primary key in its URL form, or ``None``.
        changes: ``{field: [old, new]}`` (``[None, new]`` on create,
            ``[old, None]`` on delete); many-to-many fields as
            ``{"added": [...], "removed": [...]}``.

    """

    occurred_at: datetime
    source: Source
    actor_id: str | None
    actor_label: str
    client: str | None
    action: str
    effect: Effect | None = None
    subject_id: str | None = None
    subject_label: str | None = None
    submitted_username: str | None = None
    model: str | None = None
    key: str | None = None
    changes: Mapping[str, object] = field(default_factory=_no_changes)


@runtime_checkable
class AuditSink(Protocol):
    """Receives audit events (ADR-0016).

    ``record`` runs in the session it is given. For data events that is the
    session of the change: add rows to it, never commit or roll back. A sink
    may also define ``record_unknown_usernames = True`` (store the username
    of failed sign-ins with unknown names) and
    ``async prune(session, older_than) -> int`` (``faststudio pruneaudit``).
    """

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        """Store `event` in `session`'s transaction."""


class _BinaryKey(FunctionElement[str]):
    """A key compared byte for byte: case- and pad-sensitive on every database."""

    type = String()
    inherit_cache = True
    name = "faststudio_binary_key"


@compiles(_BinaryKey)
def _binary_default(element: _BinaryKey, compiler: SQLCompiler, **kw: Any) -> str:  # noqa: ANN401
    """PostgreSQL compares deterministic collations byte for byte already."""
    return str(compiler.process(element.clauses, **kw))


@compiles(_BinaryKey, "mysql")
@compiles(_BinaryKey, "mariadb")
def _binary_mysql(element: _BinaryKey, compiler: SQLCompiler, **kw: Any) -> str:  # noqa: ANN401
    # Not `utf8mb4_bin`: it is PAD SPACE, so "abc " would equal "abc".
    return f"CAST({compiler.process(element.clauses, **kw)} AS BINARY)"


@compiles(_BinaryKey, "sqlite")
def _binary_sqlite(element: _BinaryKey, compiler: SQLCompiler, **kw: Any) -> str:  # noqa: ANN401
    return f"({compiler.process(element.clauses, **kw)}) COLLATE BINARY"


def _wire_key(column: Any) -> _ColumnElement[str] | None:  # noqa: ANN401 - a mapped column
    """Return the primary key in its URL form, or None for types without a defined cast."""
    column_type = column.type
    if isinstance(column_type, Enum):
        return None  # stored as member names, while keys use their values
    if isinstance(column_type, Integer):
        return cast(column, String)
    if isinstance(column_type, String):
        key: _ColumnElement[str] = column
        return key
    return None


def _escaped_part(part: _ColumnElement[str]) -> _ColumnElement[str]:
    """`%`, `,` and `/` escaped in SQL, like the key codec (ADR-0020 §2), `%` first."""
    for old, new in (("%", "%25"), (",", "%2C"), ("/", "%2F")):
        part = func.replace(part, old, new, type_=String)
    return part


def _record_key(columns: list[Any]) -> _ColumnElement[str] | None:
    """Return the wire form of a primary key in SQL, or None without a defined cast.

    One column: as in v0.3. Several (ADR-0020 §6): each part follows the same
    rules, compared byte for byte (`CAST AS BINARY` per part on MySQL, so
    mixed collations cannot clash), string parts escaped, joined with `,`.
    """
    if len(columns) == 1:
        return _wire_key(columns[0])
    joined: _ColumnElement[str] | None = None
    for column in columns:
        wire = _wire_key(column)
        if wire is None:
            return None  # fails closed, as for a single key of that type
        part: _ColumnElement[str] = _BinaryKey(wire)
        if isinstance(column.type, String):
            part = _escaped_part(part)
        joined = part if joined is None else joined + literal(",", String) + part
    return joined


async def visible_events(
    request: Request,
    *,
    model_column: Any,  # noqa: ANN401 - mapped columns
    key_column: Any,  # noqa: ANN401 - mapped columns
) -> ColumnElement[bool]:
    """Return the criterion selecting the audit events this admin may see (ADR-0016 §11).

    For a ``visible_rows`` hook of the model holding the events: an admin
    sees events of models they may view; for a model whose ``visible_rows``
    scopes them, only events of rows in that scope today (integer and
    string keys, also as parts of a composite key; events of models with
    other key types are hidden). Events
    without a model, such as failed sign-ins, need every permission.

    `model_column` and `key_column` are the audit model's mapped ``model``
    and ``key`` attributes (for `contrib.audit`, ``FastStudioAuditEvent.model`` and ``.key``), or
    column expressions of them.
    """
    from faststudio.api._authz import viewable  # noqa: PLC0415 - avoids an import cycle
    from faststudio.api._scope import Scope  # noqa: PLC0415
    from faststudio.api.auth import get_context  # noqa: PLC0415
    from faststudio.auth.capabilities import AllPermissions  # noqa: PLC0415
    from faststudio.auth.permissions import cached_permissions  # noqa: PLC0415

    registry = get_context(request).registry
    own_table = getattr(model_column, "table", None)
    scope = Scope(request)
    clauses: list[ColumnElement[bool]] = []
    for identity in sorted(await viewable(request)):
        registered = registry.get(identity)
        if own_table is not None and own_table in sa_inspect(registered.model).tables:
            continue  # the audit model itself: no events, and no recursion
        criterion = await scope.criterion(registered)
        if criterion is None:
            clauses.append(model_column == identity)
            continue
        columns = sa_inspect(registered.model).columns
        wire = _record_key([columns[name] for name in registered.pk_fields])
        if wire is None:
            continue  # fails closed: no defined comparison for this key type
        in_scope = select(_BinaryKey(wire)).select_from(registered.model).where(criterion)
        clauses.append(and_(model_column == identity, _BinaryKey(key_column).in_(in_scope)))
    if isinstance(cached_permissions(request), AllPermissions):
        clauses.append(model_column.is_(None))
    return or_(*clauses) if clauses else false()
