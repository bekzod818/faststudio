"""The accounts a custom action's statements link or unlink (ADR-0031 §2, threat model T15).

Watched at the statement level: while the action runs, every ``INSERT``,
``UPDATE`` and ``DELETE`` construct executed on the action session's
connections passes `LinkWatch.before_execute`. ORM flushes (collections,
association objects, many-to-one relationships, cascades and delete-orphan),
ORM-enabled and legacy bulk operations and Core statements all reach a
connection that way.

A *link table* is the `secondary` of a relationship whose target or owner
the account guard covers, found once per `Admin` (`LinkTables`) and matched
by `Table`, whatever class or registry writes it. Its *account columns* hold
an account's key. For every statement on a link table:

- ``INSERT``: the account values of every row (``VALUES`` and parameters,
  executemany included);
- ``UPDATE`` and ``DELETE``: the account values of every row the statement
  matches, read on the same connection with the same parameters before it
  runs (``SELECT ... WHERE <its WHERE> FOR UPDATE``), plus the new values an
  ``UPDATE`` sets.

A ``DELETE`` on a table a link table references with ``ON DELETE CASCADE``
(or ``SET NULL``/``SET DEFAULT``) names the account values of the link rows
the database removes with it, read through the link joined on its ``WHERE``.

A statement or link this cannot analyse marks the action `unnamed`: refused,
fails closed. That is ``INSERT ... FROM SELECT``, an upsert, a prefix such as
``OR REPLACE``, a SQL expression as a value, an account value the statement
leaves to a default (or an ``onupdate``), DML inside a CTE, a multi-table
``UPDATE`` setting a link column, an account with a composite key, and a link
column that is not the account's key. Textual SQL (`text()`,
``exec_driver_sql``) is not analysed.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import (
    BindParameter,
    ClauseElement,
    Column,
    ColumnElement,
    Connection,
    Delete,
    ForeignKeyConstraint,
    FromClause,
    Insert,
    Table,
    Update,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.orm import Mapper, QueryableAttribute, RelationshipProperty, registry
from sqlalchemy.sql.visitors import iterate

from faststudio.auth.guard import AccountGuard
from faststudio.query._many import cascaded_links_statement, matched_links_statement

#: Per link table, its account columns; None for a link no single id names.
Links = dict[FromClause, frozenset[Column[Any] | None]]

#: A link table and its foreign key whose rows the database removes with the referenced row.
Cascade = tuple[Table, ForeignKeyConstraint]

#: `ON DELETE` actions that remove (or detach) the link rows of a deleted row.
_CASCADING = frozenset({"CASCADE", "SET NULL", "SET DEFAULT"})


class _OpaqueError(Exception):
    """A statement on a link table that cannot be analysed (fails closed)."""


@dataclass(frozen=True)
class Found:
    """The link tables of a guard and the mappers whose binds reach them."""

    tables: Links
    mappers: frozenset[Mapper[Any]]
    #: Per referenced table, the link foreign keys that cascade from it.
    cascades: dict[FromClause, tuple[Cascade, ...]] = field(default_factory=dict)


@dataclass
class LinkTables:
    """The link tables of one `Admin`, found on first use (mappers are configured by then)."""

    _found: Found | None = None

    def of(self, guard: AccountGuard, models: Iterable[type[Any]]) -> Found:
        """Return the link tables of `guard`, reached from the registries of `models`."""
        if self._found is None:
            self._found = _link_tables(guard, models)
        return self._found


def _link_tables(guard: AccountGuard, models: Iterable[type[Any]]) -> Found:
    found: dict[FromClause, set[Column[Any] | None]] = {}
    mappers: set[Mapper[Any]] = set()
    for mapper in _mappers(models):
        for prop in mapper.relationships:
            if prop.secondary is None:
                continue
            for account, pairs in _account_sides(prop):
                if guard.guards(account.class_):
                    found.setdefault(prop.secondary, set()).add(_account_column(account, pairs))
                    mappers.add(prop.parent)  # the unit of work writes the links on its bind
    cascading = [
        (table, constraint)
        for table in found
        if isinstance(table, Table)
        for constraint in table.foreign_key_constraints
        if (constraint.ondelete or "").upper() in _CASCADING
    ]
    cascades: dict[FromClause, list[Cascade]] = {}
    for table, constraint in cascading:
        cascades.setdefault(constraint.referred_table, []).append((table, constraint))
    return Found(
        {table: frozenset(columns) for table, columns in found.items()},
        frozenset(mappers),
        {table: tuple(links) for table, links in cascades.items()},
    )


def _mappers(models: Iterable[type[Any]]) -> Iterator[Mapper[Any]]:
    """Every mapper of the registries `models` reach, following relationship targets."""
    seen: set[registry] = set()
    pending = [sa_inspect(model).registry for model in models]
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for mapper in current.mappers:
            yield mapper
            pending.extend(prop.mapper.registry for prop in mapper.relationships)


def _account_sides(
    prop: RelationshipProperty[Any],
) -> Iterator[tuple[Mapper[Any], Sequence[tuple[ColumnElement[Any], ColumnElement[Any]]]]]:
    yield prop.mapper, prop.secondary_synchronize_pairs or ()
    yield prop.parent, prop.synchronize_pairs or ()


def _account_column(
    account: Mapper[Any], pairs: Sequence[tuple[ColumnElement[Any], ColumnElement[Any]]]
) -> Column[Any] | None:
    """Return the link column holding `account`'s key, or None when no single one does."""
    keys = account.primary_key
    held = [link for key, link in pairs if key is keys[0]]
    if len(keys) != 1 or len(held) != 1 or not isinstance(held[0], Column):
        return None
    return held[0]


