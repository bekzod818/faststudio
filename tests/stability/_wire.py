"""Pins for the CLI, wire names and stored data (ADR-0029 §1.3, §1.5; plan v1.0 §2.1).

Four tables:

- ``cli``: the ``faststudio`` commands, their flags and the exit codes.
- ``wire_names``: environment variables, cookies, headers, browser storage
  keys, the default ``base_url``, the API prefix, ``schema_version`` and the
  root logger name.
- ``contrib_schemas``: the tables of ``contrib.auth``, ``contrib.audit`` and
  ``contrib.sessions`` as their documented defaults declare them.
- ``stored_values``: identity derivation, permission codenames, audit
  ``action`` values and ``changes`` shapes, the upload key format and the
  password hash format.

Of the logger names only the root, ``faststudio``, is pinned: ADR-0030 §4
adds it to ADR-0029 §1.3 because the warnings of §1.7 and §1.8 are delivered
through it. Child names (``faststudio.audit``) and record wording (§1.6) are
not covered; the collector only checks that every logger is a child of the
root, so that a handler on the root sees every record.

Every value is read from the code itself (constants, the argparse parser,
the SQLAlchemy metadata, the real helpers) and rendered in a form that is
identical on every supported Python and dependency version. Where no
constant exists, a source scan stands in, and the collector says so.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import inspect
import io
import re
import string
import types
from collections.abc import Callable, Iterable, Iterator, Mapping
from types import SimpleNamespace
from typing import Any, cast, get_args

from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.schema import CheckConstraint, UniqueConstraint
from starlette.requests import Request

from tests.stability._source import REPO, called_name, modules, parse_set_cookie

FRONTEND_SRC = REPO / "frontend" / "src"

JSON = dict[str, Any]


# --------------------------------------------------------------------------- cli


#: argparse action classes by the behaviour they stand for. A flag whose class
#: is not listed fails the collector, so a new kind is a reviewed change.
_ACTION_KINDS: Mapping[type[argparse.Action], str] = {
    argparse._StoreAction: "store",
    argparse._StoreTrueAction: "store_true",
    argparse._AppendAction: "append",
    argparse._HelpAction: "help",
}


def _argument(action: argparse.Action) -> JSON:
    kind = _ACTION_KINDS.get(type(action))
    if kind is None:
        msg = f"unknown argparse action {type(action).__name__} for {action.dest!r}"
        raise RuntimeError(msg)
    default: object = action.default
    if isinstance(default, list | tuple):
        default = list(cast("list[object]", default))
    converter = action.type
    return {
        "kind": kind,
        "required": bool(action.required),
        "choices": None if action.choices is None else sorted(map(str, action.choices)),
        "nargs": action.nargs,
        "default": default,
        "type": None if converter is None else getattr(converter, "__name__", repr(converter)),
    }


def _arguments(parser: argparse.ArgumentParser) -> JSON:
    """Flags by their option strings; positionals by name, with their position."""
    found: JSON = {}
    position = 0
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            continue
        entry = _argument(action)
        if action.option_strings:
            found[" ".join(action.option_strings)] = entry
        else:
            found[action.dest] = {**entry, "position": position}
            position += 1
    return found


def _subcommands(parser: argparse.ArgumentParser) -> argparse._SubParsersAction[Any]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action
    msg = "the faststudio parser has no subcommands"
    raise RuntimeError(msg)


def _quiet_exit_code(argv: list[str]) -> int:
    """Run `faststudio.cli.main(argv)` with all output swallowed."""
    from faststudio.cli import CliIO, main  # noqa: PLC0415

    def silent(_: str) -> None:
        return None

    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return main(argv, io=CliIO(write=silent, error=silent, is_tty=lambda: False))


def _documented_exit_codes() -> list[int]:
    """The codes the CLI's module docstring lists after ``Exit codes:``."""
    import faststudio.cli  # noqa: PLC0415

    doc = " ".join((faststudio.cli.__doc__ or "").split())
    section = doc.partition("Exit codes:")[2]
    if not section:
        msg = "faststudio.cli no longer documents its exit codes"
        raise RuntimeError(msg)
    return sorted({int(code) for code in re.findall(r"(?:^|, )(\d+) ", section.strip())})


def _missing_optional_member_exit_codes() -> dict[str, int]:
    """The commands that need an optional Protocol member exit 2 without it (§1.1).

    Each command checks its member before it opens a session, so a stand-in
    admin whose sink, store or storage lacks the member reaches the real check.
    """
    from faststudio.cli._commands import (  # noqa: PLC0415
        clear_sessions,
        prune_audit,
        prune_uploads,
    )
    from faststudio.cli._io import CliError, CliIO  # noqa: PLC0415

    def silent(_: str) -> None:
        return None

    cases = {
        "optional_member_missing_pruneaudit": (prune_audit, "_audit_log"),
        "optional_member_missing_clearsessions": (clear_sessions, "_session_store"),
        "optional_member_missing_pruneuploads": (prune_uploads, "_storage"),
    }
    codes: dict[str, int] = {}
    for label, (command, attribute) in cases.items():
        admin = types.SimpleNamespace(**{attribute: object()})  # has none of the members
        args = argparse.Namespace(older_than=30, dry_run=True)
        io = CliIO(write=silent, error=silent, is_tty=lambda: False)
        try:
            asyncio.run(command(admin, args, io))  # type: ignore[arg-type]  # stand-in admin
        except CliError as exc:
            codes[label] = exc.code
        else:
            msg = f"{label}: the command ran without the optional member"
            raise RuntimeError(msg)
    return codes


