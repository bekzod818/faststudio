"""The accounts a custom action's statements link or unlink (ADR-0031 §2, threat model T15).

Watched at the statement level: while the action runs, every ``INSERT``,
``UPDATE`` and ``DELETE`` construct executed on the action session's
connections passes `LinkWatch.before_execute`. ORM flushes (collections,
association objects, many-to-one relationships, cascades and delete-orphan),
ORM-enabled and legacy bulk operations and Core statements all reach a
connection that way.

A *link table* is the `secondary` of a relationship whose target or owner
the account guard covers, found once per `Admin` (`LinkTables`) as `Table`
objects; statements are matched by table name, whatever class or registry
writes them. Its *account columns* hold an account's key. For every statement on a link table:

- ``INSERT``: the account values of every row (``VALUES`` and parameters,
  executemany included);
- ``UPDATE`` and ``DELETE``: the account values of every row the statement
  matches, read on the same connection with the same parameters before it
  runs (``SELECT ... WHERE <its WHERE> FOR UPDATE``, with its schema
  translation), plus the new values an ``UPDATE`` sets. Where the driver
  reports a reliable row count, a statement that changed another number of
  rows than the pre-read matched (a volatile ``WHERE``) fails closed.

A ``DELETE`` on a table a link table references with ``ON DELETE CASCADE``
(or ``SET NULL``/``SET DEFAULT``) names the account values of the link rows
the database removes with it, read through the link joined on its ``WHERE``.

A statement that involves a link table or a table a link cascades from
(as its target, in a ``FROM`` or a subquery, as a ``SET`` key, through an
alias; matched by name, case-folded and whatever the schema) is analysed
only in its plain form: one ``INSERT``, ``UPDATE`` or ``DELETE`` on the
registered `Table` itself (another `Table` object of that name fails
closed), without an alias, a prefix such as ``OR REPLACE``, a CTE or other
nested DML, ``INSERT ... FROM SELECT`` or an upsert, and with ``SET`` keys
of the target only. An ``INSERT`` or ``UPDATE`` on such a table whose model
declares SQLite ``ON CONFLICT REPLACE`` (`sqlite_on_conflict*`) may delete
rows, and fails closed too. Any other form marks the
action `unnamed`: refused, fails closed. So does a SQL expression as a value,
an account value the statement leaves to a default (or an ``onupdate``),
parameters given with a multi-row ``VALUES``, an account with a composite
key, and a link column that is not the account's key. A parameter named
after an account column is recorded alongside a literal value, as it
overrides the literal's bind. Textual SQL (`text()`, ``exec_driver_sql``) is
not analysed.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import (
    BindParameter,
    ClauseElement,
    Column,
    ColumnClause,
    ColumnElement,
    Connection,
    CursorResult,
    Delete,
    Executable,
    ForeignKeyConstraint,
    FromClause,
    Insert,
    Table,
    TableClause,
    Update,
    event,
)
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.engine.default import DefaultDialect
from sqlalchemy.engine.events import ConnectionEvents
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.orm import Mapper, QueryableAttribute, RelationshipProperty, registry
from sqlalchemy.sql.base import DialectKWArgs
from sqlalchemy.sql.expression import CTE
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
    #: Watched tables whose SQLite conflict clause is ``REPLACE`` (a write may delete rows).
    replacing: frozenset[FromClause] = frozenset()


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
        frozenset(table for table in found.keys() | cascades.keys() if _replacing(table)),
    )


def _replacing(table: FromClause) -> bool:
    """Whether `table` declares SQLite ``ON CONFLICT REPLACE`` (table, constraint or column)."""
    if not isinstance(table, Table):
        return False
    declared: list[DialectKWArgs] = [table, *table.constraints, *table.columns]
    return any(
        key.startswith("sqlite_on_conflict") and str(value).upper() == "REPLACE"
        for element in declared
        for key, value in element.dialect_kwargs.items()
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


def _joined_twice(conn: Connection) -> bool:
    """Whether `conn` dispatches to connection events through nested joins.

    So does a connection of an option engine: ``Engine.execution_options()``
    and FastStudio's sync-engine wrapper (ADR-0027). SQLAlchemy < 2.0.38 then
    refuses per-connection listeners, as its check looks one join up only;
    later versions follow the joins to the root, as this does. The private
    names are imported here, so a SQLAlchemy without them still imports
    FastStudio (`ImportError`, or `AttributeError` for another shape).
    """
    from sqlalchemy.event.base import _Dispatch, _JoinedDispatcher  # noqa: PLC0415

    dispatch = conn.dispatch
    if not isinstance(dispatch, _JoinedDispatcher) or not isinstance(
        dispatch.parent, _JoinedDispatcher
    ):
        return False
    parent: object = dispatch.parent
    while isinstance(parent, _JoinedDispatcher):
        parent = parent.parent
    return isinstance(parent, _Dispatch) and parent._events is ConnectionEvents


def _past_refusal(
    conn: Connection,
    identifier: str,
    fn: Callable[..., None],
    refused: InvalidRequestError,
    *,
    remove: bool,
) -> None:
    """Add (or remove) the listener SQLAlchemy < 2.0.38 refused, as later versions add it.

    Only for a connection `_joined_twice`; otherwise, or when SQLAlchemy's
    private event names are missing or shaped otherwise, `refused` is raised:
    the action does not run unwatched.
    """
    try:
        from sqlalchemy.event.registry import _EventKey  # noqa: PLC0415

        if not _joined_twice(conn):
            raise refused
        key = _EventKey(conn, identifier, fn, conn)
        if remove:
            key.remove()
        else:
            key.listen()
    except (ImportError, AttributeError) as error:
        raise refused from error


def _listen(conn: Connection, identifier: str, fn: Callable[..., None]) -> None:
    """``event.listen(conn, ...)``, also where SQLAlchemy < 2.0.38 refuses `conn`."""
    try:
        event.listen(conn, identifier, fn)
    except InvalidRequestError as refused:
        _past_refusal(conn, identifier, fn, refused, remove=False)


def _remove(conn: Connection, identifier: str, fn: Callable[..., None]) -> None:
    """``event.remove(conn, ...)``, for a listener `_listen` added."""
    try:
        event.remove(conn, identifier, fn)
    except InvalidRequestError as refused:
        _past_refusal(conn, identifier, fn, refused, remove=True)


@dataclass
class LinkWatch:
    """The account ids an action's statements link or unlink."""

    found: Found
    ids: set[str] = field(default_factory=set)
    unnamed: bool = False
    #: Names (case-folded, schema ignored) of every link table and table a link cascades from.
    _watched: frozenset[str] = field(init=False)
    _known: set[FromClause] = field(init=False)
    #: ``UPDATE``/``DELETE`` statements on a link table, run but not yet checked, with the
    #: number of rows their pre-read matched. A statement that raised keeps its entry until it
    #: runs again (`handle_error` cannot be listened to per connection).
    _pending: list[tuple[ClauseElement, int]] = field(init=False, default_factory=list)

    def __post_init__(self) -> None:
        tables = self.found.tables.keys() | self.found.cascades.keys()
        self._watched = frozenset(_name(t) for t in tables if isinstance(t, TableClause))
        self._known = tables

    def listen(self, conn: Connection) -> None:
        """Watch the statements run on `conn`: both listeners or, raising, neither."""
        _listen(conn, "before_execute", self.before_execute)
        try:
            _listen(conn, "after_execute", self.after_execute)
        except BaseException:
            _remove(conn, "before_execute", self.before_execute)
            raise

    def remove(self, conn: Connection) -> None:
        """Stop watching `conn`."""
        _remove(conn, "before_execute", self.before_execute)
        _remove(conn, "after_execute", self.after_execute)

    def after_execute(
        self, conn: Connection, clause: object, multiparams: Sequence[Any], *rest: object
    ) -> None:
        """Refuse a link ``UPDATE``/``DELETE`` that changed other rows than its pre-read matched.

        The pre-read evaluates the statement's ``WHERE`` again, so a volatile
        one (``random()``) can match other rows: the row counts must agree,
        where the driver reports a reliable count (`after_execute` event;
        `rest` is its parameters, execution options and result).
        """
        found = next((each for each in reversed(self._pending) if each[0] is clause), None)
        if found is None:
            return
        self._pending.remove(found)
        result = rest[-1]
        if not isinstance(result, CursorResult) or not _counts(conn, clause, multiparams):
            return
        if result.rowcount != found[1]:
            self.unnamed = True

    def before_execute(
        self,
        conn: Connection,
        clause: object,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
        execution_options: Mapping[str, Any],
    ) -> None:
        """Record the accounts of a statement on a link table (`before_execute` event)."""
        if not isinstance(clause, ClauseElement):
            return
        try:
            top = self._plain(clause)
            if top is None:
                return
            reads = _read_options(top, execution_options)
            if isinstance(top, Delete):
                self._cascaded(conn, top, multiparams, params, reads)
            if top.table in self.found.tables:
                self._record(conn, top, multiparams, params, reads)
        except _OpaqueError:
            self.unnamed = True

    def _plain(self, clause: ClauseElement) -> Insert | Update | Delete | None:
        """Return the statement to analyse; refuse any but the plain form on a watched table.

        A statement that writes and involves a link table or a table a link
        cascades from (as its target, in a ``FROM``, a ``SET`` key, a
        subquery or a CTE) is analysed only when it is a single ``INSERT``,
        ``UPDATE`` or ``DELETE`` on the registered `Table` itself (not another
        `Table` object of its name): no alias, no prefix, no
        CTE or other nested DML, no ``INSERT ... FROM SELECT`` or upsert, and
        ``SET`` keys of the target only. Anything else fails closed.
        """
        elements = [e for e in iterate(clause) if isinstance(e, ClauseElement)]
        writes = [e for e in elements if isinstance(e, Insert | Update | Delete)]
        if not writes:
            return None
        sets = _set_pairs(clause) if isinstance(clause, Update) else []
        if not any(_name(table) in self._watched for table in _tables(elements, sets)):
            return None
        if not isinstance(clause, Insert | Update | Delete) or len(writes) != 1:
            raise _OpaqueError  # DML nested in a CTE or a query
        if any(isinstance(e, CTE) for e in elements) or clause._prefixes:
            raise _OpaqueError  # e.g. INSERT OR REPLACE deletes rows it does not show
        if not isinstance(clause.table, Table):
            raise _OpaqueError  # an alias, a join or a lightweight table()
        if _name(clause.table) in self._watched and clause.table._deannotate() not in self._known:
            raise _OpaqueError  # another Table object for a watched name (reflected, or twice)
        if not isinstance(clause, Delete) and clause.table in self.found.replacing:
            raise _OpaqueError  # ON CONFLICT REPLACE: the write may delete conflicting rows
        if isinstance(clause, Insert) and (
            clause.select is not None or clause._post_values_clause is not None
        ):
            raise _OpaqueError  # INSERT ... FROM SELECT, or an upsert that may update rows
        for key, _ in sets:
            if not isinstance(key, str) and not _on_table(key, clause.table):
                raise _OpaqueError  # a multi-table UPDATE setting another table's column
        return clause

    def _cascaded(
        self,
        conn: Connection,
        statement: Delete,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
        reads: dict[str, Any],
    ) -> None:
        """Record the accounts of link rows the database removes with the deleted rows."""
        for link, constraint in self.found.cascades.get(statement.table, ()):
            query = cascaded_links_statement(
                statement, link, constraint, _links_of(self.found.tables[link])
            )
            for each in _param_sets(multiparams, params):
                for row in conn.execute(query, each, execution_options=reads):
                    self.ids.update(str(value) for value in row if value is not None)

    def _record(
        self,
        conn: Connection,
        statement: Insert | Update | Delete,
        multiparams: Sequence[Any],
        params: Mapping[str, Any],
        reads: dict[str, Any],
    ) -> None:
        links = _links_of(self.found.tables[statement.table])
        sets = _param_sets(multiparams, params)
        if isinstance(statement, Insert):
            values = list(_inserted(statement, links, sets))
        else:
            rows = _matched(conn, statement, links, sets, reads)
            # A run that failed past its pre-read left its entry (the ORM reuses statements).
            self._pending = [each for each in self._pending if each[0] is not statement]
            self._pending.append((statement, len(rows)))
            values = [value for row in rows for value in row]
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


