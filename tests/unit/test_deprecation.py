"""The deprecation machinery (ADR-0029 §2, M69).

No real deprecation exists yet (ADR-0030 §1), so every test uses a synthetic
target: a fake deprecated function, alias, keyword, `ModelAdmin` option and
CLI flag, registered through the helper's private registries. Each test
checks that the warning points at this file (the user's line), never at
FastStudio's.
"""

from __future__ import annotations

import sys
import types
import warnings
from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine

import faststudio.exceptions
from faststudio import (
    Admin,
    ConfigurationError,
    FastStudioDeprecationWarning,
    FastStudioError,
    ModelAdmin,
    _deprecation,
)
from faststudio.cli import CliIO, console_main, main
from faststudio.cli import _parser as cli_parser
from faststudio.model_admin import OPTION_NAMES, PERMISSION_HOOKS
from tests._stubs import StubAuthBackend
from tests.factories.models import Team, User

MESSAGE = r"is deprecated since 0\.8 and will be removed in 1\.0; use "


def _line() -> int:
    """The caller's line number."""
    return sys._getframe(1).f_lineno


def _only(record: pytest.WarningsRecorder) -> warnings.WarningMessage:
    found = [w for w in record if issubclass(w.category, FastStudioDeprecationWarning)]
    assert len(found) == 1, [str(w.message) for w in found]
    return found[0]


# --------------------------------------------------------------------- the class


def test_the_warning_is_a_deprecation_warning_not_an_error() -> None:
    assert issubclass(FastStudioDeprecationWarning, DeprecationWarning)
    assert not issubclass(FastStudioDeprecationWarning, FastStudioError)
    assert faststudio.exceptions.FastStudioDeprecationWarning is FastStudioDeprecationWarning
    assert sorted(faststudio.exceptions.__all__) == [
        "ConfigurationError",
        "FastStudioDeprecationWarning",
        "FastStudioError",
    ]


def test_message_names_the_replacement_and_the_removal_version() -> None:
    text = _deprecation.message("old", since="0.8", removed_in="1.0", replacement="new")
    assert text == "`old` is deprecated since 0.8 and will be removed in 1.0; use `new`."


# --------------------------------------------------------------------- a callable


@_deprecation.deprecated(since="0.8", removed_in="1.0", replacement="tests.new_function")
def _old_function(value: int, *, twice: bool = False) -> int:
    """Docs survive."""
    return value * 2 if twice else value


@_deprecation.deprecated(since="0.8", removed_in="1.0", replacement="tests.new_coroutine")
async def _old_coroutine(value: int) -> int:
    return value + 1


class _Service:
    @_deprecation.deprecated(since="0.8", removed_in="1.0", replacement="_Service.new")
    def old(self, value: int) -> int:
        return value


def test_deprecated_callable_warns_at_the_call_site_and_still_works() -> None:
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        result = _old_function(2, twice=True)
    assert result == 4
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)
    assert str(warning.message) == (
        f"`{__name__}._old_function` is deprecated since 0.8 and will be removed in 1.0; "
        "use `tests.new_function`."
    )
    assert _old_function.__doc__ == "Docs survive."
    assert _old_function.__name__ == "_old_function"


def test_deprecated_method_names_its_class() -> None:
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=r"_Service\.old` is dep") as record:
        assert _Service().old(3) == 3
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)


async def test_deprecated_coroutine_warns_where_it_is_awaited() -> None:
    import inspect  # noqa: PLC0415

    assert inspect.iscoroutinefunction(_old_coroutine)
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        assert await _old_coroutine(1) == 2
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)


# --------------------------------------------------------------------- an alias name


NEW_THING = object()


def _fake_module(name: str, *, package: bool) -> types.ModuleType:
    module = types.ModuleType(name)
    module.NewThing = NEW_THING  # type: ignore[attr-defined]  # a synthetic module
    if package:
        module.__path__ = []  # `from pkg import x` then goes through importlib
    aliases = {
        "OldThing": _deprecation.Alias(target=f"{name}.NewThing", since="0.8", removed_in="1.0")
    }
    module.__getattr__ = _deprecation.alias_getattr(name, aliases)  # type: ignore[method-assign]
    return module


@pytest.fixture(params=[False, True], ids=["module", "package"])
def fake_module(request: pytest.FixtureRequest) -> Iterator[str]:
    name = "faststudio_fake_deprecated_aliases"
    sys.modules[name] = _fake_module(name, package=request.param)
    try:
        yield name
    finally:
        del sys.modules[name]


