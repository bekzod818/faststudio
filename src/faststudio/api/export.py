"""Export route: a filtered list as a file (ADR-0022).

Every check runs before the response exists, so each refusal is an ordinary
JSON error (ADR-0022 §5): permissions (403), parameters (400) and format
(422), the admin's export slot (429), the row count (422
``export_too_large``), then the audit event.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from faststudio.api._audit import http_event, record_auth_event
from faststudio.api._authz import require, resolve_permissions
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._export import (
    MEDIA_TYPES,
    ExportResponse,
    available_formats,
    csv_rows,
    file_chunks,
    filename,
    plan_export,
    xlsx_file,
)
from faststudio.api._paths import API_PREFIX
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.errors import ApiError
from faststudio.auth.permissions import has_perm
from faststudio.query._list import export_statements
from faststudio.query._params import parse_export_params
from faststudio.registry import EXPORT_PERMISSION, RegisteredModel
from faststudio.schemas.contract import ValidationIssue
from faststudio.security.headers import mark_locale_independent

router = APIRouter(
    prefix=API_PREFIX, dependencies=[Depends(current_user), Depends(resolve_permissions)]
)


async def export_allowed(request: Request, registered: RegisteredModel) -> bool:
    """Whether the admin may export `registered`: opted in, plus the `export` permission.

    The view permission is checked separately (the route requires it; `/meta`
    lists only viewable models).
    """
    return registered.can_export and await has_perm(
        request, f"{registered.identity}.{EXPORT_PERMISSION}"
    )


def _locale_independent(request: Request) -> None:
    """Send the file without `Vary`/`Content-Language`: it never depends on the locale.

    ADR-0025 §6. Marked only once the file response is certain; refusals and failures before
    it are ordinary, localized JSON errors.
    """
    mark_locale_independent(request.scope)


@router.get("/models/{identity}/export")
async def export_items(
    request: Request, registered: ModelDep, session: DbSession, user: CurrentUser
) -> Response:
    """Download the records matching the list's search, filters and ordering."""
    await require(request, registered, "view")
    if not await export_allowed(request, registered):
        raise ApiError(403, "forbidden")
    file_format, params = parse_export_params(request.query_params.multi_items(), registered)
    if file_format not in available_formats():
        msg = "Excel export needs the faststudio[excel] extra."
        issue = ValidationIssue(loc=["query", "format"], msg=msg, type="extra_required")
        raise ApiError(422, "validation_error", msg, details=[issue])
    context = get_context(request)
    limit = context.settings.max_export_rows
    slots = context.export_slots
    if not slots.acquire(user.id):
        raise ApiError(429, "rate_limited", "An export of yours is still running.")
    try:
        plan = await plan_export(request, registered)
        criterion = await plan.scope.where(registered)
        rows, count = export_statements(registered, params, criterion, limit)
        total = (await session.execute(count)).scalar_one()
        if total > limit:
            msg = f"At most {limit:,} rows can be exported; narrow the list with search or filters."
            raise ApiError(422, "export_too_large", msg)
        changes = {
            "format": file_format,
            "rows": total,
            "filters": sorted(params.filters),
            "search": params.q is not None,
        }
        event = http_event(request, user, "export", model=registered.identity, changes=changes)
        await record_auth_event(context, event)  # fails open, like auth events (§11)
        disposition = f'attachment; filename="{filename(registered, file_format)}"'
        if file_format == "xlsx":
            # A zip is complete only when saved: build it now, so a failure is a 500 (§9).
            file = await xlsx_file(plan, session, rows, limit)

            def release() -> None:
                try:
                    file.close()
                finally:
                    slots.release(user.id)

            try:
                body = file_chunks(file)
                _locale_independent(request)
                return ExportResponse(
                    body,
                    release=release,
                    media_type=MEDIA_TYPES[file_format],
                    headers={"Content-Disposition": disposition},
                )
            except BaseException:
                file.close()  # the response never existed to close it
                raise
        _locale_independent(request)
        return ExportResponse(
            csv_rows(plan, session, rows, limit),
            release=lambda: slots.release(user.id),
            media_type=MEDIA_TYPES[file_format],
            headers={"Content-Disposition": disposition},
        )
    except BaseException:
        slots.release(user.id)  # until the response exists, the route owns the slot
        raise
