"""Automatic rentals (1.6.5): filters, limits and the safety fences. MRR is always mocked:
nothing here talks to MRR or spends anything.

Run: python3 -m unittest discover -s tests
"""
import json
import os
import stat
import sys
import tempfile
import unittest
import threading
import time
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import autorent  # noqa: E402
import dashboard  # noqa: E402
import mrr_bot  # noqa: E402

CTX = {"currency": "BTC", "fee_rate": 0.03, "unit": "Spamsuits", "units": mrr_bot.UNIT}


def rig(rid, sat_th_day, th=10.0, rpi=95, region="eu", minh=2, maxh=24, perf30=1.0, status="available",
        online=True):
    """A rig as MRR's /rig listing gives it (BTC per TH per day; "hour" = BTC per hour, no fee)."""
    per_day = sat_th_day / 1e8
    return {"id": rid, "name": f"rig {rid}", "online": online, "status": {"status": status}, "region": region,
            "rpi": rpi, "minhours": minh, "maxhours": maxh,
            "price": {"type": "th", "BTC": {"price": f"{per_day:.12f}", "hour": f"{per_day * th / 24:.12f}",
                                            "enabled": True}},
            "hashrate": {"advertised": {"hash": th, "type": "th"},
                         "last_30min": {"hash": th * perf30, "type": "th"}}}


def S(**kw):
    s = dict(autorent.DEFAULTS, price_max=3000, hours_max=6, daily_budget=100000, max_per_rental=20000)
    s.update(kw)
    return s


class Evaluate(unittest.TestCase):
    def test_price_then_rpi_and_ranges(self):
        rigs = [rig(1, 2900, rpi=80), rig(2, 2500, rpi=90), rig(3, 2500, rpi=99), rig(4, 3500), rig(5, 2000, region="us")]
        ev = autorent.evaluate(S(max_concurrent=5, regions=["eu"]), rigs, CTX)
        self.assertEqual([i["id"] for i in ev["plan"]], ["3", "2", "1"])     # cheapest first, then best RPI
        why = {x["id"]: x["why"] for x in ev["skipped"]}
        self.assertEqual(why["4"], "caro")
        self.assertNotIn("5", why)                                          # other region: not even listed

    def test_every_filter(self):
        base = dict(max_concurrent=10)
        cases = [
            (rig(1, 2000, th=1), dict(th_min=5), "pocos TH/s"),
            (rig(1, 2000, th=90), dict(th_max=50), "demasiados TH/s"),
            (rig(1, 2000, rpi=60), dict(rpi_min=80), "RPI 60"),
            (rig(1, 2000, rpi="new"), {}, "rig nuevo (sin RPI)"),
            (rig(1, 2000, perf30=0.5), dict(perf30_min_pct=90), "perf 30 min baja"),
            (rig(1, 1000), dict(price_min=1500), "por debajo del precio mínimo"),
            (rig(1, 2900, th=100), dict(hour_max=10000), "caro por hora"),
            (rig(1, 2000, minh=12), dict(hours_max=6), "las horas no encajan"),
        ]
        for r, kw, why in cases:
            ev = autorent.evaluate(S(**base, **kw), [r], CTX)
            self.assertEqual(ev["plan"], [], kw)
            self.assertEqual(ev["skipped"][0]["why"], why, kw)
        ev = autorent.evaluate(S(allow_new=True), [rig(1, 2000, rpi="new")], CTX)
        self.assertEqual(len(ev["plan"]), 1)

    def test_hours_cut_to_the_max_per_rental(self):
        # 2400 sats/TH/day x 10 TH = 1000 sats/h + 3 % = 1030/h; cap 4000 -> 3.75 h (quarter hours)
        ev = autorent.evaluate(S(max_per_rental=4000, hours_max=6), [rig(1, 2400)], CTX)
        self.assertEqual(ev["plan"][0]["hours"], 3.75)
        self.assertLessEqual(ev["plan"][0]["cost"], 4000)
        ev = autorent.evaluate(S(max_per_rental=1500, hours_max=6), [rig(1, 2400, minh=2)], CTX)
        self.assertEqual(ev["skipped"][0]["why"], "no cabe en el máximo por alquiler")

    def test_budget_slots_busy_black(self):
        rigs = [rig(i, 2000 + i) for i in range(1, 6)]
        ev = autorent.evaluate(S(max_concurrent=3), rigs, CTX, busy={"1"}, black={"2"}, running=1)
        self.assertEqual([i["id"] for i in ev["plan"]], ["3", "4"])           # 3 at once, 1 running
        why = {x["id"]: x["why"] for x in ev["skipped"]}
        self.assertEqual((why["1"], why["2"]), ("ya lo tienes alquilado", "lista negra"))
        one = autorent.evaluate(S(max_concurrent=5), rigs, CTX)["plan"][0]["cost"]
        ev = autorent.evaluate(S(max_concurrent=5, daily_budget=100000), rigs, CTX, spent=100000 - one * 1.5)
        self.assertEqual(len(ev["plan"]), 1)                                # only one more fits today

    def test_24h_filters_use_the_graph(self):
        g = {"1": {"th": [10, 10, 2, 10]}, "2": {"th": [9.8, 9.9, 10, 10]}, "3": {"th": [6, 6, 6, 6]}}
        rigs = [rig(1, 2000), rig(2, 2100), rig(3, 2200)]
        ev = autorent.evaluate(S(max_concurrent=5, last24_min_pct=50, perf24_min_pct=80), rigs, CTX,
                               graph=lambda rid: g[rid])
        self.assertEqual([i["id"] for i in ev["plan"]], ["2"])
        why = {x["id"]: x["why"] for x in ev["skipped"]}
        self.assertEqual((why["1"], why["3"]), ("bajó en las últimas 24 h", "perf 24 h baja"))

    def test_ready_and_clean(self):
        self.assertEqual(autorent.check_ready(dict(autorent.DEFAULTS)), "falta el precio máximo por TH/día")
        self.assertEqual(autorent.check_ready(S()), "")
        self.assertEqual(autorent.check_ready(S(max_per_rental=200000)),
                         "el máximo por alquiler es mayor que el presupuesto diario")
        c = autorent.clean({"regions": "eu, us-east eu", "price_max": "2500", "enabled": "on", "max_concurrent": "2",
                            "bogus": 1})
        self.assertEqual((c["regions"], c["price_max"], c["enabled"], c["max_concurrent"]), (["eu", "us-east"], 2500.0, True, 2))
        for bad in ({"price_max": -1}, {"max_concurrent": 0}, {"th_min": 10, "th_max": 5}, {"hours_max": "x"}):
            with self.assertRaises(ValueError):
                autorent.clean(bad)


