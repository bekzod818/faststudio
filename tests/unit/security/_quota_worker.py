"""One process of the upload-quota process tests (not a test module).

    python -m tests.unit.security._quota_worker race ROOT QUOTA BARRIER UPLOADS SIZE
    python -m tests.unit.security._quota_worker hold ROOT QUOTA BARRIER UPLOADS PIECES

Both modes build a `LocalStorage(ROOT, quota_bytes=QUOTA)`, write
``ready-<pid>`` into BARRIER and wait for ``start`` there.

- ``race``: a rescan fails the worker (the ledger must be exact). Runs
  UPLOADS saves of SIZE bytes at once, in odd-sized chunks, and prints how
  many were saved and how many were refused with `StorageFull`, as JSON.
- ``hold``: runs UPLOADS saves of PIECES 64 KiB pieces each. Before writing
  the third piece of each (reserved, not yet written) it writes
  ``held-<pid>-<n>`` into BARRIER and waits for ``go`` there, then finishes.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from collections.abc import AsyncIterator
from pathlib import Path

import faststudio.storage as storage_module
from faststudio._files import new_key
from faststudio.storage import _CHUNK_SIZE, LocalStorage, StorageFull

#: The piece a held upload stops before (1-based).
HELD_PIECE = 3
_DEADLINE = 120.0


def _wait_for(path: Path) -> None:
    deadline = time.monotonic() + _DEADLINE
    while not path.exists():
        if time.monotonic() > deadline:
            msg = f"{path.name} never appeared"
            raise TimeoutError(msg)
        time.sleep(0.01)


def _no_rescan(*args: object) -> int:
    del args
    msg = "a rescan happened"
    raise AssertionError(msg)


async def _odd_chunks(size: int) -> AsyncIterator[bytes]:
    sent, step = 0, 7919  # not a divisor of 64 KiB: pieces of every size
    while sent < size:
        part = min(step, size - sent)
        yield b"r" * part
        sent += part
        step = step * 3 % 150_001 + 1


async def _race(storage: LocalStorage, uploads: int, size: int) -> dict[str, int]:
    async def one(n: int) -> bool:
        try:
            await storage.save(new_key(f"{os.getpid()}-{n}.bin"), _odd_chunks(size))
        except StorageFull:
            return False
        return True

    results = await asyncio.gather(*(one(n) for n in range(uploads)))
    return {"saved": sum(results), "full": results.count(False)}


async def _hold(storage: LocalStorage, barrier: Path, uploads: int, pieces: int) -> dict[str, int]:
    write_all = storage_module._write_all
    counts: dict[int, int] = {}
    lock = threading.Lock()

    def holding_write(fd: int, data: bytes) -> None:
        with lock:
            counts[fd] = counts.get(fd, 0) + 1
            count = counts[fd]
        if count == HELD_PIECE:
            (barrier / f"held-{os.getpid()}-{fd}").touch()
            _wait_for(barrier / "go")
        write_all(fd, data)

    storage_module._write_all = holding_write

    async def body() -> AsyncIterator[bytes]:
        for _ in range(pieces):
            yield b"h" * _CHUNK_SIZE

    await asyncio.gather(
        *(storage.save(new_key(f"{os.getpid()}-{n}.bin"), body()) for n in range(uploads))
    )
    return {"saved": uploads, "full": 0}


def main(argv: list[str]) -> int:
    mode, root, quota, barrier_dir, uploads, amount = argv
    barrier = Path(barrier_dir)
    storage = LocalStorage(root, quota_bytes=int(quota))
    if mode == "race":
        # Patched on the class in this process only: any rescan fails the worker.
        storage_module._Quota._rescan = _no_rescan  # type: ignore[method-assign,assignment]
    (barrier / f"ready-{os.getpid()}").touch()
    _wait_for(barrier / "start")
    if mode == "race":
        report = asyncio.run(_race(storage, int(uploads), int(amount)))
    else:
        report = asyncio.run(_hold(storage, barrier, int(uploads), int(amount)))
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
