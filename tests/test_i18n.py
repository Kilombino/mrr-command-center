"""Translations (1.7.0): every message id of the panel is in every language, with the same
placeholders and markup, product names kept, and the dictionaries served to the browser."""
import json
import os
import re
import sys
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import dashboard  # noqa: E402
import i18n_extract  # noqa: E402

LANGS = ["en", "pt", "fr", "de", "it"]
PH = re.compile(r"\{(\w+)\}")
TAG = re.compile(r"</?(b|i|a|p|br|code|span|div|small|strong|em|ul|ol|li|button|input|label|select|option|table|tr|td|th|svg|title|dt|dd|dl|kbd|sub|sup|h[1-6])\b")
KEEP = ["DATUM", "MRR", "PyBLØCK", "P2Hash", "Nostr", "Telegram"]


def load(lang):
    with open(os.path.join(ROOT, "www", "i18n", lang + ".json")) as f:
        return json.load(f)


class CatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ids = i18n_extract.all_ids()
        cls.dicts = {lang: load(lang) for lang in LANGS}

    def test_extraction_finds_all_sources(self):
        self.assertGreater(len(self.ids), 800)
        for probe in ("Tus gateways", "Lo que gana tu hashrate", "Usar como principal",   # HTML, JS
                      "no se pudo leer tus alquileres de MRR: {err}", "Contraseña incorrecta"):   # server, sign-in
            self.assertIn(probe, self.ids)

    def test_every_id_in_every_language(self):
        for lang, d in self.dicts.items():
            missing = [s for s in self.ids if not str(d.get(s) or "").strip()]
            self.assertEqual(missing, [], f"{lang}: {len(missing)} missing, e.g. {missing[:5]}")

    def test_no_stale_ids(self):
        ids = set(self.ids)
        for lang, d in self.dicts.items():
            stale = [k for k in d if k not in ids]
            self.assertEqual(stale, [], f"{lang}: ids no longer used: {stale[:5]}")

    def test_same_placeholders_and_markup(self):
        for lang, d in self.dicts.items():
            for s, tr in d.items():
                self.assertEqual(sorted(PH.findall(s)), sorted(PH.findall(tr)), f"{lang}: {s!r} -> {tr!r}")
                self.assertEqual(sorted(TAG.findall(s)), sorted(TAG.findall(tr)), f"{lang}: {s!r} -> {tr!r}")

    def test_product_names_kept(self):
        for lang, d in self.dicts.items():
            for s, tr in d.items():
                for name in KEEP:
                    if name in s:
                        self.assertIn(name, tr, f"{lang}: {name} lost in {s!r} -> {tr!r}")

    def test_terminology(self):
        for lang, d in self.dicts.items():
            for tr in d.values():
                self.assertNotRegex(tr, r"(?i)\b(XBT|BLAKE2b) chain\b")

    def test_languages_match_the_selector(self):
        with open(os.path.join(ROOT, "www", "i18n.js")) as f:
            js = f.read()
        langs = re.search(r"const LANGS = \{([^}]*)\}", js).group(1)
        self.assertEqual(sorted(re.findall(r"(\w\w):", langs)), sorted(LANGS + ["es"]))


class ExtractTests(unittest.TestCase):
    def test_js_ids(self):
        src = "x=T('hola {n}', {n}); y=T(\"a 'b'\"); z=tsrv(e); w=myT('no'); v=T(`plain`); u=T('it\\'s')"
        self.assertEqual(i18n_extract.js_ids(src), ["hola {n}", "a 'b'", "plain", "it's"])

    def test_static_ids(self):
        html = ('<div title="Abrir el alquiler">Texto <b>en negrita</b>\n  partido</div><script>T("no")</script>'
                '<input placeholder="usuario (admin)"><style>.a{}</style>')
        self.assertEqual(i18n_extract.static_ids(i18n_extract.without_scripts(html)),
                         ["Abrir el alquiler", "Texto", "en negrita", "partido", "usuario (admin)"])

    def test_python_ids(self):
        import ast
        node = ast.parse('f"no se pudo leer {r.status}: {err} ({x[\'why\']})"').body[0].value
        self.assertEqual(i18n_extract.fstring_id(node), "no se pudo leer {status}: {err} ({why})")


class ServeTests(unittest.TestCase):
    def test_dictionaries_served_before_sign_in(self):
        p = mock.patch.object(dashboard, "cfg", lambda: {"dashboard_password": "secret"})
        p.start()
        self.addCleanup(p.stop)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), dashboard.Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            with urllib.request.urlopen(base + "/i18n/en.js") as r:
                body = r.read().decode()
                self.assertTrue(body.startswith('window.I18N_DICT=window.I18N_DICT||{};window.I18N_DICT["en"]={'))
                self.assertIn("javascript", r.headers["Content-Type"])
            with urllib.request.urlopen(base + "/i18n/de.json") as r:
                self.assertEqual(json.loads(r.read()), load("de"))
            with urllib.request.urlopen(base + "/i18n.js") as r:
                self.assertIn(b"I18N_DICT", r.read())
            for bad, code in (("/i18n/xx.js", 404), ("/i18n/../config.json", 401), ("/i18n/EN.js", 401)):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    urllib.request.urlopen(base + bad)
                self.assertEqual(cm.exception.code, code)
                cm.exception.close()
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
