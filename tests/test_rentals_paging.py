import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import mrr_bot  # noqa: E402


class FakeMRR(mrr_bot.MRR):
    """MRR's /rental: 25 a page at most, whatever "limit" asks for."""

    def __init__(self, n, with_total=True):
        self.rows = [{"id": str(i)} for i in range(n)]
        self.with_total = with_total
        self.calls = []

    def call(self, method, endpoint, params=None, body=None, priority=None):
        self.calls.append(dict(params))
        start = int(params.get("start") or 0)
        page = self.rows[start:start + min(25, int(params["limit"]))]
        d = {"rentals": page, "returned": len(page), "start": start, "limit": 25}
        if self.with_total:
            d["total"] = str(len(self.rows))
        return d


class ActiveRentalsPaging(unittest.TestCase):
    def test_reads_past_the_first_page(self):
        api = FakeMRR(34)
        rows = api.active_rentals()
        self.assertEqual([r["id"] for r in rows], [str(i) for i in range(34)])
        self.assertEqual([c["start"] for c in api.calls], [0, 25])

    def test_exactly_one_page(self):
        api = FakeMRR(25)
        self.assertEqual(len(api.active_rentals()), 25)
        self.assertEqual(len(api.calls), 1)

    def test_none_running(self):
        api = FakeMRR(0)
        self.assertEqual(api.active_rentals(), [])
        self.assertEqual(len(api.calls), 1)

    def test_without_total_stops_at_a_short_page(self):
        api = FakeMRR(60, with_total=False)
        self.assertEqual(len(api.active_rentals()), 60)
        self.assertEqual([c["start"] for c in api.calls], [0, 25, 50])


if __name__ == "__main__":
    unittest.main()
