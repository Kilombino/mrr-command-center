"""Webhooks (1.7.8): format detection, the three payloads, masking, a failing or slow webhook
holding back nothing else, the alerts running with a webhook as their only channel, and the
dashboard's settings, test and notices.

Nothing here talks to a real webhook: a local HTTP server on 127.0.0.1 records what it gets.
"""
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import alerts  # noqa: E402
import dashboard  # noqa: E402
import mrr_bot  # noqa: E402
import webhooks  # noqa: E402

CTX = {"currency": "BTC", "fee_rate": 0.03, "unit": "Spamsuits", "units": mrr_bot.UNIT}
SECRET = "s3cr3t-topic-Zq81"


def rig(rid, sat_th_day, th=100.0):
    per = sat_th_day / 1e8
    return {"id": rid, "name": f"rig {rid}", "online": True, "status": {"status": "available"},
            "maxhours": 24, "minhours": 3, "region": "eu-de",
            "price": {"type": "th", "BTC": {"price": f"{per:.12f}", "enabled": True}},
            "hashrate": {"advertised": {"hash": th, "type": "th"}}, "rpi": 97}


class Capture:
    """A local HTTP server: /ok answers 200, /fail 500, /slow waits, /redirect sends a 302."""

    def __init__(self):
        self.got = []
        cap = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n)
                cap.got.append({"path": self.path, "headers": {k: v for k, v in self.headers.items()}, "body": body})
                if self.path.startswith("/slow"):
                    time.sleep(1.5)
                if self.path.startswith("/redirect"):
                    self.send_response(302)
                    self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                code = 500 if self.path.startswith("/fail") else 200
                try:
                    self.send_response(code)
                    self.send_header("Content-Length", "2")
                    self.end_headers()
                    self.wfile.write(b"ok")
                except OSError:         # the client gave up (the slow one)
                    pass

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()

    def paths(self):
        return sorted(g["path"] for g in self.got)


def hook(hid, url, fmt="auto", enabled=True, events="all", label=""):
    return {"id": hid, "label": label, "url": url, "enabled": enabled, "format": fmt, "events": events}


