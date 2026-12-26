"""Protected accounts (ADR-0031 §2, #136; threat model T15).

FastStudio asks the account guard's optional `protected_accounts` member,
once per check with every account id the request touches, and refuses with
`409 protected_account` itself (`RefusalCode` stays closed, ADR-0030 §2).
The answer fails closed: an exception from the member, or a result that is
not a collection of `str`, is a logged `500` and nothing is written. An id
counts as protected only if the member returns it.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from typing import cast

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from faststudio.api.auth import get_context
from faststudio.api.errors import ApiError
from faststudio.auth.guard import _protected_probe, _ProtectedAccounts

logger = logging.getLogger("faststudio.api")


def probe_of(request: Request) -> _ProtectedAccounts | None:
    """Return the guard's `protected_accounts`, or None when no account can be protected."""
    return _protected_probe(get_context(request).capabilities.account_guard)


def covers(request: Request, model: type[object]) -> bool:
    """Whether rows of `model` can be protected accounts (they get `account_protected`)."""
    guard = get_context(request).capabilities.account_guard
    return guard is not None and probe_of(request) is not None and guard.guards(model)


async def protected_ids(
    request: Request, session: AsyncSession, account_ids: Iterable[str]
) -> frozenset[str]:
    """Return which of `account_ids` are protected, in one call to the guard.

    No call without ids or without a member that can protect anyone.

    Raises:
        ApiError: ``500 internal_error`` when the member raises or returns
            anything but a collection of `str` (never read as "nothing").

    """
    wanted = frozenset(account_ids)
    probe = probe_of(request)
    if probe is None or not wanted:
        return frozenset()
    try:
        result = await probe(session, tuple(sorted(wanted)))
        valid = isinstance(result, Collection) and not isinstance(result, str | bytes)
        items: list[object] = list(cast("Collection[object]", result)) if valid else []
    except Exception as exc:
        logger.error(
            "AccountGuard.protected_accounts raised %s; the request was refused",
            type(exc).__name__,
        )
        raise ApiError(500, "internal_error") from None
    if not valid or not all(isinstance(item, str) for item in items):
        logger.error(
            "AccountGuard.protected_accounts returned %s, not a collection of str; "
            "the request was refused",
            type(result).__name__,
        )
        raise ApiError(500, "internal_error")
    return frozenset(str.__str__(item) for item in items) & wanted


async def refuse_protected(
    request: Request, session: AsyncSession, account_ids: Iterable[str]
) -> None:
    """Raise `409 protected_account` if any of `account_ids` is protected."""
    if await protected_ids(request, session, account_ids):
        raise ApiError(409, "protected_account")
