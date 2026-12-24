"""The CLI, wire-name and stored-data pins catch the changes they exist for (ADR-0029 §5).

`test_pins.py` checks every table against the code. These tests mutate the
code (with monkeypatch) and show that each pin then differs, so a pin can
not pass vacuously. They also hold the §1.5 promise that old password
hashes still verify, and check that the SPA and the server agree on names.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
from collections.abc import Callable
from typing import Any

import pytest
from sqlalchemy import DateTime
from sqlalchemy.orm import mapped_column

import faststudio.cli
from faststudio.auth import cookies as auth_cookies
from faststudio.auth import csrf as auth_csrf
from faststudio.auth import session as auth_session
from faststudio.auth.passwords import is_password_hash, verify_password_async
from faststudio.contrib.auth.models import UserMixin
from faststudio.contrib.sessions.models import SessionMixin
from faststudio.registry import _Validator
from tests.stability import _wire
from tests.stability._tables import path_for, render

#: Produced by ``hash_password`` of FastStudio 0.7.1 (``src/`` has not changed
#: since the v0.7.1 tag but for the version). ADR-0029 §1.5: every hash that
#: was valid before must still verify, so this literal never changes.
HASH_0_7_1 = (
    "$argon2id$v=19$m=65536,t=3,p=4$kaAleWOOJHMKr1VAmcrxEA$"
    "Yy1kZu9D1m53AbzFitH7AFvw6EtZPbkmnxsMjgnTtnc"
)
PASSWORD_0_7_1 = "FastStudio 0.7.1 stored hash pin"


def _differs(name: str, collect: Callable[[], object]) -> str:
    """Return the rendered mutated table after checking it differs from the committed one."""
    committed = path_for(name).read_text(encoding="utf-8")
    current = render(collect())
    assert current != committed, f"tables/{name}.json did not notice the change"
    return current


# ------------------------------------------------------------------------- cli


def test_a_renamed_cli_flag_changes_the_cli_table(monkeypatch: pytest.MonkeyPatch) -> None:
    original = faststudio.cli._parser

    def renamed() -> argparse.ArgumentParser:
        parser = original()
        commands = _wire._subcommands(parser)
        for action in commands.choices["syncpermissions"]._actions:
            if action.option_strings == ["--dry-run"]:
                action.option_strings = ["--dryrun"]
        return parser

    monkeypatch.setattr(faststudio.cli, "_parser", renamed)
    table = _differs("cli", _wire.collect_cli)
    assert '"--dryrun"' in table


def test_a_changed_exit_code_changes_the_cli_table(monkeypatch: pytest.MonkeyPatch) -> None:
    original = faststudio.cli._failure

    def failure(exc: BaseException) -> tuple[str, int]:
        message, code = original(exc)
        return message, 1 if code == 130 else code

    monkeypatch.setattr(faststudio.cli, "_failure", failure)
    _differs("cli", _wire.collect_cli)


# ------------------------------------------------------------------ wire_names


@pytest.mark.parametrize(
    ("constant", "modules"),
    [
        ("SESSION_COOKIE", (auth_session, auth_cookies)),
        ("CSRF_COOKIE", (auth_csrf, auth_cookies)),
    ],
)
def test_a_changed_cookie_name_changes_the_wire_names_table(
    monkeypatch: pytest.MonkeyPatch, constant: str, modules: tuple[Any, ...]
) -> None:
    for module in modules:
        monkeypatch.setattr(module, constant, "renamed_cookie")
    table = _differs("wire_names", _wire.collect_wire_names)
    assert '"renamed_cookie"' in table


def test_a_cookie_losing_http_only_changes_the_wire_names_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = auth_cookies.cookie_header

    def header(name: str, value: str, **kwargs: Any) -> str:
        return original(name, value, **{**kwargs, "http_only": False})

    monkeypatch.setattr(auth_cookies, "cookie_header", header)
    _differs("wire_names", _wire.collect_wire_names)


def test_the_spa_uses_the_servers_cookie_and_header_names() -> None:
    from faststudio.api.uploads import FILENAME_HEADER  # noqa: PLC0415

    spa = _wire.spa_wire_names()["constants"]
    assert spa["frontend/src/api/client.ts#CSRF_COOKIE"] == auth_csrf.CSRF_COOKIE
    # HTTP header names are case-insensitive; the server keeps them lower case.
    assert spa["frontend/src/api/client.ts#CSRF_HEADER"].lower() == auth_csrf.CSRF_HEADER
    assert spa["frontend/src/api/client.ts#FILENAME_HEADER"].lower() == FILENAME_HEADER


# ------------------------------------------------------------- contrib_schemas


def test_a_dropped_column_changes_the_contrib_schemas_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delattr(SessionMixin, "idle_timeout")
    monkeypatch.delitem(SessionMixin.__annotations__, "idle_timeout")
    table = _differs("contrib_schemas", _wire.collect_contrib_schemas)
    assert '"idle_timeout"' not in table


def test_a_changed_nullability_changes_the_contrib_schemas_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        UserMixin, "last_login", mapped_column(DateTime(timezone=True), nullable=False)
    )
    _differs("contrib_schemas", _wire.collect_contrib_schemas)


# --------------------------------------------------------------- stored_values


def test_a_changed_identity_derivation_changes_the_stored_values_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def from_class_name(self: _Validator) -> str:
        return self.cls.__name__.removesuffix("Admin").lower()

    monkeypatch.setattr(_Validator, "_identity", from_class_name)
    _differs("stored_values", _wire.collect_stored_values)


def test_a_changed_upload_key_changes_the_stored_values_table(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import faststudio._files  # noqa: PLC0415

    original = faststudio._files.safe_name
    monkeypatch.setattr(faststudio._files, "safe_name", lambda name: original(name).lower())
    _differs("stored_values", _wire.collect_stored_values)


async def test_a_password_hash_from_0_7_1_still_verifies() -> None:
    """ADR-0029 §1.5: hashes may be upgraded, but every valid one must still verify."""
    assert is_password_hash(HASH_0_7_1)
    assert await verify_password_async(HASH_0_7_1, PASSWORD_0_7_1)
    assert not await verify_password_async(HASH_0_7_1, PASSWORD_0_7_1 + "x")


def test_every_observed_exit_code_is_documented() -> None:
    """A new exit code must reach the `faststudio.cli` docstring too (§1.3)."""
    codes = json.loads(path_for("cli").read_text(encoding="utf-8"))["exit_codes"]
    assert set(codes["observed"].values()) <= set(codes["documented"])


# ------------------------------------------------------------ scanner guards


def test_the_spa_scan_rejects_a_templated_storage_key() -> None:
    source = "const key = `faststudio:cols:${id}`;\nlocalStorage.getItem(key);\n"
    with pytest.raises(RuntimeError, match="template"):
        _wire.scan_spa([("frontend/src/cols.ts", source)])


@pytest.mark.parametrize(
    "call",
    [
        'localStorage.setItem("theme", value);',
        "sessionStorage.getItem(SOME_KEY);",
        "window.localStorage.removeItem(key);",
        "storage?.getItem(otherKey);",
        "localStorage.setItem(`faststudio:theme`+suffix, value);",
    ],
)
def test_the_spa_scan_rejects_a_storage_call_with_an_unpinned_key(call: str) -> None:
    files = [
        ("frontend/src/keys.ts", 'export const THEME_KEY = "faststudio:theme";\n'),
        ("frontend/src/use.ts", f"{call}\n"),
    ]
    with pytest.raises(RuntimeError, match="storage key"):
        _wire.scan_spa(files)


def test_the_spa_scan_accepts_pinned_storage_keys() -> None:
    files = [
        ("frontend/src/keys.ts", 'export const THEME_KEY = "faststudio:theme";\n'),
        (
            "frontend/src/use.ts",
            "localStorage.getItem(THEME_KEY);\n"
            "storage?.setItem(THEME_KEY, next);\n"
            'sessionStorage.removeItem("faststudio:theme");\n',
        ),
    ]
    assert _wire.scan_spa(files)["storage_keys"] == {
        "faststudio:theme": ["frontend/src/keys.ts#THEME_KEY", "frontend/src/use.ts"]
    }


def test_audit_events_built_outside_the_emitters_fail_the_scan() -> None:
    tree = ast.parse("def sign_in():\n    return AuditEvent(action='sudo')\n")
    with pytest.raises(RuntimeError, match=re.escape("faststudio.api.sudo:sign_in")):
        _wire.check_audit_event_constructions([("faststudio.api.sudo", tree)])


def test_audit_events_are_built_only_by_the_known_emitters_today() -> None:
    modules = list(_wire._modules())
    _wire.check_audit_event_constructions(modules)
    found = {
        (module, function)
        for module, tree in modules
        for function in _wire._event_constructions(tree, "<module>")
    }
    assert found == _wire._EVENT_BUILDERS
