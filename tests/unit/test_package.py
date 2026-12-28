import dataclasses
import importlib
import re
import tomllib
from pathlib import Path

import pytest

import faststudio
from faststudio import ConfigurationError, FastStudioError
from faststudio.auth.guard import WriteIntent


def test_version_is_pep440() -> None:
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?(\.dev\d+)?", faststudio.__version__)


def test_configuration_error_is_faststudio_error() -> None:
    assert issubclass(ConfigurationError, FastStudioError)


def test_public_api_is_explicit() -> None:
    assert sorted(faststudio.__all__) == [
        "ALL",
        "Admin",
        "AuthBackend",
        "AuthenticatedUser",
        "BackendCapabilities",
        "ConfigurationError",
        "FastStudioDeprecationWarning",
        "FastStudioError",
        "FlagAccountGuard",
        "InMemoryRateLimiter",
        "ModelAdmin",
        "ModelUserBackend",
        "RateLimitDecision",
        "RateLimiter",
        "RateLimiterUnavailable",
        "__version__",
        "has_perm",
        "hash_password",
    ]


#: The public surface frozen at 1.0.0 (ADR-0030 "Public API at 1.0", final
#: pin in M72; ADR-0029 governs every change from here). It is the 0.2.0
#: through 0.6.0 surface (ADR-0011 "Public API at 0.2.0" through "Public API
#: at 0.5.0", ADR-0025 §5, ADR-0026 §1), 0.7.0 and 0.7.1 add no names
#: (ADR-0027), and 0.8 lists `faststudio.exceptions` and adds
#: `FastStudioDeprecationWarning` (ADR-0030 §3, ADR-0029 §2; M69). 1.0 adds
#: and removes nothing (ADR-0030 §1).
#:
#: In a public module the public names are exactly its ``__all__``;
#: changing this table is a public API change (CONTRIBUTING.md).
FROZEN_MODULES = {
    "faststudio.admin": ["Admin"],
    "faststudio.model_admin": ["ModelAdmin"],
    "faststudio.exceptions": [
        "ConfigurationError",
        "FastStudioDeprecationWarning",
        "FastStudioError",
    ],
    "faststudio.auth.capabilities": [
        "ALL",
        "AccountManager",
        "AllPermissions",
        "AuditedAccount",
        "BackendCapabilities",
        "PermissionBackend",
        "PermissionSchema",
        "Permissions",
        "SessionRevocation",
        "UsernameAudit",
    ],
    "faststudio.auth.guard": [
        "AccountGuard",
        "FlagAccountGuard",
        "PostWriteCheck",
        "RefusalCode",
        "WriteAction",
        "WriteIntent",
        "WriteRefused",
    ],
    "faststudio.auth.validators": [
        "CommonPasswordValidator",
        "DEFAULT_VALIDATORS",
        "MinimumLengthValidator",
        "NumericPasswordValidator",
        "PasswordValidator",
        "UserAttributeSimilarityValidator",
        "validate_password",
    ],
    "faststudio.auth.passwords": [
        "dummy_verify_async",
        "hash_password",
        "hash_password_async",
        "is_password_hash",
        "prepare_dummy_hash",
        "verify_password_async",
    ],
    "faststudio.actions": ["ActionRefused", "action"],
    "faststudio.dashboard": ["Chart", "Metric", "RecentRecords"],
    "faststudio.audit": ["AuditEvent", "AuditSink", "visible_events"],
    "faststudio.fields": ["FieldAdapter", "TIME"],
    # v0.6 (ADR-0025 §5, ADR-0026 §1); frozen at 0.6.0.
    "faststudio.i18n": ["LocalizedText", "request_locale"],
    "faststudio.theme": ["Theme"],
    "faststudio.storage": [
        "LocalStorage",
        "Storage",
        "StorageFull",
        "StorageUnavailable",
        "Upload",
    ],
    "faststudio.sessions": [
        "InMemorySessionStore",
        "SessionStore",
        "StoreUnavailable",
        "StoredSession",
    ],
    "faststudio.auth.permissions": ["current_admin", "has_perm"],
    "faststudio.auth.session": ["new_session_token"],
    "faststudio.cli": ["CliIO", "main"],
    "faststudio.contrib.auth": [
        "AuthModels",
        "CommonPasswordValidator",
        "DEFAULT_VALIDATORS",
        "DatabaseAuthBackend",
        "MinimumLengthValidator",
        "NumericPasswordValidator",
        "PasswordValidator",
        "UserAttributeSimilarityValidator",
        "group_admin",
        "normalize_username",
        "permission_admin",
        "user_admin",
    ],
    "faststudio.contrib.audit": ["AuditModels", "DatabaseAuditSink", "audit_admin"],
    "faststudio.contrib.audit.admins": ["audit_admin"],
    "faststudio.contrib.audit.models": ["AuditEventMixin", "AuditModels"],
    "faststudio.contrib.audit.sink": ["DatabaseAuditSink"],
    "faststudio.contrib.redis": ["RedisRateLimiter", "RedisSessionStore"],
    "faststudio.contrib.sessions": ["DatabaseSessionStore", "SessionModels"],
    "faststudio.contrib.sessions.models": ["SessionMixin", "SessionModels"],
    "faststudio.contrib.sessions.store": ["DatabaseSessionStore"],
    "faststudio.contrib.auth.admins": ["group_admin", "permission_admin", "user_admin"],
    "faststudio.contrib.auth.backend": ["DatabaseAuthBackend"],
    "faststudio.contrib.auth.models": [
        "AuthModels",
        "GroupMixin",
        "MAX_USERNAME_LENGTH",
        "PermissionMixin",
        "UserMixin",
        "normalize_username",
    ],
}


