"""
The Ports result and the splitters (ODIN, 9 Dec 2026).

After Test ports with no trace on screen, the results sat in a box about five
rows high with a scroll bar, the reason was cut off ("filtered (no answer (the
system gave up ..."), and an empty hop table took half the pane. The results
now fill the pane and follow its size, every cell shows its full text (wrapped,
and as a tooltip), and no empty route summary or hop table is shown. The
splitter handles are wide enough to see and drag.
"""
import json
import pathlib

import pytest

pytest.importorskip("PySide6")

from PySide6.QtCore import QPoint, Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from routemap import probes  # noqa: E402

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "gui"
REASON = "no answer (the system gave up after 2.1 s)"
PORTS = {"address": "193.99.144.80", "cap": 32, "parallel": 4, "wait": 3.0, "wait_used": 1.0, "seconds": 3.2,
         "results": [{"port": 443, "state": "open", "reason": None, "connect_ms": 155.9, "tls_ms": 158.4,
                      "tls_version": "TLSv1.3", "tls_error": None, "waited": None}]
         + [{"port": p, "state": "filtered", "reason": REASON, "connect_ms": None, "tls_ms": None,
             "tls_version": None, "tls_error": None, "waited": 2.1} for p in (22, 25, 53, 80, 3389, 8080, 8443)]}


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app):
    from routemap.gui.mainwindow import MainWindow
    w = MainWindow()
    w.resize(1440, 900)
    w.show()
    app.processEvents()
    yield w
    w.close()


def _settle(app, n=5):
    for _ in range(n):
        app.processEvents()


def _ports_only(app, w):
    w.show_ports_result(PORTS, "<b>Ports to heise.de</b>")
    _settle(app)


def test_the_results_fill_the_pane_with_no_empty_table(app, window):
    _ports_only(app, window)
    assert not window.right_split.isVisible()                    # no empty summary or hop table
    pane = window.ports_panel.parentWidget().height()
    assert window.ports_panel.list.height() > pane * 0.6
    assert window.ports_panel.list.verticalScrollBar().maximum() == 0    # every row shows


def test_the_list_follows_the_window_and_the_splitter(app, window):
    _ports_only(app, window)
    before_h, before_w = window.ports_panel.list.height(), window.ports_panel.list.width()
    window.resize(1440, 1100)
    _settle(app)
    assert window.ports_panel.list.height() > before_h
    left, right = window.splitter.sizes()
    window.splitter.setSizes([left - 200, right + 200])
    _settle(app)
    assert window.ports_panel.list.width() > before_w


@pytest.mark.parametrize("pane", [None, 420], ids=["wide", "narrow"])
def test_every_result_is_shown_in_full(app, window, pane):
    _ports_only(app, window)
    if pane:                                   # the Result column narrower than its text: it wraps
        left, right = window.splitter.sizes()
        window.splitter.setSizes([left + right - pane, pane])
        _settle(app)
    tree = window.ports_panel.list
    assert tree.textElideMode() == Qt.ElideNone and tree.wordWrap()
    for i, row in enumerate(probes.port_rows(PORTS)):
        item = tree.topLevelItem(i)
        for col, text in enumerate(row):
            assert item.text(col) == text
            if text:
                assert item.toolTip(col) == text
    reason = tree.topLevelItem(1).text(1)
    assert REASON in reason
    needed = tree.fontMetrics().horizontalAdvance(reason)
    assert tree.columnWidth(1) >= needed or tree.visualItemRect(tree.topLevelItem(1)).height() > \
        tree.visualItemRect(tree.topLevelItem(0)).height()      # wide enough, or wrapped


def test_a_trace_brings_the_table_back(app, window):
    _ports_only(app, window)
    data = json.loads((FIXTURES / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    window.show_result(data["route"], "heise.de", ["traceroute", "heise.de"], trace_text=data["trace_text"])
    _settle(app)
    assert window.right_split.isVisible()
    assert window.ports_panel.list.maximumHeight() == window.ports_panel.COMPACT


@pytest.mark.parametrize("which", ["splitter", "right_split"])
def test_the_splitter_handles_can_be_seen_and_dragged(app, window, which):
    data = json.loads((FIXTURES / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    window.show_result(data["route"], "heise.de", ["traceroute", "heise.de"], trace_text=data["trace_text"])
    _settle(app)
    splitter = getattr(window, which)
    assert splitter.handleWidth() >= 8
    handle = splitter.handle(1)
    assert handle.isVisible() and handle.width() > 0 and handle.height() > 0
    before = splitter.sizes()
    centre = handle.rect().center()
    step = QPoint(80, 0) if splitter.orientation() == Qt.Horizontal else QPoint(0, 80)
    QTest.mousePress(handle, Qt.LeftButton, Qt.NoModifier, centre)
    QTest.mouseMove(handle, centre + step)
    QTest.mouseRelease(handle, Qt.LeftButton, Qt.NoModifier, centre + step)
    _settle(app)
    assert splitter.sizes() != before


def test_ports_with_no_trace_on_screen_go_through_the_window(app, monkeypatch):
    """The controller's Ports-only path uses the same layout."""
    from routemap import config
    from routemap.gui.app import Controller
    from routemap.gui.mainwindow import MainWindow
    w = MainWindow()
    w.resize(1440, 900)
    w.show()
    c = Controller(w, config.Settings(online_lookups=False))
    try:
        c._ports_done({"ports": PORTS, "resolved": None}, "heise.de", None)
        _settle(app)
        assert not w.right_split.isVisible() and w.ports_panel.list.topLevelItemCount() == len(PORTS["results"])
    finally:
        w.close()
