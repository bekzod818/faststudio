"""Statement-level watch of link tables in custom actions (ADR-0031 §2, threat model T15)."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from typing import Any, cast

import pytest
from sqlalchemy import (
    Alias,
    Boolean,
    Column,
    Connection,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    and_,
    bindparam,
    column,
    create_engine,
    delete,
    event,
    func,
    insert,
    literal,
    literal_column,
    or_,
    select,
    table,
    text,
    update,
)
from sqlalchemy.dialects import sqlite
from sqlalchemy.engine.events import ConnectionEvents
from sqlalchemy.event.base import _JoinedDispatcher
from sqlalchemy.event.registry import _EventKey
from sqlalchemy.exc import CompileError, IntegrityError, InvalidRequestError, SAWarning
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from faststudio import FlagAccountGuard
from faststudio.api import _action_links
from faststudio.api._action_links import (
    LinkTables,
    LinkWatch,
    _column_key,
    _OpaqueError,
    _replacing,
)


class _Base(DeclarativeBase):
    pass


links = Table(
    "w_links",
    _Base.metadata,
    Column("team_id", ForeignKey("w_teams.id"), primary_key=True),
    Column("account_id", ForeignKey("w_accounts.id"), primary_key=True),
)

pairs = Table(
    "w_pairs",
    _Base.metadata,
    Column("team_id", ForeignKey("w_teams.id"), primary_key=True),
    Column("code", String(10), primary_key=True),
    Column("level", Integer, primary_key=True),
    ForeignKeyConstraint(["code", "level"], ["w_ranks.code", "w_ranks.level"]),
)


flex = Table(
    "w_flex",
    _Base.metadata,
    Column("id", Integer, primary_key=True),
    Column("team_id", ForeignKey("w_teams.id", ondelete="CASCADE")),
    Column("account_id", ForeignKey("w_accounts.id"), nullable=True, onupdate=lambda: None),
)


class Account(_Base):
    __tablename__ = "w_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Rank(_Base):
    __tablename__ = "w_ranks"

    code: Mapped[str] = mapped_column(String(10), primary_key=True)
    level: Mapped[int] = mapped_column(primary_key=True)


class Team(_Base):
    __tablename__ = "w_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    accounts: Mapped[list[Account]] = relationship(secondary=links)
    ranks: Mapped[list[Rank]] = relationship(secondary=pairs)
    #: A surrogate-key link whose owner rows cascade and whose account column has `onupdate`.
    flexible: Mapped[list[Account]] = relationship(secondary=flex, viewonly=True)


class Link(_Base):
    """The link table as an entity, with an attribute named apart from its column."""

    __table__ = links

    team_id: Mapped[int]
    who: Mapped[int] = links.c.account_id  # type: ignore[assignment]


class _Guard(FlagAccountGuard):
    """Covers `Account`, and `Rank` (no single id names a rank)."""

    def guards(self, model: type[Any]) -> bool:
        return model is Rank or super().guards(model)


@pytest.fixture
def conn() -> Iterator[Connection]:
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(Account), [{"id": n} for n in range(1, 6)])
        connection.execute(insert(Team), [{"id": 1}, {"id": 2}])
        connection.execute(insert(links), [{"team_id": 1, "account_id": n} for n in (1, 2, 3)])
        connection.execute(insert(flex).values(id=1, team_id=1, account_id=4))
        yield connection
    engine.dispose()


@pytest.fixture
def watch(conn: Connection) -> Iterator[LinkWatch]:
    found = LinkTables().of(_Guard(Account, "id", ("active",)), [Team])
    assert set(found.tables) == {links, pairs, flex}
    assert found.tables[pairs] == frozenset({None})
    watched = LinkWatch(found)
    watched.listen(conn)
    yield watched
    watched.remove(conn)


def test_the_link_tables_are_found_once() -> None:
    cache = LinkTables()
    guard = FlagAccountGuard(Account, "id", ("active",))
    assert cache.of(guard, [Team]) is cache.of(guard, [])


@pytest.mark.parametrize(
    ("statement", "params", "ids"),
    [
        (insert(links).values(team_id=2, account_id=4), None, {"4"}),
        (
            insert(links),
            [{"team_id": 2, "account_id": 4}, {"team_id": 2, "account_id": 5}],
            {"4", "5"},
        ),
        (
            insert(links).values(
                [{"team_id": 2, "account_id": 4}, {"team_id": 2, "account_id": 5}]
            ),
            None,
            {"4", "5"},
        ),
        (insert(links).values([(2, 4), (2, 5)]), None, {"4", "5"}),
        (insert(links).values(team_id=2, account_id=bindparam("who")), {"who": 5}, {"5"}),
        (insert(links).values(team_id=2), {"account_id": 4}, {"4"}),
        (insert(Link).values(team_id=2, who=5), None, {"5"}),
        (delete(links).where(links.c.team_id == 1), None, {"1", "2", "3"}),
        (
            delete(links).where(links.c.account_id == bindparam("a")),
            [{"a": 1}, {"a": 2}],
            {"1", "2"},
        ),
        (delete(links), None, {"1", "2", "3"}),
        (update(links).where(links.c.account_id == 1).values(team_id=2), None, {"1"}),
        (update(links).where(links.c.account_id == 1).values(account_id=4), None, {"1", "4"}),
        (
            update(links).where(links.c.account_id == 2).ordered_values((links.c.account_id, 5)),
            None,
            {"2", "5"},
        ),
        (update(Link).where(Link.who == 3).values({Link.who: 4}), None, {"3", "4"}),
        (update(Link).where(Link.who == 3).values(who=5), None, {"3", "5"}),
        (
            update(links).where(links.c.account_id == 3).values(team_id=2),
            {"account_id": 4},
            {"3", "4"},
        ),
    ],
)
def test_the_accounts_of_every_statement_on_a_link_table(
    conn: Connection, watch: LinkWatch, statement: Any, params: Any, ids: set[str]
) -> None:
    conn.execute(statement, params)
    assert (watch.ids, watch.unnamed) == (ids, False)


@pytest.mark.parametrize(
    "statement",
    [
        insert(links).from_select(
            ["team_id", "account_id"], select(links.c.team_id + 1, links.c.account_id)
        ),
        sqlite.insert(links).values(team_id=2, account_id=4).on_conflict_do_nothing(),
        insert(links).values(team_id=2, account_id=func.abs(-4)),
        insert(links).values(team_id=2, account_id=bindparam("a", callable_=lambda: 4)),
        update(links).where(links.c.account_id == 1).values(account_id=func.abs(-4)),
        insert(pairs).values(team_id=1, code="gold", level=1),
    ],
)
def test_statements_it_cannot_analyse_fail_closed(
    conn: Connection, watch: LinkWatch, statement: Any
) -> None:
    conn.execute(statement)
    assert watch.unnamed


def test_an_unknown_column_fails_closed(conn: Connection, watch: LinkWatch) -> None:
    with pytest.raises((CompileError, SAWarning)):  # the statement itself is invalid
        conn.execute(insert(links).values(team_id=2, nobody=4))
    assert watch.unnamed


def test_positional_parameters_fail_closed(conn: Connection, watch: LinkWatch) -> None:
    watch.before_execute(conn, insert(links), [(2, 4)], {}, {})
    assert watch.unnamed


def test_a_key_that_is_no_column_fails_closed() -> None:
    with pytest.raises(_OpaqueError):
        _column_key(object(), links)


def test_other_statements_are_ignored(conn: Connection, watch: LinkWatch) -> None:
    conn.execute(select(links))
    conn.execute(update(Account).where(Account.id == 1).values(active=False))
    conn.execute(update(Account).where(literal_column("1") == 1).values(active=False))
    conn.execute(text("SELECT 1"))  # textual SQL is not analysed (documented)
    watch.before_execute(conn, object(), [], {}, {})
    other = update(Account).values(active=False).cte("other")
    watch.before_execute(conn, select(Account).add_cte(other), [], {}, {})
    watch.before_execute(conn, update(_alias(Account.__table__)).values(active=False), [], {}, {})
    assert (watch.ids, watch.unnamed) == (set(), False)


# ------------------------------------------------------------- ADR-0031 §2 review (M76)


def test_the_sqlalchemy_internals_it_reads_keep_their_shape() -> None:
    """Pin each private DML attribute the watch reads, on the installed SQLAlchemy."""
    multi = insert(links).values([{"team_id": 1, "account_id": 2}])
    assert multi._multi_values
    assert list(multi._multi_values[0][0]) == ["team_id", "account_id"]
    single = insert(links).values({"team_id": 1, links.c.account_id: 2})
    assert {key if isinstance(key, str) else key.key for key in single._values or {}} == {
        "team_id",
        "account_id",
    }
    ordered = update(links).ordered_values((links.c.account_id, 2))
    pairs_found = vars(ordered).get("_ordered_values") or list((ordered._values or {}).items())
    assert [key.key for key, _ in pairs_found] == ["account_id"]
    upsert = sqlite.insert(links).values(team_id=1, account_id=2)
    assert upsert.on_conflict_do_update(set_={"account_id": 3})._post_values_clause is not None
    assert upsert._post_values_clause is None
    assert insert(links).prefix_with("OR REPLACE")._prefixes
    assert not insert(links)._prefixes
    annotated = update(Link).table
    assert annotated is not links
    assert annotated._deannotate() is links
    assert links._deannotate() is links


@pytest.mark.parametrize(
    ("statement", "params"),
    [
        (insert(links), [{"team_id": 2}]),  # no value: a default or the database decides
        (insert(links), [{"team_id": 2, "who": 4}]),  # keyed by attribute, not column
        (insert(flex).values(team_id=2), None),
        (update(flex).where(flex.c.id == 1).values(team_id=2), None),  # `onupdate` sets it
        (update(links).where(links.c.account_id == 1), {}),  # nothing it can read is set
    ],
)
def test_missing_account_values_fail_closed(
    conn: Connection, watch: LinkWatch, statement: Any, params: Any
) -> None:
    watch.before_execute(conn, statement, params or [], {}, {})
    assert watch.unnamed


def test_an_explicit_null_account_is_allowed(conn: Connection, watch: LinkWatch) -> None:
    conn.execute(insert(flex).values(team_id=2, account_id=None))
    conn.execute(update(flex).where(flex.c.id == 1).values(team_id=2, account_id=None))
    assert (watch.ids, watch.unnamed) == ({"4"}, False)


@pytest.mark.parametrize(
    "statement",
    [
        select(links).add_cte(delete(links).where(links.c.account_id == 1).cte("gone")),
        update(Team)
        .values(id=3)
        .add_cte(insert(links).values(team_id=1, account_id=4).cte("added")),
        insert(links).prefix_with("OR REPLACE").values(team_id=1, account_id=4),
        update(links).prefix_with("OR IGNORE").where(links.c.account_id == 1).values(team_id=2),
        update(Team).where(Team.id == links.c.team_id).values({links.c.account_id: 5}),
    ],
    ids=["dml-cte-in-select", "dml-cte-in-dml", "insert-prefix", "update-prefix", "multi-table"],
)
def test_statements_hiding_link_writes_fail_closed(
    conn: Connection, watch: LinkWatch, statement: Any
) -> None:
    watch.before_execute(conn, statement, [], {}, {})
    assert watch.unnamed


def test_a_delete_cascading_to_a_link_table_names_its_accounts(
    conn: Connection, watch: LinkWatch
) -> None:
    conn.execute(delete(Team).where(Team.id == 2))
    assert (watch.ids, watch.unnamed) == (set(), False)
    watch.before_execute(conn, delete(Team).where(Team.id == 1), [], {}, {})
    assert (watch.ids, watch.unnamed) == ({"4"}, False)
    watch.ids.clear()
    watch.before_execute(conn, delete(Team), [], {}, {})  # no WHERE: every row
    assert (watch.ids, watch.unnamed) == ({"4"}, False)


# ------------------------------------------------- ADR-0031 §2 review of ffc9b0c (M76)


def _alias(table: Any, name: str | None = None) -> Alias:
    """An alias of `table` (the stubs type `.alias()` as a plain named FROM)."""
    return cast("Alias", table.alias(name))


ALIAS = _alias(links, "x")
TEAMS = _alias(Team.__table__)


def _twin(name: str, *columns: str, schema: str | None = None) -> Table:
    """Another `Table` object for a watched table (reflected, or declared twice)."""
    return Table(name, MetaData(), *(Column(c, Integer) for c in columns), schema=schema)


TWIN = _twin("w_links", "team_id", "account_id")
TWIN_TEAMS = _twin("w_teams", "id")
SCHEMA_TWIN = _twin("w_links", "team_id", "account_id", schema="main")
UPPER_TWIN = _twin("W_LINKS", "team_id", "account_id")


@pytest.mark.parametrize(
    "statement",
    [
        insert(_alias(links)).values(team_id=2, account_id=4),
        update(_alias(links)).values(team_id=2),
        delete(_alias(links, "x")),
        delete(ALIAS).where(ALIAS.c.account_id == 1),
        update(Account).where(Account.id == ALIAS.c.account_id).values({ALIAS.c.account_id: 5}),
        update(links).where(links.c.team_id == ALIAS.c.team_id).values({ALIAS.c.account_id: 5}),
        delete(_alias(Team.__table__)),  # w_flex rows cascade from it
        delete(TEAMS).where(TEAMS.c.id == 1),
        delete(table("w_links", column("account_id"))),  # a lightweight table() of a link
        update(Team).prefix_with("OR REPLACE").values(id=2),  # may delete a cascading row
        insert(Team).prefix_with("OR REPLACE").values(id=1),
        insert(Account).from_select(["id"], select(links.c.account_id + 10)),
        select(links).add_cte(update(Account).values(active=False).cte()),
        insert(TWIN).values(team_id=2, account_id=4),
        update(TWIN).where(TWIN.c.account_id == 1).values(team_id=2),
        delete(TWIN).where(TWIN.c.account_id == 1),
        delete(TWIN_TEAMS).where(TWIN_TEAMS.c.id == 1),
        delete(SCHEMA_TWIN).where(SCHEMA_TWIN.c.account_id == 1),
        delete(UPPER_TWIN).where(UPPER_TWIN.c.account_id == 1),
        delete(table("w_links", column("account_id"), schema="main")),
        delete(table("W_LINKS", column("account_id"))),
    ],
    ids=[
        "insert-alias",
        "update-alias",
        "delete-alias",
        "delete-alias-where",
        "multi-table-alias-set",
        "link-update-alias-set",
        "cascade-delete-alias",
        "cascade-delete-alias-where",
        "lightweight-table",
        "cascade-update-prefix",
        "cascade-insert-prefix",
        "from-select-reading-a-link",
        "cte-dml-reading-a-link",
        "twin-insert",
        "twin-update",
        "twin-delete",
        "twin-cascade-owner-delete",
        "schema-qualified-twin",
        "upper-case-twin",
        "lightweight-schema-table",
        "lightweight-upper-table",
    ],
)
def test_only_the_plain_form_on_a_watched_table_is_analysed(
    conn: Connection, watch: LinkWatch, statement: Any
) -> None:
    watch.before_execute(conn, statement, [], {}, {})
    assert watch.unnamed


def test_the_plain_form_on_a_watched_table_is_still_analysed(
    conn: Connection, watch: LinkWatch
) -> None:
    """No false refusal: reads of other tables in a plain statement stay allowed."""
    conn.execute(
        delete(links).where(links.c.account_id.in_(select(Account.id).where(Account.id == 1)))
    )
    conn.execute(
        update(links).where(links.c.account_id == Account.id, Account.id == 2).values(team_id=2)
    )
    conn.execute(update(Team).where(Team.id == 2).values(id=3))
    conn.execute(
        update(Account).where(Account.id.in_(select(links.c.account_id))).values(active=False)
    )
    conn.execute(update(Link).where(Link.who == 2).values({Link.who: 5}))
    assert (watch.ids, watch.unnamed) == ({"1", "2", "5"}, False)


def test_insert_or_replace_into_a_cascading_owner_is_refused() -> None:
    """SQLite deletes the conflicting row, and the database removes its links unseen."""
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda dbapi, _: dbapi.execute("PRAGMA foreign_keys=ON"))
    _Base.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(Account).values(id=4))
        connection.execute(insert(Team).values(id=1))
        connection.execute(insert(flex).values(id=1, team_id=1, account_id=4))
        watched = LinkWatch(LinkTables().of(_Guard(Account, "id", ("active",)), [Team]))
        event.listen(connection, "before_execute", watched.before_execute)
        connection.execute(insert(Team).prefix_with("OR REPLACE").values(id=1))
        assert watched.unnamed
        assert connection.execute(select(flex)).all() == []  # the link went with the row
    engine.dispose()


@pytest.mark.parametrize(
    ("statement", "params", "stored"),
    [
        (insert(links).values(team_id=2, account_id=5), {"account_id": 4}, (2, 4)),
        (
            update(links).where(links.c.account_id == 1).values(account_id=5),
            {"account_id": 4},
            (1, 4),
        ),
    ],
    ids=["insert", "update"],
)
def test_a_parameter_overriding_a_literal_is_recorded(
    conn: Connection, watch: LinkWatch, statement: Any, params: Any, stored: tuple[int, int]
) -> None:
    """A literal binds under its column key, so a parameter of that name is what is written."""
    conn.execute(statement, params)
    assert stored in [tuple(row) for row in conn.execute(select(links))]
    assert "4" in watch.ids
    assert not watch.unnamed


def test_parameters_with_multi_row_values_fail_closed(conn: Connection, watch: LinkWatch) -> None:
    statement = insert(links).values([{"team_id": 2, "account_id": 5}])
    conn.execute(statement, {"account_id_m0": 4})
    assert (2, 4) in [tuple(row) for row in conn.execute(select(links))]  # the parameter won
    assert watch.unnamed


# ------------------------------------------------- ADR-0031 §2 review of 1d6bb28 (M76)


class _ReplaceBase(DeclarativeBase):
    pass


r_links = Table(
    "r_links",
    _ReplaceBase.metadata,
    Column("team_id", ForeignKey("r_teams.id", ondelete="CASCADE"), primary_key=True),
    Column("account_id", ForeignKey("r_accounts.id"), primary_key=True),
    Column("seat", Integer),
    UniqueConstraint("seat", sqlite_on_conflict="REPLACE"),
)


class ReplaceAccount(_ReplaceBase):
    __tablename__ = "r_accounts"

    id: Mapped[int] = mapped_column(primary_key=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ReplaceTeam(_ReplaceBase):
    """A cascading owner whose unique name replaces on conflict (in the SQLite DDL)."""

    __tablename__ = "r_teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(10), unique=True, sqlite_on_conflict_unique="REPLACE")
    accounts: Mapped[list[ReplaceAccount]] = relationship(secondary=r_links)


@pytest.fixture
def replacing() -> Iterator[tuple[Connection, LinkWatch]]:
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda dbapi, _: dbapi.execute("PRAGMA foreign_keys=ON"))
    _ReplaceBase.metadata.create_all(engine)
    with engine.begin() as connection:
        connection.execute(insert(ReplaceAccount), [{"id": 1}, {"id": 2}])
        connection.execute(insert(ReplaceTeam), [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}])
        connection.execute(insert(r_links).values(team_id=1, account_id=1, seat=1))
        found = LinkTables().of(FlagAccountGuard(ReplaceAccount, "id", ("active",)), [ReplaceTeam])
        assert found.replacing == {r_links, ReplaceTeam.__table__}
        watched = LinkWatch(found)
        watched.listen(connection)
        yield connection, watched
        watched.remove(connection)
    engine.dispose()


def test_a_write_on_a_table_that_replaces_on_conflict_is_refused(
    replacing: tuple[Connection, LinkWatch],
) -> None:
    """A plain UPDATE deletes the conflicting row, and the database its links."""
    conn, watch = replacing
    conn.execute(update(ReplaceTeam).where(ReplaceTeam.id == 2).values(name="a"))
    assert watch.unnamed
    assert [tuple(row) for row in conn.execute(select(r_links))] == []  # the link went


@pytest.mark.parametrize(
    "statement",
    [
        insert(ReplaceTeam).values(id=3, name="a"),
        insert(r_links).values(team_id=2, account_id=2, seat=1),  # replaces account 1's row
        update(r_links).where(r_links.c.account_id == 1).values(seat=2),
    ],
    ids=["owner-insert", "link-insert", "link-update"],
)
def test_inserts_and_updates_on_replacing_tables_fail_closed(
    replacing: tuple[Connection, LinkWatch], statement: Any
) -> None:
    conn, watch = replacing
    conn.execute(statement)
    assert watch.unnamed


def test_deletes_on_replacing_tables_are_still_analysed(
    replacing: tuple[Connection, LinkWatch],
) -> None:
    conn, watch = replacing
    conn.execute(delete(ReplaceTeam).where(ReplaceTeam.id == 1))
    assert (watch.ids, watch.unnamed) == ({"1"}, False)


def _flip(conn: Connection, after: int, until: int = 1_000) -> None:
    """Register `flip()`: true from its call `after` to `until` (a volatile WHERE)."""
    calls = iter(range(1_000))
    driver = conn.connection.driver_connection
    assert driver is not None
    driver.create_function("flip", 0, lambda: after <= next(calls) < until)


@pytest.mark.parametrize(
    ("statement", "params", "after"),
    [
        (delete(links).where(func.flip()), None, 3),
        (update(links).where(func.flip()).values(team_id=2), None, 3),
        (
            delete(links).where(links.c.team_id == bindparam("t"), func.flip()),
            [{"t": 1}, {"t": 1}],
            6,  # both pre-reads see three rows each
        ),
    ],
    ids=["delete", "update", "executemany"],
)
def test_a_volatile_where_matching_other_rows_is_refused(
    conn: Connection, watch: LinkWatch, statement: Any, params: Any, after: int
) -> None:
    """The pre-read matches no row, the statement every row: the counts differ."""
    _flip(conn, after=after)
    conn.execute(statement, params)
    assert (watch.ids, watch.unnamed) == (set(), True)


def test_a_count_the_driver_does_not_report_reliably_is_not_compared(
    conn: Connection, watch: LinkWatch, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As the ORM does: no reliable count, no comparison (documented limit)."""
    _flip(conn, after=3)
    conn.execute(delete(links).where(func.flip()).returning(links.c.account_id)).all()
    assert not watch.unnamed  # SQLite counts no RETURNING rows before they are fetched
    monkeypatch.setattr(conn.dialect, "supports_sane_rowcount", False)
    conn.execute(insert(links), [{"team_id": 1, "account_id": n} for n in (1, 2)])
    _flip(conn, after=2)
    conn.execute(delete(links).where(func.flip()))
    assert (watch.ids, watch.unnamed) == ({"1", "2"}, False)


