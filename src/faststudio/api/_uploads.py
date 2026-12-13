"""Upload tokens (ADR-0023 §5-6; private).

A token proves that this admin account uploaded this key for this field of
this model, on this admin mount, within the last hour. It is signed with the
admin's secret key and a salt that includes the mount path, so two admins
sharing a secret cannot exchange tokens.
"""

from __future__ import annotations

from itsdangerous import BadData, URLSafeTimedSerializer

from faststudio._files import is_key
from faststudio.api._context import AdminContext

__all__ = ["TOKEN_MAX_AGE", "sign_token", "token_key"]

#: Seconds an upload token stays valid.
TOKEN_MAX_AGE = 3600


def _serializer(context: AdminContext) -> URLSafeTimedSerializer:
    settings = context.settings
    return URLSafeTimedSerializer(
        settings.secret_key, salt=f"faststudio.upload:{settings.base_url}"
    )


def sign_token(context: AdminContext, *, user_id: str, identity: str, field: str, key: str) -> str:
    """Return a token for a key just stored for `identity`.`field` by `user_id`."""
    payload = {"a": user_id, "m": identity, "f": field, "k": key}
    return _serializer(context).dumps(payload)


def token_key(
    context: AdminContext, token: str, *, user_id: str, identity: str, field: str
) -> str | None:
    """Return the key a valid token carries, or None (any failure, never which one)."""
    try:
        payload: object = _serializer(context).loads(token, max_age=TOKEN_MAX_AGE)
    except BadData:
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("a") != user_id or payload.get("m") != identity or payload.get("f") != field:
        return None
    key = payload.get("k")
    return key if is_key(key) else None
