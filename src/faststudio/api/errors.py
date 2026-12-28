"""Contract error responses (`{"error": {"code", "message", "details"}}`)."""

from __future__ import annotations

import logging
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy.exc import StatementError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import ClientDisconnect

from faststudio._i18n import Text, scope_locale, translate
from faststudio._i18n.issues import issue_message
from faststudio.schemas.contract import ErrorBody, ErrorCode, ErrorResponse, ValidationIssue
from faststudio.security.rate_limit import RateLimiterUnavailable
from faststudio.sessions import StoreUnavailable

if TYPE_CHECKING:
    from faststudio._spa import SpaSite

logger = logging.getLogger("faststudio.api")

#: Generic texts per code, translated per request (ADR-0025 §4; `_i18n/en.py`).
_MESSAGES: dict[ErrorCode, Text] = {
    "invalid_query": Text("error.invalid_query"),
    "not_authenticated": Text("error.not_authenticated"),
    "invalid_credentials": Text("error.invalid_credentials"),
    "csrf_failed": Text("error.csrf_failed"),
    "forbidden": Text("error.forbidden"),
    "out_of_scope": Text("error.out_of_scope"),
    "action_refused": Text("error.action_refused"),
    "not_found": Text("error.not_found"),
    "method_not_allowed": Text("error.method_not_allowed"),
    "conflict": Text("error.conflict"),
    "self_lockout": Text("error.self_lockout"),
    "last_admin": Text("error.last_admin"),
    "protected_account": Text("error.protected_account"),
    "validation_error": Text("error.validation_error"),
    "payload_too_large": Text("error.payload_too_large"),
    "rate_limited": Text("error.rate_limited"),
    "export_too_large": Text("error.export_too_large"),
    "internal_error": Text("error.internal_error"),
    "service_unavailable": Text("error.service_unavailable"),
    "storage_full": Text("error.storage_full"),
}
_STATUS_CODES: dict[int, ErrorCode] = {
    400: "invalid_query",
    401: "not_authenticated",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
    409: "conflict",
    413: "payload_too_large",
    422: "validation_error",
    429: "rate_limited",
}
_SAFE_METHODS = frozenset({"GET", "HEAD"})
_NOT_FOUND = 404
_SERVER_ERROR = 500
# 422 bodies may contain client-chosen keys in `loc`; bound their size.
_MAX_ISSUES = 50
_MAX_LOC_PART = 64
#: Longest host message shown to the admin (characters): action results and
#: the messages of `ActionRefused` and `WriteRefused`.
MAX_MESSAGE_LENGTH = 500


@dataclass(frozen=True, slots=True)
class Issue:
    """A validation issue whose `msg` may be an `_i18n.Text`, translated when sent.

    `ValidationIssue` would turn a `Text` into a plain (English) `str`.
    """

    loc: list[str | int]
    msg: str
    type: str


