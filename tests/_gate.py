"""A gate that holds a worker thread until the test opens it (no wall-clock waits)."""

from __future__ import annotations

import asyncio
import threading


class Gate:
    """Blocks its callers (a SQL function, a pool event) until `open`; counts arrivals."""

    def __init__(self) -> None:
        self._entered = threading.Semaphore(0)
        self._open = threading.Event()

    def __call__(self, *_: object) -> int:
        self._entered.release()
        assert self._open.wait(10), "the test never opened the gate"
        return 1

    async def entered(self, count: int = 1) -> None:
        """Wait until `count` more callers are inside."""
        for _ in range(count):
            assert await asyncio.to_thread(self._entered.acquire, True, 10), "nobody arrived"

    def open(self) -> None:
        self._open.set()


class Gates:
    """A re-armable gate: callers block on the current one; `rearm` closes a new one."""

    def __init__(self) -> None:
        self.current = Gate()

    def __call__(self, *args: object) -> int:
        return self.current(*args)

    def rearm(self) -> Gate:
        self.current.open()
        self.current = Gate()
        return self.current