def _on_table(key: object, table: Table) -> bool:
    """Whether a ``SET`` key is a column of `table` (ORM-annotated copies are the same table)."""
    element = key.expression if isinstance(key, QueryableAttribute) else key
    if not isinstance(element, Column) or not isinstance(element.table, Table):
        return False
    return element.table._deannotate() is table._deannotate()


def _tables(elements: list[ClauseElement], sets: list[tuple[Any, object]]) -> Iterator[TableClause]:
    """Every table a statement involves, through aliases and column references too."""
    columns = [e for e in elements if isinstance(e, ColumnClause)]
    columns.extend(key for key, _ in sets if isinstance(key, ColumnClause))
    for element in elements:
        if isinstance(element, TableClause):
            yield element
    for column in columns:
        if column.table is not None:
            yield from (e for e in iterate(column.table) if isinstance(e, TableClause))


def _name(table: TableClause) -> str:
    """Return a table's name, case-folded and without its schema (matching over-refuses)."""
    return table.name.casefold()


def _inserted(
    statement: Insert, links: list[Column[Any]], sets: list[dict[str, Any]]
) -> Iterator[object]:
    if statement._multi_values:
        if any(sets):
            raise _OpaqueError  # a parameter may override a row's literal (``account_id_m0``)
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
            if link.key in each:
                yield each[link.key]  # named after the column: a SET value, or a literal's bind
            if link.key in given:
                yield _resolve(given[link.key], each)
            elif link.key not in each and (
                link.onupdate is not None or link.server_onupdate is not None
            ):
                raise _OpaqueError  # set by a default the statement does not show


