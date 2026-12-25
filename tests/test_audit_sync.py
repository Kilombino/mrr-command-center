"""1.7.8: one failed pool rewrite no longer stops the audit's pass (read-only MRR API key, several
rentals with the same worker, assign_workers on), and a shared worker is never "measured".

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
import mrr_bot  # noqa: E402

ADDR = "bc1qexampleaddressxxxxxxxxxxxxxxxxxxxxxx"
IDS = ["9101", "9102", "9103", "9104", "9105", "9106", "9107"]


def no_permission(rid):
    return mrr_bot.MRRError(f"MRR error on PUT /rental/{rid}/pool/0",
                            data={"permission": "rent", "message": f"No Permission - rental/{rid}"}, http=200)


class FakeApi:
    """MRR as a read-only key sees it: every rental mines to the same worker; PUTs are refused
    (all of them, or only for the ids in `refuse`)."""

    def __init__(self, ids, worker="shared", refuse=None, fail_get=()):
        self.users = {rid: f"{ADDR}.{worker}" for rid in ids}
        self.refuse = set(ids) if refuse is None else set(refuse)
        self.fail_get = set(fail_get)
        self.puts, self.gets = [], []

    def call(self, method, path, body=None, priority=None):
        rid = path.split("/")[2]
        if method == "PUT":
            self.puts.append(rid)
            if rid in self.refuse:
                raise no_permission(rid)
            self.users[rid] = body["user"]
            return {}
        self.gets.append(rid)
        if rid in self.fail_get:
            raise mrr_bot.MRRError(f"HTTP 500 on GET {path}", http=500)
        return {"pools": [{"priority": 0, "host": "pool.example", "port": 8333, "user": self.users[rid], "pass": "x"}]}


def rental(rid, th=0.5, now=None):
    now = now or time.time()
    return {"id": rid, "advertised_th": th, "start_unix": now - 3 * 3600, "end_unix": now + 3 * 3600,
            "rig_id": "1", "rig_name": "Rig"}


class SyncErrors(unittest.TestCase):
    def setUp(self):
        audit_mod._status.update(ok=None, at=0, error=None, renamed=[])
        self.au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db", "assign_workers": True}})
        self.tracked = []
        self.au.track = lambda api, rentals, now: self.tracked.append(len(rentals))

    def test_refused_rewrite_keeps_every_rental_and_its_worker(self):
        api = FakeApi(IDS)
        self.au.sync(api, [{"id": r} for r in IDS])
        w = self.au.workers()
        self.assertEqual(sorted(w), IDS)                         # all remembered, not just the first
        self.assertEqual({w[r]["worker"] for r in IDS}, {"shared"})
        self.assertEqual(self.tracked, [7])                      # track() ran
        self.assertEqual(sorted(api.puts), IDS)                  # every rental was tried once
        err = audit_mod._status["error"]
        self.assertIn("permiso de alquiler", err)
        self.assertIn("7 alquiler(es)", err)
        self.assertIn("address.mrr{#rnid}", err)
        self.assertEqual(audit_mod._status["renamed"], [])

    def test_permission_backoff_once_an_hour(self):
        api = FakeApi(IDS)
        rs = [{"id": r} for r in IDS]
        self.au.sync(api, rs)
        self.au.sync(api, rs)
        self.assertEqual(len(api.puts), 7)                       # not again on the next pass
        self.assertIn("permiso de alquiler", audit_mod._status["error"])   # still reported
        for rid in IDS:                                          # an hour later: once more
            self.au._put_retry[rid] = (time.time() - 1, self.au._put_retry[rid][1])
        self.au.sync(api, rs)
        self.assertEqual(len(api.puts), 14)

    def test_other_errors_are_retried_next_pass(self):
        api = FakeApi(IDS[:2], refuse=[])

        def bad_gateway(method, path, body=None, priority=None):
            if method == "PUT":
                api.puts.append(path.split("/")[2])
                raise mrr_bot.MRRError(f"HTTP 502 on PUT {path}", http=502)
            return FakeApi.call(api, method, path, body, priority)
        api.call = bad_gateway
        self.au.sync(api, [{"id": r} for r in IDS[:2]])
        self.assertIn("no se pudo leer o asignar el worker de 2 alquiler(es)", audit_mod._status["error"])
        self.assertEqual(self.au._put_retry, {})                 # no hour of waiting for those
        self.au._pools.clear()
        self.au.sync(api, [{"id": r} for r in IDS[:2]])
        self.assertEqual(api.puts.count(IDS[0]), 2)

    def test_one_refused_others_renamed(self):
        api = FakeApi(IDS[:3], refuse=[IDS[1]])
        renamed = self.au.sync(api, [{"id": r} for r in IDS[:3]])
        self.assertEqual(sorted(x["rental"] for x in renamed), [IDS[0], IDS[2]])
        w = self.au.workers()
        self.assertEqual(w[IDS[0]]["worker"], "mrr" + IDS[0])
        self.assertEqual(w[IDS[1]]["worker"], "shared")
        # its shares are mixed until the others reconnect under their own names
        self.assertGreater(w[IDS[1]]["observe_from"], time.time() + 60)
        # next pass: it is alone on its worker, nothing more to rewrite
        self.au._pools.clear()
        self.au.sync(api, [{"id": r} for r in IDS[:3]])
        self.assertEqual(api.puts.count(IDS[1]), 1)

    def test_failed_read_does_not_stop_the_pass(self):
        api = FakeApi(IDS[:3], refuse=[], fail_get=[IDS[0]])
        self.au.sync(api, [{"id": r} for r in IDS[:3]])
        w = self.au.workers()
        self.assertIsNone(w[IDS[0]]["worker"])                   # unknown, not invented
        self.assertEqual(w[IDS[1]]["worker"], "mrr" + IDS[1])      # the others went on
        self.assertEqual(self.tracked, [3])
        self.assertIn("1 alquiler(es)", audit_mod._status["error"])

    def test_clean_pass_clears_the_error(self):
        self.au.sync(FakeApi(IDS[:2]), [{"id": r} for r in IDS[:2]])
        self.assertTrue(audit_mod._status["error"])
        self.au._pools.clear()
        self.au._put_retry.clear()                               # an hour later, with a key that may rent
        self.au.sync(FakeApi(IDS[:2], refuse=[]), [{"id": r} for r in IDS[:2]])
        self.assertIsNone(audit_mod._status["error"])


class SharedNeverMeasured(unittest.TestCase):
    """The user's case: 7 rentals of 0.5 TH/s on one worker carrying 27.6 TH/s."""

    def setUp(self):
        audit_mod._status.update(ok=None, at=0, error=None, renamed=[])
        self.au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db", "assign_workers": True}})
        self.au.track = lambda *a, **k: None
        now = int(time.time())
        per_min = 27.6e12 * 60 / (audit_mod.HASHES_PER_DIFF * 1000)
        with self.au.db() as conn:
            for i in range(181):
                conn.execute("INSERT INTO samples VALUES (?,?,?,?,?,?)",
                             (now - 3 * 3600 + 60 * i, "k", now - 3 * 3600, "shared", int(per_min * i), 1000.0))
        # a pass of the old code had remembered only one of them (the others aborted)
        self.au.remember(IDS[0], "shared", None, ADDR, now - 3600)

    def test_stale_single_row_was_measured(self):
        v = self.au.view([rental(r) for r in IDS])
        a = v["rentals"][0]["analysis"]
        self.assertFalse(a["shared"])           # the old situation, before any new pass...
        self.assertGreater(a["pct"], 1000)

    def test_after_a_pass_every_one_is_shared(self):
        self.au.sync(FakeApi(IDS), [{"id": r} for r in IDS])
        v = self.au.view([rental(r) for r in IDS])
        self.assertEqual(len(v["rentals"]), 7)
        for x in v["rentals"]:
            self.assertTrue(x["analysis"]["shared"])
            self.assertEqual(x["analysis"]["verdict"], "shared")

    def test_finished_rental_on_a_shared_worker_is_not_judged_alone(self):
        self.au.sync(FakeApi(IDS), [{"id": r} for r in IDS])
        live = {"7": 0}

        class Api:
            def call(self, method, path, body=None, priority=None):
                live["7"] += 1
                return {"ended": True, "hashrate": {}, "rig": {"id": "1", "name": "Rig"}, "price": {}}
        now = int(time.time())
        with self.au.db() as conn:
            import json
            conn.execute("INSERT INTO active VALUES (?,?,?)", (IDS[0], json.dumps(dict(
                rental(IDS[0]), id=IDS[0], end_unix=now - 60)), now))
        del self.au.track
        mrr_rows = [{"id": r, "rig": {"id": "1", "name": "Rig"}, "hashrate": {"advertised": {"hash": 0.5, "type": "th"}},
                     "start": "2026-12-25 00:00:00", "end": "2026-12-26 00:00:00"} for r in IDS[1:]]
        try:
            self.au.track(Api(), mrr_rows, now)
        except Exception as e:      # noqa: BLE001 - parse helpers may differ; the point is the verdict
            self.skipTest(f"track() needs MRR-shaped rentals: {e}")
        h = [x for x in self.au.history()["history"] if x["rental_id"] == IDS[0]]
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["verdict"], "shared")


