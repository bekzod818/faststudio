"""Locale negotiation and `Vary`/`Content-Language` in the headers layer (ADR-0025 §2)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

import pytest
from starlette.types import Message, Receive, Scope, Send

from faststudio._i18n import LOCALE_KEY
from faststudio.security import headers as headers_module
from faststudio.security.headers import (
    SecurityHeadersMiddleware,
    mark_download,
    mark_locale_independent,
)

THREE = ("en", "uz", "ru")


def _app(
    *, vary: Sequence[str] = (), mark: Callable[[Scope], None] | None = None, status: int = 200
) -> tuple[Callable[[Scope, Receive, Send], Any], list[Scope]]:
    seen: list[Scope] = []

    async def app(scope: Scope, receive: Receive, send: Send) -> None:
        seen.append(scope)
        if mark is not None:
            mark(scope)
        headers = [(b"vary", value.encode()) for value in vary]
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": b""})

    return app, seen


async def _call(
    app: SecurityHeadersMiddleware, path: str = "/admin/", accept: bytes | None = b"ru"
) -> list[tuple[str, str]]:
    headers = [] if accept is None else [(b"accept-language", accept)]
    scope: Scope = {"type": "http", "path": path, "root_path": "/admin", "headers": headers}
    sent: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request"}

    async def send(message: Message) -> None:
        sent.append(message)

    await app(scope, receive, send)
    return [(k.decode().lower(), v.decode()) for k, v in sent[0]["headers"]]


def _values(headers: list[tuple[str, str]], name: str) -> list[str]:
    return [value for key, value in headers if key == name]


async def test_one_locale_adds_nothing_and_never_parses(monkeypatch: pytest.MonkeyPatch) -> None:
    def explode(*args: object) -> str:
        raise AssertionError(args)

    monkeypatch.setattr(headers_module, "negotiate", explode)
    app, seen = _app()
    headers = await _call(SecurityHeadersMiddleware(app), accept=b"ru")
    assert _values(headers, "vary") == []
    assert _values(headers, "content-language") == []
    assert seen[0][LOCALE_KEY] == "en"


async def test_a_single_other_locale_is_used_as_is() -> None:
    app, seen = _app()
    headers = await _call(SecurityHeadersMiddleware(app, locales=("ru",)), accept=b"en")
    assert seen[0][LOCALE_KEY] == "ru"
    assert _values(headers, "content-language") == []


@pytest.mark.parametrize(
    ("accept", "default", "expected"),
    [(b"ru", None, "ru"), (b"uz-Cyrl", None, "uz"), (b"fr", None, "en"), (None, "uz", "uz")],
)
async def test_several_locales_negotiate(
    accept: bytes | None, default: str | None, expected: str
) -> None:
    app, seen = _app()
    middleware = SecurityHeadersMiddleware(app, locales=THREE, default_locale=default)
    headers = await _call(middleware, accept=accept)
    assert seen[0][LOCALE_KEY] == expected
    assert _values(headers, "vary") == ["Accept-Language"]
    assert _values(headers, "content-language") == [expected]


async def test_vary_is_appended_never_replaced() -> None:
    app, _ = _app(vary=["Origin", "Cookie, Accept-Encoding"])
    headers = await _call(SecurityHeadersMiddleware(app, locales=THREE))
    assert _values(headers, "vary") == ["Origin", "Cookie, Accept-Encoding", "Accept-Language"]


@pytest.mark.parametrize("existing", ["accept-language", "Origin, Accept-Language", "*"])
async def test_vary_is_not_repeated(existing: str) -> None:
    app, _ = _app(vary=[existing])
    headers = await _call(SecurityHeadersMiddleware(app, locales=THREE))
    assert _values(headers, "vary") == [existing]
    assert _values(headers, "content-language") == ["ru"]


async def test_errors_carry_the_headers() -> None:
    app, _ = _app(status=500)
    headers = await _call(SecurityHeadersMiddleware(app, locales=THREE))
    assert _values(headers, "content-language") == ["ru"]


@pytest.mark.parametrize(
    ("path", "mark"),
    [
        ("/admin/assets/app.js", None),
        ("/admin/api/v1/models/x/items/1/fields/f/file", mark_download),
        ("/admin/api/v1/models/y/items/1", mark_locale_independent),
    ],
)
async def test_locale_independent_responses_get_neither_header(
    path: str, mark: Callable[[Scope], None] | None
) -> None:
    app, seen = _app(mark=mark)
    headers = await _call(SecurityHeadersMiddleware(app, locales=THREE), path=path)
    assert _values(headers, "vary") == []
    assert _values(headers, "content-language") == []
    assert seen[0][LOCALE_KEY] == "ru"  # still negotiated (error bodies, logs)


async def test_exports_use_the_default_locale_before_any_route() -> None:
    app, seen = _app()  # no route marks it: a 401 or 404 from a dependency
    middleware = SecurityHeadersMiddleware(app, locales=THREE, default_locale="uz")
    headers = await _call(middleware, path="/admin/api/v1/models/x/export")
    assert _values(headers, "vary") == []
    assert _values(headers, "content-language") == []
    assert seen[0][LOCALE_KEY] == "uz"


@pytest.mark.parametrize(
    "path",
    [
        "/admin/api/v1/models/x/export/",
        "/admin/api/v1/models/x/export/more",
        "/admin/api/v1/models/x/y/export",
        "/admin/api/v1/models//export",
        "/admin/api/v1/models/x/exports",
        "/other/api/v1/models/x/export",
        "/admin/api/v2/models/x/export",
    ],
)
async def test_only_the_export_path_is_matched(path: str) -> None:
    app, seen = _app()
    headers = await _call(SecurityHeadersMiddleware(app, locales=THREE), path=path)
    assert _values(headers, "content-language") == ["ru"]
    assert seen[0][LOCALE_KEY] == "ru"


async def test_the_locale_mark_changes_no_other_header() -> None:
    app, _ = _app(mark=mark_locale_independent)
    headers = dict(await _call(SecurityHeadersMiddleware(app, locales=THREE)))
    assert headers["cache-control"] == "no-store"
    assert headers["content-security-policy"] == headers_module.CONTENT_SECURITY_POLICY


def test_marking_outside_the_middleware_does_nothing() -> None:
    scope: dict[str, Any] = {"type": "http"}
    mark_locale_independent(scope)
    assert scope == {"type": "http"}
