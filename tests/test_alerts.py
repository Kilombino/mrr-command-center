"""Price alerts by Nostr DM (1.5.0): settings, the market filter, the anti-spam state,
the message, and the gift wrap a NIP-17 client would open.

Run: python3 -m unittest discover -s tests
Nothing here talks to a relay or to MRR: publishing is a fake that records the events.
"""
import json
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import alerts  # noqa: E402
import dashboard  # noqa: E402
import mrr_bot  # noqa: E402
import nostr  # noqa: E402

# NIP-19's own example key
NPUB = "npub180cvv07tjdrrgpa0j7j7tmnyl2yr6yr7l8j4s3evf6u64th6gkwsyjh6w6"
PK = "3bf0c63fcb93463407af97a5e5ee64fa883d107ef9e558472c4eb9aaaefa459d"
CTX = {"currency": "BTC", "fee_rate": 0.03, "unit": "Spamsuits", "units": mrr_bot.UNIT}


def rig(rid, sat_th_day, th=100.0, online=True, status="available", maxh=24, minh=3, unit="th", enabled=True):
    """A rig as MRR's /rig listing gives it, priced in BTC per `unit` per day."""
    per_unit = sat_th_day / 1e8 * mrr_bot.UNIT[unit]
    return {"id": rid, "name": f"rig {rid}", "online": online, "status": {"status": status},
            "maxhours": maxh, "minhours": minh,
            "price": {"type": unit, "BTC": {"price": f"{per_unit:.12f}", "enabled": enabled}},
            "hashrate": {"advertised": {"hash": th, "type": "th"}}, "rpi": 100}


class Settings(unittest.TestCase):
    def test_defaults_and_recipient(self):
        s = alerts.settings({})
        self.assertFalse(s["enabled"])
        self.assertTrue(s["with_fee"] and s["online_only"])
        self.assertIn("wss://relay.kilombino.com", s["relays"])
        self.assertEqual(s["recipient_hex"], "")
        self.assertEqual(alerts.settings({"price_alert": {"recipient": NPUB}})["recipient_hex"], PK)
        self.assertEqual(alerts.settings({"price_alert": {"recipient": "npub1nope"}})["recipient_hex"], "")

    def test_npub_roundtrip(self):
        self.assertEqual(nostr.npub(PK), NPUB)
        self.assertEqual(nostr.parse_pubkey(NPUB), PK)
        self.assertEqual(nostr.parse_pubkey("nostr:" + NPUB), PK)
        self.assertEqual(nostr.parse_pubkey(PK.upper()), PK)
        for bad in (NPUB[:-1] + "7", "nsec1abc", "xyz", "0" * 63 + "5", ""):
            with self.assertRaises(ValueError):
                nostr.parse_pubkey(bad)

    def test_clean(self):
        c = alerts.clean({"recipient": PK, "threshold": "2500", "with_fee": "false", "min_th": 10,
                          "relays": "wss://a.example\nwss://a.example/\n\nwss://b.example", "interval_min": "15",
                          "unknown": 1})
        self.assertEqual(c["recipient"], NPUB)          # stored as npub
        self.assertEqual(c["threshold"], 2500.0)
        self.assertFalse(c["with_fee"])
        self.assertEqual(c["relays"], ["wss://a.example", "wss://b.example"])
        self.assertEqual(c["interval_min"], 15)
        self.assertNotIn("unknown", c)
        for bad in ({"threshold": -1}, {"threshold": "x"}, {"relays": "https://a.example"}, {"relays": ""},
                    {"recipient": "npub1bad"}, {"interval_min": 0}):
            with self.assertRaises(ValueError):
                alerts.clean(bad)

    def test_ready(self):
        self.assertEqual(alerts.check_ready(alerts.settings({})), "falta tu npub")
        self.assertEqual(alerts.check_ready(alerts.settings({"price_alert": {"recipient": NPUB}})), "falta el umbral")
        self.assertEqual(alerts.check_ready(alerts.settings({"price_alert": {"recipient": NPUB, "threshold": 1}})), "")


