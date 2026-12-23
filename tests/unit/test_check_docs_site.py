"""The docs website loads nothing from another host (plan v0.7 §3, M63).

Covers scripts/check_docs_site.py, and pins the parts of mkdocs.yml the
checker relies on (no repo widget, no analytics, no Mermaid) and the nav.
"""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _ROOT / "scripts" / "check_docs_site.py"


@pytest.fixture(scope="module")
def guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_docs_site", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _page(body: str, head: str = "") -> str:
    return f"<!doctype html><html><head>{head}</head><body>{body}</body></html>"


@pytest.mark.parametrize(
    "html",
    [
        _page("", '<link rel="stylesheet" href="assets/main.css">'),
        _page("", '<link rel="icon" href="../assets/favicon.png">'),
        _page('<script src="assets/javascripts/bundle.js"></script>'),
        _page('<img src="assets/screenshot-list.png" alt="">'),
        _page('<img src="data:image/png;base64,AAAA" alt="">'),
        _page('<div style="background: url(assets/x.png)"></div>'),
        _page("<style>.x { background: url('img/x.svg') }</style>"),
        # Navigation is not loading: allowlisted hosts and the site itself.
        _page('<a href="https://github.com/bekzod818/faststudio">GitHub</a>'),
        _page('<a href="https://pypi.org/project/faststudio/">PyPI</a>'),
        _page('<a href="http://127.0.0.1:8000/admin">local</a>'),
        _page('<a href="#anchor">here</a><a href="mailto:x@example.com">mail</a>'),
        _page("", '<link rel="canonical" href="https://bekzod818.github.io/faststudio/">'),
        _page('<meta http-equiv="refresh" content="0; url=https://github.com/bekzod818">'),
        # Material's real inline scripts name no host.
        _page(
            '<script>__md_scope=new URL(".",location),__md_hash=e=>[...e].reduce('
            "(e,_)=>(e<<5)-e+_.charCodeAt(0),0)</script>"
        ),
        _page('<script id="__config" type="application/json">{"base": "."}</script>'),
        _page('<svg xmlns="http://www.w3.org/2000/svg"><use href="#icon"></use></svg>'),
        _page('<a href="x.html" ping="/track">x</a>'),
    ],
)
def test_local_resources_and_allowlisted_links_pass(guard: ModuleType, html: str) -> None:
    assert guard.check_html(html) == []


@pytest.mark.parametrize(
    ("html", "host"),
    [
        (
            _page("", '<link rel="stylesheet" href="https://fonts.googleapis.com/css">'),
            "fonts.googleapis.com",
        ),
        (
            _page("", '<link rel="preconnect" href="https://fonts.gstatic.com">'),
            "fonts.gstatic.com",
        ),
        (_page("", '<link rel="icon" href="//cdn.example.com/f.ico">'), "cdn.example.com"),
        (
            _page('<script src="https://www.googletagmanager.com/gtag/js"></script>'),
            "www.googletagmanager.com",
        ),
        (_page('<img src="https://img.shields.io/pypi/v/faststudio" alt="">'), "img.shields.io"),
        (
            _page('<img srcset="a.png 1x, https://cdn.example.com/b.png 2x" alt="">'),
            "cdn.example.com",
        ),
        (_page('<iframe src="https://www.youtube.com/embed/x"></iframe>'), "www.youtube.com"),
        (_page('<video poster="https://cdn.example.com/p.png"></video>'), "cdn.example.com"),
        (_page('<object data="https://cdn.example.com/o.svg"></object>'), "cdn.example.com"),
        (
            _page('<div style="background:url(&quot;https://t.example.com/p.gif&quot;)"></div>'),
            "t.example.com",
        ),
        (_page("<style>@import 'https://cdn.example.com/x.css';</style>"), "cdn.example.com"),
        # Even the site's own host must be loaded relatively, never absolutely.
        (
            _page('<img src="https://bekzod818.github.io/faststudio/x.png" alt="">'),
            "bekzod818.github.io",
        ),
        # Navigation to a host outside the allowlist.
        (_page('<a href="https://tracker.example.com/click">x</a>'), "tracker.example.com"),
        (_page('<form action="https://forms.example.com/submit"></form>'), "forms.example.com"),
        (_page('<a href="//evil.example/x">x</a>'), "evil.example"),
        (_page('<meta http-equiv="refresh" content="0; https://evil.example/">'), "evil.example"),
        (
            _page('<meta http-equiv="Refresh" content="0;URL=\'https://evil.example/\'">'),
            "evil.example",
        ),
        # <link> that fetches, whatever its rel, and a mixed rel counts as loading.
        (
            _page("", '<link rel="preload" href="https://cdn.example.com/f.woff2">'),
            "cdn.example.com",
        ),
        (
            _page("", '<link rel="modulepreload" href="https://cdn.example.com/m.js">'),
            "cdn.example.com",
        ),
        (_page("", '<link rel="prefetch" href="https://cdn.example.com/p">'), "cdn.example.com"),
        (
            _page("", '<link rel="manifest" href="https://cdn.example.com/m.json">'),
            "cdn.example.com",
        ),
        (
            _page("", '<link rel="alternate stylesheet" href="https://cdn.example.com/a.css">'),
            "cdn.example.com",
        ),
        (
            _page(
                "", '<link rel="preload" as="image" imagesrcset="https://cdn.example.com/i.png 2x">'
            ),
            "cdn.example.com",
        ),
        (_page("", '<base href="https://evil.example/">'), "evil.example"),
        # Inline scripts: Material's Google Analytics loader and friends.
        (
            _page(
                '<script id="__analytics">function __md_analytics(){'
                'var e=document.createElement("script");e.async=!0,'
                'e.src="https://www.googletagmanager.com/gtag/js?id=G-TEST123"}</script>'
            ),
            "www.googletagmanager.com",
        ),
        (_page("<script>fetch('//collect.example.com/p')</script>"), "collect.example.com"),
        # SVG references, pings, background attributes and Mermaid.
        (_page('<svg><image href="https://cdn.example.com/i.png"/></svg>'), "cdn.example.com"),
        (
            _page('<svg><image xlink:href="https://cdn.example.com/i.png"/></svg>'),
            "cdn.example.com",
        ),
        (_page('<svg><use href="https://cdn.example.com/s.svg#i"></use></svg>'), "cdn.example.com"),
        (_page('<a href="x.html" ping="/ok https://t.example.com/p">x</a>'), "t.example.com"),
        (_page('<table background="https://cdn.example.com/b.png"></table>'), "cdn.example.com"),
        (_page('<pre class="mermaid">graph TD; A--&gt;B</pre>'), "Mermaid"),
        # Backslashes count as slashes, as in browsers.
        (_page('<img src="\\\\evil.example/x.png" alt="">'), "evil.example"),
        (_page('<img src="/\\evil.example/x.png" alt="">'), "evil.example"),
        (_page('<a href="\\\\evil.example/x">x</a>'), "evil.example"),
        # A scheme without a host is not a relative URL either.
        (_page('<img src="javascript:alert(1)" alt="">'), "javascript:"),
    ],
)
def test_other_hosts_are_reported(guard: ModuleType, html: str, host: str) -> None:
    problems = guard.check_html(html)
    assert len(problems) == 1
    assert host in problems[0]


