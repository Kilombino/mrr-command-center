"""The read-only TideHash box (1.7.1): parsing, refresh pace, quiet errors, switch.

Run: python3 -m unittest discover -s tests
Answers are shaped like TideHash's public API (/api/pricing, /api/stats, /api/orderbook);
the numbers are made up. No network.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import ratelimit  # noqa: E402
import tidehash  # noqa: E402

PRICING = {"btc_usd": 50000.0, "min_bid_usd_th_day": 1.25, "min_order_usd": 10, "orders_open": True,
           "updated_at": "2026-12-14T15:00:00Z", "pay_methods": ["BTC"]}
STATS = {"hashrate_ths": 700.0, "capacity_ths": 800.0, "allocated_ths": 690.0, "available_ths": 10.0,
         "connected_miners": 50}
BOOK = {"base_price_usd_th_day": 1.25, "available_ths": 10.0, "capacity_ths": 800.0,
        "bids": [{"price_usd_th_day": 1.3, "speed_ths": 100, "current_ths": 99.5, "remaining_th_days": 50,
                  "eta_hours": 12, "state": "running"},
                 {"price_usd_th_day": 1.5, "speed_ths": 10, "current_ths": 10.1, "remaining_th_days": 5,
                  "eta_hours": 12, "state": "running"},
                 {"price_usd_th_day": "x"}]}


class Clock:
    t = 1000.0

    def __call__(self):
        return self.t


def fake(answers, asked):
    def get(url):
        asked.append(url)
        a = answers[url.rsplit("/", 1)[1]]
        if isinstance(a, Exception):
            raise a
        return a
    return get


def make(cfg=None, answers=None, clock=None):
    asked = []
    lim = ratelimit.Limiter(per_min=60, waits={"high": 0, "normal": 0, "low": 0})
    answers = answers if answers is not None else {"pricing": PRICING, "stats": STATS, "orderbook": BOOK}
    t = tidehash.TideHash(lambda: cfg or {}, get=fake(answers, asked), clock=clock or Clock(), limiter=lim)
    return t, asked, answers


class TideHashTests(unittest.TestCase):
    def test_parse(self):
        d = tidehash.parse(PRICING, STATS, BOOK)
        self.assertEqual(d["min_bid_usd_th_day"], 1.25)
        self.assertAlmostEqual(d["min_bid_btc_th_day"], 1.25 / 50000)
        self.assertTrue(d["orders_open"])
        self.assertEqual((d["available_ths"], d["capacity_ths"]), (10.0, 800.0))
        self.assertEqual([b["price_usd_th_day"] for b in d["bids"]], [1.5, 1.3])   # highest first, junk dropped
        self.assertAlmostEqual(d["bids"][0]["price_btc_th_day"], 1.5 / 50000)

    def test_reads_at_most_every_refresh(self):
        clock = Clock()
        t, asked, _ = make(clock=clock)
        v = t.view()
        self.assertTrue(v["enabled"])
        self.assertEqual(len(asked), 3)
        t.view()
        t.view(force=True)                        # the button: still >= 60 s apart
        self.assertEqual(len(asked), 3)
        clock.t += 61
        t.view(force=True)
        self.assertEqual(len(asked), 6)
        clock.t += 61
        t.view()                                  # 122 s < refresh_s 180
        self.assertEqual(len(asked), 6)
        self.assertTrue(asked[0].startswith("https://tidehash.com/api/"))

    def test_errors_are_quiet_and_keep_the_last_reading(self):
        clock = Clock()
        t, asked, answers = make(clock=clock)
        t.view()
        answers["pricing"] = RuntimeError("HTTP 502")
        answers["stats"] = RuntimeError("timeout")
        answers["orderbook"] = RuntimeError("timeout")
        clock.t += 200
        v = t.view()
        self.assertEqual(v["data"]["min_bid_usd_th_day"], 1.25)   # last good kept
        self.assertIn("502", v["error"])
        answers["orderbook"] = dict(BOOK, bids=[])                 # one endpoint back, the others still down
        clock.t += 200
        v = t.view()
        self.assertEqual(v["data"]["bids"], [])
        self.assertTrue(v["data"]["orders_open"])                  # pricing from the last good answer

    def test_never_answering_gives_no_data_and_no_exception(self):
        t, asked, answers = make(answers={k: RuntimeError("down") for k in ("pricing", "stats", "orderbook")})
        v = t.view()
        self.assertIsNone(v["data"])
        self.assertTrue(v["error"])

    def test_switch_off(self):
        t, asked, _ = make(cfg={"tidehash": {"enabled": False}})
        self.assertEqual(t.view(), {"enabled": False})
        self.assertEqual(asked, [])

    def test_its_own_budget(self):
        t, asked, _ = make()
        t.limiter = ratelimit.Limiter(per_min=2, waits={"high": 0, "normal": 0, "low": 0})
        v = t.view()                              # low share of 2/min = 1 call: the rest is skipped
        self.assertEqual(len(asked), 1)
        self.assertTrue(v["error"])


if __name__ == "__main__":
    unittest.main()
