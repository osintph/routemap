"""
The HTML report (0.6.0): one self-contained file that any browser opens offline.

It says exactly what the PDF says: report._compose writes both, through the
PDF's _Flow or through :class:`HtmlFlow` here, which turns the same calls
(text, heading, table, image, map) into HTML.

SELF-CONTAINED AND SILENT
-------------------------
Fonts (IBM Plex, subset, data/fonts/report/) and images are embedded as data
URIs. No script, no link, no external reference: a Content-Security-Policy
meta tag (default-src 'none') blocks every request a browser could make, and
the report contains no http or https address at all. The map is there twice,
light and dark, and follows the reader's system setting; print uses the light
one.

ESCAPING
--------
Every value goes through :func:`esc`, which escapes HTML and quotes and
replaces control and bidi-override characters, so a hostname or AS name from
the network is shown as text and cannot reorder what is around it. No value is
ever placed in a URL, a style or a script; attributes are always quoted.
"""
from __future__ import annotations

import base64
import html
import os
import pathlib
import re
import tempfile

from PySide6.QtCore import QBuffer, QByteArray, QIODevice
from PySide6.QtGui import QColor, QImageWriter

from routemap.__about__ import DISPLAY_NAME, VERSION

FONT_DIR = pathlib.Path(__file__).resolve().parent / "data" / "fonts" / "report"
FONTS = (("Plex", 400, "IBMPlexSans-Regular.woff2"), ("Plex", 600, "IBMPlexSans-SemiBold.woff2"),
         ("PlexMono", 400, "IBMPlexMono-Regular.woff2"))
CSP = ("default-src 'none'; img-src data:; font-src data:; style-src 'unsafe-inline'; "
       "base-uri 'none'; form-action 'none'")
NOTICE = QColor("#a35a00")
# C0 and C1 controls (but tab and newline), and the bidi embedding, override and
# isolate characters: shown as the replacement character, never acted on.
_UNSAFE = re.compile("[\u0000-\u0008\u000b-\u001f\u007f-\u009f‎‏‪-‮⁦-⁩]")


def esc(value) -> str:
    """*value* as HTML text, safe in element content and in quoted attributes."""
    return html.escape(_UNSAFE.sub("�", str(value)), quote=True)


def image_data(image) -> tuple[str, str]:
    """(media type, base64) of a QImage: WebP when Qt can write it, else PNG."""
    for fmt, mime, quality in (("WEBP", "image/webp", 85), ("PNG", "image/png", 9)):
        if fmt.lower().encode() not in [bytes(f) for f in QImageWriter.supportedImageFormats()]:
            continue
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.WriteOnly)
        if image.save(buffer, fmt, quality) and data.size():
            return mime, base64.b64encode(bytes(data)).decode("ascii")
    raise OSError("the image could not be encoded")


def _fonts() -> str:
    faces = []
    for family, weight, name in FONTS:
        data = base64.b64encode((FONT_DIR / name).read_bytes()).decode("ascii")
        faces.append(f"@font-face{{font-family:{family};font-weight:{weight};font-style:normal;"
                     f"src:url(data:font/woff2;base64,{data}) format('woff2')}}")
    return "\n".join(faces)


