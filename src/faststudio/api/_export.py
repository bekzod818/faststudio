"""Export files: cells, the CSV stream, the Excel workbook and the slot-owning response.

Private (ADR-0022). The route (`api/export.py`) runs every check before the
response exists; this module only turns already scoped rows into a file.
`openpyxl` (the `faststudio[excel]` extra) is imported here only, lazily,
when an Excel file is built.
"""

from __future__ import annotations

import codecs
import csv
import importlib.util
import io
import json
import logging
import re
from collections.abc import AsyncGenerator, Callable, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cache
from tempfile import SpooledTemporaryFile
from typing import IO, TYPE_CHECKING

import anyio
from fastapi import Request
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from faststudio._i18n import Text, translate
from faststudio.api._authz import viewable
from faststudio.api._context import AdminContext
from faststudio.api._scope import Scope as RowScope
from faststudio.api._serialize import encode_field, relation_labels
from faststudio.api.auth import get_context
from faststudio.introspection._fields import FieldSpec
from faststudio.registry import RegisteredModel
from faststudio.schemas.contract import ExportFormat

if TYPE_CHECKING:
    from openpyxl.cell.cell import Cell
    from openpyxl.worksheet._write_only import WriteOnlyWorksheet

logger = logging.getLogger("faststudio.api")

