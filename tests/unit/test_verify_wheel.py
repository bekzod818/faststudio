import importlib.util
import zipfile
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "verify_wheel.py"


@pytest.fixture(scope="module")
def verify_wheel() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_wheel", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


METADATA = (
    "Metadata-Version: 2.4\nName: faststudio\nProvides-Extra: redis\n"
    "Requires-Dist: redis>=5; extra == 'redis'\nProvides-Extra: excel\n"
    "Requires-Dist: openpyxl>=3.1.3,<4; extra == 'excel'\n"
)


def _make_wheel(tmp_path: Path, names: list[str], metadata: str = METADATA) -> Path:
    wheel = tmp_path / "faststudio-0.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as zf:
        for name in names:
            zf.writestr(name, "x")
        zf.writestr("faststudio-0.0.0.dist-info/METADATA", metadata)
    return wheel


def test_valid_wheel(tmp_path: Path, verify_wheel: ModuleType) -> None:
    wheel = _make_wheel(
        tmp_path,
        [
            "faststudio/py.typed",
            "faststudio/static/index.html",
            "faststudio/static/assets/a.js",
            "faststudio/schemas/contract.schema.json",
            "faststudio/auth/data/common-passwords.txt.gz",
            "faststudio/auth/data/NOTICE",
            "faststudio-0.2.0.dist-info/licenses/THIRD_PARTY_NOTICES",
        ],
    )
    assert verify_wheel.verify(wheel) == []
    assert verify_wheel.main([str(wheel)]) == 0


def test_wheel_without_spa_fails(tmp_path: Path, verify_wheel: ModuleType) -> None:
    wheel = _make_wheel(tmp_path, ["faststudio/py.typed", "faststudio/static/assets/a.js.map"])
    problems = verify_wheel.verify(wheel)
    assert "missing faststudio/static/index.html" in problems
    assert any("JavaScript bundle" in p for p in problems)
    assert any("source maps" in p for p in problems)
    assert "missing faststudio/auth/data/NOTICE" in problems  # the bundled list's provenance
    assert "missing THIRD_PARTY_NOTICES in the wheel metadata" in problems
    assert verify_wheel.main([str(wheel)]) == 1


def test_usage(verify_wheel: ModuleType) -> None:
    assert verify_wheel.main([]) == 2


def test_the_redis_extra_must_stay_optional(tmp_path: Path, verify_wheel: ModuleType) -> None:
    missing = verify_wheel.verify(_make_wheel(tmp_path, [], metadata="Name: faststudio\n"))
    assert "the wheel metadata does not list the redis extra" in missing
    required = verify_wheel.verify(
        _make_wheel(tmp_path, [], metadata="Provides-Extra: redis\nRequires-Dist: redis>=5\n")
    )
    assert "redis must be required only by the redis extra" in required


def test_the_excel_extra_must_stay_optional(tmp_path: Path, verify_wheel: ModuleType) -> None:
    missing = verify_wheel.verify(_make_wheel(tmp_path, [], metadata="Name: faststudio\n"))
    assert "the wheel metadata does not list the excel extra" in missing
    assert "openpyxl must be required only by the excel extra" in missing
    required = verify_wheel.verify(
        _make_wheel(tmp_path, [], metadata="Provides-Extra: excel\nRequires-Dist: openpyxl>=3.1\n")
    )
    assert "openpyxl must be required only by the excel extra" in required
    assert "the wheel metadata does not list the excel extra" not in required
