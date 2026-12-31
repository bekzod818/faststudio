"""Write API: create, update and delete records (M8, threat model T5)."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Iterable
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response
from pydantic import ValidationError
from sqlalchemy import Column, ColumnElement, select, true
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import DataError, IntegrityError, StatementError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute
from sqlalchemy.orm.exc import StaleDataError

from faststudio._i18n import BUILTIN_LOCALES, Label, Text
from faststudio.api import _audit, _lifecycle, _protected
from faststudio.api._authz import allowed, require, resolve_permissions, viewable
from faststudio.api._db_errors import is_lock_conflict
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._escalation import check_escalation
from faststudio.api._limits import write_limit
from faststudio.api._many import affected_fields, bind_to
from faststudio.api._paths import API_PREFIX
from faststudio.api._records import detail_row, load_or_404
from faststudio.api._scope import Scope
from faststudio.api._serialize import Key, encode_value, key_of, stored_key_bounds, to_row
from faststudio.api._uploads import token_key
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.errors import ApiError, Issue, plain_message, validation_issues
from faststudio.auth.backend import AuthenticatedUser
from faststudio.auth.guard import (
    AccountGuard,
    PostWriteCheck,
    WriteIntent,
    WriteRefused,
    _refusal_code,
)
from faststudio.auth.permissions import cached_permissions
from faststudio.introspection._fields import Relation
from faststudio.query._files import key_stored_statement
from faststudio.query._keys import column_holds
from faststudio.query._list import attribute
from faststudio.query._many import (
    INSERT_CHUNK_SIZE,
    chunks,
    delete_links_statement,
    delete_links_to_statement,
    existing_keys_statement,
    insert_links_statement,
    link_sources_statement,
    link_targets_statement,
    linked_keys_statement,
    locked_keys_statement,
    touch_record_statement,
)
from faststudio.query._write import dependents_statements, exists_statement
from faststudio.registry import RegisteredModel, Registry
from faststudio.schemas._dynamic import WriteSchema
from faststudio.schemas._meta import hidden_target
from faststudio.schemas.contract import Row

logger = logging.getLogger("faststudio.api")
# Every route resolves the admin's permissions first (ADR-0011 §5; route test), right
# after counting the write (ADR-0031 §3; route test).
router = APIRouter(
    prefix=API_PREFIX,
    dependencies=[Depends(current_user), Depends(write_limit), Depends(resolve_permissions)],
)

#: Largest accepted request body (bytes).
MAX_BODY_BYTES = 1024 * 1024


def _invalid(issues: list[Issue]) -> ApiError:
    return ApiError(422, "validation_error", details=issues)


async def _read_body(request: Request) -> bytes:
    """Read a JSON body of at most MAX_BODY_BYTES, also when no length is declared."""
    content_type = request.headers.get("content-type", "")
    if content_type.split(";", 1)[0].strip().lower() != "application/json":
        raise _invalid([Issue(loc=["body"], msg=Text("issue.body_not_json"), type="content_type")])
    declared = request.headers.get("content-length", "")
    if declared.isascii() and declared.isdigit() and int(declared) > MAX_BODY_BYTES:
        raise ApiError(413, "payload_too_large")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise ApiError(413, "payload_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


async def _validated(request: Request, schema: type[WriteSchema]) -> dict[str, Any]:
    """Return only the fields the client sent, validated by the write schema."""
    body = await _read_body(request)
    try:
        model = schema.model_validate_json(body)
    except ValidationError as exc:
        # `ctx` only translates the message; `validation_issues` never sends it.
        errors = exc.errors(include_input=False, include_url=False)
        raise _invalid(validation_issues(errors)) from None
    return model.submitted()


def _to_python(registered: RegisteredModel, sent: dict[str, Any]) -> dict[str, Any]:
    """Convert adapted fields with their adapter's `to_python` (ADR-0019 §6).

    `ValueError` and `TypeError` refuse the value (422 with the field in
    `loc`, the value not echoed); anything else is a 500. Logs name the
    model, field and exception type, never the value.
    """
    issues: list[Issue] = []
    result = dict(sent)
    for name, value in sent.items():
        spec = registered.field_specs.get(name)
        if spec is None or spec.adapter is None or value is None:
            continue
        try:
            result[name] = spec.adapter.to_python(value)
        except (ValueError, TypeError):
            issues.append(Issue(loc=[name], msg=Text("issue.invalid_value"), type="value_error"))
        except Exception as exc:
            logger.error(
                "Field adapter to_python failed on %s.%s: %s",
                getattr(spec.column.table, "name", registered.identity),
                name,
                type(exc).__name__,
            )
            raise ApiError(500, "internal_error") from None
    if issues:
        raise _invalid(issues)
    return result


async def _resolve_uploads(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    user: AuthenticatedUser,
    sent: dict[str, Any],
    *,
    obj: object | None = None,
) -> dict[str, Any]:
    """Replace upload tokens with the keys they carry (ADR-0023 §6).

    A token must be valid, unexpired and issued to this admin for this model
    and field (422 otherwise, never saying which check failed). The record's
    own key again (a retried PATCH) leaves the field unchanged. A key that any
    row already stores, visible or not, is refused: one key, one row.
    """
    files = {
        name: token
        for name, token in sent.items()
        if token is not None
        and (spec := registered.field_specs.get(name)) is not None
        and spec.upload is not None
    }
    if not files:
        return sent
    context = get_context(request)
    result = dict(sent)
    issues: list[Issue] = []
    for name, token in files.items():
        key = token_key(context, token, user_id=user.id, identity=registered.identity, field=name)
        if key is None:
            msg = Text("issue.upload_invalid")
            issues.append(Issue(loc=[name], msg=msg, type="upload_invalid"))
            continue
        if obj is not None and getattr(obj, name) == key:
            del result[name]
            continue
        column = registered.field_specs[name].column
        if bool((await session.execute(key_stored_statement(column, key))).scalar_one()):
            msg = Text("issue.upload_in_use")
            issues.append(Issue(loc=[name], msg=msg, type="upload_in_use"))
            continue
        result[name] = key
    if issues:
        raise _invalid(issues)
    return result


def _refuse_hidden_targets(
    registry: Registry, registered: RegisteredModel, sent: dict[str, Any], visible: frozenset[str]
) -> None:
    """Relations to models the admin may not view are readonly for them (A1).

    Refused like any readonly field, before the existence check, which would
    otherwise tell whether a key exists in a model they were denied.
    """
    issues: list[Issue] = []
    for name in sent:
        spec = registered.field_specs.get(name)
        many = registered.many_to_many.get(name)
        relation = (
            spec.relation
            if spec is not None
            else Relation(many.link.target_pk, many.link.value_type)
            if many is not None
            else None
        )
        if relation is not None and hidden_target(relation, registry, visible):
            msg = Text("pydantic.extra_forbidden")  # as for a misspelled field (T5)
            issues.append(Issue(loc=[name], msg=msg, type="extra_forbidden"))
    if issues:
        raise _invalid(issues)


def _minimal_row(
    registered: RegisteredModel, obj: object, values: dict[str, Any], many: dict[str, list[Any]]
) -> Row:
    """Describe the created record to an admin who may not view the model (A6).

    Only the primary key and the submitted fields: no labels, no other values.
    """
    keys = {
        name: [encode_value(registered.many_to_many[name].link.value_type, key) for key in keys]
        for name, keys in many.items()
    }
    return to_row(registered, obj, list(values), {}, many=keys)


def _key_bounds(registry: Registry, column: Column[Any]) -> tuple[int | None, int | None] | None:
    """Return the stored bounds of a registered model's decimal key `column` (#179), or None."""
    target = registry.target_of(column)
    return None if target is None else stored_key_bounds(target)


