"""GeoNames is credited wherever DB-IP is.

DB-IP's terms (db-ip.com/tos.php, "Acknowledgement") say part of the data in
its products comes from the GeoNames database (CC BY 3.0), so every place that
shows "IP Geolocation by DB-IP" names GeoNames next to it: the window, the
map footer, About, Settings, the notices, PNG, PDF, HTML, JSON, the CLI and the
site. The sweep checks every copy of the credit in the tree, so a new one
cannot leave GeoNames out.
"""
from __future__ import annotations

import json
import pathlib
import re

from routemap import dbip, insight, config, service

ROOT = pathlib.Path(__file__).resolve().parent.parent
CREDIT = re.compile(r"IP Geolocation by (?:<a [^>]*>)?DB-IP")
NEAR = 400                     # characters after the credit in which GeoNames must appear


def _files():
    yield from (ROOT / "routemap").rglob("*.py")
    yield from (ROOT / "routemap").rglob("*.md")
    yield from (ROOT / "docs").rglob("*.md")
    yield from (ROOT / "site" / "content").rglob("*.html")
    for name in ("README.md", "PRIVACY.md", "NOTICE", "THIRD_PARTY_NOTICES.md"):
        yield ROOT / name


def test_every_copy_of_the_db_ip_credit_names_geonames():
    seen, missing = 0, []
    for path in _files():
        text = path.read_text(encoding="utf-8")
        for m in CREDIT.finditer(text):
            seen += 1
            if path.name == "dbip.py" or "GeoNames" in text[m.end():m.end() + NEAR]:
                continue
            missing.append(f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, m.start()) + 1}")
    assert seen >= 6, seen
    assert missing == [], missing


def test_the_credit_text_lives_in_dbip_py_only():
    """Code uses the constants, so one wording reaches every output."""
    for path in (ROOT / "routemap").rglob("*.py"):
        if path.name != "dbip.py":
            assert not CREDIT.search(path.read_text(encoding="utf-8")), path


def test_every_form_carries_db_ips_own_text_and_geonames_cc_by_3():
    for form in (dbip.CREDIT, dbip.CREDIT_SHORT, dbip.CREDIT_REPORT):
        assert form.startswith("IP Geolocation by DB-IP"), form
        assert "GeoNames" in form and "CC BY 3.0" in form, form
    links = re.findall(r"<a href='([^']*)'>([^<]*)</a>", dbip.CREDIT_HTML)
    assert links == [(dbip.ATTRIBUTION_URL, "DB-IP"), (dbip.GEONAMES_URL, "GeoNames")], links
    assert dbip.CREDIT_HTML.startswith("IP Geolocation by <a ") and "CC BY 3.0" in dbip.CREDIT_HTML
    assert "http" not in dbip.CREDIT_REPORT, "the HTML report names no fetchable address"


def test_the_json_attributions_name_geonames():
    from importlib import resources

    from routemap_engine import analyse_sync, geo
    sample = resources.files("routemap.gui").joinpath("data/sample_trace.txt").read_text("utf-8")
    route = analyse_sync(sample, (14.5995, 120.9842), sources=geo.Sources(ip_db=None)).to_dict()
    ins = insight.offline(route, config.Settings(online_lookups=False))
    doc = json.loads(service.export_json(route, target="heise.de", trace_text=sample, argv=None,
                                         source="file", origin_how="coords", insight=ins))
    assert dbip.CREDIT in doc["attributions"]


def test_png_pdf_and_html_credit_geonames_with_db_ip(tmp_path, monkeypatch):
    """Every export's map credit line, and the reports' sources paragraph."""
    import pytest
    pytest.importorskip("PySide6")
    from routemap.gui import mapview
    from routemap.gui.app import make_app, write_export
    make_app()
    data = json.loads((ROOT / "tests" / "fixtures" / "gui" / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    route = data["route"]
    next(h for h in route["hops"] if h.get("lat") is not None)["ip_provider"] = "dbip"
    assert mapview.uses_dbip(route)
    credits = []
    real = mapview.render_png

    def spy(*a, **kw):
        credits.append(kw.get("provenance", ""))
        return real(*a, **kw)
    monkeypatch.setattr(mapview, "render_png", spy)
    current = {"route": route, "target": "heise.de", "trace_text": data["trace_text"],
               "argv": ["traceroute", "heise.de"], "source": "local", "origin_how": "ip",
               "insight": insight.offline(route, config.Settings(online_lookups=False))}
    for fmt in ("png", "pdf", "html"):
        credits.clear()
        write_export(fmt, str(tmp_path / f"r.{fmt}"), current)
        assert credits and all(dbip.CREDIT_SHORT in c for c in credits if c), (fmt, credits)
    page = (tmp_path / "r.html").read_text(encoding="utf-8")
    import html
    assert dbip.CREDIT_REPORT in html.unescape(page)
