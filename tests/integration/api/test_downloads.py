"""Downloads and the file lifecycle (ADR-0023 §7, §9, M44).

Runs on SQLite, and on PostgreSQL and MySQL when their URLs are set.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi.responses import StreamingResponse
from sqlalchemy import event, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from starlette.requests import Request

from faststudio._files import new_key
from faststudio.api import _lifecycle, uploads, write
from faststudio.api.errors import ApiError
from faststudio.security.headers import (
    CONTENT_SECURITY_POLICY,
    DOWNLOAD_CACHE,
    DOWNLOAD_CSP,
    mark_download,
)
from faststudio.storage import LocalStorage, StorageUnavailable
from tests.integration.api.test_uploads import (
    API,
    PDF,
    PNG,
    SVG,
    Product,
    ProductAdmin,
    Shelf,
    SignIn,
    _files,
    _headers,
    _patch,
    _stored,
    _token,
    _upload,
    admin,
    db,
    options,
    sign_in,
    sink,
    storage,
)

__all__ = ["admin", "db", "options", "sign_in", "sink", "storage"]  # fixtures

GIF = b"GIF89a"  # shorter than the sniffed head: the whole file


def _url(pk: int | str, field: str = "photo", query: str = "") -> str:
    return f"{API}/models/products/items/{pk}/files/{field}{query}"


async def _saved(http: httpx.AsyncClient, pk: int, field: str = "photo", body: bytes = PNG) -> None:
    response = await _patch(http, pk, **{field: await _token(http, field, body)})
    assert response.status_code == 200, response.text


async def _set(db: AsyncEngine, pk: int, **values: object) -> None:
    async with AsyncSession(db) as session:
        await session.execute(update(Product).where(Product.id == pk).values(**values))
        await session.commit()


async def _delete(http: httpx.AsyncClient, route: str, pks: list[str]) -> httpx.Response:
    if route == "delete":
        (pk,) = pks
        return await http.delete(f"{API}/models/products/items/{pk}", headers=_headers(http))
    return await http.post(
        f"{API}/models/products/actions/delete_selected", json={"pks": pks}, headers=_headers(http)
    )


async def _chunks(data: bytes) -> AsyncIterator[bytes]:
    yield data


# ---------------------------------------------------------------------- downloads


async def test_a_file_downloads_as_an_attachment(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    await _saved(editor, 1, "manual", PDF)
    viewer = await sign_in("viewer")
    response = await viewer.get(_url(1, "manual"))
    assert response.status_code == 200, response.text
    assert response.content == PDF
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == "attachment; filename*=UTF-8''manual.pdf"
    assert response.headers["content-security-policy"] == DOWNLOAD_CSP
    assert response.headers["cache-control"] == DOWNLOAD_CACHE
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_an_image_is_inline_only_when_asked(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    attached = await http.get(_url(1))
    assert attached.headers["content-disposition"].startswith("attachment;")
    shown = await http.get(_url(1, query="?inline=1"))
    assert shown.status_code == 200
    assert shown.content == PNG
    assert shown.headers["content-type"] == "image/png"
    assert shown.headers["content-disposition"] == "inline; filename*=UTF-8''photo.png"
    assert shown.headers["content-security-policy"] == DOWNLOAD_CSP


async def test_a_short_image_is_sniffed_whole(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    response = await _patch(http, 1, photo=await _token(http, "photo", GIF + b"\x00" * 40))
    assert response.status_code == 200
    shown = await http.get(_url(1, query="?inline=1"))
    assert shown.headers["content-type"] == "image/gif"
    assert shown.content == GIF + b"\x00" * 40


@pytest.mark.parametrize(
    ("body", "media_type", "disposition"),
    [(GIF, "image/gif", "inline"), (b"", "image/png", "attachment")],
    ids=["tiny-gif", "empty"],
)
async def test_files_shorter_than_the_sniffed_head(  # noqa: PLR0917 - fixtures and cases
    sign_in: SignIn,
    db: AsyncEngine,
    storage: LocalStorage,
    body: bytes,
    media_type: str,
    disposition: str,
) -> None:
    key = new_key("photo.png")
    await storage.save(key, _chunks(body))
    await _set(db, 1, photo=key)
    http = await sign_in("editor")
    response = await http.get(_url(1, query="?inline=1"))
    assert response.status_code == 200
    assert response.content == body
    assert response.headers["content-type"] == media_type
    assert response.headers["content-disposition"].startswith(f"{disposition};")


async def test_only_raster_bytes_are_inline(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    key = new_key("photo.png")  # a file stored by other code: SVG under a .png name
    await storage.save(key, _chunks(SVG))
    await _set(db, 1, photo=key)
    http = await sign_in("editor")
    response = await http.get(_url(1, query="?inline=1"))
    assert response.status_code == 200
    assert response.content == SVG
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["content-security-policy"] == DOWNLOAD_CSP


async def test_inline_is_ignored_for_files(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    await _saved(http, 1, "manual", PDF)
    response = await http.get(_url(1, "manual", "?inline=1"))
    assert response.headers["content-disposition"].startswith("attachment;")
    assert response.headers["content-type"] == "application/pdf"


@pytest.mark.parametrize("query", ["?inline=", "?inline=0", "?inline=true", "?inline=1%20"])
async def test_inline_is_parsed_strictly(sign_in: SignIn, query: str) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    response = await http.get(_url(1, query=query))
    assert response.status_code == 422
    assert response.json()["error"]["details"][0]["type"] == "inline"
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_download_needs_view(sign_in: SignIn) -> None:
    editor = await sign_in("editor")
    await _saved(editor, 1)
    creator = await sign_in("creator")
    response = await creator.get(_url(1))
    assert response.status_code == 403
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_download_needs_a_session(sign_in: SignIn, app: Any) -> None:
    editor = await sign_in("editor")
    await _saved(editor, 1)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app), base_url="https://testserver"
    ) as anonymous:
        response = await anonymous.get(_url(1))
    assert response.status_code == 401


async def test_hidden_rows_are_404(sign_in: SignIn) -> None:
    root = await sign_in("root")
    await _saved(root, 3)  # owner "secret": outside the editor's visible rows
    assert (await root.get(_url(3))).status_code == 200
    editor = await sign_in("editor")
    response = await editor.get(_url(3))
    assert response.status_code == 404
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


async def test_the_view_hook_is_respected(sign_in: SignIn, monkeypatch: pytest.MonkeyPatch) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)

    async def refuse(cls: type, request: Request, obj: object = None) -> bool:
        del cls, request
        return obj is None

    monkeypatch.setattr(ProductAdmin, "has_view_permission", classmethod(refuse))
    assert (await http.get(_url(1))).status_code == 404


@pytest.mark.parametrize(
    ("pk", "field"),
    [(99, "photo"), ("x", "photo"), (2, "photo"), (1, "name"), (1, "nope")],
    ids=["missing", "bad-key", "empty", "not-an-upload", "unknown"],
)
async def test_nothing_to_send_is_404(sign_in: SignIn, pk: int | str, field: str) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    assert (await http.get(_url(pk, field))).status_code == 404


@pytest.mark.parametrize("value", ["../../etc/passwd", "a" * 32 + "/", "photo.png"])
async def test_hand_written_values_are_404(sign_in: SignIn, db: AsyncEngine, value: str) -> None:
    await _set(db, 1, photo=value)
    http = await sign_in("editor")
    assert (await http.get(_url(1))).status_code == 404


async def test_a_file_gone_from_storage_is_404(sign_in: SignIn, storage: LocalStorage) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    for path in storage._root.rglob("*"):
        if path.is_file():
            path.unlink()
    assert (await http.get(_url(1))).status_code == 404


async def test_an_unavailable_storage_is_503(
    sign_in: SignIn, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)

    async def down(key: str) -> AsyncIterator[bytes]:
        raise StorageUnavailable(key)

    monkeypatch.setattr(storage, "open", down)
    response = await http.get(_url(1))
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "service_unavailable"


async def test_no_other_route_gets_the_download_policy(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    for path in ("/models/products/items/1", "/models/products/items", "/meta"):
        response = await http.get(f"{API}{path}")
        assert response.status_code == 200
        assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("options", [{"locales": ("en", "uz", "ru")}])
async def test_downloads_do_not_vary_by_locale(sign_in: SignIn) -> None:
    http = await sign_in("editor")
    await _saved(http, 1, "manual", PDF)
    response = await http.get(_url(1, "manual"), headers={"accept-language": "ru"})
    assert response.status_code == 200
    assert "accept-language" not in response.headers.get("vary", "").lower()
    assert "content-language" not in response.headers
    meta = await http.get(f"{API}/meta", headers={"accept-language": "ru"})
    assert "accept-language" in meta.headers["vary"].lower()
    assert meta.headers["content-language"] == "ru"


def test_marking_outside_the_middleware_does_nothing() -> None:
    scope: dict[str, Any] = {"type": "http"}
    mark_download(scope)
    assert scope == {"type": "http"}


async def test_no_connection_is_held_while_bytes_move(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    checked_out = [0]
    seen: list[int] = []

    def _checkout(*_: Any) -> None:
        checked_out[0] += 1

    def _checkin(*_: Any) -> None:
        checked_out[0] -= 1

    class _Plain:  # no aclose(): the route must not need one
        def __init__(self) -> None:
            self._parts = [PNG[:20], PNG[20:]]

        def __aiter__(self) -> _Plain:
            return self

        async def __anext__(self) -> bytes:
            if not self._parts:
                raise StopAsyncIteration
            seen.append(checked_out[0])
            return self._parts.pop(0)

    async def plain(key: str) -> _Plain:
        del key
        return _Plain()

    monkeypatch.setattr(storage, "open", plain)
    pool = db.sync_engine.pool
    event.listen(pool, "checkout", _checkout)
    event.listen(pool, "checkin", _checkin)
    try:
        response = await http.get(_url(1))
    finally:
        event.remove(pool, "checkout", _checkout)
        event.remove(pool, "checkin", _checkin)
    assert response.content == PNG
    assert seen == [0, 0]


# ---------------------------------------------------------------------- lifecycle


async def test_a_replaced_file_is_deleted(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    first = await _stored(db, 1)
    await _saved(http, 1)
    second = await _stored(db, 1)
    assert first != second
    assert _files(storage) == [second]


async def test_a_cleared_file_is_deleted(sign_in: SignIn, storage: LocalStorage) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    assert (await _patch(http, 1, photo=None)).status_code == 200
    assert _files(storage) == []


async def test_other_changes_keep_the_file(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    assert (await _patch(http, 1, name="Renamed")).status_code == 200
    assert _files(storage) == [await _stored(db, 1)]


async def test_a_deleted_record_deletes_its_files(sign_in: SignIn, storage: LocalStorage) -> None:
    http = await sign_in("root")
    await _saved(http, 1)
    await _saved(http, 1, "manual", PDF)
    response = await http.delete(f"{API}/models/products/items/1", headers=_headers(http))
    assert response.status_code == 204
    assert _files(storage) == []


async def test_delete_selected_deletes_the_files(sign_in: SignIn, storage: LocalStorage) -> None:
    http = await sign_in("root")
    await _saved(http, 1)
    await _saved(http, 2)
    response = await http.post(
        f"{API}/models/products/actions/delete_selected",
        json={"pks": ["1", "2"]},
        headers=_headers(http),
    )
    assert response.status_code == 200, response.text
    assert _files(storage) == []


async def test_a_file_another_row_holds_is_kept(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    shared = await _stored(db, 1)
    await _set(db, 3, photo=shared)  # a row the editor cannot see holds it too
    assert (await _patch(http, 1, photo=None)).status_code == 200
    assert _files(storage) == [shared]


@pytest.mark.parametrize("route", ["delete", "delete_selected"])
async def test_deleting_keeps_a_file_a_hidden_row_holds(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage, route: str
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    shared = await _stored(db, 1)
    await _set(db, 3, photo=shared)  # a row the editor cannot see holds it too
    deleter = await sign_in("deleter")  # scoped: row 3 is hidden from them too
    response = await _delete(deleter, route, ["1"])
    assert response.status_code in {200, 204}, response.text
    assert _files(storage) == [shared]


async def test_two_deleted_rows_sharing_a_file_delete_it_once(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("root")
    await _saved(http, 1)
    await _set(db, 2, photo=await _stored(db, 1))
    response = await _delete(http, "delete_selected", ["1", "2"])
    assert response.status_code == 200, response.text
    assert _files(storage) == []


async def test_hand_written_values_are_never_deleted(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    key = new_key("kept.txt")
    await storage.save(key, _chunks(b"kept"))
    await _set(db, 1, photo=f"../{key}")
    http = await sign_in("editor")
    assert (await _patch(http, 1, photo=None)).status_code == 200
    assert _files(storage) == [key]


async def test_a_failed_write_keeps_the_old_file(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    old = await _stored(db, 1)

    async def refuse(*_: Any, **__: Any) -> None:
        raise ApiError(409, "conflict")

    monkeypatch.setattr(write, "_check_scope", refuse)
    assert (await _patch(http, 1, photo=None)).status_code == 409
    assert await _stored(db, 1) == old
    assert old in _files(storage)


async def test_a_failed_delete_is_logged_not_raised(
    sign_in: SignIn,
    db: AsyncEngine,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)

    async def broken(key: str) -> None:
        raise PermissionError(key)

    monkeypatch.setattr(storage, "delete", broken)
    with caplog.at_level(logging.WARNING, "faststudio.api"):
        assert (await _patch(http, 1, photo=None)).status_code == 200
    assert await _stored(db, 1) is None
    assert "Could not delete a released file: PermissionError" in caplog.text


async def test_a_failed_reference_check_keeps_the_files_and_answers(
    sign_in: SignIn,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    await _saved(http, 1, "manual", PDF)
    kept = _files(storage)

    def broken(*_: Any) -> Any:
        # Fails in the database: on PostgreSQL the transaction is then aborted.
        return select(text("1")).select_from(text("no_such_table"))

    monkeypatch.setattr(_lifecycle, "key_stored_statement", broken)
    with caplog.at_level(logging.WARNING, "faststudio.api"):
        response = await _patch(http, 1, photo=None, manual=None)
    assert response.status_code == 200, response.text  # committed: never a 500
    assert response.json()["data"]["photo"] is None
    assert _files(storage) == kept
    assert "Could not check a released file's references" in caplog.text


async def test_a_custom_action_leaves_files(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    kept = _files(storage)
    response = await http.post(
        f"{API}/models/products/actions/forget", json={"pks": ["1"]}, headers=_headers(http)
    )
    assert response.status_code == 200, response.text
    assert await _stored(db, 1) is None
    assert _files(storage) == kept  # pruneuploads collects it


async def test_a_response_cannot_weaken_the_download_policy(
    sign_in: SignIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)

    class _Weak(StreamingResponse):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.headers["Content-Security-Policy"] = "default-src *"
            self.headers["Cache-Control"] = "public, max-age=600"

    monkeypatch.setattr(uploads, "StreamingResponse", _Weak)
    response = await http.get(_url(1))
    assert response.status_code == 200
    assert response.headers["content-security-policy"] == DOWNLOAD_CSP
    assert response.headers["cache-control"] == DOWNLOAD_CACHE


@pytest.mark.parametrize(("error", "status"), [(StorageUnavailable(), 503), (OSError("disk"), 500)])
async def test_a_failed_first_read_closes_the_file(
    sign_in: SignIn,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
    status: int,
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    closed: list[bool] = []

    class _Failing:
        def __aiter__(self) -> _Failing:
            return self

        async def __anext__(self) -> bytes:
            raise error

        async def aclose(self) -> None:
            closed.append(True)

    async def failing(key: str) -> _Failing:
        del key
        return _Failing()

    monkeypatch.setattr(storage, "open", failing)
    if status == 500:
        with pytest.raises(OSError, match="disk"):  # the test client re-raises server errors
            await http.get(_url(1, query="?inline=1"))
    else:
        assert (await http.get(_url(1, query="?inline=1"))).status_code == status
    assert closed == [True]


async def test_a_failed_rollback_keeps_the_files(
    sign_in: SignIn,
    storage: LocalStorage,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    http = await sign_in("editor")
    await _saved(http, 1)
    kept = _files(storage)

    async def broken(self: AsyncSession) -> None:
        del self
        raise SQLAlchemyError

    monkeypatch.setattr(AsyncSession, "rollback", broken)
    with caplog.at_level(logging.WARNING, "faststudio.api"):
        response = await _patch(http, 1, photo=None)
    assert response.status_code == 200, response.text
    assert _files(storage) == kept
    assert "Could not end a reference check: SQLAlchemyError" in caplog.text


async def test_release_without_storage_does_nothing() -> None:
    # Unreachable through the routes (uploads need a storage): nothing is touched,
    # so no session or model is needed either.
    await _lifecycle.release(None, None, None, [("photo", "x")])  # type: ignore[arg-type]


# ------------------------------------------------------------ composite keys


def _shelf_url(code: str, slot: int, suffix: str = "") -> str:
    """The record URL of a shelf: the wire key escapes "/" and is one path segment."""
    wire = f"{quote(code, safe='')},{slot}"
    return f"{API}/models/shelves/items/{quote(wire, safe='')}{suffix}"


async def test_composite_keys_save_download_and_delete_files(
    sign_in: SignIn, db: AsyncEngine, storage: LocalStorage
) -> None:
    http = await sign_in("editor")
    uploaded = await _upload(http, "photo", PNG, model="shelves")
    assert uploaded.status_code == 201, uploaded.text
    saved = await http.patch(
        _shelf_url("a/b", 1), json={"photo": uploaded.json()["token"]}, headers=_headers(http)
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["data"]["photo"] == {"name": "photo.png"}
    response = await http.get(_shelf_url("a/b", 1, "/files/photo"))
    assert response.status_code == 200
    assert response.content == PNG

    async with AsyncSession(db) as session:  # the hidden row gets a file too
        key = await session.scalar(select(Shelf.photo).where(Shelf.slot == 1))
        await session.execute(update(Shelf).where(Shelf.slot == 2).values(photo=key))
        await session.commit()
    assert (await http.get(_shelf_url("a/b", 2, "/files/photo"))).status_code == 404

    deleted = await http.post(
        f"{API}/models/shelves/actions/delete_selected",
        json={"pks": [f"{quote('a/b', safe='')},1"]},
        headers=_headers(http),
    )
    assert deleted.status_code == 200, deleted.text
    assert _files(storage) == [key]  # the hidden row still holds it
    root = await sign_in("root")
    gone = await root.delete(_shelf_url("a/b", 2), headers=_headers(root))
    assert gone.status_code == 204, gone.text
    assert _files(storage) == []