def _observed_exit_codes() -> JSON:
    """Exit codes produced by the real code paths (no database, no terminal)."""
    from faststudio.cli import _failure  # noqa: PLC0415
    from faststudio.cli._io import CliError, CliIO  # noqa: PLC0415

    def needs_terminal() -> int:
        try:
            CliIO(is_tty=lambda: False).need_terminal("pin")
        except CliError as exc:
            return exc.code
        msg = "need_terminal() accepted a non-terminal"
        raise RuntimeError(msg)

    return {
        **_missing_optional_member_exit_codes(),
        "help": _quiet_exit_code(["--help"]),
        "usage_error_unknown_command": _quiet_exit_code(["no-such-command"]),
        "usage_error_missing_app": _quiet_exit_code(["clearsessions"]),
        "usage_error_app_not_found": _quiet_exit_code(
            ["clearsessions", "--app", "tests_stability_no_such_module:admin"]
        ),
        "usage_error_no_terminal": needs_terminal(),
        "refused_or_failed": CliError("pin").code,
        "aborted_at_prompt": _failure(EOFError())[1],
        "interrupted": _failure(KeyboardInterrupt())[1],
    }


def collect_cli() -> JSON:
    """The ``faststudio`` commands and flags (from the argparse parser) and exit codes.

    ``exit_codes.documented`` is read from ``faststudio.cli.__doc__`` (there is
    no constant); ``exit_codes.observed`` runs the real paths that produce
    each code. Help texts and metavars are CLI output (§1.6) and are left out.
    """
    from faststudio.cli import _parser  # noqa: PLC0415

    parser = _parser()
    commands = _subcommands(parser)
    return {
        "prog": parser.prog,
        "global_arguments": _arguments(parser),
        "command_required": bool(commands.required),
        "commands": {name: _arguments(sub) for name, sub in commands.choices.items()},
        "exit_codes": {
            "documented": _documented_exit_codes(),
            "observed": _observed_exit_codes(),
        },
    }


# -------------------------------------------------------------------- wire_names


def _module_constants(tree: ast.Module) -> dict[str, str]:
    """Module-level ``NAME = "text"`` (annotated or not)."""
    found: dict[str, str] = {}
    for node in tree.body:
        targets: list[ast.expr] = []
        value: ast.expr | None = None
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign):
            targets, value = [node.target], node.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            for target in targets:
                if isinstance(target, ast.Name):
                    found[target.id] = value.value
    return found


def _is_environ(node: ast.expr) -> bool:
    if isinstance(node, ast.Attribute):
        return node.attr == "environ" and isinstance(node.value, ast.Name) and node.value.id == "os"
    return isinstance(node, ast.Name) and node.id == "environ"


def _environment_reads(tree: ast.Module) -> Iterator[ast.expr]:
    """The name argument of each ``os.environ[...]``, ``os.environ.get()``, ``os.getenv()``."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and _is_environ(node.value):
            yield node.slice
        elif isinstance(node, ast.Call) and node.args:
            func = node.func
            on_environ = isinstance(func, ast.Attribute) and _is_environ(func.value)
            getenv = (
                isinstance(func, ast.Attribute)
                and func.attr == "getenv"
                and isinstance(func.value, ast.Name)
                and func.value.id == "os"
            ) or (isinstance(func, ast.Name) and func.id == "getenv")
            if on_environ or getenv:
                yield node.args[0]


def environment_variables() -> dict[str, list[str]]:
    """Every environment variable ``src/faststudio`` reads, with the reading modules.

    A source scan: reads are calls, not a registry, so there is nothing to
    import. A read whose name is not a literal or a module constant fails the
    collector instead of going unpinned.
    """
    found: dict[str, set[str]] = {}
    for module, tree in modules():
        constants = _module_constants(tree)
        for argument in _environment_reads(tree):
            if isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                name = argument.value
            elif isinstance(argument, ast.Name) and argument.id in constants:
                name = constants[argument.id]
            else:
                msg = f"{module}: cannot resolve the environment variable {ast.unparse(argument)}"
                raise RuntimeError(msg)
            found.setdefault(name, set()).add(module)
    return {name: sorted(modules) for name, modules in found.items()}


def _cookie_attributes(header: str) -> JSON:
    """A ``Set-Cookie`` value without its (opaque) value: attribute names and flags."""
    parsed = parse_set_cookie(header).attributes
    return {
        "same_site": parsed.get("samesite"),
        "http_only": parsed.get("httponly", False),
        "secure": parsed.get("secure", False),
        "persistent": "max-age" in parsed,
        "path": parsed.get("path"),
    }


def _cookie_path_rule() -> JSON:
    """`admin_cookie_path` for the scopes FastStudio sees, by example."""
    from faststudio._spa import ADMIN_ROOT_KEY, admin_cookie_path  # noqa: PLC0415

    return {
        "mounted at /admin": admin_cookie_path({ADMIN_ROOT_KEY: "/admin", "root_path": "/admin"}),
        "mounted at /admin behind a /proxy prefix": admin_cookie_path(
            {ADMIN_ROOT_KEY: "/proxy/admin", "root_path": "/proxy/admin"}
        ),
        "nested route under the admin": admin_cookie_path(
            {ADMIN_ROOT_KEY: "/admin", "root_path": "/admin/api"}
        ),
        "no admin root recorded": admin_cookie_path({"root_path": "/admin"}),
        "empty root": admin_cookie_path({"root_path": ""}),
    }


def _cookies() -> JSON:
    from faststudio.admin import Admin  # noqa: PLC0415
    from faststudio.auth.cookies import (  # noqa: PLC0415
        csrf_cookie,
        expired_session_cookie,
        session_cookie,
    )
    from faststudio.auth.csrf import CSRF_COOKIE  # noqa: PLC0415
    from faststudio.auth.session import SESSION_COOKIE  # noqa: PLC0415

    secure_default = inspect.signature(Admin).parameters["secure_cookies"].default
    path = "/admin"

    def built(header: str, name: str) -> JSON:
        if not header.startswith(f"{name}="):
            msg = f"cookie header does not set {name}"
            raise RuntimeError(msg)
        return _cookie_attributes(header)

    return {
        "secure_default": secure_default,
        "path_rule": _cookie_path_rule(),
        SESSION_COOKIE: {
            "set": built(
                session_cookie("v", path=path, max_age=60, secure=secure_default), SESSION_COOKIE
            ),
            "cleared": built(
                expired_session_cookie(path=path, secure=secure_default), SESSION_COOKIE
            ),
        },
        CSRF_COOKIE: {
            "set": built(csrf_cookie("v", path=path, secure=secure_default), CSRF_COOKIE),
        },
    }


def _headers() -> JSON:
    """FastStudio's own request headers (the standard security headers are HTTP pins)."""
    from faststudio.api.uploads import FILENAME_HEADER  # noqa: PLC0415
    from faststudio.auth.csrf import CSRF_HEADER  # noqa: PLC0415

    return {
        "csrf": {"name": CSRF_HEADER, "source": "faststudio.auth.csrf.CSRF_HEADER"},
        "upload_filename": {
            "name": FILENAME_HEADER,
            "source": "faststudio.api.uploads.FILENAME_HEADER",
        },
    }


