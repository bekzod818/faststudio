"""Check that the built docs website loads nothing from another host.

Usage: python scripts/check_docs_site.py site

Used by .github/workflows/docs.yml after ``mkdocs build --strict`` (plan v0.7
§3, M63). The site must not leak visitor data: no analytics, no external
fonts, no third-party scripts, images or stylesheets.

Rules, checked in every ``.html``, ``.css`` and ``.svg`` file under the
directory:

- **Loaded resources** (scripts, stylesheets, icons, images, frames, media,
  SVG references, ``ping`` targets, CSS ``url()``, ``image-set()`` and
  ``@import``) must be relative or ``data:`` URLs. No host is allowed, not
  even the site's own: a relative URL works on every host the site is
  served from.
- **Inline scripts** must not name any host at all (``https://...`` or
  ``//host``). This is what catches analytics snippets such as Material's
  Google Analytics loader, which build their URLs in script.
- **Pages with a Mermaid diagram** (``class="mermaid"``) are refused:
  Material's bundle loads Mermaid from unpkg.com when it finds one.
- **Links a visitor follows** (``<a href>``, ``<form action>``, a
  ``<meta http-equiv="refresh">`` target and non-loading ``<link>`` such
  as ``canonical``) may leave the site, but only to the hosts in
  ``NAVIGATION_HOSTS``. Add a host there when the docs start linking to it.

Backslashes count as slashes, as browsers treat them (``\\\\host/x``).

Known limit: JavaScript files are not parsed. Material's bundle names hosts
it only contacts when configured to (``repo_url``, Mermaid, see above),
which mkdocs.yml does not do (tests/unit/test_check_docs_site.py pins the
config), and it loads a ``ResizeObserver`` polyfill from unpkg.com only in
browsers older than 2020, which is accepted.
"""

from __future__ import annotations

import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

NAVIGATION_HOSTS = frozenset(
    {
        "bekzod818.github.io",  # the site itself (canonical links)
        "github.com",
        "pypi.org",
        "sqlmodel.tiangolo.com",
        "127.0.0.1",  # "open http://127.0.0.1:8000/admin" in the guides
        "localhost",
    }
)

# <link rel=...> values that name a page rather than fetch a resource. A
# link counts as navigation only if every rel value is one of these.
_NAVIGATION_RELS = frozenset(
    {"canonical", "alternate", "next", "prev", "author", "license", "help"}
)

# Attributes that make the browser fetch (or send to) a URL, per tag; "*"
# applies to every tag.
_LOADING_ATTRIBUTES: dict[str, frozenset[str]] = {
    "*": frozenset({"background"}),
    "script": frozenset({"src"}),
    "img": frozenset({"src", "srcset"}),
    "iframe": frozenset({"src"}),
    "frame": frozenset({"src"}),
    "source": frozenset({"src", "srcset"}),
    "video": frozenset({"src", "poster"}),
    "audio": frozenset({"src"}),
    "track": frozenset({"src"}),
    "embed": frozenset({"src"}),
    "object": frozenset({"data"}),
    "input": frozenset({"src"}),
    "base": frozenset({"href"}),
    "a": frozenset({"ping"}),
    "area": frozenset({"ping"}),
    "image": frozenset({"href", "xlink:href"}),
    "use": frozenset({"href", "xlink:href"}),
    "feimage": frozenset({"href", "xlink:href"}),
}
_NAVIGATION_ATTRIBUTES: dict[str, frozenset[str]] = {
    "a": frozenset({"href"}),
    "area": frozenset({"href"}),
    "form": frozenset({"action"}),
}
# Attributes holding several URLs.
_URL_LISTS = frozenset({"srcset", "imagesrcset", "ping"})

_CSS_URL = re.compile(r"""url\(\s*(?:(["'])(.*?)\1|([^)"'\s]*))\s*\)""", re.IGNORECASE | re.DOTALL)
_CSS_IMPORT = re.compile(r"""@import\s+(["'])(.*?)\1""", re.IGNORECASE)
_CSS_IMAGE_SET = re.compile(r"image-set\(([^)]*)\)", re.IGNORECASE)
_CSS_STRING = re.compile(r"""(["'])(.*?)\1""")
_SCRIPT_HOST = re.compile(
    r"(?:[a-z][a-z0-9+.-]*:)?[/\\]{2}[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE
)
# "0; url=https://..." or, also followed by browsers, "0; https://...".
_REFRESH_URL = re.compile(r"""[;,]\s*(?:url\s*=\s*)?['"]?([^'"\s]+)""", re.IGNORECASE)


