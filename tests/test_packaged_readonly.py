"""1.7.8 packaged: audit.assign_workers is always on here and has no switch, so a read-only key
gets no rewrite attempts and no advice to turn the switch off; the setup card explains
address.mrr{#rnid} for a Read key."""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import audit as audit_mod  # noqa: E402
from test_audit_sync import IDS, FakeApi  # noqa: E402


class PackagedReadOnly(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, "dashboard.py")) as f:
            self.src = f.read()

    def test_wired_in_the_dashboard(self):
        self.assertIn("AUDIT[0].rent_permission = lambda: audit_mod.rent_permission(cfg())", self.src)
        self.assertIn("AUDIT[0].has_switch = not PACKAGED", self.src)
        self.assertIn('"assign_workers": True', self.src)          # the default the switch-less app writes

    def run_pass(self, perms):
        audit_mod._status.update(ok=None, at=0, error=None, hint=None, renamed=[])
        au = audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db", "assign_workers": True}})
        au.track = lambda *a, **k: None
        cfg = {"api_permissions": perms}
        au.rent_permission = lambda: audit_mod.rent_permission(cfg)
        au.has_switch = False
        api = FakeApi(IDS[:3])
        au.sync(api, [{"id": r} for r in IDS[:3]])
        return api, dict(audit_mod._status)

    def test_read_key(self):
        api, st = self.run_pass({"rent": "read", "withdraw": "no"})
        self.assertEqual(api.puts, [])
        self.assertIsNone(st["error"])
        self.assertIn("solo lectura", st["hint"])

    def test_unknown_permissions_try_once_and_never_suggest_the_switch(self):
        api, st = self.run_pass({})
        self.assertEqual(len(api.puts), 3)
        self.assertNotIn("desactiva", st["error"])
        self.assertIn("address.mrr{#rnid}", st["error"])

    def test_setup_card(self):
        with open(os.path.join(ROOT, "www", "index.html")) as f:
            page = f.read()
        self.assertIn("<li data-vars><b>Rent: Yes</b>", page)
        self.assertIn("el usuario address.mrr{#rnid} y MRR le dará a cada alquiler su propio worker", page)


if __name__ == "__main__":
    unittest.main()
