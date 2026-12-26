"""The accounts a custom action's flushes link or unlink (ADR-0031 §2, threat model T15).

Collected in the action's ``before_flush`` hook, so every ORM write counts
(autoflushes included) and the protection check runs once afterwards:

- relationship collections over an association table (`secondary`) whose
  target, or whose owner, the account guard covers: the accounts added and
  removed, from either side, with or without a backref;
- a deleted row's link collections towards accounts, read from the database
  (the unit of work removes their link rows without loading an unloaded
  collection);
- rows of a class mapped onto such an association table, new, deleted or
  repointed: the account-side key column, old and new values.

An account that one id cannot name (a composite key, or a link column that
is not the account's key) is recorded as `unnamed`, and the action is
refused (fails closed).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, FromClause
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import InstanceState, Mapper, RelationshipProperty, Session

from faststudio.api._many import bind_to
from faststudio.auth.guard import AccountGuard
from faststudio.query._many import related_keys_statement

#: An account-side link column of an association table: the account mapper
#: and, per key column of the account, the association column that holds it.
_Side = tuple[Mapper[Any], dict[ColumnElement[Any], ColumnElement[Any]]]


@dataclass
class LinkedAccounts:
    """The account ids an action's flushes link or unlink."""

    guard: AccountGuard
    ids: set[str] = field(default_factory=set)
    unnamed: bool = False

    def add(self, key: tuple[Any, ...] | None) -> None:
        """Record the account with primary key `key` (None: not stored yet)."""
        if key is None or all(value is None for value in key):
            return  # a new account: refused as an account row (ADR-0015 §8)
        if len(key) != 1:
            self.unnamed = True
            return
        self.ids.add(str(key[0]))

    def collect(
        self,
        flushing: Session,
        state: InstanceState[Any],
        links: list[RelationshipProperty[Any]],
        *,
        deleted: bool,
        new: bool,
    ) -> None:
        """Record the accounts whose links the flush of `state` adds or removes."""
        guard = self.guard
        if (links or deleted) and guard.guards(state.mapper.class_):
            self.add(state.identity)
        for prop in links:
            if guard.guards(prop.mapper.class_):
                history = state.attrs[prop.key].history
                for obj in [*history.added, *history.deleted]:
                    self.add(sa_inspect(obj).identity)
        if deleted:
            self._deleted_links(flushing, state)
        self._association_row(state, changed_only=not (deleted or new))

    def _deleted_links(self, flushing: Session, state: InstanceState[Any]) -> None:
        for prop in state.mapper.relationships:
            if (
                prop.secondary is not None
                and not prop.viewonly
                and self.guard.guards(prop.mapper.class_)
            ):
                statement = related_keys_statement(prop, state.obj())
                result = flushing.execute(statement, bind_arguments=bind_to(prop.mapper.class_))
                for row in result.all():
                    self.add(tuple(row))

    def _association_row(self, state: InstanceState[Any], *, changed_only: bool) -> None:
        mapper = state.mapper
        for account, columns in _sides_of(mapper, mapper.local_table, self.guard):
            keys = [columns.get(column) for column in account.primary_key]
            if len(keys) != 1 or keys[0] is None or not mapper.columns.contains_column(keys[0]):
                self.unnamed = True  # the row does not hold the account's (single) key
                continue
            attribute = mapper.get_property_by_column(keys[0]).key
            for value in _values(state, attribute, changed_only=changed_only):
                self.add((value,))


def _sides_of(mapper: Mapper[Any], table: FromClause, guard: AccountGuard) -> list[_Side]:
    """Return the account sides of `table` as the `secondary` of any relationship."""
    return [
        side
        for other in mapper.registry.mappers
        for prop in other.relationships
        if prop.secondary is table
        for side in _account_sides(prop, guard)
    ]


def _account_sides(prop: RelationshipProperty[Any], guard: AccountGuard) -> Iterable[_Side]:
    if guard.guards(prop.mapper.class_):
        yield prop.mapper, dict(prop.secondary_synchronize_pairs or ())
    if guard.guards(prop.parent.class_):
        yield prop.parent, dict(prop.synchronize_pairs or ())


def _values(state: InstanceState[Any], attribute: str, *, changed_only: bool) -> list[Any]:
    """Return the values of an association row's link column (its changes, or all)."""
    history = state.attrs[attribute].history
    if changed_only:
        return [*history.added, *history.deleted]
    values = [*history.added, *history.unchanged, *history.deleted]
    return values or [state.attrs[attribute].value]
