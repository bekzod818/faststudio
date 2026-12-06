"""Audit `changes`: diffs, many-to-many entries and the 64 KiB cap (ADR-0016 §3)."""

from __future__ import annotations

import json

from faststudio.api._audit import MAX_CHANGES_BYTES, capped, created, deleted, diff
from faststudio.audit import REDACTED, TRUNCATED


def _size(value: object) -> int:
    return len(json.dumps(value, separators=(",", ":")).encode())


def test_diff_keeps_only_changed_fields() -> None:
    assert diff({"a": 1, "b": "x"}, {"a": 2, "b": "x"}) == {"a": [1, 2]}
    assert created({"a": 1}) == {"a": [None, 1]}
    assert deleted({"a": 1}) == {"a": [1, None]}


def test_small_changes_are_unchanged() -> None:
    changes = {"a": [1, 2], "tags": {"added": [1], "removed": []}}
    assert capped(changes) == changes


def test_the_largest_values_are_cut_until_the_event_fits() -> None:
    big = "x" * (MAX_CHANGES_BYTES // 2)
    changes = {"body": [big, big + "y"], "title": ["a", "b"], "notes": big}
    result = capped(changes)
    assert _size(result) <= MAX_CHANGES_BYTES
    assert result["title"] == ["a", "b"]  # small values survive
    assert TRUNCATED in json.dumps(result)
    assert changes["body"] == [big, big + "y"]  # the input is not modified


def test_many_to_many_entries_are_cut_on_their_own() -> None:
    keys = list(range(20_000))
    result = capped({"tags": {"added": keys, "removed": [1]}})
    assert result == {"tags": {"added": TRUNCATED, "removed": [1]}}


def test_redacted_values_stay_redacted() -> None:
    big = "x" * (MAX_CHANGES_BYTES + 10)
    result = capped({"ssn": [REDACTED, REDACTED], "body": [big, None]})
    assert result == {"ssn": [REDACTED, REDACTED], "body": [TRUNCATED, None]}


def test_many_field_names_alone_cannot_loop_forever() -> None:
    changes = {f"f{i:06d}": None for i in range(20_000)}  # names alone exceed the cap
    assert capped(changes) == changes


def test_redacted_fingerprints_never_print_their_digest() -> None:
    from faststudio.api._audit import _hidden  # noqa: PLC0415

    hidden = _hidden("hunter2")
    assert repr(hidden) == "_Hidden()"
    assert hidden == _hidden("hunter2")  # still compared by value
    assert hidden != _hidden("other")
