"""HTTP pins (ADR-0029 §1.1-§1.2, plan v1.0 §2.1): routes, errors, limits, headers, hooks.

Five tables, rebuilt from the code and compared with ``tables/http_*.json``:

- ``http_routes``: every route of the admin sub-application (method, path
  relative to ``base_url``, endpoint name, success status, response and body
  models, the query parameters FastAPI declares with their defaults and
  constraints, the parameters FastStudio parses by hand, and whether a session
  is needed; an endpoint that reads the query string any other way than
  through the parsers of ``query/_params.py`` fails the collector), the
  ``/assets`` mount, and how the SPA shell and the other non-route paths
  answer.
- ``http_errors``: every error ``code`` with the HTTP statuses it is sent
  with, how other HTTP errors map to codes, and the validation issue ``type``
  values FastStudio emits itself (Pydantic's own types are an open set and are
  not pinned). Read from the source with ``ast``, so a code path that is hard
  to reach in a request is still covered. Status and code are read by
  position or keyword; a call where either cannot be resolved (a variable,
  ``*args``, ``**kwargs``) fails the collector.
- ``http_limits``: the documented limits and their defaults, read from the
  constants and the ``Admin``, ``ModelAdmin`` and ``Upload`` defaults; a
  default is read through a public name where one exists. ``model_admin``
  holds the ``register()`` length caps of ADR-0030 §5: ``label_max_length``
  (labels, ``name`` and ``name_plural``), ``help_text_max_length`` for
  ``help_texts`` (M69).
- ``http_headers``: real requests over ``https://testserver`` with an
  ``Origin`` header: the security headers and CSP of every kind of response,
  the download CSP of files and branding, ``Content-Disposition``,
  ``Vary``/``Content-Language`` with several locales, cookie attributes, and
  the request headers ``X-FastStudio-CSRF`` and ``X-FastStudio-Filename``.
- ``http_hook_exceptions`` (ADR-0029 §1.1): how the exceptions hosts raise
  from hooks and host objects (``ActionRefused``, ``WriteRefused``,
  ``StorageUnavailable``, ``StoreUnavailable``, ``RateLimiterUnavailable``
  and, from 1.1, ``StorageFull``) are answered: status, error code, whether
  the host's message is shown, ``Retry-After`` and cookies, one named
  scenario per path. Each scenario patches one hook or host object of the
  pinned site for one request. Every ``except``, ``isinstance`` and
  ``add_exception_handler`` naming one of these classes in ``api/`` and
  ``security/`` must be covered by a scenario, and every class must have
  one, or the collector fails. The
  ``SessionStore.touch`` scenarios run on a variant with
  ``session_idle_timeout`` (the store records activity only then), and the
  limiter scenarios cover each bucket a request counts against: the client's
  budget, the username keys and the matched account's bucket (H7, M69).

The configuration is fixed and switches on every feature that adds a route
or changes one:

- ``faststudio.contrib.auth`` (``DatabaseAuthBackend``: accounts, password
  routes, permissions, account guard, session revocation), with its users,
  groups and permissions admins; a superuser ``root`` signs in;
- ``faststudio.contrib.audit`` (``DatabaseAuditSink`` and ``audit_admin``);
- ``faststudio.contrib.sessions`` (``DatabaseSessionStore``); the routes
  table also probes a stateless variant (no store), because ``POST
  /auth/logout`` checks the session itself and answers differently;
- locales ``("en", "uz", "ru")``;
- a ``Theme`` with a primary color, a PNG logo, an ICO favicon and a WOFF2
  font (``tests/_theme_files.py``), so ``/branding/{name}`` exists;
- ``LocalStorage`` in a temporary directory and an image upload field;
- dashboard widgets: a ``Metric``, a ``RecentRecords`` and a date ``Chart``;
- an ``@action`` plus the built-in ``delete_selected``;
- CSV export (``can_export``);
- a related panel (``authors`` lists its ``books``);
- the contrib tables come from ``tests/factories/contrib_models.py``; the
  ``authors`` and ``books`` models are defined here so that fixture changes
  elsewhere never move these tables.

FastStudio has no import feature yet, so no import route or import limit is
pinned. The database is aiosqlite in a temporary directory, removed after
each collection; a fake SPA build stands in for the real one.

Everything is rendered from plain values (no reprs, no addresses, no
dates); the export filename's date is replaced by ``<UTC date>``.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import dataclasses
import inspect
import re
import secrets
import sys
import tempfile
import time
import types
import typing
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from fastapi import FastAPI
from fastapi.routing import APIRoute
from pydantic_core import PydanticUndefined
from sqlalchemy import Date, ForeignKey, String
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from starlette.requests import Request
from starlette.routing import BaseRoute, Mount, Route

from faststudio import Admin, ModelAdmin, config, hash_password, registry, storage
from faststudio import admin as admin_module
from faststudio._i18n import translate
from faststudio.actions import ActionRefused, action
from faststudio.api import errors as api_errors
from faststudio.api import uploads as api_uploads
from faststudio.api import write as api_write
from faststudio.api._export import XLSX_CELL_LIMIT
from faststudio.api._serialize import MAX_LABEL_LENGTH, MAX_UNSUPPORTED_LENGTH
from faststudio.api._uploads import TOKEN_MAX_AGE
from faststudio.auth.csrf import CSRF_COOKIE, CSRF_HEADER
from faststudio.auth.guard import RefusalCode, WriteRefused
from faststudio.contrib.audit import DatabaseAuditSink, audit_admin
from faststudio.contrib.auth import DatabaseAuthBackend
from faststudio.contrib.sessions import DatabaseSessionStore
from faststudio.dashboard import Chart, Metric, RecentRecords
from faststudio.introspection._many import DEFAULT_MAX_RELATED_ITEMS, MAX_RELATED_ITEMS_LIMIT
from faststudio.query import _params as query_params
from faststudio.schemas import _dynamic, contract
from faststudio.security.headers import DOWNLOAD_CSP
from faststudio.security.rate_limit import (
    CLIENT_MAX_ATTEMPTS,
    CLIENT_WINDOW_SECONDS,
    InMemoryRateLimiter,
    RateLimiterUnavailable,
)
from faststudio.sessions import StoreUnavailable
from faststudio.storage import LocalStorage, Upload
from faststudio.theme import Theme
from tests import _theme_files
from tests.factories.contrib_models import AUDIT, AUTH, SESSIONS, ContribBase
from tests.stability._source import called_name, parse_set_cookie, source_files

ORIGIN = "https://testserver"
BASE_URL = "/admin"
API = f"{BASE_URL}{config.API_PREFIX}"
LOCALES = ("en", "uz", "ru")
USERNAME = "root"
PASSWORD = "a long pins passphrase"

# --------------------------------------------------------------------------- the configuration


class _PinBase(DeclarativeBase):
    pass


class Author(_PinBase):
    __tablename__ = "pin_authors"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    books: Mapped[list[Book]] = relationship(back_populates="author")


class Book(_PinBase):
    __tablename__ = "pin_books"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    author_id: Mapped[int] = mapped_column(ForeignKey("pin_authors.id"))
    published_on: Mapped[date | None] = mapped_column(Date)
    cover: Mapped[str | None] = mapped_column(String(255))
    author: Mapped[Author] = relationship(back_populates="books")


async def _publish_hook(objects: list[Book]) -> None:
    """What `publish` runs: nothing, except where `http_hook_exceptions` patches it to raise."""
    del objects


@action(label="Publish", permission="edit")
async def publish(request: Request, session: AsyncSession, objects: list[Book]) -> str | None:
    """A no-op action: only its route and metadata matter here."""
    del request, session
    await _publish_hook(objects)
    return None


class AuthorAdmin(ModelAdmin, model=Author):
    identity = "authors"
    list_display = ("id", "name")
    search_fields = ("name",)
    related = ("books",)


class BookAdmin(ModelAdmin, model=Book):
    identity = "books"
    list_display = ("id", "title", "author_id", "published_on")
    search_fields = ("title",)
    can_export = True
    uploads = {"cover": Upload(kind="image")}  # noqa: RUF012 - a ModelAdmin option
    actions = (publish, "delete_selected")


_FAKE_INDEX = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <!-- faststudio:head -->
    <title>FastStudio</title>
    <script type="module" crossorigin src="./assets/app.js"></script>
    <link rel="stylesheet" href="./assets/app.css">
  </head>
  <body><div id="root"></div></body>
</html>
"""


def _fake_spa(static: Path) -> Path:
    """A minimal SPA build: the shell, two hashed assets and a top-level file."""
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text(_FAKE_INDEX, encoding="utf-8")
    (static / "assets" / "app.js").write_text("console.log('fs');", encoding="utf-8")
    (static / "assets" / "app.css").write_text("body{}", encoding="utf-8")
    (static / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    return static


@cache
def _password_hash() -> str:
    return hash_password(PASSWORD)


@dataclass(frozen=True, slots=True)
class Site:
    """One built admin: the host app, the `Admin`, and its branding file names."""

    app: FastAPI
    admin: Admin
    branding: tuple[str, ...]


async def _seed(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(ContribBase.metadata.create_all)
        await conn.run_sync(_PinBase.metadata.create_all)
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                AUTH.user(
                    id=1, username=USERNAME, password_hash=_password_hash(), is_superuser=True
                ),
                Author(id=1, name="Ann"),
                Book(id=1, title="First", author_id=1, published_on=date(2026, 1, 1)),
            ]
        )
        await session.commit()


