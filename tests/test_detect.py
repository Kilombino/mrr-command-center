"""Detecting the DATUM gateways next to the panel (1.7.0): hints from the platform, the
known Umbrel apps, the probes, which one is adopted, and no password in any response."""
import http.server
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import dashboard  # noqa: E402
import detect  # noqa: E402
import gateways as gw  # noqa: E402
import mrr_bot  # noqa: E402

STATUS_HTML = """<html><head><title>DATUM Gateway Status</title></head><body>
<td>Stratum Server Info</td><tr><td>Active Threads:</td><td>8</td></tr>
<tr><td>Total Connections:</td><td>12</td></tr><tr><td>Total Work Subscriptions:</td><td>9</td></tr>
<tr><td>Estimated Hashrate:</td><td>217.21 Th/sec</td></tr></body></html>"""

HORIZON = {"id": "btc-datum", "name": "DATUM (blake2b)", "version": "v0.5.0beta-1", "stratum_port": 23339,
           "api_port": 21009, "host": "btc-datum_datum_1", "password": "horizonsecret"}
CONVOY = {"id": "kilombino-datum-convoy", "stratum_port": 23338, "api_port": 7152,
          "host": "10.21.21.94", "password": "convoysecret"}


def found(**kw):
    g = {"id": "x", "name": "X", "store": "", "version": "", "chain": "blake2b", "stratum_port": 23339,
         "api_url": "http://x:1", "user": "admin", "password": "p", "has_password": True,
         "page_ok": True, "stratum_ok": True, "subscriptions": 0, "hashrate_th": 0.0, "source": "hint"}
    g.update(kw)
    return g


class HintTests(unittest.TestCase):
    def test_clean_hint_fills_from_known(self):
        h = detect.clean_hint({"id": "btc-datum"})
        self.assertEqual((h["name"], h["stratum_port"], h["chain"]), ("DATUM (blake2b)", 23339, "blake2b"))
        self.assertEqual(h["api_urls"], ["http://btc-datum_datum_1:21009"])
        h = detect.clean_hint(dict(HORIZON, api_port=21099, stratum_port="23400"))
        self.assertEqual(h["stratum_port"], 23400)                    # the hint (its config file) wins
        self.assertEqual(h["api_urls"][0], "http://btc-datum_datum_1:21099")
        self.assertIsNone(detect.clean_hint({"name": "no id"}))
        self.assertIsNone(detect.clean_hint("btc-datum"))

    def test_unknown_app_from_hint(self):
        h = detect.clean_hint({"id": "someone-datum", "stratum_port": 23400, "api_port": 7160,
                               "host": "someone-datum_gateway_1", "password": "s"})
        self.assertEqual((h["name"], h["chain"], h["stratum_port"]), ("someone-datum", "", 23400))
        self.assertEqual(h["api_urls"], ["http://someone-datum_gateway_1:7160"])
        # hosts that are no host names are dropped (the file is written by a hook, but still)
        h = detect.clean_hint({"id": "y", "api_port": 1, "host": "bad host; rm -rf"})
        self.assertEqual(h["api_urls"], [])

    def test_startos_style_url(self):
        h = detect.clean_hint({"id": "datum", "name": "DATUM Gateway", "stratum_port": 23334,
                               "api_url": "http://10.0.3.1:49152/", "password": "s", "chain": "blake2b"})
        self.assertEqual(h["api_urls"][0], "http://10.0.3.1:49152")
        self.assertEqual(h["chain"], "blake2b")                       # the hint says so (StartOS 'datum')

    def test_load_hints_file_and_env(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "datum-detected.json")
            with open(path, "w") as f:
                json.dump({"gateways": [HORIZON, CONVOY, HORIZON]}, f)
            got = detect.load_hints({"MRR_DATUM_HINTS": path,
                                     "MRR_DATUM_HINTS_JSON": json.dumps([{"id": "datum-blake2b", "stratum_port": 23336}])})
        self.assertEqual([h["id"] for h in got], ["btc-datum", "kilombino-datum-convoy", "datum-blake2b"])
        self.assertEqual(detect.load_hints({"MRR_DATUM_HINTS": "/nonexistent"}), [])
        self.assertEqual(detect.load_hints({"MRR_DATUM_HINTS_JSON": "{not json"}), [])


