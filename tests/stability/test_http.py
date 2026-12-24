"""The HTTP pins notice the changes they exist for (ADR-0029 §1.2, plan v1.0 §2.1).

Each test changes the code or the app the way an unreviewed change would and
checks that the collector's output moves. `test_pins.py` compares the
unchanged output with the committed tables.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any

import pytest
from fastapi import FastAPI, Query, Request
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from faststudio.api._deps import DbSession, ModelDep
from faststudio.api.models import list_items
from faststudio.query import _params as query_params
from faststudio.query._params import parse_list_params
from faststudio.security import headers as security_headers
from tests.stability import _http
from tests.stability._http import (
    Site,
    build_site,
    describe_route,
    endpoint_reads,
    errors_table,
    flat_routes,
    routes_table,
    session_probe,
    source_files,
)


def _run(coroutine: Coroutine[Any, Any, dict[str, Any]]) -> dict[str, Any]:
    return asyncio.run(coroutine)


def _routes(mutate: Callable[[Site], None] = lambda _: None) -> dict[str, Any]:
    """`http_routes` of the pinned site after `mutate`, without the second (stateless) probe."""

    async def collect() -> dict[str, Any]:
        async with build_site() as site:
            mutate(site)
            probe = await session_probe(site)
            described = [describe_route(r) for r in flat_routes(site.admin._sub_app.routes)]
        return routes_table(described, probe, probe, [])

    return _run(collect())


def _replace_route(site: Site, name: str, new: BaseRoute | None) -> None:
    """Replace (or drop) the route called `name` in this app only.

    Recent FastAPI keeps included routers as shared module-level objects
    (`original_router`): the app's routes are flattened into a list of its
    own first, so no other app or test sees the change.
    """
    routes = site.admin._sub_app.router.routes
    flat = flat_routes(routes)
    assert [getattr(r, "name", None) for r in flat].count(name) == 1, name
    replaced = [new if getattr(r, "name", None) == name else r for r in flat]
    routes[:] = [r for r in replaced if r is not None]


def _by_name(table: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {route["name"]: route for route in table["routes"]}


# --------------------------------------------------------------------------- http_routes


def test_a_dropped_route_changes_http_routes() -> None:
    before = _by_name(_routes())
    after = _by_name(_routes(lambda site: _replace_route(site, "item_links", None)))
    assert set(before) - set(after) == {"item_links"}
    assert {name: before[name] for name in after} == after
    assert _by_name(_routes()) == before  # the change stayed in that one app


async def download_file(
    request: Request,
    registered: ModelDep,
    pk: str,
    field: str,
    session: DbSession,
    *,
    inline: str | None = "1",
) -> None:
    """`faststudio.api.uploads.download_file` with another `inline` default."""
    del request, registered, pk, field, session, inline


def test_a_changed_query_default_changes_http_routes() -> None:
    def swap(site: Site) -> None:
        old = next(
            r
            for r in flat_routes(site.admin._sub_app.routes)
            if getattr(r, "name", None) == "download_file"
        )
        assert isinstance(old, APIRoute)
        new = APIRoute(old.path, download_file, methods=["GET"], dependencies=old.dependencies)
        _replace_route(site, "download_file", new)

    before = _by_name(_routes())["download_file"]
    after = _by_name(_routes(swap))["download_file"]
    assert before["query"] == [
        {
            "alias": "inline",
            "default": None,
            "name": "inline",
            "required": False,
            "type": "str | None",
        }
    ]
    assert after == {**before, "query": [{**before["query"][0], "default": "1"}]}
    assert _by_name(_routes())["download_file"] == before  # the change stayed in that one app


def test_query_constraints_are_recorded() -> None:
    app = FastAPI()

    @app.get("/x")
    async def endpoint(
        page: int = Query(1, ge=1, le=9),
        q: str | None = Query(None, max_length=200, alias="search"),
        sort: str = Query(..., pattern="^[a-z]+$"),
    ) -> None:
        del page, q, sort

    route = next(r for r in app.routes if getattr(r, "name", None) == "endpoint")
    assert describe_route(route)["query"] == [
        {
            "alias": "page",
            "default": 1,
            "ge": 1,
            "le": 9,
            "name": "page",
            "required": False,
            "type": "int",
        },
        {
            "alias": "search",
            "default": None,
            "max_length": 200,
            "name": "q",
            "required": False,
            "type": "str | None",
        },
        {"alias": "sort", "name": "sort", "pattern": "^[a-z]+$", "required": True, "type": "str"},
    ]


def test_only_login_branding_and_the_spa_are_open() -> None:
    """The security expectation behind the `session` column (CLAUDE.md, threat model)."""
    table = _http.collect_routes()
    assert isinstance(table, dict)
    sessions = {route["name"]: route["session"] for route in table["routes"]}
    assert {n for n, s in sessions.items() if s == "open"} == {"login", "branding_file"}
    # With a session store, logout ends whatever session the cookie names, so it
    # answers 204 without one too (ADR-0017 §10); CSRF still applies.
    assert {n for n, s in sessions.items() if s not in {"open", "required"}} == {"logout"}
    assert sessions["logout"] == "required without a session store"
    assert [m["path"] for m in table["mounts"]] == ["/assets"]
    assert all(row["status"] != 401 for row in table["serving"])


# --------------------------------------------------------------------------- http_errors


def _errors_with(path: str, old: str, new: str) -> dict[str, Any]:
    sources = source_files()
    assert sources[path].count(old) == 1, (path, old)
    return errors_table({**sources, path: sources[path].replace(old, new)})


def test_a_changed_error_status_changes_http_errors() -> None:
    before = errors_table(source_files())
    after = _errors_with(
        "api/export.py", 'ApiError(422, "export_too_large"', 'ApiError(400, "export_too_large"'
    )
    assert before["codes"]["export_too_large"] == [422]
    assert after["codes"]["export_too_large"] == [400]
    assert {**after, "codes": {**after["codes"], "export_too_large": [422]}} == before


def test_a_changed_issue_type_changes_http_errors() -> None:
    after = _errors_with("api/uploads.py", '"inline")', '"inline_flag")')
    assert "inline_flag" in after["issue_types"]
    assert "inline" not in after["issue_types"]


def test_a_changed_http_exception_mapping_changes_http_errors() -> None:
    after = _errors_with("api/errors.py", '    429: "rate_limited",\n', "")
    assert "429" not in after["http_exception_codes"]


@pytest.mark.parametrize(
    "line",
    [
        "raise ApiError(409, refusal.reason)",  # a code from a variable
        "raise ApiError(status, 'conflict')",  # a status from a variable
        "raise ApiError(409, 'gone_away')",  # not an ErrorCode
        "Issue(loc=[], msg='', type=kind_of(x))",  # an issue type from a call
        "raise ApiError(*args)",  # review M67-3: unpacked arguments
        "raise ApiError(404, **options)",
        "raise ApiError(code='not_found')",  # no status at all
        "return error_response(status_code=404)",  # no code at all
        "raise ApiError()",
    ],
)
def test_an_unpinnable_error_fails_the_collector(line: str) -> None:
    sources = source_files()
    with pytest.raises(RuntimeError):
        errors_table({**sources, "api/extra.py": f"def f():\n    {line}\n"})


@pytest.mark.parametrize(
    "keyword_form",
    [
        'raise ApiError(status_code=410, code="not_found")',
        'raise ApiError(code="not_found", status_code=410)',
        'raise ApiError(410, code="not_found")',
    ],
)
def test_keyword_arguments_are_read(keyword_form: str) -> None:
    """Review M67-3: the keyword form of a call used to be skipped."""
    after = _errors_with("api/dashboard.py", 'raise ApiError(404, "not_found")', keyword_form)
    assert after["codes"]["not_found"] == [404, 410]


def test_the_keyword_form_of_the_same_call_changes_nothing() -> None:
    same = _errors_with(
        "api/dashboard.py",
        'raise ApiError(404, "not_found")',
        'raise ApiError(status_code=404, code="not_found")',
    )
    assert same == errors_table(source_files())


def test_error_response_keywords_are_read() -> None:
    after = _errors_with(
        "api/errors.py",
        'return error_response(400, "invalid_query", locale=scope_locale(request.scope))',
        'return error_response(code="invalid_query", status_code=418, locale="en")',
    )
    assert 418 in after["codes"]["invalid_query"]


def test_every_error_code_is_emitted() -> None:
    table = errors_table(source_files())
    assert all(table["codes"].values()), table["codes"]


# --------------------------------------------------------------------------- http_limits


def test_a_changed_limit_changes_http_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _http.limits_table()
    monkeypatch.setattr(query_params, "MAX_QUERY_LENGTH", 100)
    after = _http.limits_table()
    assert before["list"]["q_max_length"] == 200
    assert after["list"]["q_max_length"] == 100


# --------------------------------------------------------------------------- http_headers


def test_a_changed_security_header_changes_http_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _http.collect_headers()
    monkeypatch.setitem(security_headers.STATIC_HEADERS, "Referrer-Policy", "no-referrer")
    after = _http.collect_headers()
    assert isinstance(before, dict)
    assert isinstance(after, dict)
    assert before["common_headers"]["referrer-policy"] == "same-origin"
    assert after["common_headers"]["referrer-policy"] == "no-referrer"
    assert {**after, "common_headers": before["common_headers"]} == before


def test_headers_cover_the_documented_behaviour() -> None:
    table = _http.collect_headers()
    assert isinstance(table, dict)
    scenarios = table["scenarios"]
    assert scenarios["API JSON, Accept-Language ru"]["headers"]["content-language"] == "ru"
    assert scenarios["API JSON, Accept-Language ru"]["headers"]["vary"] == "Accept-Language"
    assert "vary" not in scenarios["export csv"]["headers"]
    for name in ("download", "download inline", "branding file"):
        assert scenarios[name]["headers"]["content-security-policy"] == table["download_csp"]
    assert scenarios["upload without X-FastStudio-Filename"]["issues"] == [
        {"loc": ["header", "X-FastStudio-Filename"], "type": "filename"}
    ]
    assert scenarios["unsafe request without X-FastStudio-CSRF"]["code"] == "csrf_failed"
    assert "strict-transport-security" not in scenarios["SPA shell over plain HTTP"]["headers"]


# --------------------------------------------------------------------------- endpoint_reads


async def reads_the_list_parser(request: Request, registered: ModelDep) -> None:
    """The known pattern: `request.query_params.multi_items()` straight into a parser."""
    parse_list_params(request.query_params.multi_items(), registered, 10, max_list_offset=1)


async def reads_one_parameter(request: Request) -> object:
    return request.query_params["q"]


async def reads_with_get(request: Request) -> object:
    return request.query_params.get("q")


async def keeps_the_items(request: Request, registered: ModelDep) -> None:
    items = request.query_params.multi_items()
    parse_list_params(items, registered, 10, max_list_offset=1)


async def iterates(request: Request) -> object:
    return dict(request.query_params)


async def _helper(request: Request) -> object:
    return request.query_params.multi_items()


async def reads_through_a_helper(request: Request) -> object:
    return await _helper(request)


async def parses_in_another_module(
    request: Request, registered: ModelDep, session: DbSession
) -> object:
    return await list_items(request, registered, session)


def test_the_known_parser_pattern_is_read() -> None:
    assert endpoint_reads(reads_the_list_parser) == {
        "body": [],
        "query": ["filter[<field>]", "ordering", "page", "page_size", "parent", "q", "related_to"],
    }


@pytest.mark.parametrize(
    "endpoint",
    [
        reads_one_parameter,
        reads_with_get,
        keeps_the_items,
        iterates,
        reads_through_a_helper,
        parses_in_another_module,
    ],
)
def test_other_query_reads_fail_the_collector(endpoint: Callable[..., object]) -> None:
    """Review M67-4: a parameter read outside the known parsers would be missed."""
    with pytest.raises(RuntimeError, match="query"):
        endpoint_reads(endpoint)