_TS_CONSTANT = re.compile(r"""export\s+const\s+([A-Z][A-Z0-9_]*)\s*=\s*(["'`])([^"'`$]*)\2""")
_TS_LITERAL = re.compile(r"""(["'`])(faststudio:[^"'`$]*)\1""")
#: A template literal starting with ``faststudio:`` that interpolates: a key family.
_TS_TEMPLATE_KEY = re.compile(r"`faststudio:[^`]*\$\{")
#: ``<anything>.getItem(``, ``?.setItem(``, ``.removeItem(``: the key is the first argument.
_STORAGE_CALL = re.compile(r"(?:\?\.|\.)\s*(?:getItem|setItem|removeItem)\s*\(\s*([^,)]*)")
_IDENTIFIER = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")


def _frontend_files() -> Iterator[tuple[str, str]]:
    for path in sorted(FRONTEND_SRC.rglob("*")):
        if path.suffix not in {".ts", ".tsx"} or ".test." in path.name:
            continue
        relative = path.relative_to(REPO).as_posix()
        if relative.startswith("frontend/src/test/"):
            continue
        yield relative, path.read_text(encoding="utf-8")


def scan_spa(files: Iterable[tuple[str, str]]) -> JSON:
    """Scan SPA sources (``(path, text)`` pairs) for storage keys and wire constants.

    - ``storage_keys``: every ``"faststudio:..."`` string literal, with the
      exported constant that holds it (``file#NAME``) or ``file`` alone;
    - ``constants``: the exported constants holding a cookie or header name
      (``faststudio_...`` or ``X-FastStudio-...``), to compare with the server.

    Raises `RuntimeError`, so nothing escapes the pin, for a ``faststudio:``
    template literal that interpolates (``${...}``), and for a
    ``getItem``/``setItem``/``removeItem`` call whose key is neither a pinned
    ``faststudio:`` literal nor an exported constant holding one.
    """
    sources = list(files)
    storage: dict[str, set[str]] = {}
    constants: JSON = {}
    key_constants: set[str] = set()
    for relative, text in sources:
        if _TS_TEMPLATE_KEY.search(text):
            msg = f"{relative}: a faststudio: storage key built from a template cannot be pinned"
            raise RuntimeError(msg)
        named = {value: name for name, _, value in _TS_CONSTANT.findall(text)}
        for _, value in _TS_LITERAL.findall(text):
            source = f"{relative}#{named[value]}" if value in named else relative
            storage.setdefault(value, set()).add(source)
            if value in named:
                key_constants.add(named[value])
        for value, name in named.items():
            if value.startswith(("faststudio_", "X-FastStudio-")):
                constants[f"{relative}#{name}"] = value
    for relative, text in sources:
        for argument in _STORAGE_CALL.findall(text):
            key = argument.strip()
            literal = _TS_LITERAL.fullmatch(key)
            pinned = (literal is not None and literal.group(2) in storage) or (
                _IDENTIFIER.fullmatch(key) is not None and key in key_constants
            )
            if not pinned:
                msg = f"{relative}: browser storage key {key!r} is not a pinned faststudio: key"
                raise RuntimeError(msg)
    return {
        "storage_keys": {key: sorted(found) for key, found in storage.items()},
        "constants": constants,
    }


def spa_wire_names() -> JSON:
    """Wire names in the SPA's source (it is not importable from Python).

    A source scan of ``frontend/src``, tests excluded; see `scan_spa`.
    """
    return scan_spa(_frontend_files())


def _logger_name(node: ast.Call) -> str | None:
    """The name argument of ``logging.getLogger(...)`` or ``getLogger(...)``; else None."""
    func = node.func
    getlogger = (isinstance(func, ast.Name) and func.id == "getLogger") or (
        isinstance(func, ast.Attribute)
        and func.attr == "getLogger"
        and isinstance(func.value, ast.Name)
        and func.value.id == "logging"
    )
    if not getlogger:
        return None
    argument = node.args[0] if node.args else None
    if not (isinstance(argument, ast.Constant) and isinstance(argument.value, str)):
        shown = ast.unparse(argument) if argument is not None else "no name"
        msg = f"cannot resolve the logger name {shown}"
        raise RuntimeError(msg)
    return argument.value


def root_logger(trees: Iterable[tuple[str, ast.Module]]) -> str:
    """The one root logger name FastStudio logs under (ADR-0030 §4).

    A source scan of every ``getLogger`` call. Each name must be a literal, and
    all of them the root or one of its children: a logger outside the root
    would bypass a host's handler on it, and two roots would leave nothing to
    pin. Raises `RuntimeError` otherwise.
    """
    names: dict[str, set[str]] = {}
    for module, tree in trees:
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                try:
                    name = _logger_name(node)
                except RuntimeError as exc:
                    msg = f"{module}: {exc}"
                    raise RuntimeError(msg) from None
                if name is not None:
                    names.setdefault(name.split(".", 1)[0], set()).add(module)
    if len(names) != 1:
        found = {root: sorted(where) for root, where in sorted(names.items())}
        msg = f"expected one root logger, found {found}"
        raise RuntimeError(msg)
    (root,) = names
    return root