@asynccontextmanager
async def build_site(
    *, session_store: bool = True, session_idle_timeout: int | None = None
) -> AsyncIterator[Site]:
    """Build the pinned configuration over a fresh aiosqlite database.

    `session_idle_timeout` is set only for the `SessionStore.touch` scenarios
    of `http_hook_exceptions`: the store records activity only with one.
    """
    with tempfile.TemporaryDirectory(prefix="faststudio-pins-") as tmp:
        root = Path(tmp)
        static = _fake_spa(root / "static")
        (root / "uploads").mkdir()
        theme = Theme(
            primary="#3366ff",
            logo=_theme_files.write(root, "logo.png", _theme_files.PNG),
            favicon=_theme_files.write(root, "favicon.ico", _theme_files.ICO),
            font_family="Pin Sans",
            font_file=_theme_files.write(root, "font.woff2", _theme_files.STATIC_FONT),
        )
        engine = create_async_engine(f"sqlite+aiosqlite:///{root / 'pins.db'}")
        try:
            await _seed(engine)
            app = FastAPI()
            store = DatabaseSessionStore(SESSIONS, async_sessionmaker(engine))
            with patch.object(admin_module, "_STATIC_DIR", static):
                admin = Admin(
                    app,
                    engine=engine,
                    auth_backend=DatabaseAuthBackend(AUTH),
                    secret_key=secrets.token_urlsafe(48),
                    base_url=BASE_URL,
                    locales=LOCALES,
                    theme=theme,
                    storage=LocalStorage(root / "uploads"),
                    audit_log=DatabaseAuditSink(AUDIT),
                    session_store=store if session_store else None,
                    session_idle_timeout=session_idle_timeout,
                    dashboard=(
                        Metric(Book, "Books"),
                        RecentRecords(Book, "Latest books", ordering=("-id",)),
                        Chart(Book, "Books per day", group_by="published_on", bucket="day"),
                    ),
                )
            admin.register(AuthorAdmin)
            admin.register(BookAdmin)
            admin.register(audit_admin(AUDIT))
            branding = admin._sub_app.state.faststudio.branding
            yield Site(app, admin, tuple(sorted(branding.files)) if branding else ())
        finally:
            await engine.dispose()


def client(app: FastAPI) -> httpx.AsyncClient:
    """A browser-like client: https, same-origin `Origin` on every request."""
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN, headers={"origin": ORIGIN})


async def anonymous_token(http: httpx.AsyncClient) -> str:
    """The CSRF token in the cookie jar, fetching an anonymous one first if needed."""
    token = http.cookies.get(CSRF_COOKIE)
    if token is None:
        await http.get(f"{API}/auth/me")
        token = http.cookies[CSRF_COOKIE]
    return token


async def sign_in(http: httpx.AsyncClient) -> None:
    token = await anonymous_token(http)
    response = await http.post(
        f"{API}/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers={CSRF_HEADER: token},
    )
    if response.status_code != 200:  # pragma: no cover - the pins cannot be built
        msg = f"sign-in failed: {response.status_code}"
        raise RuntimeError(msg)


# --------------------------------------------------------------------------- http_routes


def flat_routes(routes: Iterable[BaseRoute]) -> list[BaseRoute]:
    """Flatten included routers (recent FastAPI nests them under `original_router`)."""
    flat: list[BaseRoute] = []
    for route in routes:
        nested = getattr(route, "original_router", None)
        flat.extend(flat_routes(nested.routes) if nested is not None else [route])
    return flat


def _type_name(annotation: object) -> str:
    """A version-independent spelling of a parameter annotation."""
    origin = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if origin is typing.Annotated:
        return _type_name(args[0])
    if origin is typing.Union or origin is types.UnionType:
        names = [_type_name(arg) for arg in args]
        return " | ".join(sorted(n for n in names if n != "None") + ["None"] * ("None" in names))
    if origin is typing.Literal:
        return "Literal[" + ", ".join(repr(arg) for arg in args) + "]"
    if origin is not None:
        return f"{_type_name(origin)}[{', '.join(_type_name(arg) for arg in args)}]"
    if annotation is None or annotation is type(None):
        return "None"
    name = getattr(annotation, "__name__", None)
    if not isinstance(name, str):  # pragma: no cover - a new kind of annotation
        msg = f"cannot name the annotation {annotation!r}"
        raise TypeError(msg)
    return name


#: Constraint attributes of `annotated_types` and Pydantic metadata, in output order.
_CONSTRAINTS = ("gt", "ge", "lt", "le", "multiple_of", "min_length", "max_length", "pattern")


def _json_value(value: object) -> object:
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, list | tuple):
        return [_json_value(item) for item in value]
    msg = f"cannot pin the default {type(value).__name__}"  # pragma: no cover
    raise TypeError(msg)  # pragma: no cover


def describe_param(field: Any) -> dict[str, object]:
    """Name, alias, type, required, default and constraints of a FastAPI parameter."""
    info = field.field_info
    required = bool(info.is_required())
    out: dict[str, object] = {
        "name": field.name,
        "alias": field.alias,
        "type": _type_name(info.annotation),
        "required": required,
    }
    if not required:
        if info.default_factory is not None:
            out["default"] = "<factory>"
        elif info.default is not PydanticUndefined:
            out["default"] = _json_value(info.default)
    for item in info.metadata:
        for name in _CONSTRAINTS:
            value = getattr(item, name, None)
            if value is not None:
                out[name] = value
    return out


def _dependant_params(route: APIRoute) -> dict[str, list[Any]]:
    """Every parameter of the route and its dependencies, first occurrence wins."""
    kinds = ("query_params", "header_params", "cookie_params", "body_params")
    found: dict[str, dict[str, Any]] = {kind: {} for kind in kinds}

    def walk(dependant: Any) -> None:
        for kind in kinds:
            for field in getattr(dependant, kind):
                found[kind].setdefault(field.alias, field)
        for sub in dependant.dependencies:
            walk(sub)

    walk(route.dependant)
    return {kind: [found[kind][alias] for alias in sorted(found[kind])] for kind in kinds}


def _contract_name(model: object) -> str | None:
    """The name of a contract model, or of a contract alias such as `WidgetData`."""
    if model is None:
        return None
    for name, value in sorted(vars(contract).items()):
        if value is model and not name.startswith("_"):
            return name
    return _type_name(model)


# Hand-parsed query parameters: the parsers and their allowlists (query/_params.py).
_PARSERS = ("parse_list_params", "parse_export_params", "parse_choices_params")


@cache
def _parser_allowlists() -> dict[str, dict[str, object]]:
    """Each parser's accepted names and whether it takes `filter[<field>]`, from its source."""
    tree = ast.parse(inspect.getsource(query_params))
    found: dict[str, dict[str, object]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.FunctionDef) or node.name not in _PARSERS:
            continue
        for call in ast.walk(node):
            if isinstance(call, ast.Call) and called_name(call) == "_single":
                names = ast.literal_eval(call.args[1])
                filters = next(k.value for k in call.keywords if k.arg == "allow_filters")
                found[node.name] = {
                    "names": sorted(names),
                    "filters": ast.literal_eval(filters),
                }
    if sorted(found) != sorted(_PARSERS):  # pragma: no cover - parser rewritten
        msg = f"could not read the allowlists of {sorted(set(_PARSERS) - set(found))}"
        raise RuntimeError(msg)
    return found


@cache
def _module_functions(module_name: str) -> dict[str, ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(inspect.getsource(sys.modules[module_name]))
    return {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }


#: Text that means a function reads the query string.
_QUERY_MARKERS = ("query_params", "query_string", *_PARSERS)


def _check_query_access(module: str, function: ast.FunctionDef | ast.AsyncFunctionDef) -> None:
    """Allow only `parser(<request>.query_params.multi_items(), ...)`; raise on any other read.

    Anything else (`.get("q")`, iterating it, keeping the items in a variable,
    the raw `query_string`, `request.url.query`) would read parameters that
    `parsed_query` does not list.
    """
    parents = {
        child: parent for parent in ast.walk(function) for child in ast.iter_child_nodes(parent)
    }
    where = f"{module}.{function.name}"
    for node in ast.walk(function):
        if isinstance(node, ast.Constant) and node.value == "query_string":
            msg = f"{where}: reads the raw query string; pin it in parsed_query first"
            raise RuntimeError(msg)
        if (
            isinstance(node, ast.Attribute)
            and node.attr == "query"
            and isinstance(node.value, ast.Attribute)
            and node.value.attr == "url"
        ):
            msg = f"{where}: reads url.query; pin it in parsed_query first"
            raise RuntimeError(msg)
        if not (isinstance(node, ast.Attribute) and node.attr == "query_params"):
            continue
        method = parents.get(node)
        call = parents.get(method) if method is not None else None
        parser = parents.get(call) if call is not None else None
        known = (
            isinstance(method, ast.Attribute)
            and method.attr == "multi_items"
            and isinstance(call, ast.Call)
            and call.func is method
            and not call.args
            and isinstance(parser, ast.Call)
            and called_name(parser) in _PARSERS
            and parser.args[:1] == [call]
        )
        if not known:
            msg = (
                f"{where}: reads request.query_params outside the known parsers "
                f"({', '.join(_PARSERS)}); pin the parameters in parsed_query first"
            )
            raise RuntimeError(msg)


def _check_foreign_call(module: str, name: str) -> None:
    """Raise when an endpoint calls a FastStudio function of another module that reads the query.

    One level deep: such a function's reads would not be listed in `parsed_query`.
    """
    target = vars(sys.modules[module]).get(name)
    if not inspect.isfunction(target) or target.__module__ == query_params.__name__:
        return  # classes, builtins, and the parsers themselves
    if not target.__module__.startswith("faststudio"):
        return
    if any(marker in _source(target) for marker in _QUERY_MARKERS):
        msg = (
            f"{module}: calls {target.__module__}.{name}, which reads the query string; "
            "endpoint_reads only follows functions of the endpoint's module"
        )
        raise RuntimeError(msg)


@cache
def _source(function: Callable[..., object]) -> str:
    return inspect.getsource(function)


def endpoint_reads(endpoint: Callable[..., object]) -> dict[str, object]:
    """What an endpoint reads by hand, found in it and the module functions it calls.

    `query`: the hand-parsed query parameters (`filter[<field>]` included when
    the parser accepts filters); `body`: contract models validated by hand,
    the dynamic write schemas (`create_schema`, `update_schema`) and a raw
    `request.stream()` body.
    """
    functions = _module_functions(endpoint.__module__)
    contract_names = {name for name in vars(contract) if not name.startswith("_")}
    pending, seen = [endpoint.__name__], set[str]()
    query: set[str] = set()
    bodies: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen or name not in functions:
            continue
        seen.add(name)
        _check_query_access(endpoint.__module__, functions[name])
        for node in ast.walk(functions[name]):
            if isinstance(node, ast.Call):
                called = called_name(node)
                if called in _PARSERS:
                    allowlist = _parser_allowlists()[called]
                    query.update(typing.cast("list[str]", allowlist["names"]))
                    if allowlist["filters"]:
                        query.add("filter[<field>]")
                        query.update(
                            f"filter[<field>][{bound}]" for bound in query_params.FILTER_BOUNDS
                        )
                if isinstance(node.func, ast.Name):
                    if node.func.id not in functions:
                        _check_foreign_call(endpoint.__module__, node.func.id)
                    pending.append(node.func.id)
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in {"model_validate", "model_validate_json"}
                    and isinstance(func.value, ast.Name)
                    and func.value.id in contract_names
                ):
                    bodies.add(func.value.id)
                if isinstance(func, ast.Attribute) and func.attr == "stream":
                    bodies.add("raw bytes")
            if isinstance(node, ast.Attribute) and node.attr in {"create_schema", "update_schema"}:
                bodies.add(f"ModelAdmin {node.attr}")
    if len(bodies) > 1:  # a validated body is also read as bytes first (size cap)
        bodies.discard("raw bytes")
    return {"query": sorted(query), "body": sorted(bodies)}


