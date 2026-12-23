import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_release_tag.py"


@pytest.fixture(scope="module")
def guard() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_release_tag", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _init(version: str) -> str:
    return f'"""FastStudio."""\n\n__version__ = "{version}"\n'


@pytest.mark.parametrize(
    "version", ["0.6.0", "0.6.0rc1", "0.6.0a2", "0.6.0b10", "1.0.0", "10.20.30rc4"]
)
def test_final_and_prerelease_tags_are_released(guard: ModuleType, version: str) -> None:
    assert guard.check(_init(version), f"v{version}") == version


@pytest.mark.parametrize(
    "version",
    [
        "0.7.0.dev0",
        "0.6.0.post1",
        "0.6.0+local",
        "0.6.0rc1.dev0",
        "0.6.0-rc1",
        "0.6.0rc",
        "1.0",
        "-n",
    ],
)
def test_dev_post_local_and_malformed_versions_are_refused(guard: ModuleType, version: str) -> None:
    with pytest.raises(ValueError, match="not a releasable version"):
        guard.check(_init(version), f"v{version}")


def test_a_tag_that_differs_from_the_version_is_refused(guard: ModuleType) -> None:
    with pytest.raises(ValueError, match=r"tag v0\.6\.1 != v0\.6\.0"):
        guard.check(_init("0.6.0"), "v0.6.1")


def test_a_file_without_a_version_is_refused(guard: ModuleType) -> None:
    with pytest.raises(ValueError, match="__version__ not found"):
        guard.check('"""No version."""\n', "v0.6.0")


def test_a_version_split_over_lines_is_refused(guard: ModuleType) -> None:
    with pytest.raises(ValueError, match="__version__ not found"):
        guard.check('__version__ = "0.6.0\n"\n', "v0.6.0\n")


def test_the_repository_version_is_read(guard: ModuleType) -> None:
    text = guard.INIT.read_text(encoding="utf-8")
    assert '__version__ = "' in text


def test_main_reports_a_refusal(
    guard: ModuleType,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    init = tmp_path / "__init__.py"
    init.write_text(_init("0.7.0.dev0"), encoding="utf-8")
    monkeypatch.setattr(guard, "INIT", init)
    assert guard.main(["v0.7.0.dev0"]) == 1
    assert "::error::" in capsys.readouterr().err


def test_main_accepts_a_release(
    guard: ModuleType,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    init = tmp_path / "__init__.py"
    init.write_text(_init("0.7.0"), encoding="utf-8")
    monkeypatch.setattr(guard, "INIT", init)
    assert guard.main(["v0.7.0"]) == 0
    assert capsys.readouterr().out == "0.7.0\n"


def test_main_needs_one_argument(guard: ModuleType) -> None:
    assert guard.main([]) == 2


@pytest.mark.parametrize("case", [("0.7.1", 0), ("0.7.1rc1", 0), ("0.8.0.dev0", 1)])
def test_current_checks_the_package_version_itself(
    guard: ModuleType,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: tuple[str, int],
) -> None:
    """Manual TestPyPI runs have no tag: ``--current`` checks __version__ alone."""
    version, code = case
    init = tmp_path / "__init__.py"
    init.write_text(_init(version), encoding="utf-8")
    monkeypatch.setattr(guard, "INIT", init)
    assert guard.main(["--current"]) == code
    captured = capsys.readouterr()
    if code == 0:
        assert captured.out == f"{version}\n"
    else:
        assert "is not a releasable version" in captured.err


def test_current_without_a_version_is_refused(
    guard: ModuleType,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    init = tmp_path / "__init__.py"
    init.write_text('"""FastStudio."""\n', encoding="utf-8")
    monkeypatch.setattr(guard, "INIT", init)
    assert guard.main(["--current"]) == 1
    assert "__version__ not found" in capsys.readouterr().err
