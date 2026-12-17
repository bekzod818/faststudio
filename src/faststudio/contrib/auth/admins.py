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

# Texts per built-in locale (ADR-0025 §5).

_USER_NAME: LocalizedText = MappingProxyType(
    {"en": "User", "uz": "Foydalanuvchi", "ru": "Пользователь"}
)
_USERS: LocalizedText = MappingProxyType(
    {"en": "Users", "uz": "Foydalanuvchilar", "ru": "Пользователи"}
)
_GROUP_NAME: LocalizedText = MappingProxyType({"en": "Group", "uz": "Guruh", "ru": "Группа"})
_GROUPS: LocalizedText = MappingProxyType({"en": "Groups", "uz": "Guruhlar", "ru": "Группы"})
_PERMISSION_NAME: LocalizedText = MappingProxyType(
    {"en": "Permission", "uz": "Ruxsat", "ru": "Право доступа"}
)
_PERMISSIONS: LocalizedText = MappingProxyType(
    {"en": "Permissions", "uz": "Ruxsatlar", "ru": "Права доступа"}
)

_USER_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "username": {"en": "Username", "uz": "Foydalanuvchi nomi", "ru": "Имя пользователя"},
        "email": {"en": "Email", "uz": "E-pochta", "ru": "Эл. почта"},
        "is_active": {"en": "Is active", "uz": "Faol", "ru": "Активен"},
        "is_superuser": {
            "en": "Is superuser",
            "uz": "Superfoydalanuvchi",
            "ru": "Суперпользователь",
        },
        "date_joined": {
            "en": "Date joined",
            "uz": "Roʻyxatdan oʻtgan sana",
            "ru": "Дата регистрации",
        },
        "last_login": {"en": "Last login", "uz": "Oxirgi kirish", "ru": "Последний вход"},
        "groups": {"en": "Groups", "uz": "Guruhlar", "ru": "Группы"},
        "permissions": {"en": "Permissions", "uz": "Ruxsatlar", "ru": "Права доступа"},
    }
)

_GROUP_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "name": {"en": "Name", "uz": "Nomi", "ru": "Название"},
        "permissions": {"en": "Permissions", "uz": "Ruxsatlar", "ru": "Права доступа"},
    }
)

_PERMISSION_LABELS: Mapping[str, LocalizedText] = MappingProxyType(
    {
        "id": {"en": "ID", "uz": "ID", "ru": "ID"},
        "codename": {"en": "Codename", "uz": "Kod nomi", "ru": "Кодовое имя"},
        "name": {"en": "Name", "uz": "Nomi", "ru": "Название"},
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
