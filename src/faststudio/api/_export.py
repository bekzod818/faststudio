"""CSV export: cells, the row stream and the slot-owning response (ADR-0022).

Private. The route (`api/export.py`) runs every check before the response
exists; this module only turns already scoped rows into a file.
"""

from __future__ import annotations

import codecs
import csv
import io
import json
import logging
import re
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

import anyio
from fastapi import Request
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from faststudio.api._authz import viewable
from faststudio.api._context import AdminContext
from faststudio.api._scope import Scope as RowScope
from faststudio.api._serialize import encode_field, relation_labels
from faststudio.api.auth import get_context
from faststudio.introspection._fields import FieldSpec
from faststudio.registry import RegisteredModel
from faststudio.schemas.contract import ExportFormat

logger = logging.getLogger("faststudio.api")

#: Rows per database fetch and per relation-label batch.
BATCH_SIZE = 500
#: Formats this installation can write (`xlsx` arrives with the `excel` extra, M39).
AVAILABLE_FORMATS: tuple[ExportFormat, ...] = ("csv",)
CSV_MEDIA_TYPE = "text/csv; charset=utf-8"

#: A spreadsheet treats a cell starting with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
#: A negative number in its wire form: the only text starting with `-` left as is.
_NEGATIVE_NUMBER = re.compile(r"-[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")


def guard_formula(text: str) -> str:
    """Prefix `'` to text a spreadsheet would run as a formula (ADR-0022 §8)."""
    return "'" + text if text.startswith(_FORMULA_STARTS) else text


def _wire_type(spec: FieldSpec) -> str:
    return spec.relation.value_type if spec.relation is not None else spec.type


def cell(spec: FieldSpec, value: object) -> str:
    """One CSV cell: the field's wire value as text (ADR-0022 §8).

    Numbers and booleans on the wire are written as they are. Every text value
    is escaped, whatever the field type, because an adapter may publish any
    string as a date, a UUID or a decimal (ADR-0019); the one exception is a
    negative decimal in its plain wire form.
    """
    wire = encode_field(spec, value)
    if wire is None:
        return ""
    if isinstance(wire, bool):
        return "true" if wire else "false"
    if isinstance(wire, int | float):
        return str(wire)
    if isinstance(wire, dict | list):
        return guard_formula(json.dumps(wire, ensure_ascii=False, separators=(",", ":")))
    text = str(wire)
    if _wire_type(spec) == "decimal" and _NEGATIVE_NUMBER.fullmatch(text):
        return text
    return guard_formula(text)


def filename(registered: RegisteredModel, file_format: str) -> str:
    """`<identity>-<UTC date>.<ext>`; identities are already `[a-z0-9_-]`."""
    return f"{registered.identity}-{datetime.now(UTC).date().isoformat()}.{file_format}"


class _Columns:
    """The exported columns: each field, and a label column after each relation."""

    def __init__(self, registered: RegisteredModel, labelled: frozenset[str]) -> None:
        self.specs = [registered.field_specs[name] for name in registered.export_fields]
        self.labelled = [spec.name for spec in self.specs if spec.name in labelled]

    def header(self) -> list[str]:
        names: list[str] = []
        for spec in self.specs:
            names.append(guard_formula(spec.label))
            if spec.name in self.labelled:
                names.append(guard_formula(f"{spec.label} (label)"))
        return names

    def values(self, obj: object, labels: dict[str, str]) -> list[str]:
        cells: list[str] = []
        for spec in self.specs:
            cells.append(cell(spec, getattr(obj, spec.name)))
            if spec.name in self.labelled:
                cells.append(guard_formula(labels.get(spec.name, "")))
        return cells


def _labelled_fields(context: AdminContext, registered: RegisteredModel) -> frozenset[str]:
    return frozenset(
        name
        for name in registered.export_fields
        if (spec := registered.field_specs[name]).relation is not None
        and context.registry.target_of(spec.relation.target) is not None
    )


@dataclass(frozen=True, slots=True)
class ExportPlan:
    """Everything the stream needs from the request, resolved before the response.

    Built by the route, so a failing `has_view_permission` or `visible_rows`
    hook of a label target is an ordinary JSON error, not a broken download
    (ADR-0022 §5).
    """

    context: AdminContext
    registered: RegisteredModel
    columns: _Columns
    visible: frozenset[str]
    scope: RowScope


async def plan_export(request: Request, registered: RegisteredModel) -> ExportPlan:
    """Resolve the columns, the viewable models and the row scope of an export."""
    context = get_context(request)
    scope = RowScope(request)
    columns = _Columns(registered, _labelled_fields(context, registered))
    visible = await viewable(request)
    for name in columns.labelled:  # run each label target's visible_rows hook now
        relation = registered.field_specs[name].relation
        target = None if relation is None else context.registry.target_of(relation.target)
        if target is not None and target.identity in visible:
            await scope.where(target)
    return ExportPlan(context, registered, columns, visible, scope)


async def csv_rows(
    plan: ExportPlan, session: AsyncSession, statement: Select[object], limit: int
) -> AsyncGenerator[bytes, None]:
    """Stream the export as UTF-8 CSV with a BOM and a header row (ADR-0022 §6, §8).

    Rows come from one server-side cursor on the request's session, which
    stays open until the stream ends. Relation labels are read on a second
    session: MySQL's unbuffered cursors allow no other query on their
    connection until the result is read. At most `limit` rows are sent,
    whatever the earlier count said. The cursor is closed however the stream
    ends.
    """
    registered = plan.registered
    columns = plan.columns
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    def take() -> bytes:
        data = buffer.getvalue().encode("utf-8")
        buffer.seek(0)
        buffer.truncate(0)
        return data

    writer.writerow(columns.header())
    yield codecs.BOM_UTF8 + take()
    sent = 0
    try:
        result = await session.stream_scalars(statement.execution_options(yield_per=BATCH_SIZE))
        try:
            async with plan.context.session_maker() as label_session:
                async for partition in result.partitions(BATCH_SIZE):
                    batch: Sequence[object] = partition[: limit - sent]
                    labels = await relation_labels(
                        label_session,
                        plan.context.registry,
                        registered,
                        batch,
                        columns.labelled,
                        visible=plan.visible,
                        scope=plan.scope,
                    )
                    for obj, label in zip(batch, labels, strict=True):
                        writer.writerow(columns.values(obj, label))
                    sent += len(batch)
                    yield take()
                    if sent >= limit:
                        break
        finally:
            with anyio.CancelScope(shield=True):
                await result.close()
    except Exception as exc:
        # Headers are sent: the client gets a broken download, never a short file.
        logger.error(
            "Export of %s failed after %d rows: %s",
            registered.identity,
            sent,
            type(exc).__name__,
        )
        raise


class ExportResponse(StreamingResponse):
    """A streamed export that frees its admin's export slot however it ends (ADR-0022 §7).

    The slot is released around the whole ASGI call, not in the body
    generator, so a client that disconnects before or during the stream, or a
    failed send, frees it too.
    """

    def __init__(
        self,
        content: AsyncGenerator[bytes, None],
        *,
        release: Callable[[], None],
        media_type: str,
        headers: dict[str, str],
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self._content = content
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response, then close the stream and free the slot.

        Starlette does not close the body generator when the client
        disconnects or a send fails; closing it here ends the cursor and the
        label session before the request's session is torn down.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                with anyio.CancelScope(shield=True):
                    await self._content.aclose()
            finally:
                self._release()
