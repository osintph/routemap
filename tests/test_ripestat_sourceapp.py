"""Every RIPEstat request this app can make carries sourceapp=routemap.

RIPE NCC asked for one sourceapp value per project (ticket answered 11 Dec
2026) and this project gave them "routemap". Two checks, so a new call site
cannot slip past: every call into an engine function that reaches RIPEstat
passes the app's SOURCEAPP (read from the source), and the real code paths,
run against a mock network, send it on every request to stat.ripe.net.
"""
from __future__ import annotations

import ast
import asyncio
import pathlib
import re

import httpx

from routemap import config, insight, service
from importlib import resources

from routemap_engine import analyse_sync, geo, httpclient

SAMPLE = resources.files("routemap.gui").joinpath("data/sample_trace.txt").read_text("utf-8")

ROOT = pathlib.Path(__file__).resolve().parent.parent / "routemap"

# Engine entry points that send RIPEstat requests, and the app's own wrappers
# that hand sourceapp on to them.
REACHES_RIPESTAT = {"ip_geolocate", "locate_me", "public_ip", "asn_of", "RipeStat",
                    "online", "hop_details", "client"}
WRAPPERS = {"insight": {"online", "hop_details", "client"}}
APP_VALUE = {"SOURCEAPP", "service.SOURCEAPP"}


def test_the_value_is_the_one_given_to_ripe_and_ripestat_accepts_it():
    assert service.SOURCEAPP == "routemap"
    # stat.ripe.net/docs/data_api: letters, digits, hyphens and underscores.
    assert re.fullmatch(r"[A-Za-z0-9_-]+", service.SOURCEAPP)


def test_a_remote_agent_identifies_itself_as_this_app_does():
    """"From the agent's public IP" makes the server look itself up at RIPEstat
    with the engine's agent value; it must be the value given to RIPE NCC."""
    from routemap_engine import agent, ripe
    assert agent.SOURCEAPP == service.SOURCEAPP
    assert ripe.check_sourceapp(service.SOURCEAPP) == service.SOURCEAPP


def _calls():
    """(file, line, function name, sourceapp expression or None, enclosing
    function's parameters) for every call that can reach RIPEstat."""
    found = []
    for path in sorted(ROOT.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        scopes = []

        def visit(node, params):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                a = node.args
                params = {x.arg for x in a.args + a.kwonlyargs + a.posonlyargs}
            if isinstance(node, ast.Call):
                f = node.func
                name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
                owner = ast.unparse(f.value) if isinstance(f, ast.Attribute) else None
                is_engine = owner in {"whereami", "geo", "ripe", "_engine"} and name in REACHES_RIPESTAT
                is_wrapper = owner in WRAPPERS and name in WRAPPERS[owner]
                if is_engine or is_wrapper:
                    kw = next((k for k in node.keywords if k.arg == "sourceapp"), None)
                    found.append((path.relative_to(ROOT.parent), node.lineno, f"{owner}.{name}",
                                  ast.unparse(kw.value) if kw else None, params))
            for child in ast.iter_child_nodes(node):
                visit(child, params)
        visit(tree, set())
        del scopes
    return found


def test_every_call_that_reaches_ripestat_passes_the_apps_sourceapp():
    calls = _calls()
    assert len(calls) >= 12, calls             # the sweep still finds the call sites
    wrong = [(str(p), line, name, value) for p, line, name, value, params in calls
             if value not in APP_VALUE and not (value == "sourceapp" and "sourceapp" in params)]
    assert wrong == [], f"a RIPEstat call without sourceapp=SOURCEAPP: {wrong}"


def test_the_app_builds_no_ripestat_request_of_its_own():
    """Requests go through the engine, which is what the sweep above checks."""
    for path in ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "stat.ripe.net/data" not in text, path
        if "httpx." in text:                       # the DB-IP download and the updater only
            assert "ripe.net" not in text, path


def _answer(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if "whats-my-ip" in path:
        return httpx.Response(200, json={"data": {"ip": "203.0.113.77"}})
    if "maxmind-geo-lite" in path:
        return httpx.Response(200, json={"data": {"located_resources": [{"locations": [
            {"latitude": 50.11, "longitude": 8.68, "city": "Frankfurt am Main", "country": "DE"}]}]}})
    return httpx.Response(200, json={"data": {}})


def test_the_real_paths_send_sourceapp_routemap_on_every_request(monkeypatch):
    sent = []
    real = httpclient.client

    def handler(request):
        sent.append(request)
        return _answer(request)

    def client(**kw):
        kw["transport"] = httpx.MockTransport(handler)
        return real(**kw)
    monkeypatch.setattr(httpclient, "client", client)

    s = config.Settings()
    asyncio.run(service.resolve_origin(s))
    asyncio.run(service.sources_for(s).ip_db(["62.115.1.2"]))
    route = analyse_sync(SAMPLE, (14.5995, 120.9842), sources=geo.Sources(ip_db=None)).to_dict()
    ins = insight.offline(route, s)
    asyncio.run(insight.online(route, ins, s, user_agent=service.user_agent(), sourceapp=service.SOURCEAPP))
    hop = next(h for h in route["hops"] if h.get("address") and not h["address"].startswith(("10.", "192.168.")))
    asyncio.run(insight.hop_details(hop, s, user_agent=service.user_agent(),
                                    sourceapp=service.SOURCEAPP))
    ripestat = [r for r in sent if r.url.host == "stat.ripe.net"]
    assert len(ripestat) >= 4, [str(r.url) for r in sent]
    assert {r.url.params.get("sourceapp") for r in ripestat} == {"routemap"}, [str(r.url) for r in ripestat]
