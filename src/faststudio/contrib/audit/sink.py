"""`DatabaseAuditSink`: audit events as rows of `AuditModels` (ADR-0016 §9)."""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio.contrib.audit.models import KEY_LENGTH, LABEL_LENGTH
from faststudio.exceptions import ConfigurationError

if TYPE_CHECKING:
    from faststudio.audit import AuditEvent
    from faststudio.contrib.audit.models import AuditModels

__all__ = ["DatabaseAuditSink"]


def _cut(value: str | None, length: int) -> str | None:
    return None if value is None else value[:length]


class DatabaseAuditSink:
    """Store audit events in the `AuditModels` table, in the caller's transaction.

    Args:
        models: The `AuditModels` declared on your `Base`.
        record_unknown_usernames: Also store the username typed in a failed
            sign-in when it matches no account. Off by default: people often
            type their password into the username field.

    Labels longer than their column (255 characters) are cut. A record key
    longer than 255 characters is stored as empty (NULL), never cut: a cut
    key could equal another record's key. Such events are shown only to
    admins whom ``visible_rows`` does not limit on that model.

    """

    def __init__(self, models: AuditModels, *, record_unknown_usernames: bool = False) -> None:
        """Write events through `models.event`."""
        flag: object = record_unknown_usernames  # untyped callers
        if not isinstance(flag, bool):
            msg = "DatabaseAuditSink: record_unknown_usernames must be a bool."
            raise ConfigurationError(msg)
        self.models = models
        self.record_unknown_usernames = flag

    async def record(self, session: AsyncSession, event: AuditEvent) -> None:
        """Add `event` as a row; FastStudio flushes and commits."""
        session.add(
            self.models.event(
                occurred_at=event.occurred_at,
                source=event.source,
                actor_id=_cut(event.actor_id, LABEL_LENGTH),
                actor_label=_cut(event.actor_label, LABEL_LENGTH),
                client=_cut(event.client, LABEL_LENGTH),
                action=_cut(event.action, LABEL_LENGTH),
                effect=event.effect,
                subject_id=_cut(event.subject_id, LABEL_LENGTH),
                subject_label=_cut(event.subject_label, LABEL_LENGTH),
                submitted_username=_cut(event.submitted_username, LABEL_LENGTH),
                model=_cut(event.model, LABEL_LENGTH),
                key=event.key if event.key is None or len(event.key) <= KEY_LENGTH else None,
                changes=dict(event.changes),
            )
        )

    async def prune(self, session: AsyncSession, older_than: datetime) -> int:
        """Delete events that occurred before `older_than` (aware); return how many.

        Runs in `session`'s transaction: the caller commits.
        """
        cutoff: object = older_than  # untyped callers
        if not isinstance(cutoff, datetime) or cutoff.utcoffset() is None:
            msg = "prune: older_than must be a timezone-aware datetime."
            raise ValueError(msg)
        event = self.models.event
        result = await session.execute(delete(event).where(event.occurred_at < older_than))
        return int(getattr(result, "rowcount", 0) or 0)