def test_alias_still_imports_and_warns_at_the_import_line(fake_module: str) -> None:
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        from faststudio_fake_deprecated_aliases import OldThing  # type: ignore[import-not-found]  # noqa: PLC0415
    assert OldThing is NEW_THING
    found = [w for w in record if issubclass(w.category, FastStudioDeprecationWarning)]
    # A package import may look the name up twice (importlib's fromlist check,
    # then the import itself); every warning points at the user's line.
    assert found
    assert {(w.filename, w.lineno) for w in found} == {(__file__, line)}
    assert str(found[0].message) == (
        f"`{fake_module}.OldThing` is deprecated since 0.8 and will be removed in 1.0; "
        f"use `{fake_module}.NewThing`."
    )


def test_alias_attribute_access_warns(fake_module: str) -> None:
    module = sys.modules[fake_module]
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning) as record:
        assert module.OldThing is NEW_THING
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)


def test_unknown_names_still_raise_attribute_error(fake_module: str) -> None:
    module = sys.modules[fake_module]
    with pytest.raises(AttributeError, match=rf"module '{fake_module}' has no attribute 'Nope'"):
        _ = module.Nope
    assert not hasattr(module, "Missing")


# --------------------------------------------------------------------- a keyword argument


@_deprecation.renamed_keyword("size", "limit", since="0.8", removed_in="1.0")
def _paginate(items: list[int], *, limit: int = 10) -> list[int]:
    return items[:limit]


class _Pager:
    @_deprecation.renamed_keyword("size", "limit", since="0.8", removed_in="1.0")
    async def page(self, items: list[int], *, limit: int = 10) -> list[int]:
        return items[:limit]


def test_renamed_keyword_warns_and_maps_to_the_new_name() -> None:
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        result = _paginate([1, 2, 3], size=2)  # type: ignore[call-arg]  # the deprecated name
    assert result == [1, 2]
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)
    assert str(warning.message) == (
        "`_paginate(size=...)` is deprecated since 0.8 and will be removed in 1.0; "
        "use `_paginate(limit=...)`."
    )


def test_new_keyword_does_not_warn() -> None:
    assert _paginate([1, 2, 3], limit=1) == [1]  # filterwarnings = error: no warning
    assert _paginate([1, 2, 3]) == [1, 2, 3]


def test_old_and_new_keyword_together_are_refused() -> None:
    with pytest.raises(ConfigurationError, match=r"_paginate\(\): pass `limit` only"):
        _paginate([1], size=1, limit=1)  # type: ignore[call-arg]  # the deprecated name


async def test_renamed_keyword_on_an_async_method() -> None:
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=r"`_Pager\.page\(size=") as record:
        assert await _Pager().page([1, 2, 3], size=1) == [1]  # type: ignore[call-arg]
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)


def test_renamed_admin_keyword(
    app: FastAPI,
    engine: AsyncEngine,
    auth_backend: StubAuthBackend,
    secret_key: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`Admin.__init__` with a fake renamed keyword: it warns once, at `Admin()`."""
    renamed = _deprecation.renamed_keyword(
        "page_cap", "max_page_size", since="0.8", removed_in="1.0"
    )
    monkeypatch.setattr(Admin, "__init__", renamed(Admin.__init__))
    legacy: dict[str, Any] = {"secret_key": secret_key, "page_cap": 7}  # the deprecated name
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        admin = Admin(app, engine=engine, auth_backend=auth_backend, **legacy)
    assert admin._settings.max_page_size == 7
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)
    assert str(warning.message).startswith("`Admin(page_cap=...)` is deprecated")
    assert str(warning.message).endswith("use `Admin(max_page_size=...)`.")
    with pytest.raises(ConfigurationError, match=r"Admin\(\): pass `max_page_size` only"):
        Admin(FastAPI(), engine=engine, auth_backend=auth_backend, max_page_size=7, **legacy)


# --------------------------------------------------------------------- a ModelAdmin option


@pytest.fixture
def renamed_option(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake deprecated option: `per_page`, renamed to `page_size`."""
    monkeypatch.setitem(
        _deprecation._OPTIONS,
        "per_page",
        _deprecation.Renamed(old="per_page", new="page_size", since="0.8", removed_in="1.0"),
    )


@pytest.fixture
def admin(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> Admin:
    return Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)


def _admin_class(model: type[Any] = User, /, **options: Any) -> type[ModelAdmin]:
    return type("UserAdmin", (ModelAdmin,), dict(options), model=model)


@pytest.mark.usefixtures("renamed_option")
def test_renamed_option_warns_once_at_register_and_still_applies(admin: Admin) -> None:
    admin_class = _admin_class(per_page=7)
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        admin.register(admin_class)
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)
    assert str(warning.message) == (
        "`UserAdmin.per_page` is deprecated since 0.8 and will be removed in 1.0; "
        "use `UserAdmin.page_size`."
    )
    assert admin._registry.get("users").page_size == 7
    # The class is not changed, so it registers again (and warns again) on another site.
    assert "page_size" not in vars(admin_class)


