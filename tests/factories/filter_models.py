"""Models for the relation and range list filters (M79, ADR-0032).

Their own metadata, so the tables can be created on SQLite, PostgreSQL and
MySQL without the rest of the factory models.
"""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    Numeric,
    SmallInteger,
    String,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class FilterBase(DeclarativeBase):
    pass


class Grade(enum.Enum):
    GOLD = "gold"
    SILVER = "silver"


class Shop(FilterBase):
    __tablename__ = "f_shops"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(50))
    level: Mapped[int] = mapped_column(Integer, default=0)
    #: A unique non-key column: a foreign key to it is not a relation.
    number: Mapped[int | None] = mapped_column(Integer, unique=True)


class Tier(FilterBase):
    """An Enum primary key: a foreign key to it is an Enum column too."""

    __tablename__ = "f_tiers"

    grade: Mapped[Grade] = mapped_column(Enum(Grade), primary_key=True)
    title: Mapped[str] = mapped_column(String(50))


class Toggle(FilterBase):
    """A Boolean primary key: a foreign key to it is a Boolean column too."""

    __tablename__ = "f_toggles"

    on: Mapped[bool] = mapped_column(Boolean, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(50))


class Code(FilterBase):
    """A string primary key."""

    __tablename__ = "f_codes"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    title: Mapped[str] = mapped_column(String(50))


class Pair(FilterBase):
    """A composite primary key: foreign keys to it are composite."""

    __tablename__ = "f_pairs"

    a: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    b: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)


class Lot(FilterBase):
    """A Numeric(10, 2) primary key: relation values of a decimal type."""

    __tablename__ = "f_lots"

    ref: Mapped[Decimal] = mapped_column(Numeric(10, 2), primary_key=True)
    title: Mapped[str] = mapped_column(String(50))


class Sale(FilterBase):
    __tablename__ = "f_sales"
    __table_args__ = (ForeignKeyConstraint(["pair_a", "pair_b"], ["f_pairs.a", "f_pairs.b"]),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    shop_id: Mapped[int | None] = mapped_column(ForeignKey("f_shops.id"))
    home_shop_id: Mapped[int] = mapped_column(ForeignKey("f_shops.id"))
    code: Mapped[str | None] = mapped_column(ForeignKey("f_codes.code"))
    pair_a: Mapped[int | None] = mapped_column(Integer)
    pair_b: Mapped[int | None] = mapped_column(Integer)
    day: Mapped[date | None] = mapped_column(Date)
    at_naive: Mapped[datetime | None] = mapped_column(DateTime)
    at_aware: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    qty: Mapped[int] = mapped_column(Integer, default=0)
    small: Mapped[int | None] = mapped_column(SmallInteger)
    big: Mapped[int | None] = mapped_column(BigInteger)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    ratio: Mapped[float | None] = mapped_column(Float)
    #: Single precision (PostgreSQL `REAL`, MySQL `FLOAT`).
    ratio32: Mapped[float | None] = mapped_column(Float(24))
    lot: Mapped[Decimal | None] = mapped_column(ForeignKey("f_lots.ref"))
    note: Mapped[str | None] = mapped_column(String(20))
    paid: Mapped[bool] = mapped_column(Boolean, default=False)


class Pick(FilterBase):
    """Foreign keys that are not relations, or not only relations."""

    __tablename__ = "f_picks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    #: Enum- and Boolean-typed foreign keys keep their 1.0 filter kind.
    tier: Mapped[Grade | None] = mapped_column(ForeignKey("f_tiers.grade"))
    toggle: Mapped[bool | None] = mapped_column(ForeignKey("f_toggles.on"))
    #: A foreign key to a unique non-key column filters by its own type.
    shop_number: Mapped[int | None] = mapped_column(ForeignKey("f_shops.number"))
    shop_id: Mapped[int | None] = mapped_column(ForeignKey("f_shops.id"))