def describe_route(route: BaseRoute) -> dict[str, object]:
    """Everything `http_routes` pins about one route, except the session probe."""
    if isinstance(route, Mount):
        return {"kind": "mount", "path": route.path, "name": route.name}
    if not isinstance(route, Route):  # pragma: no cover - e.g. a websocket route
        msg = f"unexpected route type {type(route).__name__}"
        raise TypeError(msg)
    entry: dict[str, object] = {
        "kind": "api" if isinstance(route, APIRoute) else "route",
        "path": route.path,
        "methods": sorted(route.methods or ()),
        "name": route.name,
        "path_params": re.findall(r"\{(\w+)", route.path),
    }
    reads = endpoint_reads(route.endpoint)
    if isinstance(route, APIRoute):
        params = _dependant_params(route)
        entry["status"] = route.status_code or 200
        entry["response_model"] = _contract_name(route.response_model)
        entry["query"] = [describe_param(f) for f in params["query_params"]]
        entry["headers"] = [describe_param(f) for f in params["header_params"]]
        entry["cookies"] = [describe_param(f) for f in params["cookie_params"]]
        declared = [_contract_name(f.field_info.annotation) for f in params["body_params"]]
        entry["body"] = sorted(
            {*(n for n in declared if n), *typing.cast("list[str]", reads["body"])}
        )
    else:
        entry["body"] = reads["body"]
    entry["parsed_query"] = reads["query"]
    return entry


def _concrete(path: str, samples: Mapping[str, str]) -> str:
    return re.sub(r"\{(\w+)[^}]*\}", lambda m: samples.get(m.group(1), "x"), path)


async def session_probe(site: Site) -> dict[tuple[str, str], int]:
    """Status of every (method, path) requested without a session, with a valid CSRF token.

    Path parameters are a dummy value except `{name}`, which names a real
    branding file, so an open route shows its success status.
    """
    samples = {"name": site.branding[0]} if site.branding else {}
    statuses: dict[tuple[str, str], int] = {}
    async with client(site.app) as http:
        for route in flat_routes(site.admin._sub_app.routes):
            if not isinstance(route, Route):
                continue
            for method in sorted(route.methods or ()):
                token = await anonymous_token(http)  # a response may have rotated it
                url = BASE_URL + _concrete(route.path, samples)
                response = await http.request(method, url, headers={CSRF_HEADER: token})
                if response.status_code == 403:
                    msg = f"session probe refused (CSRF?): {method} {route.path}"
                    raise RuntimeError(msg)
                statuses[(method, route.path)] = response.status_code
    return statuses


def _session(with_store: int, stateless: int) -> str:
    needed = {with_store == 401, stateless == 401}
    if needed == {True}:
        return "required"
    if needed == {False}:
        return "open"
    return "required without a session store" if stateless == 401 else "required with a store"


#: Paths that are not routes: the SPA shell, its fallback, files and refusals (api-contract.md).
SERVING_PROBES: tuple[tuple[str, str, str], ...] = (
    ("GET", BASE_URL, "base_url without the trailing slash"),
    ("GET", f"{BASE_URL}/", "the SPA shell"),
    ("GET", f"{BASE_URL}/books/1", "any UI path (history fallback)"),
    ("HEAD", f"{BASE_URL}/books/1", "any UI path (history fallback)"),
    ("POST", f"{BASE_URL}/books/1", "a UI path with another method"),
    ("GET", f"{BASE_URL}/favicon.svg", "a top-level file of the SPA build"),
    ("GET", f"{BASE_URL}/index.html", "index.html by name"),
    ("GET", f"{BASE_URL}/assets/app.css", "a hashed SPA asset"),
    ("GET", f"{BASE_URL}/assets/missing.css", "a missing asset"),
    ("GET", f"{BASE_URL}/branding/missing.png", "an unknown branding name"),
    ("GET", f"{API}/missing", "an unknown API path"),
)


async def serving_probe(site: Site) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    async with client(site.app) as http:
        for method, path, what in SERVING_PROBES:
            token = await anonymous_token(http)
            response = await http.request(method, path, headers={CSRF_HEADER: token})
            row: dict[str, object] = {
                "request": f"{method} {path.removeprefix(BASE_URL) or '(base_url)'}",
                "what": what,
                "status": response.status_code,
                "session": "open" if response.status_code != 401 else "required",
            }
            if response.headers.get("content-type", "").startswith("application/json"):
                row["code"] = response.json()["error"]["code"]
            elif "location" in response.headers:
                row["location"] = response.headers["location"].removeprefix(ORIGIN)
            rows.append(row)
    return rows


async def _routes() -> dict[str, Any]:
    async with build_site() as site:
        with_store = await session_probe(site)
        serving = await serving_probe(site)
        described = [describe_route(r) for r in flat_routes(site.admin._sub_app.routes)]
    async with build_site(session_store=False) as stateless_site:
        stateless = await session_probe(stateless_site)
    return routes_table(described, with_store, stateless, serving)


def routes_table(
    described: list[dict[str, object]],
    with_store: Mapping[tuple[str, str], int],
    stateless: Mapping[tuple[str, str], int],
    serving: list[dict[str, object]],
) -> dict[str, Any]:
    """Assemble `http_routes` from the route descriptions and both session probes."""
    routes: list[dict[str, object]] = []
    mounts: list[dict[str, object]] = []
    for entry in described:
        if entry["kind"] == "mount":
            mounts.append({**entry, "session": "open"})
            continue
        path = typing.cast("str", entry["path"])
        methods = typing.cast("list[str]", entry["methods"])
        sessions = {_session(with_store[(m, path)], stateless[(m, path)]) for m in methods}
        if len(sessions) != 1:  # pragma: no cover - e.g. HEAD open but GET not
            msg = f"methods of {path} disagree on the session: {sorted(sessions)}"
            raise RuntimeError(msg)
        row = {**entry, "session": sessions.pop()}
        if row["kind"] == "route":
            row["status"] = with_store[(methods[0], path)]  # open routes only
        routes.append(row)
    routes.sort(key=lambda r: (r["path"], r["methods"]))
    return {
        "base_url": BASE_URL,
        "api_prefix": config.API_PREFIX,
        "routes": routes,
        "mounts": mounts,
        "serving": serving,
    }


def collect_routes() -> dict[str, Any]:
    return asyncio.run(_routes())


# --------------------------------------------------------------------------- http_errors

#: Error-code expressions that are not string literals, and the codes they carry.
#: An expression not listed here (and not a pass-through) fails the collector.
_DYNAMIC_CODES: dict[tuple[str, str], tuple[str, ...]] = {
    # WriteRefused from host code (ADR-0009): `refusal_error` sends only a
    # RefusalCode, checked by `_refusal_code` (ADR-0030 §2, H5).
    ("api/write.py", "code"): typing.get_args(RefusalCode),
}
#: Re-sent codes: `on_api_error` re-sends an ApiError, `on_http_error` maps statuses.
_PASS_THROUGH = {("api/errors.py", "error.code"), ("api/errors.py", "code")}
#: Issue `type` expressions that pass through Pydantic's own types or a stored issue.
_ISSUE_PASS_THROUGH = {
    ("api/errors.py", "issue.type"),
    ("api/errors.py", "str(error.get('type', ''))"),
}


def _module_ints(tree: ast.Module) -> dict[str, int]:
    """Module-level `NAME = <int>` constants (statuses such as `_NOT_FOUND`)."""
    found: dict[str, int] = {}
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
            and isinstance(node.value, ast.Constant)
            and type(node.value.value) is int
        ):
            found[node.targets[0].id] = node.value.value
    return found


def _status(node: ast.expr, ints: Mapping[str, int]) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.Name) and node.id in ints:
        return ints[node.id]
    return None


def _issue_types(path: str, tree: ast.Module) -> set[str]:
    """`type=` of every `Issue(...)`, following a parameter to the calls of its function."""
    found: set[str] = set()
    parents = {
        child: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        for child in ast.walk(node)
    }
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
    }
    for call in ast.walk(tree):
        if not (isinstance(call, ast.Call) and called_name(call) in {"Issue", "ValidationIssue"}):
            continue
        kind = next((k.value for k in call.keywords if k.arg == "type"), None)
        if kind is None:  # pragma: no cover - positional issue
            msg = f"{path}: an Issue without type= at line {call.lineno}"
            raise RuntimeError(msg)
        if isinstance(kind, ast.Constant) and isinstance(kind.value, str):
            found.add(kind.value)
            continue
        if (path, ast.unparse(kind)) in _ISSUE_PASS_THROUGH:
            continue
        function = parents.get(call)
        if not isinstance(kind, ast.Name) or function is None:
            msg = f"{path}: cannot pin the issue type {ast.unparse(kind)!r}"
            raise RuntimeError(msg)
        found |= _argument_values(path, functions, function, kind.id)
    return found


