"""The one predicate for public, content-hashed responses (ADR-0026 §3)."""

from __future__ import annotations

import pytest

from faststudio.api._paths import _is_public_static


@pytest.mark.parametrize(
    "relative", ["/assets/app.js", "/assets/x/y.css", "/branding/logo.0123.png", "/branding/x"]
)
def test_public_static_paths(relative: str) -> None:
    assert _is_public_static(relative)


@pytest.mark.parametrize(
    "relative",
    [
        "/assets",
        "/branding",
        "/",
        "",
        "/api/v1/meta",
        "/models/assets/app.js",
        "/x/branding/logo.png",
        "assets/app.js",
        "/Branding/x",
        "/brandingx/y",
    ],
)
def test_everything_else_is_not(relative: str) -> None:
    assert not _is_public_static(relative)