class Market(unittest.TestCase):
    def offers(self, *rigs):
        return [alerts.offer(r, "BTC", 0.03, mrr_bot.UNIT) for r in rigs]

    def test_offer_units(self):
        o = alerts.offer(rig(7, 2000, unit="gh"), "BTC", 0.03, mrr_bot.UNIT)
        self.assertAlmostEqual(o["price"], 2000, places=3)
        self.assertAlmostEqual(o["price_fee"], 2060, places=3)
        self.assertEqual((o["id"], o["th"], o["maxh"], o["minh"]), ("7", 100.0, 24.0, 3.0))
        self.assertIsNone(alerts.offer(rig(8, 2000, enabled=False), "BTC", 0.03, mrr_bot.UNIT))
        self.assertIsNone(alerts.offer({"id": 9}, "BTC", 0.03, mrr_bot.UNIT))
        long = dict(rig(10, 2000), name="  Difficulty  is 16000 &amp; table operation of 110T without arbitrary changes  ")
        n = alerts.offer(long, "BTC", 0.03, mrr_bot.UNIT)["name"]
        self.assertEqual(len(n), 60)
        self.assertTrue(n.startswith("Difficulty is 16000 & table") and n.endswith("…"))

    def test_threshold_with_and_without_fee(self):
        s = alerts.settings({"price_alert": {"threshold": 2050}})
        self.assertEqual(alerts.matching(self.offers(rig(1, 2000)), s), [])         # 2060 with the fee
        s["with_fee"] = False
        self.assertEqual([o["id"] for o in alerts.matching(self.offers(rig(1, 2000)), s)], ["1"])

    def test_filters(self):
        s = alerts.settings({"price_alert": {"threshold": 5000}})
        offers = self.offers(rig(1, 1000), rig(2, 900, online=False), rig(3, 800, status="rented"),
                             rig(4, 700, th=5), rig(5, 600, maxh=4), rig(6, 500))
        self.assertEqual([o["id"] for o in alerts.matching(offers, s, blacklist=["6"])], ["5", "4", "1"])
        s["online_only"] = False
        self.assertIn("2", [o["id"] for o in alerts.matching(offers, s)])
        s.update(min_th=10, min_hours=6)
        self.assertEqual([o["id"] for o in alerts.matching(offers, s)], ["6", "2", "1"])
        s["favorites_only"] = True
        got = alerts.matching(offers, s, favorites=["1"])
        self.assertEqual([(o["id"], o["fav"]) for o in got], [("1", True)])


class AntiSpam(unittest.TestCase):
    def test_cross_stay_rearm_recross(self):
        a, b = {"id": "1", "price_fee": 100}, {"id": "2", "price_fee": 200}
        fresh, st = alerts.step({}, [a, b], 1000)
        self.assertEqual([o["id"] for o in fresh], ["1", "2"])                 # cross
        fresh, st = alerts.step(st, [a, b], 1300)
        self.assertEqual(fresh, [])                                           # stays below: quiet
        self.assertEqual(st["1"]["at"], 1000)
        fresh, st = alerts.step(st, [b], 1600)                                # 1 went up / left
        self.assertEqual((fresh, sorted(st)), ([], ["2"]))
        fresh, st = alerts.step(st, [a, b], 1900)                             # 1 crossed again
        self.assertEqual([o["id"] for o in fresh], ["1"])


class Message(unittest.TestCase):
    def test_text(self):
        s = alerts.settings({"price_alert": {"threshold": 2500}})
        o = {"id": "123", "name": "Big rig", "th": 1234.5, "price": 2000.0, "price_fee": 2060.0,
             "minh": 3.0, "maxh": 24.0, "fav": True}
        t = alerts.message([o], s, "Spamsuits", 0.03)
        self.assertTrue(t.startswith("Tienes un rig en MRR por debajo de tu umbral (2.500 Spamsuits/TH/día, con el 3 % de MRR):"))
        self.assertIn("⭐ Big rig", t)
        self.assertIn("2.060 Spamsuits/TH/día con el 3 % (2.000 sin él) · 1.234,5 TH/s · de 3 a 24 h", t)
        self.assertIn("https://www.miningrigrentals.com/rigs/123", t)
        t = alerts.message([o, dict(o, id="9", fav=False)], dict(s, with_fee=False), "sats", 0.03, more=4)
        self.assertTrue(t.startswith("Tienes 6 rigs en MRR por debajo de tu umbral (2.500 sats/TH/día, sin el 3 % de MRR):"))
        self.assertTrue(t.endswith("…y 4 más: míralos en el mercado del panel."))


