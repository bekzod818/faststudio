"""The release check for ADR-0029 §2 and §5: what a 1.x minor or patch may contain."""

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_changelog_policy.py"


@pytest.fixture(scope="module")
def policy() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_changelog_policy", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _changelog(version: str, body: str) -> str:
    return (
        f"# Changelog\n\n## [Unreleased]\n\n## [{version}] - 2027-03-01\n\n{body}\n"
        "## [1.0.0] - 2027-01-01\n\n### Removed\n\n- Old things.\n"
    )


CLEAN = """### Added

- A new option.

### Changed

- The list page loads faster.

### Fixed

- A crash.
"""


@pytest.mark.parametrize("version", ["1.1.0", "1.1.1", "1.2.0rc1", "2.0.0", "0.8.0"])
def test_a_clean_section_passes(policy: ModuleType, version: str) -> None:
    assert policy.problems(_changelog(version, CLEAN), version) == []


def test_removed_in_a_minor_is_refused(policy: ModuleType) -> None:
    body = "### Removed\n\n- `Admin(foo=)`.\n"
    assert policy.problems(_changelog("1.1.0", body), "1.1.0") == [
        "1.1.0: a Removed entry is allowed only in a major release, "
        "or marked **Security** (ADR-0029 §1.7, §1.8): - `Admin(foo=)`."
    ]


def test_a_breaking_change_in_a_patch_is_refused(policy: ModuleType) -> None:
    body = "### Changed\n\n- **Breaking** `page` now starts at 0,\n  not 1.\n"
    found = policy.problems(_changelog("1.0.3", body), "1.0.3")
    assert len(found) == 1
    assert found[0].startswith("1.0.3: a **Breaking** entry is allowed only in a major")
    assert "not 1." in found[0]


def test_security_marked_entries_pass(policy: ModuleType) -> None:
    body = (
        "### Changed\n\n"
        "- **Security** **Breaking** sessions now expire after 8 hours (was 12).\n\n"
        "### Removed\n\n"
        "- **Security** the insecure `md5` hash fallback.\n"
    )
    assert policy.problems(_changelog("1.2.0", body), "1.2.0") == []


@pytest.mark.parametrize(
    "body",
    [
        "### Removed\n\n* `Admin(foo=)`.\n",
        "### Removed\n\n+ `Admin(foo=)`.\n",
        "### removed\n\n- `Admin(foo=)`.\n",
        "### Removed (Breaking)\n\n- `Admin(foo=)`.\n",
        "### Removed\n\n- Removed the **Security** page; see `Admin(foo=)`.\n",
        "### Fixed\n\n- **Breaking** `page` now starts at 0.\n",
        "### Changed\n\n- `page` now starts at 0.\n**Breaking** for clients.\n",
        "### Changed\n\n- `page` now starts at 0.\n\tIt is **Breaking**.\n",
        "### Removed\n\n#### Python API\n\n- `Admin(foo=)`.\n",
        "### Removed:\n\n- `Admin(foo=)`.\n",
        "### Removals\n\n- `Admin(foo=)`.\n",
    ],
    ids=[
        "star-bullet",
        "plus-bullet",
        "lower-case-heading",
        "heading-with-suffix",
        "security-not-leading",
        "breaking-under-fixed",
        "lazy-continuation",
        "tab-continuation",
        "sub-heading",
        "heading-punctuation",
        "plural-heading",
    ],
)
def test_entries_cannot_slip_past_the_check(policy: ModuleType, body: str) -> None:
    found = policy.problems(_changelog("1.1.0", body), "1.1.0")
    assert len(found) == 1, found
    assert "`page`" in found[0] or "`Admin(foo=)`" in found[0]


def test_a_security_break_in_a_patch_needs_an_advisory(policy: ModuleType) -> None:
    hardening = "### Changed\n\n- **Security** **Breaking** sessions expire after 8 hours.\n"
    assert policy.problems(_changelog("1.2.1", hardening), "1.2.1") == [
        "1.2.1: a **Security** break in a patch release must cite its GHSA or CVE id; "
        "tightening a default waits for a minor (ADR-0029 §1.7, §1.8): "
        "- **Security** **Breaking** sessions expire after 8 hours."
    ]
    fix = (
        "### Removed\n\n- **Security** the `md5` hash fallback "
        "(GHSA-abcd-1234-wxyz, CVE-2027-12345).\n"
    )
    assert policy.problems(_changelog("1.2.1", fix), "1.2.1") == []
    assert policy.problems(_changelog("1.3.0", hardening), "1.3.0") == []