class Formats(unittest.TestCase):
    def test_detect(self):
        d = webhooks.detect_format
        self.assertEqual(d("https://ntfy.sh/mytopic"), "ntfy")
        self.assertEqual(d("https://ntfy.example/topic"), "ntfy")
        self.assertEqual(d("http://push-ntfy.lan:8080/alerts"), "ntfy")
        self.assertEqual(d("https://discord.com/api/webhooks/123/abc"), "discord")
        self.assertEqual(d("https://discordapp.com/api/webhooks/123/abc"), "discord")
        self.assertEqual(d("https://discord.com/channels/1/2"), "json")       # not a webhook URL
        self.assertEqual(d("https://hooks.example.org/in/xyz"), "json")
        self.assertEqual(d("https://example.com/ntfy/topic"), "json")         # ntfy only by host
        self.assertEqual(webhooks.format_of(hook("a", "https://ntfy.sh/t", fmt="json")), "json")   # by hand

    def test_check_url(self):
        self.assertEqual(webhooks.check_url(" HTTPS://ntfy.sh/topic#frag "), "https://ntfy.sh/topic")
        self.assertEqual(webhooks.check_url("http://192.168.1.5:8080/t"), "http://192.168.1.5:8080/t")
        for bad in ("", "ftp://x.example/a", "file:///etc/passwd", "javascript:alert(1)", "gopher://x/1",
                    "https:///nohost", "https://a.example/with space", "https://a.example:99999/x",
                    "data:text/plain,hi", "https://a.example/" + "x" * 700):
            with self.assertRaises(ValueError, msg=bad):
                webhooks.check_url(bad)

    def test_ntfy_payload(self):
        offers = [{"url": "https://www.miningrigrentals.com/rigs/300101"}]
        body, h = webhooks.payload("ntfy", "price_alert", "Tienes un rig barato", offers)
        self.assertEqual(body.decode(), "Tienes un rig barato")
        self.assertEqual(h["Priority"], "4")
        self.assertEqual(h["Tags"], "moneybag")
        self.assertEqual(h["Click"], "https://www.miningrigrentals.com/rigs/300101")
        self.assertTrue(h["Content-Type"].startswith("text/plain"))
        h["Title"].encode("latin-1")                                          # a valid header value
        _, h = webhooks.payload("ntfy", "autorent", "⚠️ Alquiler automático APAGADO: x.")
        self.assertEqual((h["Tags"], h["Priority"]), ("warning", "4"))
        self.assertTrue(h["Title"].startswith("=?UTF-8?B?"))                  # "automático": RFC 2047
        self.assertNotIn("Click", h)
        _, h = webhooks.payload("ntfy", "rent", "ver https://www.miningrigrentals.com/rigs/9 ya")
        self.assertEqual(h["Click"], "https://www.miningrigrentals.com/rigs/9")
        body, _ = webhooks.payload("ntfy", "test", "ñ" * 5000)
        self.assertLessEqual(len(body), webhooks.NTFY_MAX)
        body.decode()                                                          # never cut inside a character

    def test_discord_payload(self):
        body, h = webhooks.payload("discord", "price_alert", "x" * 2500 + " @everyone")
        j = json.loads(body)
        self.assertEqual(len(j["content"]), 2000)
        self.assertTrue(j["content"].endswith("…"))
        self.assertEqual(j["allowed_mentions"], {"parse": []})
        self.assertEqual(h["Content-Type"], "application/json")
        self.assertIn("User-Agent", h)
        j = json.loads(webhooks.payload("discord", "test", "short")[0])
        self.assertEqual(j["content"], "short")

    def test_generic_json(self):
        o = alerts.offer(rig(300101, 2000), "BTC", 0.03, mrr_bot.UNIT)
        o["fav"] = True
        offers = webhooks.offers_json([o], "Spamsuits", 0.03)
        body, h = webhooks.payload("json", "price_alert", "texto", offers, at=1700000000)
        j = json.loads(body)
        self.assertEqual((j["event"], j["text"], j["at"], j["source"]), ("price_alert", "texto", 1700000000,
                                                                         "mrr-command-center"))
        f = j["offers"][0]
        self.assertEqual(f["rig_id"], "300101")
        self.assertEqual(f["price"], 2060.0)
        self.assertEqual(f["price_no_fee"], 2000.0)
        self.assertEqual(f["unit"], "Spamsuits/TH/day")
        self.assertEqual((f["th"], f["min_hours"], f["max_hours"], f["region"], f["rpi"], f["favorite"]),
                         (100.0, 3.0, 24.0, "eu-de", 97.0, True))
        self.assertEqual(f["url"], "https://www.miningrigrentals.com/rigs/300101")
        self.assertEqual(j["url"], f["url"])
        j = json.loads(webhooks.payload("json", "ticket", "t")[0])
        self.assertEqual((j["event"], j["offers"]), ("ticket", []))


class Masking(unittest.TestCase):
    def test_mask_url(self):
        m = webhooks.mask_url
        self.assertEqual(m(f"https://ntfy.sh/{SECRET}"), "https://ntfy.sh/…Zq81")
        self.assertEqual(m("https://discord.com/api/webhooks/123456/tokENtokENtokEN"), "https://discord.com/…okEN")
        self.assertEqual(m("http://user:pw@10.0.0.2:8080/abc?k=v"), "http://10.0.0.2:8080/…")
        self.assertNotIn("pw", m("http://user:pw@10.0.0.2:8080/abc"))

    def test_scrub(self):
        url = f"https://ntfy.example/{SECRET}?auth=tok123456"
        out = webhooks.scrub(f"<urlopen error {url} failed> path /{SECRET} auth=tok123456", url)
        self.assertNotIn(SECRET, out)
        self.assertNotIn("tok123456", out)

    def test_view_and_log_never_show_the_url(self):
        logs = []
        cap = Capture()
        self.addCleanup(cap.close)
        url = f"{cap.base}/fail/{SECRET}"
        w = webhooks.Webhooks(lambda: [hook("a1", url, fmt="json")], log=logs.append)
        res = w.send("test", "hola")
        self.assertFalse(res[0]["ok"])
        self.assertEqual(res[0]["msg"], "HTTP 500")
        blob = json.dumps([w.view(), res, logs], ensure_ascii=False)
        self.assertNotIn(SECRET, blob)
        self.assertIn("…Zq81", blob)


