"""`register()` warns about public helpers on ModelAdmin subclasses (ADR-0030, decision 4).

FastStudio may add public hooks to `ModelAdmin` in a 1.x minor (ADR-0029
§1.1), so a host's public callable, classmethod, staticmethod, property or
nested class could collide with one. 0.8 logs a `faststudio` warning (a log
record, not `warnings.warn`) once per `register()`.
"""

from __future__ import annotations

import importlib
import logging
import secrets
import warnings
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import DeclarativeBase
from starlette.requests import Request

from faststudio import Admin, ModelAdmin
from faststudio.contrib.audit import AuditModels, audit_admin
from faststudio.contrib.auth import AuthModels, group_admin, permission_admin, user_admin
from faststudio.model_admin import OPTION_NAMES, PERMISSION_HOOKS
from faststudio.registry import resolve_model_admin
from tests._stubs import StubAuthBackend
from tests.factories.models import Team

LOGGER = "faststudio.registry"
MARKER = "start it with '_'"


@pytest.fixture
def admin(
    app: FastAPI, engine: AsyncEngine, auth_backend: StubAuthBackend, secret_key: str
) -> Admin:
    return Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)


def _helper_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == LOGGER and r.levelno == logging.WARNING and MARKER in r.getMessage()
    ]


def _register(admin: Admin, cls: type[ModelAdmin], caplog: pytest.LogCaptureFixture) -> list[str]:
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        admin.register(cls)
    return _helper_warnings(caplog)


class _Nested:
    pass


@pytest.mark.parametrize(
    ("value", "kind"),
    [
        (lambda self: self, "method"),
        (classmethod(lambda cls: cls), "classmethod"),
        (staticmethod(lambda: None), "staticmethod"),
        (property(lambda self: 1), "property"),
        (_Nested, "nested class"),
        (len, "callable"),
    ],
)
def test_each_kind_warns(
    admin: Admin, caplog: pytest.LogCaptureFixture, value: object, kind: str
) -> None:
    cls = type("TeamAdmin", (ModelAdmin,), {"make_slug": value}, model=Team)
    assert _register(admin, cls, caplog) == [
        f"TeamAdmin: 'make_slug' is a public {kind} defined on TeamAdmin; FastStudio may add "
        "a ModelAdmin hook of that name in a 1.x release (ADR-0029 §1.1), so start it with "
        "'_' (rename it to '_make_slug')."
    ]


