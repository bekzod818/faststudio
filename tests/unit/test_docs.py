"""Keep the user-facing docs honest: they must match the code."""

from __future__ import annotations

import argparse
import ast
import asyncio
import builtins
import importlib
import importlib.util
import inspect
import logging
import os
import re
import secrets
import shlex
import subprocess
import sys
import textwrap
import types
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import faststudio
from faststudio import Admin, ModelAdmin
from faststudio.model_admin import OPTION_NAMES

ROOT = Path(__file__).resolve().parents[2]
README = (ROOT / "README.md").read_text(encoding="utf-8")
CONFIGURATION = (ROOT / "docs" / "configuration.md").read_text(encoding="utf-8")
GETTING_STARTED = (ROOT / "docs" / "getting-started.md").read_text(encoding="utf-8")
ICONS_TS = (ROOT / "frontend" / "src" / "app" / "icons.ts").read_text(encoding="utf-8")

# Admin(...) arguments that are wiring rather than settings.
_WIRING = {"app", "engine", "session_maker", "auth_backend"}
_ICON_NAME = r"[a-z0-9]+(?:-[a-z0-9]+)*"


def _table_names(text: str, header: str) -> set[str]:
    """Backticked names in the first column of the table under ``header``."""
    assert header in text, f"table header not found: {header!r}"
    table = text.split(header, 1)[1].split("\n\n", 1)[0]
    names: set[str] = set()
    for line in table.splitlines()[2:]:
        if not line.startswith("|"):
            continue
        names.update(re.findall(r"`([a-z0-9_]+)`", line.split("|")[1]))
    return names


def _admin_parameters() -> set[str]:
    return set(inspect.signature(Admin.__init__).parameters) - {"self"}


def test_configuration_reference_lists_every_admin_argument() -> None:
    documented = _table_names(CONFIGURATION, "| Option | Type | Default | Env var |")
    assert documented == _admin_parameters()


def test_readme_configuration_table_lists_every_setting() -> None:
    documented = _table_names(README, "| Option (`Admin(...)`) |")
    assert documented == _admin_parameters() - _WIRING


def test_model_user_backend_signature_is_documented() -> None:
    from faststudio import ModelUserBackend  # noqa: PLC0415

    documented = CONFIGURATION.split("`ModelUserBackend(model, *, ", 1)[1].split(")`", 1)[0]
    names = set(re.findall(r"([a-z_]+)=", documented))
    expected = set(inspect.signature(ModelUserBackend.__init__).parameters) - {"self", "model"}
    assert names == expected


def test_configuration_reference_lists_every_model_admin_option() -> None:
    documented = _table_names(CONFIGURATION, "| Option | Default | Notes |")
    # `model` is the class keyword (`class UserAdmin(ModelAdmin, model=User)`).
    assert documented == set(OPTION_NAMES) - {"model"}
    assert "ModelAdmin, model=" in CONFIGURATION


def test_documented_icons_match_the_ui() -> None:
    in_ui = set(re.findall(rf'^\s+"?({_ICON_NAME})"?: [A-Z]', ICONS_TS, re.MULTILINE))
    assert "building-2" in in_ui  # names with digits are parsed too
    row = next(line for line in CONFIGURATION.splitlines() if line.startswith("| `icon` |"))
    assert set(re.findall(rf"`({_ICON_NAME})`", row)) - {"icon"} == in_ui


def test_readme_links_are_absolute() -> None:
    """PyPI renders the README outside the repository: relative links break."""
    patterns = [
        r"\]\(([^)]+)\)",  # [text](target)
        r'src="([^"]+)"',
        r'href="([^"]+)"',
        r"^\[[^\]]+\]:\s*(\S+)",  # [ref]: target
    ]
    targets = [t for pattern in patterns for t in re.findall(pattern, README, re.MULTILINE)]
    assert targets  # the patterns do match something
    assert [t for t in targets if not t.startswith(("https://", "#"))] == []


def _python_block_after(marker: str, text: str = README) -> str:
    assert marker in text, marker
    return text.split(marker, 1)[1].split("```python\n", 1)[1].split("```", 1)[0]


def test_getting_started_uses_the_tested_quickstart() -> None:
    marker = "Save as `main.py`"
    assert _python_block_after(marker, GETTING_STARTED) == _python_block_after(marker)
    command = "faststudio createadmin --app main:admin"
    assert command in README
    assert command in GETTING_STARTED


