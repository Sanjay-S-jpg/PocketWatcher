import csv
import logging
import os
import re
import sys
import time
from collections import defaultdict, deque
from pathlib import Path
from urllib.parse import urlparse

import database as db
import notify
import predictions
import rules
import scrapers

BASE_DIR = Path(__file__).resolve().parent
PRODUCTS_CSV = BASE_DIR / "products.csv"
LOG_PATH = BASE_DIR / "tracker.log"
RAW_HTML_DIR = BASE_DIR / "raw_html"
PRODUCT_DELAY_SECONDS = 8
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


def _backfill_url(product, resolved_url):
    if not resolved_url or resolved_url == product.get("url"):
        return
    product["url"] = resolved_url
    with open(PRODUCTS_CSV, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or ["product_id", "name", "url", "target_price"]
        rows = list(reader)
    changed = False
    for row in rows:
        if (row.get("product_id") or "").strip() == product["product_id"] and (row.get("url") or "").strip() != resolved_url:
            row["url"] = resolved_url
            changed = True
    if changed:
        with open(PRODUCTS_CSV, "w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: row.get(key) or "" for key in fieldnames})


def domain_key(url):
    return scrapers.canonical_domain(url)


def _raw_host(url):
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host or "unknown"


def interleave_by_domain(products):
    """Round-robin products across domains to avoid back-to-back hits on one host."""
    buckets = defaultdict(deque)
    order = []
    for product in products:
        domain = domain_key(product.get("url"))
        if domain not in buckets:
            order.append(domain)
        buckets[domain].append(product)

    interleaved = []
    while True:
        added = False
        for domain in order:
            if buckets[domain]:
                interleaved.append(buckets[domain].popleft())
                added = True
        if not added:
            break
    return interleaved


def _classify_block_error(error, blocked_code=None):
    if blocked_code == "captcha":
        return "captcha", "Blocked by CAPTCHA / robot check"
    if blocked_code == "blocked_429":
        return "blocked_429", "Rate limited by site (HTTP 429)"
    if blocked_code == "blocked_403":
        return "blocked_403", "Access forbidden by site (HTTP 403)"
    if blocked_code == "blocked_529":
        return "blocked_529", "Site overloaded / blocked short link (HTTP 529)"
    text = (error or "").lower()
    if any(word in text for word in ("captcha", "robot check", "blocked by site")):
        return "captcha", "Blocked by CAPTCHA / robot check"
    if "429" in text:
        return "blocked_429", "Rate limited by site (HTTP 429)"
    if "403" in text:
        return "blocked_403", "Access forbidden by site (HTTP 403)"
    if "529" in text:
        return "blocked_529", "Site overloaded / blocked short link (HTTP 529)"
    return None, None


def _save_raw_html(name, html, checked_at, rules_triggered):
    if not html:
        return None
    safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" ._")[:80] or "product"
    stamp = checked_at[:19].replace(":", "").replace("T", "_")
    rule_tag = "-".join(rules_triggered)
    try:
        RAW_HTML_DIR.mkdir(parents=True, exist_ok=True)
        path = RAW_HTML_DIR / f"{safe_name}_{stamp}_{rule_tag}.html"
        path.write_text(html, encoding="utf-8")
        return path
    except Exception as exc:
        log.warning("Failed to save raw HTML snapshot for %s: %s", name, exc)
        return None


def _finalize_product(
    product,
    ok,
    price,
    error,
    scraped_name=None,
    block_info=None,
    notify_on_block=True,
    raw_html=None,
):
    product_id = product["product_id"]
    _backfill_name(product, scraped_name)
    checked_at = db.save_price(product_id, price, ok=ok, error=error)

    status = f"{price:.2f}" if ok else f"FAILED ({error})"
    log.info("[%s] checked_at=%s price=%s", product_id, checked_at, status)

    history = db.get_prices(product_id)
    summary = rules.summarize(history)
    name = product["name"] or scraped_name or product_id
    alerts_sent = []
    today = checked_at[:10]

    if not ok and notify_on_block and block_info:
        block_rule, block_reason = block_info
        if not db.alert_already_sent(product_id, block_rule, today):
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
    new_rules = [
        item for item in triggered if not db.alert_already_sent(product_id, item["rule"], today)
    ]
    if not new_rules:
        return {
            "ok": ok,
            "price": price,
            "name": scraped_name,
            "error": error,
            "alerts": alerts_sent,
            "blocked": block_info,
            "checked_at": checked_at,
        }

    price_rules = [item["rule"] for item in new_rules if item["rule"] != "broken"]
    if price_rules and raw_html:
        saved_html = _save_raw_html(name, raw_html, checked_at, price_rules)
        if saved_html:
            log.info("[%s] saved raw HTML snapshot: %s", product_id, saved_html)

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
        "name": scraped_name,
        "error": error,
        "alerts": alerts_sent + [i["rule"] for i in new_rules],
        "blocked": block_info,
        "checked_at": checked_at,
    }


