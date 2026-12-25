"""Record the README demo GIF of examples/rbac.

Runs frontend/demo/rbac.demo.ts with Playwright (frontend/playwright.demo.config.ts:
a throwaway examples/rbac with its built SPA), then turns the video into
docs/assets/demo-rbac.gif with ffmpeg (two passes: a palette, then the GIF).

Needs: the built SPA (``pnpm -C frontend build``), ``pnpm -C frontend install``
with Playwright's Chromium, and ``ffmpeg`` on PATH.

Usage: uv run python scripts/record_demo_gif.py [--out docs/assets/demo-rbac.gif]
"""

from __future__ import annotations

import argparse
import shutil
import subprocess  # fixed argument lists, no shell
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
RESULTS = FRONTEND / "demo-results"
DEFAULT_OUT = ROOT / "docs" / "assets" / "demo-rbac.gif"
#: Seconds cut from the start of the video (the page loading, a blank frame).
START = 0.4
FPS = 6
WIDTH = 800
COLORS = 96
#: The pre-commit check-added-large-files limit (.pre-commit-config.yaml).
MAX_BYTES = 500 * 1024


def ffmpeg_commands(ffmpeg: str, video: Path, palette: Path, out: Path) -> list[list[str]]:
    """The two ffmpeg passes: a palette for the clip, then the GIF that uses it."""
    scale = f"fps={FPS},scale={WIDTH}:-1:flags=lanczos"
    return [
        [ffmpeg, "-y", "-loglevel", "error", "-ss", str(START), "-i", str(video),
         "-vf", f"{scale},palettegen=max_colors={COLORS}:stats_mode=diff", str(palette)],
        [ffmpeg, "-y", "-loglevel", "error", "-ss", str(START), "-i", str(video),
         "-i", str(palette),
         "-lavfi", f"{scale}[x];[x][1:v]paletteuse=dither=none:diff_mode=rectangle",
         "-loop", "0", str(out)],
    ]  # fmt: skip


def find_video(results: Path) -> Path:
    videos = sorted(results.rglob("*.webm"))
    if len(videos) != 1:
        msg = f"expected one video under {results}, found {len(videos)}"
        raise SystemExit(msg)
    return videos[0]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)
    pnpm, ffmpeg = shutil.which("pnpm"), shutil.which("ffmpeg")
    if pnpm is None or ffmpeg is None:
        raise SystemExit("pnpm and ffmpeg must be on PATH")
    if not (ROOT / "src" / "faststudio" / "static" / "index.html").exists():
        raise SystemExit("Build the SPA first: pnpm -C frontend build")
    shutil.rmtree(RESULTS, ignore_errors=True)
    subprocess.run(  # noqa: S603  # fixed arguments, tools resolved by shutil.which
        [pnpm, "exec", "playwright", "test", "-c", "playwright.demo.config.ts"],
        cwd=FRONTEND,
        check=True,
    )
    video = find_video(RESULTS)
    palette = RESULTS / "palette.png"
    for command in ffmpeg_commands(ffmpeg, video, palette, args.out):
        subprocess.run(command, check=True)  # noqa: S603  # fixed arguments, as above
    size = args.out.stat().st_size
    print(f"{args.out}: {size // 1024} KiB")
    if size > MAX_BYTES:
        print(f"Larger than {MAX_BYTES // 1024} KiB: shorten the demo or lower FPS/WIDTH/COLORS.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
