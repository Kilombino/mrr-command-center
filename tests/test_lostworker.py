"""1.6.7: a rental's worker is not forgotten when MRR stops giving its pool at the end.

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
import tickets  # noqa: E402


class FakeApi:
    def __init__(self):
        self.pools = {"7001": [{"priority": 0, "host": "pool.example", "port": 8333, "user": "bc1qaddr.mrr7001"}]}
        self.puts = []

    def call(self, method, path, body=None):
        if method == "PUT":
            self.puts.append((path, body))
            return {}
        rid = path.split("/")[2]
        return {"pools": self.pools.get(rid, [])}


class LostWorker(unittest.TestCase):
    def setUp(self):
        self.au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db"}})
        self.au.track = lambda *a, **k: None

    def test_no_pool_keeps_the_known_worker(self):
        api = FakeApi()
        self.au.sync(api, [{"id": 7001}])
        self.assertEqual(self.au.workers()["7001"]["worker"], "mrr7001")
        api.pools = {}                       # the rental just ended: MRR gives no pool
        self.au.sync(api, [{"id": 7001}])
        self.assertEqual(self.au.workers()["7001"]["worker"], "mrr7001")
        self.assertEqual(api.puts, [])

    def test_repair_finished_rental_without_worker(self):
        now = int(time.time())
        start, end = now - 2 * 3600, now - 60
        with self.au.db() as conn:
            conn.execute(audit_mod.HISTORY_INSERT, ("7002", "9", "Rig", start, end, 1.0, 1.0, None, None, "none",
                                                    None, None, "0.0001", "BTC", None, None, end, "mrr"))
            # 1 TH/s for two hours, a sample every minute (difficulty 1000)
            per_min = 1e12 * 60 / (audit_mod.HASHES_PER_DIFF * 1000)
            for i in range(121):
                conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)",
                             (start + 60 * i, "k", start, "mrr7002", int(per_min * i), 1000.0))
        self.assertEqual(self.au.repair_lost_workers(), ["7002"])
        h = [x for x in self.au.history()["history"] if x["rental_id"] == "7002"][0]
        self.assertEqual(h["worker"], "mrr7002")
        self.assertNotEqual(h["verdict"], "none")
        self.assertIsNotNone(h["delivered_th"])
        self.assertEqual(self.au.repair_lost_workers(), [])      # once

    def test_skip_reason(self):
        s = tickets.settings({})
        self.assertEqual(tickets.skip_reason({"source": "mrr", "end_unix": 1000, "delivered_th": None}, s),
                         "no audit figures")


if __name__ == "__main__":
    unittest.main()