class FakeRelays:
    def __init__(self, ok=True):
        self.events, self.urls, self.ok = [], [], ok

    def __call__(self, urls, ev):
        self.urls.append(list(urls))
        self.events.append(ev)
        return [(u, self.ok, "" if self.ok else "blocked") for u in urls]


class PriceAlertRuns(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, "price_alert.json")
        self.recv_sk = nostr.gen_sk()
        self.cfg = {"price_alert": {"enabled": True, "recipient": nostr.npub(nostr.pubkey(self.recv_sk)),
                                    "threshold": 2500, "relays": ["wss://r1.example", "wss://r2.example"]}}
        self.market = [rig(1, 2000), rig(2, 3000), rig(3, 2400)]
        self.relays = FakeRelays()

    def make(self, lookup=lambda pk, urls: ["wss://inbox.example", "wss://r1.example/"]):
        return alerts.PriceAlert(lambda: alerts.settings(self.cfg), lambda: (self.market, None),
                                 lambda: (["3"], []), lambda: CTX, path=self.path, log=lambda m: None,
                                 send=self.relays, lookup=lookup)

    def opened(self, ev):
        got = nostr.unwrap_dm(ev, self.recv_sk)
        self.assertIsNotNone(got)
        return got

    def test_sends_once_then_rearms_and_survives_restart(self):
        pa = self.make()
        r = pa.check(now=1000)
        self.assertEqual((r["below"], r["new"], r["ok"]), (2, 2, 3))
        self.assertEqual(self.relays.urls[0], ["wss://r1.example", "wss://r2.example", "wss://inbox.example"])
        sender, rumor = self.opened(self.relays.events[0])
        self.assertEqual(sender, nostr.pubkey(pa.key()))
        self.assertEqual(rumor["kind"], 14)
        self.assertEqual(rumor["tags"], [["p", nostr.pubkey(self.recv_sk)]])
        self.assertNotIn("sig", rumor)                                        # NIP-17: the rumor is unsigned
        self.assertIn("⭐ rig 3", rumor["content"])
        self.assertIn("rig 1", rumor["content"])
        self.assertEqual(pa.check(now=1300)["new"], 0)                        # stays below: nothing
        self.assertEqual(len(self.relays.events), 1)
        pa2 = self.make()                                                     # restart
        self.assertEqual(pa2.check(now=1600)["new"], 0)
        self.market[0] = rig(1, 2600)                                         # 1 goes up
        self.assertEqual(pa2.check(now=1900)["new"], 0)
        self.market[0] = rig(1, 2100)                                         # ...and crosses again
        r = pa2.check(now=2200)
        self.assertEqual((r["new"], r["rigs"]), (1, ["1"]))
        self.assertIn("rig 1", self.opened(self.relays.events[-1])[1]["content"])
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_failed_send_is_retried_and_failed_listing_does_not_rearm(self):
        self.relays.ok = False
        pa = self.make()
        r = pa.check(now=1000)
        self.assertEqual((r["new"], r["ok"]), (2, 0))
        self.assertIn("error", r)
        self.relays.ok = True
        self.assertEqual(pa.check(now=1300)["new"], 2)                        # tried again
        pa.get_market = lambda: (None, "HTTP 500")
        self.assertIn("skipped", pa.check(now=1600))
        pa.get_market = lambda: (self.market, None)
        self.assertEqual(pa.check(now=1900)["new"], 0)                        # not re-armed by the outage

    def test_off_and_not_ready(self):
        pa = self.make()
        pa.check(now=1000)
        self.cfg["price_alert"]["enabled"] = False
        self.assertEqual(pa.check(now=1300), {"skipped": "apagado"})
        self.assertEqual(pa.state["alerted"], {})                             # switched off: forgotten
        self.cfg["price_alert"].update(enabled=True, threshold=0)
        self.assertEqual(pa.check(now=1600), {"skipped": "falta el umbral"})

    def test_many_rigs_one_message(self):
        self.market = [rig(i, 1000 + i) for i in range(1, 15)]
        r = self.make().check(now=1000)
        self.assertEqual((r["new"], len(self.relays.events)), (14, 1))
        self.assertIn("…y 4 más", self.opened(self.relays.events[0])[1]["content"])

    def test_view_never_shows_the_key_and_test_message(self):
        pa = self.make()
        out = pa.test()
        self.assertEqual(out["ok"], 3)
        self.assertIn("Prueba del MRR Command Center", self.opened(self.relays.events[0])[1]["content"])
        v = json.dumps(pa.view())
        self.assertNotIn(pa.key(), v)
        self.assertIn(pa.npub(), v)
        old = pa.npub()
        self.assertNotEqual(pa.regenerate(), old)

    def test_inbox_lookup_failure_still_sends(self):
        def boom(pk, urls):
            raise OSError("no route")
        r = self.make(lookup=boom).check(now=1000)
        self.assertEqual(r["ok"], 2)
        self.assertEqual(self.relays.urls[0], ["wss://r1.example", "wss://r2.example"])


