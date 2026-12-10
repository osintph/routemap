"""
The HTML report (0.6.0): one self-contained file, the PDF's content, nothing
fetched, every network value shown as text.

The report is parsed with html.parser: only an allowed set of elements and
attributes may appear, every image is a data URI, there is no script, link,
base, form, frame or event handler, and no address in any attribute or in the
CSS (the CAIDA citation prints its URL as text, which fetches nothing).
A hostile fixture puts script tags, attribute breakouts, javascript: URLs,
bidi overrides and 10,000-character values into every field that reaches the
page (target, hostnames, AS names, places, warnings, notes, the raw trace)
and they must come out as text.
"""
import copy
import json
import pathlib
import re
from html.parser import HTMLParser

import pytest

pytest.importorskip("PySide6")

from routemap_engine import OFFLINE, analyse_sync  # noqa: E402

from routemap import cli, config, insight  # noqa: E402

FIX = pathlib.Path(__file__).parent / "fixtures"
GUI = FIX / "gui"
ALLOWED_TAGS = {"html", "head", "meta", "link", "title", "style", "body", "header", "div", "h1", "h2", "main", "p",
                "hr", "table", "thead", "tbody", "tr", "th", "td", "figure", "img", "pre", "details",
                "summary", "footer"}
ALLOWED_ATTRS = {"lang", "charset", "http-equiv", "content", "name", "class", "scope", "alt", "src", "rel",
                 "href"}
HOSTILE = [
    "<script>alert(1)</script>",
    "\"><img src=x onerror=alert(2)>",
    "' onmouseover='alert(3)",
    "javascript:alert(4)",
    "</style><script>alert(5)</script>",
    "\u202eevil\u202c",
    "x" * 10000,
]


