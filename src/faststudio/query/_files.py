"""Statements about stored upload keys (ADR-0023 §6-7; private)."""

from __future__ import annotations

from typing import Any

from sqlalchemy import Column, Select, exists, select

__all__ = ["key_stored_statement"]


def key_stored_statement(column: Column[Any], key: str) -> Select[Any]:
    """Whether any row of `column`'s table stores `key` in it.

    Deliberately unscoped (an internal read, ADR-0014 point 7): a file must
    count as used by rows the admin cannot see, so one key is never given to
    two rows and a file still in use is never deleted. Per table and column,
    not per model, so every mapping of the table is covered. Only a boolean
    is read; the API never reveals which row holds the key.
    """
    return select(exists().where(column == key))
