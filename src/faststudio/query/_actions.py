"""Statements that load and lock the records an action runs on (ADR-0015)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy import ColumnElement, Select, Update, select, update
from sqlalchemy import inspect as sa_inspect

from faststudio.query._list import attribute
from faststudio.registry import RegisteredModel


def selected_rows_statement(
    registered: RegisteredModel,
    keys: Sequence[object],
    criterion: ColumnElement[bool],
    *,
    lock: bool,
) -> Select[Any]:
    """Select the chosen records within `criterion` in key order (`FOR UPDATE` if `lock`).

    Locking in primary-key order keeps two concurrent actions from deadlocking
    on the same rows.
    """
    pk = attribute(registered, registered.pk_field)
    statement = select(registered.model).where(pk.in_(list(keys)), criterion).order_by(pk.asc())
    # `OF` the model only: joined-eager relationships add outer joins PostgreSQL cannot lock.
    return statement.with_for_update(of=registered.model) if lock else statement


def touch_rows_statement(
    registered: RegisteredModel, keys: Sequence[object], criterion: ColumnElement[bool]
) -> Update:
    """SQLite's write lock for an action: a no-change `UPDATE` of the scoped selected rows.

    Only rows within `criterion` are touched, so host `ON UPDATE` triggers never
    fire on rows the admin cannot see. The primary key and every `onupdate`
    column are set to themselves, so SQLAlchemy `onupdate` defaults are not
    bumped. With joined-table inheritance the base table is updated, through a
    subquery on the mapped entity (the criterion may name child-table columns;
    no multi-table `UPDATE ... FROM`, which SQLite lacks before 3.33).
    """
    base = sa_inspect(registered.model).base_mapper
    table = base.local_table
    base_pk = base.primary_key[0]
    pk = attribute(registered, registered.pk_field)
    scoped = select(pk).where(pk.in_(list(keys)), criterion)
    unchanged: dict[str, Any] = {base_pk.key: base_pk}
    unchanged.update({c.key: c for c in table.columns if c.onupdate is not None})
    return update(table).where(base_pk.in_(scoped)).values(unchanged)