def _argument_values(
    path: str,
    functions: Mapping[str, ast.FunctionDef | ast.AsyncFunctionDef],
    function: ast.FunctionDef | ast.AsyncFunctionDef,
    parameter: str,
) -> set[str]:
    """String literals passed for `parameter` at every call of `function` in its module."""
    positional = [a.arg for a in [*function.args.posonlyargs, *function.args.args]]
    index = positional.index(parameter) if parameter in positional else None
    values: set[str] = set()
    for node in ast.walk(ast.Module(body=list(functions.values()), type_ignores=[])):
        if not (isinstance(node, ast.Call) and called_name(node) == function.name):
            continue
        arg = next((k.value for k in node.keywords if k.arg == parameter), None)
        if arg is None and index is not None and index < len(node.args):
            arg = node.args[index]
        if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
            text = "?" if arg is None else ast.unparse(arg)
            msg = f"{path}: cannot pin {function.name}({parameter}={text})"
            raise RuntimeError(msg)
        values.add(arg.value)
    return values


@cache
def _error_parameters() -> dict[str, tuple[str, str]]:
    """The status and code parameter names of `ApiError` and `error_response`."""
    found: dict[str, tuple[str, str]] = {}
    for name, function in (
        ("ApiError", api_errors.ApiError.__init__),
        ("error_response", api_errors.error_response),
    ):
        params = [p for p in inspect.signature(function).parameters if p != "self"]
        found[name] = (params[0], params[1])
    return found


def _error_arguments(path: str, call: ast.Call) -> tuple[ast.expr, ast.expr]:
    """The status and code expressions of a call, given by position or by keyword.

    Raises on unpacked arguments (`*args`, `**kwargs`) and on a call missing
    either one, so no call form escapes the table.
    """
    where = f"{path}:{call.lineno}: {ast.unparse(call)}"
    if any(isinstance(arg, ast.Starred) for arg in call.args) or any(
        keyword.arg is None for keyword in call.keywords
    ):
        msg = f"{where}: cannot pin a call with unpacked arguments"
        raise RuntimeError(msg)
    names = _error_parameters()[typing.cast("str", called_name(call))]
    keywords = {keyword.arg: keyword.value for keyword in call.keywords}
    found: list[ast.expr] = []
    for index, name in enumerate(names):
        node = call.args[index] if index < len(call.args) else keywords.get(name)
        if node is None:
            msg = f"{where}: no {name} argument"
            raise RuntimeError(msg)
        found.append(node)
    return found[0], found[1]


def errors_table(sources: Mapping[str, str]) -> dict[str, Any]:
    """Build `http_errors` from module sources (`relative path -> text`)."""
    statuses: dict[str, set[int]] = {code: set() for code in typing.get_args(contract.ErrorCode)}
    issue_types: set[str] = set()
    for path, text in sorted(sources.items()):
        tree = ast.parse(text)
        ints = _module_ints(tree)
        issue_types |= _issue_types(path, tree)
        for call in ast.walk(tree):
            if not (
                isinstance(call, ast.Call) and called_name(call) in {"ApiError", "error_response"}
            ):
                continue
            status_node, code_node = _error_arguments(path, call)
            status = _status(status_node, ints)
            if isinstance(code_node, ast.Constant) and isinstance(code_node.value, str):
                codes: tuple[str, ...] = (code_node.value,)
            elif (path, ast.unparse(code_node)) in _PASS_THROUGH:
                continue
            elif (path, ast.unparse(code_node)) in _DYNAMIC_CODES:
                codes = _DYNAMIC_CODES[(path, ast.unparse(code_node))]
            else:
                msg = f"{path}:{call.lineno}: cannot pin the error code {ast.unparse(code_node)!r}"
                raise RuntimeError(msg)
            if status is None:
                msg = f"{path}:{call.lineno}: cannot pin the status {ast.unparse(status_node)!r}"
                raise RuntimeError(msg)
            for code in codes:
                if code not in statuses:
                    msg = f"{path}:{call.lineno}: {code!r} is not an ErrorCode"
                    raise RuntimeError(msg)
                statuses[code].add(status)
    mapping, fallback = _http_exception_codes(ast.parse(sources["api/errors.py"]))
    for status, code in mapping.items():
        statuses[code].add(status)
    return {
        "codes": {code: sorted(found) for code, found in sorted(statuses.items())},
        "http_exception_codes": {
            **{str(status): code for status, code in sorted(mapping.items())},
            **fallback,
        },
        "issue_types": sorted(issue_types),
    }


def _resolved(node: ast.expr, ints: Mapping[str, int]) -> str:
    """`node` as source, with module-level integer constants replaced by their values."""

    class _Inline(ast.NodeTransformer):
        def visit_Name(self, name: ast.Name) -> ast.expr:
            return ast.Constant(ints[name.id]) if name.id in ints else name

    return ast.unparse(_Inline().visit(ast.parse(ast.unparse(node), mode="eval")))


def _http_exception_codes(tree: ast.Module) -> tuple[dict[int, str], dict[str, str]]:
    """`_STATUS_CODES` and the fallback of `on_http_error` (errors.py), from the source."""
    mapping: dict[int, str] | None = None
    fallback: dict[str, str] | None = None
    ints = _module_ints(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.AnnAssign | ast.Assign) or node.value is None:
            continue
        target = node.target if isinstance(node, ast.AnnAssign) else node.targets[0]
        if isinstance(target, ast.Name):
            if target.id == "_STATUS_CODES":
                mapping = ast.literal_eval(node.value)
            elif target.id == "default" and isinstance(node.value, ast.IfExp):
                fallback = {
                    f"other, {_resolved(node.value.test, ints)}": ast.literal_eval(node.value.body),
                    "other": ast.literal_eval(node.value.orelse),
                }
    if mapping is None or fallback is None:  # pragma: no cover - errors.py rewritten
        msg = "could not read the HTTP error mapping of api/errors.py"
        raise RuntimeError(msg)
    return mapping, fallback


def collect_errors() -> object:
    return errors_table(source_files())


# --------------------------------------------------------------------------- http_limits


def _default(callable_: Callable[..., object], name: str) -> object:
    return inspect.signature(callable_).parameters[name].default


def _field_default(cls: type[Any], name: str) -> object:
    return next(f.default for f in dataclasses.fields(cls) if f.name == name)


def limits_table() -> dict[str, Any]:
    """The documented limits and their defaults, read from the code."""
    login = contract.LoginRequest.model_fields
    return {
        "list": {
            "q_max_length": query_params.MAX_QUERY_LENGTH,
            "ordering_max_fields": query_params.MAX_ORDERING_FIELDS,
            # Through a public parser: `page` absent. Every page parameter shares the default.
            "page_default": query_params.parse_choices_params((), max_list_offset=1)[0],
            "last_page_with_defaults": query_params.last_reachable_page(
                typing.cast("int", _default(Admin, "max_list_offset")), ModelAdmin.page_size
            ),
            "page_size_default": ModelAdmin.page_size,
            "max_page_size_default": _default(Admin, "max_page_size"),
            "max_page_size_ceiling": config.MAX_PAGE_SIZE_LIMIT,
            "max_list_offset_default": _default(Admin, "max_list_offset"),
            "max_list_offset_range": [1, config.MAX_LIST_OFFSET_LIMIT],
            "choices_page_size": query_params.CHOICES_PAGE_SIZE,
            "filter_number_max_length": query_params.MAX_FILTER_NUMBER_LENGTH,
            "filter_datetime_max_length": query_params.MAX_FILTER_DATETIME_LENGTH,
            "label_max_length": MAX_LABEL_LENGTH,
            "unsupported_value_max_length": MAX_UNSUPPORTED_LENGTH,
        },
        "actions": {
            "max_action_keys_default": config.DEFAULT_MAX_ACTION_KEYS,
            "max_action_keys_admin_default": _default(Admin, "max_action_keys"),
        },
        "export": {
            "max_export_rows_default": _default(Admin, "max_export_rows"),
            "max_export_rows_range": [1, config.MAX_EXPORT_ROWS_LIMIT],
            "formats": list(query_params.EXPORT_FORMATS),
            "xlsx_cell_max_length": XLSX_CELL_LIMIT,
        },
        "uploads": {
            "max_bytes_default": _field_default(Upload, "max_bytes"),
            "max_bytes_ceiling": storage._MAX_UPLOAD_BYTES,
            "filename_header_max_length": api_uploads.MAX_FILENAME_HEADER,
            "token_max_age_seconds": TOKEN_MAX_AGE,
            "token_max_length": _dynamic.MAX_TOKEN_LENGTH,
        },
        "writes": {
            "body_max_bytes": api_write.MAX_BODY_BYTES,
            "string_max_length": _dynamic.MAX_TEXT_LENGTH,
            "many_to_many_max_items_default": DEFAULT_MAX_RELATED_ITEMS,
            "many_to_many_max_items_ceiling": MAX_RELATED_ITEMS_LIMIT,
            "safe_integer": contract.MAX_SAFE_INTEGER,
        },
        "auth": {
            "username_max_length": _max_length(login["username"].metadata),
            "password_max_length": _max_length(login["password"].metadata),
            "login_attempts": _default(InMemoryRateLimiter, "max_attempts"),
            "login_window_seconds": _default(InMemoryRateLimiter, "window_seconds"),
            "client_attempts": CLIENT_MAX_ATTEMPTS,
            "client_window_seconds": CLIENT_WINDOW_SECONDS,
            "session_max_age_default_seconds": int(
                typing.cast("Any", _default(Admin, "session_max_age")).total_seconds()
            ),
            "session_max_age_min_seconds": int(config.MIN_SESSION_MAX_AGE.total_seconds()),
            "session_idle_timeout_default": _default(Admin, "session_idle_timeout"),
        },
        "model_admin": {
            # ADR-0030 §5: counted before stripping; refused at register(), never truncated.
            "label_max_length": registry._MAX_NAME_LENGTH,
            "help_text_max_length": registry._MAX_HELP_TEXT_LENGTH,
        },
        "errors": {
            "max_issues": api_errors._MAX_ISSUES,
            "loc_part_max_length": api_errors._MAX_LOC_PART,
        },
    }


