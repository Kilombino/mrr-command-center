"""The MRR API budget (ratelimit.py) and the calls it saved (1.7.1).

Run: python3 -m unittest discover -s tests
No network: MRR is a fake that counts what it is asked. Ids and names are made up.
"""
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ratelimit  # noqa: E402
import mrr_bot  # noqa: E402
import audit  # noqa: E402
import dashboard  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def limiter(per_min=10, **kw):
    c = Clock()
    return ratelimit.Limiter(per_min=per_min, clock=c, sleep=c.sleep, wall=c, **kw), c


class LimiterTests(unittest.TestCase):
    def test_priorities_have_their_own_ceiling(self):
        lim, c = limiter(10, waits={"high": 0, "normal": 0, "low": 0})
        # low may use 45 % of the minute, then it is refused while high still goes
        for _ in range(4):
            lim.acquire("low")
        with self.assertRaises(ratelimit.RateLimited):
            lim.acquire("low")
        for _ in range(6):
            lim.acquire("high")
        with self.assertRaises(ratelimit.RateLimited):
            lim.acquire("high")

    def test_waits_for_the_window_instead_of_failing(self):
        lim, c = limiter(10, waits={"high": 70, "normal": 70, "low": 0})
        for _ in range(10):
            lim.acquire("high")
        t0 = c.t
        lim.acquire("high")                     # the oldest slot has to age out first
        self.assertGreaterEqual(c.t - t0, 59.9)
        self.assertLessEqual(c.t - t0, 60.1)

    def test_backs_off_a_minute_when_mrr_says_slow_down(self):
        lim, c = limiter(10, waits={"high": 5, "normal": 5, "low": 5})
        lim.limited()
        with self.assertRaises(ratelimit.RateLimited):
            lim.acquire("high")
        c.t += 61
        lim.acquire("high")

    def test_measure_only_never_blocks(self):
        lim, c = limiter(2, enforce=False)
        for _ in range(20):
            lim.acquire("low", "GET /rig/{id}/graph")
        lim.limited()
        lim.acquire("low")

    def test_classify_and_keys(self):
        self.assertEqual(ratelimit.classify("PUT", "/rental"), "high")
        self.assertEqual(ratelimit.classify("GET", "/rental"), "high")
        self.assertEqual(ratelimit.classify("GET", "/rig"), "normal")
        self.assertEqual(ratelimit.classify("GET", "/account/balance"), "normal")
        self.assertEqual(ratelimit.classify("GET", "/rig/123/graph"), "low")
        self.assertEqual(ratelimit.classify("GET", "/rig/1;2;3"), "low")
        self.assertEqual(ratelimit.classify("GET", "/account/transactions"), "low")
        self.assertEqual(ratelimit.endpoint_key("GET", "/rental/42/pool"), "GET /rental/{id}/pool")
        self.assertEqual(ratelimit.endpoint_key("GET", "/rig/1;2;3"), "GET /rig/{ids}")
        self.assertTrue(ratelimit.is_limit_error(RuntimeError(
            'MRR error on GET /rig: {"message": "API Limit Reached. Please slow down."}')))

    def test_stats_count_per_kind(self):
        lim, c = limiter(60)
        lim.acquire("normal"); lim.note("GET /rig", "normal", "ok")
        lim.acquire("low"); lim.note("GET /rig/{id}/graph", "low", "limited")
        s = lim.stats(10)
        self.assertEqual(s["calls"], 2)
        self.assertEqual(s["limited"], 1)
        self.assertEqual({e["key"] for e in s["endpoints"]}, {"GET /rig", "GET /rig/{id}/graph"})


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.lim, self.clock = limiter(60)
        self.p = mock.patch.object(mrr_bot, "LIMITER", self.lim)
        self.p.start()
        self.tmp = tempfile.TemporaryDirectory()
        self.lp = mock.patch.object(mrr_bot, "LOCK_PATH", os.path.join(self.tmp.name, "lock"))
        self.lp.start()

    def tearDown(self):
        self.p.stop()
        self.lp.stop()
        self.tmp.cleanup()

    def api(self, answer):
        a = mrr_bot.MRR({"api_key": "k", "api_secret": "s"}, {})
        a._call = answer
        return a

    def test_a_limit_answer_pauses_everything(self):
        def boom(*a):
            raise RuntimeError('MRR error on GET /rig: {"message": "API Limit Reached. Please slow down."}')
        with self.assertRaises(RuntimeError):
            self.api(boom).call("GET", "/rig")
        self.assertGreater(self.lim.paused_until, self.clock.t)
        self.assertEqual(self.lim.stats()["limited"], 1)

    def test_listing_stops_past_the_price_that_matters(self):
        asked = []

        def page(method, endpoint, params=None, body=None):
            asked.append(params["offset"])
            base = params["offset"]
            return {"records": [{"id": base + i, "price": {"type": "th", "BTC": {"price": str((base + i) * 1e-7)}}}
                                for i in range(100)]}
        rigs = self.api(page).rigs("blake2b", pages=4, stop_price=150e-7)
        self.assertEqual(asked, [0, 100])         # page 2 ends at 199e-7 > 150e-7: no page 3
        self.assertEqual(len(rigs), 200)
        asked.clear()
        self.api(page).rigs("blake2b", pages=4)
        self.assertEqual(asked, [0, 100, 200, 300])