@dataclass
class LinkWatch:
    """The account ids an action's statements link or unlink."""

    found: Found
    ids: set[str] = field(default_factory=set)
    unnamed: bool = False

    def before_execute(
        self,
        conn: Connection,
        clause: object,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
        execution_options: object,
    ) -> None:
        """Record the accounts of a statement on a link table (`before_execute` event)."""
        del execution_options
        if not isinstance(clause, ClauseElement):
            return
        try:
            top = clause if isinstance(clause, Insert | Update | Delete) else None
            self._nested(clause, top)
            if isinstance(top, Update):
                self._foreign_sets(top)
            if isinstance(top, Delete):
                self._cascaded(conn, top, multiparams, params)
            if top is not None and top.table in self.found.tables:
                self._record(conn, top, multiparams, params)
        except _OpaqueError:
            self.unnamed = True

    def _nested(self, clause: ClauseElement, top: ClauseElement | None) -> None:
        """Refuse DML on a link (or cascading) table nested in `clause`, as in a CTE."""
        watched = self.found.tables.keys() | self.found.cascades.keys()
        for element in iterate(clause):
            if element is top or not isinstance(element, Insert | Update | Delete):
                continue
            if element.table in watched:
                raise _OpaqueError

    def _foreign_sets(self, statement: Update) -> None:
        """Refuse a multi-table ``UPDATE`` that sets a column of another table's link."""
        for key, _ in _set_pairs(statement):
            foreign = isinstance(key, Column) and key.table in self.found.tables
            if foreign and not _same_table(key.table, statement.table):
                raise _OpaqueError

    def _cascaded(
        self,
        conn: Connection,
        statement: Delete,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
    ) -> None:
        """Record the accounts of link rows the database removes with the deleted rows."""
        for link, constraint in self.found.cascades.get(statement.table, ()):
            query = cascaded_links_statement(
                statement, link, constraint, _links_of(self.found.tables[link])
            )
            for each in _param_sets(multiparams, params):
                for row in conn.execute(query, each):
                    self.ids.update(str(value) for value in row if value is not None)

    def _record(
        self,
        conn: Connection,
        statement: Insert | Update | Delete,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
    ) -> None:
        if statement._prefixes:
            raise _OpaqueError  # e.g. INSERT OR REPLACE: rows it may delete are not known
        links = _links_of(self.found.tables[statement.table])
        sets = _param_sets(multiparams, params)
        if isinstance(statement, Insert):
            values = list(_inserted(statement, links, sets))
        else:
            values = list(_matched(conn, statement, links, sets))
            if isinstance(statement, Update):
                values.extend(_set_values(statement, links, sets))
        self.ids.update(str(value) for value in values if value is not None)


