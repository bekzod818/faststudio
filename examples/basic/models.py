"""SQLAlchemy 2.0 models for the example: one of each field type FastStudio maps."""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class User(Base):
    """Accounts. Rows with ``is_active`` and ``is_admin`` can sign in to the admin."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    email: Mapped[str | None] = mapped_column(String(254), nullable=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Category(Base):
    __tablename__ = "categories"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80), unique=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Deleting a category that still has products is refused (409).
    products: Mapped[list[Product]] = relationship(back_populates="category")


class Status(enum.Enum):
    DRAFT = "draft"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class Product(Base):
    __tablename__ = "products"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    sku: Mapped[uuid.UUID] = mapped_column(Uuid, default=uuid.uuid4, unique=True)
    price: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    in_stock: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[Status | None] = mapped_column(Enum(Status), nullable=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    attributes: Mapped[dict[str, Any] | None] = mapped_column(
        JSON, nullable=True, comment='Free-form JSON, e.g. {"color": "red"}.'
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    # Upload fields (ADR-0023): FastStudio stores a generated key here.
    photo: Mapped[str | None] = mapped_column(String(200), nullable=True)
    manual: Mapped[str | None] = mapped_column(String(200), nullable=True)
    category: Mapped[Category | None] = relationship(back_populates="products")
    # Deleting a product that still has stock levels is refused (409).
    stock_levels: Mapped[list[StockLevel]] = relationship(back_populates="product")


class StockLevel(Base):
    """Stock of a product per warehouse: a composite primary key (ADR-0020).

    Records are addressed by one key string, e.g. ``1,A%2F1`` for
    ``(1, "A/1")``; the admin escapes ``%``, ``,`` and ``/`` in key parts.
    """

    __tablename__ = "stock_levels"

    product_id: Mapped[int] = mapped_column(ForeignKey("products.id"), primary_key=True)
    warehouse: Mapped[str] = mapped_column(String(20), primary_key=True)
    quantity: Mapped[int] = mapped_column(Integer, default=0)
    product: Mapped[Product] = relationship(back_populates="stock_levels")


class Tag(Base):
    """Labels for tasks (the many-to-many example)."""

    __tablename__ = "tags"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)


# A plain association table: two foreign keys, their pair as the primary key.
task_tags = Table(
    "task_tags",
    Base.metadata,
    Column("task_id", ForeignKey("tasks.id"), primary_key=True),
    Column("tag_id", ForeignKey("tags.id"), primary_key=True),
)


class Task(Base):
    """Back-office to-dos."""

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(80), comment="What needs doing.")
    done: Mapped[bool] = mapped_column(Boolean, default=False)
    priority: Mapped[int | None] = mapped_column(Integer, nullable=True)
    estimate: Mapped[Decimal | None] = mapped_column(Numeric(6, 2), nullable=True)
    due: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[Status | None] = mapped_column(Enum(Status), nullable=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    tags: Mapped[list[Tag]] = relationship(secondary=task_tags)
    # Deleting a task that still has assignments is refused (409).
    assignments: Mapped[list[TaskAssignment]] = relationship(back_populates="task")


class Role(enum.Enum):
    OWNER = "owner"
    REVIEWER = "reviewer"
    WATCHER = "watcher"


class TaskAssignment(Base):
    """Who works on a task, and as what: an association object (ADR-0021).

    Unlike ``task_tags``, the link has a column of its own (``role``), so it is
    a model with a composite primary key, shown in a panel on each task.
    """

    __tablename__ = "task_assignments"

    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id"), primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[Role] = mapped_column(Enum(Role), default=Role.OWNER)
    task: Mapped[Task] = relationship(back_populates="assignments")
