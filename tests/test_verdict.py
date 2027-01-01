"""1.8.2: one verdict per rental. The face, the % shown, the verdict word, the "Abrir ticket"
button, the automatic notice and the blacklist all come from the same judgement
(audit.judge / audit.mood_of, and moodOf() in www/index.html with the same rule).

Cases from the history (fake ids and names):
- a rental at 101 % that never smiled: the happy face also needed more than MRR reports, and the
  gateway counts about 3 % under MRR's figure;
- a rental at 94.7 % whose verdict read "over" next to a sad face: the verdict compared the shares
  with the plain mean of the vardiff samples, the % came from the work;
- rentals at 96-97 % (MRR said ~99.8 %) offering "Abrir ticket" with a straight face: the ticket
  only needed 3 sigmas and < 100 %, the sad face needs < 95 %.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import audit as audit_mod  # noqa: E402
import tickets  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = open(os.path.join(ROOT, "www", "index.html"), encoding="utf-8").read()
NODE = shutil.which("node")
NOW = int(time.time())


def hist(**kw):
    h = {"rental_id": "2000001", "rig_id": "21", "rig_name": "Rig prueba", "start_unix": NOW - 33 * 3600,
         "end_unix": NOW - 9 * 3600, "advertised_th": 10.0, "mrr_average_th": 10.3, "delivered_th": 10.06,
         "pct": 100.6, "verdict": "ok", "shares": 11741, "expected_shares": 11669.4, "paid": "0.001",
         "currency": "BTC", "address": None, "worker": "mrr2000001", "finished": NOW - 9 * 3600, "source": "mrr"}
    h.update(kw)
    return h


def fresh():
    return audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db"}})


class Judge(unittest.TestCase):
    def test_over_100_is_happy_even_when_mrr_says_more(self):
        j = audit_mod.judge(hist())
        self.assertEqual((j["verdict"], j["mood"]), ("ok", 1))

    def test_mean_vardiff_over_with_sad_pct_is_now_short(self):
        # saved by 1.8.1: "over" (105 % of the shares at the mean vardiff) but 94.7 % of the work
        j = audit_mod.judge(hist(pct=94.73, delivered_th=9.473, verdict="over", shares=9037, expected_shares=8579.4))
        self.assertEqual(j["verdict"], "short")
        self.assertEqual(j["mood"], -1)
        self.assertAlmostEqual(9037 / j["expected_shares"] * 100, 94.73, places=6)   # shares/expected = %

    def test_short_but_above_95_is_straight_and_gets_no_ticket(self):
        h = hist(pct=96.6, delivered_th=9.66, verdict="short", shares=11285, expected_shares=11674.8,
                 end_unix=NOW - 9 * 3600)
        j = audit_mod.judge(h)
        self.assertEqual((j["verdict"], j["mood"]), ("short", 0))
        s = tickets.settings({})
        self.assertFalse(tickets.final_eligible(h, s, NOW)[0])
        self.assertEqual(tickets.skip_reason(h, s), "not below the threshold")

    def test_sad_beyond_sigma_and_under_95_gets_the_ticket(self):
        h = hist(pct=86.8, delivered_th=8.68, verdict="short", shares=10000, expected_shares=11520.7)
        self.assertEqual(audit_mod.judge(h)["mood"], -1)
        self.assertTrue(tickets.final_eligible(h, tickets.settings({}), NOW)[0])

    def test_under_95_within_noise_is_not_sad(self):
        # 92 % of ~430 expected shares is 1.6 sigma: not proven short
        j = audit_mod.judge(hist(pct=92.2, delivered_th=9.22, verdict="ok", shares=396, expected_shares=429.5))
        self.assertEqual((j["verdict"], j["mood"]), ("ok", 0))

    def test_nothing_and_no_figures(self):
        self.assertEqual(audit_mod.judge(hist(pct=0.0, delivered_th=0.0, shares=0, expected_shares=5000))["mood"], -1)
        self.assertIsNone(audit_mod.judge(hist(delivered_th=None, pct=None, verdict="none"))["mood"])
        self.assertIsNone(audit_mod.judge(hist(verdict="shared"))["mood"])

    def test_history_rows_are_consistent_and_blacklist_follows_the_face(self):
        a = fresh()
        a.add_history(hist(rental_id="2000002", rig_id="22", pct=94.73, delivered_th=9.473, verdict="over",
                           shares=9037, expected_shares=8579.4))
        a.add_history(hist(rental_id="2000003", rig_id="23", pct=96.6, delivered_th=9.66, verdict="short",
                           shares=11285, expected_shares=11674.8))
        a.add_history(hist(rental_id="2000004", rig_id="24"))
        rows = {h["rental_id"]: h for h in a.history()["history"]}
        self.assertEqual((rows["2000002"]["verdict"], rows["2000002"]["mood"]), ("short", -1))
        self.assertEqual(rows["2000003"]["mood"], 0)
        self.assertEqual(rows["2000004"]["mood"], 1)
        for h in rows.values():
            if h["pct"] >= 100:
                self.assertNotEqual(h["mood"], -1)
            if h["mood"] == -1:
                self.assertIn(h["verdict"], ("short", "nothing"))
        self.assertTrue(a._sad(rows["2000002"]))
        self.assertFalse(a._sad(rows["2000003"]))


class WeightedVardiff(unittest.TestCase):
    def test_shares_over_expected_is_the_delivered_pct(self):
        # 10 TH/s paid; the vardiff moves from 1000 to 16000 while most samples sit at 1000:
        # the plain mean of the samples would misjudge the shares
        a = fresh()
        start = NOW - 4 * 3600
        total, vd = 0, 1000.0
        with a.db() as conn:
            for i in range(241):
                if i == 60:
                    vd = 16000.0
                if i == 200:
                    vd = 1000.0
                if i:
                    total += int(9.4e12 * 60 / (audit_mod.HASHES_PER_DIFF * vd))
                conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)",
                             (start + 60 * i, "k", start, "w1", total, vd))
        r = {"start_unix": start, "end_unix": start + 240 * 60, "advertised_th": 10.0}
        x = a.analyse(r, "w1", None, False)
        self.assertAlmostEqual(x["shares"] / x["expected_shares"] * 100, x["pct"], places=6)
        self.assertLess(x["pct"], 95)
        self.assertEqual((x["verdict"], x["mood"]), ("short", -1))


MOOD_SCRIPT = r"""
const code = process.argv[1], cases = JSON.parse(process.argv[2]);
const moodOf = new Function(code + '; return moodOf;')();
console.log(JSON.stringify(cases.map(c => moodOf(c[0], c[1], 95))));
"""

FAV_SCRIPT = r"""
const code = process.argv[1];
const T = (s, o) => s.replace(/\{(\w+)\}/g, (_, k) => (o || {})[k]);
const esc = s => String(s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const f = new Function('T', 'esc', code + '; return histFavBlack;')(T, esc);
console.log(JSON.stringify([
  f({rig_id: '31', rig_name: 'Rig fav'}, new Set(['31']), new Set()),
  f({rig_id: '32', rig_name: 'Rig malo'}, new Set(), new Set(['32'])),
  f({rig_id: null, rig_name: 'x'}, new Set(), new Set())]));
"""


def block(start, end):
    m = re.search(re.escape(start) + r"\n(.*?)" + re.escape(end), PAGE, re.S)
    assert m, start
    return m.group(1)


@unittest.skipUnless(NODE, "node is not installed")
class PageSameRule(unittest.TestCase):
    def test_js_mood_matches_python(self):
        cases = [[p, v] for p in (0, 50, 94.9, 95, 96.6, 99.9, 100, 100.6, 140)
                 for v in ("ok", "over", "short", "nothing", "starting", "shared")] + [[None, "ok"]]
        r = subprocess.run([NODE, "-e", MOOD_SCRIPT, block("// <mood>", "// </mood>"), json.dumps(cases)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), [audit_mod.mood_of(p, v, 95) for p, v in cases])

    def test_face_no_longer_compares_with_mrr(self):
        f = PAGE[PAGE.index("function face(x, ref){"):]
        f = f[:f.index("\n}\n")]
        self.assertNotIn("mrr_average_th", f)
        self.assertIn("a.mood", f)

    def test_pct_near_a_threshold_keeps_a_decimal(self):
        m = re.search(r"(function fmtPct\(p\)\{.*?\n)", PAGE)
        self.assertTrue(m)
        js = m.group(1) + "; console.log(JSON.stringify([94.73, 94.4, 99.6, 100.6, 96.6].map(fmtPct)))"
        r = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), ["94,7", "94", "99,6", "101", "97"])

    def test_history_sad_is_the_servers_mood(self):
        self.assertIn("const sad=h.mood===-1", PAGE)


@unittest.skipUnless(NODE, "node is not installed")
class HistoryFavBlack(unittest.TestCase):
    def test_buttons_reflect_the_state(self):
        m = re.search(r"(function histFavBlack\(h, favIds, blIds\)\{.*?\n\})", PAGE, re.S)
        self.assertTrue(m)
        r = subprocess.run([NODE, "-e", FAV_SCRIPT, m.group(1)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        fav, black, none = json.loads(r.stdout)
        self.assertIn('class="star on" data-hfav="31"', fav)
        self.assertIn('class="thumb " data-hblack="31"', fav)
        self.assertIn('class="star " data-hfav="32"', black)
        self.assertIn('class="thumb on" data-hblack="32"', black)
        self.assertEqual(none, "")

    def test_blacklist_asks_first_and_uses_the_existing_endpoints(self):
        w = PAGE[PAGE.index("function histFavBlackWire(root){"):]
        w = w[:w.index("\n}\n")]
        self.assertIn("api('/api/favorite',{rig:b.dataset.hfav", w)
        self.assertIn("api('/api/blacklist',{rig:b.dataset.hblack", w)
        self.assertIn("if(on && !await confirmDlg(", w)
        self.assertIn("histFavBlack(h, favIds, blIds)", PAGE)
        self.assertIn("histFavBlackWire($('#t-hist'))", PAGE)


if __name__ == "__main__":
    unittest.main()