class Runner(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.s = S(enabled=True, simulate=False, max_concurrent=2)
        self.market = [rig(1, 2000), rig(2, 2100), rig(3, 2200)]
        self.rented, self.notices, self.offs = [], [], []
        self.mrr_busy = set()
        self.ro = False
        self.rent_fn = self.ok_rent
        self.t = [1_000_000.0]

    def ok_rent(self, rid, hours, max_cost):
        self.rented.append((rid, hours, max_cost))
        self.mrr_busy.add(str(rid))
        return {"rental": {"id": 9000 + len(self.rented)}, "worker": f"mrr{9000 + len(self.rented)}"}

    def make(self):
        return autorent.AutoRent(os.path.join(self.d, "autorent.json"), lambda: self.s, lambda: (self.market, None),
                                 lambda: set(self.mrr_busy), lambda: [], lambda: CTX, None,
                                 lambda *a: self.rent_fn(*a), self.notices.append, read_only=lambda: self.ro,
                                 switch_off=self.offs.append, precheck_error=dashboard.PrecheckError,
                                 refused_error=dashboard.RentRefused, log=lambda m: None, clock=lambda: self.t[0])

    def test_off_by_default_and_simulate_never_rents(self):
        self.s = S()                                              # defaults: off, simulate
        a = self.make()
        self.assertEqual(a.check(), {"skipped": "apagado"})
        self.s = S(enabled=True)                                  # on, but simulating
        r = a.check()
        self.assertEqual((r["mode"], len(r["plan"]), self.rented), ("sim", 1, []))
        self.assertNotIn("skipped", r)            # "skipped" means "did not look" (a string) for the dashboard
        self.assertIsInstance(r["discarded"], list)
        self.assertEqual(a.check(force_simulate=True)["mode"], "sim")
        self.s = S(enabled=True, simulate=False)
        self.assertEqual(a.check(force_simulate=True)["mode"], "sim")       # the button never rents
        self.assertEqual(self.rented, [])
        self.assertEqual([e["mode"] for e in a.state["log"]], ["sim"])     # logged once, not on every pass

    def test_real_rents_notifies_and_logs(self):
        a = self.make()
        r = a.check()
        self.assertEqual(r["rented"], ["1", "2"])
        self.assertEqual([x[0] for x in self.rented], ["1", "2"])
        self.assertEqual(len(self.notices), 2)
        self.assertIn('rig 1 "rig 1"', self.notices[0])
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.d, "autorent.json")).st_mode), 0o600)
        # max_cost passed to the rent = the planned cost (in the coin), fee included
        self.assertAlmostEqual(self.rented[0][2] * 1e8, r["plan"][0]["cost"], delta=1)
        # the next pass: both still running, 2 at once -> nothing more
        self.t[0] += 600
        self.assertEqual(self.make().check()["rented"], [])
        # after they end, it rents again, and never the same rig twice at the same time
        self.t[0] += 7 * 3600
        self.mrr_busy.clear()
        self.assertEqual(self.make().check()["rented"], ["1", "2"])

    def test_rental_ended_early_in_mrr_frees_its_slot(self):
        a = self.make()
        self.assertEqual(a.check()["rented"], ["1", "2"])
        self.t[0] += 300                                          # just rented, not in MRR's list yet
        self.mrr_busy.clear()
        self.assertEqual(a.check()["rented"], [])                 # still holds its slots
        self.t[0] += 600                                          # MRR shows rig 1 ended early, 2 running
        self.mrr_busy.add("2")
        self.assertEqual(a.check()["rented"], ["1"])

    def test_daily_budget_rolls(self):
        one = autorent.evaluate(self.s, self.market[:1], CTX)["plan"][0]["cost"]
        self.s["daily_budget"] = self.s["max_per_rental"] = one * 1.2
        self.s["max_concurrent"] = 5
        a = self.make()
        self.assertEqual(a.check()["rented"], ["1"])
        self.t[0] += 7 * 3600                                     # ended, but the 24 h are not over
        self.mrr_busy.clear()
        self.assertEqual(a.check()["rented"], [])
        self.t[0] += 18 * 3600
        self.assertEqual(a.check()["rented"], ["1"])

    def test_not_ready_read_only_and_busy(self):
        self.s["daily_budget"] = 0
        self.assertEqual(self.make().check(), {"skipped": "falta el presupuesto diario"})
        self.s["daily_budget"] = 100000
        self.ro = True
        self.assertEqual(self.make().check(), {"skipped": "panel de solo lectura"})
        self.ro = False
        a = self.make()
        a.get_busy = lambda: {"1", "2", "3"}
        self.assertEqual(a.check()["rented"], [])
        a.get_busy = lambda: (_ for _ in ()).throw(RuntimeError("MRR down"))
        with self.assertRaises(RuntimeError):
            a.check()                                             # can't see your rentals: no rent
        self.assertEqual(self.rented, [])

    def test_precheck_is_not_spent_but_unknown_error_switches_off(self):
        def refuse(rid, hours, max_cost):
            raise dashboard.PrecheckError("the rig's price went up")
        self.rent_fn = refuse
        a = self.make()
        self.assertEqual(a.check()["rented"], [])
        self.assertEqual(a.spent_24h(), 0)
        self.assertEqual(self.offs, [])

        def boom(rid, hours, max_cost):
            raise TimeoutError("read timed out")
        self.rent_fn = boom
        r = a.check()
        self.assertIn("error", r)
        self.assertEqual(len(self.offs), 1)                       # switched off...
        self.assertIn("APAGADO", self.notices[-1])                # ...and told
        self.assertGreater(a.spent_24h(), 0)                      # counted: it may exist
        self.assertEqual(sum(1 for e in a.state["log"] if e.get("error") == "read timed out"), 1, "stops at the first")

    def test_clear_mrr_refusal_skips_the_rig_and_goes_on(self):
        # 23 Dec 2026: PUT /rental -> {"message": "This rig is presently unavailable"} (someone else
        # took the rig) switched the automatic rentals off; nothing had been rented
        def rent(rid, hours, max_cost):
            if rid == "1":
                raise dashboard.RentRefused("MRR refused the rental: This rig is presently unavailable")
            return self.ok_rent(rid, hours, max_cost)
        self.rent_fn = rent
        a = self.make()
        r = a.check()
        self.assertEqual(r["rented"], ["2"])                     # on to the next rig
        self.assertNotIn("error", r)
        self.assertEqual(self.offs, [])                           # still on
        bad = [e for e in a.state["log"] if e["rig"] == "1"]
        self.assertEqual((len(bad), bad[0]["ok"], bad[0]["counted"], bad[0].get("refused")), (1, False, False, True))
        self.assertIn("presently unavailable", bad[0]["error"])
        self.assertEqual(len(self.notices), 1)                    # only the real rental is announced
        self.assertAlmostEqual(a.spent_24h(), r["plan"][1]["cost"], delta=1)

    def test_simulate_with_form_values_never_rents(self):
        a = self.make()                                          # saved: on, renting for real
        form = dict(self.s, price_max=2050, enabled=True, simulate=False)
        r = a.check(force_simulate=True, settings=form)
        self.assertEqual((r["mode"], r.get("form"), [i["id"] for i in r["plan"]]), ("sim", True, ["1"]))
        self.assertEqual((self.rented, self.offs), ([], []))
        self.assertEqual(a.state["log"], [])                      # the button logs nothing
        with self.assertRaises(ValueError):
            a.check(settings=form)                                # form values never go to a real pass
        self.assertEqual(self.rented, [])


