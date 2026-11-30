"""The example's models: articles, plus contrib.auth's users, groups and permissions."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio.contrib.auth import AuthModels


class Base(DeclarativeBase):
    pass


#: faststudio_user, faststudio_group, faststudio_permission and their links,
#: declared on this Base so Alembic autogenerate sees them.
auth = AuthModels(Base)


def _now() -> datetime:
    return datetime.now(UTC)


class Article(Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text, default="")
    published: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
