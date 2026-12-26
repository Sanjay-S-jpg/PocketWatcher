import os
import tempfile
import unittest
from pathlib import Path

import notify


class TestNotify(unittest.TestCase):
    def test_format_inr(self):
        self.assertEqual(notify.format_inr(1499.0), "₹1,499.00")
        self.assertEqual(notify.format_inr(12345.5), "₹12,345.50")

    def test_build_caption_with_and_without_previous(self):
        summary = {
            "current": 900.0,
            "change_abs": -100.0,
            "change_pct": -10.0,
            "lowest": 900.0,
            "usual": 1100.0,
        }
        text = notify.build_caption(
            "Watch",
            summary,
            1000.0,
            [{"rule": "target", "detail": "Target reached"}],
            looking_ahead=["Sale coming soon"],
        )
        self.assertIn("PRICE ALERT: Watch", text)
        self.assertIn("₹900.00", text)
        self.assertIn("-₹100.00 (-10.00%)", text)
        self.assertIn("Usual price (30-day median): ₹1,100.00", text)
        self.assertIn("Target: ₹1,000.00", text)
        self.assertIn("Sale coming soon", text)

        first = notify.build_caption(
            "Watch",
            {"current": 900.0, "change_abs": None, "change_pct": None, "lowest": 900.0, "usual": None},
            None,
            [{"rule": "lowest", "detail": "Lowest"}],
        )
        self.assertIn("no previous reading", first)

    def test_build_block_message(self):
        msg = notify.build_block_message("Item", "2026-12-26T13:00:00+05:30", "HTTP 429", 1499.0)
        self.assertIn("CHECK BLOCKED: Item", msg)
        self.assertIn("Reason: HTTP 429", msg)
        self.assertIn("Last known price: ₹1,499.00", msg)

    def test_build_domain_block_message_truncates_after_5(self):
        names = [f"Product {i}" for i in range(1, 8)]
        msg = notify.build_domain_block_message(
            "flipkart.com", "2026-12-26T13:00:00+05:30", "Rate limited (HTTP 429)", names
        )
        self.assertIn("SITE PAUSED: flipkart.com", msg)
        self.assertIn("Products affected: 7", msg)
        self.assertIn("- Product 1", msg)
        self.assertIn("- Product 5", msg)
        self.assertIn("...and 2 more", msg)
        self.assertNotIn("- Product 6", msg)

    def test_draw_chart(self):
        self.assertIsNone(notify.draw_chart("Empty", [], 500.0))
        self.assertIsNone(
            notify.draw_chart("Failed", [{"ok": 0, "price": None, "checked_at": "2026-12-26T13:00:00+05:30"}], 500.0)
        )
        with tempfile.TemporaryDirectory() as tmp:
            out = str(Path(tmp) / "chart.png")
            history = [
                {"ok": 1, "price": 1200.0, "checked_at": "2026-12-25T13:00:00+05:30"},
                {"ok": 1, "price": 900.0, "checked_at": "2026-12-26T13:00:00+05:30"},
            ]
            result = notify.draw_chart("Watch", history, 1000.0, output_path=out)
            self.assertEqual(result, out)
            self.assertTrue(os.path.exists(out))
            self.assertGreater(os.path.getsize(out), 0)


if __name__ == "__main__":
    unittest.main()