def process_product(product, session, notify_on_block=True):
    result = scrapers.scrape(product["url"], session=session)
    resolved_url = result.get("resolved_url")
    if resolved_url:
        _backfill_url(product, resolved_url)
    ok = bool(result["ok"])
    price = result["price"] if ok else None
    error = None if ok else (result.get("error") or "unknown error")
    block_rule, block_reason = _classify_block_error(error, blocked_code=result.get("blocked"))
    block_info = (block_rule, block_reason) if (not ok and block_rule) else None
    outcome = _finalize_product(
        product,
        ok=ok,
        price=price,
        error=error,
        scraped_name=result.get("name"),
        block_info=block_info,
        notify_on_block=notify_on_block,
        raw_html=result.get("html"),
    )
    outcome["resolved_url"] = resolved_url
    return outcome


def _send_domain_block_summary(domain, block_rule, block_reason, checked_at, affected_names):
    today = checked_at[:10]
    scope_id = f"domain:{domain}"
    if db.alert_already_sent(scope_id, block_rule, today):
        log.info("[%s] domain block alert already sent today (%s) - skipping", domain, block_rule)
        return
    msg = notify.build_domain_block_message(domain, checked_at, block_reason, affected_names)
    try:
        notify.send_message(msg)
        db.record_alert(scope_id, block_rule, 0.0, checked_at)
        log.info("[%s] domain block summary sent: %s (%d products)", domain, block_reason, len(affected_names))
    except Exception as notify_exc:
        log.error("[%s] failed to send domain block summary: %s", domain, notify_exc)


def main():
    setup_logging()
    db.init_db()
    products = load_products()
    if not products:
        log.warning("No products found in products.csv")
        return 0

    ordered = interleave_by_domain(products)
    blocked_domains = {}
    errors = 0
    made_request = False
    session = scrapers.make_session()

    for product in ordered:
        domain = domain_key(product["url"])
        raw_host = _raw_host(product["url"])
        name = product["name"] or product["product_id"]

        blocked_key = (
            domain
            if domain in blocked_domains
            else (raw_host if raw_host in blocked_domains else None)
        )
        if blocked_key is not None:
            entry = blocked_domains[blocked_key]
            entry["names"].append(name)
            try:
                _finalize_product(
                    product,
                    ok=False,
                    price=None,
                    error=f"skipped: {entry['reason']} on {blocked_key} earlier in this run",
                    block_info=(entry["rule"], entry["reason"]),
                    notify_on_block=False,
                )
            except Exception as exc:
                errors += 1
                log.error("[%s] ERROR: %s", product["product_id"], exc)
            continue

        if made_request and PRODUCT_DELAY_SECONDS > 0:
            time.sleep(PRODUCT_DELAY_SECONDS)
        made_request = True

        try:
            outcome = process_product(product, session, notify_on_block=False)
            if outcome.get("blocked"):
                block_rule, block_reason = outcome["blocked"]
                # Avoid pausing the canonical store domain when a short-link redirector fails on its own.
                circuit_domain = (
                    _raw_host(product["url"])
                    if scrapers.is_short_url(product["url"])
                    else domain_key(product["url"])
                )
                blocked_domains[circuit_domain] = {
                    "rule": block_rule,
                    "reason": block_reason,
                    "checked_at": outcome["checked_at"],
                    "names": [product["name"] or outcome.get("name") or product["product_id"]],
                }
                log.warning("[%s] circuit breaker tripped: %s (skipping remaining items)", circuit_domain, block_reason)
        except Exception as exc:
            errors += 1
            log.error("[%s] ERROR: %s", product["product_id"], exc)

    for domain, entry in blocked_domains.items():
        _send_domain_block_summary(
            domain,
            entry["rule"],
            entry["reason"],
            entry["checked_at"],
            entry["names"],
        )

    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