def test_the_warning_is_a_log_record_not_a_python_warning(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        def make_slug(self) -> str:
            return "slug"

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        found = _register(admin, TeamAdmin, caplog)
    assert len(found) == 1
    assert caplog.records[-1].name.startswith("faststudio")


def test_every_kind_on_one_class_warns_once_each_in_definition_order(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        list_display = ("id", "name")

        def helper(self) -> str:
            return "ok"

        @property
        def computed(self) -> str:
            return "ok"

        @classmethod
        def build(cls) -> str:
            return "ok"

        @staticmethod
        def util() -> str:
            return "ok"

        class Meta:
            pass

    found = _register(admin, TeamAdmin, caplog)
    assert [m.split("'")[1] for m in found] == ["helper", "computed", "build", "util", "Meta"]


def test_exempt_names_do_not_warn(admin: Admin, caplog: pytest.LogCaptureFixture) -> None:
    async def _yes(cls: type[ModelAdmin], request: Request, obj: object = None) -> bool:
        del cls, request, obj
        return True

    async def _all(cls: type[ModelAdmin], request: Request) -> None:
        del cls, request

    namespace: dict[str, Any] = {
        # Hooks FastStudio defines, overridden as the docs say.
        "visible_rows": classmethod(_all),
        **{hook: classmethod(_yes) for hook in PERMISSION_HOOKS if hook != "visible_rows"},
        # Options, also when their value is a class or callable.
        "list_display": ("id", "name"),
        # Private and dunder names.
        "_make_slug": lambda self: self,
        "_Helper": _Nested,
        "__call__": lambda self: self,
        "__repr__": lambda self: "x",
        # Plain data is an unknown option elsewhere, never this warning.
    }
    cls = type("TeamAdmin", (ModelAdmin,), namespace, model=Team)
    assert _register(admin, cls, caplog) == []
    assert "model" in OPTION_NAMES  # set on the class by `model=`, and it is a class


def test_a_mixin_between_the_class_and_model_admin_is_covered(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    class SlugMixin:
        def make_slug(self) -> str:
            return "slug"

        def _private(self) -> str:
            return "ok"

    class BaseAdmin(ModelAdmin):  # an intermediate base without a model
        @classmethod
        def shared(cls) -> str:
            return "ok"

    class TeamAdmin(SlugMixin, BaseAdmin, model=Team):
        def own(self) -> str:
            return "ok"

    found = _register(admin, TeamAdmin, caplog)
    assert [(m.split("'")[1], m.split(" defined on ")[1].split(";")[0]) for m in found] == [
        ("own", "TeamAdmin"),
        ("make_slug", "SlugMixin"),
        ("shared", "BaseAdmin"),
    ]


def test_a_name_overridden_lower_in_the_mro_warns_once(
    admin: Admin, caplog: pytest.LogCaptureFixture
) -> None:
    class BaseAdmin(ModelAdmin):
        def make_slug(self) -> str:
            return "base"

    class TeamAdmin(BaseAdmin, model=Team):
        def make_slug(self) -> str:
            return "own"

    found = _register(admin, TeamAdmin, caplog)
    assert len(found) == 1
    assert "defined on TeamAdmin" in found[0]


def test_it_warns_once_per_registration(
    app: FastAPI,
    engine: AsyncEngine,
    auth_backend: StubAuthBackend,
    secret_key: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    class TeamAdmin(ModelAdmin, model=Team):
        def make_slug(self) -> str:
            return "slug"

    first = Admin(app, engine=engine, auth_backend=auth_backend, secret_key=secret_key)
    second = Admin(FastAPI(), engine=engine, auth_backend=auth_backend, secret_key=secret_key)
    assert len(_register(first, TeamAdmin, caplog)) == 1
    assert len(_register(second, TeamAdmin, caplog)) == 1


# --------------------------------------------------------------------------- FastStudio's own


class _Base(DeclarativeBase):
    pass


AUTH = AuthModels(_Base, table_prefix="hw_")
AUDIT = AuditModels(_Base, table_name="hw_audit")


@pytest.mark.parametrize(
    "factory",
    [
        lambda: user_admin(AUTH),
        lambda: group_admin(AUTH),
        lambda: permission_admin(AUTH),
        lambda: audit_admin(AUDIT),
    ],
    ids=["user_admin", "group_admin", "permission_admin", "audit_admin"],
)
def test_contrib_admins_do_not_warn(
    caplog: pytest.LogCaptureFixture, factory: Callable[[], type[ModelAdmin]]
) -> None:
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        resolve_model_admin(factory(), max_page_size=100)
    assert _helper_warnings(caplog) == []


def _basic(url: str, tmp_path: Path) -> FastAPI:
    from examples.basic.app import create_app  # noqa: PLC0415 - one example per case

    return create_app(url, uploads_dir=str(tmp_path / "uploads"))


def _rbac(url: str, tmp_path: Path) -> FastAPI:
    del tmp_path
    from examples.rbac.app import create_app  # noqa: PLC0415

    return create_app(url)


def _sqlmodel(url: str, tmp_path: Path) -> FastAPI:
    del tmp_path
    pytest.importorskip("sqlmodel")  # an optional extra (absent at the lowest floors)
    from examples.sqlmodel.app import create_app  # noqa: PLC0415

    return create_app(url)


def _sync(url: str, tmp_path: Path) -> FastAPI:
    del tmp_path
    from examples.sync.app import create_app  # noqa: PLC0415

    return create_app(url.replace("+aiosqlite", ""))


@pytest.mark.parametrize("build", [_basic, _rbac, _sqlmodel, _sync])
def test_the_examples_do_not_warn(
    caplog: pytest.LogCaptureFixture,
    tmp_path: Path,
    build: Callable[[str, Path], FastAPI],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("FASTSTUDIO_SECRET_KEY", secrets.token_urlsafe(48))
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        build(f"sqlite+aiosqlite:///{tmp_path}/example.db", tmp_path)
    assert _helper_warnings(caplog) == []


_ROOT = Path(__file__).resolve().parents[2]
_COMPAT_APPS = sorted(
    ".".join(path.relative_to(_ROOT).with_suffix("").parts)
    for path in (_ROOT / "tests" / "compat").glob("v*/*/app.py")
)


@pytest.mark.parametrize("module_name", _COMPAT_APPS)
def test_the_compat_snapshot_admins_do_not_warn(
    caplog: pytest.LogCaptureFixture, module_name: str
) -> None:
    """Admins written against earlier releases stay quiet (ADR-0030, decision 4)."""
    if module_name == "tests.compat.v0_7_1.sqlmodel.app":
        # Its models need a registry of their own beside examples/sqlmodel.
        from tests.compat.test_v0_7_1 import _sqlmodel_create_app  # noqa: PLC0415

        _sqlmodel_create_app()
    module = importlib.import_module(module_name)
    admins = [
        value
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, ModelAdmin)
        and value is not ModelAdmin
        and value.__module__ == module_name
    ]
    assert admins, module_name
    with caplog.at_level(logging.WARNING, logger="faststudio"):
        for model_admin in admins:
            resolve_model_admin(model_admin, max_page_size=100)
    assert _helper_warnings(caplog) == []


def test_the_compat_snapshots_are_all_checked() -> None:
    assert len(_COMPAT_APPS) == 8