class Refusals(unittest.TestCase):
    """Which MRR errors on a rent mean "nothing rented" (mrr_bot.rent_refusal)."""

    def test_classification(self):
        E = mrr_bot.MRRError
        clear = E("MRR error on PUT /rental: ...", data={"message": "This rig is presently unavailable"}, http=200)
        self.assertEqual(mrr_bot.rent_refusal(clear), "This rig is presently unavailable")
        self.assertTrue(mrr_bot.rent_refusal(E("x", data={"message": "Insufficient balance"}, http=400)))
        # 24 Dec 2026: the reason comes in "info" next to a generic "message"
        c103 = E("MRR error on PUT /rental: ...", data={"message": "Error creating rental - code 103",
                 "info": "This rig is no longer available. It may have been rented by someone else."}, http=200)
        self.assertIn("no longer available", mrr_bot.rent_refusal(c103))
        for amb in (E("HTTP 502 on PUT /rental: b'<html>'", data={"message": "unavailable"}, http=502),
                    E("HTTP 400 on PUT /rental: b'garbage'", data=None, http=400),
                    E("MRR error", data={"message": "Something went wrong"}, http=200),
                    E("MRR error", data={"message": ""}, http=200),
                    RuntimeError("This rig is presently unavailable"),
                    TimeoutError("read timed out")):
            self.assertIsNone(mrr_bot.rent_refusal(amb), amb)

    def _payload(self, body, code=None):
        import io
        import urllib.error
        api = mrr_bot.MRR({"api_key": "k", "api_secret": "s"}, {})
        if code:
            err = urllib.error.HTTPError("u", code, "x", {}, io.BytesIO(json.dumps(body).encode()))
            opener = mock.patch("urllib.request.urlopen", side_effect=err)
        else:
            resp = mock.MagicMock()
            resp.__enter__.return_value = io.BytesIO(json.dumps(body).encode())
            opener = mock.patch("urllib.request.urlopen", return_value=resp)
        with opener, self.assertRaises(mrr_bot.MRRError) as e:
            api._call("PUT", "/rental", body={})
        return e.exception

    def test_mrr_error_bodies_are_read(self):
        e = self._payload({"success": False, "data": {"message": "This rig is presently unavailable"}})
        self.assertEqual((e.http, mrr_bot.rent_refusal(e)), (200, "This rig is presently unavailable"))
        self.assertIn("MRR error on PUT /rental", str(e))       # same text as before
        e = self._payload({"success": False, "data": {"message": "This rig is presently unavailable"}}, code=400)
        self.assertEqual(mrr_bot.rent_refusal(e), "This rig is presently unavailable")
        self.assertIn("HTTP 400 on PUT /rental", str(e))
        e = self._payload({"success": False, "data": {"message": "unavailable"}}, code=503)
        self.assertIsNone(mrr_bot.rent_refusal(e))

    def test_manual_rent_turns_a_clear_refusal_into_rent_refused(self):
        api = mock.MagicMock()
        api.call.return_value = rig(7, 2400)
        api.balance.return_value = (1.0, 0)
        c = dict(mrr_bot.DEFAULTS, read_only=False, currency="BTC", fee_rate=0.03, max_hours=48, profile_id=1)
        with mock.patch.object(dashboard, "mrr_api", return_value=api), mock.patch.object(dashboard, "cfg", return_value=c):
            api.rent.side_effect = mrr_bot.MRRError("MRR error on PUT /rental", http=200,
                                                    data={"message": "This rig is presently unavailable"})
            with self.assertRaises(dashboard.RentRefused):
                dashboard.manual_rent(7, 4, max_cost=1, source="auto")
            api.rent.side_effect = mrr_bot.MRRError("HTTP 504 on PUT /rental: b''", http=504)
            with self.assertRaises(mrr_bot.MRRError) as e:
                dashboard.manual_rent(7, 4, max_cost=1, source="auto")
            self.assertNotIsInstance(e.exception, dashboard.RentRefused)


