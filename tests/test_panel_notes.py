"""
A section's note is never squeezed under its own list (Mac, 9 Dec 2026).

In a short window (656 px, the macOS runner's), a trace with DNS timing and
Ports open squeezed the Ports note: its last line ran under the list's header.
A wrapped label gets less height than its text needs when the layout is short,
because Qt does not carry height-for-width up through nested layouts. Every
open section's note now keeps the height its text needs at its width; the space
comes out of the hop table instead.
"""
import json
import pathlib

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402

FIX = pathlib.Path(__file__).parent / "fixtures" / "gui"


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _settle(app, n=8):
    for _ in range(n):
        app.processEvents()


@pytest.mark.parametrize("size", [(1024, 656), (1280, 720), (1440, 900)], ids=lambda s: f"{s[0]}x{s[1]}")
def test_every_open_note_has_the_height_its_text_needs(app, size):
    from routemap.gui.mainwindow import MainWindow
    data = json.loads((FIX / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    probes = json.loads((FIX / "heise_probes.json").read_text(encoding="utf-8"))
    route = dict(data["route"], resolved=probes["resolved"], dns=probes["dns"], ports=probes["ports"])
    w = MainWindow()
    w.resize(*size)
    w.show()
    try:
        w.show_result(route, "heise.de", ["traceroute", "heise.de"], trace_text=data["trace_text"])
        w.dns_panel.expand(True)
        w.ports_panel.expand(True)
        _settle(app)
        # Nothing in the right-hand pane is given less than its minimum (Qt
        # overlaps widgets when the minimums add up to more than the pane).
        lay = w.right_layout
        for i in range(lay.count()):
            item = lay.itemAt(i)
            if item.widget() is not None and not item.widget().isVisible():
                continue
            assert item.geometry().height() >= item.minimumSize().height(), (i, item.geometry(), item.minimumSize())
        for panel in (w.dns_panel, w.ports_panel):
            note = panel.note
            assert note.isVisible()
            needed = note.heightForWidth(note.width())
            assert note.height() >= needed, (panel.accessibleName(), note.height(), needed)
            assert note.geometry().bottom() < panel.list.geometry().top(), panel.accessibleName()
    finally:
        w.close()
