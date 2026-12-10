"""
Watch keeps the ASNs in its hop table and hop details (ODIN, 10 Dec 2026).

The ASN column of the Watch hop table was empty for every hop, and a hop's
details said "ASN unknown" while the route summary above listed the AS path.
The offline ASNs were added to a copy of the route that Watch rebuilds from
its placed route every cycle, so they were gone after the next cycle. The
session runs for real in the window with faked probes and a faked ASN
database; after several cycles every public hop in the table still has its
ASN, and so does the hop the details show.
"""
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402
from routemap_engine import Sources, probe, watch  # noqa: E402
from routemap_engine.offline import AsnRecord  # noqa: E402

from routemap import config, insight, service  # noqa: E402

PUBLIC = {7: "62.115.120.10", 8: "62.115.153.153", 9: "193.99.144.80"}
ASNS = {"62.115.120.10": AsnRecord(1299, "Arelion Sweden AB", "62.115.0.0/16"),
        "62.115.153.153": AsnRecord(1299, "Arelion Sweden AB", "62.115.0.0/16"),
        "193.99.144.80": AsnRecord(12306, "Plus.line AG", "193.99.144.0/24")}
DEPTH = 9


class FakeAsn:
    def lookup(self, addr):
        return ASNS.get(addr)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def network(monkeypatch):
    state = {"cycle": 0}

    def fake_probe(dst, ttl, seq, wait):
        if ttl == 1:
            state["cycle"] += 1
        if ttl > DEPTH:
            return probe.Reply(None, None)
        return probe.Reply(PUBLIC.get(ttl, f"10.0.0.{ttl}"), 5.0 * ttl, ttl == DEPTH)

    async def ip_db(addresses):
        return {a: {"lat": 50.11, "lon": 8.68, "city": "Frankfurt", "cc": "DE"} for a in addresses if a in ASNS}

    monkeypatch.setattr(probe, "_probe", fake_probe)
    monkeypatch.setattr(probe, "available", lambda family=4: (True, ""))
    monkeypatch.setattr(probe, "resolve", lambda target, family="auto": PUBLIC[DEPTH])
    monkeypatch.setattr(watch, "INTERVAL_MIN", 0.01)
    monkeypatch.setattr(service, "sources_for", lambda settings: Sources(hoiho=None, ip_db=ip_db, ptr=None))
    monkeypatch.setattr(insight, "_asn_reader", lambda: FakeAsn())
    return state


def _wait(app, until, seconds=30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def test_the_watch_table_and_details_keep_every_asn(app, network):
    from routemap.gui.app import Controller
    from routemap.gui.mainwindow import MainWindow
    from routemap.gui.workers import Task
    s = config.Settings(online_lookups=False)
    s.live_interval = 0.02
    w = MainWindow()
    w.show()
    c = Controller(w, s)
    c.origin = (14.6, 121.0, "Manila, PH")
    w.target.setText("heise.de")
    c.watch()
    try:
        placed = lambda: c.live_route is not None and not (c.live_placing and c.live_placing.isRunning())  # noqa: E731
        assert _wait(app, lambda: placed() and network["cycle"] >= 8)
        assert _wait(app, lambda: network["cycle"] >= 12)          # several cycles after placement
        app.processEvents()
        hops = {h["hop"]: h for h in w.table.model_.hops}
        for ttl, addr in PUBLIC.items():
            assert hops[ttl].get("asn") == ASNS[addr].asn, (ttl, hops[ttl].get("asn"))
        col = w.table.model_.columns.index("ASN")
        row = [h["hop"] for h in w.table.model_.hops].index(DEPTH)
        shown = w.table.model_.data(w.table.model_.index(row, col))
        assert "12306" in str(shown)
        # The route the summary and the details read has them too.
        current = {h["hop"]: h for h in c.current["route"]["hops"]}
        assert all(current[ttl].get("asn") == ASNS[a].asn for ttl, a in PUBLIC.items())
    finally:
        c.stop()
        _wait(app, lambda: not c.watching(), 10)
        for task in c.findChildren(Task):
            task.wait(10000)
        w.close()
