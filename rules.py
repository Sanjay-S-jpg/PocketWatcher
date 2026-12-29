import re
from datetime import datetime, timedelta
from statistics import median

MIN_HISTORY_DAYS = 14
MEDIAN_WINDOW_DAYS = 30
DISCOUNT_FRACTION = 0.15
BROKEN_RUNS = 3

_BLOCK_ERROR_MARKERS = (
    "captcha",
    "robot check",
    "blocked by site",
    "rate limited",
    "too many requests",
    "access forbidden",
    "service unavailable",
    "site overloaded",
)

_TRANSIENT_HTTP_RE = re.compile(
    r"(?:^|\bfetch failed:\s*|\bhttp\s+)(?:403|429|502|503|504|529)\b"
    r"|\b(?:403|429|502|503|504|529)\s+(?:client|server)\s+error\b",
    re.I,
)


def _parse(ts):
    return datetime.fromisoformat(ts)


def _valid(history):
    return [row for row in history if row["ok"] and row["price"] is not None]


def is_out_of_stock_error(error):
    text = (error or "").lower()
    return "out of stock" in text or "currently unavailable" in text


def is_ignored_broken_error(error):
    """Errors caused by blocks, rate limits, temporary HTTP errors, or circuit-breaker skips."""
    text = (error or "").strip().lower()
    if not text:
        return False
    if text.startswith("skipped:") and "earlier in this run" in text:
        return True
    if any(marker in text for marker in _BLOCK_ERROR_MARKERS):
        return True
    return bool(_TRANSIENT_HTTP_RE.search(text))


def _span_days(valid):
    if len(valid) < 2:
        return 0.0
    return (_parse(valid[-1]["checked_at"]) - _parse(valid[0]["checked_at"])).total_seconds() / 86400


def _median_window(valid):
    cutoff = _parse(valid[-1]["checked_at"]) - timedelta(days=MEDIAN_WINDOW_DAYS)
    return [row["price"] for row in valid if _parse(row["checked_at"]) >= cutoff]


def summarize(history):
    valid = _valid(history)
    info = {
        "current": None,
        "previous": None,
        "change_abs": None,
        "change_pct": None,
        "lowest": None,
        "usual": None,
        "span_days": 0.0,
        "readings": len(valid),
    }
    if not valid:
        return info

    current = valid[-1]["price"]
    previous = valid[-2]["price"] if len(valid) >= 2 else None
    change_abs = current - previous if previous is not None else None
    change_pct = (change_abs / previous * 100) if previous else None
    window = _median_window(valid)

    info.update(
        current=current,
        previous=previous,
        change_abs=change_abs,
        change_pct=change_pct,
        lowest=min(row["price"] for row in valid),
        usual=median(window) if window else None,
        span_days=_span_days(valid),
    )
    return info


def evaluate(history, target_price):
    if not history:
        return []

    last = history[-1]
    if not last["ok"] or last["price"] is None:
        last_error = last.get("error")
        if is_out_of_stock_error(last_error) or is_ignored_broken_error(last_error):
            return []
        trailing = 0
        for row in reversed(history):
            if row["ok"] and row["price"] is not None:
                break
            row_error = row.get("error")
            if is_out_of_stock_error(row_error):
                break
            if is_ignored_broken_error(row_error):
                continue
            trailing += 1
        if trailing >= BROKEN_RUNS:
            return [
                {
                    "rule": "broken",
                    "detail": f"Tracker broken: the last {trailing} checks could not read the price.",
                }
            ]
        return []

    valid = _valid(history)
    current = valid[-1]["price"]
    triggered = []

    if target_price is not None and current <= target_price:
        triggered.append(
            {
                "rule": "target",
                "detail": f"Target reached: \u20b9{current:,.2f} is at or below your target of \u20b9{target_price:,.2f}.",
            }
        )

    if _span_days(valid) >= MIN_HISTORY_DAYS:
        window = _median_window(valid)
        if window:
            usual = median(window)
            threshold = usual * (1 - DISCOUNT_FRACTION)
            if current <= threshold:
                below = (usual - current) / usual * 100
                triggered.append(
                    {
                        "rule": "discount",
                        "detail": (
                            f"Unusual discount: \u20b9{current:,.2f} is {below:.1f}% below "
                            f"the 30-day median of \u20b9{usual:,.2f}."
                        ),
                    }
                )

        prior = [row["price"] for row in valid[:-1]]
        if prior and current < min(prior):
            triggered.append(
                {
                    "rule": "lowest",
                    "detail": (
                        f"Lowest price seen: \u20b9{current:,.2f} beats the previous "
                        f"lowest of \u20b9{min(prior):,.2f} across {len(prior)} earlier readings."
                    ),
                }
            )

    return triggered
