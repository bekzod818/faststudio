"""The example's SQLAlchemy 2.0 models: a small lending library, plus the admin accounts.

Plain declarative models, as an existing sync application already has them;
nothing here knows about FastStudio.
"""

from __future__ import annotations

import enum
from datetime import date

from sqlalchemy import Boolean, Date, Enum, ForeignKey, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class User(Base):
    """Admin accounts. Rows with ``is_active`` and ``is_admin`` can sign in."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)


class Author(Base):
    __tablename__ = "authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    born: Mapped[date | None] = mapped_column(Date, nullable=True)
    # Deleting an author who still has books is refused (409) by FastStudio.
    books: Mapped[list[Book]] = relationship(back_populates="author")


class Genre(enum.Enum):
    FICTION = "fiction"
    NONFICTION = "nonfiction"
    POETRY = "poetry"


class Book(Base):
    __tablename__ = "books"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    author_id: Mapped[int] = mapped_column(ForeignKey("authors.id"))
    genre: Mapped[Genre] = mapped_column(Enum(Genre))
    published_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    in_print: Mapped[bool] = mapped_column(Boolean, default=True)
    author: Mapped[Author] = relationship(back_populates="books")
    # No `loans` relationship here: deleting a book that is still referenced by
    # a loan is refused by the database itself, which on SQLite needs
    # `PRAGMA foreign_keys=ON` (the engine's `connect` listener in app.py).


class Loan(Base):
    __tablename__ = "loans"

    id: Mapped[int] = mapped_column(primary_key=True)
    book_id: Mapped[int] = mapped_column(ForeignKey("books.id"))
    borrower: Mapped[str] = mapped_column(String(120))
    loaned_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    returned_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    book: Mapped[Book] = relationship()
