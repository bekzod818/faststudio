"""`GET {base_url}/branding/{name}`: the theme's files (ADR-0026 §3; private).

Public, like login and the admin page with its bundled files. It serves exactly the names of the map
built at startup from the host's `Theme`; anything else is a `404`. Headers
come from `SecurityHeadersMiddleware` through the branding mark, set only on
a hit.
"""

from __future__ import annotations

from fastapi import FastAPI
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import Response

from faststudio._branding import Branding
from faststudio.security.headers import mark_branding

_NOT_FOUND = 404
_NOT_MODIFIED = 304


def add_branding_route(app: FastAPI, branding: Branding) -> None:
    """Register the branding route on the admin sub-application."""

    async def branding_file(request: Request) -> Response:
        name: str = request.path_params["name"]
        file = branding.files.get(name)
        if file is None:
            raise HTTPException(_NOT_FOUND)
        mark_branding(request.scope)
        headers = {"ETag": file.etag}
        if _matches(request.headers.get("if-none-match"), file.etag):
            return Response(status_code=_NOT_MODIFIED, headers=headers)
        return Response(file.body, media_type=file.media_type, headers=headers)

    app.add_route("/branding/{name}", branding_file, methods=["GET"], include_in_schema=False)


def _matches(if_none_match: str | None, etag: str) -> bool:
    """Weak comparison of `If-None-Match` with the file's ETag (RFC 9110 13.1.2)."""
    if if_none_match is None:
        return False
    tags = {tag.strip().removeprefix("W/") for tag in if_none_match.split(",")}
    return etag in tags or "*" in tags
