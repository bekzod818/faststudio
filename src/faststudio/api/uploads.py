"""Upload and download routes for upload fields (ADR-0023 §5, §9).

Upload: the body is the raw file; ``X-FastStudio-Filename`` carries its
original name, percent-encoded UTF-8. The JSON body limit does not apply: the
field's ``max_bytes`` does, on ``Content-Length`` and again while streaming.

Both routes run every check that needs the database first, then close the
request's database session, so no pooled connection is held while bytes move.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect

from faststudio._files import (
    SNIFF_BYTES,
    check_upload,
    download_type,
    is_key,
    name_of,
    new_key,
    safe_name,
    sniff_raster,
)
from faststudio._i18n import Text
from faststudio.api._authz import allowed, require, resolve_permissions
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api._limits import write_limit
from faststudio.api._paths import API_PREFIX
from faststudio.api._records import load_or_404
from faststudio.api._scope import Scope
from faststudio.api._uploads import sign_token
from faststudio.api.auth import CurrentUser, current_user, get_context
from faststudio.api.errors import ApiError, Issue
from faststudio.schemas.contract import UploadResponse
from faststudio.security.headers import mark_download
from faststudio.storage import Storage, StorageFull, StorageUnavailable, Upload

logger = logging.getLogger("faststudio.api")

#: Downloads: a read, so no write limit.
router = APIRouter(
    prefix=API_PREFIX, dependencies=[Depends(current_user), Depends(resolve_permissions)]
)
#: Uploads: a write, counted right after authentication (ADR-0031 §3; route test).
upload_router = APIRouter(
    prefix=API_PREFIX,
    dependencies=[Depends(current_user), Depends(write_limit), Depends(resolve_permissions)],
)

FILENAME_HEADER = "x-faststudio-filename"
#: Longest accepted (percent-encoded) filename header.
MAX_FILENAME_HEADER = 1024


class _TooLargeError(Exception):
    """The body grew past the field's `max_bytes` while streaming."""


def _too_large(upload: Upload) -> ApiError:
    return ApiError(413, "payload_too_large", Text("error.file_too_large", count=upload.max_bytes))


def _invalid(loc: list[str | int], msg: str, kind: str) -> ApiError:
    """422 whose message is the issue's own text (`msg` may be a `Text`)."""
    issue = Issue(loc=loc, msg=msg, type=kind)
    return ApiError(422, "validation_error", msg, details=[issue])


def _filename(request: Request) -> str:
    """Return the safe name from `X-FastStudio-Filename` (422 when missing or not UTF-8)."""
    raw = request.headers.get(FILENAME_HEADER)
    loc: list[str | int] = ["header", "X-FastStudio-Filename"]
    message = Text("issue.filename_header")
    if not raw or len(raw) > MAX_FILENAME_HEADER or not raw.isascii():
        raise _invalid(loc, message, "filename")
    try:
        original = unquote(raw, errors="strict")
    except UnicodeDecodeError:
        raise _invalid(loc, message, "filename") from None
    return safe_name(original)


async def _discard(storage: Storage, key: str) -> None:
    try:
        await storage.delete(key)
    except Exception as exc:  # the original failure is what the client needs
        logger.warning("Could not delete a failed upload: %s", type(exc).__name__)


async def _store(request: Request, storage: Storage, upload: Upload, name: str) -> str:
    """Check the first bytes, then stream the body into a new key; return the key."""
    stream = request.stream().__aiter__()
    head, finished = b"", False
    while len(head) < SNIFF_BYTES:
        try:
            head += await anext(stream)
        except StopAsyncIteration:
            finished = True
            break
    if len(head) > upload.max_bytes:
        raise _too_large(upload)
    problem = check_upload(upload, name, head)
    if problem is not None:
        raise _invalid(["body"], problem, "file_type")
    received, exceeded = len(head), False

    async def chunks() -> AsyncIterator[bytes]:
        nonlocal received, exceeded
        yield head
        if finished:
            return
        async for chunk in stream:
            received += len(chunk)
            if received > upload.max_bytes:
                exceeded = True
                raise _TooLargeError
            yield chunk

    key = new_key(name)
    try:
        await storage.save(key, chunks())
    except Exception as exc:
        await _discard(storage, key)
        if exceeded:  # a storage may wrap what the chunks raised: the cap decides first
            raise _too_large(upload) from None
        if isinstance(exc, ClientDisconnect):
            raise  # answered quietly by the app's disconnect handler
        if isinstance(exc, StorageFull):  # before its base, StorageUnavailable (ADR-0031 §4)
            logger.warning("Upload storage full")
            raise ApiError(507, "storage_full") from None
        if isinstance(exc, StorageUnavailable):
            logger.warning("Upload storage unavailable")
            raise ApiError(503, "service_unavailable") from None
        logger.error("Upload storage failed: %s", type(exc).__name__)
        raise ApiError(500, "internal_error") from None
    except BaseException:  # cancelled (shutdown, disconnect): still leave nothing
        await asyncio.shield(_discard(storage, key))
        raise
    return key