def test_hosts_are_compared_case_insensitively_and_without_ports(guard: ModuleType) -> None:
    assert guard.check_html(_page('<a href="https://GitHub.com:443/x">x</a>')) == []
    assert guard.check_html(_page('<a href="https://github.com.evil.example/x">x</a>')) != []


@pytest.mark.parametrize(
    ("css", "ok"),
    [
        (".a { background: url(../images/x.svg) }", True),
        (
            '.a { mask-image: url("data:image/svg+xml;charset=utf-8,'
            "<svg xmlns='http://www.w3.org/2000/svg'/>\") }",
            True,
        ),
        ("@import url('https://fonts.googleapis.com/css2?family=Roboto');", False),
        ("@import 'https://cdn.example.com/x.css';", False),
        ("@font-face { src: url(https://fonts.gstatic.com/r.woff2) }", False),
        ("@font-face { src: url(//fonts.gstatic.com/r.woff2) }", False),
        (".a { background: image-set('x.png' 1x, 'y.png' 2x) }", True),
        (".a { background: image-set('x.png' 1x, \"https://cdn.example.com/y.png\" 2x) }", False),
    ],
)
def test_stylesheets(guard: ModuleType, css: str, ok: bool) -> None:
    assert (guard.check_css(css) == []) is ok


def test_the_site_directory_is_walked(guard: ModuleType, tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text(_page('<a href="/x">x</a>'), encoding="utf-8")
    sub = tmp_path / "assets"
    sub.mkdir()
    (sub / "main.css").write_text("@import 'https://cdn.example.com/x.css';", encoding="utf-8")
    (sub / "page.html").write_text(
        _page('<script src="https://cdn.example.com/x.js"></script>'), encoding="utf-8"
    )
    assert guard.check_site(tmp_path) == [
        "assets/main.css: loads from cdn.example.com: https://cdn.example.com/x.css",
        "assets/page.html: loads from cdn.example.com: https://cdn.example.com/x.js",
    ]


def test_an_empty_site_is_refused(guard: ModuleType, tmp_path: Path) -> None:
    assert guard.main([str(tmp_path)]) == 1


def test_main_reports_and_fails(
    guard: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "index.html").write_text(
        _page('<img src="https://img.shields.io/x" alt="">'), encoding="utf-8"
    )
    assert guard.main([str(tmp_path)]) == 1
    assert (
        capsys.readouterr().err
        == "index.html: loads from img.shields.io: https://img.shields.io/x\n"
    )
    (tmp_path / "index.html").write_text(_page("ok"), encoding="utf-8")
    assert guard.main([str(tmp_path)]) == 0


def test_main_needs_one_argument(guard: ModuleType) -> None:
    assert guard.main([]) == 2


def test_the_config_stays_private_and_plugin_free() -> None:
    """No external fonts, no repository widget (api.github.com), no analytics or plugins."""
    config = (_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    assert "\n  font: false\n" in config
    assert "\nrepo_url:" not in config
    assert "analytics:" not in config
    assert "mermaid" not in config.lower()
    assert "custom_fences" not in config
    assert "custom_dir" not in config
    assert "extra_javascript" not in config
    assert "\nplugins:\n  - search\n\n" in config
    assert "\n  generator: false\n" in config
    assert "\nstrict: true\n" in config


def test_every_doc_is_in_the_nav() -> None:
    """mkdocs reports omitted files too; this keeps the failure local and quick."""
    config = (_ROOT / "mkdocs.yml").read_text(encoding="utf-8")
    nav = config.split("\nnav:\n", 1)[1]
    docs = _ROOT / "docs"
    pages = {p.relative_to(docs).as_posix() for p in docs.rglob("*.md")}
    assert pages
    assert {page for page in pages if f": {page}\n" not in nav} == set()
