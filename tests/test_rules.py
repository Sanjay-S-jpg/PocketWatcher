import unittest
from datetime import datetime, timedelta, timezone

import rules


def make_row(days_ago, price, ok=True):
    ts = (datetime(2026, 12, 26, 12, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))) - timedelta(days=days_ago)).isoformat()
    return {"checked_at": ts, "price": price, "ok": 1 if ok else 0}


class TestSummarize(unittest.TestCase):
    def test_empty_and_failed_only(self):
        self.assertIsNone(rules.summarize([])["current"])
        self.assertEqual(rules.summarize([make_row(0, None, ok=False)])["readings"], 0)

    def test_single_reading(self):
        s = rules.summarize([make_row(0, 1000.0)])
        self.assertEqual(s["current"], 1000.0)
        self.assertIsNone(s["previous"])
        self.assertIsNone(s["change_abs"])
        self.assertEqual(s["lowest"], 1000.0)
        self.assertEqual(s["usual"], 1000.0)
        self.assertEqual(s["readings"], 1)

    def test_multiple_readings_and_30_day_median_window(self):
        history = [
            make_row(45, 5000.0),  # outside 30-day window
            make_row(20, 1000.0),
            make_row(10, 1100.0),
            make_row(1, 1200.0),
            make_row(0, 900.0),
        ]
        s = rules.summarize(history)
        self.assertEqual(s["current"], 900.0)
        self.assertEqual(s["previous"], 1200.0)
        self.assertEqual(s["change_abs"], -300.0)
        self.assertAlmostEqual(s["change_pct"], -25.0)
        self.assertEqual(s["lowest"], 900.0)
        self.assertEqual(s["usual"], 1050.0)  # median of [900, 1000, 1100, 1200]
        self.assertAlmostEqual(s["span_days"], 45.0)


class TestEvaluate(unittest.TestCase):
    def test_empty_history(self):
        self.assertEqual(rules.evaluate([], 500.0), [])

    def test_target_rule_hit_equal_and_miss(self):
        self.assertEqual([r["rule"] for r in rules.evaluate([make_row(0, 500.0)], 500.0)], ["target"])
        self.assertEqual([r["rule"] for r in rules.evaluate([make_row(0, 499.0)], 500.0)], ["target"])
        self.assertEqual(rules.evaluate([make_row(0, 501.0)], 500.0), [])
        self.assertEqual(rules.evaluate([make_row(0, 100.0)], None), [])

    def test_discount_and_lowest_require_14_days(self):
        short_history = [make_row(10, 1000.0), make_row(5, 1000.0), make_row(0, 500.0)]
        self.assertEqual(rules.evaluate(short_history, None), [])

        long_history = [
            make_row(20, 1000.0),
            make_row(15, 1000.0),
            make_row(10, 1000.0),
            make_row(5, 1000.0),
            make_row(0, 800.0),
        ]
        triggered = [r["rule"] for r in rules.evaluate(long_history, None)]
        self.assertIn("discount", triggered)
        self.assertIn("lowest", triggered)

    def test_broken_rule_triggers_at_3_consecutive_failures(self):
        two_fails = [make_row(2, 1000.0), make_row(1, None, ok=False), make_row(0, None, ok=False)]
        self.assertEqual(rules.evaluate(two_fails, 500.0), [])

        three_fails = two_fails + [make_row(0, None, ok=False)]
        res = rules.evaluate(three_fails, 500.0)
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["rule"], "broken")

    def test_failure_streak_resets_after_success(self):
        history = [
            make_row(3, None, ok=False),
            make_row(2, None, ok=False),
            make_row(1, 1000.0, ok=True),
            make_row(0, None, ok=False),
        ]
        self.assertEqual(rules.evaluate(history, 500.0), [])

    def test_out_of_stock_does_not_trigger_broken_alert(self):
        oos = "product currently unavailable (out of stock)"
        history = [
            {**make_row(2, None, ok=False), "error": oos},
            {**make_row(1, None, ok=False), "error": oos},
            {**make_row(0, None, ok=False), "error": oos},
        ]
        self.assertTrue(rules.is_out_of_stock_error(oos))
        self.assertEqual(rules.evaluate(history, 500.0), [])


if __name__ == "__main__":
    unittest.main()