def test_only_a_cursor_result_is_compared(conn: Connection, watch: LinkWatch) -> None:
    statement = delete(links).where(links.c.account_id == 1)
    watch.before_execute(conn, statement, [], {}, {})
    watch.after_execute(conn, statement, [], {}, {}, object())
    watch.after_execute(conn, statement, [], {}, {}, object())  # no longer pending
    assert (watch.ids, watch.unnamed) == ({"1"}, False)


def test_the_sqlalchemy_attributes_of_the_count_check_keep_their_shape() -> None:
    dialect = sqlite.dialect()
    assert dialect.supports_sane_rowcount
    assert dialect.supports_sane_multi_rowcount
    assert dialect.supports_sane_rowcount_returning is False
    assert any(
        dict(c.dialect_kwargs) == {"sqlite_on_conflict": "REPLACE"} for c in r_links.constraints
    )
    assert ReplaceTeam.__table__.c.name.dialect_kwargs["sqlite_on_conflict_unique"] == "REPLACE"
    assert not _replacing(_alias(r_links))  # a secondary that is no Table declares nothing
    assert not _replacing(links)


@pytest.mark.parametrize("where", ["execute", "statement"])
def test_the_pre_read_follows_a_schema_translation(where: str) -> None:
    """A link table translated to another schema is read there, as the statement writes."""
    engine = create_engine("sqlite://")
    event.listen(engine, "connect", lambda dbapi, _: dbapi.execute("ATTACH ':memory:' AS other"))
    _Base.metadata.create_all(engine)
    translate = {"schema_translate_map": {None: "other"}}
    with engine.begin() as connection:
        connection.execute(insert(links).values(team_id=1, account_id=1))  # main: account 1
        connection.exec_driver_sql(
            "CREATE TABLE other.w_links (team_id INTEGER, account_id INTEGER)"
        )
        connection.exec_driver_sql("INSERT INTO other.w_links VALUES (1, 4)")
        watched = LinkWatch(LinkTables().of(_Guard(Account, "id", ("active",)), [Team]))
        watched.listen(connection)
        if where == "execute":
            connection.execute(delete(links), execution_options=translate)
        else:
            connection.execute(delete(links).execution_options(**translate))
        watched.remove(connection)
        assert (watched.ids, watched.unnamed) == ({"4"}, False)
        assert connection.exec_driver_sql("SELECT * FROM other.w_links").all() == []
    engine.dispose()


