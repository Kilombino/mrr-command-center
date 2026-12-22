"""Blacklist: rigs whose rental ended with the sad face or got a ticket, taken off by hand."""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import audit as audit_mod  # noqa: E402

NOW = int(time.time())
COLS = ("rental_id", "rig_id", "rig_name", "start_unix", "end_unix", "advertised_th", "mrr_average_th",
        "delivered_th", "pct", "verdict", "shares", "expected_shares", "paid", "currency", "address",
        "worker", "finished", "source")


def hist(**kw):
    """A finished rental (fake ids): 10 TH/s paid, 9 TH/s reached the gateway (90 %)."""
    h = {"rental_id": "1000001", "rig_id": "11", "rig_name": "Rig uno", "start_unix": NOW - 30 * 3600,
         "end_unix": NOW - 6 * 3600, "advertised_th": 10.0, "mrr_average_th": 9.9, "delivered_th": 9.0, "pct": 90.0,
         "verdict": "short", "shares": 9000, "expected_shares": 10000.0, "paid": "0.001", "currency": "BTC",
         "address": None, "worker": "mrr1000001", "finished": NOW - 6 * 3600, "source": "mrr"}
    h.update(kw)
    return h


def fresh():
    return audit_mod.Audit(tempfile.mkdtemp(), {"audit": {"db": "audit.db"}})


class BlacklistTest(unittest.TestCase):
    def test_ticket_mark_puts_the_rig_on_the_list(self):
        a = fresh()
        a.add_history(hist(pct=99.0, delivered_th=9.9, verdict="ok"))
        self.assertEqual(a.blacklist(), [])
        a.ticket_mark("1000001", True, "manual")
        bl = a.blacklist()
        self.assertEqual([(b["rig_id"], b["reasons"]) for b in bl], [("11", "ticket")])
        self.assertIn("blacklist", a.history())

    def test_backfill_takes_sad_rentals_and_tickets_but_not_good_or_shared(self):
        d = tempfile.mkdtemp()
        a = audit_mod.Audit(d, {"audit": {"db": "audit.db"}})
        a.add_history(hist())                                                     # sad: 90 %
        a.add_history(hist(rental_id="1000002", rig_id="12", pct=97.0, delivered_th=9.7, verdict="ok"))
        a.add_history(hist(rental_id="1000003", rig_id="13", verdict="shared"))   # mixed workers: no
        a.add_history(hist(rental_id="1000004", rig_id="14", pct=100.0, delivered_th=10.0, verdict="ok"))
        with a.db() as conn:
            conn.execute("INSERT INTO ticket_marks VALUES (?,?,?)", ("1000004", NOW, "manual"))
            conn.execute("DROP TABLE blacklist")
        a2 = audit_mod.Audit(d, {"audit": {"db": "audit.db"}})                  # the table is new again
        got = {b["rig_id"]: b["reasons"] for b in a2.blacklist()}
        self.assertEqual(got, {"11": "sad", "14": "ticket"})

    def test_taken_off_stays_off_until_something_new(self):
        a = fresh()
        a.add_history(hist())
        a.ticket_mark("1000001", True, "panel", now=NOW - 100)
        self.assertEqual(len(a.blacklist()), 1)
        a.blacklist_set("11", on=False, now=NOW)
        self.assertEqual(a.blacklist(), [])
        # the same ticket marked again (older than the removal) does not bring it back
        a.ticket_mark("1000001", False)
        a.ticket_mark("1000001", True, "manual", now=NOW - 50)
        self.assertEqual(a.blacklist(), [])
        # a new ticket after the removal does
        a.add_history(hist(rental_id="1000009", end_unix=NOW + 10))
        self.assertTrue(a.blacklist_ticket("1000009", now=NOW + 20))
        self.assertEqual([b["rig_id"] for b in a.blacklist()], ["11"])

    def test_reasons_merge_and_keep_the_worst_pct(self):
        a = fresh()
        with a.db() as conn:
            a._blacklist_put(conn, "11", "Rig uno", "sad", "1000001", 80.0, NOW)
            a._blacklist_put(conn, "11", None, "ticket", "1000002", 92.0, NOW)
        b = a.blacklist()[0]
        self.assertEqual((b["reasons"], b["pct"], b["rig_name"], b["rental_id"]), ("sad,ticket", 80.0, "Rig uno", "1000002"))

    def test_manual_on_and_off(self):
        a = fresh()
        a.blacklist_set("77", "Otro rig", True)
        self.assertEqual([(b["rig_id"], b["reasons"]) for b in a.blacklist()], [("77", "manual")])
        a.blacklist_set("77", on=False)
        self.assertEqual(a.blacklist(), [])
        a.blacklist_set("77", "Otro rig", True)       # by hand again: back on
        self.assertEqual(len(a.blacklist()), 1)
        with self.assertRaises(ValueError):
            a.blacklist_set("", on=True)