def _row(
    given: dict[str, object], links: list[Column[Any]], each: dict[str, Any]
) -> Iterator[object]:
    for link in links:
        if link.key in each:
            yield each[link.key]  # also overrides a literal, whose bind takes the column key
        if link.key in given:
            yield _resolve(given[link.key], each)
        elif link.key not in each:
            raise _OpaqueError  # left to a default or the database: its value is not known


def _matched(
    conn: Connection,
    statement: Update | Delete,
    links: list[Column[Any]],
    sets: list[dict[str, Any]],
    reads: dict[str, Any],
) -> list[tuple[object, ...]]:
    """Read the account values of the rows `statement` changes, before it runs."""
    query = matched_links_statement(statement, links)
    return [
        tuple(row) for each in sets for row in conn.execute(query, each, execution_options=reads)
    ]


def _read_options(statement: Executable, given: Mapping[str, Any]) -> dict[str, Any]:
    """Return the execution options a pre-read shares with `statement` (schema translation)."""
    options = {**statement.get_execution_options(), **given}
    translate = options.get("schema_translate_map")
    return {} if translate is None else {"schema_translate_map": translate}


def _counts(conn: Connection, clause: object, multiparams: Sequence[Any]) -> bool:
    """Whether the driver reports a reliable row count for `clause` (as the ORM checks it)."""
    dialect = conn.dialect
    if len(multiparams) > 1:
        return dialect.supports_sane_multi_rowcount
    if isinstance(clause, Update | Delete) and clause._returning:
        return isinstance(dialect, DefaultDialect) and bool(
            dialect.supports_sane_rowcount_returning
        )
    return dialect.supports_sane_rowcount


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
