"""Expected earnings from a mempool API (1.7.0): the formula, the API reads and their cache,
per-rental estimates against the cost, and the saved mempool URL."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import dashboard  # noqa: E402
import earnings as earn  # noqa: E402
import mrr_bot  # noqa: E402

DIFF = 6034278967.342451
API = {
    "/api/v1/mining/hashrate/3d": {"hashrates": [], "currentHashrate": 42163973626500700, "currentDifficulty": DIFF},
    "/api/v1/mining/reward-stats/144": {"startBlock": 985801, "endBlock": 985944, "totalReward": "45024315322",
                                        "totalFee": "24315322", "totalTx": "23776"},
    "/api/blocks/tip/height": 985944,
}


def fake_get(calls=None, base="https://mempool.example.com"):
    def get(url, timeout=15):
        if calls is not None:
            calls.append(url)
        path = url[len(base):] if url.startswith(base) else url
        if path not in API:
            raise OSError("404 " + url)
        return API[path]
    return get


class FormulaTests(unittest.TestCase):
    def test_sats_per_th_day(self):
        # 1 TH/s for a day is 8.64e16 hashes; a block takes DIFF x 2^32 on average
        reward = 45024315322 / 144
        spd = earn.sats_per_th_day(DIFF, reward)
        self.assertAlmostEqual(spd, 8.64e16 / (DIFF * 2 ** 32) * reward, places=3)
        self.assertAlmostEqual(spd, 1042349, delta=1)
        # the whole network earns the whole day's rewards: H x spd = blocks a day x reward
        net_th = DIFF * 2 ** 32 / 600 / 1e12
        self.assertAlmostEqual(net_th * spd, 144 * reward, delta=1)
        for bad in ((0, reward), (DIFF, 0), (None, reward), (-1, reward)):
            self.assertIsNone(earn.sats_per_th_day(*bad))

    def test_expected_and_rental(self):
        self.assertEqual(earn.expected_sats(10, 24, 1000), 10000)
        self.assertEqual(earn.expected_sats(10, 3, 1000), 1250)
        self.assertEqual(earn.expected_sats(0, 3, 1000), 0)
        self.assertEqual(earn.expected_sats(10, 3, None), 0)
        # 10 TH/s for 3 h, paid 0.00001 coin + 3 % fee, 1 coin = 350 BTC (alt_rate)
        r = earn.rental(10, 3, "0.00001", 0.03, 350, 1000000)
        self.assertEqual(r["expected_sats"], 1250000)
        self.assertEqual(r["cost_sats"], round(0.00001 * 1.03 * 350 * 1e8))
        self.assertAlmostEqual(r["ratio"], 1250000 / (0.00001 * 1.03 * 350 * 1e8))
        r = earn.rental(10, 3, "0.00001", 0.03, None, 1000000)     # no second unit: no comparison
        self.assertEqual((r["cost_sats"], r["ratio"]), (None, None))


class FetchTests(unittest.TestCase):
    def test_fetch(self):
        d = earn.fetch("https://mempool.example.com", fake_get())
        self.assertEqual((d["height"], d["blocks"], d["reward_avg"], d["fees_avg"]), (985944, 144, 312668856, 168856))
        self.assertAlmostEqual(d["sats_per_th_day"], earn.sats_per_th_day(DIFF, 45024315322 / 144))
        self.assertAlmostEqual(d["network_hashrate"], 4.21639736265007e16, delta=1e3)

    def test_tip_height_optional(self):
        api = dict(API)
        del api["/api/blocks/tip/height"]
        with mock.patch.dict(API, clear=True):
            API.update(api)
            self.assertEqual(earn.fetch("https://mempool.example.com", fake_get())["height"], 985944)

    def test_missing_difficulty_is_an_error(self):
        with mock.patch.dict(API, {"/api/v1/mining/hashrate/3d": {"currentDifficulty": 0}}):
            with self.assertRaises(ValueError):
                earn.fetch("https://mempool.example.com", fake_get())

    def test_cache_and_url_change(self):
        calls = []
        e = earn.Earnings(get=fake_get(calls), ttl=900)
        c = {"earnings": {"mempool_url": "https://mempool.example.com/"}}
        v = e.view(c, now=1000)
        self.assertEqual(v["mempool_url"], "https://mempool.example.com")
        self.assertGreater(v["network"]["sats_per_th_day"], 0)
        n = len(calls)
        e.view(c, now=1500)                       # within 15 min: no new reads
        self.assertEqual(len(calls), n)
        e.view(c, now=1000 + 901)                 # stale: read again
        self.assertEqual(len(calls), 2 * n)
        v = e.view({"earnings": {"mempool_url": "https://other.example.com"}}, now=2000)
        self.assertIsNone(v["network"])            # another API that does not answer: no old figures under its name
        self.assertTrue(v["error"])
        self.assertEqual(e.view({"earnings": {"enabled": False}}), {"enabled": False,
                                                                    "mempool_url": earn.DEFAULT_URL})

    def test_failure_keeps_last_figures(self):
        e = earn.Earnings(get=fake_get(), ttl=900)
        c = {"earnings": {"mempool_url": "https://mempool.example.com"}}
        e.view(c, now=1000)
        e.get = lambda url, timeout=15: (_ for _ in ()).throw(OSError("down"))
        v = e.view(c, now=3000)
        self.assertEqual(v["error"], "down")
        self.assertIsNotNone(v["network"])

    def test_default_url_and_clean(self):
        self.assertEqual(earn.settings({})["mempool_url"], "https://mempool.kilombino.com")
        self.assertEqual(earn.clean_url(""), earn.DEFAULT_URL)
        self.assertEqual(earn.clean_url(" https://m.example.com/ "), "https://m.example.com")
        for bad in ("ftp://x", "mempool.example.com", "https://a b"):
            with self.assertRaises(ValueError):
                earn.clean_url(bad)


class DashboardEarningsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        with open(self.path, "w") as f:
            json.dump({"dashboard_password": "x", "fee_rate": 0.03}, f)
        self.p = mock.patch.object(mrr_bot, "CONFIG_PATH", self.path)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_set_earnings(self):
        with mock.patch.object(dashboard, "EARN", earn.Earnings(get=fake_get(base="https://m.example.com"))):
            dashboard.set_earnings({"mempool_url": "https://m.example.com/"})
            with open(self.path) as f:
                self.assertEqual(json.load(f)["earnings"]["mempool_url"], "https://m.example.com")
            with self.assertRaises(ValueError):
                dashboard.set_earnings({"mempool_url": "javascript:alert(1)"})

    def test_rental_estimates(self):
        e = earn.Earnings(get=fake_get())
        e.refresh("https://mempool.example.com")
        rows = [{"id": 1, "advertised_th": 10.0, "length_h": 3, "analysis": {"delivered_th": 9.0}},
                {"id": 2, "advertised_th": 5.0, "length_h": 24, "analysis": None}]
        mrr = {"rentals": [{"id": 1, "paid": "0.00001", "length_h": 3}, {"id": 2, "paid": "0.0001", "length_h": 24}]}
        with mock.patch.object(dashboard, "earnings_view", lambda c: {"network": e.data}), \
                mock.patch.object(dashboard, "alt_rate", lambda: (350.0, None)), \
                mock.patch.object(dashboard, "mrr_overview", lambda force=False: (mrr, None)):
            est = dashboard.rental_estimates(rows, {"fee_rate": 0.03})
        spd = e.data["sats_per_th_day"]
        self.assertEqual(est["1"]["basis"], "measured")
        self.assertEqual(est["1"]["expected_sats"], round(9.0 * spd * 3 / 24))
        self.assertEqual(est["1"]["cost_sats"], round(0.00001 * 1.03 * 350 * 1e8))
        self.assertEqual(est["2"]["basis"], "advertised")
        self.assertEqual(est["2"]["expected_sats"], round(5.0 * spd))
        with mock.patch.object(dashboard, "earnings_view", lambda c: {"network": None}):
            self.assertEqual(dashboard.rental_estimates(rows, {}), {})


if __name__ == "__main__":
    unittest.main()


class DifficultyUnitTests(unittest.TestCase):
    """Some mempool builds (the Umbrel app) report currentDifficulty in hashes per block,
    2^32 times the difficulty-1 value; the estimate must not drop to 0 sats a day."""

    def umbrel_get(self, with_blocks):
        api = dict(API)
        api["/api/v1/mining/hashrate/3d"] = {"hashrates": [], "currentHashrate": 42163973626500700,
                                             "currentDifficulty": DIFF * 2 ** 32}
        if with_blocks:
            api["/api/v1/blocks"] = [{"height": 985944, "bits": 0x1900b636}]
        base = "https://mempool.example.com"
        return lambda url, timeout=15: api[url[len(base):]] if url[len(base):] in api else (_ for _ in ()).throw(OSError(url))

    def test_bits(self):
        self.assertAlmostEqual(earn.difficulty_from_bits(0x1900b636) / DIFF, 1, places=4)

    def test_from_tip_bits(self):
        d = earn.fetch("https://mempool.example.com", get=self.umbrel_get(True))
        self.assertAlmostEqual(d["difficulty"] / DIFF, 1, places=4)
        self.assertGreater(d["sats_per_th_day"], 1e5)

    def test_fallback_in_hashes(self):
        d = earn.fetch("https://mempool.example.com", get=self.umbrel_get(False))
        self.assertAlmostEqual(d["difficulty"] / DIFF, 1, places=6)

    def test_fallback_in_diff1_kept(self):
        d = earn.fetch("https://mempool.example.com", get=fake_get())
        self.assertAlmostEqual(d["difficulty"], DIFF)
