"""
The status bar names the command of what is on screen (ODIN, 9 Dec 2026).

During Watch the status bar read "tcp-paris 17 flows 92 probes": the command
line of the Paths run before it. Watch and a Ports result set no label of their
own, so the last one stayed. Every mode now says what it runs.
"""
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402
from routemap_engine import probe, watch  # noqa: E402

from routemap import config, probes  # noqa: E402

PATHS_ARGV = ["tcp-paris", "17 flows", "92 probes", "heise.de"]
PORTS = {"address": "192.0.2.9", "cap": 32, "parallel": 4, "wait": 3.0, "wait_used": 1.0, "seconds": 1.1,
         "results": [{"port": 443, "state": "open", "reason": None, "connect_ms": 9.1, "tls_ms": None,
                      "tls_version": None, "tls_error": None, "waited": None},
                     {"port": 22, "state": "filtered", "reason": "no answer", "connect_ms": None,
                      "tls_ms": None, "tls_version": None, "tls_error": None, "waited": 1.0}]}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _wait(app, until, seconds=20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def _after_paths():
    from routemap.gui.app import Controller
    from routemap.gui.mainwindow import MainWindow
    s = config.Settings(online_lookups=False)
    s.live_interval = 0.02
    w = MainWindow()
    w.show()
    c = Controller(w, s)
    w.set_tool_status(PATHS_ARGV)                     # what a Paths result leaves
    assert "flows" in w.tool_label.text()
    return w, c


def _close(app, w, c):
    from routemap.gui.workers import Task
    c.stop()
    _wait(app, lambda: not c.watching(), 10)
    for task in c.findChildren(Task):
        task.wait(10000)
    w.close()


def test_watch_shows_its_own_command(app, monkeypatch):
    monkeypatch.setattr(probe, "_probe", lambda dst, ttl, seq, wait: probe.Reply(f"192.0.2.{ttl}", 5.0, ttl == 3))
    monkeypatch.setattr(probe, "available", lambda family=4: (True, ""))
    monkeypatch.setattr(probe, "resolve", lambda target, family="auto": "192.0.2.3")
    monkeypatch.setattr(watch, "INTERVAL_MIN", 0.01)
    w, c = _after_paths()
    try:
        w.target.setText("heise.de")
        c.watch()
        assert c.watching()
        label = w.tool_label.text()
        assert "flows" not in label and "probes" not in label
        assert "icmp watch every" in label
    finally:
        _close(app, w, c)


def test_a_ports_result_shows_its_own_command(app, monkeypatch):
    monkeypatch.setattr(probes, "check_ports", lambda address, target, settings, ports=None: PORTS)
    w, c = _after_paths()
    try:
        w.target.setText("heise.de")
        c.test_ports()
        assert _wait(app, lambda: not c.busy() and "Ports to" in w.summary.text())
        label = w.tool_label.text()
        assert "flows" not in label
        assert "ports 443,22" in label
    finally:
        _close(app, w, c)


def test_stop_right_after_watch_starts_ends_the_session(app, monkeypatch):
    """Stop before the Watch exists (its job has just started) must not fail."""
    monkeypatch.setattr(probe, "_probe", lambda dst, ttl, seq, wait: probe.Reply(f"192.0.2.{ttl}", 5.0, ttl == 3))
    monkeypatch.setattr(probe, "available", lambda family=4: (True, ""))
    monkeypatch.setattr(probe, "resolve", lambda target, family="auto": "192.0.2.3")
    monkeypatch.setattr(watch, "INTERVAL_MIN", 0.01)
    w, c = _after_paths()
    try:
        w.target.setText("heise.de")
        c.watch()
        c.stop()
        assert _wait(app, lambda: not c.watching(), 10)
    finally:
        _close(app, w, c)
