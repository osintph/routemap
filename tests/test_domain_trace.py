"""
The domain trace (0.6.0): a domain's web, mail and DNS addresses, each traced
and placed like a normal trace, at most two at a time, shown together.

The lookup and the traces are faked (routemap_engine.domain's resolver and the
per-address trace); the routes are real placements of a recorded trace. The
window runs offscreen. The export is format 6 with a top-level route, and
0.5.0-beta.6's own reader (vendored, checked against its git blob) refuses it
by name instead of misreading it.
"""
import hashlib
import importlib.util
import json
import pathlib
import sys
import threading
import time

import pytest

from routemap_engine import OFFLINE, analyse_sync
from routemap_engine.domain import DomainAddress, DomainPlan, NotTraced

from routemap import config, domaintrace, imported

ALL = lambda address: True  # noqa: E731 - every family reachable

FIX = pathlib.Path(__file__).parent / "fixtures"
RELEASED = FIX / "released"
B6_BLOB = "1e2f65d9c38d98eb54493a74c4554876f277c348"     # v0.5.0-beta.6:routemap/imported.py
ADDRESSES = [("93.184.215.14", 4, ["web"], ["example.org"], None),
             ("2606:2800:21f:cb07:6820:80da:af6b:8b2c", 6, ["web"], ["example.org"], None),
             ("93.184.215.25", 4, ["mail", "dns"], ["mx1.example.org", "ns.example.org"], 10),
             ("199.43.135.53", 4, ["dns"], ["a.iana-servers.net"], None)]


def _plan(name="example.org", family="auto", addresses=ADDRESSES):
    return DomainPlan(name=name, family=family,
                      addresses=[DomainAddress(a, f, list(r), list(h), m) for a, f, r, h, m in addresses],
                      not_traced=[NotTraced("limit", ["dns"], ["c.iana-servers.net"], "199.43.134.53"),
                                  NotTraced("private", ["mail"], ["mx9.example.org"], "10.0.0.25")],
                      resolvers={"A": "system resolver", "AAAA": "system resolver", "MX": "192.0.2.53",
                                 "NS": "192.0.2.53"})


def _route_to(address: str):
    """A real placement of the recorded heise trace, ending at *address*: the
    engine's Route, as a real trace returns it."""
    from routemap_engine import Route
    text = (FIX / "routemap" / "heise_traceroute.txt").read_text(encoding="utf-8")
    route = analyse_sync(text, (14.6, 121.0), sources=OFFLINE).to_dict()
    last = route["hops"][-1]
    last["address"], last["addresses"] = address, [address]
    return Route.from_dict(route)


class Traces:
    """trace_one for domaintrace.run: records how many run at once."""

    def __init__(self, delay=0.05, stop_after=None):
        self.running, self.most, self.started = 0, 0, []
        self.lock = threading.Lock()
        self.delay, self.stop_after = delay, stop_after

    def __call__(self, address, line, hop, cancel):
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
            self.started.append(address)
            if self.stop_after and len(self.started) >= self.stop_after:
                cancel.set()
        try:
            line(f"traceroute to {address}")
            route = _route_to(address)
            hop(route)
            time.sleep(self.delay)
            return {"route": route, "text": f"traceroute to {address}\n", "argv": ["traceroute", address],
                    "stopped": cancel.is_set()}
        finally:
            with self.lock:
                self.running -= 1


def test_at_most_two_traces_at_once_every_address_in_order():
    traces, lines, seen = Traces(), [], []
    block = domaintrace.run("example.org", config.Settings(), trace_one=traces, on_line=lines.append,
                            on_route=lambda i, e: seen.append((i, e["status"])), resolve=lambda n, f, **kw: _plan(),
                            reachable=ALL)
    assert traces.most == domaintrace.AT_ONCE
    assert [a["address"] for a in block["addresses"]] == [a[0] for a in ADDRESSES]
    assert all(a["reached"] for a in block["addresses"])
    shared = block["addresses"][2]
    assert shared["roles"] == ["mail", "dns"] and shared["mx_preference"] == 10
    assert [n["reason"] for n in block["not_traced"]] == ["limit", "private"]
    assert block["resolvers"]["MX"] == "192.0.2.53" and block["resolved_with"] == "system"
    assert any(line.startswith("[3] ") for line in lines), "each address's output is numbered"
    assert {i for i, st in seen if st == "done"} == {0, 1, 2, 3}


