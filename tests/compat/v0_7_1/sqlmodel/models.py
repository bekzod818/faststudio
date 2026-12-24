"""The example's SQLModel table models: heroes, teams, powers and admin accounts.

No ``from __future__ import annotations`` here: SQLModel resolves relationship
annotations when each class is created.
"""

import enum
import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import JSON, Column, Table, Text
from sqlmodel import Field, Relationship, SQLModel


def _now() -> datetime:
    return datetime.now(UTC)


class Rank(enum.Enum):
    ROOKIE = "rookie"
    VETERAN = "veteran"
    LEGEND = "legend"


class User(SQLModel, table=True):
    """Admin accounts. Rows with ``is_active`` and ``is_admin`` can sign in."""

    __tablename__ = "sqlmodel_users"

    id: int | None = Field(default=None, primary_key=True)
    username: str = Field(max_length=150, unique=True)
    password_hash: str = Field(max_length=255)
    is_active: bool = True
    is_admin: bool = False


class HeroPowerLink(SQLModel, table=True):
    """Links heroes and powers (a many-to-many field on both sides)."""

    __tablename__ = "sqlmodel_hero_powers"

    hero_id: int | None = Field(default=None, foreign_key="sqlmodel_heroes.id", primary_key=True)
    power_id: int | None = Field(default=None, foreign_key="sqlmodel_powers.id", primary_key=True)


class Team(SQLModel, table=True):
    __tablename__ = "sqlmodel_teams"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=80, unique=True)
    headquarters: str  # no max_length: VARCHAR, or VARCHAR(255) on MySQL

    heroes: list["Hero"] = Relationship(back_populates="team")


class Power(SQLModel, table=True):
    __tablename__ = "sqlmodel_powers"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=40, unique=True)

    heroes: list["Hero"] = Relationship(back_populates="powers", link_model=HeroPowerLink)


class Hero(SQLModel, table=True):
    __tablename__ = "sqlmodel_heroes"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=80, index=True)
    real_name: str | None = Field(default=None, max_length=80)
    age: int | None = None
    rank: Rank = Rank.ROOKIE
    badge: uuid.UUID = Field(default_factory=uuid.uuid4)
    first_seen: date | None = None
    # SQLModel stores `datetime` as its UTCDateTime type; app.py maps it with a
    # FieldAdapter (docs/sqlmodel.md).
    created_at: datetime = Field(default_factory=_now)
    profile: dict[str, Any] | None = Field(default_factory=dict, sa_column=Column(JSON))
    # The column comment is the help text under the form field.
    bio: str | None = Field(
        default=None, sa_column=Column(Text, comment="Shown on the hero's public page.")
    )
    team_id: int | None = Field(default=None, foreign_key="sqlmodel_teams.id")

    team: Team | None = Relationship(back_populates="heroes")
    powers: list[Power] = Relationship(back_populates="heroes", link_model=HeroPowerLink)


def _table(model: type[SQLModel]) -> Table:
    table = model.__table__  # type: ignore[attr-defined]  # set on table=True models
    assert isinstance(table, Table)
    return table


#: The example's tables, referenced ones first. SQLModel keeps every table model of
#: the process in one `SQLModel.metadata`; the example creates only its own.
TABLES: tuple[Table, ...] = tuple(_table(m) for m in (User, Team, Power, Hero, HeroPowerLink))
