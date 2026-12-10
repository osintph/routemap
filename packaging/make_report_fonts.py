"""The fonts embedded in an HTML report (0.6.0): IBM Plex Sans Regular and
SemiBold and IBM Plex Mono Regular, subset to Latin and the symbols the app
writes, as WOFF2. Run after changing the bundled fonts:

    python packaging/make_report_fonts.py        (fonttools and brotli, from requirements/tests.txt)

The outputs are committed in routemap/gui/data/fonts/report/ (SIL OFL 1.1, as
the fonts they come from; OFL.txt is beside them)."""
import pathlib

from fontTools import subset

ROOT = pathlib.Path(__file__).resolve().parents[1]
SRC = ROOT / "routemap" / "gui" / "data" / "fonts"
OUT = SRC / "report"
FONTS = ("IBMPlexSans-Regular", "IBMPlexSans-SemiBold", "IBMPlexMono-Regular")
# Basic Latin, Latin-1, Latin Extended-A, and the punctuation and arrows the app writes.
UNICODES = (list(range(0x20, 0x7F)) + list(range(0xA0, 0x180))
            + [0x2009, 0x2013, 0x2014, 0x2018, 0x2019, 0x201C, 0x201D, 0x2022, 0x2026, 0x2032, 0x2039,
               0x203A, 0x2190, 0x2191, 0x2192, 0x2193, 0x2212, 0x2248, 0x2264, 0x2265, 0x00B7, 0x00D7])


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for name in FONTS:
        options = subset.Options()
        options.flavor = "woff2"
        options.layout_features = ["kern", "liga", "tnum"]
        options.name_IDs = ["*"]           # keep the copyright and licence names
        options.notdef_outline = True
        font = subset.load_font(str(SRC / f"{name}.ttf"), options)
        sub = subset.Subsetter(options)
        sub.populate(unicodes=UNICODES)
        sub.subset(font)
        target = OUT / f"{name}.woff2"
        subset.save_font(font, str(target), options)
        print(target.relative_to(ROOT), target.stat().st_size)
    (OUT / "OFL.txt").write_bytes((SRC / "OFL.txt").read_bytes())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