def test_stop_keeps_the_routes_traced_and_lists_the_rest_as_stopped():
    traces = Traces(stop_after=2)
    block = domaintrace.run("example.org", config.Settings(), trace_one=traces,
                            resolve=lambda n, f, **kw: _plan(), reachable=ALL)
    assert len(traces.started) == 2, "nothing starts after Stop"
    assert [a["address"] for a in block["addresses"]] == [a[0] for a in ADDRESSES[:2]]
    assert all(a["stopped"] for a in block["addresses"])
    stopped = [n for n in block["not_traced"] if n["reason"] == "stopped"]
    assert [n["address"] for n in stopped] == [a[0] for a in ADDRESSES[2:]]
    assert domaintrace.reason_text(stopped[0]) == "stopped before tracing"


def test_a_failed_trace_is_listed_and_never_fails_the_others():
    def trace_one(address, line, hop, cancel):
        if address == ADDRESSES[1][0]:
            raise RuntimeError("traceroute printed nothing (exit code 1).")
        return Traces(delay=0)(address, line, hop, cancel)
    block = domaintrace.run("example.org", config.Settings(), trace_one=trace_one,
                            resolve=lambda n, f, **kw: _plan(), reachable=ALL)
    assert len(block["addresses"]) == 3
    failed = [n for n in block["not_traced"] if n["reason"] == "failed"]
    assert failed and "exit code 1" in domaintrace.reason_text(failed[0])


def test_the_summary_table_has_every_column_and_one_row_per_address():
    block = domaintrace.run("example.org", config.Settings(), trace_one=Traces(delay=0),
                            resolve=lambda n, f, **kw: _plan(), reachable=ALL)
    rows = domaintrace.summary_rows(block, {"93.184.215.14": "valid", "93.184.215.25": "unknown"})
    assert len(rows) == len(ADDRESSES)
    cells = [domaintrace.summary_cells(r) for r in rows]
    assert all(len(c) == len(domaintrace.SUMMARY_HEADERS) for c in cells)
    assert cells[0][0] == "web" and cells[0][2] == "93.184.215.14" and cells[0][6] == "yes" and cells[0][7] == "valid"
    assert cells[2][0] == "mail, DNS" and cells[2][1] == "mx1.example.org, ns.example.org (MX 10)"
    assert cells[2][7] == "not found" and cells[3][7] == ""
    assert "192.0.2.53" in domaintrace.resolver_text(block)


# A domain behind a CDN, as debian.org was on 10 Dec 2026: four web addresses
# in each family, one mail server and two name servers with both.
CDN = ([(f"151.101.{i}.132", 4, ["web"], ["cdn.example"], None) for i in range(4)]
       + [(f"2a04:4e42:{i}::644", 6, ["web"], ["cdn.example"], None) for i in range(4)]
       + [("82.195.75.114", 4, ["mail"], ["mx.cdn.example"], 0), ("2001:41b8::72", 6, ["mail"], ["mx.cdn.example"], 0)]
       + [(f"194.177.211.{i}", 4, ["dns"], [f"ns{i}.cdn.example"], None) for i in (1, 2)]
       + [(f"2001:648::{i}", 6, ["dns"], [f"ns{i}.cdn.example"], None) for i in (1, 2)])


def _cdn_plan(name="cdn.example", family="auto", **kw):
    plan = _plan(name, family, addresses=CDN)
    plan.not_traced = []
    return plan


def test_every_role_gets_a_place_before_a_host_gets_a_second():
    """debian.org's eight web addresses took every place, and its mail and
    name servers were never traced: one address per family for each host
    first, then the places left in order."""
    block = domaintrace.run("cdn.example", config.Settings(), trace_one=Traces(delay=0), resolve=_cdn_plan,
                            reachable=ALL)
    chosen = [a["address"] for a in block["addresses"]]
    assert chosen == ["151.101.0.132", "2a04:4e42:0::644", "82.195.75.114", "2001:41b8::72",
                      "194.177.211.1", "194.177.211.2", "2001:648::1", "2001:648::2"]
    assert {r for a in block["addresses"] for r in a["roles"]} == {"web", "mail", "dns"}
    limited = [n["address"] for n in block["not_traced"] if n["reason"] == "limit"]
    assert len(limited) == len(CDN) - 8 and all(a.startswith(("151.101.", "2a04:")) for a in limited)