class NoticeCostFirst(unittest.TestCase):
    """1.8.2: the automatic rental's notice starts with what it cost and the MRR balance left."""
    PLAN = {"id": "7", "name": "test rig", "th": 10.0, "hours": 6, "price": 2000, "cost": 5150}

    def test_cost_and_balance_first(self):
        t = autorent.rent_notice(self.PLAN, {"cost": 0.0000515, "balance_after": 0.0123, "balance_source": "mrr"},
                                 9001, "Spamsuits", "", 5150, 100000)
        first = t.splitlines()[0]
        self.assertEqual(first, "🤖 Alquiler automático: pagaste 5.150 Spamsuits (fee incluida)"
                                " · te quedan 1.230.000 Spamsuits en MRR")
        self.assertIn('rig 7 "test rig"', t.splitlines()[1])
        self.assertNotIn("−", t)

    def test_estimated_balance_is_marked(self):
        t = autorent.rent_notice(self.PLAN, {"cost": 0.0000515, "balance_after": 0.001, "balance_source": "estimate"},
                                 9001, "sats", "", 0, 1)
        self.assertIn("te quedan ≈ 100.000 sats en MRR", t.splitlines()[0])

    def test_without_rent_figures_uses_the_plan(self):
        t = autorent.rent_notice(self.PLAN, {}, 9001, "sats", "", 0, 1)
        self.assertTrue(t.startswith("🤖 Alquiler automático: pagaste 5.150 sats"))
        self.assertNotIn("te quedan", t)

    def test_balance_after_rent(self):
        # the forced read after renting shows the payment: MRR's figure
        self.assertEqual(dashboard.balance_after_rent(0.01, 0.002, {"balance": {"confirmed": 0.008}}), (0.008, "mrr"))
        # MRR did not show it yet, or the read failed: before - cost, marked as an estimate
        self.assertEqual(dashboard.balance_after_rent(0.01, 0.002, {"balance": {"confirmed": 0.01}}), (0.008, "estimate"))
        self.assertEqual(dashboard.balance_after_rent(0.01, 0.002, None, "timeout"), (0.008, "estimate"))
        self.assertEqual(dashboard.balance_after_rent(0.001, 0.002, None), (0.0, "estimate"))

    def test_manual_rent_returns_cost_and_balance(self):
        api = mock.MagicMock()
        r7 = rig(7, 2400)
        r7["hashrate"]["advertised"]["nice"] = "10 TH/s"
        api.call.return_value = r7
        api.balance.return_value = (1.0, 0)
        api.rent.return_value = {"id": 424242, "price": {"paid": "0.0001"}, "end": "x"}
        c = dict(api_key="k", api_secret="s", currency="BTC", fee_rate=0.03, max_hours=48, profile_id=1, rent_address="")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(mrr_bot, "CONFIG_PATH", os.path.join(d, "config.json")), \
                mock.patch.object(mrr_bot, "STATE_PATH", os.path.join(d, "state.json")), \
                mock.patch.object(dashboard, "mrr_api", return_value=api), \
                mock.patch.object(dashboard, "cfg", return_value=c), \
                mock.patch.object(dashboard.audit_mod, "top_pool", return_value=None), \
                mock.patch.object(dashboard, "mrr_overview", return_value=({"balance": {"confirmed": 0.5}}, None)):
            api.state = {"actions": []}
            with mock.patch.object(mrr_bot, "save_state"):
                r = dashboard.manual_rent(7, 4, source="auto")
        self.assertGreater(r["cost"], 0)
        self.assertEqual((r["balance_before"], r["balance_after"], r["balance_source"]), (1.0, 0.5, "mrr"))


