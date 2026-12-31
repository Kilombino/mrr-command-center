"""1.8.0: the projection under "Te queda hashrate alquilado": the live rentals in the order they
end, the TH/s each one brings (the advertised figure, as in "El próximo en terminar") and the
rented TH/s left right after it ends; the chart drops once per moment (rentals ending within a
minute together).

Runs runwaySteps() / runwayDrops() from www/index.html in node; skipped where node is missing.
"""
import json
import os
import re
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PAGE = open(os.path.join(ROOT, "www", "index.html"), encoding="utf-8").read()
NODE = shutil.which("node")

SCRIPT = r"""
const [code, rs] = [process.argv[1], JSON.parse(process.argv[2])];
const f = new Function(code + '; return {runwaySteps, runwayDrops};')();
const steps = f.runwaySteps(rs);
console.log(JSON.stringify({steps, drops: f.runwayDrops(steps)}));
"""


def code():
    m = re.search(r"// <runway-steps>\n(.*?)// </runway-steps>", PAGE, re.S)
    assert m, "runway-steps block not found"
    return m.group(1)


@unittest.skipUnless(NODE, "node is not installed")
class RunwayProjection(unittest.TestCase):
    def run_node(self, rs):
        r = subprocess.run([NODE, "-e", SCRIPT, code(), json.dumps(rs)], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_sorted_by_end_with_what_is_left(self):
        rs = [{"id": 3, "rig_name": "c", "left_h": 140.5, "advertised_th": 10.0},
              {"id": 1, "rig_name": "a", "left_h": 6, "advertised_th": 0.5},
              {"id": 2, "rig_name": "b", "left_h": 30, "advertised_th": 2.2},
              {"id": 9, "rig_name": "done", "left_h": 0, "advertised_th": 50},      # ended: not counted
              {"id": 8, "rig_name": "gone", "left_h": -1, "advertised_th": 50}]
        out = self.run_node(rs)
        self.assertEqual([s["rig"] for s in out["steps"]], ["a", "b", "c"])
        self.assertEqual([s["th"] for s in out["steps"]], [0.5, 2.2, 10.0])
        after = [s["after_th"] for s in out["steps"]]
        self.assertAlmostEqual(after[0], 12.2)
        self.assertAlmostEqual(after[1], 10.0)
        self.assertEqual(after[2], 0)            # exactly zero after the last one
        self.assertEqual(len(out["drops"]), 3)

    def test_same_end_time_one_drop_two_rows(self):
        rs = [{"id": 11, "rig_name": "x", "left_h": 5, "advertised_th": 1},
              {"id": 10, "rig_name": "y", "left_h": 5 + 0.5 / 60, "advertised_th": 2},
              {"id": 12, "rig_name": "z", "left_h": 9, "advertised_th": 4}]
        out = self.run_node(rs)
        self.assertEqual([s["id"] for s in out["steps"]], [11, 10, 12])
        self.assertEqual(len(out["drops"]), 2)
        g = out["drops"][0]
        self.assertEqual([s["id"] for s in g["rentals"]], [11, 10])
        self.assertAlmostEqual(g["th"], 3)
        self.assertAlmostEqual(g["after_th"], 4)
        self.assertEqual(out["drops"][1]["after_th"], 0)

    def test_ties_by_id_and_bad_values(self):
        rs = [{"id": 20, "rig_name": "<b>bad</b>", "left_h": 3, "advertised_th": None},
              {"id": 3, "rig_name": None, "left_h": 3, "advertised_th": "1.5"}]
        out = self.run_node(rs)
        self.assertEqual([s["id"] for s in out["steps"]], [3, 20])   # numeric id order on a tie
        self.assertEqual(out["steps"][0]["rig"], "")
        self.assertEqual(out["steps"][1]["th"], 0)
        self.assertAlmostEqual(out["steps"][0]["after_th"], 0)

    def test_nothing_live(self):
        self.assertEqual(self.run_node([])["steps"], [])
        self.assertEqual(self.run_node([{"id": 1, "left_h": 0, "advertised_th": 3}])["drops"], [])


class RunwayPage(unittest.TestCase):
    def test_names_escaped(self):
        body = PAGE[PAGE.index("function runway(rs, measured)"):PAGE.index("function auditRs()")]
        # every rig name that reaches HTML goes through esc()
        self.assertNotRegex(body, r"\$\{(?:x|s|last|next)\.rig\}")
        self.assertIn("esc(x.rig)", body)
        self.assertIn("esc(s.rig)", body)

    def test_no_negative_numbers(self):
        # 1.8.1: the list shows what is left (positive, going down); each machine's share is a
        # small positive "aporta X TH/s", never "−X"
        body = PAGE[PAGE.index("function runway(rs, measured)"):PAGE.index("function rwLeave()")]
        self.assertNotIn("−", body)
        self.assertNotRegex(body, r"'-'\s*\+|`-\$\{")
        self.assertIn("T('aporta {th} TH/s'", body)

    def test_folded_by_default(self):
        self.assertIn("localStorage.getItem('mrrcc.runway')==='1'", PAGE)


if __name__ == "__main__":
    unittest.main()