class ApiError(Exception):
    """Raise from FastStudio routes to return a contract error."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str | None = None,
        *,
        headers: dict[str, str] | None = None,
        set_cookies: Sequence[str] = (),
        details: Sequence[Issue] | None = None,
    ) -> None:
        """Create an error; `message` defaults to a generic text for `code`.

        A `message` or issue `msg` that is an `_i18n.Text` is translated for the
        request's locale; any other `str` is sent as given.
        """
        super().__init__(code)
        self.status_code = status_code
        self.code = code
        self.message = message or _MESSAGES[code]
        self.headers = headers
        self.set_cookies = tuple(set_cookies)
        self.details = details


def plain_message(message: str | None, locale: str = "en") -> str | None:
    """Translate into `locale`, then drop control and formatting characters; cap at 500.

    Bidi overrides go too, and lone surrogates (they cannot be encoded as
    UTF-8). Translation comes first: cleaning a `Text` would give its plain
    English `str`. None when nothing is left to show.
    """
    if message is None:
        return None
    text = translate(message, locale)
    cleaned = "".join(ch for ch in text if unicodedata.category(ch) not in {"Cc", "Cf", "Cs"})
    cleaned = cleaned.strip()[:MAX_MESSAGE_LENGTH]
    return cleaned or None


def _sent_issue(issue: Issue, locale: str) -> ValidationIssue:
    return ValidationIssue(loc=issue.loc, msg=translate(issue.msg, locale), type=issue.type)


def error_response(
    status_code: int,
    code: ErrorCode,
    message: str | None = None,
    *,
    locale: str,
    details: Sequence[Issue] | None = None,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    """Build a contract error response. Messages are generic unless given.

    `Text` messages are translated into `locale` (the request's, see
    `_i18n.scope_locale`) here, before anything else touches them.
    """
    text = translate(message or _MESSAGES[code], locale)
    issues = None if details is None else [_sent_issue(issue, locale) for issue in details]
    body = ErrorResponse(error=ErrorBody(code=code, message=text, details=issues))
    return JSONResponse(body.model_dump(mode="json"), status_code=status_code, headers=headers)


def _loc_part(part: object) -> str | int:
    if isinstance(part, int) and not isinstance(part, bool):
        return part
    text = str(part)
    return text if len(text) <= _MAX_LOC_PART else text[: _MAX_LOC_PART - 1] + "…"


def validation_issues(errors: Sequence[Mapping[str, object]]) -> list[Issue]:
    """Reduce pydantic errors to `loc`/`msg`/`type`.

    Submitted values (`input`, `ctx`) are dropped; `ctx` is only read to
    translate the message (ADR-0025 §4). `loc` can contain client-chosen keys
    (e.g. unknown body fields), so each part is truncated and at most
    `_MAX_ISSUES` issues are returned.
    """
    issues: list[Issue] = []
    for error in errors[:_MAX_ISSUES]:
        loc = error.get("loc", ())
        parts = loc if isinstance(loc, tuple | list) else (loc,)
        issues.append(
            Issue(
                loc=[_loc_part(part) for part in parts],
                msg=issue_message(error),
                type=str(error.get("type", "")),
            )
        )
    return issues


def install_error_handlers(app: FastAPI, site: SpaSite) -> None:
    """Route every error through the contract format; unmatched GETs render the SPA."""

    # Starlette dispatches handlers by exception type, so the casts are safe.
    async def on_api_error(request: Request, exc: Exception) -> Response:
        error = cast("ApiError", exc)
        response = error_response(
            error.status_code,
            error.code,
            error.message,
            locale=scope_locale(request.scope),
            details=error.details,
            headers=error.headers,
        )
        for cookie in error.set_cookies:
            response.headers.append("set-cookie", cookie)
        return response

    async def on_http_error(request: Request, exc: Exception) -> Response:
        http_error = cast("StarletteHTTPException", exc)
        status = http_error.status_code
        locale = scope_locale(request.scope)
        if status == _NOT_FOUND:
            fallback = site.fallback(request)
            if fallback is not None:
                return fallback
            if request.method not in _SAFE_METHODS and not site.is_reserved(request):
                return error_response(
                    405, "method_not_allowed", locale=locale, headers={"Allow": "GET, HEAD"}
                )
        default: ErrorCode = "internal_error" if status >= _SERVER_ERROR else "invalid_query"
        headers = dict(http_error.headers) if http_error.headers else None
        code = _STATUS_CODES.get(status, default)
        return error_response(status, code, locale=locale, headers=headers)

    async def on_validation_error(request: Request, exc: Exception) -> Response:
        errors = cast("RequestValidationError", exc).errors()
        return error_response(
            422,
            "validation_error",
            locale=scope_locale(request.scope),
            details=validation_issues(errors),
        )

    async def on_disconnect(request: Request, exc: Exception) -> Response:
        # The browser left while sending the body (closed tab, navigation):
        # nothing went wrong and nobody reads the answer. No traceback, no
        # re-raise to the server; nothing was written (the body never arrived).
        del exc
        logger.debug("Client disconnected during %s %r", request.method, request.url.path)
        # The contract's error body, like FastAPI's own body-parse 400.
        return error_response(400, "invalid_query", locale=scope_locale(request.scope))

    async def on_unhandled(request: Request, exc: Exception) -> Response:
        # Starlette re-raises after this response is sent, so host error handlers
        # and monitoring still see admin failures (documented in ADR-0008).
        if isinstance(exc, StatementError):
            # Database errors embed the SQL and its parameters (row values):
            # log only the error types.
            logger.error(
                "Database error in %s %r: %s (%s)",
                request.method,
                request.url.path,
                type(exc).__name__,
                type(exc.orig).__name__,
            )
        else:
            # %r: a decoded path may carry control characters (log injection).
            logger.error("Unhandled error in %s %r", request.method, request.url.path, exc_info=exc)
        return error_response(500, "internal_error", locale=scope_locale(request.scope))

    async def on_store_unavailable(request: Request, exc: Exception) -> Response:
        del exc  # its message may name the backend's address
        logger.error("Session store unavailable in %s %r", request.method, request.url.path)
        return error_response(503, "service_unavailable", locale=scope_locale(request.scope))

    async def on_limiter_unavailable(request: Request, exc: Exception) -> Response:
        del exc  # its message may name the backend's address
        logger.error("Rate limiter unavailable in %s %r", request.method, request.url.path)
        return error_response(503, "service_unavailable", locale=scope_locale(request.scope))

    app.add_exception_handler(StoreUnavailable, on_store_unavailable)
    app.add_exception_handler(RateLimiterUnavailable, on_limiter_unavailable)
    app.add_exception_handler(ApiError, on_api_error)
    app.add_exception_handler(StarletteHTTPException, on_http_error)
    app.add_exception_handler(RequestValidationError, on_validation_error)
    app.add_exception_handler(ClientDisconnect, on_disconnect)
    app.add_exception_handler(Exception, on_unhandled)
