"""contrib.audit configuration, `prune` arguments and the byte-wise key comparison."""

from __future__ import annotations

from datetime import datetime
from typing import Any

import pytest
from sqlalchemy import Enum, Integer, String, column, select
from sqlalchemy import inspect as sa_inspect
from sqlalchemy.dialects import mysql, postgresql, sqlite
from sqlalchemy.orm import DeclarativeBase, MappedAsDataclass

from faststudio import ConfigurationError
from faststudio.audit import _BinaryKey, _wire_key
from faststudio.contrib.audit import AuditModels, DatabaseAuditSink


class _Base(DeclarativeBase):
    pass


class _DataclassBase(MappedAsDataclass, DeclarativeBase):
    pass


def test_audit_models_validate_their_arguments() -> None:
    bad: list[Any] = [object, "Base"]
    for base in bad:
        with pytest.raises(ConfigurationError, match="declarative base"):
            AuditModels(base)
    with pytest.raises(ConfigurationError, match="table_name"):
        AuditModels(_Base, table_name="Bad-Name")
    with pytest.raises(ConfigurationError, match="MappedAsDataclass"):
        AuditModels(_DataclassBase)
    models = AuditModels(_Base, table_name="audit_trail")
    table = sa_inspect(models.event).local_table
    assert table.name == "audit_trail"
    assert {"ix_audit_trail_model_key"} <= {i.name for i in table.indexes}
    with pytest.raises(ConfigurationError, match="already called"):
        AuditModels(_Base)


async def test_the_sink_validates_its_arguments() -> None:
    class Other(DeclarativeBase):
        pass

    models = AuditModels(Other)
    flag: Any = "yes"
    with pytest.raises(ConfigurationError, match="record_unknown_usernames"):
        DatabaseAuditSink(models, record_unknown_usernames=flag)
    sink = DatabaseAuditSink(models)
    assert sink.record_unknown_usernames is False
    naive: Any = datetime(2026, 1, 1)
    with pytest.raises(ValueError, match="timezone-aware"):
        await sink.prune(None, naive)  # type: ignore[arg-type]


def _sql(dialect: Any) -> str:
    statement = select(_BinaryKey(column("k", String))).where(
        _BinaryKey(column("k", String)) == "a"
    )
    return str(statement.compile(dialect=dialect))


def test_keys_compare_byte_for_byte_on_every_database() -> None:
    assert "CAST(k AS BINARY)" in _sql(mysql.dialect())
    assert "(k) COLLATE BINARY" in _sql(sqlite.dialect())
    pg: Any = postgresql.dialect  # untyped in SQLAlchemy's stubs
    assert "BINARY" not in _sql(pg())  # already exact for deterministic collations


def test_only_integer_and_string_keys_have_a_wire_form() -> None:
    assert _wire_key(column("k", Integer)) is not None
    assert _wire_key(column("k", String)) is not None
    uuid_type: Any = postgresql.UUID()
    assert _wire_key(column("k", uuid_type)) is None
    # Enums store member names, while keys are their values: never compared.
    assert _wire_key(column("k", Enum("a", "b", name="kind"))) is None


def test_redacted_many_to_many_fields_record_no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace  # noqa: PLC0415

    from faststudio.api import _audit  # noqa: PLC0415

    context = SimpleNamespace(capabilities=SimpleNamespace(account_guard=None))
    monkeypatch.setattr(_audit, "_context", lambda request: context)
    registered: Any = SimpleNamespace(audit_redact=frozenset({"tags"}), many_to_many={})
    request: Any = None
    changes = _audit.link_changes(request, registered, {"tags": [1]}, {"tags": [2]})
    assert changes == {"tags": "[redacted]"}
