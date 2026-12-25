"""scripts/bench/lists.py: the performance baseline (docs/performance.md).

The helpers are checked everywhere; one small run against PostgreSQL checks
that every scenario answers 200 and is reported.
"""

import importlib.util
import json
import math
import sys
from pathlib import Path
from types import ModuleType

import pytest

from tests._databases import POSTGRES_URL

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "bench" / "lists.py"


@pytest.fixture(scope="module")
def bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_lists", _SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["bench_lists"] = module  # dataclasses look their module up
    spec.loader.exec_module(module)
    return module


def test_percentiles_use_the_nearest_rank(bench: ModuleType) -> None:
    values = [float(v) for v in range(1, 101)]
    assert bench.percentile(values, 50) == 50.0
    assert bench.percentile(values, 95) == 95.0
    assert bench.percentile(values, 100) == 100.0
    assert bench.percentile([7.0], 95) == 7.0
    assert bench.percentile([3.0, 1.0, 2.0], 50) == 2.0


def test_only_a_throwaway_database_is_used(bench: ModuleType) -> None:
    for url in (
        "postgresql+asyncpg://u:p@localhost/shop",
        "postgresql+asyncpg://u:p@localhost/",
        "postgresql+asyncpg://u:p@localhost/bench_prod",
    ):
        with pytest.raises(SystemExit):
            bench.check_url(url)
    bench.check_url("postgresql+asyncpg://u:p@localhost/faststudio_bench")
    bench.check_url("postgresql+asyncpg://u:p@localhost/faststudio_test")
    with pytest.raises(SystemExit):
        bench.check_url("sqlite+aiosqlite:///bench_test.db")


def test_scenarios_cover_the_brief(bench: ModuleType) -> None:
    names = [s.name for s in bench.scenarios(page_size=25, max_offset=10_000)]
    assert names == [
        "list, page 1",
        "list, last reachable page",
        "list, sorted by an unindexed column",
        "search",
        "filter (12 % of rows)",
        "filter (10 % of rows, boolean)",
        "meta, 50 models",
        "CSV export (1 % of rows)",
    ]
    last = next(s for s in bench.scenarios(25, 10_000) if "last" in s.name)
    assert f"page={math.ceil(10_000 / 25)}" in last.path


@pytest.mark.parametrize("rows", ["0", "1000001"])
def test_row_counts_the_export_cannot_hold_are_refused(bench: ModuleType, rows: str) -> None:
    url = "postgresql+asyncpg://u:p@localhost/faststudio_bench"
    with pytest.raises(SystemExit):
        bench.main(["--url", url, "--rows", rows])


@pytest.mark.postgres
@pytest.mark.skipif(not POSTGRES_URL, reason="set FASTSTUDIO_TEST_POSTGRES_URL")
@pytest.mark.parametrize("trigram", [False, True])
def test_a_small_run_reports_every_scenario(
    bench: ModuleType, tmp_path: Path, trigram: bool
) -> None:
    out = tmp_path / "results.json"
    argv = ["--url", POSTGRES_URL, "--rows", "4000", "--runs", "2", "--json", str(out)]
    assert bench.main([*argv, "--trigram"] if trigram else argv) == 0
    results = json.loads(out.read_text(encoding="utf-8"))
    assert results["rows"] == 4000
    assert results["trigram_indexes"] is trigram
    assert [r["name"] for r in results["scenarios"]] == [
        s.name for s in bench.scenarios(25, 10_000)
    ]
    for result in results["scenarios"]:
        assert result["runs"] == 2
        assert 0 < result["p50_ms"] <= result["p95_ms"] <= result["max_ms"]
        assert result["bytes"] > 0
