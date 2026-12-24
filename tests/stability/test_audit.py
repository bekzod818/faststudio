"""The 1.0 API audit gives every pinned item a verdict (M68, ADR-0030).

``docs/api-audit-1.0.md`` holds one verdict per item of the M67 stability
tables and the frozen contract baseline. A row names one item, or a pattern
whose only wildcard is ``*``; the most specific matching row decides.
"""

from __future__ import annotations

import pytest

from tests.stability import _audit
from tests.stability._audit import AuditError, Row, parse_rows, resolve, verdicts

# -- the parser and the resolver, on small inputs ---------------------------

DOC = """\
# Audit

Text outside the markers is ignored: | `py:ignored` | keep | |

<!-- audit:begin -->
## Python

| Item | Verdict | Notes |
|---|---|---|
| `py:pkg.*` | keep | Frozen as it is. |
| `py:pkg.Thing(old)` | rename | Becomes `new`. Migration: pass `new=` instead of `old=`. |
| `py:pkg.helper` | make private | Migration: copy the helper; it is removed in 1.0. |
<!-- audit:end -->

| `py:after` | keep | |
"""


def test_rows_are_read_only_between_the_markers() -> None:
    rows = parse_rows(DOC)
    assert [row.pattern for row in rows] == ["py:pkg.*", "py:pkg.Thing(old)", "py:pkg.helper"]
    assert rows[1] == Row(
        "py:pkg.Thing(old)",
        "rename",
        "Becomes `new`. Migration: pass `new=` instead of `old=`.",
        line=11,
    )


def test_the_most_specific_row_wins() -> None:
    rows = parse_rows(DOC)
    items = {"py:pkg.Thing", "py:pkg.Thing(old)", "py:pkg.helper", "py:pkg.Other(x)"}
    chosen = resolve(items, rows)
    assert {item: row.verdict for item, row in chosen.items()} == {
        "py:pkg.Thing": "keep",
        "py:pkg.Thing(old)": "rename",
        "py:pkg.helper": "make private",
        "py:pkg.Other(x)": "keep",
    }


def test_a_wildcard_matches_any_text_and_nothing_else_is_special() -> None:
    rows = [Row("route:GET /api/v1/*", "keep", "", line=1)]
    chosen = resolve(
        {"route:GET /api/v1/meta", "route:GET /api/v2/meta", "route:GET /api/v1/[x]"}, rows
    )
    assert set(chosen) == {"route:GET /api/v1/meta", "route:GET /api/v1/[x]"}


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("<!-- audit:begin -->\n| `py:a` | maybe | |\n<!-- audit:end -->\n", "unknown verdict"),
        ("<!-- audit:begin -->\n| `py:a` | keep |\n<!-- audit:end -->\n", "three cells"),
        ("<!-- audit:begin -->\n| py:a | keep | |\n<!-- audit:end -->\n", "in backticks"),
        (
            "<!-- audit:begin -->\n| `py:a` | keep | |\n| `py:a` | keep | |\n<!-- audit:end -->\n",
            "twice",
        ),
        (
            "<!-- audit:begin -->\n| `py:a` | rename | New name. |\n<!-- audit:end -->\n",
            "Migration:",
        ),
        ("<!-- audit:begin -->\n| `py:a` | fix | Migration: |\n<!-- audit:end -->\n", "Migration:"),
        ("| `py:a` | keep | |\n", "markers"),
        ("<!-- audit:begin -->\n<!-- audit:begin -->\n<!-- audit:end -->\n", "markers"),
        ("<!-- audit:begin -->\n<!-- audit:end -->\n", "no rows"),
    ],
)
def test_malformed_documents_are_refused(text: str, message: str) -> None:
    with pytest.raises(AuditError, match=message):
        parse_rows(text)


def test_an_uncovered_item_and_a_stale_row_are_both_reported() -> None:
    rows = [Row("py:pkg.Thing", "keep", "", line=3), Row("py:gone", "keep", "", line=4)]
    problems = _audit.problems({"py:pkg.Thing", "py:pkg.New"}, rows)
    assert problems == [
        "py:pkg.New has no verdict row",
        "line 4: `py:gone` matches no pinned item",
    ]


# -- the item list ------------------------------------------------------------


def test_items_come_from_every_table_and_the_contract() -> None:
    items = _audit.pinned_items()
    prefixes = {item.split(":", 1)[0] for item in items}
    assert prefixes == set(_audit.FAMILIES)
    expected = {
        "py:faststudio.admin.Admin",
        "py:faststudio.admin.Admin(engine)",
        "py:faststudio.model_admin.ModelAdmin.column_labels",
        "py:faststudio.model_admin.ModelAdmin.has_view_permission",
        "py:faststudio.audit.AuditEvent.occurred_at",
        "py:faststudio.storage.Storage.keys",
        "literal:faststudio.audit.Source",
        "route:POST /api/v1/auth/login",
        "error:csrf_failed",
        "issue:extra_forbidden",
        "limit:list.max_list_offset_default",
        "header:referrer-policy",
        "header:request x-faststudio-csrf",
        "hook:ActionRefused from an action",
        "cli:createadmin",
        "cli:changepassword username",
        "cli:exit 130",
        "wire:cookie faststudio_session",
        "wire:env FASTSTUDIO_SECRET_KEY",
        "wire:storage faststudio:theme",
        "contrib:faststudio_user",
        "contrib:faststudio_user.email",
        "stored:audit.action change_password",
        "stored:permission.view",
        "contract:FieldMeta",
        "contract:FieldMeta.help_text",
        "contract:ErrorCode=csrf_failed",
    }
    assert expected <= items, sorted(expected - items)


def test_self_and_cls_are_not_items() -> None:
    items = _audit.pinned_items()
    assert not [item for item in items if item.endswith(("(self)", "(cls)"))]


# -- the committed audit ------------------------------------------------------


def test_every_pinned_item_has_exactly_one_verdict_and_no_row_is_stale() -> None:
    problems = _audit.problems(_audit.pinned_items(), parse_rows(_audit.read_document()))
    assert not problems, "\n".join(problems)


def test_every_verdict_other_than_keep_has_a_migration_line() -> None:
    for row in parse_rows(_audit.read_document()):
        if row.verdict != "keep":
            assert "Migration:" in row.notes, f"line {row.line}: {row.pattern}"


def test_the_verdict_counts_are_stable_to_read() -> None:
    counts = verdicts()
    assert set(counts) <= set(_audit.VERDICTS)
    assert sum(counts.values()) == len(_audit.pinned_items())