# ------------------------------------------------- ADR-0031 §2 review of ce082da (M76)

#: A link UPDATE the ORM would memoize: run again after it failed past its pre-read.
REPEATED = (
    update(links)
    .where(
        or_(and_(links.c.account_id == bindparam("a"), literal(1) == bindparam("on")), func.flip())
    )
    .values(account_id=bindparam("n"))
)


def _fail_after_the_pre_read(conn: Connection) -> None:
    """Run `REPEATED` so its pre-read matches account 1, then the UPDATE conflicts."""
    _flip(conn, after=1_000)
    savepoint = conn.begin_nested()
    with pytest.raises(IntegrityError):
        conn.execute(REPEATED, {"a": 1, "on": 1, "n": 2})  # (1, 2) exists
    savepoint.rollback()


def test_a_statement_run_again_after_it_failed_is_compared_with_its_own_pre_read(
    conn: Connection, watch: LinkWatch
) -> None:
    """The volatile re-run matches no row on its pre-read and one row itself: refused."""
    _fail_after_the_pre_read(conn)
    _flip(conn, after=3, until=4)  # the pre-read sees three rows, the UPDATE's first matches
    conn.execute(REPEATED, {"a": 0, "on": 0, "n": 9})
    assert watch.unnamed


def test_a_statement_run_again_after_it_failed_with_matching_counts_is_allowed(
    conn: Connection, watch: LinkWatch
) -> None:
    _fail_after_the_pre_read(conn)
    conn.execute(REPEATED, {"a": 5, "on": 1, "n": 9})  # matches nothing, changes nothing
    conn.execute(REPEATED, {"a": 3, "on": 1, "n": 4})  # one row each
    # The failed run's accounts stay named (over-reporting only).
    assert (watch.ids, watch.unnamed) == ({"1", "2", "3", "4", "9"}, False)


