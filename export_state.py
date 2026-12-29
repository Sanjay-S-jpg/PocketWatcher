import json
import sys
from datetime import datetime
from pathlib import Path

import database as db
import main as tracker
import rules

BASE_DIR = Path(__file__).resolve().parent


def product_state(product):
    history = db.get_prices(product["product_id"])
    summary = rules.summarize(history)
    last = history[-1] if history else None
    last_error = last.get("error") if last and not last["ok"] else None
    if last is None:
        in_stock = None
    elif last["ok"]:
        in_stock = True
    elif rules.is_out_of_stock_error(last_error):
        in_stock = False
    else:
        in_stock = None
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
        "last_error": last_error,
        "in_stock": in_stock,
    }


def build_state():
    return {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "products": [product_state(product) for product in tracker.load_products()],
    }


def main():
    output = Path(sys.argv[1]) if len(sys.argv) > 1 else BASE_DIR / "state" / "state.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    state = build_state()
    output.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {output} ({len(state['products'])} products)")


if __name__ == "__main__":
    main()