class Collect(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.attrs, self.text, self.imgs = [], [], [], []

    def handle_starttag(self, tag, attrs):
        self.tags.append(tag)
        for name, value in attrs:
            self.attrs.append((tag, name, value or ""))
        if tag == "img":
            self.imgs.append(dict(attrs))

    def handle_data(self, data):
        self.text.append(data)


def _parse(page: str) -> Collect:
    c = Collect()
    c.feed(page)
    return c


@pytest.fixture(scope="module")
def app():
    from routemap.gui.app import make_app
    return make_app()


def _current(route, target="heise.de", **kw):
    base = {"route": route, "target": target, "trace_text": kw.pop("trace_text", ""),
            "argv": ["traceroute", "-m", "30", target], "source": "local", "origin_how": "ip"}
    base.update(kw)
    return base


def _write(tmp_path, current, **kw) -> str:
    from routemap.gui.app import write_export
    path = tmp_path / "r.html"
    write_export("html", str(path), current, **kw)
    return path.read_text(encoding="utf-8")


def _safe(page: str):
    c = _parse(page)
    assert set(c.tags) <= ALLOWED_TAGS, set(c.tags) - ALLOWED_TAGS
    # The one link: an empty icon, so no browser asks the server for /favicon.ico.
    links = [(n, v) for t, n, v in c.attrs if t == "link"]
    assert sorted(links) == [("href", "data:,"), ("rel", "icon")], links
    for tag, name, value in c.attrs:
        assert name in ALLOWED_ATTRS, (tag, name)
        assert name not in ("rel", "href") or tag == "link", (tag, name)
        assert not name.startswith("on")
        assert "javascript:" not in value.lower(), (tag, name)
    for img in c.imgs:
        assert img["src"].startswith(("data:image/webp;base64,", "data:image/png;base64,")), img["src"][:40]
    # An address may be printed as text (the CAIDA citation asks for its URL),
    # never placed where a browser would fetch it: no attribute, link or CSS.
    assert not any(re.search(r"https?:", value, re.I) for _t, _n, value in c.attrs if _n != "content")
    style = page[page.index("<style>"):page.index("</style>")]
    assert not re.search(r"https?:", style)
    texts = [t for t in c.text if re.search(r"https?://", t)]
    assert all(re.findall(r"https?://[^\s,)]+", t) == ["https://catalog.caida.org/dataset/hoiho."]
               or set(re.findall(r"https?://[^\s,)]+", t)) <= {"https://catalog.caida.org/dataset/hoiho"}
               for t in texts), texts
    assert re.findall(r"url\(([^)]*)\)", page) and all(u.startswith("data:font/woff2;base64,")
                                                         for u in re.findall(r"url\(([^)]*)\)", page))
    csp = [v for t, n, v in c.attrs if t == "meta" and n == "content" and "default-src" in v]
    assert csp and csp[0].startswith("default-src 'none';") and "connect-src" not in csp[0]
    return c


def test_a_real_trace_gives_a_self_contained_report(app, tmp_path):
    data = json.loads((GUI / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    route = data["route"]
    ins = insight.offline(route, config.Settings(online_lookups=False))
    page = _write(tmp_path, _current(route, trace_text=data["trace_text"], insight=ins))
    c = _safe(page)
    text = " ".join(c.text)
    for needle in ("Route to heise.de", "Route summary", "Hops", "Unplaced hops", "How locations were decided",
                   "Appendix: raw trace", "RTT avg", "Natural Earth", "makes no network requests"):
        assert needle in text, needle
    assert re.search(r"UTC[+-]\d\d:\d\d", text), "the date carries its UTC offset"
    maps = [i for i in c.imgs if i.get("class") in ("l", "d")]
    assert [i["class"] for i in maps] == ["l", "d"], "the map in light and in dark"
    hop_rows = page.count("<tr>") - page.count("<th scope=\"row\">")
    assert hop_rows >= len(route["hops"])
    assert chr(0x2014) not in page and chr(0x2013) not in text


def test_a_15_hop_report_is_small_enough_to_email(app, tmp_path):
    data = json.loads((GUI / "heise_route.json").read_text(encoding="utf-8"))
    route = data["route"]
    page = _write(tmp_path, _current(route, trace_text=data["trace_text"]))
    size = len(page.encode("utf-8"))
    assert size < 600_000, size


def _hostile_route():
    text = (FIX / "routemap" / "heise_traceroute.txt").read_text(encoding="utf-8")
    route = analyse_sync(text, (14.6, 121.0), sources=OFFLINE).to_dict()
    route = copy.deepcopy(route)
    for n, hop in enumerate(route["hops"]):
        value = HOSTILE[n % len(HOSTILE)]
        hop["hostname"] = value
        hop["hostnames"] = [value]
        hop["place"] = value if hop.get("lat") is not None else hop.get("place")
        hop["asn"] = 64500 + n
        hop["as_org"] = value
        hop["reason"] = value
        hop["annotations"] = [value]
        hop["annotation_details"] = [f"why: {value}"]
    route["warnings"] = list(HOSTILE)
    return route


def test_hostile_values_are_shown_as_text(app, tmp_path):
    route = _hostile_route()
    ins = insight.offline(route, config.Settings(online_lookups=False))
    page = _write(tmp_path, _current(route, target="heise.de", trace_text="\n".join(HOSTILE), insight=ins,
                                     interface={"kind": "tunnel", "label": HOSTILE[1], "selected": True,
                                                "addresses": [HOSTILE[0]], "gateways": [HOSTILE[3]]}),
                  include_interface_addresses=True)
    c = _safe(page)
    text = "".join(c.text)
    for value in HOSTILE[:5]:
        assert value in text, value               # shown, as text
    assert "<script>" not in page and "onerror=" not in page.replace("onerror=alert(2)&gt;", "")
    assert "\u202e" not in page and "\ufffdevil\ufffd" in text, "bidi overrides are neutralised"
    assert "x" * 10000 in text


def test_interface_addresses_only_when_asked(app, tmp_path):
    data = json.loads((GUI / "heise_route.json").read_text(encoding="utf-8"))
    block = {"kind": "tunnel", "label": "utun4", "selected": False, "addresses": ["100.70.1.2"],
             "gateways": ["100.70.0.1"]}
    without = _write(tmp_path, _current(data["route"], interface=block))
    assert "utun4" in without and "100.70.1.2" not in without and "100.70.0.1" not in without
    with_them = _write(tmp_path, _current(data["route"], interface=block), include_interface_addresses=True)
    assert "100.70.1.2" in with_them and "100.70.0.1" in with_them


def test_dns_ports_and_paths_get_their_own_sections(app, tmp_path):
    data = json.loads((GUI / "heise_ecmp_route.json").read_text(encoding="utf-8"))
    probes = json.loads((GUI / "heise_probes.json").read_text(encoding="utf-8"))
    route = dict(data["route"], resolved=probes["resolved"], dns=probes["dns"], ports=probes["ports"])
    text = " ".join(_safe(_write(tmp_path, _current(route))).text)
    assert "DNS" in text and "Ports to" in text
    paths = json.loads((GUI / "odin_paths_080dev1_route.json").read_text(encoding="utf-8"))
    text = " ".join(_safe(_write(tmp_path, _current(paths["route"], source="paths"))).text)
    assert "Paths: at least" in text


def test_the_escape_neutralises_controls_and_bidi():
    from routemap.gui.htmlreport import esc
    assert esc("<a href=\"x\">'") == "&lt;a href=&quot;x&quot;&gt;&#x27;"
    assert esc("a\u202eb\u2066c\u0000d") == "a\ufffdb\ufffdc\ufffdd"
    assert esc("line\ttab\nnext") == "line\ttab\nnext"


def test_the_export_dialog_offers_html_with_its_own_address_box(app):
    from routemap.gui import dialogs
    d = dialogs.ExportDialog(selected="html")
    assert d.selected() == "html"
    assert not d.interface_addresses_for("html") and not d.interface_addresses_for("pdf")
    d.html_interface_addresses.setChecked(True)
    assert d.interface_addresses_for("html") and not d.interface_addresses_for("json")


def test_cli_parse_writes_the_html_report(tmp_path, capsys):
    out = tmp_path / "r.html"
    code = cli.main(["parse", str(FIX / "routemap" / "amazon_mtr.txt"), "--origin", "Manila, PH",
                     "--offline", "--html", str(out)])
    assert code == 0
    page = out.read_text(encoding="utf-8")
    assert page.startswith("<!doctype html>") and "Route to" in page
    _safe(page)