def collect_wire_names() -> JSON:
    """Names a deployment, a proxy or a browser sees (ADR-0029 §1.3).

    Cookie values are opaque (§1.3) and not pinned, only names and attributes.
    """
    from faststudio.admin import Admin  # noqa: PLC0415
    from faststudio.api._paths import API_PREFIX as ROUTES_API_PREFIX  # noqa: PLC0415
    from faststudio.config import API_PREFIX  # noqa: PLC0415
    from faststudio.schemas.contract import SCHEMA_VERSION  # noqa: PLC0415
    from faststudio.security.secret import SECRET_ENV_VAR  # noqa: PLC0415

    return {
        "environment_variables": {
            "secret_key": SECRET_ENV_VAR,
            "read_by_the_package": environment_variables(),
        },
        "cookies": _cookies(),
        "headers": _headers(),
        "spa": spa_wire_names(),
        "base_url_default": inspect.signature(Admin).parameters["base_url"].default,
        "api_prefix": {
            "faststudio.config.API_PREFIX": API_PREFIX,
            "faststudio.api._paths.API_PREFIX": ROUTES_API_PREFIX,
        },
        "schema_version": SCHEMA_VERSION,
        "logger": root_logger(modules()),
    }


# --------------------------------------------------------------- contrib_schemas

#: Type attributes that change the stored data; rendered only when the type has them.
_TYPE_ATTRIBUTES = ("length", "precision", "scale", "timezone", "collation")


def _type(column: Column[Any]) -> JSON:
    """The generic SQLAlchemy type class and its storage attributes (never `repr`)."""
    column_type = column.type
    rendered: JSON = {"class": type(column_type).__name__}
    for attribute in _TYPE_ATTRIBUTES:
        value = getattr(column_type, attribute, None)
        if value is not None:
            rendered[attribute] = value
    return rendered


def _default(column: Column[Any]) -> JSON | None:
    default = column.default
    if default is None:
        return None
    if getattr(default, "is_scalar", False):
        value = cast("Any", default).arg
        return {"kind": "scalar", "value": value}
    if getattr(default, "is_callable", False):
        return {"kind": "callable"}
    return {"kind": type(default).__name__}


def _server_default(column: Column[Any]) -> str | None:
    server_default = column.server_default
    if server_default is None:
        return None
    arg = getattr(server_default, "arg", server_default)
    return str(getattr(arg, "text", arg))


def _name(value: object) -> str | None:
    """A constraint or index name, or None while it is unnamed (conventions apply later)."""
    return str(value) if isinstance(value, str) else None


def _column(column: Column[Any]) -> JSON:
    return {
        "type": _type(column),
        "nullable": bool(column.nullable),
        "primary_key": bool(column.primary_key),
        "unique": bool(column.unique),
        "index": bool(column.index),
        "server_default": _server_default(column),
        "default": _default(column),
        "onupdate": column.onupdate is not None,
    }


def _table(table: Table) -> JSON:
    return {
        "columns": {column.name: _column(column) for column in table.columns},
        "primary_key": [column.name for column in table.primary_key.columns],
        "indexes": sorted(
            (
                {
                    "name": _name(index.name),
                    "columns": [column.name for column in index.columns],
                    "unique": bool(index.unique),
                }
                for index in table.indexes
            ),
            key=lambda entry: (entry["columns"], entry["name"] or ""),
        ),
        "unique_constraints": sorted(
            (
                {"name": _name(constraint.name), "columns": [c.name for c in constraint.columns]}
                for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
            ),
            key=lambda entry: (entry["columns"], entry["name"] or ""),
        ),
        "foreign_keys": sorted(
            (
                {
                    "column": key.parent.name,
                    "target": key.target_fullname,
                    "ondelete": key.ondelete,
                    "onupdate": key.onupdate,
                }
                for key in table.foreign_keys
            ),
            key=lambda entry: (entry["column"], entry["target"]),
        ),
        "check_constraints": sorted(
            (
                {"name": _name(constraint.name), "sql": str(constraint.sqltext)}
                for constraint in table.constraints
                if isinstance(constraint, CheckConstraint)
            ),
            key=lambda entry: (entry["sql"], entry["name"] or ""),
        ),
    }


def _mapped(cls: type[Any]) -> JSON:
    mapper = sa_inspect(cls)
    return {
        "class": cls.__name__,
        "table": mapper.local_table.name,
        "attributes": {
            attribute.key: ", ".join(column.name for column in attribute.columns)
            for attribute in mapper.column_attrs
        },
    }


def collect_contrib_schemas() -> JSON:
    """The ``contrib`` tables declared the documented way, on a fresh base (§1.5).

    ``AuthModels(Base)``, ``AuditModels(Base)`` and ``SessionModels(Base)`` with
    their default table names, as docs/auth.md shows. Mapped attribute names
    are listed where a class maps the table (``key`` is stored as
    ``record_key``).
    """
    from faststudio.contrib.audit import AuditModels  # noqa: PLC0415
    from faststudio.contrib.auth import AuthModels  # noqa: PLC0415
    from faststudio.contrib.sessions import SessionModels  # noqa: PLC0415

    class Base(DeclarativeBase):
        pass

    auth = AuthModels(Base)
    audit = AuditModels(Base)
    sessions = SessionModels(Base)
    return {
        "tables": {name: _table(table) for name, table in Base.metadata.tables.items()},
        "mapped_classes": {
            "contrib.auth": {
                "user": _mapped(auth.user),
                "group": _mapped(auth.group),
                "permission": _mapped(auth.permission),
                "user_groups": auth.user_groups.name,
                "user_permissions": auth.user_permissions.name,
                "group_permissions": auth.group_permissions.name,
            },
            "contrib.audit": {"event": _mapped(audit.event)},
            "contrib.sessions": {"session": _mapped(sessions.session)},
        },
    }


