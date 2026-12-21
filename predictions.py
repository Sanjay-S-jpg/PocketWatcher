import sys
from datetime import date, datetime, timedelta
from statistics import median

import database as db
import notify

WARMUP_DAYS = 60
MIN_EPISODES = 3
DIP_FRACTION = 0.10
BASELINE_WINDOW_DAYS = 30
MIN_BASELINE_READINGS = 5

SALE_EVENTS = [
    ("New Year Sale", 12, 28, 1, 2),
    ("Republic Day Sale", 1, 14, 1, 20),
    ("Holi Sale", 3, 5, 3, 10),
    ("Mid-Year / Prime Day Sale", 7, 15, 7, 20),
    ("Freedom Sale", 8, 5, 8, 10),
    ("Great Indian Festival / Big Billion Days", 9, 28, 10, 8),
    ("Diwali / Black Friday Sale", 11, 18, 11, 28),
]


def _fmt_day(day):
    return f"{day.day} {day.strftime('%b %Y')}"


def _fmt_range(start, end):
    if start == end:
        return _fmt_day(start)
    if start.year == end.year and start.month == end.month:
        return f"{start.day}-{_fmt_day(end)}"
    return f"{_fmt_day(start)} - {_fmt_day(end)}"


def next_sale(today=None):
    today = today or date.today()
    best = None
    for name, sm, sd, em, ed in SALE_EVENTS:
        for year in (today.year - 1, today.year, today.year + 1):
            start = date(year, sm, sd)
            end_year = year + 1 if (em, ed) < (sm, sd) else year
            end = date(end_year, em, ed)
            if end < today:
                continue
            candidate = {
                "name": name,
                "start": start,
                "end": end,
                "active": start <= today <= end,
                "days_until": max((start - today).days, 0),
            }
            if best is None or candidate["start"] < best["start"]:
                best = candidate
    return best


def sale_hint(today=None):
    today = today or date.today()
    sale = next_sale(today)
    if sale is None:
        return None
    window = _fmt_range(sale["start"], sale["end"])
    if sale["active"]:
        return (
            f"Likely big sale happening now: {sale['name']}, around {window} "
            f"(ends around {_fmt_day(sale['end'])}; low confidence)."
        )
    return (
        f"Next likely big sale: {sale['name']}, around {window} "
        f"({sale['days_until']} days away; low confidence - stores change sale dates)."
    )


def _parse(ts):
    return datetime.fromisoformat(ts)


def analyze_dips(history):
    valid = [row for row in history if row.get("ok") and row.get("price") is not None]
    result = {
        "status": "no_data",
        "span_days": 0.0,
        "readings": len(valid),
        "episodes": [],
        "dips_per_month": None,
        "avg_duration_days": None,
        "avg_depth_pct": None,
        "avg_gap_days": None,
        "next_dip": None,
    }
    if not valid:
        return result

    times = [_parse(row["checked_at"]) for row in valid]
    prices = [float(row["price"]) for row in valid]
    span_days = (times[-1] - times[0]).total_seconds() / 86400
    result["span_days"] = span_days
    if span_days < WARMUP_DAYS:
        result["status"] = "warming_up"
        return result

    gaps = [
        (times[i] - times[i - 1]).total_seconds() / 86400
        for i in range(1, len(times))
        if times[i] > times[i - 1]
    ]
    typical_gap = median(gaps) if gaps else 0.5

    episodes = []
    current = None
    for ts, price in zip(times, prices):
        window_start = ts - timedelta(days=BASELINE_WINDOW_DAYS)
        window = [p for t, p in zip(times, prices) if window_start <= t <= ts]
        baseline = median(window) if len(window) >= MIN_BASELINE_READINGS else None
        is_dip = baseline is not None and baseline > 0 and price <= baseline * (1 - DIP_FRACTION)
        if is_dip:
            depth = (baseline - price) / baseline * 100
            if current is None:
                current = {"start": ts, "end": ts, "min_price": price, "depth_pct": depth}
            else:
                current["end"] = ts
                current["min_price"] = min(current["min_price"], price)
                current["depth_pct"] = max(current["depth_pct"], depth)
        elif current is not None:
            current["duration_days"] = (
                (current["end"] - current["start"]).total_seconds() / 86400 + typical_gap
            )
            episodes.append(current)
            current = None
    if current is not None:
        current["duration_days"] = (
            (current["end"] - current["start"]).total_seconds() / 86400 + typical_gap
        )
        episodes.append(current)

    result["episodes"] = episodes
    if len(episodes) < MIN_EPISODES:
        result["status"] = "few_dips"
        return result

    starts = [episode["start"] for episode in episodes]
    between = [
        (starts[i] - starts[i - 1]).total_seconds() / 86400 for i in range(1, len(starts))
    ]
    avg_gap = sum(between) / len(between) if between else None

    result["status"] = "ok"
    result["dips_per_month"] = len(episodes) / (span_days / 30) if span_days else None
    result["avg_duration_days"] = sum(e["duration_days"] for e in episodes) / len(episodes)
    result["avg_depth_pct"] = sum(e["depth_pct"] for e in episodes) / len(episodes)
    result["avg_gap_days"] = avg_gap
    if avg_gap and avg_gap > 0:
        now = datetime.now().astimezone()
        nxt = starts[-1] + timedelta(days=avg_gap)
        while nxt <= now:
            nxt += timedelta(days=avg_gap)
        result["next_dip"] = nxt
    return result


def dip_hint(history, today=None):
    info = analyze_dips(history)
    if info["status"] == "no_data":
        return "Dip pattern: no price readings yet."
    if info["status"] == "warming_up":
        return (
            f"Dip pattern: still collecting data ({info['span_days']:.0f} of {WARMUP_DAYS} days); "
            "estimates unlock after a few months."
        )
    if info["status"] == "few_dips":
        return (
            f"Dip pattern: only {len(info['episodes'])} dip(s) of {DIP_FRACTION * 100:.0f}%+ below "
            f"the usual price in {info['span_days']:.0f} days; need at least {MIN_EPISODES} to estimate."
        )

    today = today or date.today()
    next_text = "unknown"
    if info["next_dip"] is not None:
        next_day = info["next_dip"].date()
        days = (next_day - today).days
        if days >= 0:
            next_text = f"in about {days} days (around {_fmt_day(next_day)})"
        else:
            next_text = f"around {_fmt_day(next_day)}"
    return (
        f"Dip pattern ({info['span_days']:.0f} days of data): {len(info['episodes'])} dips, roughly "
        f"{info['dips_per_month']:.1f} per month, lasting about {info['avg_duration_days']:.1f} day(s) "
        f"and {info['avg_depth_pct']:.0f}% below usual. Next dip estimated {next_text} "
        "- low confidence, based on this product's own history."
    )


def product_lines(history, today=None):
    lines = []
    hint = sale_hint(today)
    if hint:
        lines.append(hint)
    lines.append(dip_hint(history, today=today))
    return lines


def build_report(today=None):
    import main as app

    db.init_db()
    today = today or date.today()
    lines = [f"Looking ahead - {_fmt_day(today)}", "Estimates only, low confidence.", ""]
    for product in app.load_products():
        name = product["name"] or product["product_id"]
        history = db.get_prices(product["product_id"])
        lines.append(name)
        for line in product_lines(history, today=today):
            lines.append(f"- {line}")
        lines.append("")
    return "\n".join(lines).strip()


def main():
    if sys.stdout is not None:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    report = build_report()
    print(report)
    if "--send" in sys.argv:
        notify.send_message(report)
        print("\nSent to Telegram.")


if __name__ == "__main__":
    main()