STYLE = """
:root{color-scheme:light dark;--bg:#f6f7f9;--card:#fff;--ink:#1f2933;--soft:#5f6b78;--rule:#dde2e8;
--accent:#b36d0c;--notice:#a35a00;--band:#14202e}
@media (prefers-color-scheme:dark){:root{--bg:#0f151c;--card:#16202b;--ink:#e6ecf2;--soft:#9aa7b5;
--rule:#2a3746;--accent:#e6a23c;--notice:#e6a23c}}
*{box-sizing:border-box;min-width:0}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.5 Plex,-apple-system,"Segoe UI",Roboto,sans-serif}
header{background:var(--band);color:#e6ecf2;padding:20px max(4vw,16px) 16px}
header .brand{color:#e6a23c;font-weight:600;font-size:13px}
h1{font-size:27px;line-height:1.15;margin:4px 0 2px;font-weight:600;overflow-wrap:anywhere}
header .sub{color:#b9c4cf;font-size:13px}
main{max-width:1240px;margin:0 auto;padding:14px max(4vw,16px) 26px}
h2{font-size:17px;font-weight:600;margin:26px 0 8px}
p{margin:4px 0;max-width:110ch;overflow-wrap:anywhere}
p.muted,.muted{color:var(--soft)}
p.notice{border-left:3px solid var(--notice);background:var(--card);padding:6px 10px;margin:8px 0}
p.strong{font-weight:600;margin-top:10px}
hr{border:0;border-top:1px solid var(--rule);margin:10px 0}
.facts{width:auto;border:0;background:none}
.facts th{color:var(--soft);font-weight:600;text-align:left;padding:2px 16px 2px 0;vertical-align:top;
white-space:nowrap}
.facts td{padding:2px 0;border:0}
.tbl{overflow-x:auto;background:var(--card);border:1px solid var(--rule);border-radius:6px;margin:6px 0 4px}
table{border-collapse:collapse;width:100%;font-size:12.5px}
thead th{text-align:left;font-weight:600;color:var(--soft);border-bottom:1px solid var(--rule);padding:6px 8px;
white-space:nowrap}
tbody td{padding:5px 8px;border-bottom:1px solid var(--rule);vertical-align:top;overflow-wrap:anywhere}
tbody tr:last-child td{border-bottom:0}
td.r{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.m{color:var(--soft)}
figure{margin:8px 0}
figure img{display:block;width:100%;height:auto;border:1px solid var(--rule);border-radius:6px;background:var(--card)}
.map .d{display:none}
@media (prefers-color-scheme:dark){.map .l{display:none}.map .d{display:block}}
pre{font:12px/1.45 PlexMono,ui-monospace,Menlo,Consolas,monospace;background:var(--card);border:1px solid var(--rule);
border-radius:6px;padding:10px 12px;overflow-x:auto;white-space:pre}
details{margin-top:24px}
summary{font-weight:600;font-size:16px;cursor:pointer}
footer{color:var(--soft);font-size:12px;border-top:1px solid var(--rule);margin-top:26px;padding-top:10px}
@media print{
@page{size:auto;margin:12mm}
:root{--bg:#fff;--card:#fff;--ink:#000;--soft:#444;--rule:#bbb;--notice:#7a4300}
body{font-size:10pt}
header{background:none;color:#000;padding:0 0 6px;border-bottom:2px solid #000}
header .brand,header .sub{color:#000}
main{padding:6px 0;max-width:none}
.map .d{display:none!important}.map .l{display:block!important}
.tbl{overflow:visible;border-color:#bbb}
tr,figure,p.notice{break-inside:avoid}
h2,p.strong{break-after:avoid}
details{display:block}
details>summary{list-style:none}
}
"""


