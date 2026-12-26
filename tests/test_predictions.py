import unittest
from datetime import date, datetime, timedelta, timezone

import predictions


def make_daily_history(prices):
    tz = timezone(timedelta(hours=5, minutes=30))
    start = datetime(2026, 1, 1, 12, 0, tzinfo=tz)
    return [
        {"ok": 1, "price": price, "checked_at": (start + timedelta(days=i)).isoformat()}
        for i, price in enumerate(prices)
    ]


class TestSales(unittest.TestCase):
    def test_next_sale_upcoming_and_active(self):
        upcoming = predictions.next_sale(date(2026, 1, 10))
        self.assertEqual(upcoming["name"], "Republic Day Sale")
        self.assertFalse(upcoming["active"])
        self.assertEqual(upcoming["days_until"], 4)

        active = predictions.next_sale(date(2026, 1, 16))
        self.assertEqual(active["name"], "Republic Day Sale")
        self.assertTrue(active["active"])

    def test_next_sale_year_rollover(self):
        sale = predictions.next_sale(date(2026, 12, 30))
        self.assertEqual(sale["name"], "New Year Sale")
        self.assertTrue(sale["active"])
        self.assertEqual(sale["end"], date(2027, 1, 2))

    def test_sale_hint_mentions_low_confidence(self):
        hint = predictions.sale_hint(date(2026, 1, 10))
        self.assertIn("low confidence", hint.lower())


class TestDips(unittest.TestCase):
    def test_no_data(self):
        self.assertEqual(predictions.analyze_dips([])["status"], "no_data")
        self.assertIn("no price readings", predictions.dip_hint([]))

    def test_warming_up_under_60_days(self):
        history = make_daily_history([1000.0] * 30)
        info = predictions.analyze_dips(history)
        self.assertEqual(info["status"], "warming_up")
        self.assertIn("still collecting data", predictions.dip_hint(history))

    def test_few_dips(self):
        prices = [1000.0] * 70
        prices[40] = 800.0  # only 1 dip episode
        history = make_daily_history(prices)
        info = predictions.analyze_dips(history)
        self.assertEqual(info["status"], "few_dips")
        self.assertEqual(len(info["episodes"]), 1)

    def test_detects_multiple_dip_episodes(self):
        prices = [1000.0] * 90
        for start in (20, 45, 70):
            prices[start] = 800.0
            prices[start + 1] = 800.0
        history = make_daily_history(prices)
        info = predictions.analyze_dips(history)
        self.assertEqual(info["status"], "ok")
        self.assertEqual(len(info["episodes"]), 3)
        self.assertIsNotNone(info["dips_per_month"])
        self.assertAlmostEqual(info["avg_gap_days"], 25.0)
        self.assertIsNotNone(info["next_dip"])
        hint = predictions.dip_hint(history)
        self.assertIn("3 dips", hint)
        self.assertIn("low confidence", hint.lower())

    def test_product_lines_returns_sale_and_dip_hints(self):
        lines = predictions.product_lines([], today=date(2026, 1, 10))
        self.assertEqual(len(lines), 2)


if __name__ == "__main__":
    unittest.main()
