"""
Watch places hops as a trace does (ODIN, 9 Dec 2026).

Trace heise.de put hop 12 (62.115.153.153, plusline-ic-323934.ip.twelve99-cust.net)
in Frankfurt, inferred from its neighbours, because DB-IP's Chicago is impossible
for the RTT: 6,964 km from hop 11 (Frankfurt) and back again by hop 13. Watch on
the same target placed it in Chicago and drew Frankfurt > Chicago > Frankfurt.
Watch placed only the hops a cycle had not placed yet, each batch on its own, so
a hop that first answered in a later cycle had no neighbours to be checked
against. The engine's neighbour check and inference need the whole path.

The session runs for real in the window with faked probes and a faked IP
database (nothing is looked up): hop 12 answers from the first cycle, or only
from the third. Either way Watch must place it as the one-shot analysis of the
same path does: Frankfurt, from its neighbours, and no US among the countries.
"""
import time

import pytest

pytest.importorskip("PySide6")

from PySide6.QtWidgets import QApplication  # noqa: E402
from routemap_engine import Sources, analyse_sync, geo, probe, watch  # noqa: E402

from routemap import config, live, service  # noqa: E402

FRANKFURT, CHICAGO, HANNOVER = (50.11, 8.68), (41.88, -87.63), (52.37, 9.73)
HOP11, HOP12, HOP13, DST = "62.115.120.10", "62.115.153.153", "62.115.120.20", "193.99.144.80"
ADDRESS = {11: HOP11, 12: HOP12, 13: HOP13, 14: DST}
PLACES = {HOP11: FRANKFURT, HOP12: CHICAGO, HOP13: FRANKFURT, DST: HANNOVER}
CC = {FRANKFURT: "DE", CHICAGO: "US", HANNOVER: "DE"}
DEPTH = 14


def _rtt(ttl: int) -> float:
    return 5.0 * ttl if ttl <= 10 else 200.0 + ttl


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def network(monkeypatch, request):
    state = {"cycle": 0, "hop12_from": request.param}

    def fake_probe(dst, ttl, seq, wait):
        if ttl == 1:
            state["cycle"] += 1
        if ttl > DEPTH or (ttl == 12 and state["cycle"] < state["hop12_from"]):
            return probe.Reply(None, None)
        return probe.Reply(ADDRESS.get(ttl, f"10.0.0.{ttl}"), _rtt(ttl), ttl == DEPTH)

    async def ip_db(addresses):
        return {a: {"lat": PLACES[a][0], "lon": PLACES[a][1], "city": f"City {a}", "cc": CC[PLACES[a]]}
                for a in addresses if a in PLACES}

    monkeypatch.setattr(probe, "_probe", fake_probe)
    monkeypatch.setattr(probe, "available", lambda family=4: (True, ""))
    monkeypatch.setattr(probe, "resolve", lambda target, family="auto": DST)
    monkeypatch.setattr(watch, "INTERVAL_MIN", 0.01)
    monkeypatch.setattr(service, "sources_for", lambda settings: Sources(hoiho=None, ip_db=ip_db, ptr=None))
    return state


def _wait(app, until, seconds=30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def _hop(route, n):
    return next(h for h in route["hops"] if h["hop"] == n)


@pytest.mark.parametrize("network", [1, 3], indirect=True, ids=["hop12-from-cycle-1", "hop12-from-cycle-3"])
def test_watch_places_hop_12_as_the_trace_does(app, network):
    from routemap.gui.app import Controller
    from routemap.gui.mainwindow import MainWindow
    s = config.Settings(online_lookups=False)
    s.live_interval = 0.02
    w = MainWindow()
    w.show()
    c = Controller(w, s)
    c.origin = (14.6, 121.0, "Manila, PH")
    w.target.setText("heise.de")
    c.watch()

    def placed_12():
        if c.live_placing is not None and c.live_placing.isRunning():
            return False
        route = c.live_route or {}
        return any(h["hop"] == 12 and h.get("lat") is not None for h in route.get("hops") or [])
    try:
        assert _wait(app, lambda: network["cycle"] >= network["hop12_from"] + 2 and placed_12())
        watched = _hop(c.live_route, 12)
        # The one-shot analysis of the same path, as Trace and an imported trace place it.
        path = live.as_hops(c.live_snap["hops"])
        traced = _hop(analyse_sync(path, (14.6, 121.0), sources=service.sources_for(s)).to_dict(), 12)
        assert traced["source"] == geo.SOURCE_NEIGHBOURS
        assert (traced["lat"], traced["lon"]) == FRANKFURT
        assert (watched["source"], watched["lat"], watched["lon"]) == (traced["source"], traced["lat"], traced["lon"])
        assert "US" not in [h.get("cc") for h in c.live_route["hops"]]
        # The window's route summary follows the same placement.
        assert _wait(app, lambda: _hop(c.current["route"], 12).get("lat") is not None, 5)
        assert (_hop(c.current["route"], 12)["lat"], _hop(c.current["route"], 12)["lon"]) == FRANKFURT
        assert "US" not in [h.get("cc") for h in c.current["route"]["hops"]]
    finally:
        c.stop()
        _wait(app, lambda: not c.watching(), 10)
        from routemap.gui.workers import Task
        for task in c.findChildren(Task):          # no job may outlive the test
            task.wait(10000)
        w.close()
