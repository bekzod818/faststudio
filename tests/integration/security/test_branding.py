"""The public branding route (ADR-0026 §3, threat model T13b).

Covers its headers, the 404s around it, the shell's links and logo URLs, and
that no response under `/branding/` sets a cookie, in both session modes.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from faststudio import Admin
from faststudio.sessions import InMemorySessionStore
from faststudio.theme import Theme
from tests import _theme_files as files
from tests.integration.conftest import AdminFactory
from tests.integration.security._accounts import AuthAdminFactory

DOWNLOAD_CSP = (
    "sandbox; default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
IMMUTABLE = "public, max-age=31536000, immutable"
CSRF_COOKIE = "faststudio_csrftoken"
SESSION_COOKIE = "faststudio_session"


@pytest.fixture
def theme(tmp_path: Path) -> Theme:
    return Theme(
        primary="#3366ff",
        primary_dark="#60a5fa",
        logo=files.write(tmp_path, "logo.png", files.PNG),
        logo_dark=files.write(tmp_path, "logo-dark.svg", files.SVG),
        favicon=files.write(tmp_path, "favicon.ico", files.ICO),
        font_family="Inter",
        font_file=files.write(tmp_path, "inter.woff2", files.VARIABLE_FONT),
    )


def _names(admin: Admin) -> dict[str, str]:
    branding = admin._sub_app.state.faststudio.branding
    assert branding is not None
    return {name.split(".", 1)[0]: name for name in branding.files}


def _config(page: httpx.Response) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', page.text)
    assert found is not None
    config: dict[str, Any] = json.loads(found.group(1))
    return config


# --------------------------------------------------------------------------- the files


@pytest.mark.parametrize(
    ("kind", "media_type"),
    [
        ("theme", "text/css; charset=utf-8"),
        ("logo", "image/png"),
        ("logo-dark", "image/svg+xml"),
        ("favicon", "image/x-icon"),
        ("font", "font/woff2"),
    ],
)
async def test_branding_files_are_served_with_the_download_policy(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme, kind: str, media_type: str
) -> None:
    admin = make_admin(theme=theme, locales=("en", "ru"))
    response = await client.get(
        f"/admin/branding/{_names(admin)[kind]}", headers={"accept-language": "ru"}
    )
    assert response.status_code == 200
    assert response.headers["content-type"] == media_type
    assert response.headers["content-security-policy"] == DOWNLOAD_CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == IMMUTABLE
    assert response.headers["cross-origin-resource-policy"] == "same-origin"
    assert response.headers.get_list("set-cookie") == []
    # Never localized: no Vary or Content-Language, even with several locales.
    assert "accept-language" not in response.headers.get("vary", "").lower()
    assert "content-language" not in response.headers


async def test_the_bytes_are_the_configured_ones(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    logo = await client.get(f"/admin/branding/{_names(admin)['logo']}")
    assert logo.content == files.PNG
    css = (await client.get(f"/admin/branding/{_names(admin)['theme']}")).text
    assert "--fs-primary: #3366ff;" in css
    assert f'url("{_names(admin)["font"]}")' in css


async def test_head_is_answered_too(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    response = await client.head(f"/admin/branding/{_names(admin)['logo']}")
    assert response.status_code == 200
    assert response.content == b""
    assert response.headers["cache-control"] == IMMUTABLE
    assert response.headers["content-security-policy"] == DOWNLOAD_CSP


@pytest.mark.parametrize("etag", ["{etag}", "W/{etag}", '"other", {etag}', "*"])
async def test_a_revalidation_stays_immutable(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme, etag: str
) -> None:
    admin = make_admin(theme=theme)
    url = f"/admin/branding/{_names(admin)['logo']}"
    first = await client.get(url)
    assert first.headers["etag"].startswith('"')
    again = await client.get(
        url, headers={"if-none-match": etag.format(etag=first.headers["etag"])}
    )
    assert again.status_code == 304
    assert again.content == b""
    assert again.headers["cache-control"] == IMMUTABLE
    assert again.headers["content-security-policy"] == DOWNLOAD_CSP
    assert again.headers["etag"] == first.headers["etag"]
    assert again.headers.get_list("set-cookie") == []


async def test_another_etag_gets_the_file(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    response = await client.get(
        f"/admin/branding/{_names(admin)['logo']}", headers={"if-none-match": '"nope"'}
    )
    assert response.status_code == 200
    assert response.content == files.PNG


@pytest.mark.parametrize(
    "path",
    [
        "/admin/branding/",
        "/admin/branding/x",
        "/admin/branding/logo.png",
        "/admin/branding/theme.css",
        "/admin/branding/LOGO.{hash}.png",
        "/admin/branding/{logo}/x",
        "/admin/branding/..%2F..%2Fsecret.txt",
        "/admin/branding/%2e%2e/index.html",
    ],
)
async def test_anything_else_is_a_404_that_is_never_cached(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme, path: str
) -> None:
    admin = make_admin(theme=theme)
    logo = _names(admin)["logo"]
    response = await client.get(path.format(logo=logo, hash=logo.split(".")[1]))
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["content-security-policy"].startswith("default-src 'self'")
    assert response.headers.get_list("set-cookie") == []


async def test_other_methods_are_refused(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    headers = {"origin": "http://testserver"}
    response = await client.post(f"/admin/branding/{_names(admin)['logo']}", headers=headers)
    assert response.status_code in {403, 405}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize(
    "path", ["/admin/branding/x", "/admin/branding/", "/admin/branding/a/b", "/admin/branding"]
)
async def test_without_a_theme_branding_paths_are_404(
    make_admin: AdminFactory, client: httpx.AsyncClient, path: str
) -> None:
    """The one visible change for apps that opt into nothing (ADR-0026 §3)."""
    admin = make_admin()
    assert admin._sub_app.state.faststudio.branding is None
    response = await client.get(path)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.headers["cache-control"] == "no-store"
    assert "<html" not in response.text


def test_the_route_exists_only_with_a_theme(make_admin: AdminFactory) -> None:
    without = make_admin()
    assert not [r for r in without._sub_app.routes if "branding" in getattr(r, "path", "")]


def test_the_route_is_registered_with_a_theme(make_admin: AdminFactory, theme: Theme) -> None:
    admin = make_admin(theme=theme)
    paths = [getattr(r, "path", "") for r in admin._sub_app.routes]
    assert paths.count("/branding/{name}") == 1


async def test_behind_a_proxy_prefix(
    make_admin: AdminFactory, proxy_client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    response = await proxy_client.get(f"/proxy/admin/branding/{_names(admin)['logo']}")
    assert response.status_code == 200
    assert response.headers["cache-control"] == IMMUTABLE
    assert response.headers.get_list("set-cookie") == []
    page = await proxy_client.get("/proxy/admin/")
    assert _config(page)["logo_url"] == f"/proxy/admin/branding/{_names(admin)['logo']}"


# --------------------------------------------------------------------------- the shell


async def test_the_shell_links_the_theme_after_the_bundle(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    names = _names(admin)
    page = (await client.get("/admin/")).text
    theme_link = f'<link rel="stylesheet" href="./branding/{names["theme"]}">'
    favicon_link = f'<link rel="icon" href="./branding/{names["favicon"]}">'
    assert page.count(theme_link) == 1
    assert page.count(favicon_link) == 1
    head_end = page.index("</head>")
    assert page.index(favicon_link) < head_end
    for bundle in re.finditer(r'<link [^>]*href="\./assets/[^"]+\.css"[^>]*>', page):
        assert bundle.start() < page.index(theme_link)
    assert page.index(theme_link) < page.index(favicon_link) < head_end


async def test_the_shell_names_the_logos(
    make_admin: AdminFactory, client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_admin(theme=theme)
    config = _config(await client.get("/admin/models/x"))
    assert config["logo_url"] == f"/admin/branding/{_names(admin)['logo']}"
    assert config["logo_dark_url"] == f"/admin/branding/{_names(admin)['logo-dark']}"


async def test_a_theme_without_files_or_tokens_links_nothing(
    make_admin: AdminFactory, client: httpx.AsyncClient
) -> None:
    make_admin(theme=Theme())
    page = await client.get("/admin/")
    assert "/branding/" not in page.text
    assert _config(page)["logo_url"] is None
    assert _config(page)["logo_dark_url"] is None


async def test_no_theme_links_nothing(make_admin: AdminFactory, client: httpx.AsyncClient) -> None:
    make_admin()
    page = await client.get("/admin/")
    assert "/branding/" not in page.text
    assert page.text.count('rel="stylesheet"') == 1
    assert _config(page)["logo_url"] is None


# --------------------------------------------------------------------------- no cookies


@pytest.mark.parametrize("cookie", [None, "garbage"])
async def test_no_cookie_in_stateless_mode(
    make_auth_admin: AuthAdminFactory,
    https_client: httpx.AsyncClient,
    theme: Theme,
    cookie: str | None,
) -> None:
    """A first visit (or a stale token) would otherwise get a per-user CSRF cookie."""
    admin = make_auth_admin(theme=theme)
    if cookie is not None:
        https_client.cookies.set(CSRF_COOKIE, cookie, domain="testserver.local", path="/admin")
    for name in _names(admin).values():
        response = await https_client.get(f"/admin/branding/{name}")
        assert response.status_code == 200
        assert response.headers.get_list("set-cookie") == []
    missing = await https_client.get("/admin/branding/x")
    assert missing.status_code == 404
    assert missing.headers.get_list("set-cookie") == []
    # The rest of the admin still issues the cookie.
    shell = await https_client.get("/admin/")
    assert any(h.startswith(f"{CSRF_COOKIE}=") for h in shell.headers.get_list("set-cookie"))


async def test_no_cookie_for_a_signed_in_admin(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_auth_admin(theme=theme)
    await https_client.get("/admin/")
    token = https_client.cookies[CSRF_COOKIE]
    login = await https_client.post(
        "/admin/api/v1/auth/login",
        json={"username": "admin", "password": "pw-admin"},
        headers={"x-faststudio-csrf": token},
    )
    assert login.status_code == 200
    response = await https_client.get(f"/admin/branding/{_names(admin)['logo']}")
    assert response.status_code == 200
    assert response.headers.get_list("set-cookie") == []


@pytest.mark.parametrize("cookie", [None, "garbage"])
async def test_no_cookie_with_a_session_store(
    make_auth_admin: AuthAdminFactory,
    https_client: httpx.AsyncClient,
    theme: Theme,
    cookie: str | None,
) -> None:
    admin = make_auth_admin(theme=theme, session_store=InMemorySessionStore())
    if cookie is not None:
        https_client.cookies.set(CSRF_COOKIE, cookie, domain="testserver.local", path="/admin")
        https_client.cookies.set(SESSION_COOKIE, cookie, domain="testserver.local", path="/admin")
    for name in _names(admin).values():
        response = await https_client.get(f"/admin/branding/{name}")
        assert response.status_code == 200
        assert response.headers.get_list("set-cookie") == []
    me = await https_client.get("/admin/api/v1/auth/me")  # resolves the session: issues
    assert any(h.startswith(f"{CSRF_COOKIE}=") for h in me.headers.get_list("set-cookie"))


async def test_no_cookie_with_a_session_store_when_signed_in(
    make_auth_admin: AuthAdminFactory, https_client: httpx.AsyncClient, theme: Theme
) -> None:
    admin = make_auth_admin(theme=theme, session_store=InMemorySessionStore())
    await https_client.get("/admin/api/v1/auth/me")
    token = https_client.cookies[CSRF_COOKIE]
    login = await https_client.post(
        "/admin/api/v1/auth/login",
        json={"username": "admin", "password": "pw-admin"},
        headers={"x-faststudio-csrf": token},
    )
    assert login.status_code == 200
    response = await https_client.get(f"/admin/branding/{_names(admin)['theme']}")
    assert response.status_code == 200
    assert response.headers.get_list("set-cookie") == []


# --------------------------------------------------------------------------- configuration


def test_theme_must_be_a_theme(make_admin: AdminFactory) -> None:
    from faststudio import ConfigurationError  # noqa: PLC0415

    with pytest.raises(ConfigurationError, match=r"theme must be a faststudio\.theme\.Theme"):
        make_admin(theme={"primary": "#3366ff"})


def test_the_theme_is_kept_on_the_admin_app(app: FastAPI, make_admin: AdminFactory) -> None:
    admin = make_admin(theme=Theme(primary="#3366ff"))
    assert admin._sub_app.state.faststudio.branding.stylesheet is not None
    assert app.routes  # mounted as usual