def _load_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> types.ModuleType:
    """Save main.py as the README says (a real `main` module); return it."""
    main_code = _python_block_after("Save as `main.py`")
    url = "sqlite+aiosqlite:///app.db"
    assert url in main_code
    main_code = main_code.replace(url, f"sqlite+aiosqlite:///{tmp_path}/app.db")
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))

    # Real modules: SQLAlchemy resolves Mapped[...] and create_admin imports `main`.
    main = types.ModuleType("main")
    monkeypatch.setitem(sys.modules, "main", main)
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        exec(compile(main_code, "README.md:main.py", "exec"), main.__dict__)
    assert caplog.records == []  # e.g. no "looks sensitive" or can_create warning
    return main


def _run_quickstart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> types.ModuleType:
    """Run the README steps: create_tables(), then ``faststudio createadmin``."""
    from faststudio import cli  # noqa: PLC0415

    main = _load_main(tmp_path, monkeypatch, caplog)
    asyncio.run(main.__dict__["create_tables"]())
    lines = iter(["admin", "admin@example.com"])  # username, then the email column
    passwords = iter(["a long passphrase", "a long passphrase"])
    out: list[str] = []
    io = cli.CliIO(
        read_line=lambda prompt: next(lines),
        read_password=lambda prompt: next(passwords),
        is_tty=lambda: True,
        write=out.append,
        error=out.append,
    )
    assert cli.main(["createadmin", "--app", "main:admin"], io=io) == 0, out
    return main


def _app_and_engine(main: types.ModuleType) -> tuple[FastAPI, AsyncEngine]:
    app, engine = main.__dict__["app"], main.__dict__["engine"]
    assert isinstance(app, FastAPI)
    assert isinstance(engine, AsyncEngine)
    return app, engine


def test_readme_quickstart_works_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Save main.py, run create_admin.py, start the app and sign in, as the README says."""
    app, engine = _app_and_engine(_run_quickstart(tmp_path, monkeypatch, caplog))
    asyncio.run(_sign_in_and_list_users(app, engine))


async def _sign_in_and_list_users(app: FastAPI, engine: AsyncEngine) -> None:
    origin = "https://testserver"
    try:
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url=origin) as client:
            await client.get("/admin/api/v1/auth/me")
            login = await client.post(
                "/admin/api/v1/auth/login",
                json={"username": "admin", "password": "a long passphrase"},
                headers={
                    "x-faststudio-csrf": client.cookies["faststudio_csrftoken"],
                    "origin": origin,
                },
            )
            assert login.status_code == 200, login.text
            users = (await client.get("/admin/api/v1/models/users/items")).json()
            assert [item["data"]["username"] for item in users["items"]] == ["admin"]
            assert "password_hash" not in users["items"][0]["data"]
    finally:
        await engine.dispose()


ORIGIN = "https://testserver"


async def _client_status(app: FastAPI, engine: AsyncEngine, password: str) -> tuple[int, int]:
    """Sign in as `admin` and try to drop the own admin flag: (login, PATCH) statuses."""
    try:
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as client:
            await client.get("/admin/api/v1/auth/me")
            login = await client.post(
                "/admin/api/v1/auth/login",
                json={"username": "admin", "password": password},
                headers={
                    "x-faststudio-csrf": client.cookies["faststudio_csrftoken"],
                    "origin": ORIGIN,
                },
            )
            if login.status_code != 200:
                return login.status_code, 0
            demote = await client.patch(
                "/admin/api/v1/models/users/items/1",
                json={"is_admin": False},
                headers={
                    "x-faststudio-csrf": client.cookies["faststudio_csrftoken"],
                    "origin": ORIGIN,
                },
            )
            assert (await client.get("/admin/api/v1/auth/me")).status_code == 200
            return login.status_code, demote.status_code
    finally:
        await engine.dispose()


async def _lock_out_in_the_database(engine: AsyncEngine) -> None:
    try:
        async with engine.begin() as conn:
            await conn.exec_driver_sql("UPDATE users SET is_admin = 0")
    finally:
        await engine.dispose()


def test_getting_started_lockout_guard_and_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The quickstart admin cannot demote themselves; restore_admin.py recovers a lockout."""
    main = _run_quickstart(tmp_path, monkeypatch, caplog)
    app, engine = _app_and_engine(main)
    assert asyncio.run(_client_status(app, engine, "a long passphrase")) == (200, 409)

    asyncio.run(_lock_out_in_the_database(engine))  # e.g. a manual database edit
    assert asyncio.run(_client_status(app, engine, "a long passphrase")) == (401, 0)

    restore_code = _python_block_after("Save as `restore_admin.py`", GETTING_STARTED)
    monkeypatch.setattr(sys, "argv", ["restore_admin.py", "admin"])
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "a new long passphrase")
    exec(
        compile(restore_code, "getting-started.md:restore_admin.py", "exec"),
        {"__name__": "__main__"},
    )
    assert asyncio.run(_client_status(app, engine, "a new long passphrase")) == (200, 409)