@pytest.mark.usefixtures("renamed_option")
def test_renamed_option_warns_once_per_registration(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> None:
    admin_class = _admin_class(per_page=7)
    for _ in range(2):
        site = Admin(FastAPI(), engine=engine, auth_backend=auth_backend, secret_key=secret_key)
        with pytest.warns(FastStudioDeprecationWarning) as record:
            site.register(admin_class)
        _only(record)


@pytest.mark.usefixtures("renamed_option")
def test_renamed_option_via_the_decorator_points_at_the_decorator(admin: Admin) -> None:
    line = _line() + 4
    with warnings.catch_warnings(record=True) as record:
        warnings.simplefilter("always")

        @admin.register
        class TeamAdmin(ModelAdmin, model=Team):
            per_page = 5

    (warning,) = record
    assert warning.category is FastStudioDeprecationWarning
    # Python reports a decorator call at the decorator's line (3.11+) or the class line.
    assert (warning.filename, warning.lineno) in {(__file__, line), (__file__, line + 1)}
    assert admin._registry.get("teams").page_size == 5


@pytest.mark.usefixtures("renamed_option")
def test_renamed_option_inherited_from_a_mixin(admin: Admin) -> None:
    class Paged:
        per_page = 3

    admin_class = type("UserAdmin", (Paged, ModelAdmin), {}, model=User)
    with pytest.warns(FastStudioDeprecationWarning):
        admin.register(admin_class)
    assert admin._registry.get("users").page_size == 3


@pytest.mark.usefixtures("renamed_option")
def test_old_and_new_option_together_are_refused(admin: Admin) -> None:
    with pytest.raises(ConfigurationError, match=r"UserAdmin: set `page_size` only; `per_page`"):
        admin.register(_admin_class(per_page=7, page_size=7))


@pytest.mark.usefixtures("renamed_option")
@pytest.mark.parametrize(
    ("value", "error"),
    [(0, "page_size must be a positive int"), (10**6, r"page_size 1000000 exceeds Admin")],
)
def test_a_value_under_the_old_name_is_validated_like_the_new_one(
    admin: Admin, value: int, error: str
) -> None:
    with (
        pytest.warns(FastStudioDeprecationWarning),
        pytest.raises(ConfigurationError, match=error),
    ):
        admin.register(_admin_class(per_page=value))


def _unsafe_option_renames() -> list[str]:
    """Option renames that would bypass a check: each new name must be a plain option.

    A hook (a permission hook or `visible_rows`) is read from the class at request
    time, not through `_Validator.option()`, so a renamed hook would be skipped
    silently and the default would apply. Hooks are deprecated with `deprecated()` or
    a shim on `ModelAdmin` instead.
    """
    return [
        f"{old} -> {rename.new}"
        for old, rename in _deprecation._OPTIONS.items()
        if old != rename.old
        or rename.new not in OPTION_NAMES
        or rename.new in PERMISSION_HOOKS
        or old in OPTION_NAMES
    ]


def test_every_option_rename_targets_a_plain_option() -> None:
    assert _unsafe_option_renames() == []


@pytest.mark.parametrize(
    ("old", "new"),
    [("row_filter", "visible_rows"), ("can_view", "has_view_permission"), ("x", "nothing")],
)
def test_a_rename_to_a_hook_or_unknown_name_is_caught(
    monkeypatch: pytest.MonkeyPatch, old: str, new: str
) -> None:
    monkeypatch.setitem(
        _deprecation._OPTIONS,
        old,
        _deprecation.Renamed(old=old, new=new, since="0.8", removed_in="1.0"),
    )
    assert _unsafe_option_renames() == [f"{old} -> {new}"]


@pytest.mark.usefixtures("renamed_option")
def test_options_without_deprecated_names_do_not_warn(admin: Admin) -> None:
    admin.register(_admin_class(page_size=9))  # filterwarnings = error: no warning
    assert admin._registry.get("users").page_size == 9


def test_without_the_registry_entry_the_old_option_is_unknown(admin: Admin) -> None:
    with pytest.raises(ConfigurationError, match="unknown option 'per_page'"):
        admin.register(_admin_class(per_page=7))


# --------------------------------------------------------------------- a CLI flag


@pytest.fixture
def renamed_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    """A fake deprecated flag: `pruneaudit --days`, renamed to `--older-than`."""
    monkeypatch.setitem(
        _deprecation._CLI_FLAGS,
        "pruneaudit",
        {
            "--days": _deprecation.Renamed(
                old="--days", new="--older-than", since="0.8", removed_in="1.0"
            )
        },
    )


class _Recorder:
    def __init__(self) -> None:
        self.out: list[str] = []
        self.err: list[str] = []

    def io(self) -> CliIO:
        return CliIO(write=self.out.append, error=self.err.append, is_tty=lambda: False)


_FLAG_MESSAGE = (
    "`faststudio pruneaudit --days` is deprecated since 0.8 and will be removed in 1.0; "
    "use `--older-than`."
)


@pytest.mark.usefixtures("renamed_flag")
@pytest.mark.parametrize("flag", [["--days", "30"], ["--days=30"]])
def test_renamed_flag_still_parses(flag: list[str]) -> None:
    args = cli_parser().parse_args(["pruneaudit", "--app", "m:a", *flag])
    assert args.older_than == 30
    assert args._deprecated_flags == [_FLAG_MESSAGE]


@pytest.mark.usefixtures("renamed_flag")
def test_renamed_flag_prints_to_stderr_and_warns_at_the_caller() -> None:
    terminal = _Recorder()
    argv = ["pruneaudit", "--app", "faststudio_no_such_module:admin", "--days", "30"]
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning, match=MESSAGE) as record:
        code = main(argv, io=terminal.io())
    assert code == 2  # the --app module does not exist: the warning came first
    warning = _only(record)
    assert (warning.filename, warning.lineno) == (__file__, line)
    assert str(warning.message) == _FLAG_MESSAGE
    assert terminal.err[0] == f"Warning: {_FLAG_MESSAGE}"


