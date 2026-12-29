"""1.7.9: column order of the MRR market table (the manual rental card).

Price per TH and day comes first; the rig (id and name, narrow, cut with an ellipsis and the full
name in its tooltip) comes last. The header and the rows built by loadMarket() must keep the same
order, and the separator row of the rejected rigs must span every column.
"""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = open(os.path.join(ROOT, "www", "index.html"), encoding="utf-8").read()

# What each header is, and a marker that only the matching cell of a row carries.
EXPECTED = [
    ("mkt-unit-h", "units(r.price_th_day)"),
    ("mkt-hour-h", "units(r.hour_cost_total)"),
    ("Hashrate", "fmtTh(r.adv_th)"),
    ("Horas min–max", "r.minh}–${r.maxh}"),
    ("RPI", "r.rpi.toFixed(0)"),
    ("Perf 30 min", "r.perf!=null"),
    ("Perf 24 h", 'id="p24-'),
    ("Últimas 24 h", "canvas class=\"spark\""),
    ("Región", "flag(r.region)"),
    ("", "data-rent="),
    ("⭐ 👎", "data-fav="),
    ("Rig", 'class="rig"'),
]


def header_cells():
    m = re.search(r'<table id="t-market"><thead><tr>(.*?)</tr></thead>', PAGE, re.S)
    return re.findall(r"<th([^>]*)>(.*?)</th>", m.group(1), re.S)


def row_cells():
    start = PAGE.index("const rowHtml = r=>{")
    end = PAGE.index("</tr>`; };", start)
    body = PAGE[start:end]
    body = body[body.index("\n"):]          # drop the <tr …> line
    return re.split(r"\n\s*<td", body)[1:]  # one chunk per <td>; some lines carry several


class MarketColumns(unittest.TestCase):
    def test_header_order(self):
        cells = header_cells()
        self.assertEqual(len(cells), len(EXPECTED))
        for (attrs, text), (want, _) in zip(cells, EXPECTED):
            if want.startswith("mkt-"):
                self.assertIn(f'id="{want}"', attrs)
            else:
                self.assertEqual(text.strip(), want)

    def test_rows_follow_the_header(self):
        chunks = []
        for chunk in row_cells():
            chunks += re.split(r"</td><td", chunk)
        self.assertEqual(len(chunks), len(EXPECTED))
        for chunk, (name, marker) in zip(chunks, EXPECTED):
            self.assertIn(marker, chunk, f"column {name or 'rent'}")

    def test_rig_last_and_narrow(self):
        self.assertIn("<th class=\"rig\">Rig</th>\n", PAGE)
        rig_css = re.search(r"#t-market td\.rig small\{([^}]*)\}", PAGE).group(1)
        self.assertIn("text-overflow:ellipsis", rig_css)
        self.assertIn("white-space:nowrap", rig_css)
        width = int(re.search(r"max-width:(\d+)px", rig_css).group(1))
        self.assertLessEqual(width, 150)
        self.assertIn('<small title="${esc(r.name)}">', PAGE)

    def test_separator_spans_every_column(self):
        span = int(re.search(r'<tr class="sep"><td colspan="(\d+)">\$\{T\(\'Descartados', PAGE).group(1))
        self.assertEqual(span, len(EXPECTED))


if __name__ == "__main__":
    unittest.main()