class HtmlFlow:
    """report._compose's calls, as HTML."""

    full_columns = True     # the page has room for the app's own hop table columns
    width, dpi = 25.4, 1.0  # so (width / dpi * 25.4) * aspect stays a plain ratio

    def __init__(self):
        self.parts: list[str] = []
        self.title = ""
        self.subtitle = ""
        self._pre: list[str] | None = None
        self._appendix = False
        self._summary_done = False
        self._figure_alt = "Figure"

    # -- the calls report._compose makes
    def text(self, value: str, size: float = 9.5, bold: bool = False, color=None, mono: bool = False,
             gap: float = 1.5, indent: float = 0.0):
        if mono:
            if self._pre is None:
                self._pre = []
            self._pre.append(esc(value))
            return
        self._flush_pre()
        if size >= 16 and not self.title:
            self.title = value
            return
        if self.title and not self.subtitle and not self.parts and color is not None and color != NOTICE:
            self.subtitle = value
            return
        if self._appendix and bold and not self._summary_done:
            self.parts.append(f"<details><summary>{esc(value)}</summary>")
            self._summary_done = True
            return
        cls = ("notice" if color is not None and QColor(color) == NOTICE else
               "strong" if bold else
               "muted" if color is not None and QColor(color).name() != "#1f2933" else "")
        self.parts.append(f"<p class=\"{cls}\">{esc(value)}</p>" if cls else f"<p>{esc(value)}</p>")

    def rule(self, gap: float = 2.0):
        self._flush_pre()
        self.parts.append("<hr>")

    def heading(self, value: str):
        self._flush_pre()
        self._figure_alt = value
        self.parts.append(f"<h2>{esc(value)}</h2>")

    def table(self, header, rows, widths_mm, size: float = 7.5, align_right=frozenset(), muted=frozenset()):
        self._flush_pre()
        if header is None and rows and all(len(r) == 2 for r in rows):
            body = "".join(f"<tr><th scope=\"row\">{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in rows)
            self.parts.append(f"<table class=\"facts\"><tbody>{body}</tbody></table>")
            return
        head = ("<thead><tr>" + "".join(f"<th scope=\"col\">{esc(h)}</th>" for h in header) + "</tr></thead>"
                if header else "")
        lines = []
        for n, row in enumerate(rows):
            cells = []
            for c, cell in enumerate(row):
                cls = " ".join(x for x in ("r" if c in align_right else "", "m" if (n, c) in muted else "") if x)
                cells.append(f"<td class=\"{cls}\">{esc(cell)}</td>" if cls else f"<td>{esc(cell)}</td>")
            lines.append("<tr>" + "".join(cells) + "</tr>")
        self.parts.append(f"<div class=\"tbl\"><table>{head}<tbody>{''.join(lines)}</tbody></table></div>")

    def image(self, image, height_mm: float):
        self._flush_pre()
        mime, data = image_data(image)
        self.parts.append(f"<figure><img alt=\"{esc(self._figure_alt)}\" src=\"data:{mime};base64,{data}\">"
                          "</figure>")

    def map(self, render, aspect: float):
        self._flush_pre()
        light_mime, light = image_data(render(False))
        dark_mime, dark = image_data(render(True))
        alt = esc(f"Map of the route to {self.title.split(' to ', 1)[-1]}" if self.title else "Map of the route")
        self.parts.append(f"<figure class=\"map\"><img class=\"l\" alt=\"{alt}\" src=\"data:{light_mime};base64,"
                          f"{light}\"><img class=\"d\" alt=\"{alt}\" src=\"data:{dark_mime};base64,{dark}\">"
                          "</figure>")

    def new_page(self):
        self._flush_pre()
        self._appendix = True

    def finish(self):
        self._flush_pre()
        if self._appendix and self._summary_done:
            self.parts.append("</details>")

    # -- the page
    def _flush_pre(self):
        if self._pre is not None:
            self.parts.append("<pre>" + "\n".join(self._pre) + "</pre>")
            self._pre = None

    def document(self, generated: str) -> str:
        title = self.title or f"{DISPLAY_NAME} report"
        page_title = f"{title} ({generated})"
        return (
            "<!doctype html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">\n"
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"{CSP}\">\n"
            "<meta name=\"referrer\" content=\"no-referrer\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            # An empty icon of its own: without it a browser asks the server
            # for /favicon.ico (Firefox does, and reports the CSP blocking it).
            "<link rel=\"icon\" href=\"data:,\">\n"
            f"<meta name=\"generator\" content=\"{esc(DISPLAY_NAME)} {esc(VERSION)}\">\n"
            f"<title>{esc(page_title)}</title>\n<style>\n{_fonts()}\n{STYLE}</style></head><body>\n"
            f"<header><div class=\"brand\">{esc(DISPLAY_NAME)} report</div><h1>{esc(title)}</h1>"
            + (f"<div class=\"sub\">{esc(self.subtitle)}</div>" if self.subtitle else "")
            + "</header>\n<main>\n" + "\n".join(self.parts) + "\n"
            f"<footer>Made with {esc(DISPLAY_NAME)} {esc(VERSION)}. This file is self-contained: "
            "it makes no network requests when it is opened.</footer>\n</main></body></html>\n")


def write_html(path: str, route: dict, **kw) -> None:
    """The HTML report of *route*, written atomically to *path*. Takes the same
    arguments as report.write_pdf, plus *interface_addresses*."""
    import datetime as _dt

    from routemap.gui import report
    flow = HtmlFlow()
    when = kw.get("when") or _dt.datetime.now().astimezone()
    kw["when"] = when
    report._compose(flow, route, **kw)
    flow.finish()
    text = flow.document(report.stamp(when))
    target = pathlib.Path(path)
    fd, tmp = tempfile.mkstemp(prefix=target.name + ".", dir=str(target.parent) or ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