#: Rows per database fetch and per relation-label batch.
BATCH_SIZE = 500
MEDIA_TYPES: dict[ExportFormat, str] = {
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
#: An Excel workbook stays in memory up to this size, then moves to a temporary file.
SPOOL_SIZE = 8 * 1024 * 1024
#: Bytes per body chunk when a built workbook is sent.
CHUNK_SIZE = 64 * 1024
#: Excel's limit on the characters of one cell.
XLSX_CELL_LIMIT = 32_767
#: Seconds the clean-up of a stream may take after a disconnect or a cancellation.
CLOSE_TIMEOUT = 10.0

#: A spreadsheet treats a cell starting with one of these as a formula.
_FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")
#: A negative number in its wire form: the only text starting with `-` left as is.
_NEGATIVE_NUMBER = re.compile(r"-[0-9]+(?:\.[0-9]+)?(?:[eE][-+]?[0-9]+)?")


@cache
def _has_openpyxl() -> bool:
    return importlib.util.find_spec("openpyxl") is not None


def available_formats() -> tuple[ExportFormat, ...]:
    """Return the formats this installation can write (`xlsx` needs the `excel` extra)."""
    return ("csv", "xlsx") if _has_openpyxl() else ("csv",)


def guard_formula(text: str) -> str:
    """Prefix `'` to text a spreadsheet would run as a formula (ADR-0022 §8)."""
    return "'" + text if text.startswith(_FORMULA_STARTS) else text


def _wire_type(spec: FieldSpec) -> str:
    return spec.relation.value_type if spec.relation is not None else spec.type


def _text(spec: FieldSpec, value: object) -> tuple[str, bool]:
    """Return the field's wire value as text, and whether it needs the formula guard.

    Numbers and booleans on the wire never do. Every text value does,
    whatever the field type, because an adapter may publish any string as a
    date, a UUID or a decimal (ADR-0019); the one exception is a negative
    decimal in its plain wire form.
    """
    wire = encode_field(spec, value)
    if wire is None:
        return "", False
    if spec.upload is not None and isinstance(wire, dict):
        wire = wire["name"]  # a file field exports its name (ADR-0023 §12)
    if isinstance(wire, bool):
        return ("true" if wire else "false"), False
    if isinstance(wire, int | float):
        return str(wire), False
    if isinstance(wire, dict | list):
        return json.dumps(wire, ensure_ascii=False, separators=(",", ":")), True
    text = str(wire)
    plain = _wire_type(spec) == "decimal" and _NEGATIVE_NUMBER.fullmatch(text) is not None
    return text, not plain


def cell(spec: FieldSpec, value: object) -> str:
    """One CSV cell: the field's wire value as text, guarded against formulas (§8)."""
    text, guarded = _text(spec, value)
    return guard_formula(text) if guarded else text


def filename(registered: RegisteredModel, file_format: str) -> str:
    """`<identity>-<UTC date>.<ext>`; identities are already `[a-z0-9_-]`."""
    return f"{registered.identity}-{datetime.now(UTC).date().isoformat()}.{file_format}"


class _Columns:
    """The exported columns: each field, and a label column after each relation.

    Headers are in `locale`, the admin's `default_locale` (ADR-0025 §6).
    """

    def __init__(
        self, registered: RegisteredModel, labelled: frozenset[str], locale: str = "en"
    ) -> None:
        self.specs = [registered.field_specs[name] for name in registered.export_fields]
        self.labelled = [spec.name for spec in self.specs if spec.name in labelled]
        self.locale = locale

    def raw_header(self) -> list[str]:
        """Return the header labels, unescaped (Excel cells are typed as strings instead)."""
        names: list[str] = []
        for spec in self.specs:
            label = translate(spec.label, self.locale)
            names.append(label)
            if spec.name in self.labelled:
                names.append(Text("export.label_column", label=label).render(self.locale))
        return names

    def header(self) -> list[str]:
        """Return the CSV header row, guarded against formulas."""
        return [guard_formula(name) for name in self.raw_header()]

    def raw_values(self, obj: object, labels: dict[str, str]) -> list[str]:
        """Return one row's texts, unescaped."""
        cells: list[str] = []
        for spec in self.specs:
            cells.append(_text(spec, getattr(obj, spec.name))[0])
            if spec.name in self.labelled:
                cells.append(labels.get(spec.name, ""))
        return cells

    def values(self, obj: object, labels: dict[str, str]) -> list[str]:
        """Return one CSV row, guarded against formulas."""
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
    """Everything the file needs from the request, resolved before the response.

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
    columns = _Columns(
        registered, _labelled_fields(context, registered), context.settings.default_locale
    )
    visible = await viewable(request)
    for name in columns.labelled:  # run each label target's visible_rows hook now
        relation = registered.field_specs[name].relation
        target = None if relation is None else context.registry.target_of(relation.target)
        if target is not None and target.identity in visible:
            await scope.where(target)
    return ExportPlan(context, registered, columns, visible, scope)


Batch = list[tuple[object, dict[str, str]]]


async def _batches(
    plan: ExportPlan, session: AsyncSession, statement: Select[object], limit: int
) -> AsyncGenerator[Batch, None]:
    """Yield the rows with their relation labels, `BATCH_SIZE` at a time (§6).

    Rows come from one server-side cursor on the request's session, which
    stays open until the file is done. Relation labels are read on a second
    session: MySQL's unbuffered cursors allow no other query on their
    connection until the result is read. At most `limit` rows are yielded,
    whatever the earlier count said. The cursor is closed however this ends,
    within `CLOSE_TIMEOUT` when cancelled.
    """
    sent = 0
    result = await session.stream_scalars(statement.execution_options(yield_per=BATCH_SIZE))
    try:
        async with plan.context.session_maker() as label_session:
            async for partition in result.partitions(BATCH_SIZE):
                rows: Sequence[object] = partition[: limit - sent]
                labels = await relation_labels(
                    label_session,
                    plan.context.registry,
                    plan.registered,
                    rows,
                    plan.columns.labelled,
                    visible=plan.visible,
                    scope=plan.scope,
                )
                sent += len(rows)
                yield list(zip(rows, labels, strict=True))
                if sent >= limit:
                    break
    finally:
        with anyio.move_on_after(CLOSE_TIMEOUT, shield=True):
            await result.close()


async def csv_rows(
    plan: ExportPlan, session: AsyncSession, statement: Select[object], limit: int
) -> AsyncGenerator[bytes, None]:
    """Stream the export as UTF-8 CSV with a BOM and a header row (ADR-0022 §6, §8)."""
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
        async with aclosing(_batches(plan, session, statement, limit)) as batches:
            async for batch in batches:
                for obj, labels in batch:
                    writer.writerow(columns.values(obj, labels))
                sent += len(batch)
                yield take()
    except Exception as exc:
        # Headers are sent: the client gets a broken download, never a short file.
        logger.error(
            "Export of %s failed after %d rows: %s",
            plan.registered.identity,
            sent,
            type(exc).__name__,
        )
        raise


def xlsx_text(text: str) -> str:
    """Return a cell's text as Excel takes it: no control characters, 32,767 at most."""
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE  # noqa: PLC0415 - the `excel` extra

    return ILLEGAL_CHARACTERS_RE.sub("", text)[:XLSX_CELL_LIMIT]


async def xlsx_file(
    plan: ExportPlan, session: AsyncSession, statement: Select[object], limit: int
) -> IO[bytes]:
    """Build the export as an Excel workbook in a spooled temporary file (ADR-0022 §9).

    An xlsx file is a zip that is complete only when saved, so it is built
    before the response starts; a failure here is an ordinary `500`. Every
    cell is a string cell, so a value starting with `=` is never a formula,
    and no `'` is added. The caller closes the returned file.
    """
    from openpyxl import Workbook  # noqa: PLC0415 - the `excel` extra, imported lazily
    from openpyxl.cell import WriteOnlyCell  # noqa: PLC0415

    workbook = Workbook(write_only=True)
    sheet = workbook.create_sheet(title=plan.registered.identity[:31])

    def row(texts: list[str]) -> list[Cell]:
        cells: list[Cell] = []
        for text in texts:
            item = WriteOnlyCell(sheet, value=xlsx_text(text))
            item.data_type = "s"  # never a formula, whatever the first character
            cells.append(item)
        return cells

    columns = plan.columns

    def append(batch: Batch) -> None:
        for obj, labels in batch:
            sheet.append(row(columns.raw_values(obj, labels)))

    try:
        sheet.append(row(columns.raw_header()))
        async with aclosing(_batches(plan, session, statement, limit)) as batches:
            async for batch in batches:
                # Serialising a batch writes XML to openpyxl's temporary file: off the loop.
                # The rows' exported columns are loaded and relationships raise, so
                # reading them in a thread runs no query.
                await anyio.to_thread.run_sync(append, batch)
        file: IO[bytes] = SpooledTemporaryFile(max_size=SPOOL_SIZE)  # noqa: SIM115 - returned
        try:
            await anyio.to_thread.run_sync(workbook.save, file)
            file.seek(0)
        except BaseException:
            file.close()
            raise
    except BaseException:
        _discard(sheet)
        raise
    return file


def _discard(sheet: WriteOnlyWorksheet) -> None:
    """Finish and delete the temporary file of an unsaved write-only sheet.

    openpyxl writes a write-only sheet's rows to its own temporary file and
    removes it only when the workbook is saved; after a failure this does it.
    `_writer`, `out` and `cleanup()` are openpyxl internals, checked against
    3.1.3 to 3.1.5 (the extra pins `<4`); tests on `ALL_TEMP_FILES` catch a change.
    """
    with suppress(Exception):
        if not sheet.closed:
            sheet.close()
    writer = getattr(sheet, "_writer", None)
    if writer is not None and isinstance(getattr(writer, "out", None), str):
        with suppress(Exception):  # already removed, or never created
            writer.cleanup()


async def file_chunks(file: IO[bytes]) -> AsyncGenerator[bytes, None]:
    """Send a built file in chunks; the response's `release` closes it.

    Reads run in a worker thread: past `SPOOL_SIZE` the file is on disk.
    """
    while chunk := await anyio.to_thread.run_sync(file.read, CHUNK_SIZE):
        yield chunk


class ExportResponse(StreamingResponse):
    """An export that frees its admin's export slot however it ends (ADR-0022 §7).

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
        label session before the request's session is torn down. The
        clean-up is shielded from cancellation for at most `CLOSE_TIMEOUT`.
        """
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                with anyio.move_on_after(CLOSE_TIMEOUT, shield=True):
                    await self._content.aclose()
            finally:
                self._release()
