"""Loading records and building `Row` responses (shared by read and write routes)."""

from __future__ import annotations

from sqlalchemy import ColumnElement
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio.api._many import many_values
from faststudio.api._scope import Scope
from faststudio.api._serialize import key_fits, parse_key_string, relation_labels, to_row
from faststudio.api.errors import ApiError
from faststudio.query._list import record_statement
from faststudio.registry import RegisteredModel, Registry
from faststudio.schemas.contract import Row


async def load_or_404(
    session: AsyncSession, registered: RegisteredModel, pk: str, criterion: ColumnElement[bool]
) -> object:
    """Load one record of `registered` by its URL key within `criterion`, or raise 404.

    A row outside the admin's visibility (ADR-0014) is a 404, like a missing one;
    so is a key its column cannot hold exactly, before any SQL (#173).
    """
    key = parse_key_string(registered, pk)
    if key is None or not key_fits(registered, key):
        raise ApiError(404, "not_found")
    statement = record_statement(registered, key, criterion)
    obj: object | None = (await session.scalars(statement)).first()
    if obj is None:
        raise ApiError(404, "not_found")
    return obj


async def detail_row(
    session: AsyncSession,
    registry: Registry,
    registered: RegisteredModel,
    obj: object,
    visible: frozenset[str],
    *,
    scope: Scope,
    account_protected: bool = False,
) -> Row:
    """`Row` with every visible field and relation labels (keys for hidden targets).

    `account_protected` is the record's flag (ADR-0031 §2), asked by the caller.
    """
    fields = list(registered.fields)
    (labels,) = await relation_labels(
        session, registry, registered, [obj], fields, visible=visible, scope=scope
    )
    pk = getattr(obj, registered.pk_field)
    many = await many_values(session, registry, registered, pk, visible, scope=scope)
    return to_row(
        registered,
        obj,
        fields,
        labels,
        many=many.keys,
        many_labels=many.labels,
        truncated=many.truncated,
        account_protected=account_protected,
    )
