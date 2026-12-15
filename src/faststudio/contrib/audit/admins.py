"""The read-only "Audit log" admin (ADR-0016 §10-11)."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING

from sqlalchemy import ColumnElement
from starlette.requests import Request

from faststudio import ModelAdmin
from faststudio.audit import visible_events
from faststudio.contrib._labels import LabelledAdmin
from faststudio.i18n import LocalizedText

if TYPE_CHECKING:
    from faststudio.contrib.audit.models import AuditModels

__all__ = ["audit_admin"]

# Texts per built-in locale (ADR-0025 §5); uz and ru are English until translated (M53).

_EVENT_NAME: LocalizedText = MappingProxyType(
    {"en": "Audit event", "uz": "Audit event", "ru": "Audit event"}
)
_EVENTS: LocalizedText = MappingProxyType({"en": "Audit log", "uz": "Audit log", "ru": "Audit log"})

_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "occurred_at": {"en": "Occurred at", "uz": "Occurred at", "ru": "Occurred at"},
        "source": {"en": "Source", "uz": "Source", "ru": "Source"},
        "actor_id": {"en": "Actor ID", "uz": "Actor ID", "ru": "Actor ID"},
        "actor_label": {"en": "Actor label", "uz": "Actor label", "ru": "Actor label"},
        "client": {"en": "Client", "uz": "Client", "ru": "Client"},
        "action": {"en": "Action", "uz": "Action", "ru": "Action"},
        "effect": {"en": "Effect", "uz": "Effect", "ru": "Effect"},
        "subject_id": {"en": "Subject ID", "uz": "Subject ID", "ru": "Subject ID"},
        "subject_label": {"en": "Subject label", "uz": "Subject label", "ru": "Subject label"},
        "submitted_username": {
            "en": "Submitted username",
            "uz": "Submitted username",
            "ru": "Submitted username",
        },
        "model": {"en": "Model", "uz": "Model", "ru": "Model"},
        "key": {"en": "Key", "uz": "Key", "ru": "Key"},
        "changes": {"en": "Changes", "uz": "Changes", "ru": "Changes"},
    }
)


def audit_admin(models: AuditModels) -> type[ModelAdmin]:
    """Return the read-only admin class for audit events.

    Viewing needs every permission or ``"faststudio_audit_event.view"`` (the
    identity follows the table name). An admin sees only events of models
    they may view and, where ``visible_rows`` limits them, of rows in their
    scope today; failed sign-ins and events without a model need every
    permission. Events cannot be created, edited or deleted here.
    """
    event = models.event

    class AuditEventAdmin(LabelledAdmin, model=event):
        name = _EVENT_NAME
        name_plural = _EVENTS
        column_labels = _LABELS
        _contrib_labels = _LABELS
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
