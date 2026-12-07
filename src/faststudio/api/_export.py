"""CSV export: cells, the row stream and the slot-owning response (ADR-0022).

Private. The route (`api/export.py`) runs every check before the response
exists; this module only turns already scoped rows into a file.
"""

from __future__ import annotations

import csv
import io
import json
import logging
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, datetime

from fastapi import Request
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from faststudio.api._authz import viewable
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
#: Wire types whose text is never a formula: their values are not escaped.
_PLAIN_TYPES = frozenset(
    {"integer", "float", "decimal", "date", "datetime", "time", "boolean", "uuid"}
)


def guard_formula(text: str) -> str:
    """Prefix `'` to text a spreadsheet would run as a formula (ADR-0022 §8)."""
    return "'" + text if text.startswith(_FORMULA_STARTS) else text


def _wire_type(spec: FieldSpec) -> str:
    return spec.relation.value_type if spec.relation is not None else spec.type


def cell(spec: FieldSpec, value: object) -> str:
    """One CSV cell: the field's wire value as text, escaped unless it is a plain type."""
    wire = encode_field(spec, value)
    if wire is None:
        return ""
    if isinstance(wire, bool):
        text = "true" if wire else "false"
    elif isinstance(wire, dict | list):
        text = json.dumps(wire, ensure_ascii=False, separators=(",", ":"))
    else:
        text = str(wire)
    return text if _wire_type(spec) in _PLAIN_TYPES else guard_formula(text)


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


def _labelled_fields(request: Request, registered: RegisteredModel) -> frozenset[str]:
    registry = get_context(request).registry
    return frozenset(
        name
        for name in registered.export_fields
        if (spec := registered.field_specs[name]).relation is not None
        and registry.target_of(spec.relation.target) is not None
    )


async def csv_rows(
    request: Request,
    session: AsyncSession,
    registered: RegisteredModel,
    statement: Select[object],
    limit: int,
) -> AsyncIterator[bytes]:
    """Stream the export as UTF-8 CSV with a BOM and a header row (ADR-0022 §6, §8).

    Rows come from one server-side cursor on the request's session. Relation
    labels are read on a second session: MySQL's unbuffered cursors allow no
    other query on their connection until the result is read. At most `limit`
    rows are sent, whatever the earlier count said.
    """
    context = get_context(request)
    columns = _Columns(registered, _labelled_fields(request, registered))
    visible = await viewable(request)
    scope = RowScope(request)
    buffer = io.StringIO()
    writer = csv.writer(buffer)

    def take() -> bytes:
        data = buffer.getvalue().encode("utf-8")
        buffer.seek(0)
        buffer.truncate(0)
        return data

    writer.writerow(columns.header())
    yield "﻿".encode() + take()
    sent = 0
    try:
        result = await session.stream_scalars(statement.execution_options(yield_per=BATCH_SIZE))
        async with context.session_maker() as label_session:
            async for partition in result.partitions(BATCH_SIZE):
                batch: Sequence[object] = partition[: limit - sent]
                labels = await relation_labels(
                    label_session,
                    context.registry,
                    registered,
                    batch,
                    columns.labelled,
                    visible=visible,
                    scope=scope,
                )
                for obj, label in zip(batch, labels, strict=True):
                    writer.writerow(columns.values(obj, label))
                sent += len(batch)
                yield take()
                if sent >= limit:
                    break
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
        content: AsyncIterator[bytes],
        *,
        release: Callable[[], None],
        media_type: str,
        headers: dict[str, str],
    ) -> None:
        super().__init__(content, media_type=media_type, headers=headers)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the response, then free the slot."""
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._release()