def _target_holds(registry: Registry, relation: Relation, value: object) -> bool:
    """Whether the relation's target key column can hold `value` (#181, #191).

    The foreign-key column's own checks (#176) use its own type; a target key
    with a narrower type would round the value onto another row, or overflow
    in the driver when the existence check binds it with the target's type.
    A registered target's stored bounds apply (MySQL's `DECIMAL(10,0)`, #179).
    """
    stored = _key_bounds(registry, relation.target)
    return column_holds(relation.target.type, value, stored=stored)


async def _check_relations(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    values: dict[str, Any],
    *,
    scope: Scope,
    obj: object | None = None,
) -> None:
    """Every foreign-key value must exist; a new one also among rows the admin may see.

    Existence is checked for every sent value, as in v0.2. The target's
    visibility (ADR-0014) applies only to a value that changes: on an update,
    sending back the stored value never fails because its target has since
    left the admin's scope. A new value outside the scope is 422 `foreign_key`,
    the same answer as a missing one. So is a value the target key column
    cannot hold exactly, refused without querying the target (#181).
    """
    issues: list[Issue] = []
    for name, value in values.items():
        relation = registered.field_specs[name].relation
        if relation is None or value is None:
            continue
        if not _target_holds(registry, relation, value):
            issues.append(Issue(loc=[name], msg=Text("issue.foreign_key"), type="foreign_key"))
            continue
        target = registry.target_of(relation.target)
        changed = obj is None or getattr(obj, name) != value
        if target is None:
            statement = exists_statement(relation.target, value, true())
        else:
            pk = attribute(target, target.pk_field)
            criterion = await scope.where(target) if changed else true()
            statement = exists_statement(pk, value, criterion, target.model)
        if (await session.execute(statement)).first() is None:
            issues.append(Issue(loc=[name], msg=Text("issue.foreign_key"), type="foreign_key"))
    if issues:
        raise _invalid(issues)