class Sending(unittest.TestCase):
    def setUp(self):
        self.cap = Capture()
        self.addCleanup(self.cap.close)
        self.d = tempfile.mkdtemp()

    def test_one_failing_webhook_blocks_nothing(self):
        hooks = [hook("a", f"{self.cap.base}/fail/x", fmt="json"), hook("b", "http://127.0.0.1:9/refused", fmt="json"),
                 hook("c", f"{self.cap.base}/slow/x", fmt="json"), hook("d", f"{self.cap.base}/ok/x", fmt="discord"),
                 hook("e", f"{self.cap.base}/redirect/x", fmt="json")]
        path = os.path.join(self.d, "webhooks.json")
        w = webhooks.Webhooks(lambda: hooks, path=path, log=lambda m: None, timeout=1)
        t0 = time.time()
        res = {r["id"]: r for r in w.send("price_alert", "texto")}
        self.assertLess(time.time() - t0, 3.5)                    # in parallel, the slow one cut at its timeout
        self.assertTrue(res["d"]["ok"])
        self.assertEqual(res["a"]["msg"], "HTTP 500")
        self.assertFalse(res["b"]["ok"])
        self.assertFalse(res["c"]["ok"])                          # timed out
        self.assertFalse(res["e"]["ok"])
        self.assertIn("redirección", res["e"]["msg"])
        self.assertEqual(len([g for g in self.cap.got if g["path"].startswith("/redirect")]), 1)  # once, not followed
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        again = webhooks.Webhooks(lambda: hooks, path=path, log=lambda m: None)
        self.assertTrue(again.last["d"]["ok"])                     # last results survive a restart
        with open(path) as f:
            self.assertNotIn("/ok/x", f.read())

    def test_poster_exception_is_contained(self):
        def boom(url, body, headers, timeout):
            if "bad" in url:
                raise RuntimeError("kaput " + url)
            return True, 200, "HTTP 200"
        w = webhooks.Webhooks(lambda: [hook("a", f"https://bad.example/{SECRET}"), hook("b", "https://good.example/x")],
                              log=lambda m: None, poster=boom)
        res = {r["id"]: r for r in w.send("test", "t")}
        self.assertTrue(res["b"]["ok"])
        self.assertFalse(res["a"]["ok"])
        self.assertNotIn(SECRET, res["a"]["msg"])

    def test_events_and_enabled(self):
        hs = [hook("all", f"{self.cap.base}/ok/all"), hook("price", f"{self.cap.base}/ok/price", events="price"),
              hook("off", f"{self.cap.base}/ok/off", enabled=False)]
        w = webhooks.Webhooks(lambda: hs, log=lambda m: None)
        self.assertEqual([h["id"] for h in w.targets("price_alert")], ["all", "price"])
        self.assertEqual([h["id"] for h in w.targets("test")], ["all", "price"])
        self.assertEqual([h["id"] for h in w.targets("pyblock")], ["all"])
        w.send("rent", "x", wait=False)                            # background: returns at once
        for _ in range(50):
            if self.cap.got:
                break
            time.sleep(0.05)
        self.assertEqual(self.cap.paths(), ["/ok/all"])

    def test_basic_auth_from_the_url(self):
        url = self.cap.base.replace("http://", "http://me:p%40ss@") + "/ok/topic"
        w = webhooks.Webhooks(lambda: [hook("a", url, fmt="ntfy")], log=lambda m: None)
        self.assertTrue(w.send("test", "hola")[0]["ok"])
        g = self.cap.got[0]
        import base64
        self.assertEqual(g["headers"]["Authorization"], "Basic " + base64.b64encode(b"me:p@ss").decode())
        self.assertEqual(g["body"], b"hola")
        self.assertEqual(g["headers"]["Priority"], "3")

    def test_clean(self):
        old = [hook("abc", "https://ntfy.sh/old-topic", label="móvil")]
        new = webhooks.clean([{"id": "abc", "url": "", "label": "  móvil   casa ", "enabled": False, "format": "ntfy"},
                              {"url": "https://discord.com/api/webhooks/1/t", "events": "price"}], old)
        self.assertEqual(new[0], {"id": "abc", "label": "móvil casa", "url": "https://ntfy.sh/old-topic", "enabled": False,
                                  "format": "ntfy", "events": "all"})
        self.assertEqual((new[1]["format"], new[1]["events"], new[1]["enabled"]), ("auto", "price", True))
        self.assertRegex(new[1]["id"], r"^[0-9a-f]{8}$")
        for bad in ([{"url": ""}], [{"id": "zzz", "url": ""}], [{"url": "ftp://a.example/x"}],
                    [{"url": "https://a.example/x"}, {"url": "https://a.example/x"}],
                    [{"url": "https://a.example/x", "format": "slack"}], [{"url": f"https://a.example/{i}"} for i in range(11)],
                    "nope"):
            with self.assertRaises(ValueError, msg=str(bad)[:60]):
                webhooks.clean(bad, old)


