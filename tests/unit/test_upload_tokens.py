"""Upload tokens: bound to the admin account, model, field, key and mount (ADR-0023 §5)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from faststudio._files import new_key
from faststudio.api._uploads import sign_token, token_key

SECRET = "x" * 64


def _context(base_url: str = "/admin", secret: str = SECRET) -> Any:
    return SimpleNamespace(settings=SimpleNamespace(secret_key=secret, base_url=base_url))


def test_a_token_carries_its_key() -> None:
    key = new_key("a.png")
    token = sign_token(_context(), user_id="1", identity="products", field="photo", key=key)
    found = token_key(_context(), token, user_id="1", identity="products", field="photo")
    assert found == key


def test_a_token_is_bound_to_everything_it_names() -> None:
    key = new_key("a.png")
    token = sign_token(_context(), user_id="1", identity="products", field="photo", key=key)
    assert token_key(_context(), token, user_id="2", identity="products", field="photo") is None
    assert token_key(_context(), token, user_id="1", identity="orders", field="photo") is None
    assert token_key(_context(), token, user_id="1", identity="products", field="manual") is None
    other_mount = _context("/staff")
    assert token_key(other_mount, token, user_id="1", identity="products", field="photo") is None
    other_secret = _context(secret="y" * 64)
    assert token_key(other_secret, token, user_id="1", identity="products", field="photo") is None


def test_garbage_and_bad_keys_are_refused() -> None:
    for token in ("", "abc", "a.b.c", "x" * 2048):
        assert token_key(_context(), token, user_id="1", identity="p", field="f") is None
    forged = sign_token(_context(), user_id="1", identity="p", field="f", key="../../etc/passwd")
    assert token_key(_context(), forged, user_id="1", identity="p", field="f") is None


def test_a_signed_payload_of_another_shape_is_refused() -> None:
    from faststudio.api._uploads import _serializer  # noqa: PLC0415

    token = _serializer(_context()).dumps(["1", "p", "f", "0" * 32 + "/a.png"])
    assert token_key(_context(), token, user_id="1", identity="p", field="f") is None
