"""workers.run_async and Task.abandon: a stopped job leaves promptly and,
when the window is quitting, says nothing."""
import asyncio
import threading
import time

import pytest

from routemap.gui import workers


def test_run_async_stops_an_awaited_network_wait_promptly():
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    t0 = time.monotonic()
    with pytest.raises(workers.Cancelled):
        workers.run_async(asyncio.sleep(60), stop)
    assert time.monotonic() - t0 < 2


def test_run_async_returns_the_result_when_not_stopped():
    async def answer():
        await asyncio.sleep(0.01)
        return 42
    assert workers.run_async(answer(), threading.Event()) == 42
    assert workers.run_async(answer(), None) == 42


def test_wait_future_gives_up_when_stopped():
    import concurrent.futures
    stop = threading.Event()
    threading.Timer(0.2, stop.set).start()
    with pytest.raises(workers.Cancelled):
        workers.wait_future(concurrent.futures.Future(), stop)


def test_an_abandoned_task_emits_nothing():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    seen = []

    def job(on_line, cancel, **_):
        on_line("before")
        cancel.wait(10)
        on_line("after")
        return "result"

    task = workers.Task(job)
    task.line.connect(seen.append)
    task.succeeded.connect(seen.append)
    task.failed.connect(seen.append)
    task.start()
    end = time.monotonic() + 5
    while "before" not in seen and time.monotonic() < end:
        app.processEvents()
        time.sleep(0.01)
    task.abandon()
    assert task.wait(5000)
    app.processEvents()
    assert seen == ["before"]
