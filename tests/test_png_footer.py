"""The map image's footer (product, date, source and credits) never covers its
legend, for a domain trace of 1 to 8 routes, a single route, and every export
size: the PNG export (1600 x 900), the PDF and HTML map (1800 x 1013) and
smaller ones. ODIN, 11 Dec 2026: the footer of an 8-route domain PNG ran into
the legend's last row."""
from __future__ import annotations

import pytest

pytest.importorskip("PySide6")

from routemap_engine.domain import DomainAddress, DomainPlan  # noqa: E402

from routemap import config, domaintrace  # noqa: E402
from routemap.gui import mapview  # noqa: E402

from test_domain_trace import ALL, Traces, _route_to  # noqa: E402

# The footer the app writes for a domain PNG, DB-IP and GeoNames credits included.
PROVENANCE = ("Route Map 0.6.0-beta.1 · 11 Dec 2026 11:05 UTC+08:00 · domain trace · "
              "Map data: Natural Earth (public domain) · GeoNames CC BY 4.0 · "
              "IP Geolocation by DB-IP, in part from GeoNames (CC BY 3.0)")
SIZES = [(1600, 900), (1800, 1013), (1200, 675), (800, 450)]
HOSTS = ["debian.org", "mailly.debian.org", "mitropoulos.debian.org", "muffat.debian.org",
         "dns4.easydns.info", "nsp.dnsnode.net", "sec1.rcode0.net", "sec2.rcode0.net"]


@pytest.fixture(scope="module")
def app():
    from routemap.gui.app import make_app
    return make_app()


def _view(n: int):
    addresses = [(f"192.0.2.{10 + i}", 4, ["web" if i == 0 else "mail" if i < 4 else "dns"], [HOSTS[i]], None)
                 for i in range(n)]
    plan = DomainPlan(name="debian.org", family="auto",
                      addresses=[DomainAddress(a, f, r, h, m) for a, f, r, h, m in addresses],
                      not_traced=[], resolvers={"A": "system resolver"})
    block = domaintrace.run("debian.org", config.Settings(), trace_one=Traces(delay=0),
                            resolve=lambda name, family, **kw: plan, reachable=ALL)
    return block, mapview.domain_view(block)


def _check(layout, width, height):
    legend, footer = layout["legend"], layout["footer"]
    assert footer, "the footer was drawn"
    for line in footer:
        assert not line.intersects(legend), (line, legend)
        assert line.left() >= 0 and line.right() <= width and line.bottom() <= height, (line, width, height)
    assert legend.left() >= 0 and legend.bottom() <= height and legend.top() >= 0, legend


@pytest.mark.parametrize("width,height", SIZES)
@pytest.mark.parametrize("routes", range(1, 9))
def test_the_footer_never_covers_a_domain_legend(app, routes, width, height):
    block, view = _view(routes)
    layout = {}
    mapview.render_png(block["addresses"][0]["route"], width=width, height=height, title="debian.org",
                       provenance=PROVENANCE, domain=view, layout=layout)
    _check(layout, width, height)


@pytest.mark.parametrize("width,height", SIZES)
def test_the_footer_never_covers_a_single_routes_legend(app, width, height):
    route = _route_to("193.99.144.85").to_dict()
    layout = {}
    mapview.render_png(route, width=width, height=height, title="heise.de from Manila",
                       provenance=PROVENANCE.replace("domain trace", "local trace"), layout=layout)
    _check(layout, width, height)


def test_a_footer_that_fits_beside_the_legend_stays_on_one_line(app):
    block, view = _view(2)
    layout = {}
    mapview.render_png(block["addresses"][0]["route"], width=1800, height=1013, provenance="Natural Earth",
                       domain=view, layout=layout)
    assert len(layout["footer"]) == 1 and layout["footer"][0].left() > layout["legend"].right()