def _split_many(
    registered: RegisteredModel, values: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, list[Any]]]:
    """Separate column values from many-to-many key lists (ADR-0010)."""
    many = {name: values[name] for name in registered.many_to_many if name in values}
    columns = {name: value for name, value in values.items() if name not in many}
    return columns, many


async def _visible_keys(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    name: str,
    keys: list[Any],
    *,
    scope: Scope | None,
) -> set[object]:
    """Which of `keys` exist as targets of the field (only rows in `scope`, when given).

    A key the target key column or the association column cannot hold is never
    found, and never bound: it would overflow in the driver, in this query or
    in the insert of the link (#191).
    """
    link = registered.many_to_many[name].link
    stored = _key_bounds(registry, link.target_pk)
    keys = [
        key
        for key in keys
        if column_holds(link.target_pk.type, key, stored=stored)
        and column_holds(link.remote_fk.type, key)
    ]
    target = registry.target_of(link.target_pk)
    column: ColumnElement[Any] | InstrumentedAttribute[Any]
    criterion: ColumnElement[bool]
    if target is None:
        column, criterion = link.target_pk, true()
    else:
        column = attribute(target, target.pk_field)
        criterion = true() if scope is None else await scope.where(target)
    found: set[object] = set()
    for chunk in chunks(keys):
        rows = await session.scalars(
            existing_keys_statement(column, chunk, criterion),
            bind_arguments=bind_to(registered.model),
        )
        found.update(rows.all())
    return found


async def _check_many(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    many: dict[str, list[Any]],
    *,
    scope: Scope | None,
) -> None:
    """Every key must exist as a target (within `scope` when given): 422 `foreign_key`.

    Called with `scope=None` for every sent key (the v0.2 existence check), and
    with the admin's scope for the keys a write adds (ADR-0014): keys already
    linked are sent back unchanged, also when their target has since left the
    admin's visibility. A key outside the scope is 422, like a missing one.
    With SQLite's `PRAGMA foreign_keys` off this is the only guard against links
    to missing rows; inserts racing a concurrent delete still fail with 409 where
    the database enforces foreign keys.
    """
    issues: list[Issue] = []
    for name, keys in many.items():
        found = await _visible_keys(session, registry, registered, name, keys, scope=scope)
        if any(key not in found for key in keys):
            issues.append(Issue(loc=[name], msg=Text("issue.foreign_key"), type="foreign_key"))
    if issues:
        raise _invalid(issues)


async def _lock_record(session: AsyncSession, registered: RegisteredModel, pk: object) -> None:
    """Serialize concurrent link writes to the same record without changing its row.

    PostgreSQL and MySQL/MariaDB: `SELECT ... FOR UPDATE` on the record's row,
    so host `ON UPDATE` triggers never fire for a links-only write. A second
    writer waits; it then reads the first writer's links under READ COMMITTED
    (PostgreSQL's default), InnoDB REPEATABLE READ (locking read) and
    SERIALIZABLE (aborted with 409). Under PostgreSQL REPEATABLE READ its
    snapshot stays stale, so concurrent link edits of one record may merge
    (documented limitation).

    SQLite has no `FOR UPDATE`: a no-change `UPDATE` takes the database write
    lock (SQLite `ON UPDATE` triggers on the record's table do fire). Other
    dialects are assumed to honour `FOR UPDATE` (FastStudio supports SQLite,
    PostgreSQL and MySQL/MariaDB).
    """
    link = next(iter(registered.many_to_many.values())).link
    bind = bind_to(registered.model)
    if session.get_bind(mapper=bind["mapper"]).dialect.name == "sqlite":
        await session.execute(touch_record_statement(link, pk), bind_arguments=bind)
    else:
        await session.execute(
            select(link.local_pk).where(link.local_pk == pk).with_for_update(),
            bind_arguments=bind,
        )