class TelegramChannel(unittest.TestCase):
    """1.6.5: the cheap-hashrate alerts also (or only) through the Telegram bot."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.sent = []
        self.cfg = {"price_alert": {"enabled": True, "threshold": 2500, "telegram": True},
                    "telegram": {"token": "123456:" + "A" * 35, "chat_id": "42"}}
        self.market = [rig(1, 2000), rig(2, 3000)]
        self.relays = FakeRelays()

    def make(self):
        return alerts.PriceAlert(lambda: alerts.settings(self.cfg), lambda: (self.market, None),
                                 lambda: ([], []), lambda: CTX, path=os.path.join(self.d, "pa.json"), log=lambda m: None,
                                 send=self.relays, lookup=lambda pk, urls: [],
                                 telegram=lambda text: (self.sent.append(text) or True, None))

    def test_telegram_only(self):
        self.assertEqual(alerts.check_ready(alerts.settings(self.cfg)), "")
        r = self.make().check(now=1000)
        self.assertEqual((r["new"], r["ok"]), (1, 1))
        self.assertEqual(self.relays.events, [])                 # no npub: nothing on Nostr
        self.assertIn("rig 1", self.sent[0])
        self.assertIn("2.500", self.sent[0])

    def test_both_channels(self):
        self.cfg["price_alert"].update(recipient=NPUB, relays=["wss://r1.example"])
        r = self.make().check(now=1000)
        self.assertEqual(r["ok"], 2)                              # 1 relay + Telegram
        self.assertEqual(len(self.relays.events), 1)
        self.assertEqual(len(self.sent), 1)

    def test_not_ready_without_bot(self):
        self.cfg["telegram"] = {"token": "", "chat_id": ""}
        self.assertEqual(alerts.check_ready(alerts.settings(self.cfg)), "falta tu npub o configurar el bot de Telegram")
        self.cfg["price_alert"]["telegram"] = False
        self.assertEqual(alerts.check_ready(alerts.settings(self.cfg)), "falta tu npub")

    def test_failed_telegram_is_retried(self):
        pa = self.make()
        pa._telegram = lambda text: (False, "HTTP 401")
        r = pa.check(now=1000)
        self.assertEqual(r["ok"], 0)
        pa._telegram = lambda text: (self.sent.append(text) or True, None)
        self.assertEqual(pa.check(now=1300)["new"], 1)

    def test_test_each_channel_on_its_own(self):
        # 1.6.8: Telegram box unticked and no npub saved: each channel can still be tested alone
        self.cfg["price_alert"].update(telegram=False, relays=["wss://r1.example"])
        pa = self.make()
        pa.test("telegram")
        self.assertEqual((len(self.sent), len(self.relays.events)), (1, 0))
        pa.test("nostr", NPUB)                                    # npub as typed, not saved
        self.assertEqual((len(self.sent), len(self.relays.events)), (1, 1))
        with self.assertRaises(ValueError):
            pa.test("nostr")                                      # nothing typed or saved
        self.cfg["telegram"] = {"token": "", "chat_id": ""}
        with self.assertRaises(ValueError):
            self.make().test("telegram")                          # no bot configured

    def test_set_telegram_validates_and_hides_token(self):
        import dashboard
        path = os.path.join(self.d, "config.json")
        with open(path, "w") as f:
            json.dump({"api_key": ""}, f)
        with mock.patch.object(mrr_bot, "CONFIG_PATH", path):
            with self.assertRaises(RuntimeError):
                dashboard.set_telegram("nope", "42")
            with self.assertRaises(RuntimeError):
                dashboard.set_telegram("123456:" + "B" * 35, "not a chat")
            dashboard.set_telegram("123456:" + "B" * 35, "-1001")
            dashboard.set_telegram("", "77")                       # empty token keeps the saved one
            with open(path) as f:
                tg = json.load(f)["telegram"]
            self.assertEqual(tg, {"token": "123456:" + "B" * 35, "chat_id": "77"})
            v = dashboard.telegram_view({"telegram": tg})
            self.assertEqual(v, {"configured": True, "chat_id": "77"})
            self.assertNotIn("BBBB", json.dumps(v))
            dashboard.set_telegram("", "")
            with open(path) as f:
                self.assertEqual(json.load(f)["telegram"], {"token": "", "chat_id": ""})


class Dashboard(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cfgp = os.path.join(self.d, "config.json")
        with open(self.cfgp, "w") as f:
            json.dump({"api_key": "k", "api_secret": "s", "price_alert": {"threshold": 10}}, f)
        self.p = mock.patch.object(mrr_bot, "CONFIG_PATH", self.cfgp)
        self.p.start()

    def tearDown(self):
        self.p.stop()

    def test_edit_alerts(self):
        with self.assertRaises(RuntimeError):
            dashboard.edit_alerts({"enabled": True})                          # no npub yet
        m = dashboard.edit_alerts({"recipient": PK, "enabled": True, "relays": "wss://x.example"})
        self.assertTrue(m["enabled"])
        with open(self.cfgp) as f:
            raw = json.load(f)
        self.assertEqual(raw["price_alert"], {"threshold": 10, "recipient": NPUB, "enabled": True,
                                              "relays": ["wss://x.example"]})
        self.assertEqual(stat.S_IMODE(os.stat(self.cfgp).st_mode), 0o600)
        self.assertEqual(raw["api_key"], "k")                                 # the rest untouched

    def test_edit_alerts_telegram_only(self):
        # Telegram ticked, no npub: refused until the bot is set up, then it turns on
        with self.assertRaises(RuntimeError):
            dashboard.edit_alerts({"telegram": True, "enabled": True})
        with open(self.cfgp) as f:
            raw = json.load(f)
        raw["telegram"] = {"token": "123456:" + "B" * 35, "chat_id": "77"}
        with open(self.cfgp, "w") as f:
            json.dump(raw, f)
        m = dashboard.edit_alerts({"telegram": True, "enabled": True})
        self.assertTrue(m["enabled"])
        self.assertEqual(m["recipient_hex"], "")
        with open(self.cfgp) as f:
            self.assertTrue(json.load(f)["price_alert"]["enabled"])

    def test_market_listing_is_shared(self):
        calls = []

        class Api:
            state = {}

            def rigs(self, algo, **kw):
                calls.append(algo)
                return [rig(1, 100)]
        dashboard._market_rigs.update(at=0, rigs=None, error=None)
        with mock.patch.object(dashboard, "mrr_api", lambda c: Api()), \
                mock.patch.object(mrr_bot, "save_state", lambda s: None), \
                mock.patch.object(dashboard, "cfg", lambda: {"algo": "blake2b"}):
            self.assertEqual(len(dashboard.market_rigs(300)[0]), 1)
            dashboard.market_rigs(300)
            dashboard.market_rigs(300, Api())
            self.assertEqual(len(calls), 1)                                   # one fetch for all three
        dashboard._market_rigs.update(at=0, rigs=None, error=None)


if __name__ == "__main__":
    unittest.main()


def rig2(rid, sat_th_day, rpi=100, region="EU", last30=None, th=100.0, maxh=24, minh=3, **kw):
    """rig() with the extra fields the 1.6.9 filters look at (RPI, region, last 30 min, price per hour)."""
    r = rig(rid, sat_th_day, th=th, maxh=maxh, minh=minh, **kw)
    r["region"] = region
    if rpi is None:
        r.pop("rpi")            # a new rig: no RPI yet
    else:
        r["rpi"] = rpi
    if last30 is not None:
        r["hashrate"]["last_30min"] = {"hash": last30, "type": "th"}
    r["price"]["BTC"]["hour"] = f"{sat_th_day / 1e8 * th / 24:.12f}"
    return r


class SharedFilters(unittest.TestCase):
    """1.6.9: the alerts take the filters of the automatic rentals; unset = no filter."""

    def ids(self, rigs, default_new=False, **over):
        if not default_new:
            over.setdefault("allow_new", True)      # keep the new rig in, to see each other filter
        s = alerts.settings({"price_alert": dict({"threshold": 5000}, **over)})
        return [o["id"] for o in alerts.matching([alerts.offer(r, "BTC", 0.03, mrr_bot.UNIT) for r in rigs], s)]

    def setUp(self):
        self.rigs = [rig2(1, 1000, rpi=99, region="EU", last30=100),
                     rig2(2, 1500, rpi=70, region="USA-East", last30=40, th=300),
                     rig2(3, 2000, rpi=None, region="EU", last30=100, maxh=6),
                     rig2(4, 2500, rpi=95, region="Asia", last30=95, minh=48, maxh=96)]

    def test_defaults_change_nothing(self):
        s = alerts.settings({})
        self.assertFalse(s["allow_new"])                                     # new rigs off by default
        self.assertEqual((s["rpi_min"], s["price_min"], s["hour_max"], s["th_max"], s["hours_max"], s["regions"]),
                         (0.0, 0.0, 0.0, 0.0, 0.0, []))
        self.assertEqual(self.ids(self.rigs, default_new=True), ["1", "2", "4"])       # only the new rig is left out

    def test_each_filter(self):
        self.assertEqual(self.ids(self.rigs, rpi_min=90, allow_new=True), ["1", "3", "4"])  # new rig kept (allow_new)
        self.assertEqual(self.ids(self.rigs, rpi_min=90, allow_new=False), ["1", "4"])
        self.assertEqual(self.ids(self.rigs, allow_new=False), ["1", "2", "4"])
        self.assertEqual(self.ids(self.rigs, price_min=1500 * 1.03), ["2", "3", "4"])  # same basis as the threshold
        self.assertEqual(self.ids(self.rigs, price_min=1600, with_fee=False), ["3", "4"])
        self.assertEqual(self.ids(self.rigs, th_max=200), ["1", "3", "4"])
        self.assertEqual(self.ids(self.rigs, min_th=200), ["2"])
        self.assertEqual(self.ids(self.rigs, perf30_min_pct=90), ["1", "3", "4"])
        self.assertEqual(self.ids(self.rigs, regions=["EU", "Asia"]), ["1", "3", "4"])
        # per hour with the fee: 1 ≈ 4292, 2 ≈ 19312, 3 ≈ 8583, 4 ≈ 10729
        self.assertEqual(self.ids(self.rigs, hour_max=9000), ["1", "3"])
        self.assertEqual(self.ids(self.rigs, hour_max=15000), ["1", "3", "4"])
        # how long you would rent: the rig's [min, max] must meet [min_hours, hours_max]
        self.assertEqual(self.ids(self.rigs, min_hours=12), ["1", "2", "4"])
        self.assertEqual(self.ids(self.rigs, hours_max=24), ["1", "2", "3"])
        self.assertEqual(self.ids(self.rigs, min_hours=12, hours_max=24), ["1", "2"])

    def test_clean(self):
        c = alerts.clean({"rpi_min": "90", "price_min": "", "hour_max": 0, "th_max": "250", "hours_max": "12",
                          "last24_min_pct": "80", "perf24_min_pct": 95, "perf30_min_pct": "",
                          "allow_new": "false", "regions": ["EU", "EU", "Asia"]})
        self.assertEqual((c["rpi_min"], c["price_min"], c["th_max"], c["hours_max"], c["last24_min_pct"]),
                         (90.0, 0.0, 250.0, 12.0, 80.0))
        self.assertFalse(c["allow_new"])
        self.assertEqual(c["regions"], ["EU", "Asia"])
        for bad in ({"perf24_min_pct": 201}, {"rpi_min": -1}, {"th_max": "x"}, {"min_th": 300, "th_max": 200},
                    {"min_hours": 24, "hours_max": 12}, {"price_min": 3000, "threshold": 2000}):
            with self.assertRaises(ValueError):
                alerts.clean(bad)

    def test_message_shows_rpi(self):
        s = alerts.settings({"price_alert": {"threshold": 2500}})
        o = dict(alerts.offer(self.rigs[0], "BTC", 0.03, mrr_bot.UNIT), fav=False)
        self.assertIn(" · RPI 99", alerts.message([o], s, "Spamsuits", 0.03))


class GraphFilters(unittest.TestCase):
    """1.6.9: last 24 h filters look MRR's graph up only for rigs about to be announced."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cfg = {"price_alert": {"enabled": True, "threshold": 2500, "telegram": True, "last24_min_pct": 80},
                    "telegram": {"token": "123456:" + "A" * 35, "chat_id": "42"}}
        self.sent, self.asked = [], []
        self.graphs = {"1": [100, 95, 90], "2": [100, 50, 100], "3": [None, 99, 100]}
        self.market = [rig2(1, 1000), rig2(2, 1100), rig2(3, 1200)]

    def make(self, graph=True):
        def g(rid):
            self.asked.append(rid)
            return {"th": self.graphs.get(rid, [])}
        return alerts.PriceAlert(lambda: alerts.settings(self.cfg), lambda: (self.market, None),
                                 lambda: ([], []), lambda: CTX, path=os.path.join(self.d, "pa.json"), log=lambda m: None,
                                 send=FakeRelays(), lookup=lambda pk, urls: [],
                                 telegram=lambda text: (self.sent.append(text) or True, None), graph=g if graph else None)

    def test_worst_stretch_and_no_second_lookup(self):
        pa = self.make()
        r = pa.check(now=1000)
        self.assertEqual(sorted(r["rigs"]), ["1", "3"])                       # rig 2 fell to 50 %
        self.assertEqual(self.asked, ["1", "2", "3"])
        self.asked.clear()
        self.assertEqual(pa.check(now=1300)["new"], 0)
        self.assertEqual(self.asked, ["2"])                                   # announced ones are not looked up again
        self.cfg["price_alert"].update(last24_min_pct=0, perf24_min_pct=97)   # average: 1 = 95 %, 3 = 99.5 %
        self.asked.clear()
        pa2 = self.make()
        pa2.state["alerted"] = {}
        self.assertEqual(pa2.check(now=1600)["rigs"], ["3"])

    def test_lookup_cap_and_no_graph(self):
        self.market = [rig2(i, 1000 + i) for i in range(1, 13)]
        self.graphs = {str(i): [100] for i in range(1, 13)}
        pa = self.make()
        r = pa.check(now=1000)
        self.assertEqual((r["new"], r["waiting"]), (alerts.GRAPH_LOOKUPS, 12 - alerts.GRAPH_LOOKUPS))
        self.assertEqual(pa.check(now=1300)["new"], 12 - alerts.GRAPH_LOOKUPS)   # the rest on the next check
        r = self.make(graph=False)
        r.state["alerted"] = {}
        out = r.check(now=1600)
        self.assertEqual((out["new"], out["waiting"]), (0, 12))                # never announced unchecked
