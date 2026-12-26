"""Serve the bundled SPA with runtime configuration (ADR-0005)."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from faststudio._i18n import scope_locale
from faststudio.config import API_PREFIX, Settings
from faststudio.exceptions import FastStudioError
from faststudio.schemas.contract import SCHEMA_VERSION, SpaConfig

if TYPE_CHECKING:
    from faststudio._branding import Branding

HEAD_MARKER = "<!-- faststudio:head -->"
_HEAD_END = "</head>"
#: Scope key holding the admin mount root as the browser sees it (proxy prefix + base_url).
ADMIN_ROOT_KEY = "faststudio.admin_root"


def admin_cookie_path(scope: Scope) -> str:
    """Path for admin cookies: the browser-visible admin root (proxy prefix included)."""
    path: str = scope.get(ADMIN_ROOT_KEY, scope.get("root_path", ""))
    return path or "/"


_TITLE = re.compile(r"<title>.*?</title>", re.DOTALL)
# The document's own `<html lang="...">` start tag, as Vite writes it: only at the
# start of the template (after an optional doctype), never a later look-alike.
_HTML_LANG = re.compile(r'\A(\s*(?:(?i:<!doctype html>)\s*)?)<html lang="[A-Za-z0-9-]*">')
_JSON_ESCAPES = {"<": "\\u003c", ">": "\\u003e", "&": "\\u0026"}
# First path segments that never fall back to the SPA; `branding` even without
# a theme, when its route is missing (ADR-0026 §3).
_RESERVED = frozenset({"api", "assets", "branding"})
#: The shell cache holds at most 16 x len(locales) shells in total (ADR-0025 §3).
_MAX_CACHED_ROOTS = 16
_PLACEHOLDER = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>FastStudio</title></head>
<body><h1>FastStudio UI is not built</h1>
<p>Run <code>pnpm -C frontend install &amp;&amp; pnpm -C frontend build</code>,
or install FastStudio from a wheel.</p></body></html>
"""