async def _current_links(
    session: AsyncSession,
    registered: RegisteredModel,
    pk: object,
    many: dict[str, list[Any]],
) -> dict[str, set[object]]:
    """Lock the record and read the current links of each sent field.

    The record is locked first, so the links are read after any concurrent
    link write committed: two replaces of the same field never merge, and
    identical concurrent adds never store a duplicate pair. A field with more
    than `max_items` links (also after a concurrent write) is refused with 422
    `truncated`, because a partial list must never be written back.
    """
    if not many:
        return {}
    bind = bind_to(registered.model)
    await _lock_record(session, registered, pk)
    current: dict[str, set[object]] = {}
    truncated: list[Issue] = []
    for name in many:
        field = registered.many_to_many[name]
        rows = (
            await session.scalars(
                locked_keys_statement(field.link, pk, field.max_items + 1), bind_arguments=bind
            )
        ).all()
        # Conservative: duplicate rows (written by other code) count toward the limit.
        if len(rows) > field.max_items:
            truncated.append(
                Issue(
                    loc=[name],
                    msg=Text("issue.links_truncated", count=field.max_items),
                    type="truncated",
                )
            )
            continue
        current[name] = set(rows)
    if truncated:
        raise _invalid(truncated)
    return current


def _added(many: dict[str, list[Any]], current: dict[str, set[object]]) -> dict[str, list[Any]]:
    """Keys each field gains, in the order sent."""
    return {
        name: [key for key in keys if key not in current.get(name, set())]
        for name, keys in many.items()
    }


async def _scoped_fields(
    registry: Registry, registered: RegisteredModel, many: dict[str, list[Any]], scope: Scope
) -> dict[str, list[Any]]:
    """Return the fields of `many` whose target has a visibility criterion (with keys)."""
    scoped: dict[str, list[Any]] = {}
    for name, keys in many.items():
        target = registry.target_of(registered.many_to_many[name].link.target_pk)
        if keys and target is not None and await scope.criterion(target) is not None:
            scoped[name] = keys
    return scoped


async def _check_scoped_keys(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    scoped: dict[str, list[Any]],
    *,
    current: dict[str, set[object]],
    scope: Scope,
) -> None:
    """Check fields whose target has `visible_rows`, in one pass under the record lock.

    Keys already linked need only exist (they may have left the scope since);
    added keys must be visible. Every field's issues are raised together, so
    the 422 details never tell a hidden key from a missing one (ADR-0014).
    """
    issues: list[Issue] = []
    for name, keys in scoped.items():
        linked = [key for key in keys if key in current.get(name, set())]
        new = [key for key in keys if key not in current.get(name, set())]
        found = await _visible_keys(session, registry, registered, name, linked, scope=None)
        found |= await _visible_keys(session, registry, registered, name, new, scope=scope)
        if any(key not in found for key in keys):
            issues.append(Issue(loc=[name], msg=Text("issue.foreign_key"), type="foreign_key"))
    if issues:
        raise _invalid(issues)


async def _hidden_links(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    current: dict[str, set[object]],
    scope: Scope,
) -> dict[str, set[object]]:
    """Return current links whose targets the admin may not see (kept on replace; ADR-0014)."""
    hidden: dict[str, set[object]] = {}
    for name, keys in current.items():
        target = registry.target_of(registered.many_to_many[name].link.target_pk)
        if not keys or target is None or await scope.criterion(target) is None:
            continue
        visible = await _visible_keys(session, registry, registered, name, list(keys), scope=scope)
        hidden[name] = keys - visible
    return hidden


async def _apply_links(
    session: AsyncSession,
    registered: RegisteredModel,
    pk: object,
    many: dict[str, list[Any]],
    current: dict[str, set[object]],
    *,
    keep: dict[str, set[object]] | None = None,
) -> dict[str, list[object]]:
    """Make each field's links the sent keys, plus `keep` (links to hidden targets).

    Deletes the removed links and inserts the added ones. Returns, per field,
    every key whose link changed (added or removed): the counterpart rows the
    scope re-check covers (ADR-0014 B1).
    """
    bind = bind_to(registered.model)
    added = _added(many, current)
    changed: dict[str, list[object]] = {}
    for name, keys in many.items():
        field = registered.many_to_many[name]
        kept = (keep or {}).get(name, set())
        removed = sorted(current.get(name, set()) - set(keys) - kept, key=repr)
        changed[name] = [*added[name], *removed]
        for chunk in chunks(removed):
            await session.execute(
                delete_links_statement(field.link, pk, chunk), bind_arguments=bind
            )
        for chunk in chunks(added[name], INSERT_CHUNK_SIZE):  # two bound parameters per key
            await session.execute(
                insert_links_statement(field.link, pk, chunk), bind_arguments=bind
            )
    return changed


async def _check_scope(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    key: Key,
    changed: dict[str, list[object]],
    *,
    scope: Scope,
) -> None:
    """Refuse a write that leaves its row, or a linked counterpart, out of scope (B1).

    After the flush and before the commit: the row itself, and the target rows
    of links added or removed (a criterion may depend on links).
    """
    await scope.require_contains(session, registered, [key])
    for name, keys in changed.items():
        target = registry.target_of(registered.many_to_many[name].link.target_pk)
        if target is not None:  # many-to-many targets have single-column keys (ADR-0010)
            await scope.require_contains(session, target, [(k,) for k in keys])