class AlertsWithWebhooks(unittest.TestCase):
    def setUp(self):
        self.cap = Capture()
        self.addCleanup(self.cap.close)
        self.d = tempfile.mkdtemp()
        self.cfg = {"price_alert": {"enabled": True, "threshold": 2500},
                    "webhooks": [hook("n1", f"{self.cap.base}/ok/ntfy", fmt="ntfy"),
                                 hook("j1", f"{self.cap.base}/ok/json", fmt="json")]}
        self.market = [rig(1, 2000), rig(2, 3000)]

    def make(self, telegram=None, send=None):
        wh = webhooks.Webhooks(lambda: webhooks.hooks(self.cfg), path=os.path.join(self.d, "wh.json"), log=lambda m: None)
        return alerts.PriceAlert(lambda: alerts.settings(self.cfg), lambda: (self.market, None), lambda: ([], []),
                                 lambda: CTX, path=os.path.join(self.d, "pa.json"), log=lambda m: None,
                                 send=send or (lambda urls, ev: self.fail("no Nostr here")), lookup=lambda pk, urls: [],
                                 telegram=telegram, webhooks=wh)

    def test_ready_with_only_a_webhook(self):
        s = alerts.settings(self.cfg)
        self.assertEqual((s["recipient_hex"], s["telegram_ok"], s["webhooks_on"]), ("", False, 2))
        self.assertEqual(alerts.check_ready(s), "")
        for h in self.cfg["webhooks"]:
            h["enabled"] = False
        self.assertEqual(alerts.check_ready(alerts.settings(self.cfg)), "falta tu npub")

    def test_alert_through_webhooks_only(self):
        r = self.make().check(now=1000)
        self.assertEqual((r["new"], r["ok"]), (1, 2))
        self.assertEqual(sorted(w["id"] for w in r["webhooks"] if w["ok"]), ["j1", "n1"])
        got = {g["path"]: g for g in self.cap.got}
        self.assertIn("rig 1", got["/ok/ntfy"]["body"].decode())
        self.assertEqual(got["/ok/ntfy"]["headers"]["Click"], "https://www.miningrigrentals.com/rigs/1")
        j = json.loads(got["/ok/json"]["body"])
        self.assertEqual((j["event"], [o["rig_id"] for o in j["offers"]]), ("price_alert", ["1"]))
        self.assertEqual(self.make().check(now=1300)["new"], 0)    # announced once

    def test_failed_webhooks_retry_and_do_not_block_telegram(self):
        self.cfg["webhooks"] = [hook("bad", f"{self.cap.base}/fail/x", fmt="json")]
        self.cfg["price_alert"]["telegram"] = True
        self.cfg["telegram"] = {"token": "123456:" + "A" * 35, "chat_id": "42"}
        sent = []
        r = self.make(telegram=lambda t: (sent.append(t) or True, None)).check(now=1000)
        self.assertEqual((r["ok"], len(sent)), (1, 1))             # Telegram took it, the webhook did not
        self.assertFalse(r["webhooks"][0]["ok"])
        self.cfg["price_alert"]["telegram"] = False
        r = self.make().check(now=2000)
        self.assertEqual(r["new"], 0)                              # Telegram counted: not repeated
        self.cfg["price_alert"]["enabled"] = True
        pa = self.make()
        pa.state["alerted"] = {}
        r = pa.check(now=3000)
        self.assertEqual((r["new"], r["ok"]), (1, 0))
        self.assertEqual(r["error"], "ningún canal lo aceptó")
        self.assertEqual(pa.check(now=3300)["new"], 1)             # nobody took it: tried again

    def test_nostr_and_telegram_tests_leave_webhooks_out(self):
        self.cfg["telegram"] = {"token": "123456:" + "A" * 35, "chat_id": "42"}
        pa = self.make(telegram=lambda t: (True, None))
        pa.test("telegram")
        self.assertEqual(self.cap.got, [])
        res = pa.test_webhook(hook("", f"{self.cap.base}/ok/typed", fmt="discord"))
        self.assertTrue(res["ok"])
        self.assertIn("Prueba del MRR Command Center", json.loads(self.cap.got[0]["body"])["content"])
        out = pa.test()                                            # every channel set up: both webhooks
        self.assertEqual(len(out["webhooks"]), 2)
        self.assertEqual(pa.view()["last"]["webhooks"][0]["ok"], True)