def test_a_family_this_computer_cannot_reach_takes_no_place():
    """No IPv6 here: every IPv6 address is listed as "no IPv6 on this
    computer", and the places go to the next IPv4 addresses in order."""
    asked = []

    def reachable(address):
        asked.append(address)
        return ":" not in address
    block = domaintrace.run("cdn.example", config.Settings(), trace_one=Traces(delay=0), resolve=_cdn_plan,
                            reachable=reachable)
    chosen = [a["address"] for a in block["addresses"]]
    assert all(":" not in a for a in chosen) and len(chosen) == 7          # every IPv4 address there is
    assert chosen[:4] == ["151.101.0.132", "151.101.1.132", "151.101.2.132", "151.101.3.132"]
    assert "82.195.75.114" in chosen and "194.177.211.2" in chosen
    no_v6 = [n for n in block["not_traced"] if n["reason"] == "no_route_family"]
    assert len(no_v6) == 7 and all(":" in n["address"] for n in no_v6)
    assert domaintrace.reason_text(no_v6[0]) == "no IPv6 on this computer"
    assert len([a for a in asked if ":" in a]) == 1, "one check per family"
    assert not [n for n in block["not_traced"] if n["reason"] == "limit"]


# ---------------------------------------------------------------- export ---

@pytest.fixture(scope="module")
def reader_b6():
    data = (RELEASED / "imported_0_5_0b6.py.txt").read_bytes()
    assert hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == B6_BLOB, "not the released file"
    spec = importlib.util.spec_from_loader("imported_b6", loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(data.decode("utf-8"), "imported_b6", "exec"), module.__dict__)
    sys.modules["imported_b6"] = module
    return module


def _document():
    block = domaintrace.run("example.org", config.Settings(), trace_one=Traces(delay=0),
                            resolve=lambda n, f, **kw: _plan(), reachable=ALL)
    return json.loads(domaintrace.export_json({"block": block, "rpki": {"93.184.215.14": "valid"}},
                                              target="example.org", origin_how="city"))


def test_the_export_is_format_6_with_the_first_route_on_top():
    doc = _document()
    assert doc["format"] == "routemap/route-export" and doc["format_version"] == 6 and doc["kind"] == "domain"
    assert doc["route"] == doc["domain"]["addresses"][0]["route"]
    assert doc["trace"]["text"].startswith("traceroute to 93.184.215.14")
    assert doc["domain"]["resolved_with"] == "system" and doc["domain"]["resolvers"]["NS"] == "192.0.2.53"
    assert doc["domain"]["addresses"][0]["rpki"] == "valid"
    assert [n["reason"] for n in doc["domain"]["not_traced"]] == ["limit", "private"]


def test_0_5_0_beta_6_refuses_it_by_name(reader_b6):
    with pytest.raises(reader_b6.NewerFormat) as caught:
        reader_b6.export(_document())
    assert caught.value.message == ("This export is format version 6, made by a newer Route Map. This Route Map "
                                    "opens format 5 and older. Update Route Map to open it.")


def test_this_version_reads_it_back_with_every_value_checked():
    doc = _document()
    back = imported.export(doc)
    block = back["domain"]
    assert [a["address"] for a in block["addresses"]] == [a[0] for a in ADDRESSES]
    assert imported.domain_rpki(block) == {"93.184.215.14": "valid"}
    hostile = json.loads(json.dumps(doc))
    hostile["domain"]["addresses"][1]["address"] = "<script>"
    hostile["domain"]["addresses"][2]["roles"] = ["mail", "<b>"]
    hostile["domain"]["not_traced"][0]["reason"] = "anything"
    hostile["domain"]["resolvers"]["MX"] = "x" * 5000
    block = imported.export(hostile)["domain"]
    assert len(block["addresses"]) == 3 and block["addresses"][1]["roles"] == ["mail"]
    assert [n["reason"] for n in block["not_traced"]] == ["private"]
    assert len(block["resolvers"]["MX"]) <= 64


def test_format_6_opens_only_as_a_domain_trace():
    doc = _document()
    doc.pop("kind")
    with pytest.raises(imported.ImportRejected):
        imported.export(doc)
    doc = _document()
    doc["format_version"] = 7
    with pytest.raises(imported.NewerFormat):
        imported.export(doc)


def test_plain_exports_stay_at_format_5():
    from routemap import service
    route = _route_to("93.184.215.14").to_dict()
    doc = json.loads(service.export_json(route, target="x", trace_text="", argv=None, source="local",
                                         origin_how=None))
    assert doc["format_version"] == 5 and "kind" not in doc


# ---------------------------------------------------------------- window ---