async def _check_escalation(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    intent: WriteIntent,
    added: dict[str, list[Any]],
) -> None:
    """Apply the escalation rules (ADR-0011 §6) before the account guard."""
    context = get_context(request)
    await check_escalation(
        session,
        capabilities=context.capabilities,
        rules=context.escalation,
        actor=cached_permissions(request),
        registered=registered,
        intent=intent,
        added=added,
    )


def _account_link_ids(
    guard: AccountGuard, registered: RegisteredModel, keys: dict[str, Iterable[object]]
) -> set[str]:
    """Return the keys among `keys` (per many-to-many field) that are accounts (ADR-0031 §2).

    Those of fields whose target the account guard covers, as account ids.
    """
    return {
        str(key)
        for name, field_keys in keys.items()
        if guard.guards(registered.many_to_many[name].link.target_model)
        for key in field_keys
    }


async def _refuse_protected_write(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    *,
    pk: object | None,
    links: dict[str, Iterable[object]],
) -> None:
    """Refuse a create or update that touches a protected account (ADR-0031 §2).

    The record itself when the guard covers its model and it exists (`pk`),
    and the account keys of every link the write adds or removes. Asked on
    the stored state, after the escalation rules and before any change.
    """
    guard = get_context(request).capabilities.account_guard
    if guard is None or _protected.probe_of(request) is None:
        return
    ids = _account_link_ids(guard, registered, links)
    if pk is not None and guard.guards(registered.model):
        ids.add(str(pk))
    await _protected.refuse_protected(request, session, ids)


async def delete_protection_ids(
    request: Request, session: AsyncSession, registered: RegisteredModel, pk: object
) -> set[str]:
    """Return the account ids a delete of the row `pk` touches (ADR-0031 §2).

    The row itself when the guard covers its model, and the account keys of
    every link `_delete_links` would remove: the targets of the row's own
    fields and the owners of fields pointing at it, whichever side is the
    account model. Read on the stored state, before anything is deleted.
    """
    guard = get_context(request).capabilities.account_guard
    if guard is None or _protected.probe_of(request) is None:
        return set()
    ids = {str(pk)} if guard.guards(registered.model) else set()
    for item in affected_fields(get_context(request).registry, registered):
        link, bind = item.many.link, bind_to(item.owner.model)
        statements = [
            *(
                [link_targets_statement(link, pk)]
                if item.own and guard.guards(link.target_model)
                else []
            ),
            *(
                [link_sources_statement(link, pk)]
                if item.pointing and guard.guards(item.owner.model)
                else []
            ),
        ]
        for statement in statements:
            keys = (await session.scalars(statement, bind_arguments=bind)).all()
            ids.update(str(key) for key in keys)
    return ids


async def _delete_links(
    session: AsyncSession, registry: Registry, registered: RegisteredModel, pk: object
) -> None:
    """Remove the links of opted-in many-to-many fields that involve the row `pk`.

    The same fields `GET .../links` counts (ADR-0010 §6, `affected_fields`).
    """
    for item in affected_fields(registry, registered):
        bind = bind_to(item.owner.model)
        if item.own:
            await session.execute(delete_links_statement(item.many.link, pk), bind_arguments=bind)
        if item.pointing:
            await session.execute(
                delete_links_to_statement(item.many.link, pk), bind_arguments=bind
            )


def _checked_text(raw: Text) -> Label | None:
    """Render `raw` once per built-in locale; a frozen copy if every text is clean.

    The copy holds the strings that were checked, so nothing of the host's
    object (a subclass, a parameter of its own type, a replaced `params`) is
    read again after the check. None when a text needs cleaning or fails to
    render.
    """
    try:
        texts = {locale: raw.render(locale) for locale in BUILTIN_LOCALES}
    except Exception:  # a host render that raises or recurses (a cycle): cleaned English
        return None
    if any(plain_message(text) != text for text in texts.values()):
        return None
    return Label(texts["en"], texts, texts["en"])