# ------------------------------------- SQLAlchemy < 2.0.38: option engines (ADR-0027, M76)


@pytest.fixture
def option_conn() -> Iterator[Connection]:
    """A connection of an option engine: its dispatch is joined twice, as on sync engines.

    FastStudio's sync-engine wrapper (ADR-0027) builds such an engine class, and
    so does ``Engine.execution_options()``; SQLAlchemy < 2.0.38 refuses
    per-connection listeners on its connections.
    """
    engine = create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    with engine.execution_options(faststudio_probe=True).begin() as connection:
        connection.execute(insert(Account), [{"id": n} for n in range(1, 4)])
        connection.execute(insert(Team), [{"id": 1}])
        yield connection
    engine.dispose()


def _watch() -> LinkWatch:
    return LinkWatch(LinkTables().of(_Guard(Account, "id", ("active",)), [Team]))


def _watched_and_removed(conn: Connection) -> LinkWatch:
    """Watch `conn` for one link INSERT, then check a later one goes unseen."""
    watched = _watch()
    watched.listen(conn)
    conn.execute(insert(links).values(team_id=1, account_id=1))
    watched.remove(conn)
    conn.execute(insert(links).values(team_id=1, account_id=2))
    return watched


def test_an_option_engine_connection_is_watched(option_conn: Connection) -> None:
    """On every supported SQLAlchemy (2.0.30 takes the fallback, 2.0.38+ the public API)."""
    watched = _watched_and_removed(option_conn)
    assert (watched.ids, watched.unnamed) == ({"1"}, False)


