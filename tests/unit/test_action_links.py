"""Statement-level watch of link tables in custom actions (ADR-0031 §2, threat model T15)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import (
    Boolean,
    Column,
    Connection,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Table,
    bindparam,
    create_engine,
    delete,
    event,
    func,
    insert,
    select,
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
        yield connection
    engine.dispose()


@pytest.fixture
def watch(conn: Connection) -> Iterator[LinkWatch]:
    found = LinkTables().of(_Guard(Account, "id", ("active",)), [Team])
    assert set(found.tables) == {links, pairs}
    assert found.tables[pairs] == frozenset({None})
    watched = LinkWatch(found.tables)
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
    conn.execute(text("SELECT 1"))  # textual SQL is not analysed (documented)
    assert (watch.ids, watch.unnamed) == (set(), False)