def refusal_error(exc: WriteRefused) -> ApiError:
    """Map a host's `WriteRefused` to its `409` (ADR-0030 §2, H5).

    The code is checked again here: a subclass may skip `WriteRefused.__init__`,
    and an off-contract code would let host text pass for one of FastStudio's
    own codes. That is a logged `500`; the caller rolls the write back either
    way. A host message is cleaned like an action's (`plain_message`).
    FastStudio's own `Text` is sent as a frozen copy of its texts, checked
    clean in every built-in locale; otherwise as cleaned English.
    """
    code = _refusal_code(getattr(exc, "code", None))
    if code is None:
        logger.error(
            "%s carries a code outside RefusalCode (last_admin, self_lockout); "
            "the write was refused and rolled back",
            type(exc).__name__,
        )
        return ApiError(500, "internal_error")
    raw: object = getattr(exc, "message", None)
    # FastStudio's own guard texts keep their translation, as a frozen copy of
    # what was checked; anything else is sent as cleaned English.
    if type(raw) is Text:
        checked = _checked_text(raw)
        if checked is not None:
            return ApiError(409, code, checked)
        return ApiError(409, code, plain_message(str.__str__(raw)))
    return ApiError(409, code, plain_message(raw if isinstance(raw, str) else None))


@asynccontextmanager
async def writing(session: AsyncSession, label: str, action: str) -> AsyncIterator[None]:
    """Run a write and commit it, mapping failures to contract errors.

    The body applies the change and flushes it, so database errors and guard
    refusals both surface here, before the commit. Nothing is logged with
    values: database error messages contain SQL and row data.
    """
    try:
        yield
        await session.commit()
    except ApiError:
        await session.rollback()
        raise
    except WriteRefused as exc:
        await session.rollback()
        raise refusal_error(exc) from None
    except StaleDataError:
        # The row was deleted by a concurrent request after it was loaded.
        await session.rollback()
        logger.info("Concurrent change on %s %s", action, label)
        raise ApiError(409, "conflict") from None
    except StatementError as exc:
        await session.rollback()
        logger.info(
            "Database error on %s %s: %s (%s)",
            action,
            label,
            type(exc).__name__,
            type(exc.orig).__name__,
        )
        if isinstance(exc, IntegrityError) or is_lock_conflict(exc):
            # Lock races (another request wrote the same rows first) are
            # conflicts too, never server errors.
            raise ApiError(409, "conflict") from None
        if isinstance(exc, DataError):
            issue = Issue(loc=["body"], msg=Text("issue.database_rejected"), type="database")
            raise _invalid([issue]) from None
        raise ApiError(500, "internal_error") from None


async def _require_visible(request: Request, registered: RegisteredModel, obj: object) -> None:
    """Answer 404 for a record the object-level view hook hides, as retrieve does.

    Only asked when the admin may view the model: without view (create or
    delete without view, A6) there is no record-level visibility to apply.
    """
    if registered.identity in await viewable(request) and not await allowed(
        request, registered, "view", obj
    ):
        raise ApiError(404, "not_found")


async def _guard(
    request: Request, session: AsyncSession, user: AuthenticatedUser, intent: WriteIntent
) -> PostWriteCheck | None:
    """Ask the auth backend's account guard about this write (ADR-0009)."""
    guard = get_context(request).capabilities.account_guard
    if guard is None or not guard.guards(intent.model):
        return None
    return await guard.before_write(session, user, intent)


async def _account_protected(
    request: Request, session: AsyncSession, registered: RegisteredModel, obj: object
) -> bool:
    """`Row.account_protected` of a written record of the account model (ADR-0031 §2)."""
    if not _protected.covers(request, registered.model):
        return False
    account = str(getattr(obj, registered.pk_field))
    return account in await _protected.protected_ids(request, session, [account])


@router.post("/models/{identity}/items", status_code=201, response_model=Row)
async def create_item(
    request: Request, registered: ModelDep, session: DbSession, user: CurrentUser
) -> Row:
    """Create a record from the writable fields of the request body.

    Without view permission the response is a minimal `Row` (A6).
    """
    await require(request, registered, "create")
    registry, visible = get_context(request).registry, await viewable(request)
    scope = Scope(request)
    sent = _to_python(registered, await _validated(request, registered.create_schema))
    sent = await _resolve_uploads(request, session, registered, user, sent)
    _refuse_hidden_targets(registry, registered, sent, visible)
    values, many = _split_many(registered, sent)
    await _check_relations(session, registry, registered, values, scope=scope)
    await _check_many(session, registry, registered, many, scope=scope)  # every key is added
    obj = registered.model(**values)
    async with writing(session, registered.identity, "create"):
        intent = WriteIntent(model=registered.model, obj=obj, action="create", changes=sent)
        await _check_escalation(request, session, registered, intent, many)
        # A new account is never protected yet; its links to accounts may be.
        await _refuse_protected_write(request, session, registered, pk=None, links=dict(many))
        check = await _guard(request, session, user, intent)
        session.add(obj)
        await session.flush()
        pk_value = getattr(obj, registered.pk_field)
        changed = await _apply_links(session, registered, pk_value, many, {})
        if check is not None:
            await check()
        # Also without view: the new row must be one the admin could see (B1).
        await _check_scope(
            session, registry, registered, key_of(registered, obj), changed, scope=scope
        )
        if (sink := _audit.sink_of(request)) is not None:
            after = await _audit.snapshot(session, request, registered, obj)
            changes = {
                **_audit.created(after),
                **_audit.link_changes(request, registered, many, {}),
            }
            event = _audit.http_event(
                request,
                user,
                "create",
                effect="created",
                model=registered.identity,
                key=key_of(registered, obj),
                changes=changes,
            )
            await _audit.record_change(session, sink, event)
    await session.refresh(obj)
    if registered.identity not in visible:
        return _minimal_row(registered, obj, values, many)
    flagged = await _account_protected(request, session, registered, obj)
    return await detail_row(
        session, registry, registered, obj, visible, scope=scope, account_protected=flagged
    )


