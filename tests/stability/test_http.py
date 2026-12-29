"""The HTTP pins notice the changes they exist for (ADR-0029 §1.2, plan v1.0 §2.1).

Each test changes the code or the app the way an unreviewed change would and
checks that the collector's output moves. `test_pins.py` compares the
unchanged output with the committed tables.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import time
from collections.abc import Callable, Coroutine
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import FastAPI, Query, Request
from fastapi.routing import APIRoute
from starlette.routing import BaseRoute

from faststudio import registry
from faststudio.api import auth as api_auth
from faststudio.api import write as api_write
from faststudio.api._deps import DbSession, ModelDep
from faststudio.api.errors import ApiError
from faststudio.api.models import list_items
from faststudio.auth.session import SessionManager
from faststudio.query import _params as query_params
from faststudio.query._params import parse_list_params
from faststudio.schemas.contract import ErrorCode
from faststudio.security import headers as security_headers
from faststudio.security.rate_limit import RateLimiterUnavailable
from faststudio.sessions import StoreUnavailable
from tests.stability import _http
from tests.stability._http import (
    Site,
    build_site,
    check_hook_coverage,
    describe_route,
    endpoint_reads,
    errors_table,
    flat_routes,
    hook_exception_sites,
    routes_table,
    session_probe,
)
from tests.stability._source import source_files
from tests.stability._tables import path_for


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


@pytest.mark.parametrize(
    ("constant", "key", "pinned"),
    [
        ("_MAX_HELP_TEXT_LENGTH", "help_text_max_length", 500),
        ("_MAX_NAME_LENGTH", "label_max_length", 100),
    ],
)
def test_a_changed_model_admin_cap_changes_http_limits(
    monkeypatch: pytest.MonkeyPatch, constant: str, key: str, pinned: int
) -> None:
    """ADR-0030 §5: the `register()` caps are pinned (M69)."""
    before = _http.limits_table()
    monkeypatch.setattr(registry, constant, pinned - 1)
    after = _http.limits_table()
    assert before["model_admin"][key] == pinned
    assert after["model_admin"][key] == pinned - 1
    assert {**after, "model_admin": before["model_admin"]} == before


def test_the_pinned_caps_are_the_ones_register_enforces() -> None:
    caps = _http.limits_table()["model_admin"]
    assert caps == {
        "help_text_max_length": registry._MAX_HELP_TEXT_LENGTH,
        "label_max_length": registry._MAX_NAME_LENGTH,
    }


def test_a_changed_page_default_changes_http_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Finding 41: the default is read through a public parser, not `_page` itself."""
    assert "._page(" not in inspect.getsource(_http.limits_table)
    page = query_params._page
    monkeypatch.setattr(
        query_params,
        "_page",
        lambda raw, **kwargs: 2 if raw is None else page(raw, **kwargs),
    )
    assert _http.limits_table()["list"]["page_default"] == 2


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


# --------------------------------------------------------------------------- http_hook_exceptions


def _committed_hooks() -> dict[str, Any]:
    table: dict[str, Any] = json.loads(path_for("http_hook_exceptions").read_text("utf-8"))
    return table


class _StatusMovedError(ApiError):
    """`ApiError` as if `writing` answered its refusals with 400 instead of 409."""

    def __init__(
        self, status_code: int, code: ErrorCode, message: str | None = None, **kwargs: Any
    ) -> None:
        super().__init__(400 if status_code == 409 else status_code, code, message, **kwargs)


def test_a_changed_status_changes_http_hook_exceptions(monkeypatch: pytest.MonkeyPatch) -> None:
    before = _committed_hooks()["scenarios"]
    monkeypatch.setattr(api_write, "ApiError", _StatusMovedError)
    after = _http.collect_hook_exceptions()["scenarios"]
    refused = {name for name, s in before.items() if s["exception"] == "WriteRefused"}
    # The 409s move; an off-contract code (ADR-0030 §2, H5) stays a 500.
    refusals = {name for name in refused if before[name]["status"] == 409}
    assert len(refusals) == 11
    assert {before[name]["status"] for name in refused - refusals} == {500}
    assert {name for name in before if after[name] != before[name]} == refusals
    for name in refusals:
        assert after[name] == {**before[name], "status": 400}