def _max_length(metadata: list[Any]) -> int:
    return next(int(m.max_length) for m in metadata if getattr(m, "max_length", None) is not None)


def collect_limits() -> object:
    return limits_table()


# --------------------------------------------------------------------------- http_headers

#: Headers whose value changes per run, build or platform: recorded as present only.
_PRESENT_ONLY = frozenset({"etag", "retry-after"})
#: Headers that are not part of the surface (transport details, file metadata).
_IGNORED = frozenset({"date", "content-length", "last-modified", "server", "accept-ranges"})
_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _cookie(header: str) -> dict[str, object]:
    """A `Set-Cookie` header without its value and expiry date."""
    cookie = parse_set_cookie(header)
    parsed: dict[str, object] = {"name": cookie.name, "cleared": cookie.cleared}
    parsed.update((key, v) for key, v in cookie.attributes.items() if key != "expires")
    return parsed


def describe_response(response: httpx.Response, *, ignore: Iterable[str] = ()) -> dict[str, object]:
    """Status, error code and issues, headers and cookies of a response, stable across runs."""
    skipped = _IGNORED | set(ignore)
    headers: dict[str, object] = {}
    cookies: list[dict[str, object]] = []
    for raw_name, value in response.headers.multi_items():
        name = raw_name.lower()
        if name == "set-cookie":
            cookies.append(_cookie(value))
        elif name in skipped:
            continue
        elif name in _PRESENT_ONLY:
            headers[name] = "<present>"
        elif name == "content-disposition":
            headers[name] = _DATE.sub("<UTC date>", value)
        elif name in headers:
            headers[name] = f"{headers[name]}, {value}"
        else:
            headers[name] = value
    out: dict[str, object] = {"status": response.status_code, "headers": headers}
    if cookies:
        out["cookies"] = sorted(cookies, key=lambda c: str(c["name"]))
    if headers.get("content-type", "") == "application/json" and response.status_code >= 400:
        error = response.json()["error"]
        out["code"] = error["code"]
        if error["details"] is not None:
            out["issues"] = [{"loc": i["loc"], "type": i["type"]} for i in error["details"]]
    return out


class _Recorder:
    """Requests through one client, each described under a scenario name."""

    def __init__(self, http: httpx.AsyncClient, scenarios: dict[str, dict[str, object]]) -> None:
        self.http = http
        self.scenarios = scenarios
        #: Replacements in the recorded request line (content-hashed branding names).
        self.aliases: dict[str, str] = {}

    async def __call__(
        self,
        name: str,
        method: str,
        path: str,
        *,
        ignore: Iterable[str] = (),
        **kwargs: Any,
    ) -> httpx.Response:
        response = await self.http.request(method, path, **kwargs)
        shown = path.removeprefix(BASE_URL) or "(base_url)"
        for value, alias in self.aliases.items():
            shown = shown.replace(value, alias)
        if name in self.scenarios:  # pragma: no cover - a typo in this module
            msg = f"duplicate scenario {name!r}"
            raise RuntimeError(msg)
        self.scenarios[name] = {
            "request": f"{method} {shown}",
            **describe_response(response, ignore=ignore),
        }
        return response


async def _public_scenarios(record: _Recorder, site: Site) -> None:
    """Responses before sign-in: the shell, files, branding and refusals."""
    await record(
        "SPA shell, Accept-Language uz", "GET", f"{BASE_URL}/", headers={"accept-language": "uz"}
    )
    await record("base_url redirect", "GET", BASE_URL)
    await record("UI path with another method", "PUT", f"{BASE_URL}/books/1")
    # The media type of a static file comes from the platform's `mimetypes`.
    await record("SPA asset", "GET", f"{BASE_URL}/assets/app.css", ignore={"content-type"})
    await record("SPA top-level file", "GET", f"{BASE_URL}/favicon.svg", ignore={"content-type"})
    logo = next(n for n in site.branding if n.startswith("logo."))
    record.aliases[logo] = "<logo name>"
    etag = site.admin._sub_app.state.faststudio.branding.files[logo].etag
    await record("branding file", "GET", f"{BASE_URL}/branding/{logo}")
    await record(
        "branding file, If-None-Match",
        "GET",
        f"{BASE_URL}/branding/{logo}",
        headers={"if-none-match": etag},
    )
    await record("unknown branding name", "GET", f"{BASE_URL}/branding/missing.png")
    await record(
        "API without a session, Accept-Language ru",
        "GET",
        f"{API}/auth/me",
        headers={"accept-language": "ru"},
    )
    await record("unsafe request without X-FastStudio-CSRF", "POST", f"{API}/auth/logout")
    token = await anonymous_token(record.http)
    await record(
        "unsafe request from another origin",
        "POST",
        f"{API}/auth/logout",
        headers={CSRF_HEADER: token, "origin": "https://evil.example"},
    )
    await record(
        "login, Accept-Language uz",
        "POST",
        f"{API}/auth/login",
        json={"username": USERNAME, "password": PASSWORD},
        headers={CSRF_HEADER: token, "accept-language": "uz"},
    )


async def _signed_in_scenarios(record: _Recorder) -> None:
    """Responses of a signed-in admin: JSON, errors, uploads, files and export."""
    csrf = {CSRF_HEADER: record.http.cookies[CSRF_COOKIE]}
    for language in ("ru", "fr"):
        await record(
            f"API JSON, Accept-Language {language}",
            "GET",
            f"{API}/meta",
            headers={"accept-language": language},
        )
    await record("API unknown path", "GET", f"{API}/missing")
    await record("API wrong method", "PUT", f"{API}/meta", headers=csrf)
    await record("list past the offset cap", "GET", f"{API}/models/books/items?page=999999")
    await record(
        "write that is not JSON",
        "PATCH",
        f"{API}/models/books/items/1",
        content=b"title=x",
        headers={**csrf, "content-type": "application/x-www-form-urlencoded"},
    )
    upload_url = f"{API}/models/books/fields/cover/upload"
    image = {**csrf, "content-type": "image/png"}
    await record(
        "upload without X-FastStudio-Filename",
        "POST",
        upload_url,
        content=_theme_files.PNG,
        headers=image,
    )
    upload = await record(
        "upload with X-FastStudio-Filename",
        "POST",
        upload_url,
        content=_theme_files.PNG,
        headers={**image, api_uploads.FILENAME_HEADER: "my%20cover.png"},
    )
    await record(
        "write with an upload token",
        "PATCH",
        f"{API}/models/books/items/1",
        json={"cover": upload.json()["token"]},
        headers=csrf,
    )
    files = f"{API}/models/books/items/1/files/cover"
    await record("download", "GET", files)
    await record("download inline", "GET", f"{files}?inline=1")
    await record("download, bad inline", "GET", f"{files}?inline=2")
    await record("export csv", "GET", f"{API}/models/books/export?format=csv")
    await record("export, unknown format", "GET", f"{API}/models/books/export?format=pdf")
    await record("logout", "POST", f"{API}/auth/logout", headers=csrf)


async def _rate_limit_scenario(record: _Recorder) -> None:
    token = await anonymous_token(record.http)
    wrong = {"username": USERNAME, "password": "wrong"}
    for _ in range(typing.cast("int", _default(InMemoryRateLimiter, "max_attempts"))):
        await record.http.post(f"{API}/auth/login", json=wrong, headers={CSRF_HEADER: token})
    await record(
        "login over the rate limit",
        "POST",
        f"{API}/auth/login",
        json=wrong,
        headers={CSRF_HEADER: token},
    )


def factor_common(scenarios: Mapping[str, Mapping[str, object]]) -> dict[str, object]:
    """Move the headers every scenario shares to `common_headers`, listed once."""
    header_sets = [typing.cast("dict[str, object]", s["headers"]) for s in scenarios.values()]
    common = dict(set.intersection(*(set(h.items()) for h in header_sets)))
    factored = {
        name: {
            **scenario,
            "headers": {
                key: value
                for key, value in typing.cast("dict[str, object]", scenario["headers"]).items()
                if key not in common
            },
        }
        for name, scenario in sorted(scenarios.items())
    }
    return {"common_headers": common, "scenarios": factored}


async def _headers() -> dict[str, Any]:
    scenarios: dict[str, dict[str, object]] = {}
    async with build_site() as site:
        async with client(site.app) as http:
            record = _Recorder(http, scenarios)
            await _public_scenarios(record, site)
            await _signed_in_scenarios(record)
        async with client(site.app) as http:
            await _rate_limit_scenario(_Recorder(http, scenarios))
        transport = httpx.ASGITransport(app=site.app, raise_app_exceptions=False)
        plain = "http://testserver"
        async with httpx.AsyncClient(
            transport=transport, base_url=plain, headers={"origin": plain}
        ) as http:
            await _Recorder(http, scenarios)("SPA shell over plain HTTP", "GET", f"{BASE_URL}/")
    return {
        "request_headers": {"csrf": CSRF_HEADER, "filename": api_uploads.FILENAME_HEADER},
        "locales": list(LOCALES),
        "download_csp": DOWNLOAD_CSP,
        **factor_common(scenarios),
    }


def collect_headers() -> dict[str, Any]:
    return asyncio.run(_headers())


# --------------------------------------------------------------------------- http_hook_exceptions