@router.patch("/models/{identity}/items/{pk}", response_model=Row)
async def update_item(
    request: Request, registered: ModelDep, pk: str, session: DbSession, user: CurrentUser
) -> Row:
    """Change the writable fields sent in the body; primary keys never change."""
    await require(request, registered, "edit")
    scope = Scope(request)
    obj = await load_or_404(session, registered, pk, await scope.where(registered))
    await _require_visible(request, registered, obj)
    await require(request, registered, "edit", obj)
    registry, visible = get_context(request).registry, await viewable(request)
    sent = _to_python(registered, await _validated(request, registered.update_schema))
    sent = await _resolve_uploads(request, session, registered, user, sent, obj=obj)
    _refuse_hidden_targets(registry, registered, sent, visible)
    values, many = _split_many(registered, sent)
    await _check_relations(session, registry, registered, values, scope=scope, obj=obj)
    pk_value = getattr(obj, registered.pk_field)
    # Fields with a scoped target are checked once, under the lock (no oracle in
    # the 422 details); the others exactly as in v0.2, before it.
    scoped = await _scoped_fields(registry, registered, many, scope)
    plain = {name: keys for name, keys in many.items() if name not in scoped}
    await _check_many(session, registry, registered, plain, scope=None)
    sink = _audit.sink_of(request)
    # Replaced or cleared files; the record's own key again was dropped above.
    # Read without a lock: if another request replaces the file meanwhile, its
    # new file may be left for pruneuploads (never one still in use).
    released = _lifecycle.held(registered, obj, values)
    if sent:
        async with writing(session, registered.identity, "update"):
            # Lock and read the links first: the escalation rules need what is added,
            # and only added keys must be visible (ADR-0014).
            current = await _current_links(session, registered, pk_value, many)
            # Taken before any change (B6): autoflush cannot hide what was there.
            before = (
                None if sink is None else await _audit.snapshot(session, request, registered, obj)
            )
            added = _added(many, current)
            await _check_scoped_keys(
                session, registry, registered, scoped, current=current, scope=scope
            )
            keep = await _hidden_links(session, registry, registered, current, scope)
            # The guard sees many-to-many fields too, as lists of keys (ADR-0010 §5):
            # the keys the field will hold, kept hidden links included.
            changes = {
                **sent,
                **{
                    name: [*keys, *sorted(keep[name] - set(keys), key=repr)]
                    for name, keys in many.items()
                    if keep.get(name)
                },
            }
            intent = WriteIntent(model=registered.model, obj=obj, action="update", changes=changes)
            await _check_escalation(request, session, registered, intent, added)
            # On the stored state, before any setattr: renaming a protected account
            # out of the list is itself refused.
            removed = {
                name: current.get(name, set()) - set(keys) - keep.get(name, set())
                for name, keys in many.items()
            }
            await _refuse_protected_write(
                request,
                session,
                registered,
                pk=pk_value,
                links={name: [*added[name], *removed[name]] for name in many},
            )
            check = await _guard(request, session, user, intent)
            for name, value in values.items():
                setattr(obj, name, value)
            changed = await _apply_links(session, registered, pk_value, many, current, keep=keep)
            await session.flush()
            if check is not None:
                await check()
            await _check_scope(
                session, registry, registered, key_of(registered, obj), changed, scope=scope
            )
            if sink is not None and before is not None:
                after = await _audit.snapshot(session, request, registered, obj)
                removed_keys = {name: sorted(keys, key=repr) for name, keys in removed.items()}
                event = _audit.http_event(
                    request,
                    user,
                    "update",
                    effect="updated",
                    model=registered.identity,
                    key=key_of(registered, obj),
                    changes={
                        **_audit.diff(before, after),
                        **_audit.link_changes(request, registered, added, removed_keys),
                    },
                )
                await _audit.record_change(session, sink, event)
        await _lifecycle.release(session, get_context(request).storage, registered, released)
        await session.refresh(obj)
    # Edit implies view (ADR-0011 §2), so the full record is returned.
    flagged = await _account_protected(request, session, registered, obj)
    return await detail_row(
        session, registry, registered, obj, visible, scope=scope, account_protected=flagged
    )


