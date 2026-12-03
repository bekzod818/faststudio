"""The audit events table (ADR-0016 §9)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from sqlalchemy import JSON, DateTime, Index, String
from sqlalchemy.orm import Mapped, MappedAsDataclass, mapped_column

from faststudio.exceptions import ConfigurationError

__all__ = ["AuditEventMixin", "AuditModels"]

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
#: Declarative bases that already have the table (one per base).
_USED: WeakSet[type] = WeakSet()
#: Lengths of the text columns; longer values are cut when stored.
LABEL_LENGTH = 255
KEY_LENGTH = 255


class AuditEventMixin:
    """Columns of `FastStudioAuditEvent` (see `faststudio.audit.AuditEvent`)."""

    id: Mapped[int] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    source: Mapped[str] = mapped_column(String(8))
    actor_id: Mapped[str | None] = mapped_column(String(LABEL_LENGTH), index=True)
    actor_label: Mapped[str] = mapped_column(String(LABEL_LENGTH))
    client: Mapped[str | None] = mapped_column(String(LABEL_LENGTH))
    action: Mapped[str] = mapped_column(String(LABEL_LENGTH))
    effect: Mapped[str | None] = mapped_column(String(16))
    subject_id: Mapped[str | None] = mapped_column(String(LABEL_LENGTH))
    subject_label: Mapped[str | None] = mapped_column(String(LABEL_LENGTH))
    submitted_username: Mapped[str | None] = mapped_column(String(LABEL_LENGTH))
    model: Mapped[str | None] = mapped_column(String(LABEL_LENGTH))
    #: "key" is a reserved word in MySQL: the column is named record_key.
    key: Mapped[str | None] = mapped_column("record_key", String(KEY_LENGTH))
    changes: Mapped[Any] = mapped_column(JSON)

    if TYPE_CHECKING:

        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - declarative constructor
            ...


class AuditModels:
    """Declare the audit events table on your declarative `Base`.

    Example::

        audit = AuditModels(Base)  # table faststudio_audit_event

    Attributes:
        event: The mapped `FastStudioAuditEvent` class.

    """

    def __init__(self, base: type[Any], *, table_name: str = "faststudio_audit_event") -> None:
        """Map the events table on `base` (a SQLAlchemy 2.0 declarative base)."""
        candidate: object = base  # untyped callers
        if (
            not isinstance(candidate, type)
            or getattr(candidate, "metadata", None) is None
            or not hasattr(candidate, "registry")
        ):
            msg = "AuditModels: base must be a SQLAlchemy declarative base class."
            raise ConfigurationError(msg)
        name: object = table_name
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            msg = "AuditModels: table_name must match [a-z][a-z0-9_]{0,62}."
            raise ConfigurationError(msg)
        if issubclass(base, MappedAsDataclass):
            msg = "AuditModels: dataclass-mapped bases (MappedAsDataclass) are not supported."
            raise ConfigurationError(msg)
        if base in _USED:
            msg = f"AuditModels was already called for {base.__name__}."
            raise ConfigurationError(msg)
        self.event: type[AuditEventMixin] = type(
            "FastStudioAuditEvent",
            (AuditEventMixin, base),
            {
                "__tablename__": table_name,
                "__table_args__": (Index(f"ix_{table_name}_model_key", "model", "record_key"),),
            },
        )
        _USED.add(base)