def _split(url: str) -> tuple[str, str | None]:
    """The lower-case scheme and host of ``url`` (host None if relative)."""
    parts = urlsplit(url.strip().replace("\\", "/"))
    host = (parts.hostname or parts.netloc).lower() if parts.netloc else None
    return parts.scheme.lower(), host


def _loading_problem(url: str) -> str | None:
    scheme, host = _split(url)
    if host is not None:
        return host
    if scheme not in {"", "data"}:
        return f"{scheme}:"
    return None


def _url_list(name: str, value: str) -> list[str]:
    """URLs in ``ping`` (space-separated) or a ``srcset`` (``url 2x, url 3x``)."""
    if name == "ping":
        return value.split()
    return [candidate.split()[0] for candidate in value.split(",") if candidate.split()]


def check_css(css: str) -> list[str]:
    """Problems in a stylesheet (or a ``style`` attribute or block)."""
    urls = [m.group(2) if m.group(1) else m.group(3) for m in _CSS_URL.finditer(css)]
    urls += [m.group(2) for m in _CSS_IMPORT.finditer(css)]
    for image_set in _CSS_IMAGE_SET.finditer(css):
        urls += [m.group(2) for m in _CSS_STRING.finditer(image_set.group(1))]
    return [
        f"loads from {problem}: {url[:80]}"
        for url in urls
        if (problem := _loading_problem(url)) is not None
    ]


def check_script(script: str) -> list[str]:
    """Problems in an inline script: any host named at all."""
    return [f"inline script names a host: {m.group(0)[:80]}" for m in _SCRIPT_HOST.finditer(script)]


class _Checker(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.problems: list[str] = []
        self._in: str | None = None  # "style" or "script" (an inline one)

    def _load(self, url: str) -> None:
        problem = _loading_problem(url)
        if problem is not None:
            self.problems.append(f"loads from {problem}: {url.strip()[:80]}")

    def _navigate(self, url: str) -> None:
        _, host = _split(url)
        if host is not None and host not in NAVIGATION_HOSTS:
            self.problems.append(f"links to {host} (not in NAVIGATION_HOSTS): {url.strip()[:80]}")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value for name, value in attrs if value is not None}
        if "style" in values:
            self.problems += check_css(values["style"])
        if "mermaid" in values.get("class", "").split():
            self.problems.append("a Mermaid diagram (Material loads Mermaid from unpkg.com)")
        if tag == "style" or (tag == "script" and "src" not in values):
            self._in = tag
        if tag == "link":
            self._link(values)
        if tag == "meta" and values.get("http-equiv", "").lower() == "refresh":
            match = _REFRESH_URL.search(values.get("content", ""))
            if match is not None:
                self._navigate(match.group(1))
        loading = _LOADING_ATTRIBUTES["*"] | _LOADING_ATTRIBUTES.get(tag, frozenset())
        for name in loading & values.keys():
            for url in _url_list(name, values[name]) if name in _URL_LISTS else [values[name]]:
                self._load(url)
        for name in _NAVIGATION_ATTRIBUTES.get(tag, frozenset()) & values.keys():
            self._navigate(values[name])

    def _link(self, values: dict[str, str]) -> None:
        if "imagesrcset" in values:
            for url in _url_list("imagesrcset", values["imagesrcset"]):
                self._load(url)
        if "href" not in values:
            return
        rels = set(values.get("rel", "").lower().split())
        if rels and rels <= _NAVIGATION_RELS:
            self._navigate(values["href"])
        else:
            self._load(values["href"])

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self._in = None

    def handle_endtag(self, tag: str) -> None:
        if tag == self._in:
            self._in = None

    def handle_data(self, data: str) -> None:
        if self._in == "style":
            self.problems += check_css(data)
        elif self._in == "script":
            self.problems += check_script(data)


def check_html(html: str) -> list[str]:
    """Problems in one HTML (or SVG) document."""
    checker = _Checker()
    checker.feed(html)
    checker.close()
    return checker.problems


def check_site(site: Path) -> list[str]:
    """Problems in every HTML, CSS and SVG file under ``site``, as ``path: problem``."""
    problems: list[str] = []
    for path in sorted(site.rglob("*")):
        if path.suffix not in {".html", ".css", ".svg"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8")
        found = check_css(text) if path.suffix == ".css" else check_html(text)
        problems += [f"{path.relative_to(site).as_posix()}: {problem}" for problem in found]
    return problems


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: check_docs_site.py SITE_DIR", file=sys.stderr)
        return 2
    site = Path(argv[0])
    if not any(site.rglob("*.html")):
        print(f"no HTML pages under {site}", file=sys.stderr)
        return 1
    problems = check_site(site)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        return 1
    print(f"{site}: loads nothing from another host")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
