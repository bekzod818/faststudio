"""The server-side sessions table (ADR-0017 §12)."""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from weakref import WeakSet

from sqlalchemy import BigInteger, Integer, String
from sqlalchemy.orm import Mapped, MappedAsDataclass, mapped_column

from faststudio.exceptions import ConfigurationError

__all__ = ["SessionMixin", "SessionModels"]

_NAME = re.compile(r"[a-z][a-z0-9_]{0,62}")
_USED: WeakSet[type] = WeakSet()


class SessionMixin:
    """Columns of `FastStudioSession`: one row per session, keyed by the token's SHA-256."""

    #: Hex SHA-256 of the cookie's token; the token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64))
    account_id: Mapped[str] = mapped_column(String(255), index=True)
    auth_version: Mapped[str] = mapped_column(String(255))
    created_at: Mapped[int] = mapped_column(BigInteger)
    seen: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[int] = mapped_column(BigInteger, index=True)
    idle_timeout: Mapped[int | None] = mapped_column(Integer)

    if TYPE_CHECKING:

        def __init__(self, **kwargs: Any) -> None:  # noqa: ANN401 - declarative constructor
            ...


class SessionModels:
    """Declare the sessions table on your declarative `Base`.

    Example::

        sessions = SessionModels(Base)  # table faststudio_session

    Attributes:
        session: The mapped `FastStudioSession` class.

    """

    def __init__(self, base: type[Any], *, table_name: str = "faststudio_session") -> None:
        """Map the sessions table on `base` (a SQLAlchemy 2.0 declarative base)."""
        candidate: object = base  # untyped callers
        if (
            not isinstance(candidate, type)
            or getattr(candidate, "metadata", None) is None
            or not hasattr(candidate, "registry")
        ):
            msg = "SessionModels: base must be a SQLAlchemy declarative base class."
            raise ConfigurationError(msg)
        name: object = table_name
        if not isinstance(name, str) or not _NAME.fullmatch(name):
            msg = "SessionModels: table_name must match [a-z][a-z0-9_]{0,62}."
            raise ConfigurationError(msg)
        if issubclass(base, MappedAsDataclass):
            msg = "SessionModels: dataclass-mapped bases (MappedAsDataclass) are not supported."
            raise ConfigurationError(msg)
        if base in _USED:
            msg = f"SessionModels was already called for {base.__name__}."
            raise ConfigurationError(msg)
        self.session: type[SessionMixin] = type(
            "FastStudioSession", (SessionMixin, base), {"__tablename__": table_name}
        )
        _USED.add(base)
