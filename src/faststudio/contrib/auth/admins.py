"""Default `ModelAdmin` classes for the contrib models (customizable).

They are factories because the model classes exist only after
`AuthModels(Base)`. To customize, turn off the automatic registration and
register subclasses::

    backend = DatabaseAuthBackend(auth, register_admins=False)
    admin = Admin(app, engine=engine, auth_backend=backend)

    class StaffAdmin(user_admin(auth)):
        list_display = ("id", "username", "email", "last_login")

    admin.register(StaffAdmin)
    admin.register(group_admin(auth))
    admin.register(permission_admin(auth))

Subclasses must keep ``password_hash`` and ``session_token`` excluded:
registration fails otherwise.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING

from faststudio import ModelAdmin
from faststudio.contrib._labels import LabelledAdmin
from faststudio.i18n import LocalizedText

if TYPE_CHECKING:
    from faststudio.contrib.auth.models import AuthModels

__all__ = ["group_admin", "permission_admin", "user_admin"]

#: Never shown or accepted by the admin (enforced at `register()`).
SECRET_FIELDS = ("password_hash", "session_token")
#: `permissions` fields hold up to this many codenames (A3).
_PERMISSION_LIMIT = MappingProxyType({"permissions": 10_000})  # the documented maximum

# Texts per built-in locale (ADR-0025 §5); uz and ru are English until translated (M53).

_USER_NAME: LocalizedText = MappingProxyType({"en": "User", "uz": "User", "ru": "User"})
_USERS: LocalizedText = MappingProxyType({"en": "Users", "uz": "Users", "ru": "Users"})
_GROUP_NAME: LocalizedText = MappingProxyType({"en": "Group", "uz": "Group", "ru": "Group"})
_GROUPS: LocalizedText = MappingProxyType({"en": "Groups", "uz": "Groups", "ru": "Groups"})
_PERMISSION_NAME: LocalizedText = MappingProxyType(
    {"en": "Permission", "uz": "Permission", "ru": "Permission"}
)
_PERMISSIONS: LocalizedText = MappingProxyType(
    {"en": "Permissions", "uz": "Permissions", "ru": "Permissions"}
)

_USER_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "username": {"en": "Username", "uz": "Username", "ru": "Username"},
        "email": {"en": "Email", "uz": "Email", "ru": "Email"},
        "is_active": {"en": "Is active", "uz": "Is active", "ru": "Is active"},
        "is_superuser": {"en": "Is superuser", "uz": "Is superuser", "ru": "Is superuser"},
        "date_joined": {"en": "Date joined", "uz": "Date joined", "ru": "Date joined"},
        "last_login": {"en": "Last login", "uz": "Last login", "ru": "Last login"},
        "groups": {"en": "Groups", "uz": "Groups", "ru": "Groups"},
        "permissions": {"en": "Permissions", "uz": "Permissions", "ru": "Permissions"},
    }
)

_GROUP_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "name": {"en": "Name", "uz": "Name", "ru": "Name"},
        "permissions": {"en": "Permissions", "uz": "Permissions", "ru": "Permissions"},
    }
)

_PERMISSION_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "codename": {"en": "Codename", "uz": "Codename", "ru": "Codename"},
        "name": {"en": "Name", "uz": "Name", "ru": "Name"},
    }
)


def user_admin(models: AuthModels) -> type[ModelAdmin]:
    """Return the default admin class for users (subclass it to customize)."""

    class UserAdmin(LabelledAdmin, model=models.user):
        name = _USER_NAME
        name_plural = _USERS
        column_labels = _USER_LABELS
        _contrib_labels = _USER_LABELS
        _contrib_many = ("groups", "permissions")
        icon = "users"
        list_display = ("id", "username", "email", "is_active", "is_superuser")
        search_fields = ("username", "email")
        list_filter = ("is_active", "is_superuser")
        ordering = ("username",)
        exclude = (*SECRET_FIELDS, "username_normalized")
        readonly_fields = ("date_joined", "last_login")
        many_to_many = ("groups", "permissions")
        many_to_many_limits = _PERMISSION_LIMIT

    return UserAdmin


def group_admin(models: AuthModels) -> type[ModelAdmin]:
    """Return the default admin class for groups (subclass it to customize)."""

    class GroupAdmin(LabelledAdmin, model=models.group):
        name = _GROUP_NAME
        name_plural = _GROUPS
        column_labels = _GROUP_LABELS
        _contrib_labels = _GROUP_LABELS
        _contrib_many = ("permissions",)
        icon = "users-round"
        list_display = ("id", "name")
        search_fields = ("name",)
        ordering = ("name",)
        many_to_many = ("permissions",)
        many_to_many_limits = _PERMISSION_LIMIT

    return GroupAdmin


def permission_admin(models: AuthModels) -> type[ModelAdmin]:
    """Return the default, read-only admin class for permissions.

    Permissions follow the registered models (``faststudio syncpermissions``,
    v0.2), so they are not created, edited or deleted here.
    """

    class PermissionAdmin(LabelledAdmin, model=models.permission):
        name = _PERMISSION_NAME
        name_plural = _PERMISSIONS
        column_labels = _PERMISSION_LABELS
        _contrib_labels = _PERMISSION_LABELS
        icon = "key-round"
        list_display = ("id", "codename", "name")
        search_fields = ("codename", "name")
        ordering = ("codename",)
        can_create = False
        can_edit = False
        can_delete = False

    return PermissionAdmin
