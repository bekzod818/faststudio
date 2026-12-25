"""Performance baseline for lists, search, filters, /meta and CSV export.

Seeds an ``orders`` table in a throwaway PostgreSQL database (default
1,000,000 rows), mounts FastStudio in this process with 49 more registered
models, signs in, and times each scenario of docs/performance.md through the
ASGI app (no network, no browser). Every request must answer 200.

Usage:
    uv run python scripts/bench/lists.py --url postgresql+asyncpg://u:p@localhost/faststudio_bench
    [--rows 1000000] [--runs 50] [--json results.json] [--keep] [--trigram]

The database name must end in ``_bench`` or ``_test``: its bench tables are
dropped and created again. Not part of the package.
"""

from __future__ import annotations

import argparse
import asyncio
import enum
import json
import math
import os
import platform
import secrets
import time
import types
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
from fastapi import FastAPI
from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Numeric,
    String,
    Text,
    event,
    insert,
    text,
)
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import faststudio
from faststudio import Admin, ModelAdmin, ModelUserBackend, hash_password

ORIGIN = "https://testserver"
API = "/admin/api/v1"
EXTRA_MODELS = 49  # with Order: 50 registered models for /meta
WARMUP = 3
MAX_ROWS = 1_000_000  # the export's 1 % stays within max_export_rows


class Base(DeclarativeBase):
    pass


class Status(enum.Enum):
    paid = "paid"
    shipped = "shipped"
    pending = "pending"
    cancelled = "cancelled"
    refunded = "refunded"


class Order(Base):
    __tablename__ = "bench_orders"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    number: Mapped[str] = mapped_column(String(20))
    customer: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(254))
    status: Mapped[Status] = mapped_column(Enum(Status, native_enum=False, length=20))
    is_gift: Mapped[bool] = mapped_column(Boolean)
    total: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    note: Mapped[str] = mapped_column(Text)


class BenchAdmin(Base):
    __tablename__ = "bench_admins"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class OrderAdmin(ModelAdmin, model=Order):
    identity = "orders"
    list_display = ("number", "customer", "email", "status", "is_gift", "total", "created_at")
    search_fields = ("customer", "email")
    list_filter = ("status", "is_gift")
    ordering = ("-created_at",)
    can_export = True


def _extra_model(index: int) -> type[ModelAdmin]:
    """A small model and its admin, so /meta describes 50 models."""
    columns: dict[str, Any] = {
        "__tablename__": f"bench_extra_{index:02d}",
        "__annotations__": {
            "id": Mapped[int],
            "name": Mapped[str],
            "active": Mapped[bool],
            "amount": Mapped[Decimal],
            "created_at": Mapped[datetime],
            "note": Mapped[str],
        },
        "id": mapped_column(primary_key=True),
        "name": mapped_column(String(100)),
        "active": mapped_column(Boolean),
        "amount": mapped_column(Numeric(10, 2)),
        "created_at": mapped_column(DateTime(timezone=True)),
        "note": mapped_column(Text),
    }
    model = type(f"Extra{index:02d}", (Base,), columns)

    def body(namespace: dict[str, Any]) -> None:
        namespace["identity"] = f"extra-{index:02d}"
        namespace["list_display"] = ("name", "active", "amount", "created_at")
        namespace["search_fields"] = ("name",)
        namespace["list_filter"] = ("active",)

    return types.new_class(f"Extra{index:02d}Admin", (ModelAdmin,), {"model": model}, body)


EXTRA_ADMINS = [_extra_model(i) for i in range(1, EXTRA_MODELS + 1)]

SEED = text(
    """
    INSERT INTO bench_orders
        (id, number, customer, email, status, is_gift, total, created_at, note)
    SELECT
        i,
        'ORD-' || lpad(i::text, 7, '0'),
        (ARRAY['Aziz', 'Malika', 'Rustam', 'Dilnoza', 'Timur', 'Nodira', 'Sardor', 'Kamola'])
            [1 + i % 8]
        || ' ' || (ARRAY['Karimov', 'Yusupova', 'Toshmatov', 'Rahimova', 'Aliyev'])[1 + i % 5],
        'customer' || (i % 50000) || '@example.test',
        CASE
            WHEN i % 100 < 60 THEN 'paid'
            WHEN i % 100 < 85 THEN 'shipped'
            WHEN i % 100 < 97 THEN 'pending'
            WHEN i % 100 < 99 THEN 'cancelled'
            ELSE 'refunded'
        END,
        i % 10 = 0,
        ((i * 7919) % 100000) / 100.0,
        timestamptz '2024-01-01 00:00:00+00' + i * interval '30 seconds',
        'Order note ' || i
    FROM generate_series(1::bigint, :rows) AS i
    """
)