def _links_of(columns: frozenset[Column[Any] | None]) -> list[Column[Any]]:
    """Return a link table's account columns; refuse one no single id names."""
    if None in columns:
        raise _OpaqueError
    return [column for column in columns if column is not None]


def _param_sets(multiparams: Sequence[Any], params: Mapping[str, Any]) -> list[dict[str, Any]]:
    given = list(multiparams) or [params or {}]
    if not all(isinstance(each, Mapping) for each in given):
        raise _OpaqueError
    return [dict(each) for each in given]


def _same_table(first: FromClause, second: FromClause) -> bool:
    """Compare tables, ORM-annotated copies included (they hash as the table)."""
    return hash(first) == hash(second)


def _inserted(
    statement: Insert, links: list[Column[Any]], sets: list[dict[str, Any]]
) -> Iterator[object]:
    if statement.select is not None or statement._post_values_clause is not None:
        raise _OpaqueError  # INSERT ... FROM SELECT, or an upsert that may update rows
    if statement._multi_values:
        for group in statement._multi_values:
            for row in group:
                given = (
                    _keyed(row, statement.table)
                    if isinstance(row, Mapping)
                    else dict(zip((c.key for c in statement.table.c), row, strict=False))
                )
                yield from _row(given, links, {})
        return
    given = _keyed(statement._values or {}, statement.table)
    for each in sets:
        yield from _row(given, links, each)


def _set_pairs(statement: Update) -> list[tuple[Any, object]]:
    """Return an ``UPDATE``'s ``SET`` pairs as given to the statement."""
    # SQLAlchemy 2.0 keeps `ordered_values()` apart; 2.1 keeps them in `_values`.
    ordered = vars(statement).get("_ordered_values")
    return list(ordered or (statement._values or {}).items())


def _set_values(
    statement: Update, links: list[Column[Any]], sets: list[dict[str, Any]]
) -> Iterator[object]:
    """Return the account values an ``UPDATE`` sets (none when it leaves them alone)."""
    given = _keyed(dict(_set_pairs(statement)), statement.table)
    for each in sets:
        if not given and not any(key in statement.table.c for key in each):
            raise _OpaqueError  # nothing it can read is set
        for link in links:
            if link.key in given:
                yield _resolve(given[link.key], each)
            elif link.key in each:
                yield each[link.key]  # parameters named after a column are SET values
            elif link.onupdate is not None or link.server_onupdate is not None:
                raise _OpaqueError  # set by a default the statement does not show


def _row(
    given: dict[str, object], links: list[Column[Any]], each: dict[str, Any]
) -> Iterator[object]:
    for link in links:
        if link.key in given:
            yield _resolve(given[link.key], each)
        elif link.key in each:
            yield each[link.key]
        else:
            raise _OpaqueError  # left to a default or the database: its value is not known


def _matched(
    conn: Connection,
    statement: Update | Delete,
    links: list[Column[Any]],
    sets: list[dict[str, Any]],
) -> Iterator[object]:
    """Read the account values of the rows `statement` changes, before it runs."""
    query = matched_links_statement(statement, links)
    for each in sets:
        for row in conn.execute(query, each):
            yield from row


def _keyed(values: Mapping[Any, object], table: FromClause) -> dict[str, object]:
    """Key a statement's values by column key (ORM attribute names resolved)."""
    keyed: dict[str, object] = {}
    for key, value in values.items():
        keyed[_column_key(key, table)] = value
    return keyed


def _column_key(key: object, table: FromClause) -> str:
    """Return the column key of a statement's value key (ORM statements arrive column-keyed)."""
    if isinstance(key, str):
        if key in table.c:
            return key
        raise _OpaqueError
    element = key.expression if isinstance(key, QueryableAttribute) else key
    if isinstance(element, ColumnElement) and isinstance(element.key, str):
        return element.key
    raise _OpaqueError


def _resolve(value: object, each: Mapping[str, Any]) -> object:
    """Return the value a statement writes: a literal, or a bound parameter's value."""
    if isinstance(value, BindParameter):
        if value.callable is not None:
            raise _OpaqueError
        return each.get(value.key, value.value)
    if isinstance(value, ClauseElement):
        raise _OpaqueError  # a SQL expression: its value is not known here
    return value