class DashboardSide(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.path = os.path.join(self.d, "config.json")
        with open(self.path, "w") as f:
            json.dump({"api_key": "k", "api_secret": "s"}, f)
        p = mock.patch.object(mrr_bot, "CONFIG_PATH", self.path)
        p.start()
        self.addCleanup(p.stop)

    def test_real_needs_limits_and_confirmation(self):
        dashboard.edit_autorent({"enabled": True})                # simulate (default): fine
        with self.assertRaises(RuntimeError) as e:
            dashboard.edit_autorent({"simulate": False})
        self.assertIn("no se puede alquilar de verdad", str(e.exception))
        lim = {"price_max": 2500, "hours_max": 4, "daily_budget": 50000, "max_per_rental": 10000}
        with self.assertRaises(RuntimeError) as e:
            dashboard.edit_autorent(dict(lim, simulate=False))
        self.assertIn("confirmar", str(e.exception))
        m = dashboard.edit_autorent(dict(lim, simulate=False, confirm=True))
        self.assertTrue(m["enabled"] and not m["simulate"])
        dashboard.edit_autorent({"price_max": 2400})              # already real: no new confirmation
        with open(self.path) as f:
            self.assertEqual(json.load(f)["autorent"]["price_max"], 2400.0)

    def test_form_settings_for_simulate_are_not_saved_and_ignore_the_switch(self):
        dashboard.edit_autorent({"enabled": True, "price_max": 2000})
        with open(self.path) as f:
            before = f.read()
        s = dashboard.autorent_form_settings({"price_max": "2600", "rpi_min": 80, "enabled": False,
                                               "simulate": False, "confirm": True})
        self.assertEqual((s["price_max"], s["rpi_min"], s["enabled"], s["simulate"]), (2600.0, 80.0, True, True))
        with open(self.path) as f:
            self.assertEqual(f.read(), before)                    # nothing written
        with self.assertRaises(RuntimeError):
            dashboard.autorent_form_settings({"th_min": 5, "th_max": 2})

    def test_manual_rent_refuses_a_higher_price_before_renting(self):
        api = mock.MagicMock()
        api.call.return_value = rig(7, 2400)
        api.balance.return_value = (1.0, 0)
        c = dict(mrr_bot.load_config(), currency="BTC", fee_rate=0.03, max_hours=48, profile_id=1)
        with mock.patch.object(dashboard, "mrr_api", return_value=api), mock.patch.object(dashboard, "cfg", return_value=c):
            with self.assertRaises(dashboard.PrecheckError):
                dashboard.manual_rent(7, 4, max_cost=0.000001, source="auto")
            api.rent.assert_not_called()
            api.call.return_value = rig(7, 2400, status="rented")
            with self.assertRaises(dashboard.PrecheckError):
                dashboard.manual_rent(7, 4, max_cost=1, source="auto")
            api.rent.assert_not_called()


if __name__ == "__main__":
    unittest.main()


class LoopWake(unittest.TestCase):
    """A fresh listing (the wake event) starts a pass before interval_min is over."""

    def _runner(self, passes):
        ar = autorent.AutoRent.__new__(autorent.AutoRent)
        ar.now = time.time
        ar.log = lambda m: None
        ar.get_settings = lambda: dict(autorent.DEFAULTS, interval_min=60)

        def check():
            passes.append(time.time())
            return {}
        ar.check = check
        return ar

    def test_wake_starts_a_pass_early(self):
        passes, stop, wake = [], threading.Event(), threading.Event()
        ar = self._runner(passes)
        t = threading.Thread(target=ar.loop, kwargs=dict(stop=stop, wake=wake, min_gap=0.2, first_wait=0))
        t.start()
        time.sleep(0.5)
        self.assertEqual(len(passes), 1)        # the first pass; the next is an hour away
        wake.set()
        time.sleep(1.5)
        stop.set()
        t.join(3)
        self.assertEqual(len(passes), 2)

    def test_own_fetch_does_not_loop(self):
        passes, stop, wake = [], threading.Event(), threading.Event()
        ar = self._runner(passes)
        orig = ar.check

        def check_and_fetch():
            wake.set()                          # the pass's own listing fetch sets it
            return orig()
        ar.check = check_and_fetch
        t = threading.Thread(target=ar.loop, kwargs=dict(stop=stop, wake=wake, min_gap=0.2, first_wait=0))
        t.start()
        time.sleep(1.5)
        stop.set()
        t.join(3)
        self.assertEqual(len(passes), 1)


class RerentOnTheFly(unittest.TestCase):
    HIST = [
        {"rig_id": "1", "pct": 104.0, "verdict": "over", "finished": 200},
        {"rig_id": "1", "pct": 80.0, "verdict": "short", "finished": 100},     # older: the last one counts
        {"rig_id": "2", "pct": 99.0, "verdict": "ok", "finished": 300},
        {"rig_id": "3", "pct": 150.0, "verdict": "shared", "finished": 300},   # shared: not measured apart
        {"rig_id": "4", "pct": 70.0, "verdict": "short", "finished": 300},
        {"rig_id": "4", "pct": 120.0, "verdict": "over", "finished": 100},
    ]

    def test_proven_rigs_uses_the_last_finished_rental(self):
        self.assertEqual(autorent.proven_rigs(self.HIST, 100), {"1": 104.0})
        self.assertEqual(autorent.proven_rigs(self.HIST, 95), {"1": 104.0, "2": 99.0})
        self.assertEqual(autorent.proven_rigs([], 100), {})

    def test_off_by_default(self):
        self.assertFalse(autorent.DEFAULTS["rerent_enabled"])
        self.assertEqual(autorent.DEFAULTS["rerent_min_pct"], 100.0)
        # switched off, a proven rig outside the regions is not even a candidate
        ev = autorent.evaluate(S(regions=["ap"]), [rig(1, 2000, region="eu")], CTX, proven={"1": 104.0})
        self.assertEqual(ev["plan"], [])

    def test_skips_quality_filters_and_goes_first(self):
        s = S(rerent_enabled=True, regions=["ap"], rpi_min=95, th_min=50, perf30_min_pct=90, price_min=1000,
              max_concurrent=1)
        rigs = [rig(9, 1500, th=60, rpi=99, region="ap"),               # passes every filter, cheaper
                rig(1, 2500, th=10, rpi=60, region="eu", perf30=0.5)]   # proven: fails them all
        ev = autorent.evaluate(s, rigs, CTX, proven={"1": 104.0})
        self.assertEqual([i["id"] for i in ev["plan"]], ["1"])
        self.assertEqual(ev["plan"][0]["proven"], 104.0)

    def test_no_graph_lookup_for_a_proven_rig(self):
        calls = []

        def graph(rid):
            calls.append(rid)
            return {"th": [1.0] * 48}
        s = S(rerent_enabled=True, perf24_min_pct=95)
        ev = autorent.evaluate(s, [rig(1, 2000)], CTX, graph=graph, proven={"1": 100.0})
        self.assertEqual([i["id"] for i in ev["plan"]], ["1"])
        self.assertEqual(calls, [])

    def test_money_limits_and_blacklist_still_apply(self):
        s = S(rerent_enabled=True, price_max=3000, hour_max=0)
        p = {"1": 110.0, "2": 110.0, "3": 110.0}
        ev = autorent.evaluate(s, [rig(1, 3500), rig(2, 2000), rig(3, 2000)], CTX, black={"2"}, busy={"3"},
                               proven=p)
        self.assertEqual(ev["plan"], [])
        why = {x["id"]: x["why"] for x in ev["skipped"]}
        self.assertEqual(why, {"1": "caro", "2": "lista negra", "3": "ya lo tienes alquilado"})
        ev = autorent.evaluate(S(rerent_enabled=True, daily_budget=100), [rig(1, 2000)], CTX, proven={"1": 110.0})
        self.assertEqual(ev["plan"], [])

    def test_clean_validates(self):
        self.assertEqual(autorent.clean({"rerent_enabled": "on", "rerent_min_pct": "95"}),
                         {"rerent_enabled": True, "rerent_min_pct": 95.0})
        with self.assertRaises(ValueError):
            autorent.clean({"rerent_min_pct": 0})