class ImportExportTests(unittest.TestCase):
    """1.7.4: the list goes out as rig ids and comes back from a pasted or uploaded list."""

    def test_parse_separators_links_comments_and_repeats(self):
        ids, bad = audit_mod.parse_rig_ids("12, 13;14\t15\n"
                                           "https://www.miningrigrentals.com/rigs/388569\n"
                                           "16 # Rig dieciséis · ticket\n"
                                           "# only a comment\n12 013 foo 0 -5 1234567890123")
        self.assertEqual(ids, ["12", "13", "14", "15", "388569", "16"])     # 013 = 13, already there
        self.assertEqual(bad, ["foo", "0", "-5", "1234567890123"])

    def test_parse_empty_and_too_many(self):
        self.assertEqual(audit_mod.parse_rig_ids(""), ([], []))
        self.assertEqual(audit_mod.parse_rig_ids(None), ([], []))
        with self.assertRaises(ValueError):
            audit_mod.parse_rig_ids(" ".join(str(i) for i in range(1, audit_mod.MAX_IMPORT + 2)))

    def test_import_merges_and_never_wipes(self):
        a = fresh()
        a.blacklist_set("77", "Otro rig", True)
        r = a.blacklist_import("77 78 79 xx", dry_run=True)       # a preview saves nothing
        self.assertEqual((r["valid"], r["added"], r["present"], r["invalid_count"], r["saved"]), (3, 2, 1, 1, False))
        self.assertEqual(len(a.blacklist()), 1)
        r = a.blacklist_import("77 78 79 xx")
        self.assertEqual((r["added"], r["present"], r["removed"], r["total"], r["saved"]), (2, 1, 0, 3, True))
        got = {b["rig_id"]: b["reasons"] for b in a.blacklist()}
        self.assertEqual(got, {"77": "manual", "78": "import", "79": "import"})
        r = a.blacklist_import("80")                               # merge: the others stay
        self.assertEqual(r["total"], 4)
        self.assertEqual(len(a.blacklist()), 4)

    def test_import_of_a_rig_taken_off_puts_it_back(self):
        a = fresh()
        a.blacklist_set("77", "Otro rig", True)
        a.blacklist_set("77", on=False)
        a.blacklist_import("77")
        self.assertEqual([b["rig_id"] for b in a.blacklist()], ["77"])

    def test_replace_takes_off_what_is_not_in_the_list_and_keeps_it_off(self):
        a = fresh()
        for rig in ("1", "2", "3"):
            a.blacklist_set(rig, None, True)
        r = a.blacklist_import("3 4", replace=True, dry_run=True)
        self.assertEqual((r["added"], r["present"], r["removed"], r["total"]), (1, 1, 2, 2))
        self.assertEqual(len(a.blacklist()), 3)
        a.blacklist_import("3 4", replace=True)
        self.assertEqual(sorted(b["rig_id"] for b in a.blacklist()), ["3", "4"])
        # taken off by the replace: an old sad rental of rig 1 does not bring it back
        with a.db() as conn:
            a._blacklist_put(conn, "1", "Rig uno", "sad", "1000009", 50.0, NOW - 3600)
        self.assertEqual(sorted(b["rig_id"] for b in a.blacklist()), ["3", "4"])

    def test_import_needs_a_valid_id(self):
        with self.assertRaises(ValueError):
            fresh().blacklist_import("foo, bar")


if __name__ == "__main__":
    unittest.main()
