import argparse
import csv
import hashlib
import re
import sys
import threading
import webbrowser
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from flask import Flask, jsonify, render_template, request

import database as db
import main as tracker
import rules
import scrapers

BASE_DIR = Path(__file__).resolve().parent
CSV_LOCK = threading.Lock()
FIELDNAMES = ["product_id", "name", "url", "target_price"]

AMAZON_ASIN_PATTERNS = [
    re.compile(r"/dp/([A-Z0-9]{10})", re.I),
    re.compile(r"/gp/product/([A-Z0-9]{10})", re.I),
    re.compile(r"/product/([A-Z0-9]{10})", re.I),
]

app = Flask(__name__)
app.json.ensure_ascii = False


def _read_raw():
    with open(tracker.PRODUCTS_CSV, newline="", encoding="utf-8-sig") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def _write_raw(rows):
    with open(tracker.PRODUCTS_CSV, "w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) or "" for key in FIELDNAMES})


def _to_product(row):
    target_text = (row.get("target_price") or "").strip()
    try:
        target = float(target_text) if target_text else None
    except ValueError:
        target = None
    return {
        "product_id": (row.get("product_id") or "").strip(),
        "name": (row.get("name") or "").strip(),
        "url": (row.get("url") or "").strip(),
        "target_price": target,
    }


def _format_target(target):
    if target is None:
        return ""
    if float(target).is_integer():
        return str(int(target))
    return f"{target:.2f}"


def read_products():
    with CSV_LOCK:
        rows = _read_raw()
    products = [_to_product(row) for row in rows]
    return [p for p in products if p["product_id"] and p["url"]]


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "item"


def product_identity(url):
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    if host.startswith("www."):
        host = host[4:]

    if "amazon." in host:
        path = parsed.path + "/"
        for pattern in AMAZON_ASIN_PATTERNS:
            match = pattern.search(path)
            if match:
                return ("amazon", match.group(1).upper())
        return ("url", host + parsed.path.rstrip("/"))

    if "flipkart." in host:
        pid = parse_qs(parsed.query).get("pid", [None])[0]
        if pid:
            return ("flipkart", pid.upper())
        return ("url", host + parsed.path.rstrip("/"))

    return ("url", host + parsed.path.rstrip("/"))


def make_product_id(identity, existing_ids):
    kind, value = identity
    if kind == "amazon":
        base = f"amazon-{value.lower()}"
    elif kind == "flipkart":
        base = f"flipkart-{slugify(value)[:24]}"
    else:
        digest = hashlib.sha1(value.encode("utf-8")).hexdigest()[:6]
        tail = value.rstrip("/").split("/")[-1] or value.split("/")[0]
        base = f"{slugify(tail)[:32]}-{digest}"
    product_id = base
    counter = 2
    while product_id in existing_ids:
        product_id = f"{base}-{counter}"
        counter += 1
    return product_id


def snapshot(product):
    history = db.get_prices(product["product_id"])
    summary = rules.summarize(history)
    last = history[-1] if history else None
    return {
        "product_id": product["product_id"],
        "name": product["name"] or product["product_id"],
        "url": product["url"],
        "target_price": product["target_price"],
        "current": summary["current"],
        "previous": summary["previous"],
        "change_abs": summary["change_abs"],
        "change_pct": summary["change_pct"],
        "lowest": summary["lowest"],
        "usual": summary["usual"],
        "readings": summary["readings"],
        "last_checked": last["checked_at"] if last else None,
        "last_ok": bool(last["ok"]) if last else None,
        "last_price": last["price"] if last else None,
        "last_error": last.get("error") if last and not last["ok"] else None,
        "in_stock": (
            None
            if last is None
            else (
                True
                if last["ok"]
                else (False if rules.is_out_of_stock_error(last.get("error")) else None)
            )
        ),
    }


def _run_check(product):
    session = scrapers.make_session()
    try:
        return tracker.process_product(product, session)
    except Exception as exc:
        return {"ok": False, "price": None, "name": None, "error": str(exc), "alerts": []}


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/api/products")
def api_products():
    return jsonify({"products": [snapshot(p) for p in read_products()]})


@app.post("/api/products")
def api_add_product():
    payload = request.get_json(silent=True) or request.form
    url = str(payload.get("url") or "").strip()
    name = str(payload.get("name") or "").strip()
    target_raw = str(payload.get("target_price") or "").strip()

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return jsonify({"error": "Enter a valid link starting with http:// or https://"}), 400

    target = None
    if target_raw:
        try:
            target = float(target_raw)
        except ValueError:
            return jsonify({"error": "Target price must be a number."}), 400
        if target <= 0:
            return jsonify({"error": "Target price must be greater than 0."}), 400

    identity = product_identity(url)
    if identity is None:
        return jsonify({"error": "Could not understand that link."}), 400

    with CSV_LOCK:
        rows = _read_raw()
        existing = {product_identity((row.get("url") or "").strip()) for row in rows}
        if identity in existing:
            return jsonify({"error": "That product is already in your list."}), 409
        existing_ids = {(row.get("product_id") or "").strip() for row in rows}
        product = {
            "product_id": make_product_id(identity, existing_ids),
            "name": name,
            "url": url,
            "target_price": target,
        }
        rows.append(
            {
                "product_id": product["product_id"],
                "name": product["name"],
                "url": product["url"],
                "target_price": _format_target(target),
            }
        )
        _write_raw(rows)

    check = _run_check(product)

    if not product["name"] and check.get("name"):
        product["name"] = check["name"]
    if check.get("resolved_url"):
        product["url"] = check["resolved_url"]
    if (check.get("name") and product["name"] == check["name"]) or check.get("resolved_url"):
        with CSV_LOCK:
            rows = _read_raw()
            for row in rows:
                if (row.get("product_id") or "").strip() == product["product_id"]:
                    if product["name"] and not (row.get("name") or "").strip():
                        row["name"] = product["name"]
                    if check.get("resolved_url"):
                        row["url"] = check["resolved_url"]
            _write_raw(rows)

    return jsonify({"product": snapshot(product), "check": check}), 201


@app.delete("/api/products/<product_id>")
def api_delete_product(product_id):
    with CSV_LOCK:
        rows = _read_raw()
        keep = [row for row in rows if (row.get("product_id") or "").strip() != product_id]
        if len(keep) == len(rows):
            return jsonify({"error": "Product not found."}), 404
        _write_raw(keep)
    return jsonify({"deleted": product_id})


@app.post("/api/products/<product_id>/check")
def api_check_product(product_id):
    products = read_products()
    product = next((p for p in products if p["product_id"] == product_id), None)
    if not product:
        return jsonify({"error": "Product not found."}), 404
    check = _run_check(product)
    if not product["name"] and check.get("name"):
        product["name"] = check["name"]
    if check.get("resolved_url"):
        product["url"] = check["resolved_url"]
    if (check.get("name") and product["name"] == check["name"]) or check.get("resolved_url"):
        with CSV_LOCK:
            rows = _read_raw()
            for row in rows:
                if (row.get("product_id") or "").strip() == product_id:
                    if product["name"] and not (row.get("name") or "").strip():
                        row["name"] = product["name"]
                    if check.get("resolved_url"):
                        row["url"] = check["resolved_url"]
            _write_raw(rows)
    return jsonify({"check": check, "product": snapshot(product)})


@app.post("/api/check-all")
def api_check_all():
    products = read_products()
    alerts = []
    errors = []
    for product in products:
        result = _run_check(product)
        alerts.extend(result.get("alerts") or [])
        if not result.get("ok"):
            errors.append({"product_id": product["product_id"], "error": result.get("error")})
    return jsonify(
        {
            "checked": len(products),
            "alerts": alerts,
            "errors": errors,
            "products": [snapshot(p) for p in read_products()],
        }
    )


def start(host="127.0.0.1", port=5000, open_browser=True):
    tracker.setup_logging()
    db.init_db()
    url = f"http://{host}:{port}"
    if sys.stdout is not None:
        print(f"ProdEstimator dashboard running at {url}  (Ctrl+C to stop)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host=host, port=port, debug=False, use_reloader=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Local ProdEstimator dashboard")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=5000)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    start(args.host, args.port, open_browser=not args.no_browser)