@pytest.fixture
def gui(monkeypatch, tmp_path):
    pytest.importorskip("PySide6")
    from PySide6.QtWidgets import QApplication
    from routemap.gui import app as app_mod
    application = QApplication.instance() or QApplication([])
    monkeypatch.setenv("ROUTEMAP_CONFIG_DIR", str(tmp_path / "config"))
    traces = Traces(delay=0.02)

    def progressive(target, settings, origin, *, on_line, on_progress, on_hop, cancel, abandon=None, address=None):
        return traces(address, on_line, on_hop, cancel)
    monkeypatch.setattr(app_mod, "progressive_trace", progressive)
    monkeypatch.setattr(app_mod, "pick_tool", lambda tool: ("traceroute", "/usr/sbin/traceroute"))
    import routemap_engine.domain as engine_domain
    monkeypatch.setattr(engine_domain, "resolve_domain", lambda name, family="auto", **kw: _plan(name, family))
    monkeypatch.setattr(domaintrace, "has_route", ALL)
    return application, traces


def _wait(app, until, seconds=30.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return False


def test_the_window_runs_a_domain_trace_and_shows_one_route_alone(gui, tmp_path):
    app, traces = gui
    from routemap.gui.app import Controller, write_export
    from routemap.gui.mainwindow import MainWindow
    from routemap.gui.workers import Task
    s = config.Settings(online_lookups=False)
    w = MainWindow()
    w.show()
    c = Controller(w, s)
    c.origin = (14.6, 121.0, "Manila, PH")
    try:
        w.target.setText("example.org")
        assert w.domain_button.text() == "Domain" and w.act_domain.shortcut().toString() == "Ctrl+Shift+D"
        w.domain_button.click()
        assert _wait(app, lambda: c.current is not None and c.current.get("domain") is not None)
        assert traces.most <= 2
        panel = w.domain_panel
        assert panel.isVisible() and panel.list.topLevelItemCount() == len(ADDRESSES)
        assert panel.skipped.list.topLevelItemCount() == 2
        assert "192.0.2.53" in panel.note.text()
        assert w.map.flat.domain is not None and w.map.flat.domain_selected is None
        assert len(w.map.flat.domain["routes"]) == len(ADDRESSES)
        assert c.current["source"] == "domain" and c.current["target"] == "example.org"
        assert w.reverse_button.isHidden() and not w.act_reverse.isEnabled(), "no reverse trace of a domain"
        # One history entry for the whole domain trace, carrying the first route.
        entries = config.load_history()
        assert len(entries) == 1 and entries[0]["domain"]["addresses"][2]["address"] == ADDRESSES[2][0]
        # Choosing a row shows that route alone; choosing it again shows them all.
        panel.list.topLevelItem(2).setSelected(True)
        assert _wait(app, lambda: c.current["domain"]["selected"] == 2)
        assert w.map.flat.domain_selected == 2
        assert c.current["route"]["hops"][-1]["address"] == ADDRESSES[2][0]
        panel.list.clearSelection()
        assert _wait(app, lambda: c.current["domain"]["selected"] is None)
        # Every export carries the domain.
        for fmt in ("png", "pdf", "html", "json"):
            path = tmp_path / f"d.{fmt}"
            write_export(fmt, str(path), c.current, settings=s)
            assert path.stat().st_size > 1000, fmt
        page = (tmp_path / "d.html").read_text(encoding="utf-8")
        assert "Domain trace of example.org" in page and "Addresses traced" in page and "Not traced" in page
        assert "192.0.2.53" in page and page.count("Route 4:") == 2, "its heading and its raw trace"
        assert json.loads((tmp_path / "d.json").read_text(encoding="utf-8"))["kind"] == "domain"
        # Opened again from history: the same domain view.
        c.refresh_history()
        c.open_history(0)
        assert c.current["domain"]["block"]["name"] == "example.org"
        assert w.domain_panel.list.topLevelItemCount() == len(ADDRESSES)
    finally:
        c.stop()
        for task in c.findChildren(Task):
            task.wait(10000)
        w.close()


def test_an_address_is_refused_and_an_agent_disables_the_button(gui):
    app, traces = gui
    from routemap.gui.app import Controller
    from routemap.gui.mainwindow import DOMAIN_REMOTE_TIP, MainWindow
    from routemap.gui.workers import Task
    w = MainWindow()
    c = Controller(w, config.Settings(online_lookups=False))
    try:
        w.target.setText("93.184.215.14")
        c.domain_trace()
        assert "domain name" in w.summary.text() and not traces.started
        w.set_agents(["probe-1"], "probe-1")
        c._origin_choice_changed()
        assert not w.domain_button.isEnabled() and w.domain_button.toolTip() == DOMAIN_REMOTE_TIP
    finally:
        for task in c.findChildren(Task):
            task.wait(10000)
        w.close()


# ------------------------------------------------------------------- CLI ---

@pytest.mark.parametrize("extra,option", [(["--watch"], "--watch"), (["--paths"], "--paths"),
                                          (["--from", "probe-1"], "--from"), (["--reverse"], "--reverse"),
                                          (["--compare", "x.json"], "--compare")])
def test_the_cli_refuses_domain_with_another_mode(extra, option, capsys):
    from routemap import cli
    assert cli.main(["example.org", "--domain"] + extra) == 2
    assert f"--domain does not go with {option}" in capsys.readouterr().err


def test_the_cli_refuses_an_address(monkeypatch, capsys, tmp_path):
    from routemap import cli, service
    monkeypatch.setenv("ROUTEMAP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(service, "startup", lambda: None)
    monkeypatch.setattr("routemap_engine.runner.pick_tool", lambda tool: ("traceroute", "/usr/sbin/traceroute"))
    assert cli.main(["93.184.215.14", "--domain", "--offline", "--origin", "14.6,121.0"]) == 2
    assert "needs a domain name" in capsys.readouterr().err


def test_the_cli_prints_the_table_and_the_json(monkeypatch, capsys, tmp_path):
    from types import SimpleNamespace

    import routemap_engine.domain as engine_domain
    from routemap import cli, service
    monkeypatch.setenv("ROUTEMAP_CONFIG_DIR", str(tmp_path))
    monkeypatch.setattr(service, "startup", lambda: None)
    monkeypatch.setattr("routemap_engine.runner.pick_tool", lambda tool: ("traceroute", "/usr/sbin/traceroute"))
    monkeypatch.setattr(engine_domain, "resolve_domain", lambda name, family="auto", **kw: _plan(name, family))
    monkeypatch.setattr(domaintrace, "has_route", ALL)
    text = (FIX / "routemap" / "heise_traceroute.txt").read_text(encoding="utf-8")

    def run(target, settings, **kw):
        return SimpleNamespace(text=text, tool="traceroute", returncode=0, argv=["traceroute", target],
                               cancelled=False)
    monkeypatch.setattr(service, "run", run)
    assert cli.main(["example.org", "--domain", "--offline", "--origin", "14.6,121.0"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("Domain example.org: 4 addresses traced")
    assert "ASN and organisation" in out and "Not traced:" in out and "192.0.2.53" in out
    assert cli.main(["example.org", "--domain", "--offline", "--origin", "14.6,121.0", "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["format_version"] == 6 and doc["kind"] == "domain" and len(doc["domain"]["addresses"]) == 4


def test_a_trace_that_fails_before_its_first_hop_leaves_no_task_pending(monkeypatch, caplog):
    """The IPv6 addresses of a domain on a network without IPv6 (a real run of
    debian.org, 10 Dec 2026): each trace failed at once, and its hop placer
    was destroyed pending, with "Event loop is closed" on stderr."""
    import gc
    import logging

    pytest.importorskip("PySide6")
    from routemap import probes, service
    from routemap.gui import app as app_mod

    def fail(*a, **kw):
        raise OSError("This machine has no IPv6 route to 2001:db8::1 (No route to host)")
    monkeypatch.setattr(service, "run", fail)
    monkeypatch.setattr(probes, "resolve", lambda target, settings: {"address": "2001:db8::1"})
    caplog.set_level(logging.ERROR, logger="asyncio")
    for _ in range(3):
        with pytest.raises(OSError):
            app_mod.progressive_trace("2001:db8::1", config.Settings(online_lookups=False), None,
                                      on_line=lambda *a: None, on_progress=lambda *a: None,
                                      on_hop=lambda *a: None, cancel=threading.Event(), address="2001:db8::1")
    gc.collect()
    assert not [r for r in caplog.records if "destroyed but it is pending" in r.getMessage()]


def test_a_domain_route_across_the_pacific_stays_continuous():
    """debian.org's mail server in Canada, from Manila: the step over the
    Pacific runs east past 180 degrees, and the next step continues from
    there instead of jumping back across the whole map."""
    pytest.importorskip("PySide6")
    from routemap.gui.mapview import domain_segments
    route = {"origin": {"lat": 14.6, "lon": 121.0},
             "hops": [{"hop": 1, "lat": 49.28, "lon": -123.12}, {"hop": 2, "lat": 43.65, "lon": -79.38}]}
    steps, ends = domain_segments({"name": "x", "routes": [route], "labels": ["mail"]})
    assert [round(s["b"][1], 2) for s in steps] == [236.88, 280.62]
    assert all(abs(s["b"][1] - s["a"][1]) < 180 for s in steps)
    assert round(ends[0]["at"][1], 2) == 280.62