@dataclass(frozen=True)
class Scenario:
    name: str
    path: str
    runs_factor: float = 1.0  # exports are slower; run fewer of them


@dataclass(frozen=True)
class Result:
    name: str
    path: str
    runs: int
    p50_ms: float
    p95_ms: float
    max_ms: float
    count_p95_ms: float  # the list's COUNT(*) statement alone
    sql_p95_ms: float  # every statement of the request
    bytes: int


def scenarios(page_size: int, max_offset: int) -> list[Scenario]:
    """The measured requests of docs/performance.md."""
    items = f"{API}/models/orders/items"
    last = math.ceil(max_offset / page_size)
    return [
        Scenario("list, page 1", items),
        Scenario("list, last reachable page", f"{items}?page={last}"),
        Scenario("list, sorted by an unindexed column", f"{items}?ordering=-total"),
        Scenario("search", f"{items}?q={quote('customer4242@')}"),
        Scenario("filter (12 % of rows)", f"{items}?filter%5Bstatus%5D=pending"),
        Scenario("filter (10 % of rows, boolean)", f"{items}?filter%5Bis_gift%5D=true"),
        Scenario("meta, 50 models", f"{API}/meta"),
        Scenario(
            "CSV export (1 % of rows)",
            f"{API}/models/orders/export?format=csv&filter%5Bstatus%5D=refunded",
            runs_factor=0.2,
        ),
    ]


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value with at least `p` % at or below it."""
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def check_url(url: str) -> None:
    """Refuse anything but a throwaway PostgreSQL database (its tables are dropped)."""
    parsed = make_url(url)
    name = parsed.database or ""
    if not parsed.drivername.startswith("postgresql"):
        raise SystemExit("The benchmark needs PostgreSQL (postgresql+asyncpg://...).")
    if not name.endswith(("_bench", "_test")):
        raise SystemExit(f"Refusing to drop tables in {name!r}: use a database named *_bench.")


class SqlClock:
    """Time every statement on the engine; COUNT(*) statements separately."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.total = 0.0
        self.count = 0.0
        sync = engine.sync_engine
        event.listen(sync, "before_cursor_execute", self._before)
        event.listen(sync, "after_cursor_execute", self._after)

    def reset(self) -> None:
        self.total = 0.0
        self.count = 0.0

    def _before(self, conn: Connection, *_: object) -> None:
        conn.info.setdefault("bench_started", []).append(time.perf_counter())

    def _after(self, conn: Connection, _cursor: object, statement: str, *_: object) -> None:
        elapsed = time.perf_counter() - conn.info["bench_started"].pop()
        self.total += elapsed
        if statement.lstrip().lower().startswith("select count(*)"):
            self.count += elapsed


TRIGRAM = [
    text("CREATE EXTENSION IF NOT EXISTS pg_trgm"),
    text(
        "CREATE INDEX bench_orders_customer_trgm ON bench_orders USING gin (customer gin_trgm_ops)"
    ),
    text("CREATE INDEX bench_orders_email_trgm ON bench_orders USING gin (email gin_trgm_ops)"),
]


async def seed(engine: AsyncEngine, rows: int, *, trigram: bool = False) -> None:
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(SEED, {"rows": rows})
        if trigram:  # docs/performance.md, "Search on large tables"
            for statement in TRIGRAM:
                await conn.execute(statement)
    async with engine.connect() as conn:
        await conn.execution_options(isolation_level="AUTOCOMMIT")
        await conn.execute(text("ANALYZE bench_orders"))


async def sign_in(engine: AsyncEngine, http: httpx.AsyncClient) -> None:
    password = secrets.token_urlsafe(24)
    async with engine.begin() as conn:
        await conn.execute(
            insert(BenchAdmin),
            [{"username": "bench", "password_hash": hash_password(password)}],
        )
    await http.get(f"{API}/auth/me")
    response = await http.post(
        f"{API}/auth/login",
        json={"username": "bench", "password": password},
        headers={"x-faststudio-csrf": http.cookies["faststudio_csrftoken"], "origin": ORIGIN},
    )
    response.raise_for_status()


