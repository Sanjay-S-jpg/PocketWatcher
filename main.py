import csv
import logging
import os
import sys
import time
from pathlib import Path

import database as db
import notify
import predictions
import rules
import scrapers

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_CSV = BASE_DIR / "products.csv"
LOG_PATH = BASE_DIR / "tracker.log"
PRODUCT_DELAY_SECONDS = 3
log = logging.getLogger("price_tracker")


def setup_logging():
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%Y-%m-%d %H:%M:%S")
    log.setLevel(logging.INFO)
    log.handlers.clear()

    file_handler = logging.FileHandler(LOG_PATH, encoding="utf-8")
    file_handler.setFormatter(formatter)
    log.addHandler(file_handler)

    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        stream_handler = logging.StreamHandler(sys.stdout)
        stream_handler.setFormatter(formatter)
        log.addHandler(stream_handler)


def load_products(path=PRODUCTS_CSV):
    products = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            product_id = (row.get("product_id") or "").strip()
            url = (row.get("url") or "").strip()
            if not product_id or not url:
                continue
            target_text = (row.get("target_price") or "").strip()
            products.append(
                {
                    "product_id": product_id,
                    "name": (row.get("name") or "").strip(),
                    "url": url,
                    "target_price": float(target_text) if target_text else None,
                }
            )
    return products


def _backfill_name(product, scraped_name):
    if product["name"] or not scraped_name:
        return
    product["name"] = scraped_name
    with open(PRODUCTS_CSV, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or ["product_id", "name", "url", "target_price"]
        rows = list(reader)
    changed = False
    for row in rows:
        if (row.get("product_id") or "").strip() == product["product_id"] and not (row.get("name") or "").strip():
            row["name"] = scraped_name
            changed = True
    if changed:
        with open(PRODUCTS_CSV, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key) or "" for key in fieldnames})


def _classify_block_error(error):
    text = (error or "").lower()
    if any(word in text for word in ("captcha", "robot check", "blocked by site")):
        return "captcha", "Blocked by CAPTCHA / robot check"
    if "429" in text:
        return "blocked_429", "Rate limited by site (HTTP 429)"
    if "403" in text:
        return "blocked_403", "Access forbidden by site (HTTP 403)"
    return None, None


def process_product(product, session):
    product_id = product["product_id"]
    result = scrapers.scrape(product["url"], session=session)
    _backfill_name(product, result.get("name"))
    ok = bool(result["ok"])
    price = result["price"] if ok else None
    error = None if ok else (result.get("error") or "unknown error")
    checked_at = db.save_price(product_id, price, ok=ok, error=error)

    status = f"{price:.2f}" if ok else f"FAILED ({error})"
    log.info("[%s] checked_at=%s price=%s", product_id, checked_at, status)

    history = db.get_prices(product_id)
    summary = rules.summarize(history)
    name = product["name"] or result["name"] or product_id
    alerts_sent = []

    if not ok:
        block_rule, block_reason = _classify_block_error(error)
        if block_rule:
            msg = notify.build_block_message(
                name,
                checked_at,
                block_reason,
                last_known_price=summary["current"],
            )
            try:
                notify.send_message(msg)
                db.record_alert(product_id, block_rule, summary["current"] or 0.0, checked_at)
                alerts_sent.append(block_rule)
                log.info("[%s] block notification sent: %s", product_id, block_reason)
            except Exception as notify_exc:
                log.error("[%s] failed to send block notification: %s", product_id, notify_exc)

    triggered = rules.evaluate(history, product["target_price"])
    today = checked_at[:10]
    new_rules = [
        item for item in triggered if not db.alert_already_sent(product_id, item["rule"], today)
    ]
    if not new_rules:
        return {
            "ok": ok,
            "price": price,
            "name": result.get("name"),
            "error": error,
            "alerts": alerts_sent,
        }

    caption = notify.build_caption(
        name,
        summary,
        product["target_price"],
        new_rules,
        looking_ahead=predictions.product_lines(history),
    )
    alert_price = summary["current"] if summary["current"] is not None else 0.0

    chart_path = notify.draw_chart(name, history, product["target_price"])
    try:
        if chart_path:
            notify.send_photo(chart_path, caption=caption)
            log.info("[%s] alert sent with graph: %s", product_id, ", ".join(i["rule"] for i in new_rules))
        else:
            notify.send_message(caption)
            log.info("[%s] alert sent (text only): %s", product_id, ", ".join(i["rule"] for i in new_rules))
    finally:
        if chart_path and os.path.exists(chart_path):
            os.remove(chart_path)

    for item in new_rules:
        db.record_alert(product_id, item["rule"], alert_price, checked_at)
    return {
        "ok": ok,
        "price": price,
        "name": result.get("name"),
        "error": error,
        "alerts": alerts_sent + [i["rule"] for i in new_rules],
    }


def main():
    setup_logging()
    db.init_db()
    products = load_products()
    if not products:
        log.warning("No products found in products.csv")
        return 0

    errors = 0
    session = scrapers.make_session()
    for index, product in enumerate(products):
        if index > 0 and PRODUCT_DELAY_SECONDS > 0:
            time.sleep(PRODUCT_DELAY_SECONDS)
        try:
            process_product(product, session)
        except Exception as exc:
            errors += 1
            log.error("[%s] ERROR: %s", product["product_id"], exc)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
