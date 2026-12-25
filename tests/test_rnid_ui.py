"""1.7.8: MRR's "address.mrr{#rnid}" reaches the page with its curly braces in every language
(server messages through tsrv(), page texts through T()), and is drawn in the mono font: the
UI font (Rajdhani) draws { } almost like ( ), which read as "address.mrr(#rnid)".

Runs www/i18n.js and the page's monoVars() in node; skipped where node is missing.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import audit as audit_mod  # noqa: E402

LANGS = ["es", "en", "pt", "fr", "de", "it"]
NODE = shutil.which("node")

SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const [root, lang, msgs, pageTexts] = [process.argv[1], process.argv[2], JSON.parse(process.argv[3]), JSON.parse(process.argv[4])];
const dicts = {};
for (const l of ['en', 'pt', 'fr', 'de', 'it']) dicts[l] = JSON.parse(fs.readFileSync(`${root}/www/i18n/${l}.json`));
const window = {I18N_DICT: dicts};
const ctx = {window, localStorage: {getItem: () => lang, setItem() {}}, navigator: {languages: [lang]},
             document: {documentElement: {}, write() {}, getElementById: () => null}, location: {reload() {}}};
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(`${root}/www/i18n.js`, 'utf8'), ctx);
const page = fs.readFileSync(`${root}/www/index.html`, 'utf8');
const mono = /function monoVars\(h\)\{[^\n]*\}/.exec(page)[0];
vm.runInContext(mono + '; window.monoVars = monoVars;', ctx);
const out = {tsrv: msgs.map(m => window.tsrv(m)), T: pageTexts.map(s => window.T(s, {user: 'U'})),
             mono: window.monoVars('pon address.mrr{#rnid}. y x.{#rnid}-{#tnid} o mrr(1)')};
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE, "node is not installed")
class BracesReachThePage(unittest.TestCase):
    MSGS = [audit_mod.sync_error([("1", "x", True), ("2", "x", True)], "mrr"),
            audit_mod.sync_error([("1", "x", True)], "mrr", switch=False),
            audit_mod.read_only_hint("mrr")]

    def run_node(self, lang, page_texts):
        r = subprocess.run([NODE, "-e", SCRIPT, ROOT, lang, json.dumps(self.MSGS), json.dumps(page_texts)],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def page_texts(self):
        with open(os.path.join(ROOT, "www", "index.html")) as f:
            page = f.read()
        out = [m for m in re.findall(r"T\('([^']*\{#rnid\}[^']*)'", page)]
        out += [re.sub(r"\s+", " ", m).strip() for m in re.findall(r">([^<>]*\{#rnid\}[^<>]*)<", page)]
        self.assertGreaterEqual(len(out), 2)
        return out

    def test_every_language(self):
        texts = self.page_texts()
        for lang in LANGS:
            out = self.run_node(lang, texts)
            for i, s in enumerate(out["tsrv"]):
                self.assertIn("address.mrr{#rnid}", s, f"{lang}: server message {i}")
                self.assertNotIn("(#rnid)", s)
                if lang != "es":
                    self.assertNotEqual(s, self.MSGS[i], f"{lang}: server message {i} left in Spanish")
            for s in out["T"]:
                self.assertIn("{#rnid}", s, lang)
            self.assertEqual(out["mono"], 'pon <span class="mono">address.mrr{#rnid}</span>. y '
                                          '<span class="mono">x.{#rnid}-{#tnid}</span> o mrr(1)')

    def test_error_and_hint_are_drawn_in_mono(self):
        with open(os.path.join(ROOT, "www", "index.html")) as f:
            page = f.read()
        self.assertIn("monoVars(esc(tsrv(audit.sync.error)))", page)
        self.assertIn("monoVars(esc(tsrv(audit.sync.hint)))", page)
        self.assertIn("e.innerHTML=monoVars(e.innerHTML)", page)


if __name__ == "__main__":
    unittest.main()
