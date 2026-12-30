"""Declarative ``ModelAdmin`` options."""

from __future__ import annotations

import enum
from collections.abc import Mapping, Sequence
from types import MappingProxyType
from typing import Any, ClassVar, cast

from sqlalchemy import ColumnElement
from starlette.requests import Request

from faststudio.auth.permissions import model_permission
from faststudio.exceptions import ConfigurationError
from faststudio.i18n import LocalizedText
from faststudio.storage import Upload

__all__ = ["ModelAdmin"]


class ModelAdmin:
    """Declares how one SQLAlchemy model appears in FastStudio.

    Subclass with the model as a class keyword and register it::

        @admin.register
        class UserAdmin(ModelAdmin, model=User):
            list_display = ["id", "email", "is_active"]
            search_fields = ["email"]
            list_filter = ["is_active"]

    Options are class attributes validated by :meth:`faststudio.Admin.register`;
    any mistake raises :class:`~faststudio.ConfigurationError` at startup.
    Unknown public attributes are rejected (so a misspelled ``exclude`` can
    never silently expose a column); name custom attributes with a leading
    underscore. Methods are allowed; name your helpers with a leading
    underscore too (``_make_slug``): FastStudio may add public hooks in a 1.x
    release, so ``register()`` logs a warning for each public method,
    classmethod, staticmethod, property or nested class that is not one of
    its hooks. Intermediate base classes may omit ``model`` to share options.
    """

    model: ClassVar[type[Any]]
    #: URL slug used in API paths. Defaults to the table name.
    identity: ClassVar[str | None] = None
    #: Singular display name. Defaults to the humanized model class name. A str or a
    #: mapping of locale to text (`faststudio.i18n.LocalizedText`).
    name: ClassVar[LocalizedText | None] = None
    #: Plural display name. Defaults to ``name`` with a simple English plural; required
    #: when ``name`` is a mapping with texts for other locales than ``"en"``.
    name_plural: ClassVar[LocalizedText | None] = None
    #: A lucide icon name such as ``"users"``.
    icon: ClassVar[str | None] = None
    #: Columns shown in the list view. Defaults to the primary key and the next 4 columns.
    list_display: ClassVar[Sequence[str]] = ()
    #: String/text columns searched (case-insensitive contains) by the search box.
    search_fields: ClassVar[Sequence[str]] = ()
    #: Boolean or enum columns offered as list filters.
    list_filter: ClassVar[Sequence[str]] = ()
    #: Default sort, e.g. ``["-created_at", "email"]``.
    ordering: ClassVar[Sequence[str]] = ()
    #: Rows per list page; must not exceed ``Admin(max_page_size=...)``.
    page_size: ClassVar[int] = 25
    #: Shown but never writable.
    readonly_fields: ClassVar[Sequence[str]] = ()
    #: Never shown, searched, filtered, sorted or writable. Always exclude secrets.
    exclude: ClassVar[Sequence[str]] = ()
    #: Display labels per field; each a str or a mapping of locale to text.
    column_labels: ClassVar[Mapping[str, LocalizedText]] = MappingProxyType({})
    #: Form help text per field, shown under the input; each a str or a mapping
    #: of locale to text, at most 500 characters. Replaces the column comment,
    #: which is used otherwise. Published to every user who can see the model.
    help_texts: ClassVar[Mapping[str, LocalizedText]] = MappingProxyType({})
    #: Labels for the choices of enum columns (ADR-0033), e.g.
    #: ``{"status": {Status.DRAFT: {"en": "Draft", "uz": "Qoralama"}}}``. Keys are
    #: enum members or their wire values (the member name, or the string of a
    #: string ``sqlalchemy.Enum``); each label is a str or a mapping of locale to
    #: text, as in ``column_labels``. Choices left out keep their humanized name.
    #: Labels only: filters, writes and exports keep the member names.
    choice_labels: ClassVar[Mapping[str, Mapping[enum.Enum | str, LocalizedText]]] = (
        MappingProxyType({})
    )
    #: Many-to-many relationships shown as editable fields, e.g. ``("tags",)``.
    #: Each must be a ``relationship()`` over a plain association table (two
    #: foreign keys to the single-column primary keys, no custom join
    #: condition). Unlisted relationships stay invisible.
    many_to_many: ClassVar[Sequence[str]] = ()
    #: Most related keys per many-to-many field, e.g. ``{"tags": 2000}``.
    #: Default 500; 1 to 10 000. Keys must be listed in ``many_to_many``.
    many_to_many_limits: ClassVar[Mapping[str, int]] = MappingProxyType({})
    #: One-to-many relationships shown as panels on the record page (ADR-0021),
    #: e.g. ``("lines",)``. Each must join one foreign key column of the child
    #: model to this model's single-column primary key. Once the child is
    #: registered, its admin must show that foreign key and accept it on create;
    #: until then the panel is left out. Children are read and written through
    #: the child's own routes, with all of its checks.
    related: ClassVar[Sequence[str]] = ()
    #: Custom permissions beyond the four actions, as ``{key: description}``.
    #: Each becomes the codename ``"<identity>.<key>"``; check it with
    #: ``faststudio.has_perm``. Keys match ``[a-z][a-z0-9_]{0,40}``.
    extra_permissions: ClassVar[Mapping[str, str]] = MappingProxyType({})
    #: Bulk and row actions (ADR-0015): ``@faststudio.actions.action`` functions,
    #: and ``"delete_selected"`` for the built-in bulk delete.
    actions: ClassVar[Sequence[object]] = ()
    #: Fields the audit log records as ``"[redacted]"`` (ADR-0016), e.g.
    #: ``("ssn",)``. The auth backend's secret fields are always redacted.
    audit_redact: ClassVar[Sequence[str]] = ()
    #: Built-in widgets per field (ADR-0019), e.g. ``{"bio": "textarea", "site": "url"}``:
    #: ``textarea``, ``email``, ``url``, ``tel``, ``color`` (string fields), ``radio``
    #: (enum, boolean), ``code`` (text, json). UI hints only: validation is per type.
    widgets: ClassVar[Mapping[str, str]] = MappingProxyType({})
    can_create: ClassVar[bool] = True
    can_edit: ClassVar[bool] = True
    can_delete: ClassVar[bool] = True
    #: Allow exporting lists as CSV (ADR-0022). Adds the permission
    #: ``"<identity>.export"``; an export also needs the view permission.
    can_export: ClassVar[bool] = False
    #: Exported columns, e.g. ``("id", "name", "team_id")``; ``None``: ``list_display``.
    #: Columns only (no many-to-many fields), never excluded ones.
    export_fields: ClassVar[Sequence[str] | None] = None
    #: File and image fields (ADR-0023), e.g. ``{"photo": Upload(kind="image")}``
    #: (``faststudio.storage.Upload``). Each names a string or text column
    #: (``String(133)`` or longer) that stores a key FastStudio generates; the
    #: admin needs ``Admin(storage=...)``.
    uploads: ClassVar[Mapping[str, Upload]] = MappingProxyType({})

    # Permission hooks (ADR-0011 §4). Override them as async classmethods.
    # Object-level checks (`obj`) run on retrieve, edit and delete only; use
    # `visible_rows` (ADR-0014) to hide rows from lists, choices and labels.

    @classmethod
    async def visible_rows(cls, request: Request) -> ColumnElement[bool] | None:
        """Return a SQL criterion selecting the rows this admin may see, or None (all).

        Applied to every read of the model: lists and their counts, choices,
        labels in other models, single records (404 otherwise) and relation
        keys sent in writes (422, like a missing key). A create or update that
        would leave the row outside the criterion is refused (403
        ``out_of_scope``). Only this model's own tables may appear at the top
        level; put rules about other tables in ``EXISTS`` or ``IN`` subqueries.
        Use ``faststudio.auth.permissions.current_admin(request)`` for owner rules.
        """
        del request
        return None

    @classmethod
    async def has_view_permission(cls, request: Request, obj: object | None = None) -> bool:
        """Return whether the admin may see this model, or the record `obj` (refused: 404).

        Default: the ``"<identity>.view"`` permission (``edit`` implies it).
        """
        del obj
        return await model_permission(request, cls, "view")

    @classmethod
    async def has_create_permission(cls, request: Request) -> bool:
        """Return whether the admin may create records.

        Default: ``can_create`` and ``"<identity>.create"``.
        """
        return await model_permission(request, cls, "create")

    @classmethod
    async def has_edit_permission(cls, request: Request, obj: object | None = None) -> bool:
        """Return whether the admin may change this model, or the record `obj`.

        Default: ``can_edit`` and ``"<identity>.edit"``.
        """
        del obj
        return await model_permission(request, cls, "edit")

    @classmethod
    async def has_delete_permission(cls, request: Request, obj: object | None = None) -> bool:
        """Return whether the admin may delete records, or the record `obj`.

        Default: ``can_delete`` and ``"<identity>.delete"``.
        """
        del obj
        return await model_permission(request, cls, "delete")

    def __init_subclass__(cls, *, model: type[Any] | None = None, **kwargs: object) -> None:
        """Capture the ``model=`` class keyword."""
        super().__init_subclass__(**kwargs)
        if model is not None:
            if not isinstance(cast("object", model), type):  # untyped callers
                msg = f"{cls.__name__}: model= must be a mapped class, got {model!r}."
                raise ConfigurationError(msg)
            cls.model = model


OPTION_NAMES: frozenset[str] = frozenset(
    {
        "model",
        "identity",
        "name",
        "name_plural",
        "icon",
        "list_display",
        "search_fields",
        "list_filter",
        "ordering",
        "page_size",
        "readonly_fields",
        "exclude",
        "column_labels",
        "help_texts",
        "choice_labels",
        "many_to_many",
        "many_to_many_limits",
        "related",
        "extra_permissions",
        "actions",
        "audit_redact",
        "widgets",
        "can_create",
        "can_edit",
        "can_delete",
        "can_export",
        "export_fields",
        "uploads",
    }
)

#: Permission and visibility hooks: each must stay an async classmethod.
PERMISSION_HOOKS: tuple[str, ...] = (
    "visible_rows",
    "has_view_permission",
    "has_create_permission",
    "has_edit_permission",
    "has_delete_permission",
)
