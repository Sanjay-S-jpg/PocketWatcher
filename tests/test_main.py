import gc
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import database as db
import main as tracker
import notify
import scrapers


@contextmanager
def closing_connect(path):
    conn = db.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()


class TestHelpers(unittest.TestCase):
    def test_domain_key(self):
        self.assertEqual(tracker.domain_key("https://www.flipkart.com/x"), "flipkart.com")
        self.assertEqual(tracker.domain_key("https://dl.flipkart.com/s/abc"), "flipkart.com")
        self.assertEqual(tracker.domain_key("https://amazon.in/dp/B000000001"), "amazon.in")
        self.assertEqual(tracker.domain_key("https://amzn.in/d/0gnqMJz5"), "amazon.in")
        self.assertEqual(tracker.domain_key(""), "unknown")

    def test_interleave_by_domain(self):
        products = [
            {"product_id": "f1", "url": "https://www.flipkart.com/1"},
            {"product_id": "f2", "url": "https://www.flipkart.com/2"},
            {"product_id": "f3", "url": "https://www.flipkart.com/3"},
            {"product_id": "a1", "url": "https://www.amazon.in/dp/1"},
            {"product_id": "a2", "url": "https://www.amazon.in/dp/2"},
        ]
        self.assertEqual(
            [p["product_id"] for p in tracker.interleave_by_domain(products)],
            ["f1", "a1", "f2", "a2", "f3"],
        )
        self.assertEqual(tracker.interleave_by_domain([]), [])

    def test_classify_block_error(self):
        self.assertEqual(tracker._classify_block_error("x", "captcha")[0], "captcha")
        self.assertEqual(tracker._classify_block_error("x", "blocked_429")[0], "blocked_429")
        self.assertEqual(tracker._classify_block_error("x", "blocked_403")[0], "blocked_403")
        self.assertEqual(tracker._classify_block_error("x", "blocked_529")[0], "blocked_529")
        self.assertEqual(tracker._classify_block_error("HTTP 429 Too Many")[0], "blocked_429")
        self.assertEqual(tracker._classify_block_error("529 Server Error")[0], "blocked_529")
        self.assertEqual(tracker._classify_block_error("Robot Check")[0], "captcha")
        self.assertEqual(tracker._classify_block_error("404 not found"), (None, None))

    def test_save_raw_html_sanitizes_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw_dir = Path(tmp) / "raw_html"
            with patch.object(tracker, "RAW_HTML_DIR", raw_dir):
                self.assertIsNone(tracker._save_raw_html("Item", "", "2026-12-26T13:00:00+05:30", ["target"]))
                path = tracker._save_raw_html(
                    'Ear (a): "White" / New*?', "<html>ok</html>", "2026-12-26T13:00:00+05:30", ["target", "lowest"]
                )
                self.assertTrue(path.exists())
                self.assertEqual(path.read_text(encoding="utf-8"), "<html>ok</html>")
                self.assertTrue(path.name.endswith("_2026-12-26_130000_target-lowest.html"))
                for bad in '<>:"/\\|?*':
                    self.assertNotIn(bad, path.name)


class TestCircuitBreakerAndSnapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_db = Path(self.tmp.name) / "test.db"
        self.tmp_log = Path(self.tmp.name) / "test.log"
        self.tmp_raw = Path(self.tmp.name) / "raw_html"
        db.init_db(self.tmp_db)
        # Ensure init_db connection is closed before teardown on Windows.
        self._orig_connect = db.connect

    def tearDown(self):
        # Close logging handlers pointing at temp log before deleting temp dir.
        for handler in list(tracker.log.handlers):
            handler.close()
            tracker.log.removeHandler(handler)
        gc.collect()
        self.tmp.cleanup()

    def _patched_connect(self, db_path=None):
        conn = self._orig_connect(self.tmp_db)
        return conn

    def test_circuit_breaker_skips_domain_and_dedups_summary_alert(self):
        products = [
            {"product_id": "f1", "name": "FK 1", "url": "https://www.flipkart.com/1?pid=1", "target_price": 100},
            {"product_id": "f2", "name": "FK 2", "url": "https://www.flipkart.com/2?pid=2", "target_price": 100},
            {"product_id": "f3", "name": "FK 3", "url": "https://www.flipkart.com/3?pid=3", "target_price": 100},
            {"product_id": "a1", "name": "AMZ 1", "url": "https://www.amazon.in/dp/B000000001", "target_price": 100},
            {"product_id": "a2", "name": "AMZ 2", "url": "https://www.amazon.in/dp/B000000002", "target_price": 100},
        ]
        scraped = []
        sent = []

        def fake_scrape(url, session=None):
            scraped.append(url)
            if "flipkart.com" in url:
                return {"ok": False, "name": None, "price": None, "error": "429", "blocked": "blocked_429", "html": None}
            return {"ok": True, "name": "Item", "price": 500.0, "error": None, "blocked": None, "html": "<html>ok</html>"}

        with patch.object(tracker, "LOG_PATH", self.tmp_log), patch.object(
            tracker, "RAW_HTML_DIR", self.tmp_raw
        ), patch.object(tracker, "PRODUCT_DELAY_SECONDS", 0), patch.object(
            tracker, "load_products", lambda: [dict(p) for p in products]
        ), patch.object(db, "DB_PATH", self.tmp_db), patch.object(
            scrapers, "scrape", fake_scrape
        ), patch.object(
            notify, "send_message", lambda msg, chat_id=None: sent.append(msg)
        ), patch.object(tracker, "_backfill_name", lambda p, n: None):
            # Force all db helpers in this test to use self.tmp_db cleanly.
            with patch.object(db, "save_price", lambda pid, price, ok=True, checked_at=None, error=None: self._save(pid, price, ok, checked_at, error)), \
                 patch.object(db, "get_prices", lambda pid, limit=None: db.get_prices.__wrapped__(pid, limit, self.tmp_db) if hasattr(db.get_prices, "__wrapped__") else self._get(pid)), \
                 patch.object(db, "alert_already_sent", lambda pid, rule, day: self._alert_exists(pid, rule, day)), \
                 patch.object(db, "record_alert", lambda pid, rule, price, sent_at=None: self._alert_add(pid, rule, price, sent_at)):
                self.assertEqual(tracker.main(), 0)
                self.assertEqual(sum("flipkart.com" in u for u in scraped), 1)
                self.assertEqual(sum("amazon.in" in u for u in scraped), 2)
                self.assertEqual(len(sent), 1)
                self.assertIn("SITE PAUSED: flipkart.com", sent[0])
                self.assertIn("Products affected: 3", sent[0])

                # Second run same day sends 0 duplicate domain summary alerts.
                scraped.clear()
                sent.clear()
                self.assertEqual(tracker.main(), 0)
                self.assertEqual(len(sent), 0)

                f2 = self._get("f2")
                self.assertEqual(len(f2), 2)
                self.assertIn("skipped:", f2[0]["error"])

    def test_raw_html_saved_only_when_price_rule_triggers(self):
        prod_hit = {"product_id": "t1", "name": "Hit Item", "url": "https://www.amazon.in/dp/B000000001", "target_price": 7000.0}
        prod_miss = {"product_id": "t2", "name": "Miss Item", "url": "https://www.amazon.in/dp/B000000002", "target_price": 5000.0}

        with patch.object(tracker, "RAW_HTML_DIR", self.tmp_raw), \
             patch.object(tracker, "LOG_PATH", self.tmp_log), \
             patch.object(db, "save_price", lambda pid, price, ok=True, checked_at=None, error=None: self._save(pid, price, ok, checked_at, error)), \
             patch.object(db, "get_prices", lambda pid, limit=None: self._get(pid)), \
             patch.object(db, "alert_already_sent", lambda pid, rule, day: self._alert_exists(pid, rule, day)), \
             patch.object(db, "record_alert", lambda pid, rule, price, sent_at=None: self._alert_add(pid, rule, price, sent_at)), \
             patch.object(notify, "send_photo", lambda *a, **kw: None), \
             patch.object(notify, "send_message", lambda *a, **kw: None), \
             patch.object(tracker, "_backfill_name", lambda p, n: None):

            with patch.object(scrapers, "scrape", lambda u, session=None: {"ok": True, "name": "Miss Item", "price": 6999.0, "error": None, "blocked": None, "html": "<html>miss</html>"}):
                out_miss = tracker.process_product(prod_miss, None)
            self.assertEqual(out_miss["alerts"], [])
            self.assertFalse(self.tmp_raw.exists())

            with patch.object(scrapers, "scrape", lambda u, session=None: {"ok": True, "name": "Hit Item", "price": 6999.0, "error": None, "blocked": None, "html": "<html>hit</html>"}):
                out_hit = tracker.process_product(prod_hit, None)
            self.assertIn("target", out_hit["alerts"])
            saved = list(self.tmp_raw.glob("*.html"))
            self.assertEqual(len(saved), 1)
            self.assertTrue(saved[0].name.startswith("Hit Item_"))
            self.assertEqual(saved[0].read_text(encoding="utf-8"), "<html>hit</html>")

    def test_single_product_block_alert_deduplicated(self):
        prod = {"product_id": "a1", "name": "AMZ", "url": "https://www.amazon.in/dp/B000000001", "target_price": 100.0}
        sent = []
        with patch.object(tracker, "LOG_PATH", self.tmp_log), \
             patch.object(db, "save_price", lambda pid, price, ok=True, checked_at=None, error=None: self._save(pid, price, ok, checked_at, error)), \
             patch.object(db, "get_prices", lambda pid, limit=None: self._get(pid)), \
             patch.object(db, "alert_already_sent", lambda pid, rule, day: self._alert_exists(pid, rule, day)), \
             patch.object(db, "record_alert", lambda pid, rule, price, sent_at=None: self._alert_add(pid, rule, price, sent_at)), \
             patch.object(scrapers, "scrape", lambda u, session=None: {"ok": False, "name": None, "price": None, "error": "captcha", "blocked": "captcha", "html": None}), \
             patch.object(notify, "send_message", lambda msg, chat_id=None: sent.append(msg)), \
             patch.object(tracker, "_backfill_name", lambda p, n: None):
            tracker.process_product(prod, None, notify_on_block=True)
            tracker.process_product(prod, None, notify_on_block=True)
        self.assertEqual(len(sent), 1)

    def test_short_link_529_does_not_pause_canonical_flipkart_domain(self):
        products = [
            {"product_id": "s1", "name": "Short FK", "url": "https://dl.flipkart.com/s/abc", "target_price": 100},
            {"product_id": "s2", "name": "Short FK 2", "url": "https://dl.flipkart.com/s/def", "target_price": 100},
            {"product_id": "f1", "name": "FK 1", "url": "https://www.flipkart.com/1?pid=1", "target_price": 100},
        ]
        scraped = []
        sent = []

        def fake_scrape(url, session=None):
            scraped.append(url)
            if "dl.flipkart.com" in url:
                return {"ok": False, "name": None, "price": None, "error": "529 Server Error", "blocked": "blocked_529", "html": None, "resolved_url": None}
            return {"ok": True, "name": "FK 1", "price": 500.0, "error": None, "blocked": None, "html": "<html>ok</html>", "resolved_url": None}

        with patch.object(tracker, "LOG_PATH", self.tmp_log), patch.object(
            tracker, "RAW_HTML_DIR", self.tmp_raw
        ), patch.object(tracker, "PRODUCT_DELAY_SECONDS", 0), patch.object(
            tracker, "load_products", lambda: [dict(p) for p in products]
        ), patch.object(scrapers, "scrape", fake_scrape), patch.object(
            notify, "send_message", lambda msg, chat_id=None: sent.append(msg)
        ), patch.object(tracker, "_backfill_name", lambda p, n: None), patch.object(
            db, "save_price", lambda pid, price, ok=True, checked_at=None, error=None: self._save(pid, price, ok, checked_at, error)
        ), patch.object(db, "get_prices", lambda pid, limit=None: self._get(pid)), patch.object(
            db, "alert_already_sent", lambda pid, rule, day: self._alert_exists(pid, rule, day)
        ), patch.object(db, "record_alert", lambda pid, rule, price, sent_at=None: self._alert_add(pid, rule, price, sent_at)):
            self.assertEqual(tracker.main(), 0)
            self.assertEqual(scraped, ["https://dl.flipkart.com/s/abc", "https://www.flipkart.com/1?pid=1"])
            self.assertEqual(len(sent), 1)
            self.assertIn("SITE PAUSED: dl.flipkart.com", sent[0])
            self.assertIn("Products affected: 2", sent[0])
            s2 = self._get("s2")
            self.assertEqual(len(s2), 1)
            self.assertIn("skipped:", s2[0]["error"])
            self.assertIn("dl.flipkart.com", s2[0]["error"])

    def _save(self, pid, price, ok, checked_at, error):
        checked_at = checked_at or db.now_iso()
        with closing_connect(self.tmp_db) as conn:
            conn.execute(
                "INSERT INTO prices (product_id, price, checked_at, ok, error) VALUES (?, ?, ?, ?, ?)",
                (pid, price, checked_at, 1 if ok else 0, None if ok else error),
            )
        return checked_at

    def _get(self, pid):
        with closing_connect(self.tmp_db) as conn:
            return [dict(r) for r in conn.execute(
                "SELECT price, checked_at, ok, error FROM prices WHERE product_id = ? ORDER BY checked_at",
                (pid,),
            )]

    def _alert_exists(self, pid, rule, day):
        with closing_connect(self.tmp_db) as conn:
            return conn.execute(
                "SELECT 1 FROM alerts WHERE product_id = ? AND rule = ? AND alert_day = ? LIMIT 1",
                (pid, rule, day),
            ).fetchone() is not None

    def _alert_add(self, pid, rule, price, sent_at=None):
        sent_at = sent_at or db.now_iso()
        with closing_connect(self.tmp_db) as conn:
            conn.execute(
                "INSERT INTO alerts (product_id, rule, price, sent_at, alert_day) VALUES (?, ?, ?, ?, ?)",
                (pid, rule, price, sent_at, sent_at[:10]),
            )
        return sent_at


if __name__ == "__main__":
    unittest.main()
