import sqlite3
from datetime import datetime
from pathlib import Path

DB_PATH = Path(__file__).with_name("prices.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS prices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    price REAL,
    checked_at TEXT NOT NULL,
    ok INTEGER NOT NULL,
    error TEXT
);
CREATE INDEX IF NOT EXISTS idx_prices_product_time
    ON prices(product_id, checked_at);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    product_id TEXT NOT NULL,
    rule TEXT NOT NULL,
    price REAL NOT NULL,
    sent_at TEXT NOT NULL,
    alert_day TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_alerts_product_rule_day
    ON alerts(product_id, rule, alert_day);
"""


def connect(db_path=DB_PATH):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    return conn


def init_db(db_path=DB_PATH):
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(prices)")}
        if "error" not in columns:
            conn.execute("ALTER TABLE prices ADD COLUMN error TEXT")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def save_price(product_id, price, ok=True, checked_at=None, db_path=DB_PATH, error=None):
    checked_at = checked_at or now_iso()
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO prices (product_id, price, checked_at, ok, error) VALUES (?, ?, ?, ?, ?)",
            (product_id, price, checked_at, 1 if ok else 0, None if ok else error),
        )
    return checked_at


def get_prices(product_id, limit=None, db_path=DB_PATH):
    query = "SELECT price, checked_at, ok, error FROM prices WHERE product_id = ? ORDER BY checked_at"
    params = [product_id]
    if limit is not None:
        query = (
            "SELECT price, checked_at, ok, error FROM ("
            "SELECT price, checked_at, ok, error FROM prices WHERE product_id = ? "
            "ORDER BY checked_at DESC LIMIT ?"
            ") ORDER BY checked_at"
        )
        params.append(limit)
    with connect(db_path) as conn:
        return [dict(row) for row in conn.execute(query, params)]


def get_last_price(product_id, db_path=DB_PATH):
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT price, checked_at FROM prices "
            "WHERE product_id = ? AND ok = 1 ORDER BY checked_at DESC LIMIT 1",
            (product_id,),
        ).fetchone()
    return dict(row) if row else None


def alert_already_sent(product_id, rule, alert_day, db_path=DB_PATH):
    with connect(db_path) as conn:
        row = conn.execute(
            "SELECT 1 FROM alerts WHERE product_id = ? AND rule = ? AND alert_day = ? LIMIT 1",
            (product_id, rule, alert_day),
        ).fetchone()
    return row is not None


def record_alert(product_id, rule, price, sent_at=None, db_path=DB_PATH):
    sent_at = sent_at or now_iso()
    alert_day = sent_at[:10]
    with connect(db_path) as conn:
        conn.execute(
            "INSERT INTO alerts (product_id, rule, price, sent_at, alert_day) "
            "VALUES (?, ?, ?, ?, ?)",
            (product_id, rule, price, sent_at, alert_day),
        )
    return sent_at
