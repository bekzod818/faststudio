"""Bulk and row actions on registered models (ADR-0015).

Decorate an async function with :func:`action` and list it in
``ModelAdmin.actions``. FastStudio checks the permission, loads and locks the
selected records (only those the admin may see), runs the function in one
transaction, and re-checks visibility before committing::

    from faststudio.actions import ActionRefused, action


    @action(label="Publish", permission="publish", confirm="Publish now? Readers will see it.")
    async def publish(request, session, objects):
        if any(not article.body for article in objects):
            raise ActionRefused("Empty articles cannot be published.")
        for article in objects:
            article.published = True
        return f"{len(objects)} articles published."
"""

from __future__ import annotations

import inspect
import re
import unicodedata
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any, Literal, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from faststudio._i18n.labels import check_localized
from faststudio.exceptions import ConfigurationError, FastStudioError
from faststudio.i18n import LocalizedText

__all__ = ["ActionRefused", "action"]

Placement = Literal["bulk", "row", "both"]
ActionFunction = Callable[[Request, AsyncSession, Sequence[Any]], Awaitable[str | None]]
_F = TypeVar("_F", bound=Callable[..., Any])

#: Attribute the decorator sets on the function (internal).
SPEC_ATTRIBUTE = "__faststudio_action__"
#: Name of the built-in bulk delete (`ModelAdmin.actions = ("delete_selected",)`).
DELETE_SELECTED = "delete_selected"
_NAME = re.compile(r"[a-z][a-z0-9_]{0,40}")
_PLACEMENTS = frozenset({"bulk", "row", "both"})
MAX_LABEL_LENGTH = 80
MAX_CONFIRM_LENGTH = 500


class ActionRefused(FastStudioError):  # noqa: N818 - the name states what happened, like WriteRefused
    """Raise from an action to refuse it: nothing is saved, the admin sees `message`.

    The answer is ``409 action_refused``. The message is shown as plain text
    (control and formatting characters are removed, at most 500 characters).
    """

    def __init__(self, message: str) -> None:
        """Refuse the action with `message` for the admin."""
        super().__init__(message)
        self.message = message


@dataclass(frozen=True, slots=True, kw_only=True)
class ActionSpec:
    """What :func:`action` records on a function (internal)."""

    #: As given: a str or a read-only mapping of locale to text (resolved at register()).
    label: LocalizedText
    permission: str
    confirm: LocalizedText | None
    destructive: bool
    placement: Placement


def _text(name: str, value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        msg = f"action {name} must be a non-empty string of at most {limit} characters."
        raise ConfigurationError(msg)
    if any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in value):
        msg = f"action {name} must not contain control or invisible formatting characters."
        raise ConfigurationError(msg)
    return value


def _localized(name: str, value: object, limit: int) -> LocalizedText:
    def check(option: str, text: object) -> str:
        return _text(option, text, limit)

    return check_localized(value, name, check, ConfigurationError)


def action(
    *,
    label: LocalizedText,
    permission: str,
    confirm: LocalizedText | None = None,
    destructive: bool = False,
    placement: Placement = "both",
) -> Callable[[_F], _F]:
    """Mark an async function as an action for ``ModelAdmin.actions``.

    Args:
        label: Shown in the admin's action menu. A str or a mapping of locale
            to text (`faststudio.i18n.LocalizedText`).
        permission: ``"edit"``, ``"delete"`` or a key of the model's
            ``extra_permissions`` (the admin then needs ``"<identity>.<key>"``).
        confirm: A question shown before running; always asked when
            ``destructive`` is set. A str or a mapping of locale to text.
        destructive: Mark the action as dangerous in the UI.
        placement: ``"bulk"`` (selected rows of a list), ``"row"`` (one record's
            page) or ``"both"``.

    The function is called as ``await fn(request, session, objects)`` with the
    selected records in primary-key order, and may return a message.

    Raises:
        ConfigurationError: on invalid arguments or a function that is not
            ``async def``.

    """
    clean_label = _localized("label", label, MAX_LABEL_LENGTH)
    # Typed callers cannot pass wrong types; untyped ones (and **kwargs) can.
    raw_permission: object = permission
    raw_destructive: object = destructive
    if not isinstance(raw_permission, str) or not _NAME.fullmatch(raw_permission):
        msg = "action permission must be 'edit', 'delete' or an extra_permissions key."
        raise ConfigurationError(msg)
    clean_confirm = None if confirm is None else _localized("confirm", confirm, MAX_CONFIRM_LENGTH)
    if not isinstance(raw_destructive, bool):
        msg = "action destructive must be a bool."
        raise ConfigurationError(msg)
    if placement not in _PLACEMENTS:
        msg = "action placement must be 'bulk', 'row' or 'both'."
        raise ConfigurationError(msg)
    spec = ActionSpec(
        label=clean_label,
        permission=permission,
        confirm=clean_confirm,
        destructive=destructive,
        placement=placement,
    )

    def decorate(function: _F) -> _F:
        if not inspect.iscoroutinefunction(function):
            msg = f"@action: {getattr(function, '__name__', function)!r} must be `async def`."
            raise ConfigurationError(msg)
        name = function.__name__
        if not _NAME.fullmatch(name) or name == DELETE_SELECTED:
            msg = (
                f"@action: the function name {name!r} is the action's name: use "
                f"lowercase letters, digits and '_' (not {DELETE_SELECTED!r})."
            )
            raise ConfigurationError(msg)
        setattr(function, SPEC_ATTRIBUTE, spec)
        return function

    return decorate


def spec_of(entry: object) -> ActionSpec | None:
    """Return the :class:`ActionSpec` an ``@action`` function carries (internal)."""
    spec: object = getattr(entry, SPEC_ATTRIBUTE, None)
    return spec if isinstance(spec, ActionSpec) else None