@upload_router.post(
    "/models/{identity}/fields/{field}/upload", status_code=201, response_model=UploadResponse
)
async def upload_file(
    request: Request, registered: ModelDep, field: str, session: DbSession, user: CurrentUser
) -> UploadResponse:
    """Store a file for an upload field; send the token as the field's value to save it.

    Needs create or edit permission on the model (without an object); the
    field must be a writable upload field (404 otherwise). One upload at a
    time per admin account (429).
    """
    if not (
        await allowed(request, registered, "create") or await allowed(request, registered, "edit")
    ):
        raise ApiError(403, "forbidden")
    spec = registered.field_specs.get(field)
    context = get_context(request)
    storage = context.storage
    if spec is None or spec.upload is None or spec.readonly or storage is None:
        raise ApiError(404, "not_found")
    upload = spec.upload
    declared = request.headers.get("content-length")
    if declared and declared.isascii() and declared.isdigit() and int(declared) > upload.max_bytes:
        raise _too_large(upload)
    name = _filename(request)
    # Nothing below needs the database: give the connection back before any byte moves.
    await session.close()
    slots = context.upload_slots
    if not slots.acquire(user.id):
        # No Retry-After on purpose: the SPA retries a 429 without one (a busy
        # slot) and stops on one with it (the write rate limit).
        raise ApiError(429, "rate_limited", Text("error.upload_running"))
    try:
        key = await _store(request, storage, upload, name)
    finally:
        slots.release(user.id)
    token = sign_token(context, user_id=user.id, identity=registered.identity, field=field, key=key)
    return UploadResponse(token=token, name=name_of(key))


async def _head(chunks: AsyncIterator[bytes]) -> bytes:
    """Read at least SNIFF_BYTES from `chunks` (less only at the end of the file)."""
    head = b""
    async for chunk in chunks:
        head += chunk
        if len(head) >= SNIFF_BYTES:
            break
    return head


async def _send(head: bytes, chunks: AsyncIterator[bytes]) -> AsyncIterator[bytes]:
    try:
        if head:
            yield head
        async for chunk in chunks:
            yield chunk
    finally:
        await _close(chunks)


async def _close(chunks: AsyncIterator[bytes]) -> None:
    close = getattr(chunks, "aclose", None)
    if close is not None:
        await close()


@router.get("/models/{identity}/items/{pk}/files/{field}")
async def download_file(
    request: Request,
    registered: ModelDep,
    pk: str,
    field: str,
    session: DbSession,
    *,
    inline: str | None = None,
) -> StreamingResponse:
    """Send a record's stored file, as an attachment unless an image is shown inline.

    The record is loaded like a retrieve (view permission and hook, visible
    rows): missing, hidden, empty or a file that is gone are all 404.
    ``inline=1`` is honoured only for image fields whose bytes are a raster
    image; everything else is an attachment. The response gets the download
    CSP from the security headers middleware.
    """
    await require(request, registered, "view")
    if inline not in {None, "1"}:
        raise _invalid(["query", "inline"], "inline must be 1 or absent.", "inline")
    spec = registered.field_specs.get(field)
    storage = get_context(request).storage
    if spec is None or spec.upload is None or storage is None:
        raise ApiError(404, "not_found")
    obj = await load_or_404(session, registered, pk, await Scope(request).where(registered))
    if not await allowed(request, registered, "view", obj):
        raise ApiError(404, "not_found")
    key = getattr(obj, field)
    if not is_key(key):
        raise ApiError(404, "not_found")  # empty, or not a key FastStudio wrote
    try:
        chunks = await storage.open(key)
    except FileNotFoundError:
        raise ApiError(404, "not_found") from None
    except StorageUnavailable:
        logger.warning("Download storage unavailable")
        raise ApiError(503, "service_unavailable") from None
    try:
        # Nothing below needs the database: give the connection back before any byte moves.
        await session.close()
        name = name_of(key)
        media_type, disposition, head = download_type(name), "attachment", b""
        if inline is not None and spec.upload.kind == "image":
            head = await _head(chunks)
            if (sniffed := sniff_raster(head)) is not None:
                media_type, disposition = sniffed, "inline"
    except BaseException as exc:
        await _close(chunks)
        if isinstance(exc, StorageUnavailable):
            logger.warning("Download storage unavailable")
            raise ApiError(503, "service_unavailable") from None
        raise
    mark_download(request.scope)
    return StreamingResponse(
        _send(head, chunks),
        media_type=media_type,
        headers={"Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(name)}"},
    )
