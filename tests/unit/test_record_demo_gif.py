"""scripts/record_demo_gif.py: the README demo GIF of examples/rbac."""

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "record_demo_gif.py"


@pytest.fixture(scope="module")
def recorder() -> ModuleType:
    spec = importlib.util.spec_from_file_location("record_demo_gif", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["record_demo_gif"] = module
    spec.loader.exec_module(module)
    return module


def test_two_ffmpeg_passes_build_and_use_one_palette(recorder: ModuleType) -> None:
    video, palette, out = Path("v.webm"), Path("p.png"), Path("o.gif")
    first, second = recorder.ffmpeg_commands("/bin/ffmpeg", video, palette, out)
    assert first[0] == second[0] == "/bin/ffmpeg"
    assert first[-1] == "p.png"
    for command in (first, second):
        assert command[command.index("-ss") + 1] == str(recorder.START)
        assert command.index("-ss") < command.index("-i")
    assert "palettegen" in first[first.index("-vf") + 1]
    assert second[second.index("-i", second.index("-i") + 1) + 1] == "p.png"
    assert "paletteuse" in second[second.index("-lavfi") + 1]
    assert second[-1] == "o.gif"
    assert f"scale={recorder.WIDTH}" in first[first.index("-vf") + 1]
    assert f"max_colors={recorder.COLORS}" in first[first.index("-vf") + 1]


def test_exactly_one_video_is_expected(recorder: ModuleType, tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        recorder.find_video(tmp_path)
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "video.webm").write_bytes(b"x")
    assert recorder.find_video(tmp_path) == tmp_path / "a" / "video.webm"
    (tmp_path / "b").mkdir()
    (tmp_path / "b" / "video.webm").write_bytes(b"x")
    with pytest.raises(SystemExit):
        recorder.find_video(tmp_path)


def test_missing_tools_are_reported(recorder: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder.shutil, "which", lambda _tool: None)
    with pytest.raises(SystemExit, match="must be on PATH"):
        recorder.main([])


def test_the_committed_gif_fits_the_large_file_limit(recorder: ModuleType) -> None:
    assert recorder.DEFAULT_OUT.stat().st_size <= recorder.MAX_BYTES
