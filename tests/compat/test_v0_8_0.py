"""v0.8.0 apps keep working unchanged (v1.0 plan, hard constraint "no behaviour change on upgrade").

`tests/compat/v0_8_0/` is a frozen copy of the v0.8.0 README (see
SNAPSHOT.md); no example changed in 0.8, so the earlier snapshots cover them.
These tests run the README's quickstart, as released, against the current
FastStudio and check that it emits no warning (ADR-0029 §5: a warning-free 0.8
app runs unchanged on 1.0). They also use what 0.8 added to the public API,
written the way the v0.8.0 docs show it: `ModelAdmin.help_texts`, the public
`faststudio.exceptions` module with `FastStudioDeprecationWarning`, every
FastStudio exception under `FastStudioError`, and the keyword-only `Theme`.
That code is not hash-pinned, but its assertions are public assertions
(ADR-0029 §5, ADR-0030 §8): they change only through an ADR.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import secrets
import sys
import types
import warnings
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import String, Text, insert
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import faststudio
from faststudio import cli

SNAPSHOT = Path(__file__).parent / "v0_8_0"
FASTSTUDIO_PACKAGE = Path(faststudio.__file__).parent
ORIGIN = "https://testserver"
API = "/admin/api/v1"
ADMIN = ("compat-admin", "a long compat passphrase")
# A built SPA shell like the wheel's (the Python jobs do not build the SPA).
INDEX = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1.0" />
    <!-- faststudio:head -->
    <title>FastStudio</title>
    <script type="module" crossorigin src="./assets/index-compat.js"></script>
    <link rel="stylesheet" crossorigin href="./assets/index-compat.css">
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
"""
#: The v0.8.0 shell config keys this snapshot relies on (one locale, no
#: theme). The block as a whole is outside the stability promise (ADR-0029
#: §1.2), so new keys may appear; these must keep their values.
V0_8_CONFIG: dict[str, Any] = {
    "api_url": "/admin/api/v1",
    "base_url": "/admin",
    "locale": "en",
    "schema_version": "1",
    "title": "FastStudio",
}


def test_snapshot_is_unchanged() -> None:
    """The snapshot must stay byte-identical to what SNAPSHOT.md recorded."""
    table = (SNAPSHOT / "SNAPSHOT.md").read_text(encoding="utf-8")
    recorded = dict(re.findall(r"\| `([^`]+)` \| `([0-9a-f]{64})` \|", table))
    assert set(recorded) == {"README.md"}
    for name, digest in recorded.items():
        assert hashlib.sha256((SNAPSHOT / name).read_bytes()).hexdigest() == digest, name


# --------------------------------------------------------------------------- helpers


class _Session:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    @property
    def headers(self) -> dict[str, str]:
        return {"x-faststudio-csrf": self.client.cookies["faststudio_csrftoken"], "origin": ORIGIN}

    async def sign_in(self, username: str, password: str) -> int:
        await self.client.get(f"{API}/auth/me")
        response = await self.client.post(
            f"{API}/auth/login",
            json={"username": username, "password": password},
            headers=self.headers,
        )
        return response.status_code


@asynccontextmanager
async def _client(app: FastAPI) -> AsyncIterator[_Session]:
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
        yield _Session(client)