class DashboardTests(unittest.TestCase):
    def setUp(self):
        dashboard._market_rigs.update(at=0, rigs=None, error=None)
        dashboard._slow.clear()

    def tearDown(self):
        dashboard._market_rigs.update(at=0, rigs=None, error=None)
        dashboard._slow.clear()

    def test_market_refresh_replaces_and_a_failure_is_marked_stale(self):
        listing = {"rigs": [{"id": 1}, {"id": 2}], "fail": False}
        calls = []

        class Api:
            state = {}

            def rigs(self, algo, **kw):
                calls.append(1)
                if listing["fail"]:
                    raise RuntimeError("API Limit Reached")
                return list(listing["rigs"])

            def algo_stats(self, algo):
                return {"stats": {"prices": {"last_10": {"amount": "0.00002"}}}}

        c = {"algo": "blake2b", "currency": "BTC"}
        with mock.patch.object(dashboard, "mrr_api", lambda c: Api()), \
                mock.patch.object(mrr_bot, "save_state", lambda s: None), \
                mock.patch.object(dashboard, "cfg", lambda: c):
            self.assertEqual(len(dashboard.market_rigs(30)[0]), 2)
            listing["rigs"] = [{"id": 2}]                     # rig 1 was rented meanwhile
            self.assertEqual(len(dashboard.market_rigs(30)[0]), 2)       # within the cache
            dashboard._market_rigs["at"] -= dashboard.MARKET_FORCE_MIN + 1
            rigs, err = dashboard.market_rigs(dashboard.MARKET_FORCE_MIN, stale_ok=True)   # the button
            self.assertEqual([r["id"] for r in rigs], [2])               # replaced, not merged
            self.assertIsNone(err)
            listing["fail"] = True
            dashboard._market_rigs["at"] -= 60
            rigs, err = dashboard.market_rigs(dashboard.MARKET_FORCE_MIN, stale_ok=True)
            self.assertEqual([r["id"] for r in rigs], [2])               # the card: last good + error
            self.assertIn("Limit", err)
            rigs, err = dashboard.market_rigs(dashboard.MARKET_FORCE_MIN)
            self.assertIsNone(rigs)                                      # automatic rentals: nothing stale
            self.assertIn("Limit", err)

    def test_overview_does_not_read_each_rental_again(self):
        rental = {"id": 7, "start": "2026-12-14 10:00:00 UTC", "end": "2026-12-14 20:00:00 UTC", "length": 10,
                  "ended": False, "was_refunded": False,
                  "rig": {"id": 9, "name": "rig", "region": "eu", "rpi": 99, "maxhours": 24, "extensions": True,
                          "status": {"online": True}},
                  "hashrate": {"advertised": {"hash": 10, "type": "th", "nice": "10 TH/s"},
                               "average": {"hash": 9, "type": "th", "nice": "9 TH/s", "percent": 90}},
                  "price": {"paid": "0.001", "currency": "BTC"}}
        asked = []

        class Api:
            state = {}

            def balance(self, cur):
                asked.append("balance")
                return 0.5, 0.0

            def algo_stats(self, algo):
                asked.append("algos")
                return {"stats": {"prices": {"last_10": {"amount": "1"}, "lowest": {"amount": "1"},
                                             "last": {"amount": "1"}},
                                  "available": {"rigs": 1, "hash": {"nice": "1"}},
                                  "rented": {"rigs": 1, "hash": {"nice": "1"}}}}

            def active_rentals(self):
                asked.append("rentals")
                return [rental]

            def rental(self, rid):
                asked.append("rental")
                return rental

        c = {"algo": "blake2b", "currency": "BTC", "fee_rate": 0.03}
        with mock.patch.object(dashboard, "mrr_api", lambda c: Api()), \
                mock.patch.object(mrr_bot, "save_state", lambda s: None), \
                mock.patch.object(dashboard, "rig_prices", lambda ids, c: {}), \
                mock.patch.object(dashboard, "cfg", lambda: c):
            data, err = dashboard.mrr_overview(force=True)
            self.assertIsNone(err)
            self.assertEqual(data["rentals"][0]["id"], 7)
            data, err = dashboard.mrr_overview(force=True)
        self.assertNotIn("rental", asked)                          # no /rental/<id> per rental
        self.assertEqual(asked.count("algos"), 1)                  # cached between overviews
        self.assertEqual(asked.count("balance"), 2)                # force (after a rent) reads it again


class PoolCacheTests(unittest.TestCase):
    def test_known_pools_are_not_read_every_pass(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        a = audit.Audit(tmp.name, {"audit": {"db": os.path.join(tmp.name, "a.db"), "assign_workers": False}})
        asked = []

        class Api:
            def call(self, method, endpoint, params=None, body=None):
                asked.append(endpoint)
                rid = endpoint.split("/")[2]
                return {"pools": [{"priority": 0, "user": f"addr.mrr{rid}", "host": "h", "port": 1}]}

        rentals = [{"id": 1, "rig": {"id": 5, "name": "x"}, "hashrate": {"advertised": {"hash": 1, "type": "th"}},
                    "start": "2026-12-14 10:00:00 UTC", "end": "2026-12-14 20:00:00 UTC"}]
        a.sync(Api(), rentals)
        a.sync(Api(), rentals)
        self.assertEqual(asked, ["/rental/1/pool"])
        a._pools["1"] = (time.time() - 10_000, a._pools["1"][1])
        a.sync(Api(), rentals + [dict(rentals[0], id=2)])
        self.assertEqual(asked, ["/rental/1/pool", "/rental/1/pool", "/rental/2/pool"])


if __name__ == "__main__":
    unittest.main()