#: The exceptions hosts raise from hooks and host objects (ADR-0029 §1.1).
HOOK_EXCEPTIONS = (
    "ActionRefused",
    "WriteRefused",
    "StorageUnavailable",
    "StoreUnavailable",
    "RateLimiterUnavailable",
    "StorageFull",
)
#: What `hook_exception_sites` looks for: the five (and, from 1.1, `StorageFull`), and
#: their common base, since a handler of `FastStudioError` catches all of them too
#: (ADR-0030 §2).
_HANDLED_NAMES = frozenset({*HOOK_EXCEPTIONS, "FastStudioError"})
#: Exceptions that carry the host's text: the table says whether it is shown.
_HOST_TEXT_EXCEPTIONS = frozenset({"ActionRefused", "WriteRefused"})
#: The host's text in every refusal (plain ASCII: no sanitizing applies to it).
HOST_TEXT = "Refused by the host for the pins."
#: The directories whose handlers must each be covered by a scenario.
_HANDLER_DIRS = ("api/", "security/")
USERS = "faststudio_user"
_NEW_PASSWORD = "quiet harbour lamps at dusk"

#: Every handler site of `hook_exception_sites`, with the scenarios that reach it.
HANDLER_SCENARIOS: dict[str, tuple[str, ...]] = {
    "api/_session_state.py:revoke_after_commit: except StoreUnavailable": (
        "StoreUnavailable from SessionStore.revoke_account, change password",
        "StoreUnavailable from SessionStore.revoke_account, set password",
        "StoreUnavailable from SessionStore.revoke_account, sign out everywhere",
    ),
    "api/actions.py:_run_host_action: except ActionRefused": (
        "ActionRefused from an action",
        "ActionRefused from an action, message not a str",
    ),
    "api/actions.py:_run_host_action: except WriteRefused": (
        "WriteRefused from an action",
        "WriteRefused subclass with an off-contract code, from an action",
    ),
    "api/auth.py:logout: except StoreUnavailable": (
        "StoreUnavailable from SessionStore.revoke, logout",
    ),
    # Best-effort after verified credentials or a committed change (ADR-0030 §2, H3).
    "api/auth.py:reset_rate_limits: except RateLimiterUnavailable": (
        "RateLimiterUnavailable from RateLimiter.reset, change password",
        "RateLimiterUnavailable from RateLimiter.reset, login",
    ),
    "api/errors.py:install_error_handlers: add_exception_handler RateLimiterUnavailable": (
        "RateLimiterUnavailable from RateLimiter.hit, change password",
        "RateLimiterUnavailable from RateLimiter.hit, change password, client budget",
        "RateLimiterUnavailable from RateLimiter.hit, login",
        "RateLimiterUnavailable from RateLimiter.hit, login, account bucket",
        "RateLimiterUnavailable from RateLimiter.hit, login, client budget",
    ),
    "api/errors.py:install_error_handlers: add_exception_handler StoreUnavailable": (
        "StoreUnavailable from SessionStore.create, login",
        "StoreUnavailable from SessionStore.get, safe request",
        "StoreUnavailable from SessionStore.revoke, login with a session",
        "StoreUnavailable from SessionStore.revoke, stale session",
        "StoreUnavailable from SessionStore.touch, safe request",
        "StoreUnavailable from SessionStore.touch, unsafe request",
    ),
    # The post-commit `issue_session` of a password change (ADR-0030 §2, H3).
    "api/passwords.py:change_password: except StoreUnavailable": (
        "StoreUnavailable from SessionStore.create, change password",
        "StoreUnavailable from SessionStore.revoke, change password",
    ),
    # Mapped before the `StorageUnavailable` branch (ADR-0031 §4).
    "api/uploads.py:_store: isinstance StorageFull": ("StorageFull from Storage.save, upload",),
    "api/uploads.py:_store: isinstance StorageUnavailable": (
        "StorageUnavailable from Storage.save, upload",
    ),
    "api/uploads.py:download_file: except StorageUnavailable": (
        "StorageUnavailable from Storage.open, download",
    ),
    "api/uploads.py:download_file: isinstance StorageUnavailable": (
        "StorageUnavailable from the first chunk, inline download",
    ),
    "api/write.py:writing: except WriteRefused": (
        "WriteRefused from AccountGuard.before_write, create",
        "WriteRefused from AccountGuard.before_write, delete",
        "WriteRefused from AccountGuard.before_write, delete_selected",
        "WriteRefused from AccountGuard.before_write, update",
        "WriteRefused from AccountManager.set_password, change password",
        "WriteRefused from AccountManager.set_password, set password",
        "WriteRefused from FlagAccountGuard, deleting one's own account",
        "WriteRefused from SessionRevocation.rotate_session_token, sign out everywhere",
        "WriteRefused from a PostWriteCheck, delete",
        "WriteRefused from a PostWriteCheck, update",
        "WriteRefused subclass with an off-contract code, from AccountGuard.before_write",
    ),
    "security/csrf.py:CsrfMiddleware._store_mode: except StoreUnavailable": (
        "StoreUnavailable from SessionStore.get, logout",
        "StoreUnavailable from SessionStore.get, unsafe request",
    ),
}


def _exception_names(node: ast.expr | None) -> list[str]:
    """The names of the five classes, or their base, in an `except` or `isinstance` argument."""
    parts = node.elts if isinstance(node, ast.Tuple) else [node]
    names = [
        part.id if isinstance(part, ast.Name) else part.attr
        for part in parts
        if isinstance(part, ast.Name | ast.Attribute)
    ]
    return [name for name in names if name in _HANDLED_NAMES]


class _SiteFinder(ast.NodeVisitor):
    """Collect `<path>:<qualified function>: <form> <exception>` keys of one module."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.scope: list[str] = []
        self.found: list[str] = []

    def _add(self, form: str, names: list[str]) -> None:
        where = ".".join(self.scope) or "<module>"
        for name in names:
            key = f"{self.path}:{where}: {form} {name}"
            count = sum(1 for k in self.found if k == key or k.startswith(f"{key} #"))
            self.found.append(key if count == 0 else f"{key} #{count + 1}")

    def _scoped(self, node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef) -> None:
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self._scoped(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self._scoped(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self._scoped(node)

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        self._add("except", _exception_names(node.type))
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        called = called_name(node)
        if called == "isinstance" and len(node.args) == 2:
            self._add("isinstance", _exception_names(node.args[1]))
        elif called == "add_exception_handler" and node.args:
            self._add("add_exception_handler", _exception_names(node.args[0]))
        self.generic_visit(node)


def hook_exception_sites(sources: Mapping[str, str]) -> list[str]:
    """Every place in `api/` and `security/` that catches or maps the five classes or their base.

    `FastStudioError` counts: a handler of it also catches the five (ADR-0030 §2),
    so it must be pinned like a handler of one of them.
    """
    found: list[str] = []
    for path, text in sorted(sources.items()):
        if path.startswith(_HANDLER_DIRS):
            finder = _SiteFinder(path)
            finder.visit(ast.parse(text))
            found += finder.found
    return sorted(found)


def check_hook_coverage(
    sites: Iterable[str], scenarios: Mapping[str, Mapping[str, object]]
) -> None:
    """Raise unless every class has a scenario and every handler site is covered.

    A site found in the source without an entry in `HANDLER_SCENARIOS` is a new
    handler nobody pinned; an entry without a site is a handler that is gone.
    """
    missing = [
        e for e in HOOK_EXCEPTIONS if not any(s["exception"] == e for s in scenarios.values())
    ]
    if missing:
        msg = f"no http_hook_exceptions scenario for {', '.join(missing)}"
        raise RuntimeError(msg)
    found = set(sites)
    uncovered = sorted(found - set(HANDLER_SCENARIOS))
    if uncovered:
        msg = f"handlers not covered by an http_hook_exceptions scenario: {uncovered}"
        raise RuntimeError(msg)
    gone = sorted(set(HANDLER_SCENARIOS) - found)
    if gone:
        msg = f"HANDLER_SCENARIOS lists handlers that are no longer in the source: {gone}"
        raise RuntimeError(msg)
    for site, names in HANDLER_SCENARIOS.items():
        exception = site.split(" #")[0].rsplit(" ", 1)[-1]
        for name in names:
            if scenarios.get(name, {}).get("exception") != exception:
                msg = f"{site}: no {exception} scenario {name!r}"
                raise RuntimeError(msg)


#: Names of the exceptions the patched hooks raised during the current request.
_RAISED: list[str] = []


def _raising(exception: BaseException, recorded: str | None = None) -> Callable[..., Any]:
    """A replacement for a hook or host method that raises `exception`.

    It is recorded under `recorded` (a host subclass counts as its base class),
    else under its own class name.
    """

    async def raises(*args: object, **kwargs: object) -> Any:
        del args, kwargs
        _RAISED.append(recorded or type(exception).__name__)
        raise exception

    return raises


def _recording(method: Callable[..., Awaitable[Any]]) -> Callable[..., Any]:
    """`method` unchanged, except that what it raises is recorded in `_RAISED`."""

    async def records(*args: object, **kwargs: object) -> Any:
        try:
            return await method(*args, **kwargs)
        except Exception as exc:
            _RAISED.append(type(exc).__name__)
            raise

    return records


def _raising_for(
    method: Callable[[str], Awaitable[Any]], exception: BaseException, key_part: str
) -> Callable[[str], Awaitable[Any]]:
    """`method(key)` unchanged, except that it raises `exception` for keys holding `key_part`."""

    async def raises(key: str) -> Any:
        if key_part in key:
            _RAISED.append(type(exception).__name__)
            raise exception
        return await method(key)

    return raises


def _returning(value: object) -> Callable[..., Any]:
    """A replacement for a host method that returns `value`."""

    async def returns(*args: object, **kwargs: object) -> object:
        del args, kwargs
        return value

    return returns


class _FailingChunks:
    """A file whose first read raises `StorageUnavailable`, as a lost backend would."""

    def __aiter__(self) -> _FailingChunks:
        return self

    async def __anext__(self) -> bytes:
        _RAISED.append("StorageUnavailable")
        raise storage.StorageUnavailable(HOST_TEXT)

    async def aclose(self) -> None:
        return None


def _message(code: str, message: str) -> str:
    """Whether a refusal shows the host's text, the code's generic text or another one."""
    if message == HOST_TEXT:
        return "host text"
    generic = api_errors._MESSAGES.get(typing.cast("contract.ErrorCode", code))
    if generic is not None and message == translate(generic, "en"):
        return "generic text"
    return "other text"


def describe_hook_response(response: httpx.Response, exception: str) -> dict[str, object]:
    """Status, error code, the host's message, `Retry-After` and cookies of one answer."""
    out: dict[str, object] = {"status": response.status_code}
    if response.headers.get("content-type") == "application/json" and response.status_code >= 400:
        error = response.json()["error"]
        out["code"] = error["code"]
        if exception in _HOST_TEXT_EXCEPTIONS:
            out["message"] = _message(error["code"], error["message"])
    if "retry-after" in response.headers:
        out["retry_after"] = response.headers["retry-after"]
    cookies = [_cookie(value) for value in response.headers.get_list("set-cookie")]
    if cookies:
        out["cookies"] = sorted(
            f"{c['name']} {'cleared' if c['cleared'] else 'set'}" for c in cookies
        )
    return out