@router.delete("/models/{identity}/items/{pk}", status_code=204)
async def delete_item(
    request: Request, registered: ModelDep, pk: str, session: DbSession, user: CurrentUser
) -> Response:
    """Delete one record.

    Links of opted-in many-to-many fields involving the record (its own fields
    and fields of other models pointing at it) are removed in the same
    transaction (ADR-0010 §6). Otherwise the delete is refused with 409 while an
    ORM relationship it would touch still has related rows (one-to-many,
    many-to-many that is not opted in, or many-to-one with a delete cascade), so
    ORM cascades do not change rows of other models. Rows added concurrently
    between this check and the flush are not covered; database foreign-key
    rules still apply and also give 409.
    """
    await require(request, registered, "delete")
    obj = await load_or_404(session, registered, pk, await Scope(request).where(registered))
    await _require_visible(request, registered, obj)
    await require(request, registered, "delete", obj)
    sink = _audit.sink_of(request)
    released = _lifecycle.held(registered, obj)
    async with writing(session, registered.identity, "delete"):
        key = key_of(registered, obj)
        pk_value = getattr(obj, registered.pk_field)  # links: single-column keys only
        before = None if sink is None else await _audit.snapshot(session, request, registered, obj)
        links = {} if sink is None else await audit_links(session, request, registered, pk_value)
        check = await delete_record(request, session, registered, obj, user)
        await session.flush()
        if check is not None:
            await check()
        if sink is not None and before is not None:
            event = _audit.http_event(
                request,
                user,
                "delete",
                effect="deleted",
                model=registered.identity,
                key=key,
                changes={
                    **_audit.deleted(before),
                    **_audit.link_changes(request, registered, {}, links),
                },
            )
            await _audit.record_change(session, sink, event)
    await _lifecycle.release(session, get_context(request).storage, registered, released)
    return Response(status_code=204)


async def audit_links(
    session: AsyncSession, request: Request, registered: RegisteredModel, pk: object
) -> dict[str, list[object] | None]:
    """Return the record's links of each opted-in many-to-many field, for the audit log.

    Only keys the acting admin may see (ADR-0014). A field with more than
    `max_items` links is `None`: listed in part, it would name wrong keys.
    Read in the change's transaction, before and after it.
    """
    registry, scope = get_context(request).registry, Scope(request)
    bind = bind_to(registered.model)
    links: dict[str, list[object] | None] = {}
    for name, field in registered.many_to_many.items():
        statement = linked_keys_statement(field.link, pk, field.max_items + 1)
        keys = list((await session.scalars(statement, bind_arguments=bind)).all())
        if len(keys) > field.max_items:
            links[name] = None
            continue
        target = registry.target_of(field.link.target_pk)
        if keys and target is not None and await scope.criterion(target) is not None:
            visible = await _visible_keys(session, registry, registered, name, keys, scope=scope)
            keys = [key for key in keys if key in visible]
        links[name] = keys
    return links


async def delete_record(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    obj: object,
    user: AuthenticatedUser,
    *,
    protection_checked: bool = False,
) -> PostWriteCheck | None:
    """Delete one loaded, authorized record (also used by `delete_selected`, ADR-0015).

    Refuses with 409 when it touches a protected account (ADR-0031 §2; unless
    the caller already asked, `protection_checked`), removes its opted-in
    links, refuses with 409 while other rows still reference it, then runs
    the escalation rules and the account guard. The caller flushes and runs
    the returned post-write check.
    """
    registry = get_context(request).registry
    pk = getattr(obj, registered.pk_field)
    if not protection_checked:
        # On the stored state: before the links it reads go.
        ids = await delete_protection_ids(request, session, registered, pk)
        await _protected.refuse_protected(request, session, ids)
    await _delete_links(session, registry, registered, pk)
    for statement in dependents_statements(sa_inspect(registered.model), obj):
        if (await session.execute(statement)).first() is not None:
            raise ApiError(409, "conflict", Text("error.still_referenced"))
    # After the related-records check, so a refused delete never locks admin rows.
    intent = WriteIntent(model=registered.model, obj=obj, action="delete", changes={})
    await _check_escalation(request, session, registered, intent, {})
    check = await _guard(request, session, user, intent)
    await session.delete(obj)
    return check
