"""
Quitting while a job runs (Mac, 9 Dec 2026: SIGABRT on every quit).

A Task (a QThread) is a child of the window's Controller. If one is still
running when Python finalizes, PySide destroys the window, the window destroys
the Task, and Qt aborts: "QThread: Destroyed while thread is still running".
Before 0.5.0-beta.6 closing the window stopped only the trace, for at most 3
seconds; Watch, origin, enrichment, Atlas, update checks and the rest ran on.

The app is started for real in a child process (run_gui, offscreen where Qt has
one), a job is started, the window is closed, and the process must exit with
code 0, promptly, without the abort. Three kinds of job cover the class: one
that waits on its stop event, one in the network layer (an awaited coroutine
that never answers, through the app's own update check), and one that ignores
every stop (a blocking call with no cancel), which may not delay the exit
beyond the shutdown wait.
"""
from __future__ import annotations

import ast
import os
import pathlib
import subprocess
import sys
import textwrap
import time

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent

CHILD = textwrap.dedent("""
    import asyncio, sys, threading, time
    mode = sys.argv[1]
    from routemap import config
    from routemap.gui import app as gui
    s = config.Settings()
    s.online_lookups = False                 # nothing leaves the machine
    config.save_settings(s)
    gui.Controller.first_run = lambda self: None     # no first-run dialogs
    from PySide6.QtCore import QTimer
    started = threading.Event()
    original_start = gui.Controller.start

    def start(self):
        original_start(self)
        if mode == "watch":
            from routemap_engine import probe, watch
            probe._probe = lambda dst, ttl, seq, wait: (probe.Reply(f"192.0.2.{ttl}", 5.0 * ttl, ttl == 4)
                                                        if ttl <= 4 else probe.Reply(None, None))
            probe.available = lambda family=4: (True, "")
            probe.resolve = lambda target, family="auto": "192.0.2.4"
            watch.INTERVAL_MIN = 0.01
            self.settings.live_interval = 0.02
            self.w.target.setText("example.net")
            self.watch()

            def cycles():
                if self.live_snap and self.live_snap["cycles"] >= 3:
                    started.set()
                else:
                    QTimer.singleShot(20, cycles)
            QTimer.singleShot(20, cycles)
        elif mode == "network":
            async def never_answers():
                started.set()
                await asyncio.sleep(120)
            gui.service.latest_release = never_answers
            self.check_update()
        else:
            def job(**kw):
                started.set()
                if mode == "event":
                    kw["cancel"].wait(120)
                else:
                    time.sleep(120)          # a call that honours no stop at all
            gui.Task(job, self).start()

        def close():
            if mode == "watch" and not started.is_set():
                QTimer.singleShot(50, close)
                return
            assert started.wait(20), "the job did not start"
            print("closing", time.monotonic(), flush=True)
            self.w.close()
        QTimer.singleShot(200, close)

    gui.Controller.start = start
    code = gui.run_gui()
    print("returned", time.monotonic(), code, flush=True)
    sys.exit(code)
""")


def _run_child(mode: str, tmp_path) -> tuple[subprocess.CompletedProcess, float]:
    script = tmp_path / "child.py"
    script.write_text(CHILD, encoding="utf-8")
    env = dict(os.environ, ROUTEMAP_CONFIG_DIR=str(tmp_path / "cfg"),
               PYTHONPATH=str(ROOT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
    if sys.platform != "win32":
        env["QT_QPA_PLATFORM"] = "offscreen"
    t0 = time.monotonic()
    done = subprocess.run([sys.executable, str(script), mode], cwd=str(tmp_path), env=env,
                          capture_output=True, text=True, timeout=180)
    return done, time.monotonic() - t0


def _closed_at(out: str) -> float:
    return float(next(line.split()[1] for line in out.splitlines() if line.startswith("closing ")))


def _shutdown_wait() -> float:
    from routemap.gui import app
    return getattr(app, "SHUTDOWN_WAIT", 5.0)      # 5 s before it existed (0.5.0-beta.5)


@pytest.mark.parametrize("mode", ["event", "network", "ignores-stop"])
def test_quitting_while_a_job_runs_exits_cleanly(mode, tmp_path):
    SHUTDOWN_WAIT = _shutdown_wait()
    done, _elapsed = _run_child(mode, tmp_path)
    detail = f"exit {done.returncode}\nstdout:\n{done.stdout}\nstderr:\n{done.stderr[-3000:]}"
    assert done.returncode == 0, detail                      # the abort: -6 (SIGABRT) on POSIX, 0xC0000409 on Windows
    assert "QThread" not in done.stderr, detail
    assert "closing " in done.stdout, detail
    if mode == "ignores-stop":
        return                      # left through exit_now after the wait; bounded by the child timeout
    returned = next(line for line in done.stdout.splitlines() if line.startswith("returned "))
    quit_took = float(returned.split()[1]) - _closed_at(done.stdout)
    # A job that honours its stop, network waits included, ends well inside the wait.
    assert quit_took < SHUTDOWN_WAIT / 2, detail


def test_a_job_that_ignores_stop_delays_the_exit_by_the_wait_at_most(tmp_path):
    SHUTDOWN_WAIT = _shutdown_wait()
    done, elapsed = _run_child("ignores-stop", tmp_path)
    assert done.returncode == 0, done.stderr[-3000:]
    assert "returned " not in done.stdout      # it left before finalization
    assert elapsed < 120                       # never waits for the job itself
    assert SHUTDOWN_WAIT <= 10


def _task_calls():
    """Every Task(...) call in the app: (file, enclosing class or None, call)."""
    for path in sorted((ROOT / "routemap").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = {}
        for cls in ast.walk(tree):                 # outer classes come first
            if isinstance(cls, ast.ClassDef):
                for node in ast.walk(cls):
                    owner.setdefault(id(node), cls.name)
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Task":
                yield path, owner.get(id(node)), node


def test_every_task_belongs_to_the_controller():
    """Controller.shutdown finds jobs as its own children: a Task made with
    another parent, or none, would be missed on quit."""
    calls = list(_task_calls())
    assert len(calls) >= 10, "fewer Task(...) calls than the app has; the sweep is broken"
    for path, cls, node in calls:
        where = f"{path.relative_to(ROOT)}:{node.lineno}"
        assert cls == "Controller", f"{where}: Task(...) outside the Controller"
        parent = node.args[1] if len(node.args) > 1 else next(
            (k.value for k in node.keywords if k.arg == "parent"), None)
        assert isinstance(parent, ast.Name) and parent.id == "self", f"{where}: Task(...) not parented to self"


def test_a_watch_stopped_by_quitting_is_kept_in_history(tmp_path):
    """Stop keeps a Watch session in History; quitting during Watch keeps it too."""
    import json
    done, _elapsed = _run_child("watch", tmp_path)
    assert done.returncode == 0, f"exit {done.returncode}\n{done.stdout}\n{done.stderr[-3000:]}"
    history = json.loads((tmp_path / "cfg" / "history.json").read_text(encoding="utf-8"))
    entries = history if isinstance(history, list) else history.get("entries", [])
    watch = [e for e in entries if e.get("source") == "watch"]
    assert watch and watch[0]["target"] == "example.net"
    assert watch[0]["session"]["cycles"] >= 3
