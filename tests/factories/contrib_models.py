"""Models for the contrib tests: the auth and audit tables plus one content model."""

from __future__ import annotations

from sqlalchemy import String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from faststudio.contrib.audit import AuditModels
from faststudio.contrib.auth import AuthModels
from faststudio.contrib.sessions import SessionModels


class ContribBase(DeclarativeBase):
    pass


AUTH = AuthModels(ContribBase)
AUDIT = AuditModels(ContribBase)
SESSIONS = SessionModels(ContribBase)


class Note(ContribBase):
    __tablename__ = "contrib_notes"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(80))