@pytest.mark.parametrize("heading", ["### Deprecated", "### Deprecations", "### deprecated:"])
def test_every_deprecated_heading_is_checked_in_a_patch(policy: ModuleType, heading: str) -> None:
    body = f"{heading}\n\n- `Admin(old=)`.\n"
    assert len(policy.problems(_changelog("1.2.1", body), "1.2.1")) == 1


def test_an_advisory_id_is_not_borrowed_from_a_later_section(policy: ModuleType) -> None:
    body = (
        "### Removed\n\n- **Security** the `md5` hash fallback.\n\n"
        "### Security\n\nSee GHSA-abcd-1234-wxyz for the session fix.\n"
    )
    found = policy.problems(_changelog("1.2.1", body), "1.2.1")
    assert len(found) == 1
    assert "must cite its GHSA or CVE id" in found[0]
    assert found[0].endswith(": - **Security** the `md5` hash fallback.")


@pytest.mark.parametrize(
    "heading",
    [
        "### Breaking changes",
        "### 🔥 Removed",
        "### 1. Removed",
        "### Fixes",
        "### ",
        "#### Removed",
    ],
    ids=["breaking-changes", "emoji", "number", "unknown-word", "empty", "sub-heading-alone"],
)
def test_an_unknown_heading_is_refused(policy: ModuleType, heading: str) -> None:
    body = f"{heading}\n\n- `Admin(foo=)`.\n"
    found = policy.problems(_changelog("1.1.0", body), "1.1.0")
    assert found == [
        f"1.1.0: unknown heading {heading.strip()!r}; use one of Added, Changed, Deprecated, "
        "Removed, Fixed, Security, Documentation, Tests, CI (ADR-0029 §5)"
    ]


@pytest.mark.parametrize(
    "heading",
    ["### Added", "### documentation", "### Tests", "### CI", "### Security", "### Fixed:"],
)
def test_the_known_headings_pass(policy: ModuleType, heading: str) -> None:
    body = f"{heading}\n\n- A thing.\n\n#### Details\n\n- More.\n"
    assert policy.problems(_changelog("1.1.0", body), "1.1.0") == []


def test_a_deprecation_in_a_patch_is_refused(policy: ModuleType) -> None:
    body = "### Deprecated\n\n- `Admin(old=)`; use `new=`.\n"
    assert policy.problems(_changelog("1.2.1", body), "1.2.1") == [
        "1.2.1: deprecations land only in minor releases (ADR-0029 §2): "
        "- `Admin(old=)`; use `new=`."
    ]
    assert policy.problems(_changelog("1.3.0", body), "1.3.0") == []


@pytest.mark.parametrize("version", ["2.0.0", "0.8.0", "0.8.1"])
def test_majors_and_0x_are_not_checked(policy: ModuleType, version: str) -> None:
    body = "### Removed\n\n- Everything deprecated.\n\n### Deprecated\n\n- Something.\n"
    assert policy.problems(_changelog(version, body), version) == []


def test_a_missing_version_is_an_error(policy: ModuleType) -> None:
    with pytest.raises(LookupError, match=r"1\.4\.0 not found"):
        policy.problems(_changelog("1.1.0", CLEAN), "1.4.0")


@pytest.mark.parametrize("version", ["1", "v1.1.0", "1.1", "1.1.0.post1"])
def test_a_malformed_version_is_an_error(policy: ModuleType, version: str) -> None:
    with pytest.raises(ValueError, match=r"X\.Y\.Z"):
        policy.problems(_changelog("1.1.0", CLEAN), version)


def test_main_reports_and_exits(
    policy: ModuleType, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(_changelog("1.1.0", "### Removed\n\n- A thing.\n"), encoding="utf-8")
    assert policy.main(["1.1.0"], changelog) == 1
    assert "Removed entry is allowed only" in capsys.readouterr().err
    changelog.write_text(_changelog("1.1.0", CLEAN), encoding="utf-8")
    assert policy.main(["1.1.0"], changelog) == 0
    assert "OK" in capsys.readouterr().out
    assert policy.main(["1.9.0"], changelog) == 1
    assert "not found" in capsys.readouterr().err
    assert policy.main([], changelog) == 2