def test_hook_exceptions_cover_the_documented_behaviour() -> None:
    scenarios = _committed_hooks()["scenarios"]
    by_class: dict[str, set[tuple[int, str | None]]] = {}
    for scenario in scenarios.values():
        by_class.setdefault(scenario["exception"], set()).add(
            (scenario["status"], scenario.get("code"))
        )
    assert set(by_class) == set(_http.HOOK_EXCEPTIONS)
    assert by_class["ActionRefused"] == {(409, "action_refused")}
    assert scenarios["ActionRefused from an action"]["message"] == "host text"
    assert scenarios["WriteRefused from AccountGuard.before_write, update"] == {
        "code": "last_admin",
        "exception": "WriteRefused",
        "message": "host text",
        "request": "PATCH /api/v1/models/faststudio_user/items/1",
        "status": 409,
    }
    for name in ("RateLimiterUnavailable", "StoreUnavailable", "StorageUnavailable"):
        assert (503, "service_unavailable") in by_class[name], name
    # ADR-0031 §4: a host storage's own quota, mapped before the 503.
    assert by_class["StorageFull"] == {(507, "storage_full")}


def test_post_commit_failures_answer_what_happened() -> None:
    """ADR-0030 §2 (H3): after a commit or verified credentials, nothing answers 503.

    A failed reset keeps the renewed session; a lost session store ends it.
    """
    scenarios = _committed_hooks()["scenarios"]
    renewed = ["faststudio_csrftoken set", "faststudio_session set"]
    ended = ["faststudio_csrftoken set", "faststudio_session cleared"]
    expected = {
        "RateLimiterUnavailable from RateLimiter.reset, login": (200, renewed),
        "RateLimiterUnavailable from RateLimiter.reset, change password": (204, renewed),
        "StoreUnavailable from SessionStore.create, change password": (204, ended),
        "StoreUnavailable from SessionStore.revoke, change password": (204, ended),
    }
    for name, (status, cookies) in expected.items():
        assert (scenarios[name]["status"], scenarios[name]["cookies"]) == (status, cookies), name
        assert "code" not in scenarios[name], name
    # Login has no session yet: a lost store there stays a 503.
    login = scenarios["StoreUnavailable from SessionStore.create, login"]
    assert (login["status"], login["code"]) == (503, "service_unavailable")


def test_off_contract_refusal_codes_are_500_at_both_sites() -> None:
    """ADR-0030 §2 (H5): a subclass skipping `WriteRefused.__init__` gains nothing."""
    scenarios = _committed_hooks()["scenarios"]
    handlers = _committed_hooks()["handlers"]
    for site, name in (
        (
            "api/write.py:writing: except WriteRefused",
            "WriteRefused subclass with an off-contract code, from AccountGuard.before_write",
        ),
        (
            "api/actions.py:_run_host_action: except WriteRefused",
            "WriteRefused subclass with an off-contract code, from an action",
        ),
    ):
        assert name in handlers[site]
        assert scenarios[name]["status"] == 500
        assert scenarios[name]["code"] == "internal_error"
        assert scenarios[name]["message"] == "generic text"


@pytest.fixture(scope="module")
def hook_scenarios() -> dict[str, Any]:
    scenarios: dict[str, Any] = _committed_hooks()["scenarios"]
    return scenarios


def test_the_committed_scenarios_cover_every_handler(hook_scenarios: dict[str, Any]) -> None:
    sites = hook_exception_sites(source_files())
    check_hook_coverage(sites, hook_scenarios)
    assert sites == sorted(_http.HANDLER_SCENARIOS)


_TRY = "try:\n        pass\n    except {}:\n        pass"