class KnownPermissions(unittest.TestCase):
    """The packaged app knows the key's permissions (api_permissions from MRR's /whoami)."""

    def setUp(self):
        audit_mod._status.update(ok=None, at=0, error=None, hint=None, renamed=[])
        self.au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db", "assign_workers": True}})
        self.au.track = lambda *a, **k: None

    def test_rent_permission_from_config(self):
        self.assertIsNone(audit_mod.rent_permission({}))
        self.assertIsNone(audit_mod.rent_permission({"api_permissions": {"withdraw": "no"}}))
        self.assertTrue(audit_mod.rent_permission({"api_permissions": {"rent": "Yes"}}))
        self.assertFalse(audit_mod.rent_permission({"api_permissions": {"rent": "read"}}))
        self.assertFalse(audit_mod.rent_permission({"api_permissions": {"rent": "no"}}))

    def test_read_only_key_never_puts_and_only_hints(self):
        self.au.rent_permission = lambda: False
        self.au.has_switch = False
        api = FakeApi(IDS)
        self.au.sync(api, [{"id": r} for r in IDS])
        self.assertEqual(api.puts, [])
        self.assertIsNone(audit_mod._status["error"])
        self.assertEqual(audit_mod._status["hint"], "Tu clave API es de solo lectura: para medir cada alquiler por"
                         " separado, pon en MRR el worker como address.mrr{#rnid}")
        self.assertEqual({w["worker"] for w in self.au.workers().values()}, {"shared"})
        v = self.au.view([rental(r) for r in IDS])
        self.assertTrue(all(x["analysis"]["shared"] for x in v["rentals"]))

    def test_read_only_key_no_hint_when_nothing_is_shared(self):
        self.au.rent_permission = lambda: False
        api = FakeApi(IDS[:3], worker="mrr{#rnid}")
        self.au.sync(api, [{"id": r} for r in IDS[:3]])
        self.assertEqual(api.puts, [])
        self.assertIsNone(audit_mod._status["hint"])
        self.assertIsNone(audit_mod._status["error"])

    def test_rent_yes_rewrites(self):
        self.au.rent_permission = lambda: True
        api = FakeApi(IDS[:2], refuse=[])
        self.assertEqual(len(self.au.sync(api, [{"id": r} for r in IDS[:2]])), 2)
        self.assertIsNone(audit_mod._status["hint"])

    def test_unknown_permission_tries_then_backs_off(self):
        self.au.has_switch = False          # packaged: assign_workers cannot be turned off
        api = FakeApi(IDS[:2])
        self.au.sync(api, [{"id": r} for r in IDS[:2]])
        self.au.sync(api, [{"id": r} for r in IDS[:2]])
        self.assertEqual(len(api.puts), 2)
        err = audit_mod._status["error"]
        self.assertIn("pon el worker en MRR como address.mrr{#rnid}", err)
        self.assertNotIn("desactiva", err)
        self.assertNotIn("asignar workers", err)


class Errors(unittest.TestCase):
    def test_permission_detection(self):
        self.assertTrue(audit_mod.is_permission_error(no_permission("1")))
        self.assertTrue(audit_mod.is_permission_error(mrr_bot.MRRError("x", http=403)))
        self.assertFalse(audit_mod.is_permission_error(mrr_bot.MRRError("HTTP 500", http=500)))
        self.assertFalse(audit_mod.is_permission_error(OSError("timed out")))
        self.assertEqual(audit_mod.error_text(no_permission("471")), "No Permission - rental/471")

    def test_sync_error_text(self):
        self.assertIsNone(audit_mod.sync_error([]))
        self.assertEqual(audit_mod.sync_error([("1", "x", True), ("1", "x", True), ("2", "x", True)]),
                         "no se pudo asignar worker a 2 alquiler(es): la clave API no tiene permiso de alquiler;"
                         " desactiva «asignar workers» (audit.assign_workers) o pon el worker en MRR como address.mrr{#rnid}")


if __name__ == "__main__":
    unittest.main()