def test_getting_started_without_the_cli(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The v0.1 create_admin.py script, kept under "Without the CLI", still works."""
    main = _load_main(tmp_path, monkeypatch, caplog)
    admin_code = _python_block_after("Save as\n`create_admin.py`", GETTING_STARTED)
    answers = iter(["admin", "admin@example.com"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "a long passphrase")
    exec(
        compile(admin_code, "getting-started.md:create_admin.py", "exec"), {"__name__": "__main__"}
    )
    app, engine = _app_and_engine(main)
    asyncio.run(_sign_in_and_list_users(app, engine))


# --------------------------------------------------- every Python and CLI snippet
# Every ```python block of the README and docs/*.md parses, imports only names
# that exist, sets only real ModelAdmin options, and passes FastStudio callables
# only parameters they take; every self-contained block runs; every documented
# `faststudio` command exists, and full invocations parse.

DOC_FILES = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md"))]
# A fence at any indentation (inside a list item or an admonition) and its body.
_FENCE = re.compile(r"^([ \t]*)```(\w*)[^\n]*\n(.*?)^\1```", re.DOTALL | re.MULTILINE)
# The reader's own modules, written earlier on the same page.
_USER_MODULES = {"main", "myapp"}
# Optional packages (extras, or not installed in the lowest-versions CI job):
# a snippet that needs one is skipped where it is missing. Everything else,
# faststudio included, must import.
_OPTIONAL_MODULES = {"redis", "sqlmodel"}


def _blocks(language: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for path in DOC_FILES:
        text = path.read_text(encoding="utf-8")
        for match in _FENCE.finditer(text):
            if match.group(2) == language:
                line = text[: match.start()].count("\n") + 1
                code = textwrap.dedent(match.group(3)) if match.group(1) else match.group(3)
                found.append((f"{path.relative_to(ROOT)}:{line}", code))
    return found


PYTHON_BLOCKS = _blocks("python")


def test_snippets_are_found() -> None:
    assert len(PYTHON_BLOCKS) >= 45
    assert any(where.startswith("README.md:") for where, _ in PYTHON_BLOCKS)
    # Indented fences (in list items) are found too.
    assert "docs/sqlmodel.md:94" in {where for where, _ in PYTHON_BLOCKS}


def _import(name: str) -> ModuleType:
    if name.split(".", maxsplit=1)[0] in _OPTIONAL_MODULES:
        pytest.importorskip(name.split(".", maxsplit=1)[0])
    return importlib.import_module(name)


def _top_modules(code: str) -> set[str]:
    tops: set[str] = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            tops.add(node.module.split(".")[0])
        elif isinstance(node, ast.Import):
            tops |= {alias.name.split(".")[0] for alias in node.names}
    return tops


@pytest.mark.parametrize(("where", "code"), PYTHON_BLOCKS, ids=[w for w, _ in PYTHON_BLOCKS])
def test_python_snippet_parses_and_its_imports_exist(where: str, code: str) -> None:
    tree = ast.parse(code, where)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            if node.module.split(".")[0] in _USER_MODULES:
                continue
            module = _import(node.module)
            for alias in node.names:
                assert (
                    alias.name == "*"
                    or hasattr(module, alias.name)
                    or importlib.util.find_spec(f"{node.module}.{alias.name}")
                ), f"{where}: {node.module}.{alias.name} does not exist"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in _USER_MODULES:
                    _import(alias.name)


def _faststudio_names(page: str) -> dict[str, object]:
    """FastStudio names a page's blocks import, plus the top-level API."""
    names: dict[str, object] = {name: getattr(faststudio, name) for name in faststudio.__all__}
    for where, code in PYTHON_BLOCKS:
        if where.rsplit(":", 1)[0] != page:
            continue
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("faststudio"):
                module = _import(node.module or "")
                for alias in node.names:
                    names[alias.asname or alias.name] = getattr(module, alias.name, None)
    return names


def _callee(node: ast.expr, names: dict[str, object]) -> object:
    """What `Name` or `faststudio.Name` refers to, if the page imports it."""
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "faststudio"
    ):
        return getattr(faststudio, node.attr, None)
    return None


def _is_admin(value: object) -> bool:
    return isinstance(value, type) and issubclass(value, ModelAdmin)