class DashboardWebhooks(unittest.TestCase):
    def setUp(self):
        self.cap = Capture()
        self.addCleanup(self.cap.close)
        self.d = tempfile.mkdtemp()
        self.cfgp = os.path.join(self.d, "config.json")
        with open(self.cfgp, "w") as f:
            json.dump({"api_key": "k", "api_secret": "s", "price_alert": {"threshold": 10}}, f)
        for p in (mock.patch.object(mrr_bot, "CONFIG_PATH", self.cfgp),
                  mock.patch.object(dashboard, "WEBHOOKS", [None]), mock.patch.object(dashboard, "ALERT", [None])):
            p.start()
            self.addCleanup(p.stop)
        dashboard.WEBHOOKS[0] = webhooks.Webhooks(dashboard.webhook_hooks, path=os.path.join(self.d, "wh.json"),
                                                  log=lambda m: None)

    def raw(self):
        with open(self.cfgp) as f:
            return json.load(f)

    def test_edit_and_readiness(self):
        url = f"{self.cap.base}/ok/{SECRET}"
        saved = dashboard.edit_webhooks([{"url": url, "label": "móvil"}])
        self.assertEqual(self.raw()["webhooks"][0]["url"], url)
        self.assertEqual(stat.S_IMODE(os.stat(self.cfgp).st_mode), 0o600)
        m = dashboard.edit_alerts({"enabled": True})                # a webhook alone is enough
        self.assertTrue(m["enabled"])
        with self.assertRaises(RuntimeError):                       # the last channel can't go while on
            dashboard.edit_webhooks([])
        with self.assertRaises(RuntimeError):
            dashboard.edit_webhooks([{"id": saved[0]["id"], "url": "", "enabled": False}])
        dashboard.edit_webhooks([{"id": saved[0]["id"], "url": "", "label": "otro"}])   # URL kept
        self.assertEqual(self.raw()["webhooks"][0]["url"], url)
        self.assertNotIn(SECRET, json.dumps(dashboard.WEBHOOKS[0].view()))

    def test_notice_goes_to_telegram_and_webhooks(self):
        with open(self.cfgp, "w") as f:
            json.dump({"webhooks": [hook("a", f"{self.cap.base}/ok/all", fmt="json"),
                                    hook("p", f"{self.cap.base}/ok/price", fmt="json", events="price")]}, f)
        tg = []
        with mock.patch.object(mrr_bot, "telegram", lambda c, t: tg.append(t)):
            dashboard.notice(dashboard.cfg(), "✅ MRR dashboard: MANUAL RENT", "rent")
        for _ in range(60):
            if self.cap.got:
                break
            time.sleep(0.05)
        self.assertEqual(tg, ["✅ MRR dashboard: MANUAL RENT"])
        self.assertEqual(self.cap.paths(), ["/ok/all"])
        self.assertEqual(json.loads(self.cap.got[0]["body"])["event"], "rent")

    def test_http_api(self):
        dashboard.ALERT[0] = alerts.PriceAlert(dashboard.alert_settings, lambda: ([], None), lambda: ([], []),
                                               lambda: CTX, path=os.path.join(self.d, "pa.json"), log=lambda m: None,
                                               webhooks=dashboard.WEBHOOKS[0])
        p = mock.patch.object(dashboard, "cfg", lambda: dict(mrr_bot.load_config(), dashboard_password=""))
        p.start()
        self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        import urllib.request
        import urllib.error
        base = f"http://127.0.0.1:{srv.server_address[1]}"

        def post(path, body):
            req = urllib.request.Request(base + path, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req) as r:
                    return r.status, json.loads(r.read())
            except urllib.error.HTTPError as e:
                with e:
                    return e.code, json.loads(e.read())
        good, bad = f"{self.cap.base}/ok/{SECRET}", f"{self.cap.base}/fail/{SECRET}"
        code, v = post("/api/alerts/webhooks", {"webhooks": [{"url": good, "label": "ntfy"}, {"url": bad, "format": "discord"}]})
        self.assertEqual(code, 200)
        self.assertEqual([w["label"] for w in v["webhooks"]], ["ntfy", ""])
        self.assertNotIn(SECRET, json.dumps(v))
        ids = [w["id"] for w in v["webhooks"]]
        code, v = post("/api/alerts/test", {"channel": "webhook", "id": ids[0]})
        self.assertEqual((code, v["webhook"]["ok"]), (200, True))
        code, v = post("/api/alerts/test", {"channel": "webhook", "id": ids[1], "format": "discord"})
        self.assertEqual((code, v["webhook"]["ok"], v["webhook"]["msg"]), (502, False, "HTTP 500"))
        self.assertIn("HTTP 500", v["error"])
        self.assertEqual({w["id"]: w["last"]["ok"] for w in v["webhooks"]}, {ids[0]: True, ids[1]: False})
        self.assertNotIn(SECRET, json.dumps(v))
        code, v = post("/api/alerts/test", {"channel": "webhook", "url": "file:///etc/passwd"})
        self.assertEqual(code, 400)
        code, v = post("/api/alerts/test", {"channel": "webhook", "url": f"{self.cap.base}/ok/typed"})
        self.assertEqual((code, v["webhook"]["ok"]), (200, True))    # typed, not saved
        with urllib.request.urlopen(base + "/api/alerts") as r:
            got = r.read().decode()
        self.assertNotIn(SECRET, got)
        self.assertEqual(len(json.loads(got)["webhooks"]), 2)


if __name__ == "__main__":
    unittest.main()
