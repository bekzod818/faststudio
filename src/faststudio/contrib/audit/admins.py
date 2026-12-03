"""The read-only "Audit log" admin (ADR-0016 §10-11)."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement
from starlette.requests import Request

from faststudio import ModelAdmin
from faststudio.audit import visible_events

if TYPE_CHECKING:
    from faststudio.contrib.audit.models import AuditModels

__all__ = ["audit_admin"]


def audit_admin(models: AuditModels) -> type[ModelAdmin]:
    """Return the read-only admin class for audit events.

    Viewing needs every permission or ``"faststudio_audit_event.view"`` (the
    identity follows the table name). An admin sees only events of models
    they may view and, where ``visible_rows`` limits them, of rows in their
    scope today; failed sign-ins and events without a model need every
    permission. Events cannot be created, edited or deleted here.
    """
    event = models.event

    class AuditEventAdmin(ModelAdmin, model=event):
        name = "Audit event"
        name_plural = "Audit log"
        icon = "history"
        list_display = ("occurred_at", "actor_label", "action", "model", "key", "effect")
        search_fields = ("actor_label", "action", "model", "key")
        ordering = ("-occurred_at", "-id")
        can_create = False
        can_edit = False
        can_delete = False

        @classmethod
        async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
            """Hide events of models, and rows, this admin may not see (B2)."""
            return await visible_events(request, model_column=event.model, key_column=event.key)

        @classmethod
        async def has_create_permission(cls, request: Request) -> bool:
            """Never: events are written only by FastStudio."""
            del request
            return False

        @classmethod
        async def has_edit_permission(cls, request: Request, obj: object | None = None) -> bool:
            """Never: events are not edited."""
            del request, obj
            return False

        @classmethod
        async def has_delete_permission(cls, request: Request, obj: object | None = None) -> bool:
            """Never here: use ``faststudio pruneaudit``."""
            del request, obj
            return False

    return AuditEventAdmin