@pytest.mark.parametrize("module", sorted(FROZEN_MODULES))
def test_public_modules_declare_their_frozen_names(module: str) -> None:
    imported = importlib.import_module(module)
    assert sorted(imported.__all__) == FROZEN_MODULES[module]
    for name in imported.__all__:
        assert hasattr(imported, name)


def test_write_intent_is_keyword_only() -> None:
    with pytest.raises(TypeError):
        WriteIntent(object, object(), "create", {})  # type: ignore[call-arg]  # keyword-only


#: Fields of the v0.5 public dataclasses: (positional, keyword-only), ADR-0011
#: "Public API at 0.5.0". `__all__` alone does not pin them.
V0_5_SIGNATURES: dict[str, tuple[list[str], list[str]]] = {
    "faststudio.storage.Upload": ([], ["kind", "max_bytes", "accept"]),
    "faststudio.dashboard.Metric": (["model", "title"], ["aggregate", "field", "where"]),
    "faststudio.dashboard.RecentRecords": (["model", "title"], ["ordering", "fields", "limit"]),
    "faststudio.dashboard.Chart": (
        ["model", "title"],
        ["group_by", "bucket", "aggregate", "field", "where", "kind", "limit"],
    ),
}


@pytest.mark.parametrize("path", sorted(V0_5_SIGNATURES))
def test_v0_5_dataclasses_keep_their_fields(path: str) -> None:
    module, _, name = path.rpartition(".")
    cls = getattr(importlib.import_module(module), name)
    fields = dataclasses.fields(cls)
    positional = [f.name for f in fields if not f.kw_only]
    keyword = [f.name for f in fields if f.kw_only]
    assert (positional, keyword) == V0_5_SIGNATURES[path]


def test_theme_is_not_re_exported() -> None:
    """`Theme` lives only in `faststudio.theme`, like the other option objects (ADR-0026 §1)."""
    assert "Theme" not in faststudio.__all__
    assert not hasattr(faststudio, "Theme")


def test_admin_takes_a_theme_keyword() -> None:
    import inspect  # noqa: PLC0415

    parameter = inspect.signature(faststudio.Admin).parameters["theme"]
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
    assert parameter.default is None


def test_local_storage_exposes_only_the_protocol() -> None:
    from faststudio.storage import LocalStorage  # noqa: PLC0415

    public = {name for name in dir(LocalStorage) if not name.startswith("_")}
    assert public == {"save", "open", "delete", "keys"}
    assert not hasattr(LocalStorage("."), "root")


def _project() -> dict[str, object]:
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    assert isinstance(project, dict)
    return project


def test_development_status_matches_the_version() -> None:
    """From 1.0 the package says Production/Stable (v1.0 plan §2.3, M72); 0.x says Alpha."""
    classifiers = _project()["classifiers"]
    assert isinstance(classifiers, list)
    status = [c for c in classifiers if c.startswith("Development Status ::")]
    major = int(faststudio.__version__.split(".")[0])
    expected = "5 - Production/Stable" if major >= 1 else "3 - Alpha"
    assert status == [f"Development Status :: {expected}"]


@pytest.mark.parametrize("path", ["README.md", "docs/index.md"])
def test_status_note_matches_the_version(path: str) -> None:
    """The README and the docs home no longer say alpha from 1.0 (M72)."""
    text = (Path(__file__).resolve().parents[2] / path).read_text(encoding="utf-8")
    major = int(faststudio.__version__.split(".")[0])
    assert ("**Status: alpha.**" in text) is (major < 1)
    assert ("**Status: stable from 1.0.**" in text) is (major >= 1)
