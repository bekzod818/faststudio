"""Row-level visibility: each model's `visible_rows` criterion (ADR-0014).

`Scope` asks a `ModelAdmin.visible_rows` hook at most once per request and
model, validates the answer, and hands the criterion to the statement
builders in `faststudio.query`, which all take it as a required argument.
"""

from __future__ import annotations

from typing import Any

from fastapi import Request
from sqlalchemy import Boolean, ColumnElement, select, true
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.types import NullType

from faststudio.api.errors import ApiError
from faststudio.query._list import keys_in_scope_statement
from faststudio.query._many import CHUNK_SIZE, chunks
from faststudio.registry import RegisteredModel

#: `request.state` attribute caching criteria by model identity.
_STATE_KEY = "faststudio_scopes"
_UNSET: Any = object()


def validated_criterion(registered: RegisteredModel, result: object) -> ColumnElement[bool] | None:
    """Accept only ``None`` or a SQL criterion on the model's own tables.

    Anything else is a host bug: `TypeError`, so the request fails closed (500)
    instead of guessing. Python booleans are never coerced. Other tables must
    appear only inside subqueries (`EXISTS`, `IN`): at the top level they would
    become a cartesian filter that can expose rows.
    """
    if result is None:
        return None
    if (
        isinstance(result, bool)
        or not isinstance(result, ColumnElement)
        or not isinstance(result.type, (Boolean, NullType))
    ):
        msg = (
            f"{registered.admin_class.__name__}.visible_rows() must return a SQLAlchemy "
            f"criterion (a boolean expression) or None, not {type(result).__name__}."
        )
        raise TypeError(msg)
    mapper = sa_inspect(registered.model)
    own = set(mapper.tables)
    froms = select(*mapper.primary_key).where(result).get_final_froms()
    if any(from_ not in own for from_ in froms):
        msg = (
            f"{registered.admin_class.__name__}.visible_rows() may use only the model's own "
            "tables at the top level; put other tables in an EXISTS or IN subquery."
        )
        raise TypeError(msg)
    return result


class Scope:
    """The signed-in admin's visibility criteria for one request."""

    def __init__(self, request: Request) -> None:
        self._request = request
        cache: dict[str, ColumnElement[bool] | None] | None = getattr(
            request.state, _STATE_KEY, None
        )
        if cache is None:
            cache = {}
            setattr(request.state, _STATE_KEY, cache)
        self._cache = cache

    async def criterion(self, registered: RegisteredModel) -> ColumnElement[bool] | None:
        """Return the model's criterion, or ``None`` when the admin sees every row."""
        cached = self._cache.get(registered.identity, _UNSET)
        if cached is not _UNSET:
            result: ColumnElement[bool] | None = cached
            return result
        answer: object = await registered.admin_class.visible_rows(self._request)
        criterion = validated_criterion(registered, answer)
        self._cache[registered.identity] = criterion
        return criterion

    async def where(self, registered: RegisteredModel) -> ColumnElement[bool]:
        """Return the criterion for statement builders (`true()` for every row)."""
        criterion = await self.criterion(registered)
        return true() if criterion is None else criterion

    async def require_contains(
        self, session: AsyncSession, registered: RegisteredModel, keys: list[tuple[object, ...]]
    ) -> None:
        """Refuse a write that left any of `keys` outside the scope (B1: 403 `out_of_scope`).

        Run after the flush and before the commit. Without a criterion there is
        nothing to check.
        """
        criterion = await self.criterion(registered)
        if criterion is None or not keys:
            return
        wanted = set(keys)
        found: set[tuple[object, ...]] = set()
        size = max(1, CHUNK_SIZE // len(registered.pk_fields))  # bound parameters per statement
        for chunk in chunks(sorted(wanted, key=repr), size):
            rows = await session.execute(keys_in_scope_statement(registered, chunk, criterion))
            found.update(tuple(row) for row in rows)
        if found != wanted:
            raise ApiError(403, "out_of_scope")
