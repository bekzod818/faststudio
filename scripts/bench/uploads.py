"""Upload benchmark: concurrent large uploads with and without the upload quota.

Starts a real uvicorn server with several worker processes on loopback, each
worker its own FastStudio app over one ``LocalStorage`` root (with or without
``quota_bytes``), signs in one admin account per concurrent upload, and sends
``--size-mib`` uploads through the upload route from several client processes
(httpx over TCP). Per concurrency level and quota setting it reports the wall
time of each upload (p50, p95, max over the 201 answers), the throughput, and
how many answers were 201, 503, 507 or anything else. A warm-up round (one
upload per account, all at once) runs before the clock starts; its statuses
are reported but not timed. With the quota it then checks that the count file
equals the bytes of the files on disk (warm-up files included).

Why worker processes and loopback: the quota serializes every 64 KiB piece of
every upload on the host through one ``flock`` on the root's lock file plus a
rewrite of the count file with ``fsync`` (ADR-0031 §4, docs/threat-model.md
T15). Inside one process an ``asyncio.Lock`` queues the pieces first, so a
single app instance under ``ASGITransport`` would measure the in-process queue
and never contend on ``flock``. Several uvicorn workers over one root, as a
host deploys them, contend on the real lock; the clients run in their own
processes so the load generator does not share a CPU budget with one worker.
Each concurrent upload uses its own admin account because one account runs
one upload at a time per worker (``429``).

Usage:
    uv run python scripts/bench/uploads.py --root /path/to/empty/dir
    [--concurrency 1 4 16 32] [--size-mib 10] [--runs 5] [--quota both|on|off]
    [--workers 4] [--clients 4] [--json results.json] [--keep]

The files go to ``--root/faststudio-bench-store`` (which must not exist; it is
removed afterwards unless ``--keep``), so ``--root`` decides the filesystem
measured. It needs about ``concurrency * (runs + 1) * size`` free bytes per
cell; the store is emptied between cells. The quota is set far above that, so
``507`` should never happen. POSIX only (the quota needs ``fcntl``). Not part
of the package.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import math
import multiprocessing
import os
import platform
import secrets
import shutil
import socket
import subprocess  # nosec B404
import tempfile
import time
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, ClassVar

import httpx
import uvicorn
from fastapi import FastAPI, Request, Response
from sqlalchemy import String, insert
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

import faststudio
from faststudio import Admin, InMemoryRateLimiter, ModelAdmin, ModelUserBackend, hash_password
from faststudio.storage import LocalStorage, Upload

MIB = 2**20
API = "/admin/api/v1"
UPLOAD = f"{API}/models/files/fields/attachment/upload"
QUOTA = 2**50  # 1 PiB: never reached, so 507 must not happen
STORE = "faststudio-bench-store"
#: Control files of the quota in the root (docs/configuration.md, "Upload quota").
USAGE_FILE = ".faststudio-usage"
CONTROL_PREFIX = ".faststudio-"  # every root-level name the quota's rescan skips
TIMEOUT = 300.0


class Base(DeclarativeBase):
    pass


class BenchUser(Base):
    __tablename__ = "bench_users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(150), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(default=True)
    is_admin: Mapped[bool] = mapped_column(default=True)


class BenchFile(Base):
    __tablename__ = "bench_files"

    id: Mapped[int] = mapped_column(primary_key=True)
    attachment: Mapped[str | None] = mapped_column(String(200), nullable=True)


@dataclass(frozen=True)
class Settings:
    """What every server worker needs to build its app (sent to spawned processes)."""

    db_url: str
    store: str
    secret_key: str
    quota: bool
    max_bytes: int


def create_app(settings: Settings) -> FastAPI:
    """The host app of one worker: FastStudio with one upload field."""

    class FileAdmin(ModelAdmin, model=BenchFile):
        identity = "files"
        uploads: ClassVar[dict[str, Upload]] = {"attachment": Upload(max_bytes=settings.max_bytes)}

    app = FastAPI()

    @app.middleware("http")
    async def worker_pid(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        response = await call_next(request)
        response.headers["x-bench-pid"] = str(os.getpid())
        return response

    engine = create_async_engine(settings.db_url)
    admin = Admin(
        app,
        engine=engine,
        auth_backend=ModelUserBackend(BenchUser),
        secret_key=settings.secret_key,
        secure_cookies=False,  # plain HTTP on loopback
        # Every bench account signs in from 127.0.0.1: lift the per-client login budget.
        client_rate_limiter=InMemoryRateLimiter(max_attempts=10_000, window_seconds=60),
        storage=LocalStorage(settings.store, quota_bytes=QUOTA if settings.quota else None),
    )
    admin.register(FileAdmin)
    return app


def _serve(sock: socket.socket, settings: Settings) -> None:
    """One server worker process: uvicorn on the shared listening socket."""
    # Plain HTTP on loopback is intended here: drop that one start-up warning per worker.
    logging.getLogger("faststudio").addFilter(
        lambda record: "secure_cookies=False" not in record.getMessage()
    )
    config = uvicorn.Config(create_app(settings), log_level="warning", access_log=False)
    uvicorn.Server(config).run(sockets=[sock])


class Cluster:
    """`workers` uvicorn processes accepting on one loopback socket."""

    def __init__(self, settings: Settings, workers: int) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1024)
        self.sock.set_inheritable(True)
        self.port: int = self.sock.getsockname()[1]
        context = multiprocessing.get_context("spawn")
        self.processes = [
            context.Process(target=_serve, args=(self.sock, settings), daemon=True)
            for _ in range(workers)
        ]

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        for process in self.processes:
            process.start()
        deadline = time.monotonic() + 60
        with httpx.Client(base_url=self.base_url, timeout=5) as http:
            while True:
                try:
                    if http.get(f"{API}/auth/me").status_code in {200, 401}:
                        return
                except httpx.TransportError:
                    pass
                if time.monotonic() > deadline or not all(p.is_alive() for p in self.processes):
                    raise SystemExit("the server workers did not start")
                time.sleep(0.2)

    def stop(self) -> None:
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            process.join(10)
            if process.is_alive():
                process.kill()
                process.join()
        self.sock.close()


@dataclass(frozen=True)
class Account:
    cookies: dict[str, str]
    csrf: str


def sign_in(base_url: str, usernames: Sequence[str], password: str) -> list[Account]:
    accounts = []
    for username in usernames:
        with httpx.Client(base_url=base_url, timeout=30) as http:
            http.get(f"{API}/auth/me")
            csrf = http.cookies["faststudio_csrftoken"]
            response = http.post(
                f"{API}/auth/login",
                json={"username": username, "password": password},
                headers={"x-faststudio-csrf": csrf, "origin": base_url},
            )
            response.raise_for_status()
            cookies = {name: value for name, value in http.cookies.items() if value}
            accounts.append(Account(cookies, http.cookies["faststudio_csrftoken"]))
    return accounts


#: One finished upload: (HTTP status or 0 for a transport error, seconds, worker pid).
Sample = tuple[int, float, int]


async def _upload_loop(base_url: str, account: Account, body: bytes, uploads: int) -> list[Sample]:
    headers = {
        "x-faststudio-csrf": account.csrf,
        "x-faststudio-filename": "bench.bin",
        "content-type": "application/octet-stream",
        "origin": base_url,
    }
    samples: list[Sample] = []
    async with httpx.AsyncClient(
        base_url=base_url, cookies=account.cookies, timeout=TIMEOUT
    ) as http:
        for _ in range(uploads):
            started = time.perf_counter()
            try:
                response = await http.post(UPLOAD, content=body, headers=headers)
                status, pid = response.status_code, int(response.headers.get("x-bench-pid", 0))
            except httpx.TransportError:
                status, pid = 0, 0
            elapsed = time.perf_counter() - started
            samples.append((status, elapsed, pid))
    return samples


def _client(
    base_url: str, accounts: list[Account], size: int, uploads: int, start_at: float
) -> tuple[list[Sample], float]:
    """One client process: from `start_at`, each account uploads `uploads` files in turn."""
    body = secrets.token_bytes(size)

    async def main() -> tuple[list[Sample], float]:
        await asyncio.sleep(max(0.0, start_at - time.time()))
        results = await asyncio.gather(
            *(_upload_loop(base_url, a, body, uploads) for a in accounts)
        )
        return [s for r in results for s in r], time.time()

    return asyncio.run(main())


def _client_entry(args: tuple[str, list[Account], int, int, float]) -> tuple[list[Sample], float]:
    return _client(*args)


def percentile(values: Sequence[float], p: float) -> float:
    """Nearest-rank percentile: the smallest value with at least `p` % at or below it."""
    ordered = sorted(values)
    rank = max(1, math.ceil(p / 100 * len(ordered)))
    return ordered[rank - 1]


def bytes_on_disk(store: Path) -> tuple[int, int]:
    """Total size and number of the regular files under `store`, control files excluded."""
    total = files = 0
    for directory, _, names in os.walk(store):
        for name in names:
            if Path(directory) == store and name.startswith(CONTROL_PREFIX):
                continue
            stat = os.lstat(Path(directory, name))
            total += stat.st_size
            files += 1
    return total, files


def empty(store: Path) -> None:
    for entry in store.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()


@dataclass(frozen=True)
class Cell:
    concurrency: int
    quota: bool
    uploads: int
    ok: int
    status_503: int
    status_507: int
    other: dict[str, int]
    #: Statuses of the warm-up round (one upload per account, all at once, not timed).
    warmup: dict[str, int]
    p50_s: float | None
    p95_s: float | None
    max_s: float | None
    wall_s: float
    mib_per_s: float
    workers_used: int
    ledger_bytes: int | None
    disk_bytes: int
    disk_files: int
    ledger_matches_disk: bool | None


@dataclass(frozen=True)
class Plan:
    """The load of every cell."""

    size: int
    runs: int
    workers: int
    clients: int


def run_cell(
    settings: Settings, plan: Plan, concurrency: int, usernames: Sequence[str], password: str
) -> Cell:
    store = Path(settings.store)
    size, runs, clients = plan.size, plan.runs, plan.clients
    cluster = Cluster(settings, plan.workers)
    cluster.start()
    try:
        signed_in = sign_in(cluster.base_url, usernames[:concurrency], password)
        groups = [signed_in[i::clients] for i in range(min(clients, concurrency))]
        context = multiprocessing.get_context("spawn")
        with context.Pool(len(groups)) as pool:
            # Warm-up: one upload per account, all at once; then the timed round.
            warm = pool.map(_client_entry, [(cluster.base_url, g, size, 1, 0.0) for g in groups])
            start_at = time.time() + 1.0
            jobs = [(cluster.base_url, group, size, runs, start_at) for group in groups]
            results = pool.map(_client_entry, jobs)
    finally:
        cluster.stop()
    samples = [s for r, _ in results for s in r]
    wall = max(end for _, end in results) - start_at
    statuses = Counter(status for status, _, _ in samples)
    times = [elapsed for status, elapsed, _ in samples if status == 201]  # noqa: PLR2004
    ok = statuses.pop(201, 0)
    disk, files = bytes_on_disk(store)
    ledger: int | None = None
    if settings.quota:
        ledger = int((store / USAGE_FILE).read_text(encoding="ascii"))
    return Cell(
        concurrency=concurrency,
        quota=settings.quota,
        uploads=len(samples),
        ok=ok,
        status_503=statuses.pop(503, 0),
        status_507=statuses.pop(507, 0),
        other={str(k): v for k, v in sorted(statuses.items())},
        warmup={str(k): v for k, v in sorted(Counter(s[0] for r, _ in warm for s in r).items())},
        p50_s=round(percentile(times, 50), 3) if times else None,
        p95_s=round(percentile(times, 95), 3) if times else None,
        max_s=round(max(times), 3) if times else None,
        wall_s=round(wall, 2),
        mib_per_s=round(ok * size / MIB / wall, 1),
        workers_used=len({pid for status, _, pid in samples if status == 201}),  # noqa: PLR2004
        ledger_bytes=ledger,
        disk_bytes=disk,
        disk_files=files,
        ledger_matches_disk=None if ledger is None else ledger == disk,
    )


def filesystem(path: Path) -> str:
    """The filesystem type and source of `path`, as the OS reports it."""
    path = path.resolve()
    mounts = Path("/proc/mounts")  # Linux; a runtime check, so mypy sees both paths
    if mounts.is_file():
        best = ("", "?", "?")
        for line in mounts.read_text(encoding="utf-8").splitlines():
            source, mountpoint, kind, *_ = line.split()
            inside = path == Path(mountpoint) or Path(mountpoint) in path.parents
            if inside and len(mountpoint) > len(best[0]):
                best = (mountpoint, kind, source)
        return f"{best[1]} ({best[2]} on {best[0]})"
    df = shutil.which("df")
    mount = shutil.which("mount")
    if df is None or mount is None:
        return "unknown"
    lines = subprocess.run(  # noqa: S603  # nosec B603
        [df, "-P", str(path)], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    device = lines[-1].split()[0]
    for line in subprocess.run(  # noqa: S603  # nosec B603
        [mount], capture_output=True, text=True, check=True
    ).stdout.splitlines():
        if line.startswith(f"{device} on "):
            return line
    return device


async def _prepare_db(db_url: str, usernames: Sequence[str], password: str) -> None:
    engine = create_async_engine(db_url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            hashed = hash_password(password)
            await conn.execute(
                insert(BenchUser), [{"username": u, "password_hash": hashed} for u in usernames]
            )
    finally:
        await engine.dispose()


def run(
    root: Path, plan: Plan, levels: Sequence[int], quotas: Sequence[bool], *, keep: bool = False
) -> dict[str, Any]:
    size = plan.size
    store = root / STORE
    store.mkdir(mode=0o700)  # refuses to reuse an existing store
    workdir = Path(tempfile.mkdtemp(prefix="faststudio-bench-db-"))
    password = secrets.token_urlsafe(24)
    usernames = [f"bench{i:03d}" for i in range(max(levels))]
    db_url = f"sqlite+aiosqlite:///{workdir / 'bench.db'}"
    secret_key = secrets.token_urlsafe(48)
    cells: list[Cell] = []
    try:
        asyncio.run(_prepare_db(db_url, usernames, password))
        for quota in quotas:
            settings = Settings(db_url, str(store), secret_key, quota, size)
            for concurrency in levels:
                empty(store)
                cell = run_cell(settings, plan, concurrency, usernames, password)
                print(row(cell), flush=True)
                cells.append(cell)
        return {
            "faststudio": faststudio.__version__,
            "python": platform.python_version(),
            "uvicorn": uvicorn.__version__,
            "machine": f"{platform.platform()}, {os.cpu_count()} CPUs",
            "root": str(root.resolve()),
            "filesystem": filesystem(store),
            "size_mib": size / MIB,
            "runs_per_account": plan.runs,
            "server_workers": plan.workers,
            "client_processes": plan.clients,
            "quota_bytes": QUOTA,
            "cells": [asdict(c) for c in cells],
        }
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
        if not keep:
            shutil.rmtree(store, ignore_errors=True)


HEADER = (
    "| Quota | Concurrency | Uploads | p50 s | p95 s | max s | MiB/s | 201 | 503 | 507 "
    "| other | Warm-up | Workers used | Ledger = disk |\n"
    "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|---|---:|---|"
)


def row(cell: Cell) -> str:
    other = ", ".join(f"{k}: {v}" for k, v in cell.other.items()) or "0"
    warmup = ", ".join(f"{k}: {v}" for k, v in cell.warmup.items())
    match = {None: "n/a", True: "yes", False: f"NO ({cell.ledger_bytes} vs {cell.disk_bytes})"}
    return (
        f"| {'on' if cell.quota else 'off'} | {cell.concurrency} | {cell.uploads} "
        f"| {cell.p50_s} | {cell.p95_s} | {cell.max_s} | {cell.mib_per_s} | {cell.ok} "
        f"| {cell.status_503} | {cell.status_507} | {other} | {warmup} | {cell.workers_used} "
        f"| {match[cell.ledger_matches_disk]} |"
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True, help="a directory on the disk to test")
    parser.add_argument("--concurrency", type=int, nargs="+", default=[1, 4, 16, 32])
    parser.add_argument("--size-mib", type=float, default=10.0)
    parser.add_argument("--runs", type=int, default=5, help="measured uploads per account")
    parser.add_argument("--quota", choices=("both", "on", "off"), default="both")
    parser.add_argument("--workers", type=int, default=4, help="uvicorn worker processes")
    parser.add_argument("--clients", type=int, default=4, help="client processes")
    parser.add_argument("--json", type=Path, help="also write the results here")
    parser.add_argument("--keep", action="store_true", help="keep the stored files afterwards")
    args = parser.parse_args(argv)
    if not args.root.is_dir():
        parser.error("--root must be an existing directory")
    if (args.root / STORE).exists():
        parser.error(f"{args.root / STORE} exists: remove it first")
    if min(args.concurrency) < 1 or args.runs < 1 or args.workers < 1 or args.clients < 1:
        parser.error("--concurrency, --runs, --workers and --clients must be at least 1")
    size = round(args.size_mib * MIB)
    if size < 1:
        parser.error("--size-mib is too small")
    quotas = {"both": (False, True), "on": (True,), "off": (False,)}[args.quota]
    print(HEADER, flush=True)
    plan = Plan(size, args.runs, args.workers, args.clients)
    results = run(args.root, plan, args.concurrency, quotas, keep=args.keep)
    print(
        f"FastStudio {results['faststudio']}, Python {results['python']}, uvicorn "
        f"{results['uvicorn']}; {results['machine']}; {results['filesystem']}; "
        f"{results['server_workers']} server workers, {results['client_processes']} client "
        f"processes, {results['size_mib']} MiB per upload"
    )
    if args.json:
        args.json.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