@pytest.mark.parametrize(("where", "code"), PYTHON_BLOCKS, ids=[w for w, _ in PYTHON_BLOCKS])
def test_python_snippet_uses_real_options_and_arguments(where: str, code: str) -> None:
    names = _faststudio_names(where.rsplit(":", 1)[0])
    admins: set[str] = set()  # ModelAdmin subclasses the block itself defines
    tree = ast.parse(code)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and any(
            (isinstance(base, ast.Name) and base.id in admins) or _is_admin(_callee(base, names))
            for base in node.bases
        ):
            admins.add(node.name)
            for statement in node.body:
                targets = (
                    [statement.target]
                    if isinstance(statement, ast.AnnAssign)
                    else statement.targets
                    if isinstance(statement, ast.Assign)
                    else []
                )
                for target in targets:
                    if isinstance(target, ast.Name) and not target.id.startswith("_"):
                        assert target.id in OPTION_NAMES, f"{where}: {node.name}.{target.id}"
        if isinstance(node, ast.Call):
            func = _callee(node.func, names)
            if not callable(func):
                continue
            try:
                parameters = inspect.signature(func).parameters
            except (TypeError, ValueError):
                continue
            if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters.values()):
                continue
            for keyword in node.keywords:
                assert keyword.arg is None or keyword.arg in parameters, (
                    f"{where}: {ast.unparse(node.func)}({keyword.arg}=...)"
                )


def _undefined_names(code: str) -> set[str]:
    """Names a block reads but never imports, defines or assigns (roughly)."""
    defined = set(dir(builtins))
    loaded: set[str] = set()
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.Import | ast.ImportFrom):
            defined |= {(a.asname or a.name).split(".")[0] for a in node.names}
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            defined.add(node.name)
        elif isinstance(node, ast.arg):
            defined.add(node.arg)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
        elif isinstance(node, ast.Name):
            (defined if isinstance(node.ctx, ast.Store | ast.Del) else loaded).add(node.id)
    return loaded - defined


def _imports_user_module(code: str) -> bool:
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in _USER_MODULES:
            return True
        if isinstance(node, ast.Import) and any(
            a.name.split(".")[0] in _USER_MODULES for a in node.names
        ):
            return True
    return False


SELF_CONTAINED = [
    (where, code)
    for where, code in PYTHON_BLOCKS
    if not _undefined_names(code) and not _imports_user_module(code)
]


def test_self_contained_snippets_are_found() -> None:
    pages = {where.rsplit(":", 1)[0] for where, _ in SELF_CONTAINED}
    assert {"README.md", "docs/getting-started.md", "docs/sqlmodel.md"} <= pages


@pytest.mark.parametrize(("where", "code"), SELF_CONTAINED, ids=[w for w, _ in SELF_CONTAINED])
def test_self_contained_snippet_runs(where: str, code: str, tmp_path: Path) -> None:
    for top in _top_modules(code) & _OPTIONAL_MODULES:
        pytest.importorskip(top)
    script = tmp_path / "snippet.py"
    script.write_text(code, encoding="utf-8")
    env = {**os.environ, "FASTSTUDIO_SECRET_KEY": secrets.token_urlsafe(48)}
    result = subprocess.run(  # the docs' own code, in a temporary directory
        [sys.executable, str(script)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, f"{where}:\n{result.stderr[-2000:]}"


_COMMAND = re.compile(r"\bfaststudio ([a-z]+)\b([^`|#\n]*)")
# Words that follow "faststudio " in the docs without being a command:
# "from faststudio import ...", "pip install faststudio aiosqlite".
_NOT_COMMANDS = {"import", "aiosqlite"}


def test_documented_commands_exist_and_full_invocations_parse() -> None:
    from faststudio.cli import _parser  # noqa: PLC0415

    parser = _parser()
    subparsers = next(a for a in parser._actions if isinstance(a, argparse._SubParsersAction))
    commands = set(subparsers.choices)
    checked = 0
    for path in DOC_FILES:
        for line in path.read_text(encoding="utf-8").splitlines():
            for name, rest in _COMMAND.findall(line):
                if name in _NOT_COMMANDS:
                    continue
                assert name in commands, f"{path.name}: faststudio {name}"
                if "--app" not in rest:
                    continue  # a command named in prose, not an invocation
                invocation = rest.strip().rstrip(".,;:)")
                while "[" in invocation:
                    invocation = re.sub(r"\[[^\[\]]*\]", "", invocation)
                invocation = (
                    invocation.replace("FIELD=VALUE ...", "email=a@example.test")
                    .replace("DAYS", "7")
                    .replace("USERNAME", "admin")
                )
                parser.parse_args([name, *shlex.split(invocation)])
                checked += 1
    assert checked >= 10