class _Hooks:
    """Scenarios of one exception class on one pinned site, one request each."""

    def __init__(self, site: Site, exception: str, scenarios: dict[str, dict[str, object]]) -> None:
        self.site = site
        self.exception = exception
        self.scenarios = scenarios
        self.context = site.admin._sub_app.state.faststudio

    @asynccontextmanager
    async def signed_in(self) -> AsyncIterator[httpx.AsyncClient]:
        async with client(self.site.app) as http:
            await sign_in(http)
            yield http

    @staticmethod
    def csrf(http: httpx.AsyncClient) -> dict[str, str]:
        return {CSRF_HEADER: http.cookies[CSRF_COOKIE]}

    async def __call__(
        self,
        name: str,
        http: httpx.AsyncClient,
        method: str,
        path: str,
        patches: Iterable[contextlib.AbstractContextManager[object]],
        **kwargs: Any,
    ) -> httpx.Response:
        if name in self.scenarios or not name.startswith(f"{self.exception} "):
            msg = f"bad scenario name {name!r}"  # pragma: no cover - a typo in this module
            raise RuntimeError(msg)
        _RAISED.clear()
        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            response = await http.request(method, path, **kwargs)
        if self.exception not in _RAISED:  # the request failed before the hook ran
            msg = f"{name}: no {self.exception} was raised ({response.status_code})"
            raise RuntimeError(msg)
        self.scenarios[name] = {
            "exception": self.exception,
            "request": f"{method} {path.removeprefix(BASE_URL)}",
            **describe_hook_response(response, self.exception),
        }
        return response

    async def create_account(self, http: httpx.AsyncClient) -> str:
        """A second admin account, for the routes that refuse one's own."""
        response = await http.post(
            f"{API}/models/{USERS}/items",
            json={"username": "other", "is_active": True},
            headers=self.csrf(http),
        )
        if response.status_code != 201:  # pragma: no cover - the pins cannot be built
            msg = f"account creation failed: {response.status_code} {response.text}"
            raise RuntimeError(msg)
        return str(response.json()["pk"])


async def _action_refused(hooks: _Hooks) -> None:
    run = f"{API}/models/books/actions/publish"
    for name, message in (
        ("ActionRefused from an action", HOST_TEXT),
        ("ActionRefused from an action, message not a str", typing.cast("str", 42)),
    ):
        async with hooks.signed_in() as http:
            hook = patch.object(
                sys.modules[__name__], "_publish_hook", _raising(ActionRefused(message))
            )
            await hooks(
                name, http, "POST", run, [hook], json={"pks": ["1"]}, headers=hooks.csrf(http)
            )


class _SquattingRefusal(WriteRefused):
    """A host subclass that skips `WriteRefused.__init__` to send another code (H5)."""

    def __init__(self) -> None:
        Exception.__init__(self, "conflict")
        self.code = "conflict"  # type: ignore[assignment]  # off-contract on purpose
        self.message = HOST_TEXT


async def _write_refused(hooks: _Hooks) -> None:
    refused = WriteRefused("last_admin", HOST_TEXT)
    squatting = _raising(_SquattingRefusal(), "WriteRefused")
    guard = hooks.context.capabilities.account_guard
    accounts = hooks.context.capabilities.accounts
    revocation = hooks.context.capabilities.session_revocation
    users = f"{API}/models/{USERS}/items"
    before_write = patch.object(guard, "before_write", _raising(refused))

    async def check_refuses(*args: object, **kwargs: object) -> Callable[[], Awaitable[None]]:
        del args, kwargs
        return _raising(refused)

    post_write = patch.object(guard, "before_write", check_refuses)
    async with hooks.signed_in() as http:
        csrf = hooks.csrf(http)
        other = await hooks.create_account(http)
        guarded = [
            ("create", "POST", users, {"json": {"username": "refused"}}),
            ("update", "PATCH", f"{users}/1", {"json": {"email": "root@example.com"}}),
            ("delete", "DELETE", f"{users}/1", {}),
        ]
        for action_name, method, path, body in guarded:
            await hooks(
                f"WriteRefused from AccountGuard.before_write, {action_name}",
                http,
                method,
                path,
                [before_write],
                headers=csrf,
                **body,
            )
        for action_name, method, path, body in guarded[1:]:
            await hooks(
                f"WriteRefused from a PostWriteCheck, {action_name}",
                http,
                method,
                path,
                [post_write],
                headers=csrf,
                **body,
            )
        # Hosts may offer `delete_selected` on their account model; the pinned
        # users admin does not, so the guard covers `books` for this request.
        original = guard.guards
        await hooks(
            "WriteRefused from AccountGuard.before_write, delete_selected",
            http,
            "POST",
            f"{API}/models/books/actions/delete_selected",
            [
                before_write,
                patch.object(guard, "guards", lambda model: model is Book or original(model)),
            ],
            json={"pks": ["1"]},
            headers=csrf,
        )
        await hooks(
            "WriteRefused from an action",
            http,
            "POST",
            f"{API}/models/books/actions/publish",
            [patch.object(sys.modules[__name__], "_publish_hook", _raising(refused))],
            json={"pks": ["1"]},
            headers=csrf,
        )
        # A code outside RefusalCode is a 500 at both mapping sites (ADR-0030 §2).
        await hooks(
            "WriteRefused subclass with an off-contract code, from AccountGuard.before_write",
            http,
            "PATCH",
            f"{users}/1",
            [patch.object(guard, "before_write", squatting)],
            json={"email": "root@example.com"},
            headers=csrf,
        )
        await hooks(
            "WriteRefused subclass with an off-contract code, from an action",
            http,
            "POST",
            f"{API}/models/books/actions/publish",
            [patch.object(sys.modules[__name__], "_publish_hook", squatting)],
            json={"pks": ["1"]},
            headers=csrf,
        )
        await hooks(
            "WriteRefused from AccountManager.set_password, set password",
            http,
            "POST",
            f"{users}/{other}/password",
            [patch.object(accounts, "set_password", _raising(refused))],
            json={"new_password": _NEW_PASSWORD},
            headers=csrf,
        )
        await hooks(
            "WriteRefused from AccountManager.set_password, change password",
            http,
            "POST",
            f"{API}/auth/password",
            [patch.object(accounts, "set_password", _raising(refused))],
            json={"current_password": PASSWORD, "new_password": _NEW_PASSWORD},
            headers=csrf,
        )
        await hooks(
            "WriteRefused from SessionRevocation.rotate_session_token, sign out everywhere",
            http,
            "POST",
            f"{API}/auth/sign-out-everywhere",
            [patch.object(revocation, "rotate_session_token", _raising(refused))],
            headers=csrf,
        )
        await hooks(
            "WriteRefused from FlagAccountGuard, deleting one's own account",
            http,
            "DELETE",
            f"{users}/1",
            [patch.object(guard, "before_write", _recording(guard.before_write))],
            headers=csrf,
        )


_PNG = {"content-type": "image/png", api_uploads.FILENAME_HEADER: "cover.png"}


async def _upload(hooks: _Hooks, http: httpx.AsyncClient) -> str:
    response = await http.post(
        f"{API}/models/books/fields/cover/upload",
        content=_theme_files.PNG,
        headers={**hooks.csrf(http), **_PNG},
    )
    if response.status_code != 201:  # pragma: no cover - the pins cannot be built
        msg = f"upload failed: {response.status_code}"
        raise RuntimeError(msg)
    return str(response.json()["token"])


async def _storage_unavailable(hooks: _Hooks) -> None:
    store = hooks.context.storage
    unavailable = storage.StorageUnavailable(HOST_TEXT)
    files = f"{API}/models/books/items/1/files/cover"

    async def failing_file(*args: object, **kwargs: object) -> _FailingChunks:
        del args, kwargs
        return _FailingChunks()

    async with hooks.signed_in() as http:
        csrf = hooks.csrf(http)
        await hooks(
            "StorageUnavailable from Storage.save, upload",
            http,
            "POST",
            f"{API}/models/books/fields/cover/upload",
            [patch.object(store, "save", _raising(unavailable))],
            content=_theme_files.PNG,
            headers={**csrf, **_PNG},
        )
        book = f"{API}/models/books/items/1"
        await http.patch(book, json={"cover": await _upload(hooks, http)}, headers=csrf)
        await hooks(
            "StorageUnavailable from Storage.open, download",
            http,
            "GET",
            files,
            [patch.object(store, "open", _raising(unavailable))],
        )
        await hooks(
            "StorageUnavailable from the first chunk, inline download",
            http,
            "GET",
            f"{files}?inline=1",
            [patch.object(store, "open", failing_file)],
        )
        await hooks(
            "StorageUnavailable while streaming a download",
            http,
            "GET",
            files,
            [patch.object(store, "open", failing_file)],
        )
        await hooks(
            "StorageUnavailable from Storage.delete, replacing a file",
            http,
            "PATCH",
            book,
            [patch.object(store, "delete", _raising(unavailable))],
            json={"cover": await _upload(hooks, http)},
            headers=csrf,
        )