def _python_block_after(marker: str, text: str) -> str:
    assert marker in text, marker
    return text.split(marker, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


def _config(page: httpx.Response) -> dict[str, Any]:
    found = re.search(r'id="fs-config">(.*?)</script>', page.text)
    assert found is not None, page.text
    config: dict[str, Any] = json.loads(found.group(1))
    return config


def _serve_spa_shell(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    static = tmp_path / "static"
    static.mkdir()
    (static / "index.html").write_text(INDEX, encoding="utf-8")
    monkeypatch.setattr("faststudio.admin._STATIC_DIR", static)


def _cli_io(lines: list[str], passwords: list[str], out: list[str]) -> cli.CliIO:
    return cli.CliIO(
        read_line=lambda prompt: lines.pop(0),
        read_password=lambda prompt: passwords.pop(0),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )


async def _shell_and_sign_in(s: _Session, username: str, password: str) -> None:
    """The SPA shell is served, the API refuses anonymous calls, then sign in."""
    page = await s.client.get("/admin/")
    assert page.status_code == 200, page.text
    assert '<html lang="en">' in page.text
    config = _config(page)
    assert {key: config.get(key) for key in V0_8_CONFIG} == V0_8_CONFIG
    anonymous = await s.client.get(f"{API}/meta")
    assert anonymous.status_code == 401, anonymous.text
    assert (await s.client.get(f"{API}/auth/me")).status_code == 401
    assert await s.sign_in(username, "not the password") == 401
    assert await s.sign_in(username, password) == 200


def _describe(caught: list[warnings.WarningMessage]) -> list[str]:
    return [f"{w.category.__name__}: {w.message} ({w.filename}:{w.lineno})" for w in caught]


# --------------------------------------------------------------------------- README quickstart


def test_v0_8_0_readme_quickstart_runs_unchanged_and_warning_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """main.py, create_tables(), `faststudio createadmin --app main:admin`, sign in.

    The whole run, from executing main.py to the last request, emits no
    warning: the suite already turns warnings into errors, but here every
    warning is recorded (`simplefilter("always")`), so none can be hidden by
    a filter or by Python's once-per-location registry.
    """
    readme = (SNAPSHOT / "README.md").read_text(encoding="utf-8")
    assert "faststudio createadmin --app main:admin" in readme
    main_code = _python_block_after("Save as `main.py`", readme)
    url = "sqlite+aiosqlite:///app.db"
    assert url in main_code
    main_code = main_code.replace(url, f"sqlite+aiosqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    _serve_spa_shell(tmp_path, monkeypatch)

    main = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", main)
    # 0.8's startup warnings (e.g. public ModelAdmin helpers) go to the logger.
    caplog.set_level(logging.WARNING, logger="faststudio")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        exec(compile(main_code, "v0.8.0 README:main.py", "exec"), main.__dict__)
        engine = main.__dict__["engine"]
        assert isinstance(engine, AsyncEngine)
        try:
            asyncio.run(main.__dict__["create_tables"]())

            out: list[str] = []
            # username, then the email column; the password twice
            cli_io = _cli_io(["admin", "admin@example.com"], ["a long passphrase"] * 2, out)
            assert cli.main(["createadmin", "--app", "main:admin"], io=cli_io) == 0, out

            app = main.__dict__["app"]
            assert isinstance(app, FastAPI)
            asyncio.run(_quickstart_admin_works(app, engine))
        finally:
            asyncio.run(engine.dispose())

    logged = [r for r in caplog.records if r.name.split(".")[0] == "faststudio"]
    assert logged == [], [r.getMessage() for r in logged]
    # The two narrower checks only give a clearer failure message than the last one.
    deprecations = [
        w for w in caught if issubclass(w.category, faststudio.FastStudioDeprecationWarning)
    ]
    assert deprecations == [], _describe(deprecations)
    from_faststudio = [w for w in caught if Path(w.filename).is_relative_to(FASTSTUDIO_PACKAGE)]
    assert from_faststudio == [], _describe(from_faststudio)
    assert caught == [], _describe(caught)


async def _quickstart_admin_works(app: FastAPI, engine: AsyncEngine) -> None:
    try:
        async with _client(app) as s:
            await _shell_and_sign_in(s, "admin", "a long passphrase")
            meta = await s.client.get(f"{API}/meta")
            assert meta.status_code == 200, meta.text
            body = meta.json()
            assert body["schema_version"] == "1"
            assert body["title"] == "FastStudio"
            users = next(m for m in body["models"] if m["identity"] == "users")
            assert users["name"] == "User"
            assert users["name_plural"] == "Users"
            assert "password_hash" not in {f["name"] for f in users["fields"]}
            listed = (await s.client.get(f"{API}/models/users/items")).json()
            assert [item["data"]["username"] for item in listed["items"]] == ["admin"]
            assert [item["data"]["email"] for item in listed["items"]] == ["admin@example.com"]
            assert "password_hash" not in str(listed)
    finally:
        await engine.dispose()


# --------------------------------------------------------------------------- help_texts (0.8)
# Written as docs/configuration.md (v0.8.0) shows it: `help_texts` takes a str
# (every locale) or a mapping per built-in locale, and replaces the column
# comment; without one, the comment is the help text (`help_text` in /meta).


class _Base(DeclarativeBase):
    pass


class _User(_Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    email: Mapped[str] = mapped_column(String(254))
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=False)


class _Article(_Base):
    __tablename__ = "articles"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200), comment="The title column comment")
    slug: Mapped[str] = mapped_column(String(100), comment="The slug column comment")
    body: Mapped[str] = mapped_column(Text, comment="The text readers see.")
    summary: Mapped[str] = mapped_column(String(300))


@pytest.fixture
async def help_texts_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[FastAPI]:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/help.db")
    app = FastAPI()
    admin = faststudio.Admin(
        app,
        engine=engine,
        auth_backend=faststudio.ModelUserBackend(_User),
        locales=("en", "ru"),
    )

    @admin.register
    class ArticleAdmin(faststudio.ModelAdmin, model=_Article):
        help_texts = {  # noqa: RUF012 - as docs/configuration.md writes options
            "title": "The headline, shown in lists.",
            "slug": {"en": "Part of the page URL.", "ru": "Часть адреса страницы."},
        }

    async with engine.begin() as conn:
        await conn.run_sync(_Base.metadata.create_all)
        await conn.execute(
            insert(_User).values(
                username=ADMIN[0],
                email="compat@example.com",
                password_hash=faststudio.hash_password(ADMIN[1]),
                is_active=True,
                is_admin=True,
            )
        )
    try:
        yield app
    finally:
        await engine.dispose()


async def _article_help_texts(s: _Session, accept_language: str) -> dict[str, str | None]:
    meta = await s.client.get(f"{API}/meta", headers={"accept-language": accept_language})
    assert meta.status_code == 200, meta.text
    articles = next(m for m in meta.json()["models"] if m["identity"] == "articles")
    return {f["name"]: f["help_text"] for f in articles["fields"]}


async def test_v0_8_0_help_texts_replace_the_column_comment(help_texts_app: FastAPI) -> None:
    async with _client(help_texts_app) as s:
        assert await s.sign_in(*ADMIN) == 200
        english = await _article_help_texts(s, "en")
        russian = await _article_help_texts(s, "ru")
    # A str is used in every locale, and beats the column comment.
    assert english["title"] == russian["title"] == "The headline, shown in lists."
    # A mapping gives the text of the request's locale, and beats the comment too.
    assert english["slug"] == "Part of the page URL."
    assert russian["slug"] == "Часть адреса страницы."
    # Without a help text, the column comment is still the help text.
    assert english["body"] == russian["body"] == "The text readers see."
    assert english["summary"] is None
    assert english["id"] is None


# --------------------------------------------------------------------------- exceptions (0.8)


def test_v0_8_0_exceptions_is_a_public_module() -> None:
    """`faststudio.exceptions` (documented from 0.8) and the new deprecation warning."""
    from faststudio import exceptions  # noqa: PLC0415
    from faststudio.exceptions import (  # noqa: PLC0415
        ConfigurationError,
        FastStudioDeprecationWarning,
        FastStudioError,
    )

    assert set(exceptions.__all__) == {
        "ConfigurationError",
        "FastStudioDeprecationWarning",
        "FastStudioError",
    }
    assert len(exceptions.__all__) == 3
    assert faststudio.FastStudioDeprecationWarning is FastStudioDeprecationWarning
    assert faststudio.FastStudioError is FastStudioError
    assert faststudio.ConfigurationError is ConfigurationError
    assert issubclass(ConfigurationError, FastStudioError)
    # A warning, not an error: `except FastStudioError` never catches it.
    assert issubclass(FastStudioDeprecationWarning, DeprecationWarning)
    assert not issubclass(FastStudioDeprecationWarning, FastStudioError)


def _raise_action_refused() -> None:
    from faststudio.actions import ActionRefused  # noqa: PLC0415

    raise ActionRefused("Only drafts can be published.")


def _raise_write_refused() -> None:
    from faststudio.auth.guard import WriteRefused  # noqa: PLC0415

    raise WriteRefused("last_admin", "The last admin cannot be removed.")


def _raise_rate_limiter_unavailable() -> None:
    raise faststudio.RateLimiterUnavailable


def _raise_store_unavailable() -> None:
    from faststudio.sessions import StoreUnavailable  # noqa: PLC0415

    raise StoreUnavailable


@pytest.mark.parametrize(
    ("raise_it", "name"),
    [
        (_raise_action_refused, "ActionRefused"),
        (_raise_write_refused, "WriteRefused"),
        (_raise_rate_limiter_unavailable, "RateLimiterUnavailable"),
        (_raise_store_unavailable, "StoreUnavailable"),
    ],
)
def test_v0_8_0_except_faststudio_error_catches_every_faststudio_exception(
    raise_it: Callable[[], None], name: str
) -> None:
    """upgrading.md (0.8): `except FastStudioError` now also catches these four."""
    caught: faststudio.FastStudioError | None = None
    try:
        raise_it()
    except faststudio.FastStudioError as error:
        caught = error
    assert type(caught).__name__ == name


def test_v0_8_0_write_refused_accepts_only_contract_codes() -> None:
    """upgrading.md (0.8): another code raises `ValueError` when it is created."""
    from faststudio.auth.guard import WriteRefused  # noqa: PLC0415

    for code in ("last_admin", "self_lockout"):
        refused = WriteRefused(code, "Refused.")
        assert refused.code == code
        assert refused.message == "Refused."
    with pytest.raises(ValueError, match="RefusalCode"):
        WriteRefused("not_a_code", "Refused.")  # type: ignore[arg-type]


# --------------------------------------------------------------------------- Theme (0.8)


def test_v0_8_0_theme_is_keyword_only() -> None:
    """upgrading.md (0.8): construction unchanged; positional patterns raise `TypeError`."""
    from faststudio.theme import Theme  # noqa: PLC0415

    theme = Theme(primary="#0f766e", primary_dark="#2dd4bf", font_family="Inter")
    assert theme.primary == "#0f766e"
    with pytest.raises(TypeError):
        Theme("#0f766e")  # type: ignore[call-arg]

    match theme:
        case Theme(primary=primary, font_family=font):
            assert (primary, font) == ("#0f766e", "Inter")
        case _:  # pragma: no cover - the keyword pattern always matches
            pytest.fail("keyword pattern did not match")

    assert Theme.__match_args__ == ()
    with pytest.raises(TypeError, match="positional sub-pattern"):
        _match_theme_positionally(theme)


def _match_theme_positionally(theme: object) -> None:
    from faststudio.theme import Theme  # noqa: PLC0415

    # mypy knows `Theme` has no positional sub-patterns, hence both ignores;
    # Python raises TypeError when it tries the pattern (pytest.raises checks it).
    match theme:
        case Theme(_):  # type: ignore[misc]
            pass  # type: ignore[unreachable]