class ProbeTests(unittest.TestCase):
    def test_page_info(self):
        self.assertEqual(detect.page_info(STATUS_HTML), {"subscriptions": 9, "hashrate_th": 217.21})
        self.assertEqual(detect.page_info(STATUS_HTML.replace("217.21 Th", "1.5 Ph"))["hashrate_th"], 1500.0)
        self.assertEqual(detect.page_info("<p>nothing</p>"), {"subscriptions": 0, "hashrate_th": 0.0})

    def test_probe_page_and_stratum_against_local_servers(self):
        class Page(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = (STATUS_HTML if self.server.datum else "<html>nginx</html>").encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), Page)
        srv.datum = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        class Stratum(socketserver.StreamRequestHandler):
            def handle(self):
                line = json.loads(self.rfile.readline())
                self.wfile.write(json.dumps({"id": line["id"], "result": [[], "00", 8], "error": None}).encode() + b"\n")

        st = socketserver.TCPServer(("127.0.0.1", 0), Stratum)
        threading.Thread(target=st.serve_forever, daemon=True).start()
        try:
            url = f"http://127.0.0.1:{srv.server_address[1]}"
            self.assertEqual(detect.probe_page(url)["subscriptions"], 9)
            srv.datum = False
            self.assertIsNone(detect.probe_page(url))                    # something else answers there
            self.assertTrue(detect.probe_stratum("127.0.0.1", st.server_address[1]))
            self.assertFalse(detect.probe_stratum("127.0.0.1", srv.server_address[1], timeout=1))   # HTTP, no stratum
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            closed = s.getsockname()[1]
            s.close()
            self.assertFalse(detect.probe_stratum("127.0.0.1", closed, timeout=1))
            self.assertIsNone(detect.probe_page(f"http://127.0.0.1:{closed}", timeout=1))
        finally:
            srv.shutdown()
            st.shutdown()
            srv.server_close()
            st.server_close()


class DetectTests(unittest.TestCase):
    def test_detect_hints_and_known(self):
        hints = [detect.clean_hint(HORIZON)]
        pages = {"http://btc-datum_datum_1:21009": {"subscriptions": 3, "hashrate_th": 40.0},
                 "http://pyblock-datum-chirp_datum_1:21011": {"subscriptions": 0, "hashrate_th": 0.0}}
        out = detect.detect(hints, probe_known=True, page=lambda u: pages.get(u), stratum=lambda h, p: p == 23339)
        self.assertEqual([g["id"] for g in out], ["btc-datum", "pyblock-datum-chirp"])
        h = out[0]
        self.assertEqual((h["stratum_port"], h["api_url"], h["page_ok"], h["stratum_ok"], h["source"]),
                         (23339, "http://btc-datum_datum_1:21009", True, True, "hint"))
        self.assertEqual((h["subscriptions"], h["hashrate_th"], h["password"]), (3, 40.0, "horizonsecret"))
        self.assertEqual((out[1]["source"], out[1]["stratum_ok"]), ("probe", False))
        # known apps are not probed unless asked (a panel installed by hand)
        self.assertEqual([g["id"] for g in detect.detect(hints, page=lambda u: pages.get(u), stratum=lambda h, p: False)],
                         ["btc-datum"])

    def test_hinted_but_silent_is_listed_not_usable(self):
        out = detect.detect([detect.clean_hint(CONVOY)], page=lambda u: None, stratum=lambda h, p: True)
        self.assertEqual(len(out), 1)
        self.assertFalse(out[0]["page_ok"])
        self.assertFalse(out[0]["stratum_ok"])                       # not even tried without a page
        self.assertEqual(detect.usable(out), [])

    def test_choose(self):
        a, b = found(id="a", api_url="http://a:1"), found(id="b", api_url="http://b:1")
        sha = found(id="datum", chain="sha256")
        self.assertEqual(detect.choose([a], None)["id"], "a")                     # exactly one: use it
        self.assertIsNone(detect.choose([a, b], None))                             # several: the user picks
        self.assertEqual(detect.choose([a, dict(b, subscriptions=4)], None)["id"], "b")   # only one with miners
        self.assertIsNone(detect.choose([sha], None))                              # never the SHA-256 chain on its own
        self.assertEqual(detect.choose([a, sha], None)["id"], "a")
        self.assertIsNone(detect.choose([a], {"url": "http://mine:7152"}))         # set by the user: never replaced
        cur = detect.api_of(a)
        self.assertIsNone(detect.choose([a, b], cur))                              # still there, unchanged
        moved = dict(a, api_url="http://a2:1")
        self.assertEqual(detect.choose([moved, b], cur)["api_url"], "http://a2:1")  # moved: follow it
        self.assertEqual(detect.choose([b], cur)["id"], "b")                       # gone: the only other one
        self.assertIsNone(detect.choose([], cur))

    def test_public_has_no_password(self):
        pub = detect.public([found(id="a", password="topsecret")], "a")
        self.assertNotIn("topsecret", json.dumps(pub))
        self.assertTrue(pub[0]["adopted"] and pub[0]["has_password"])

    def test_api_of(self):
        g = detect.api_of(found(id="btc-datum", name="DATUM (blake2b)", api_url="http://btc-datum_datum_1:21009"))
        self.assertEqual(g, {"url": "http://btc-datum_datum_1:21009", "user": "admin", "password": "p",
                             "stratum_port": 23339, "name": "DATUM (blake2b)", "detected": "btc-datum"})
        lst = gw.listing({"gateway": g})                       # the main gateway shows its stratum port
        self.assertEqual((lst[0]["name"], lst[0]["port"]), ("DATUM (blake2b)", 23339))


class DashboardDetectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, "config.json")
        self.write({"dashboard_password": "x", "gateway": dict(dashboard.GATEWAY)})
        self.patches = [mock.patch.object(mrr_bot, "CONFIG_PATH", self.path),
                        mock.patch.dict(os.environ, {"MRR_PACKAGED": "1"}),
                        mock.patch.object(dashboard, "poll_gateway", lambda: None)]
        for p in self.patches:
            p.start()
        for k in ("MRR_GATEWAY_URL", "MRR_DATUM_CONFIG"):
            os.environ.pop(k, None)

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()
        dashboard.DETECTED.update(at=0, found=[], error=None)

    def write(self, raw):
        with open(self.path, "w") as f:
            json.dump(raw, f)

    def raw(self):
        with open(self.path) as f:
            return json.load(f)

    def run_detect(self, out):
        with mock.patch.object(detect, "detect", lambda hints, probe_known=False: out):
            return dashboard.detect_gateways()

    def test_adopts_the_only_one(self):
        self.run_detect([found(id="btc-datum", api_url="http://btc-datum_datum_1:21009", password="hs")])
        g = self.raw()["gateway"]
        self.assertEqual((g["url"], g["password"], g["stratum_port"], g["detected"]),
                         ("http://btc-datum_datum_1:21009", "hs", 23339, "btc-datum"))
        self.assertEqual(oct(os.stat(self.path).st_mode & 0o777), "0o600")
        v = dashboard.detected_view(dashboard.cfg())
        self.assertEqual(v["main_gateway"]["detected"], "btc-datum")
        self.assertNotIn("hs", json.dumps(v))

    def test_keeps_a_gateway_set_by_hand(self):
        self.write({"dashboard_password": "x", "gateway": {"url": "http://192.168.1.5:7152", "user": "admin",
                                                            "password": "mine"}})
        self.run_detect([found(id="btc-datum")])
        self.assertEqual(self.raw()["gateway"]["url"], "http://192.168.1.5:7152")

    def test_platform_wired_gateway_is_never_replaced(self):
        with mock.patch.dict(os.environ, {"MRR_GATEWAY_URL": "http://datum.startos:7152"}):
            self.run_detect([found(id="btc-datum")])
            self.assertEqual(self.raw()["gateway"]["url"], dashboard.GATEWAY["url"])
            with self.assertRaises(RuntimeError):
                dashboard.use_detected("btc-datum", None)

    def test_two_found_user_picks_then_saves(self):
        a = found(id="kilombino-datum-convoy", name="DATUM CONVOY", stratum_port=23338, api_url="http://10.21.21.94:7152")
        b = found(id="btc-datum", name="DATUM (blake2b)", api_url="http://btc-datum_datum_1:21009", password="hs")
        self.run_detect([a, b])
        self.assertEqual(self.raw()["gateway"]["url"], dashboard.GATEWAY["url"])     # not chosen for the user
        dashboard.use_detected("btc-datum", None)
        self.assertEqual(self.raw()["gateway"]["detected"], "btc-datum")
        r = dashboard.use_detected("btc-datum", "pool.example.com")
        self.assertEqual([g["hostport"] for g in r["gateways"]], ["pool.example.com:23339"])
        r = dashboard.use_detected("kilombino-datum-convoy", "pool.example.com")
        self.assertEqual([g["hostport"] for g in r["gateways"]], ["pool.example.com:23339", "pool.example.com:23338"])
        raw = self.raw()
        saved = {g["port"]: g for g in raw["pyblock"]["gateways"]}
        self.assertTrue(saved[23339].get("primary"))                 # the main one keeps the panel's own page
        self.assertNotIn("api", saved[23339])
        self.assertEqual(saved[23338]["api"]["url"], "http://10.21.21.94:7152")
        self.assertEqual(dashboard.detected_view(dashboard.cfg())["detect_host"], "pool.example.com")
        with self.assertRaises(RuntimeError):
            dashboard.use_detected("gone", None)
        with self.assertRaises(RuntimeError):
            dashboard.use_detected("btc-datum", "192.168.1.5")       # a local address is no public stratum


if __name__ == "__main__":
    unittest.main()