# ----------------------------------------------------------------- stored_values

_SAMPLE_VALUE = "pin"


def _identity_samples() -> JSON:
    """The identity `resolve_model_admin` derives for sample models (ADR-0029 §1.5).

    The identity is the mapped table's name (not the class name), unless the
    ModelAdmin sets ``identity``. Each sample has its own base, so the samples
    cannot collide; an invalid identity is recorded as the error class name.
    """
    from faststudio.model_admin import ModelAdmin  # noqa: PLC0415
    from faststudio.registry import resolve_model_admin  # noqa: PLC0415

    class Base(DeclarativeBase):
        pass

    def table_model(class_name: str, table: str, **table_kw: Any) -> type[Any]:
        namespace: dict[str, Any] = {
            "__tablename__": table,
            "id": mapped_column(Integer, primary_key=True),
        }
        if table_kw:
            namespace["__table_args__"] = table_kw
        return type(class_name, (Base,), namespace)

    class Person(Base):
        __tablename__ = "people"
        id: Mapped[int] = mapped_column(primary_key=True)
        kind: Mapped[str] = mapped_column(String(20))
        __mapper_args__ = {"polymorphic_on": "kind", "polymorphic_identity": "person"}  # noqa: RUF012

    class Employee(Person):
        __tablename__ = "employee"
        id: Mapped[int] = mapped_column(ForeignKey("people.id"), primary_key=True)
        __mapper_args__ = {"polymorphic_identity": "employee"}  # noqa: RUF012

    class Manager(Person):  # single-table inheritance: no table of its own
        __mapper_args__ = {"polymorphic_identity": "manager"}  # noqa: RUF012

    samples: list[tuple[str, type[Any], str | None]] = [
        ("snake_case table", table_model("BlogPost", "blog_post"), None),
        ("plural table", table_model("Article", "articles"), None),
        ("acronym class", table_model("HTTPRequestLog", "http_request_log"), None),
        ("class with digits", table_model("Order2", "order2"), None),
        ("already-plural class", table_model("Categories", "categories"), None),
        ("hyphenated table", table_model("AuditLog", "audit-log"), None),
        ("schema-qualified table", table_model("Invoice", "invoice", schema="billing"), None),
        ("CamelCase table", table_model("S3Bucket", "S3Bucket"), None),
        ("table starting with _", table_model("Hidden", "_hidden"), None),
        ("64-character table", table_model("Long64", "t" * 64), None),
        ("65-character table", table_model("Long65", "t" * 65), None),
        ("explicit identity", table_model("Widget", "widget_table"), "widgets"),
        ("joined-inheritance subclass", Employee, None),
        ("single-table-inheritance subclass", Manager, None),
    ]
    found: JSON = {}
    for label, model, identity in samples:
        admin_class = type(
            f"{model.__name__}Admin",
            (ModelAdmin,),
            {} if identity is None else {"identity": identity},
            model=model,
        )
        try:
            registered = resolve_model_admin(admin_class, max_page_size=100)
        except Exception as exc:
            outcome: str = f"error: {type(exc).__name__}"
        else:
            outcome = registered.identity
        table = sa_inspect(model).local_table
        found[label] = {
            "class": model.__name__,
            "table": table.fullname,
            "explicit_identity": identity,
            "identity": outcome,
        }
    return found


class _Base(DeclarativeBase):
    pass


_note_tags = Table(
    "pin_note_tags",
    _Base.metadata,
    Column("note_id", ForeignKey("pin_notes.id"), primary_key=True),
    Column("tag_id", ForeignKey("pin_tags.id"), primary_key=True),
)


class _Tag(_Base):
    __tablename__ = "pin_tags"
    id: Mapped[int] = mapped_column(primary_key=True)


class _Note(_Base):
    __tablename__ = "pin_notes"
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(100))
    internal: Mapped[str] = mapped_column(String(100))
    attachment: Mapped[str | None] = mapped_column(String(133))
    tags: Mapped[list[_Tag]] = relationship(secondary=_note_tags)


def _sample_admin() -> type[Any]:
    from faststudio.actions import action  # noqa: PLC0415
    from faststudio.model_admin import ModelAdmin  # noqa: PLC0415
    from faststudio.storage import Upload  # noqa: PLC0415

    @action(label="Publish", permission="publish")
    async def publish(request: Request, objects: list[Any]) -> None:
        del request, objects

    @action(label="Touch", permission="edit")
    async def touch(request: Request, objects: list[Any]) -> None:
        del request, objects

    return type(
        "NoteAdmin",
        (ModelAdmin,),
        {
            "can_export": True,
            "extra_permissions": {"publish": "Can publish notes", "archive": ""},
            "actions": [publish, touch, "delete_selected"],
            "audit_redact": ["internal"],
            "uploads": {"attachment": Upload()},
            "many_to_many": ["tags"],
        },
        model=_Note,
    )


def _permissions() -> JSON:
    """Codenames and stored permission names of a sample model, via the real registry."""
    from faststudio.api._permission_sync import expected_permissions  # noqa: PLC0415
    from faststudio.auth.capabilities import ACTIONS, holds  # noqa: PLC0415
    from faststudio.registry import EXPORT_PERMISSION, Registry, resolve_model_admin  # noqa: PLC0415

    registry = Registry()
    registered = resolve_model_admin(_sample_admin(), max_page_size=100)
    registry.add(registered)
    identity = registered.identity
    keys = [*ACTIONS, *registered.extra_permissions]
    return {
        "builtin_actions": list(ACTIONS),
        "export_key": EXPORT_PERMISSION,
        "sample_identity": identity,
        "codenames": registry.codenames(),
        "stored_names": expected_permissions(registry),
        "custom_actions": {
            name: {"permission": found.permission, "codename": f"{identity}.{found.permission}"}
            for name, found in registered.actions.items()
        },
        "granted_by": {
            f"{identity}.{wanted}": sorted(
                f"{identity}.{held}"
                for held in keys
                if holds(frozenset({f"{identity}.{held}"}), f"{identity}.{wanted}")
            )
            for wanted in keys
        },
    }


