import gc
import sqlite3
import tempfile
import unittest
from pathlib import Path

import database as db


class TestDatabase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "test.db"
        db.init_db(self.db_path)

    def tearDown(self):
        gc.collect()
        self.tmp.cleanup()

    def test_save_and_get_prices_ordered(self):
        db.save_price("p1", 500.0, ok=True, checked_at="2026-12-02T10:00:00+05:30", db_path=self.db_path)
        db.save_price("p1", 600.0, ok=True, checked_at="2026-12-01T10:00:00+05:30", db_path=self.db_path)
        db.save_price("p1", None, ok=False, checked_at="2026-12-03T10:00:00+05:30", db_path=self.db_path, error="timeout")

        rows = db.get_prices("p1", db_path=self.db_path)
        self.assertEqual(len(rows), 3)
        self.assertEqual([r["price"] for r in rows], [600.0, 500.0, None])
        self.assertEqual(rows[2]["error"], "timeout")

        limited = db.get_prices("p1", limit=2, db_path=self.db_path)
        self.assertEqual([r["checked_at"][:10] for r in limited], ["2026-12-02", "2026-12-03"])

    def test_get_last_price_ignores_failures(self):
        self.assertIsNone(db.get_last_price("p1", db_path=self.db_path))
        db.save_price("p1", 999.0, ok=True, checked_at="2026-12-01T10:00:00+05:30", db_path=self.db_path)
        db.save_price("p1", None, ok=False, checked_at="2026-12-02T10:00:00+05:30", db_path=self.db_path, error="429")

        last = db.get_last_price("p1", db_path=self.db_path)
        self.assertEqual(last["price"], 999.0)
        self.assertEqual(last["checked_at"], "2026-12-01T10:00:00+05:30")

    def test_alert_deduplication_by_product_rule_and_day(self):
        self.assertFalse(db.alert_already_sent("p1", "target", "2026-12-26", db_path=self.db_path))
        db.record_alert("p1", "target", 499.0, sent_at="2026-12-26T13:00:00+05:30", db_path=self.db_path)

        self.assertTrue(db.alert_already_sent("p1", "target", "2026-12-26", db_path=self.db_path))
        self.assertFalse(db.alert_already_sent("p1", "target", "2026-12-27", db_path=self.db_path))
        self.assertFalse(db.alert_already_sent("p1", "lowest", "2026-12-26", db_path=self.db_path))
        self.assertFalse(db.alert_already_sent("p2", "target", "2026-12-26", db_path=self.db_path))

    def test_domain_scope_alert_dedup(self):
        db.record_alert("domain:flipkart.com", "blocked_429", 0.0, sent_at="2026-12-26T13:00:00+05:30", db_path=self.db_path)
        self.assertTrue(db.alert_already_sent("domain:flipkart.com", "blocked_429", "2026-12-26", db_path=self.db_path))
        self.assertFalse(db.alert_already_sent("domain:amazon.in", "blocked_429", "2026-12-26", db_path=self.db_path))

    def test_init_db_migrates_missing_error_column(self):
        old_db = Path(self.tmp.name) / "old.db"
        conn = sqlite3.connect(old_db)
        conn.execute(
            "CREATE TABLE prices (id INTEGER PRIMARY KEY, product_id TEXT, price REAL, checked_at TEXT, ok INTEGER)"
        )
        conn.commit()
        conn.close()

        db.init_db(old_db)
        conn = sqlite3.connect(old_db)
        try:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(prices)")}
        finally:
            conn.close()
        self.assertIn("error", cols)


if __name__ == "__main__":
    unittest.main()