@pytest.mark.parametrize(
    ("path", "code"),
    [
        ("api/extra.py", _TRY.format("StorageUnavailable")),
        ("api/extra.py", _TRY.format("(ValueError, sessions.StoreUnavailable)")),
        ("security/extra.py", "return isinstance(exc, (OSError, ActionRefused))"),
        ("api/extra.py", "app.add_exception_handler(RateLimiterUnavailable, on_limiter)"),
        # A second handler in a function that already has one is a new site too.
        ("api/write.py", _TRY.format("WriteRefused")),
        # ADR-0030 §2: the base of all five also catches them (M70).
        ("api/extra.py", _TRY.format("FastStudioError")),
        ("security/extra.py", _TRY.format("(KeyError, exceptions.FastStudioError)")),
        ("api/extra.py", "return isinstance(exc, FastStudioError)"),
    ],
)
def test_an_uncovered_handler_fails_the_collector(
    hook_scenarios: dict[str, Any], path: str, code: str
) -> None:
    sources = source_files()
    extra = f"\n\ndef writing():\n    {code}\n"
    sources = {**sources, path: sources.get(path, "") + extra}
    with pytest.raises(RuntimeError, match="not covered"):
        check_hook_coverage(hook_exception_sites(sources), hook_scenarios)


def test_repeated_handlers_get_their_own_sites() -> None:
    module = (
        "class Mw:\n"
        "    async def f(self, exc):\n"
        "        try:\n            pass\n        except WriteRefused:\n            pass\n"
        "        return isinstance(exc, WriteRefused) or isinstance(exc, WriteRefused)\n"
    )
    sources = {"api/a.py": module, "cli/b.py": module, "contrib/c.py": module}
    assert hook_exception_sites(sources) == [
        "api/a.py:Mw.f: except WriteRefused",
        "api/a.py:Mw.f: isinstance WriteRefused",
        "api/a.py:Mw.f: isinstance WriteRefused #2",
    ]


def test_an_except_fast_studio_error_is_a_hook_site() -> None:
    """ADR-0030 §2: a broad `except FastStudioError` could swallow any of the five."""
    module = (
        "async def handle(exc):\n"
        "    try:\n        pass\n    except FastStudioError:\n        pass\n"
        "    try:\n        pass\n    except ConfigurationError:\n        pass\n"
    )
    sources = {"api/a.py": module, "security/b.py": module, "cli/c.py": module}
    assert hook_exception_sites(sources) == [
        "api/a.py:handle: except FastStudioError",
        "security/b.py:handle: except FastStudioError",
    ]


def test_a_removed_handler_fails_the_collector(hook_scenarios: dict[str, Any]) -> None:
    sources = source_files()
    old = "except StoreUnavailable:"
    assert sources["api/auth.py"].count(old) == 1
    sources = {**sources, "api/auth.py": sources["api/auth.py"].replace(old, "except OSError:")}
    with pytest.raises(RuntimeError, match="no longer in the source"):
        check_hook_coverage(hook_exception_sites(sources), hook_scenarios)


def test_a_class_without_scenarios_fails_the_collector(hook_scenarios: dict[str, Any]) -> None:
    kept = {
        name: s for name, s in hook_scenarios.items() if s["exception"] != "RateLimiterUnavailable"
    }
    with pytest.raises(RuntimeError, match="no http_hook_exceptions scenario for"):
        check_hook_coverage(hook_exception_sites(source_files()), kept)


def test_a_missing_mapped_scenario_fails_the_collector(hook_scenarios: dict[str, Any]) -> None:
    kept = dict(hook_scenarios)
    del kept["StoreUnavailable from SessionStore.revoke, logout"]
    with pytest.raises(RuntimeError, match="no StoreUnavailable scenario"):
        check_hook_coverage(hook_exception_sites(source_files()), kept)


