"""Loading records and building `Row` responses (shared by read and write routes)."""

from __future__ import annotations

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio.api._many import many_values
from faststudio.api._scope import Scope
from faststudio.api._serialize import parse_pk, relation_labels, to_row
from faststudio.api.errors import ApiError
from faststudio.query._list import attribute
from faststudio.registry import RegisteredModel, Registry
from faststudio.schemas.contract import Row


async def load_or_404(
    session: AsyncSession, registered: RegisteredModel, pk: str, criterion: ColumnElement[bool]
) -> object:
    """Load one record of `registered` by its URL key within `criterion`, or raise 404.

    A row outside the admin's visibility (ADR-0014) is a 404, like a missing one.
    """
    key = parse_pk(registered, pk)
    if key is None:
        raise ApiError(404, "not_found")
    statement = select(registered.model).where(
        attribute(registered, registered.pk_field) == key, criterion
    )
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
) -> Row:
    """`Row` with every visible field and relation labels (keys for hidden targets)."""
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
    )
