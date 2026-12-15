"""Localized host text (ADR-0025 §5).

`LocalizedText` is a plain string, used in every locale, or a mapping from
built-in locale codes (``"en"``, ``"uz"``, ``"ru"``) to texts, resolved per
request: the request locale, then the admin's ``default_locale``, then
``"en"``.

`request_locale` gives host code that receives the admin request (actions,
``visible_rows``, guards, ``has_*_permission``) the negotiated locale, so it
can choose its own text, for example for ``ActionRefused``::

    from faststudio.i18n import request_locale

    REFUSED = {"en": "Already shipped.", "ru": "Уже отправлено."}
    raise ActionRefused(REFUSED.get(request_locale(request), REFUSED["en"]))
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeAlias

from starlette.requests import Request

from faststudio._i18n import LOCALE_KEY
from faststudio.exceptions import FastStudioError

__all__ = ["LocalizedText", "request_locale"]

LocalizedText: TypeAlias = str | Mapping[str, str]
"""A text for every locale, or one text per built-in locale code."""


def request_locale(request: Request) -> str:
    """Return the locale negotiated for this admin request; always a configured one.

    Raises:
        FastStudioError: outside an admin request (no negotiated locale).

    """
    locale = request.scope.get(LOCALE_KEY)
    if not isinstance(locale, str):
        msg = "request_locale() works only during an admin request."
        raise FastStudioError(msg)
    return locale