# ---- audit


#: The helpers emitting audit events, and where their `action` argument is.
_EMITTERS: Mapping[str, tuple[int, str]] = {
    "http_event": (2, "action"),
    "cli_event": (0, "command"),
    "_record": (2, "command"),
}


def _argument_of(node: ast.Call, index: int | None, keyword: str) -> ast.expr | None:
    """The argument passed as `keyword`, or positionally at `index` (None: keyword-only)."""
    for item in node.keywords:
        if item.arg == keyword:
            return item.value
    if index is None or len(node.args) <= index:
        return None
    return node.args[index]


def _template(node: ast.expr) -> str:
    """A literal or an f-string, with each placeholder as ``<name>``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts: list[str] = []
        for value in node.values:
            if isinstance(value, ast.Constant):
                parts.append(str(value.value))
            else:
                inner = cast("ast.FormattedValue", value).value
                name = inner.attr if isinstance(inner, ast.Attribute) else ast.unparse(inner)
                parts.append(f"<{name}>")
        return "".join(parts)
    msg = f"audit action is not a literal: {ast.unparse(node)}"
    raise RuntimeError(msg)


def _assignments(function: ast.AST, name: str) -> list[ast.expr]:
    return [
        node.value
        for node in ast.walk(function)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and node.value is not None
        and any(
            isinstance(target, ast.Name) and target.id == name
            for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        )
    ]


def _changes_shape(node: ast.expr | None, function: ast.AST) -> list[str]:
    """``changes`` keys: literal keys, and ``**helper(...)`` spreads as ``**helper``."""
    if node is None:
        return []
    if isinstance(node, ast.Name):
        shapes = [_changes_shape(value, function) for value in _assignments(function, node.id)]
        if not shapes:
            msg = f"cannot resolve changes={node.id}"
            raise RuntimeError(msg)
        return sorted({key for shape in shapes for key in shape})
    if isinstance(node, ast.Dict):
        keys: list[str] = []
        for key, value in zip(node.keys, node.values, strict=True):
            if key is None:
                helper = called_name(value) if isinstance(value, ast.Call) else None
                keys.append(f"**{helper}")
            elif isinstance(key, ast.Constant):
                keys.append(str(key.value))
            else:
                msg = f"changes key is not a literal: {ast.unparse(key)}"
                raise RuntimeError(msg)
        return sorted(keys)
    msg = f"cannot resolve changes={ast.unparse(node)}"
    raise RuntimeError(msg)


def _effects(node: ast.expr | None, function: ast.AST) -> list[str | None]:
    """The literal values `effect` can take at a call site (None when absent)."""
    if node is None:
        return [None]
    if isinstance(node, ast.Name):
        values = _assignments(function, node.id)
        return sorted(
            {e for value in values for e in _effects(value, function)},
            key=lambda e: (e is not None, e or ""),
        )
    constants = [n.value for n in ast.walk(node) if isinstance(n, ast.Constant)]
    return sorted(
        {c for c in constants if c is None or isinstance(c, str)},
        key=lambda e: (e is not None, e or ""),
    )


def _functions(tree: ast.Module) -> Iterator[ast.FunctionDef | ast.AsyncFunctionDef]:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield node


#: Where `AuditEvent` may be constructed: the emitters `audit_actions` scans.
_EVENT_BUILDERS: frozenset[tuple[str, str]] = frozenset(
    {("faststudio.api._audit", "http_event"), ("faststudio.api._audit", "cli_event")}
)
#: The modules that may use `AuditEvent` at run time: where it is defined and built.
_EVENT_MODULES = frozenset({"faststudio.audit", "faststudio.api._audit"})
_EVENT = "AuditEvent"


def _event_names(tree: ast.Module) -> frozenset[str]:
    """The names a module binds to `AuditEvent`: its class, imports and aliases of it."""
    names = (
        {_EVENT}
        if any(isinstance(n, ast.ClassDef) and n.name == _EVENT for n in tree.body)
        else set()
    )
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names |= {a.asname or a.name for a in node.names if a.name == _EVENT}
    for _ in range(2):  # `Event = AuditEvent`, and an alias of that alias
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and _is_event(node.value, names):
                names |= {t.id for t in node.targets if isinstance(t, ast.Name)}
    return frozenset(names)


def _is_event(node: ast.AST, names: frozenset[str] | set[str]) -> bool:
    """`AuditEvent`, an alias of it, or ``<anything>.AuditEvent``."""
    return (isinstance(node, ast.Name) and node.id in names) or (
        isinstance(node, ast.Attribute) and node.attr == _EVENT
    )


def _names_event(node: ast.AST, names: frozenset[str] | set[str]) -> bool:
    """`_is_event`, or a string annotation that mentions the class (``"AuditEvent"``)."""
    return _is_event(node, names) or (
        isinstance(node, ast.Constant) and isinstance(node.value, str) and _EVENT in node.value
    )


def _event_constructions(
    node: ast.AST, function: str, names: frozenset[str] = frozenset({_EVENT})
) -> Iterator[str]:
    """The enclosing function (``<module>`` at top level) of each ``AuditEvent(...)`` call.

    `names` are the module's aliases of the class (`_event_names`).
    """
    for child in ast.iter_child_nodes(node):
        inside = function
        if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
            inside = child.name
        elif isinstance(child, ast.Call) and _is_event(child.func, names):
            yield function
        yield from _event_constructions(child, inside, names)


def _annotation_ids(tree: ast.Module) -> set[int]:
    """Every node inside an annotation (parameters, returns, annotated assignments)."""
    roots: list[ast.expr | None] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = node.args
            every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            every += [a for a in (arguments.vararg, arguments.kwarg) if a is not None]
            roots += [a.annotation for a in every]
            roots.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            roots.append(node.annotation)
    return {id(n) for root in roots if root is not None for n in ast.walk(root)}


def _type_checking_ids(tree: ast.Module) -> set[int]:
    """Every node under ``if TYPE_CHECKING:`` (imports for annotations only)."""
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.If) and (
            (isinstance(node.test, ast.Name) and node.test.id == "TYPE_CHECKING")
            or (isinstance(node.test, ast.Attribute) and node.test.attr == "TYPE_CHECKING")
        ):
            found |= {id(n) for statement in node.body for n in ast.walk(statement)}
    return found


def _replace_calls(tree: ast.Module) -> Iterator[tuple[str, ast.Call]]:
    """``dataclasses.replace``/``copy.replace``/``__replace__`` calls in functions about events.

    A function is about events when an annotation of it names `AuditEvent`:
    a copy with another ``action`` would skip the emitters as a constructor
    call would.
    """
    replace = {
        a.asname or a.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module in {"dataclasses", "copy"}
        for a in node.names
        if a.name == "replace"
    }
    names = _event_names(tree) | {_EVENT}
    for function in ast.walk(tree):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        arguments = function.args
        annotations = [
            a.annotation
            for a in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs)
            if a.annotation is not None
        ]
        annotations += [function.returns] if function.returns is not None else []
        if not any(_names_event(n, names) for a in annotations for n in ast.walk(a)):
            continue
        for node in ast.walk(function):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            if (
                (isinstance(func, ast.Name) and func.id in replace)
                or (isinstance(func, ast.Attribute) and func.attr == "__replace__")
                or (
                    isinstance(func, ast.Attribute)
                    and func.attr == "replace"
                    and isinstance(func.value, ast.Name)
                    and func.value.id in {"dataclasses", "copy"}
                )
            ):
                yield function.name, node


def audit_event_misuse(module: str, tree: ast.Module) -> list[str]:
    """Where `module` builds or copies an `AuditEvent` outside the scanned emitters.

    - Everywhere: a constructor call (through any alias, or ``x.AuditEvent``)
      outside `_EVENT_BUILDERS`.
    - Outside ``faststudio.audit`` and ``faststudio.api._audit``: any other
      run-time reference to the class (an import outside ``if
      TYPE_CHECKING:``, a name or attribute outside annotations, the string
      ``"AuditEvent"``); annotations are allowed.
    - Everywhere but the emitters: ``dataclasses.replace`` and the like in a
      function whose annotations name `AuditEvent`.
    """
    names = _event_names(tree) | {_EVENT}
    found = [
        f"{module}:{function}"
        for function in _event_constructions(tree, "<module>", names)
        if (module, function) not in _EVENT_BUILDERS
    ]
    if module not in _EVENT_MODULES:
        called = {id(n.func) for n in ast.walk(tree) if isinstance(n, ast.Call)}
        skipped = _annotation_ids(tree) | _type_checking_ids(tree) | called
        for node in ast.walk(tree):
            if id(node) in skipped:
                continue
            line = getattr(node, "lineno", 0)
            if isinstance(node, ast.ImportFrom) and any(a.name == _EVENT for a in node.names):
                found.append(f"{module}:{line} imports AuditEvent")
            elif _is_event(node, names) and not isinstance(getattr(node, "ctx", None), ast.Store):
                found.append(f"{module}:{line} uses AuditEvent")
            elif isinstance(node, ast.Constant) and node.value == _EVENT:
                found.append(f"{module}:{line} names AuditEvent")
    found += [
        f"{module}:{function} copies an AuditEvent"
        for function, _ in _replace_calls(tree)
        if (module, function) not in _EVENT_BUILDERS
    ]
    return found


def check_audit_event_constructions(modules: Iterable[tuple[str, ast.Module]]) -> None:
    """Fail when an `AuditEvent` is built outside the emitters `audit_actions` scans.

    An event built anywhere else would carry an `action` no pin sees; see
    `audit_event_misuse` for what counts (M67 final review, nit 20).
    """
    stray = sorted(f for module, tree in modules for f in audit_event_misuse(module, tree))
    if stray:
        msg = f"AuditEvent built outside the scanned emitters: {', '.join(stray)}"
        raise RuntimeError(msg)


def audit_actions() -> JSON:
    """Every audit ``action`` FastStudio emits, with its source, effects and ``changes`` keys.

    A source scan of the calls to ``http_event``, ``cli_event`` and the CLI's
    ``_record`` (actions are literals at the call sites; there is no
    constant). CLI command names go through the real ``cli_event`` to get
    their stored form. ``**helper`` in ``changes`` names a field-level shape
    pinned under ``field_changes``.
    """
    from faststudio.api._audit import cli_event  # noqa: PLC0415

    check_audit_event_constructions(modules())
    found: dict[str, dict[str, set[Any]]] = {}
    for module, tree in modules():
        for function in _functions(tree):
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                callee = called_name(node)
                if callee is None or callee not in _EMITTERS or function.name in _EMITTERS:
                    continue
                if callee == "_record" and module != "faststudio.cli._commands":
                    continue
                index, keyword = _EMITTERS[callee]
                argument = _argument_of(node, index, keyword)
                if argument is None:
                    msg = f"{module}: {callee}() without an action"
                    raise RuntimeError(msg)
                if callee == "http_event":
                    value, source = _template(argument), "http"
                else:
                    value, source = cli_event(_template(argument)).action, "cli"
                entry = found.setdefault(
                    value, {"source": set(), "effect": set(), "changes": set(), "emitted_by": set()}
                )
                entry["source"].add(source)
                entry["effect"].update(_effects(_argument_of(node, None, "effect"), function))
                entry["changes"].update(
                    _changes_shape(_argument_of(node, None, "changes"), function)
                )
                entry["emitted_by"].add(module)
    return {
        action: {
            "source": sorted(entry["source"]),
            "effect": sorted(entry["effect"], key=lambda e: (e is not None, e or "")),
            "changes": sorted(entry["changes"]),
            "emitted_by": sorted(entry["emitted_by"]),
        }
        for action, entry in found.items()
    }


def _audit_request() -> Request:
    """A request whose admin context has no account guard (only `link_changes` needs it)."""
    from fastapi import FastAPI  # noqa: PLC0415

    app = FastAPI()
    app.state.faststudio = SimpleNamespace(capabilities=SimpleNamespace(account_guard=None))
    return Request({"type": "http", "app": app, "headers": []})


def field_changes() -> JSON:
    """The ``changes`` shapes the real audit helpers build for a sample model.

    ``internal`` is in ``audit_redact``; ``attachment`` is an upload field whose
    stored key is replaced by one with the same file name (still recorded);
    ``tags`` is a many-to-many field. Snapshots come from `_audit.snapshot`,
    the entry point the write routes call; it only runs code inside the
    session (`run_sync`), so an unbound `AsyncSession` and transient objects do.
    """
    from faststudio.api import _audit  # noqa: PLC0415
    from faststudio.registry import resolve_model_admin  # noqa: PLC0415

    registered = resolve_model_admin(_sample_admin(), max_page_size=100)
    request = _audit_request()
    old_key, new_key = f"{'a' * 32}/report.pdf", f"{'b' * 32}/report.pdf"

    async def snapshots() -> tuple[_audit.Snapshot, _audit.Snapshot]:
        async with AsyncSession() as session:
            before = await _audit.snapshot(
                session,
                request,
                registered,
                _Note(id=1, title="old", internal=_SAMPLE_VALUE, attachment=old_key),
            )
            after = await _audit.snapshot(
                session,
                request,
                registered,
                _Note(id=1, title="new", internal=_SAMPLE_VALUE + "2", attachment=new_key),
            )
        return before, after

    before, after = asyncio.run(snapshots())
    return {
        "created": _audit.created(after),
        "diff": _audit.diff(before, after),
        "deleted": _audit.deleted(before),
        "link_changes": _audit.link_changes(request, registered, {"tags": [1, 2]}, {"tags": [3]}),
        "link_changes_too_many": _audit.link_changes(request, registered, {"tags": None}, {}),
        "capped": _audit.capped({"title": ["x" * (_audit.MAX_CHANGES_BYTES + 1), "short"]}),
    }


def collect_audit() -> JSON:
    from faststudio.api import _audit  # noqa: PLC0415
    from faststudio.audit import REDACTED, TRUNCATED, Effect, Source  # noqa: PLC0415

    return {
        "actions": audit_actions(),
        "sources": list(get_args(Source)),
        "effects": list(get_args(Effect)),
        "markers": {
            "redacted": REDACTED,
            "truncated": TRUNCATED,
            "anonymous": _audit.ANONYMOUS,
            "unknown": _audit.UNKNOWN,
        },
        "field_changes": field_changes(),
        "max_changes_bytes": _audit.MAX_CHANGES_BYTES,
        "record_keys": {
            "integer key": _audit._event_key("42"),
            "composite key (int, str with , / %)": _audit._event_key((7, "a,b/c%")),
        },
    }


# ---- uploads and passwords

_HEX32 = re.compile(r"[0-9a-f]{32}")
_UPLOAD_NAMES = (
    "photo.png",
    "Report 2026.PDF",
    "../../etc/passwd",
    "C:\\Users\\ann\\cv.docx",
    "Отчёт.xlsx",
    "naïve café.jpg",
    ".htaccess",
    "archive.tar.gz",
    "CON.txt",
    "trailing.",
    "",
    "x" * 120 + ".jpeg",
)


def upload_keys() -> JSON:
    """`new_key` (the code path of every upload) with its random part masked.

    The random part is checked to be 32 lowercase hex characters, then shown
    as ``<32 hex>``.
    """
    from faststudio._files import KEY_PATTERN, MAX_KEY_LENGTH, is_key, new_key  # noqa: PLC0415

    samples: JSON = {}
    for name in _UPLOAD_NAMES:
        key = new_key(name)
        random_part, separator, stored_name = key.partition("/")
        if not (separator and _HEX32.fullmatch(random_part) and is_key(key)):
            msg = f"unexpected upload key shape for {name!r}"
            raise RuntimeError(msg)
        samples[name] = f"<32 hex>/{stored_name}"
    return {
        "pattern": KEY_PATTERN.pattern,
        "max_length": MAX_KEY_LENGTH,
        "random_part": {
            "length": 32,
            "alphabet": "".join(sorted(set(string.hexdigits.lower()))),
        },
        "separator": "/",
        "samples": samples,
    }


def password_hashes() -> JSON:
    """The stored hash format; parameters may change (§1.5), so only the scheme is pinned."""
    from faststudio.auth.passwords import hash_password, is_password_hash  # noqa: PLC0415
    from faststudio.contrib.auth.models import unusable_password  # noqa: PLC0415

    stored = hash_password(_SAMPLE_VALUE)
    _, identifier, version, parameters, *rest = stored.split("$")
    unusable = unusable_password()
    return {
        "identifier": identifier,
        "version": version,
        "prefix": f"${identifier}${version}$",
        "parameter_names": [part.partition("=")[0] for part in parameters.split(",")],
        "segments_after_parameters": len(rest),
        "contrib_auth_unusable": {
            "prefix": unusable[:1],
            "is_password_hash": is_password_hash(unusable),
        },
    }


def collect_stored_values() -> JSON:
    """Values FastStudio writes to the host's database or storage (ADR-0029 §1.5)."""
    return {
        "identity": _identity_samples(),
        "permissions": _permissions(),
        "audit": collect_audit(),
        "uploads": upload_keys(),
        "password_hashes": password_hashes(),
    }


TABLES: dict[str, Callable[[], object]] = {
    "cli": collect_cli,
    "wire_names": collect_wire_names,
    "contrib_schemas": collect_contrib_schemas,
    "stored_values": collect_stored_values,
}