async def measure(
    http: httpx.AsyncClient, clock: SqlClock, scenario: Scenario, runs: int
) -> Result:
    times: list[float] = []
    counts: list[float] = []
    sql: list[float] = []
    size = 0
    for attempt in range(WARMUP + runs):
        clock.reset()
        started = time.perf_counter()
        response = await http.get(scenario.path)
        elapsed = time.perf_counter() - started
        if response.status_code != 200:  # noqa: PLR2004
            msg = f"{scenario.name}: {response.status_code} {response.text[:200]}"
            raise SystemExit(msg)
        if attempt >= WARMUP:
            times.append(elapsed * 1000)
            counts.append(clock.count * 1000)
            sql.append(clock.total * 1000)
            size = len(response.content)
    return Result(
        name=scenario.name,
        path=scenario.path,
        runs=runs,
        p50_ms=round(percentile(times, 50), 1),
        p95_ms=round(percentile(times, 95), 1),
        max_ms=round(max(times), 1),
        count_p95_ms=round(percentile(counts, 95), 1),
        sql_p95_ms=round(percentile(sql, 95), 1),
        bytes=size,
    )


async def run(
    url: str, rows: int, runs: int, *, keep: bool = False, trigram: bool = False
) -> dict[str, Any]:
    check_url(url)
    engine = create_async_engine(url)
    try:
        started = time.perf_counter()
        await seed(engine, rows, trigram=trigram)
        seeded = time.perf_counter() - started
        async with engine.connect() as conn:
            server = (await conn.execute(text("SHOW server_version"))).scalar_one()
        app = FastAPI()
        admin = Admin(
            app,
            engine=engine,
            auth_backend=ModelUserBackend(BenchAdmin),
            secret_key=secrets.token_urlsafe(48),
        )
        admin.register(OrderAdmin)
        for extra in EXTRA_ADMINS:
            admin.register(extra)
        clock = SqlClock(engine)
        transport = httpx.ASGITransport(app)
        async with httpx.AsyncClient(transport=transport, base_url=ORIGIN, timeout=120) as http:
            await sign_in(engine, http)
            results = [
                await measure(http, clock, s, max(2, round(runs * s.runs_factor)))
                for s in scenarios(OrderAdmin.page_size, 10_000)
            ]
        return {
            "rows": rows,
            "trigram_indexes": trigram,
            "seed_seconds": round(seeded, 1),
            "faststudio": faststudio.__version__,
            "postgresql": server,
            "python": platform.python_version(),
            "machine": f"{platform.platform()}, {os.cpu_count()} CPUs",
            "scenarios": [asdict(r) for r in results],
        }
    finally:
        if not keep:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


def table(results: dict[str, Any]) -> str:
    lines = [
        "| Scenario | p50 ms | p95 ms | max ms | COUNT p95 ms | SQL p95 ms | Runs |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    lines += [
        f"| {r['name']} | {r['p50_ms']} | {r['p95_ms']} | {r['max_ms']} "
        f"| {r['count_p95_ms']} | {r['sql_p95_ms']} | {r['runs']} |"
        for r in results["scenarios"]
    ]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--url", default=os.environ.get("FASTSTUDIO_BENCH_URL"), required=False)
    parser.add_argument("--rows", type=int, default=MAX_ROWS, help=f"1 to {MAX_ROWS:,}")
    parser.add_argument("--runs", type=int, default=50)
    parser.add_argument("--json", type=Path, help="also write the results here")
    parser.add_argument("--keep", action="store_true", help="keep the bench tables afterwards")
    parser.add_argument(
        "--trigram", action="store_true", help="add pg_trgm GIN indexes on the search fields"
    )
    args = parser.parse_args(argv)
    if not args.url:
        parser.error("--url (or FASTSTUDIO_BENCH_URL) is required")
    if not 1 <= args.rows <= MAX_ROWS:
        # The export takes 1 % of the rows; more than max_export_rows (10,000) is refused.
        parser.error(f"--rows must be 1 to {MAX_ROWS:,}")
    results = asyncio.run(run(args.url, args.rows, args.runs, keep=args.keep, trigram=args.trigram))
    print(
        f"{results['rows']:,} rows (seeded in {results['seed_seconds']} s"
        f"{', trigram indexes' if results['trigram_indexes'] else ''}); FastStudio "
        f"{results['faststudio']}, PostgreSQL {results['postgresql']}, Python "
        f"{results['python']}; {results['machine']}"
    )
    print(table(results))
    if args.json:
        args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