async def _storage_full(hooks: _Hooks) -> None:
    """A host storage with its own quota (ADR-0031 §4)."""
    store = hooks.context.storage
    async with hooks.signed_in() as http:
        await hooks(
            "StorageFull from Storage.save, upload",
            http,
            "POST",
            f"{API}/models/books/fields/cover/upload",
            [patch.object(store, "save", _raising(storage.StorageFull(HOST_TEXT)))],
            content=_theme_files.PNG,
            headers={**hooks.csrf(http), **_PNG},
        )


async def _store_unavailable(hooks: _Hooks) -> None:
    store = hooks.context.session_store
    unavailable = StoreUnavailable(HOST_TEXT)

    def failing(method: str) -> contextlib.AbstractContextManager[object]:
        return patch.object(store, method, _raising(unavailable))

    for method, kind, path, request in (
        ("get", "safe request", f"{API}/auth/me", "GET"),
        ("get", "unsafe request", f"{API}/models/books/items/1", "PATCH"),
        ("get", "logout", f"{API}/auth/logout", "POST"),
        ("revoke", "logout", f"{API}/auth/logout", "POST"),
    ):
        async with hooks.signed_in() as http:
            body = {"json": {"title": "First"}} if request == "PATCH" else {}
            await hooks(
                f"StoreUnavailable from SessionStore.{method}, {kind}",
                http,
                request,
                path,
                [failing(method)],
                headers=hooks.csrf(http),
                **body,
            )
    login = {"username": USERNAME, "password": PASSWORD}
    async with client(hooks.site.app) as http:
        token = await anonymous_token(http)
        await hooks(
            "StoreUnavailable from SessionStore.create, login",
            http,
            "POST",
            f"{API}/auth/login",
            [failing("create")],
            json=login,
            headers={CSRF_HEADER: token},
        )
    async with hooks.signed_in() as http:
        await hooks(
            "StoreUnavailable from SessionStore.revoke, login with a session",
            http,
            "POST",
            f"{API}/auth/login",
            [failing("revoke")],
            json=login,
            headers=hooks.csrf(http),
        )
    backend = hooks.context.auth_backend
    async with hooks.signed_in() as http:
        # The account is gone (no user loaded): the stored session is revoked.
        await hooks(
            "StoreUnavailable from SessionStore.revoke, stale session",
            http,
            "GET",
            f"{API}/auth/me",
            [failing("revoke"), patch.object(backend, "get_user", _returning(None))],
        )
    async with hooks.signed_in() as http:
        other = await hooks.create_account(http)
        await hooks(
            "StoreUnavailable from SessionStore.revoke_account, set password",
            http,
            "POST",
            f"{API}/models/{USERS}/items/{other}/password",
            [failing("revoke_account")],
            json={"new_password": _NEW_PASSWORD},
            headers=hooks.csrf(http),
        )
    async with hooks.signed_in() as http:
        await hooks(
            "StoreUnavailable from SessionStore.revoke_account, sign out everywhere",
            http,
            "POST",
            f"{API}/auth/sign-out-everywhere",
            [failing("revoke_account")],
            headers=hooks.csrf(http),
        )
    # Last: both change the pinned password, committed before the store is asked.
    async with hooks.signed_in() as http:
        await hooks(
            "StoreUnavailable from SessionStore.revoke_account, change password",
            http,
            "POST",
            f"{API}/auth/password",
            [failing("revoke_account")],
            json={"current_password": PASSWORD, "new_password": _NEW_PASSWORD},
            headers=hooks.csrf(http),
        )
        # 204 with the session ended (ADR-0030 §2, H3): the next scenario signs in again.
        await hooks(
            "StoreUnavailable from SessionStore.create, change password",
            http,
            "POST",
            f"{API}/auth/password",
            [failing("create")],
            json={"current_password": _NEW_PASSWORD, "new_password": PASSWORD},
            headers=hooks.csrf(http),
        )
    async with hooks.signed_in() as http:
        # The presented session, revoked inside `start_store_session`.
        await hooks(
            "StoreUnavailable from SessionStore.revoke, change password",
            http,
            "POST",
            f"{API}/auth/password",
            [failing("revoke")],
            json={"current_password": PASSWORD, "new_password": _NEW_PASSWORD},
            headers=hooks.csrf(http),
        )
    await _store_touch_unavailable(hooks.scenarios)


#: The idle timeout of the `SessionStore.touch` site, and how far its clock moves
#: on: past a quarter of the timeout (activity is due) but not past the timeout.
IDLE_TIMEOUT = 600
_IDLE_STEP = 200


async def _store_touch_unavailable(scenarios: dict[str, dict[str, object]]) -> None:
    """`SessionStore.touch` (H7, ADR-0030 §7) on a site with an idle timeout.

    The store records activity at most once per refresh window, so the
    request runs `_IDLE_STEP` seconds after the sign-in on the session
    manager's clock (the store keeps its own, real clock).
    """
    async with build_site(session_idle_timeout=IDLE_TIMEOUT) as site:
        hooks = _Hooks(site, "StoreUnavailable", scenarios)
        sessions = hooks.context.sessions
        store = hooks.context.session_store
        for kind, method, body in (
            ("safe request", "GET", {}),
            ("unsafe request", "PATCH", {"json": {"title": "Touched"}}),
        ):
            later = patch.object(sessions, "_clock", lambda: time.time() + _IDLE_STEP)
            failing = patch.object(store, "touch", _raising(StoreUnavailable(HOST_TEXT)))
            async with hooks.signed_in() as http:
                await hooks(
                    f"StoreUnavailable from SessionStore.touch, {kind}",
                    http,
                    method,
                    f"{API}/auth/me" if method == "GET" else f"{API}/models/books/items/1",
                    [later, failing],
                    headers=hooks.csrf(http),
                    **body,
                )


async def _limiter_unavailable(hooks: _Hooks) -> None:
    limiter = hooks.context.rate_limiter
    unavailable = RateLimiterUnavailable(HOST_TEXT)
    login = {"username": USERNAME, "password": PASSWORD}
    for method in ("hit", "reset"):
        async with client(hooks.site.app) as http:
            token = await anonymous_token(http)
            await hooks(
                f"RateLimiterUnavailable from RateLimiter.{method}, login",
                http,
                "POST",
                f"{API}/auth/login",
                [patch.object(limiter, method, _raising(unavailable))],
                json=login,
                headers={CSRF_HEADER: token},
            )
    # The two other buckets a sign-in counts against: the client's budget across
    # all usernames (its own limiter) and, once the username matched an
    # account, that account's bucket (H7, ADR-0030 §7).
    client_limiter = hooks.context.client_rate_limiter
    account = patch.object(limiter, "hit", _raising_for(limiter.hit, unavailable, "#"))
    for name, patcher in (
        ("login, client budget", patch.object(client_limiter, "hit", _raising(unavailable))),
        ("login, account bucket", account),
    ):
        async with client(hooks.site.app) as http:
            token = await anonymous_token(http)
            await hooks(
                f"RateLimiterUnavailable from RateLimiter.hit, {name}",
                http,
                "POST",
                f"{API}/auth/login",
                [patcher],
                json=login,
                headers={CSRF_HEADER: token},
            )
    async with hooks.signed_in() as http:
        await hooks(
            "RateLimiterUnavailable from RateLimiter.hit, change password, client budget",
            http,
            "POST",
            f"{API}/auth/password",
            [patch.object(client_limiter, "hit", _raising(unavailable))],
            json={"current_password": PASSWORD, "new_password": _NEW_PASSWORD},
            headers=hooks.csrf(http),
        )
    # `reset` last: the new password is committed before the limiter is asked.
    for method in ("hit", "reset"):
        async with hooks.signed_in() as http:
            await hooks(
                f"RateLimiterUnavailable from RateLimiter.{method}, change password",
                http,
                "POST",
                f"{API}/auth/password",
                [patch.object(limiter, method, _raising(unavailable))],
                json={"current_password": PASSWORD, "new_password": _NEW_PASSWORD},
                headers=hooks.csrf(http),
            )


#: One group of scenarios per class, each on a fresh site (fresh rate limits).
_HOOK_GROUPS: dict[str, Callable[[_Hooks], Awaitable[None]]] = {
    "ActionRefused": _action_refused,
    "WriteRefused": _write_refused,
    "StorageUnavailable": _storage_unavailable,
    "StoreUnavailable": _store_unavailable,
    "RateLimiterUnavailable": _limiter_unavailable,
    "StorageFull": _storage_full,
}


async def hook_scenarios(only: Iterable[str] = HOOK_EXCEPTIONS) -> dict[str, dict[str, object]]:
    """Run the scenarios of the classes in `only`, each class on a fresh pinned site."""
    scenarios: dict[str, dict[str, object]] = {}
    for exception in only:
        async with build_site() as site:
            await _HOOK_GROUPS[exception](_Hooks(site, exception, scenarios))
    return scenarios


def hook_exceptions_table(
    scenarios: Mapping[str, Mapping[str, object]], sources: Mapping[str, str]
) -> dict[str, Any]:
    """Build `http_hook_exceptions`; raises on a class or handler site without a scenario."""
    sites = hook_exception_sites(sources)
    check_hook_coverage(sites, scenarios)
    return {
        "handlers": {site: sorted(HANDLER_SCENARIOS[site]) for site in sites},
        "scenarios": {name: dict(scenario) for name, scenario in sorted(scenarios.items())},
    }


def collect_hook_exceptions() -> dict[str, Any]:
    return hook_exceptions_table(asyncio.run(hook_scenarios()), source_files())


TABLES: dict[str, Callable[[], object]] = {
    "http_errors": collect_errors,
    "http_headers": collect_headers,
    "http_hook_exceptions": collect_hook_exceptions,
    "http_limits": collect_limits,
    "http_routes": collect_routes,
}
