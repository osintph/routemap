"""
Leaving a job early: asyncio work and waits that end within POLL seconds of a
stop event. Qt-free, so the CLI and routemap/reverse.py can use it too; the
window's jobs get it through routemap/gui/workers.py.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import threading

POLL = 0.05                               # seconds between looks at a stop event


class Cancelled(RuntimeError):
    """A job left early because it was stopped."""

    def __init__(self, message: str = "Stopped."):
        super().__init__(message)
        self.message = message


def run_async(coro, stop: threading.Event | None):
    """asyncio.run(coro), but the coroutine is cancelled within POLL seconds of
    *stop* being set, network waits included; then Cancelled is raised."""
    if stop is None:
        return asyncio.run(coro)

    async def guarded():
        task = asyncio.ensure_future(coro)
        while True:
            done, _ = await asyncio.wait({task}, timeout=POLL)
            if done:
                return task.result()
            if stop.is_set():
                task.cancel()
                try:
                    await task
                except BaseException:  # noqa: BLE001 - the job is being left
                    pass
                raise Cancelled()

    return asyncio.run(guarded())


def wait_future(future: concurrent.futures.Future, stop: threading.Event | None):
    """future.result(), but give up within POLL seconds of *stop* being set."""
    while True:
        try:
            return future.result(timeout=POLL)
        except concurrent.futures.TimeoutError:
            if stop is not None and stop.is_set():
                future.cancel()
                raise Cancelled() from None