def test_h7_scenarios_answer_503_like_the_other_store_and_limiter_failures(
    hook_scenarios: dict[str, Any],
) -> None:
    """H7 (ADR-0030 §7): `SessionStore.touch` and the other limiter buckets are pinned."""
    for name in (
        "StoreUnavailable from SessionStore.touch, safe request",
        "StoreUnavailable from SessionStore.touch, unsafe request",
        "RateLimiterUnavailable from RateLimiter.hit, login, account bucket",
        "RateLimiterUnavailable from RateLimiter.hit, login, client budget",
        "RateLimiterUnavailable from RateLimiter.hit, change password, client budget",
    ):
        scenario = hook_scenarios[name]
        assert (scenario["status"], scenario["code"]) == (503, "service_unavailable"), name
        assert "cookies" not in scenario, name


def test_a_touch_outage_answers_503_before_the_write_is_committed() -> None:
    """The allowed path (no outage) writes; the outage answers 503 and writes nothing."""

    async def run() -> tuple[int, int, str]:
        async with build_site(session_idle_timeout=_http.IDLE_TIMEOUT) as site:
            context = site.admin._sub_app.state.faststudio
            hooks = _http._Hooks(site, "StoreUnavailable", {})
            book = f"{_http.API}/models/books/items/1"
            async with hooks.signed_in() as http:
                later = patch.object(context.sessions, "_clock", lambda: time.time() + 200)
                failing = patch.object(
                    context.session_store, "touch", _http._raising(StoreUnavailable("x"))
                )
                with later, failing:
                    refused = await http.patch(
                        book, json={"title": "Lost"}, headers=hooks.csrf(http)
                    )
                allowed = await http.patch(book, json={"title": "Kept"}, headers=hooks.csrf(http))
                title = (await http.get(book)).text
            return refused.status_code, allowed.status_code, title

    refused, allowed, title = asyncio.run(run())
    assert (refused, allowed) == (503, 200)
    assert "Kept" in title
    assert "Lost" not in title


def test_a_touch_that_never_runs_fails_the_collector(monkeypatch: pytest.MonkeyPatch) -> None:
    """Mutation: without an activity record due, the touch scenarios cannot be pinned."""
    monkeypatch.setattr(SessionManager, "refresh_due_since", lambda *_a, **_k: False)
    with pytest.raises(RuntimeError, match="no StoreUnavailable was raised"):
        asyncio.run(_http._store_touch_unavailable({}))


def test_a_swallowed_account_bucket_outage_changes_http_hook_exceptions(
    monkeypatch: pytest.MonkeyPatch, hook_scenarios: dict[str, Any]
) -> None:
    """Mutation: an account bucket that ignores its limiter's outage signs the user in."""
    strict = api_auth._check_account_limit

    async def lenient(*args: Any) -> None:
        with contextlib.suppress(RateLimiterUnavailable):
            await strict(*args)

    monkeypatch.setattr(api_auth, "_check_account_limit", lenient)
    after = asyncio.run(_http.hook_scenarios(["RateLimiterUnavailable"]))
    changed = {name for name, scenario in after.items() if hook_scenarios[name] != scenario}
    assert changed == {"RateLimiterUnavailable from RateLimiter.hit, login, account bucket"}
    assert (
        after["RateLimiterUnavailable from RateLimiter.hit, login, account bucket"]["status"] == 200
    )


def test_a_scenario_whose_hook_never_ran_fails_the_collector() -> None:
    async def run() -> None:
        async with build_site() as site:
            hooks = _http._Hooks(site, "StoreUnavailable", {})
            store = site.admin._sub_app.state.faststudio.session_store
            never = patch.object(store, "touch", _http._raising(StoreUnavailable("x")))
            async with hooks.signed_in() as http:
                await hooks(
                    "StoreUnavailable never raised", http, "GET", f"{_http.API}/auth/me", [never]
                )

    with pytest.raises(RuntimeError, match="no StoreUnavailable was raised"):
        asyncio.run(run())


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
        "query": [
            "filter[<field>]",
            "filter[<field>][gte]",
            "filter[<field>][lte]",
            "ordering",
            "page",
            "page_size",
            "parent",
            "q",
            "related_to",
        ],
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
