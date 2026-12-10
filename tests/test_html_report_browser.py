"""
The HTML report in real browsers, with the network cut (0.6.0).

A report from a real recorded trace is served from 127.0.0.1 and opened in
each engine named in ROUTEMAP_REPORT_BROWSERS (Chromium, Firefox, WebKit).
Every request the page makes is recorded and refused; the only one allowed is
the report itself. The page must still show its fonts, both maps and its hop
table, and the browser must report no Content-Security-Policy violation, so
nothing was fetched and nothing was needed.

Runs in the CI job "HTML report in three browsers" (tests.yml), where a skip
fails the job; elsewhere it skips unless Playwright and the variable are there.
"""
import http.server
import json
import os
import pathlib
import threading

import pytest

BROWSERS = [b for b in os.environ.get("ROUTEMAP_REPORT_BROWSERS", "").split(",") if b]
if not BROWSERS:
    pytest.skip("ROUTEMAP_REPORT_BROWSERS is not set", allow_module_level=True)
pytest.importorskip("PySide6")
sync_api = pytest.importorskip("playwright.sync_api")

GUI = pathlib.Path(__file__).parent / "fixtures" / "gui"


@pytest.fixture(scope="module")
def report(tmp_path_factory):
    from routemap import config, insight
    from routemap.gui.app import make_app, write_export
    make_app()
    data = json.loads((GUI / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    route = data["route"]
    folder = tmp_path_factory.mktemp("report")
    write_export("html", str(folder / "report.html"),
                 {"route": route, "target": "heise.de", "trace_text": data["trace_text"],
                  "argv": ["traceroute", "heise.de"], "source": "local", "origin_how": "ip",
                  "insight": insight.offline(route, config.Settings(online_lookups=False))})
    handler = lambda *a, **kw: http.server.SimpleHTTPRequestHandler(*a, directory=str(folder), **kw)  # noqa: E731
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/report.html", len(route["hops"])
    server.shutdown()


@pytest.mark.parametrize("engine", BROWSERS)
def test_the_report_opens_and_fetches_nothing(report, engine):
    url, hops = report
    with sync_api.sync_playwright() as p:
        browser = getattr(p, engine).launch()
        try:
            ctx = browser.new_context()
            asked, refused, csp = [], [], []

            def route(r):
                asked.append(r.request.url)
                if r.request.url == url:
                    return r.continue_()
                refused.append(r.request.url)
                return r.abort()
            ctx.route("**/*", route)
            page = ctx.new_page()
            page.on("console", lambda m: csp.append(m.text) if "Content Security Policy" in m.text
                    or "Content-Security-Policy" in m.text else None)
            page.goto(url, wait_until="load")
            page.wait_for_timeout(500)
            assert refused == [], f"{engine} tried to fetch {refused}"
            assert asked == [url]
            assert csp == [], csp
            assert page.evaluate("document.fonts.check('600 16px Plex')")
            assert page.evaluate("Array.from(document.images).every(i => i.complete && i.naturalWidth > 0)")
            assert page.evaluate("document.querySelectorAll('figure.map img').length") == 2
            assert page.evaluate("document.querySelectorAll('tbody tr').length") >= hops
            assert page.title().startswith("Route to heise.de")
        finally:
            browser.close()
