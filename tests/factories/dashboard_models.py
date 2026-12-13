"""Models for the dashboard widget tests (ADR-0024, M46)."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    TIMESTAMP,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class DashBase(DeclarativeBase):
    pass


class Status(enum.Enum):
    PAID = "paid"
    OPEN = "open"
    VOID = "void"
    LATE = "late"


class Region(DashBase):
    __tablename__ = "d_regions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    name: Mapped[str] = mapped_column(String(80))
    level: Mapped[int] = mapped_column(Integer, default=0)


class Order(DashBase):
    __tablename__ = "d_orders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    title: Mapped[str] = mapped_column(String(80), default="order")
    status: Mapped[Status | None] = mapped_column(
        Enum(Status, name="d_order_status"), nullable=True
    )
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    big: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    placed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    placed_tz: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stamp: Mapped[datetime | None] = mapped_column(TIMESTAMP, nullable=True)
    day: Mapped[date | None] = mapped_column(Date, nullable=True)
    region_id: Mapped[int | None] = mapped_column(ForeignKey("d_regions.id"), nullable=True)
    level: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    secret: Mapped[str | None] = mapped_column(String(80), nullable=True)