class AdminRootRecorder:
    """Record the admin mount root in the scope.

    Nested mounts (e.g. `/assets`) replace `root_path`; handlers that need the
    admin root (SPA fallback) read `ADMIN_ROOT_KEY` instead.
    """

    def __init__(self, app: ASGIApp) -> None:
        """Wrap the admin application."""
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Store `root_path` (already proxy prefix + base_url at the mount)."""
        if scope["type"] == "http":
            scope[ADMIN_ROOT_KEY] = scope.get("root_path", "")
        await self.app(scope, receive, send)


def config_json(config: SpaConfig) -> str:
    """Serialize the config for embedding inside a `<script>` element.

    `<`, `>` and `&` are escaped so no value can close the element; non-ASCII
    (including U+2028/U+2029) is escaped by `ensure_ascii`. Without a sign-in
    notice the `login_notice` key is left out (its default), so the shell of an
    admin without one is the 1.0 shell byte for byte (tests/compat).
    """
    omitted = set() if config.login_notice else {"login_notice"}
    data = config.model_dump(mode="json", exclude=omitted)
    text = json.dumps(data, ensure_ascii=True, sort_keys=True)
    for char, escape in _JSON_ESCAPES.items():
        text = text.replace(char, escape)
    return text


def validate_template(template: str) -> str:
    """Return `template` if it has the head marker, `<html lang>` and one `</head>`, else raise."""
    if HEAD_MARKER not in template:
        msg = f"FastStudio SPA index.html is missing the {HEAD_MARKER!r} marker."
        raise FastStudioError(msg)
    if not _HTML_LANG.search(template):
        msg = 'FastStudio SPA index.html must start with <html lang="..."> (after the doctype).'
        raise FastStudioError(msg)
    if template.count(_HEAD_END) != 1:
        msg = f"FastStudio SPA index.html must contain exactly one {_HEAD_END}."
        raise FastStudioError(msg)
    return template


def render_index(
    template: str,
    *,
    admin_root: str,
    title: str,
    max_list_offset: int,
    locale: str = "en",
    locales: Sequence[str] = ("en",),
    titles: Mapping[str, str] | None = None,
    branding: Branding | None = None,
    login_notice: Mapping[str, str] | None = None,
) -> str:
    """Insert `<base href>`, the JSON config block, the page title and `<html lang>`.

    `admin_root` is the mount path as the browser sees it, including any proxy
    prefix (`root_path`), e.g. `/proxy/admin`. `locale` is the negotiated,
    always configured, locale (ADR-0025 §3). `title` is the page title in that
    locale; `titles` holds one per configured locale when the host gave a mapping.
    `login_notice` holds the sign-in notice per configured locale (ADR-0031 §1).

    With `branding` (ADR-0026 §4), the theme stylesheet and favicon links go
    immediately before `</head>`, after the bundle's stylesheet, so the theme's
    tokens win; the logos are named in the config as absolute app paths.
    """
    files = f"{admin_root}/branding/"
    config = SpaConfig(
        schema_version=SCHEMA_VERSION,
        base_url=admin_root,
        api_url=f"{admin_root}{API_PREFIX}",
        title=title,
        max_list_offset=max_list_offset,
        locale=locale,
        locales=list(locales),
        titles=dict(titles or {}),
        login_notice=dict(login_notice or {}),
        logo_url=None if branding is None or branding.logo is None else files + branding.logo,
        logo_dark_url=(
            None if branding is None or branding.logo_dark is None else files + branding.logo_dark
        ),
    )
    head = (
        f'<base href="{html.escape(admin_root + "/", quote=True)}">\n'
        f'    <script type="application/json" id="fs-config">{config_json(config)}</script>'
    )
    rendered = validate_template(template).replace(HEAD_MARKER, head, 1)
    escaped_title = f"<title>{html.escape(title, quote=True)}</title>"
    rendered = _TITLE.sub(lambda _: escaped_title, rendered, count=1)
    lang = f'<html lang="{html.escape(locale, quote=True)}">'
    rendered = _HTML_LANG.sub(lambda match: match[1] + lang, rendered, count=1)
    links = _branding_links(branding)
    return rendered.replace(_HEAD_END, links + _HEAD_END, 1) if links else rendered


def _branding_links(branding: Branding | None) -> str:
    """Return the theme stylesheet and favicon links (relative to `<base href>`)."""
    if branding is None:
        return ""
    links = [
        f'<link rel="{rel}" href="./branding/{html.escape(name, quote=True)}">'
        for rel, name in (("stylesheet", branding.stylesheet), ("icon", branding.favicon))
        if name is not None
    ]
    return "".join(links)


class SpaSite:
    """The SPA's static directory, its index template and top-level files."""

    def __init__(
        self, static_dir: Path, settings: Settings, *, branding: Branding | None = None
    ) -> None:
        """Load the index template and an allowlist of top-level files once.

        Top-level files are served only by exact name from this allowlist, so
        requests never touch the filesystem (no case-folding aliases such as
        `INDEX.HTML`, no NUL/long-name errors, no symlinks or dotfiles).
        """
        self.settings = settings
        self.branding = branding
        index = static_dir / "index.html"
        self.template = (
            validate_template(index.read_text(encoding="utf-8")) if index.is_file() else None
        )
        self.root_files = _top_level_files(static_dir)
        self._rendered: dict[tuple[str, str], str] = {}

    @staticmethod
    def admin_root(request: Request) -> str:
        """Mount path as seen by the browser (proxy prefix + base_url)."""
        root: str = request.scope.get(ADMIN_ROOT_KEY, request.scope.get("root_path", ""))
        return root

    def route_path(self, request: Request) -> str:
        """Path relative to the admin mount, without the leading slash."""
        path: str = request.scope["path"]
        root = self.admin_root(request)
        if root and path.startswith(root):
            path = path[len(root) :]
        return path.lstrip("/")

    def is_reserved(self, request: Request) -> bool:
        """Return True for API, asset and branding paths, which never render the SPA."""
        return self.route_path(request).split("/", 1)[0] in _RESERVED

    def fallback(self, request: Request) -> Response | None:
        """Response for an unmatched GET/HEAD: a top-level file or the SPA shell."""
        if request.method not in {"GET", "HEAD"} or self.is_reserved(request):
            return None
        root_file = self.root_files.get(self.route_path(request))
        if root_file is not None:
            return FileResponse(root_file)
        if self.template is None:
            return HTMLResponse(_PLACEHOLDER, status_code=503)
        return HTMLResponse(self.index_for(self.admin_root(request), scope_locale(request.scope)))

    def index_for(self, admin_root: str, locale: str) -> str:
        """Render (and cache) the shell for one mount root and locale.

        Only configured locales are rendered or cached (anything else gets the
        default locale), and the cache holds at most 16 x len(locales) shells in
        total; once full, new roots are rendered without being cached.
        """
        if self.template is None:
            msg = "FastStudio SPA is not built; there is no index.html to render."
            raise FastStudioError(msg)
        settings = self.settings
        if locale not in settings.locales:
            locale = settings.default_locale
        key = (admin_root, locale)
        cached = self._rendered.get(key)
        if cached is None:
            cached = render_index(
                self.template,
                admin_root=admin_root,
                title=settings.title_for(locale),
                max_list_offset=settings.max_list_offset,
                locale=locale,
                locales=settings.locales,
                titles=settings.titles,
                branding=self.branding,
                login_notice=settings.login_notices,
            )
            if len(self._rendered) < _MAX_CACHED_ROOTS * len(settings.locales):
                self._rendered[key] = cached
        return cached


def _top_level_files(static_dir: Path) -> dict[str, Path]:
    if not static_dir.is_dir():
        return {}
    files: dict[str, Path] = {}
    for entry in static_dir.iterdir():
        name = entry.name
        if name.startswith(".") or name.casefold() == "index.html" or entry.is_symlink():
            continue
        if entry.is_file():
            files[name] = entry
    return files