def _refuse(target: object, identifier: str, fn: object) -> None:
    """`event.listen`/`event.remove` as SQLAlchemy < 2.0.38 answers for these connections."""
    raise InvalidRequestError(f"No such event {identifier!r} for target {target!r}")


def test_a_refused_option_engine_connection_is_still_watched(
    option_conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback for SQLAlchemy < 2.0.38, exercised on whatever is installed."""
    monkeypatch.setattr(event, "listen", _refuse)
    monkeypatch.setattr(event, "remove", _refuse)
    watched = _watched_and_removed(option_conn)
    assert (watched.ids, watched.unnamed) == ({"1"}, False)


@pytest.mark.parametrize("name", ["listen", "remove"])
def test_any_other_refusal_fails_closed(
    conn: Connection, option_conn: Connection, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A refused connection whose dispatch is joined once is no SQLAlchemy < 2.0.38 case."""
    watched = _watch()
    if name == "remove":
        watched.listen(conn)
    monkeypatch.setattr(event, name, _refuse)
    with pytest.raises(InvalidRequestError, match="No such event"):
        getattr(watched, name)(conn)
    monkeypatch.undo()
    if name == "remove":
        watched.remove(conn)
    # The fallback still refuses a dispatch that does not lead to connection events.
    monkeypatch.setattr(event, name, _refuse)
    monkeypatch.setattr(option_conn.engine.dispatch, "parent", object())
    with pytest.raises(InvalidRequestError, match="No such event"):
        getattr(watched, name)(option_conn)


def test_the_sqlalchemy_event_internals_of_the_fallback_keep_their_shape() -> None:
    """Pin the private names the SQLAlchemy < 2.0.38 fallback uses, on the installed version."""
    host = create_engine("sqlite://")
    engine = host.execution_options(faststudio_probe=True)
    try:
        with engine.connect() as connection:
            dispatch = connection.dispatch
            assert isinstance(dispatch, _JoinedDispatcher)
            assert isinstance(dispatch.parent, _JoinedDispatcher)
            root = cast("Any", dispatch.parent).parent
            assert root is cast("Any", engine.dispatch).parent
            assert root._events is ConnectionEvents
            seen: list[object] = []
            key = _EventKey(
                connection, "after_execute", lambda *args: seen.append(args), connection
            )
            key.listen()
            connection.execute(select(literal(1)))
            key.remove()
            connection.execute(select(literal(2)))
            assert len(seen) == 1
    finally:
        host.dispose()  # the option engine shares its pool


def test_a_refused_after_execute_leaves_no_before_execute_listener(
    conn: Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both listeners or neither: a connection outliving the request keeps no stray one."""
    watched = _watch()
    listen = event.listen

    def refuse_after(target: Any, identifier: str, fn: Any) -> None:
        if identifier == "after_execute":
            _refuse(target, identifier, fn)
        listen(target, identifier, fn)

    monkeypatch.setattr(event, "listen", refuse_after)
    with pytest.raises(InvalidRequestError, match="'after_execute'"):
        watched.listen(conn)
    monkeypatch.undo()
    assert not event.contains(conn, "before_execute", watched.before_execute)
    assert not event.contains(conn, "after_execute", watched.after_execute)
    conn.execute(insert(links).values(team_id=2, account_id=1))
    assert (watched.ids, watched.unnamed) == (set(), False)


#: The private SQLAlchemy names of the fallback (imported only when SQLAlchemy refuses).
_FALLBACK_NAMES = frozenset({"_Dispatch", "_JoinedDispatcher", "_EventKey"})


def test_importing_the_module_does_not_need_the_private_event_names() -> None:
    """A SQLAlchemy that renamed them still imports FastStudio (the fallback is for < 2.0.38)."""
    assert not _FALLBACK_NAMES & vars(_action_links).keys()


def _attached(conn: Connection, watched: LinkWatch) -> set[str]:
    return {
        name
        for name in ("before_execute", "after_execute")
        if _EventKey(conn, name, getattr(watched, name), conn).contains()
    }


@pytest.mark.parametrize("name", ["listen", "remove"])
@pytest.mark.parametrize("missing", ["sqlalchemy.event.registry", "sqlalchemy.event.base", "key"])
def test_missing_event_internals_fail_closed_with_the_refusal(
    option_conn: Connection, monkeypatch: pytest.MonkeyPatch, name: str, missing: str
) -> None:
    """SQLAlchemy's own refusal is raised, and the watch stays as it was."""
    watched = _watch()
    if name == "remove":
        watched.listen(option_conn)
    before = _attached(option_conn, watched)
    monkeypatch.setattr(event, name, _refuse)
    if missing == "key":  # `_EventKey.listen` or `.remove` renamed
        monkeypatch.delattr(_EventKey, name)
    else:
        monkeypatch.setitem(sys.modules, missing, None)
    with pytest.raises(InvalidRequestError, match="No such event") as raised:
        getattr(watched, name)(option_conn)
    assert isinstance(raised.value.__cause__, ImportError | AttributeError)
    monkeypatch.undo()
    assert _attached(option_conn, watched) == before
    if name == "remove":
        watched.remove(option_conn)
    assert _attached(option_conn, watched) == set()
