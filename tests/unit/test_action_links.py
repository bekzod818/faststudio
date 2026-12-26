"""Statement-level watch of link tables in custom actions (ADR-0031 §2, threat model T15)."""

from __future__ import annotations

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
    String,
    Table,
    bindparam,
    column,
    create_engine,
    delete,
    event,
    func,
    insert,
    literal_column,
    select,
    table,
    text,
    update,
)
from sqlalchemy.dialects import sqlite
from sqlalchemy.exc import CompileError, SAWarning
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from faststudio import FlagAccountGuard
from faststudio.api._action_links import LinkTables, LinkWatch, _column_key, _OpaqueError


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
    event.listen(conn, "before_execute", watched.before_execute)
    yield watched
    event.remove(conn, "before_execute", watched.before_execute)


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
