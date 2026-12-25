"""1.7.8: MRR's worker-name variables. A renter can set the pool user in MRR to
address.mrr{#rnid}: MRR's proxy puts the rental id there, so every rental has its own worker
without the panel rewriting anything (no "rent" permission needed).

Run: python3 -m unittest discover -s tests
"""
import os
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import audit as audit_mod  # noqa: E402
import dashboard  # noqa: E402
from test_audit_sync import ADDR, IDS, FakeApi, rental  # noqa: E402


class Variables(unittest.TestCase):
    def test_rnid_any_case_and_spaces(self):
        for user in (f"{ADDR}.mrr{{#rnid}}", f"{ADDR}.mrr{{#RNID}}", f"{ADDR}.mrr{{ #rnid }}", f"{ADDR}.mrr{{# RnId}}",
                     f"{ADDR}.mrr471", f" {ADDR}.mrr{{#rnid}} "):
            self.assertEqual(audit_mod.split_user(user, "471", "88"), (ADDR, "mrr471"), user)

    def test_rig_id_and_connection_variables(self):
        self.assertEqual(audit_mod.split_user(f"{ADDR}.rig{{#rgid}}", "471", "88")[1], "rig88")
        self.assertEqual(audit_mod.split_user(f"{ADDR}.{{#rnid}}-{{#TNID}}", "471")[1], "471-{#tnid}")
        self.assertEqual(audit_mod.split_user(f"{ADDR}.x{{#rgid}}", "471", None)[1], "x{#rgid}")   # rig unknown
        self.assertEqual(audit_mod.split_user(f"{ADDR}.x{{#nope}}", "471")[1], "x{#nope}")        # not MRR's
        self.assertEqual(audit_mod.split_user(ADDR, "471"), (ADDR, None))
        self.assertEqual(audit_mod.split_user("", "471"), (None, None))

    def test_pattern(self):
        rx = audit_mod.pattern_re("mrr471-{#tnid}")
        self.assertTrue(rx.match("mrr471-1") and rx.match("mrr471-12"))
        self.assertFalse(rx.match("mrr4710-1") or rx.match("mrr471-") or rx.match("mrr471"))
        self.assertTrue(audit_mod.pattern_re("w{#wname}").match("wanything"))
        self.assertTrue(audit_mod.is_pattern("a{#ssid}") and not audit_mod.is_pattern("mrr471"))


class SyncWithTemplate(unittest.TestCase):
    def setUp(self):
        audit_mod._status.update(ok=None, at=0, error=None, renamed=[])
        self.au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db", "assign_workers": True}})
        self.au.track = lambda *a, **k: None

    def check_own_workers(self, api):
        renamed = self.au.sync(api, [{"id": r, "rig": {"id": "5" + r}} for r in IDS])
        self.assertEqual(renamed, [])
        self.assertEqual(api.puts, [])                       # nothing to rewrite, no permission needed
        self.assertIsNone(audit_mod._status["error"])
        w = self.au.workers()
        for rid in IDS:
            self.assertEqual(w[rid]["worker"], "mrr" + rid)
            self.assertEqual(w[rid]["address"], ADDR)

    def test_template_as_given_back(self):
        self.check_own_workers(FakeApi(IDS, worker="mrr{#rnid}"))

    def test_value_as_given_back(self):
        api = FakeApi(IDS)
        api.users = {rid: f"{ADDR}.mrr{rid}" for rid in IDS}
        self.check_own_workers(api)

    def test_measured_alone_not_shared(self):
        api = FakeApi(IDS, worker="mrr{#rnid}")
        self.au.sync(api, [{"id": r} for r in IDS])
        now = int(time.time())
        per_min = 0.5e12 * 60 / (audit_mod.HASHES_PER_DIFF * 1000)
        with self.au.db() as conn:
            for rid in IDS:
                for i in range(181):
                    conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)",
                                 (now - 3 * 3600 + 60 * i, "k" + rid, now - 3 * 3600, "mrr" + rid, int(per_min * i), 1000.0))
        v = self.au.view([rental(r) for r in IDS])
        for x in v["rentals"]:
            a = x["analysis"]
            self.assertFalse(a["shared"])
            self.assertAlmostEqual(a["pct"], 100, delta=5)

    def test_rnid_with_threads_measured_together(self):
        api = FakeApi(IDS[:2], worker="{#rnid}-{#tnid}")
        self.au.sync(api, [{"id": r} for r in IDS[:2]])
        self.assertEqual(api.puts, [])
        self.assertEqual(self.au.workers()[IDS[0]]["worker"], IDS[0] + "-{#tnid}")
        now = int(time.time())
        per_min = 0.25e12 * 60 / (audit_mod.HASHES_PER_DIFF * 1000)     # two threads of 0.25 TH/s each
        with self.au.db() as conn:
            for t in ("1", "2"):
                for i in range(181):
                    conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)",
                                 (now - 3 * 3600 + 60 * i, "k" + t, now - 3 * 3600, f"{IDS[0]}-{t}", int(per_min * i), 1000.0))
        v = self.au.view([rental(r) for r in IDS[:2]])
        a = next(x for x in v["rentals"] if x["id"] == IDS[0])["analysis"]
        self.assertEqual(a["worker"], IDS[0] + "-{#tnid}")
        self.assertEqual(a["connections"], 2)
        self.assertAlmostEqual(a["pct"], 100, delta=5)
        self.assertFalse(a["shared"])
        self.assertIn(IDS[0] + "-{#tnid}", v["series"]["series"])      # one line for the rental

    def test_same_template_without_rnid_is_still_shared(self):
        api = FakeApi(IDS[:3], worker="rig-{#tnid}", refuse=None)
        self.au.sync(api, [{"id": r} for r in IDS[:3]])
        self.assertEqual(sorted(api.puts), IDS[:3])              # shared: the panel tries to separate them
        v = self.au.view([rental(r) for r in IDS[:3]])
        self.assertTrue(all(x["analysis"]["shared"] for x in v["rentals"]))


class GatewayLabels(unittest.TestCase):
    def test_threaded_mrr_worker_known(self):
        au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db"}})
        au.remember("471", "mrr471-{#tnid}", None, ADDR)
        old = dashboard.AUDIT[0]
        dashboard.AUDIT[0] = au
        try:
            clients = [{"subscribed": True, "label": "TideHash rental", "worker": "mrr471-3", "address": ADDR},
                       {"subscribed": True, "label": "TideHash rental", "worker": "other", "address": ADDR}]
            orig = dashboard.gateway_clients
            dashboard.gateway_clients = lambda: clients
            try:
                out = dashboard.other_rentals()
            finally:
                dashboard.gateway_clients = orig
        finally:
            dashboard.AUDIT[0] = old
        self.assertEqual([g.get("worker") for g in out], ["other"])


if __name__ == "__main__":
    unittest.main()
