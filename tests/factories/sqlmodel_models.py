"""SQLModel table models for the SQLModel tests (M61; not a test module).

Deliberately without ``from __future__ import annotations``: SQLModel resolves
relationship annotations when the class is created. Tables live in SQLModel's
shared ``SQLModel.metadata``; tests create and drop `TABLES` only.

The columns cover what SQLModel generates:

- ``str`` fields become ``AutoString``, with and without ``max_length``;
- ``Field(sa_column=...)``, ``sa_type=...`` and ``sa_column_kwargs=...``;
- ``int | None`` primary keys numbered by the database;
- ``Relationship`` to one and many-to-many through a link model;
- ``Enum``, ``UUID``, ``datetime`` (``UTCDateTime``, ``NaiveDatetime`` and an
  explicit ``DateTime(timezone=True)``) and ``JSON`` columns;
- nullable fields, defaults and ``default_factory``.
"""

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from pydantic import NaiveDatetime
from sqlalchemy import JSON, Column, DateTime, Table, Text
from sqlmodel import Field, Relationship, SQLModel


class Rank(enum.Enum):
    ROOKIE = "rookie"
    VETERAN = "veteran"
    LEGEND = "legend"


def _naive_utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class SmHeroPower(SQLModel, table=True):
    """The many-to-many link model between heroes and powers."""

    __tablename__ = "sm_hero_powers"

    hero_id: int | None = Field(default=None, foreign_key="sm_heroes.id", primary_key=True)
    power_id: int | None = Field(default=None, foreign_key="sm_powers.id", primary_key=True)


class SmTeam(SQLModel, table=True):
    __tablename__ = "sm_teams"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=40, index=True)
    headquarters: str  # AutoString without max_length: required, no length limit

    heroes: list["SmHero"] = Relationship(back_populates="team")


class SmPower(SQLModel, table=True):
    __tablename__ = "sm_powers"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=30, unique=True)

    heroes: list["SmHero"] = Relationship(back_populates="powers", link_model=SmHeroPower)


class SmHero(SQLModel, table=True):
    __tablename__ = "sm_heroes"

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(max_length=50, index=True)
    alias: str | None = Field(default=None, max_length=50)
    age: int | None = None
    rank: Rank = Field(default=Rank.ROOKIE)
    ref: uuid.UUID = Field(default_factory=uuid.uuid4)
    joined_at: NaiveDatetime = Field(default_factory=_naive_utc_now)
    seen_at: datetime | None = Field(default=None, sa_type=DateTime(timezone=True))
    born_at: datetime | None = None  # SQLModel's UTCDateTime
    profile: dict[str, Any] | None = Field(default_factory=dict, sa_column=Column(JSON))
    skills: list[str] = Field(default_factory=list, sa_type=JSON)
    notes: str | None = Field(default=None, sa_column=Column(Text, comment="Free-form notes"))
    motto: str = Field(
        default="Never give up",
        description="The hero's motto",
        sa_column_kwargs={"comment": "Shown on the hero card"},
    )
    team_id: int | None = Field(default=None, foreign_key="sm_teams.id")

    team: SmTeam | None = Relationship(back_populates="heroes")
    powers: list[SmPower] = Relationship(back_populates="heroes", link_model=SmHeroPower)


def _table(model: type[SQLModel]) -> Table:
    table = model.__table__  # type: ignore[attr-defined]  # set on table=True models
    assert isinstance(table, Table)
    return table


#: Creation order (referenced tables first).
TABLES: tuple[Table, ...] = tuple(_table(m) for m in (SmTeam, SmPower, SmHero, SmHeroPower))