@pytest.mark.usefixtures("renamed_flag")
def test_the_console_script_only_prints_the_warning(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        sys, "argv", ["faststudio", "pruneaudit", "--app", "faststudio_no_such:a", "--days", "3"]
    )
    with pytest.raises(SystemExit) as exited:
        console_main()  # filterwarnings = error: a Python warning here would fail
    assert exited.value.code == 2
    assert capsys.readouterr().err.startswith(f"Warning: {_FLAG_MESSAGE}\n")


@pytest.mark.usefixtures("renamed_flag")
def test_old_and_new_flag_together_are_a_usage_error() -> None:
    terminal = _Recorder()
    argv = ["pruneaudit", "--app", "m:a", "--days", "3", "--older-than=3"]
    assert main(argv, io=terminal.io()) == 2
    assert terminal.err == [
        "faststudio pruneaudit: pass `--older-than` only; `--days` is its deprecated name."
    ]


@pytest.mark.usefixtures("renamed_flag")
def test_flags_after_a_double_dash_and_other_commands_are_left_alone() -> None:
    renamed, messages = _deprecation.renamed_cli_flags("pruneaudit", ["--yes", "--", "--days"])
    assert (renamed, messages) == (["--yes", "--", "--days"], [])
    renamed, messages = _deprecation.renamed_cli_flags("clearsessions", ["--days", "3"])
    assert (renamed, messages) == (["--days", "3"], [])


@pytest.mark.usefixtures("renamed_flag")
def test_a_flag_used_twice_warns_once() -> None:
    renamed, messages = _deprecation.renamed_cli_flags("pruneaudit", ["--days", "3", "--days=4"])
    assert renamed == ["--older-than", "3", "--older-than=4"]
    assert messages == [_FLAG_MESSAGE]


def test_cli_without_deprecated_flags_does_not_warn() -> None:
    terminal = _Recorder()
    argv = ["pruneaudit", "--app", "faststudio_no_such_module:admin", "--older-than", "3"]
    assert main(argv, io=terminal.io()) == 2  # filterwarnings = error: no warning
    assert not any(line.startswith("Warning:") for line in terminal.err)


# --------------------------------------------------------------------- the stacklevel


def test_warnings_skip_every_faststudio_frame() -> None:
    """A deprecated function called from inside FastStudio still points at user code."""

    def via_faststudio(call: Callable[[], object]) -> object:
        return call()

    # Pretend the intermediate frame is FastStudio's by compiling it under its path.
    namespace: dict[str, Any] = {}
    source = "def relay(function):\n    return function(1)\n"
    exec(  # a fixed snippet, compiled under FastStudio's path for the test
        compile(source, _deprecation.__file__, "exec"), namespace
    )
    relay = namespace["relay"]
    line = _line() + 2
    with pytest.warns(FastStudioDeprecationWarning) as record:
        via_faststudio(lambda: relay(_old_function))
    warning = _only(record)
    # The relay calls the deprecated function itself: the warning skips it and lands
    # on the user's line that called into it.
    assert (warning.filename, warning.lineno) == (__file__, line)
