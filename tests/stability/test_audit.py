"""The 1.0 API audit gives every pinned item a verdict (M68, ADR-0030).

``docs/api-audit-1.0.md`` holds one verdict per item of the M67 stability
tables and the frozen contract baseline. A row names one item, or a pattern
whose only wildcard is ``*``; the most specific matching row decides. An item
pinned after ``audit_items.txt`` was frozen needs a row of its own.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.stability import _audit
from tests.stability._audit import (
    AuditError,
    Row,
    parse_rows,
    parse_totals,
    resolve,
    verdicts,
)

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

Totals: keep 2, document 0, fix 0, rename 1, make private 1.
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


def _marked(*lines: str) -> str:
    return "\n".join(("<!-- audit:begin -->", *lines, "<!-- audit:end -->")) + "\n"


def test_an_indented_row_is_still_a_row() -> None:
    rows = parse_rows(
        _marked("| Item | Verdict | Notes |", "|---|---|---|", "  | `py:a` | keep | |")
    )
    assert rows == [Row("py:a", "keep", "", line=4)]


@pytest.mark.parametrize(
    ("line", "message"),
    [
        pytest.param(
            "| `py:a` | fix | Migration: x", "start and end with `|`", id="no-trailing-pipe"
        ),
        pytest.param(
            "    | `py:a` | fix | Migration: x", "start and end with `|`", id="indented-no-trailing"
        ),
        pytest.param("|", "start and end with `|`", id="lone-pipe"),
        pytest.param("| `py:a` | fix |", "three cells", id="two-cells"),
        pytest.param("  | `py:a` | fix |", "three cells", id="indented-two-cells"),
        pytest.param("| `py:a` | keep | a | b |", "not allowed inside a cell", id="pipe-in-notes"),
        pytest.param("| `py:a` | keep | a \\| b |", "not even escaped", id="escaped-pipe-in-notes"),
        pytest.param("| `py:a|b` | keep | |", "not allowed inside a cell", id="pipe-in-item"),
        pytest.param("|---|---|", "three cells", id="short-separator"),
        pytest.param("| Item | Verdict |", "three cells", id="short-header"),
        pytest.param("| Item | Verdict | Note |", "table header", id="misspelt-header"),
        pytest.param("|| `py:a` | keep |", "in backticks", id="empty-first-cell"),
    ],
)
def test_a_malformed_table_line_is_refused_with_its_line_number(line: str, message: str) -> None:
    # Before M68's review such a line was skipped, and `py:*` decided `py:a`.
    text = _marked("| Item | Verdict | Notes |", "|---|---|---|", "| `py:*` | keep | |", line)
    with pytest.raises(AuditError, match=message) as raised:
        parse_rows(text)
    assert str(raised.value).startswith("line 5: ")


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
    items = {"py:pkg.Thing", "py:pkg.New"}
    problems = _audit.problems(items, rows, frozen=frozenset(items))
    assert problems == [
        "py:pkg.New has no verdict row",
        "line 4: `py:gone` matches no pinned item",
    ]


@pytest.mark.parametrize("verdicts", [("keep", "keep"), ("keep", "fix")])
def test_equally_specific_rows_are_a_tie_whatever_their_verdicts(
    verdicts: tuple[str, str],
) -> None:
    # Both have five literal characters and one `*`: document order would decide.
    # A row that only ties is not also reported as deciding nothing.
    rows = [Row("py:a*c", verdicts[0], "", line=3), Row("py:ab*", verdicts[1], "", line=4)]
    items = {"py:abc"}
    assert _audit.problems(items, rows, frozen=frozenset(items)) == [
        "py:abc is decided by equally specific rows: `py:a*c` (line 3), `py:ab*` (line 4)",
    ]


def test_a_row_that_decides_nothing_is_reported_as_shadowed() -> None:
    rows = [Row("py:a*", "keep", "", line=3), Row("py:ab", "keep", "", line=4)]
    items = {"py:ab"}
    assert _audit.problems(items, rows, frozen=frozenset(items)) == [
        "line 3: `py:a*` decides no item; a more specific row decides every item it matches",
    ]


# -- the frozen item list -------------------------------------------------------

M68 = frozenset({"py:pkg.Thing", "py:pkg.Old"})
BROAD = Row("py:pkg.*", "keep", "", line=3)


def test_an_item_pinned_later_is_refused_when_only_a_wildcard_decides_it() -> None:
    items = set(M68) | {"py:pkg.New"}
    assert _audit.problems(items, [BROAD], frozen=M68) == [
        "py:pkg.New is not in audit_items.txt and needs a row of its own;"
        " only `py:pkg.*` (line 3) decides it",
    ]


def test_an_item_pinned_later_passes_with_a_row_of_its_own() -> None:
    items = set(M68) | {"py:pkg.New"}
    rows = [BROAD, Row("py:pkg.New", "keep", "", line=4)]
    assert _audit.problems(items, rows, frozen=M68) == []


def test_a_frozen_item_that_is_no_longer_pinned_fails_until_the_list_is_regenerated() -> None:
    items = {"py:pkg.Thing"}
    assert _audit.problems(items, [BROAD], frozen=M68) == [
        "py:pkg.Old is in audit_items.txt but no longer pinned; regenerate the list",
    ]
    regenerated = _audit.parse_items(_audit.render_items(items))
    assert _audit.problems(items, [BROAD], frozen=regenerated) == []


def test_the_list_command_checks_and_rewrites_the_list(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "audit_items.txt"
    assert _audit.main([], path=path) == 1
    assert _audit.main(["--write"], path=path) == 0
    assert path.read_text(encoding="utf-8") == _audit.render_items(_audit.pinned_items())
    assert _audit.main([], path=path) == 0
    path.write_text("py:gone\n", encoding="utf-8")
    assert _audit.main([], path=path) == 1
    assert _audit.main(["--check"], path=path) == 2
    assert capsys.readouterr().out.splitlines() == [
        "stale: audit_items.txt",
        "wrote: audit_items.txt",
        "stale: audit_items.txt",
    ]


def test_the_committed_list_is_sorted_with_one_id_per_line() -> None:
    text = _audit.FROZEN_ITEMS.read_text(encoding="utf-8")
    items = _audit.read_frozen_items()
    assert text == _audit.render_items(set(items))
    assert all(item and item == item.strip() for item in items)


# -- the totals line ------------------------------------------------------------


def test_the_totals_line_is_read() -> None:
    assert parse_totals(DOC) == {
        "keep": 2,
        "document": 0,
        "fix": 0,
        "rename": 1,
        "make private": 1,
    }


TABLE = ("| Item | Verdict | Notes |", "|---|---|---|", "| `py:a` | keep | |")


@pytest.mark.parametrize(
    ("lines", "message"),
    [
        pytest.param(TABLE, "exactly one 'Totals:' line$", id="missing"),
        pytest.param(
            (*TABLE, "Totals: keep 1, document 0, fix 0, rename 0, make private 0"),
            "reads exactly",
            id="no-full-stop",
        ),
        pytest.param(
            (*TABLE, "Totals: keep 1, fix 0, document 0, rename 0, make private 0."),
            "reads exactly",
            id="wrong-order",
        ),
        pytest.param(
            (*TABLE, "Totals: keep 1, document 0, fix 0, rename 0."),
            "reads exactly",
            id="verdict-missing",
        ),
        pytest.param(
            (*TABLE, "Totals: keep 01, document 0, fix 0, rename 0, make private 0."),
            "reads exactly",
            id="leading-zero",
        ),
        pytest.param(
            (*TABLE, "  Totals: keep 1, document 0, fix 0, rename 0, make private 0."),
            "reads exactly",
            id="indented",
        ),
        pytest.param(
            (*TABLE, "totals: keep 1, document 0, fix 0, rename 0, make private 0."),
            "reads exactly",
            id="lower-case",
        ),
        pytest.param(
            (
                *TABLE,
                "Totals: keep 1, document 0, fix 0, rename 0, make private 0.",
                "Totals: keep 1, document 0, fix 0, rename 0, make private 0.",
            ),
            r"found on lines 5, 6",
            id="twice",
        ),
        pytest.param(
            (*TABLE[:2], "| Totals: keep 1, document 0, fix 0, rename 0, make private 0. | | |"),
            "exactly one 'Totals:' line$",
            id="inside-a-table",
        ),
    ],
)
def test_a_missing_or_malformed_totals_line_is_refused(
    lines: tuple[str, ...], message: str
) -> None:
    with pytest.raises(AuditError, match=message):
        parse_totals(_marked(*lines))


def test_a_totals_line_outside_the_markers_does_not_count() -> None:
    text = "Totals: keep 1, document 0, fix 0, rename 0, make private 0.\n" + _marked(*TABLE)
    with pytest.raises(AuditError, match=r"exactly one 'Totals:' line$"):
        parse_totals(text)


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
        "literal:faststudio.storage.Upload.kind=image",
        "py:faststudio.Admin",
        "error:http 404",
        "header:scenario download",
        "cli:command_required",
        "wire:spa frontend/src/api/client.ts#CSRF_COOKIE",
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


def test_argparse_help_is_not_an_item() -> None:
    # `cli.global_arguments` holds only `-h --help` today, so it yields no item.
    items = _audit.pinned_items()
    assert not [item for item in items if item.startswith("cli:") and "--help" in item]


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


def test_the_totals_line_states_the_verdict_counts() -> None:
    counts = verdicts()
    stated = parse_totals(_audit.read_document())
    assert stated == {verdict: counts[verdict] for verdict in _audit.TOTALS_ORDER}
