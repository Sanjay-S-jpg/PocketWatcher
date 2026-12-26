import os
import tempfile
from datetime import datetime
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import requests

ENV_PATH = Path(__file__).with_name(".env")
TELEGRAM_API = "https://api.telegram.org/bot{token}/{method}"


def load_env(path=ENV_PATH):
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def _token():
    load_env()
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing from .env")
    return token


def _chat_id(chat_id=None):
    load_env()
    chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
    if not chat_id:
        raise RuntimeError("TELEGRAM_CHAT_ID is missing from .env")
    return chat_id


def _telegram(method, **payload):
    resp = requests.post(
        TELEGRAM_API.format(token=_token(), method=method),
        data=payload,
        timeout=30,
    )
    resp.raise_for_status()
    body = resp.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram error: {body}")
    return body["result"]


def send_message(text, chat_id=None):
    return _telegram("sendMessage", chat_id=_chat_id(chat_id), text=text)


def send_photo(photo_path, caption=None, chat_id=None):
    with open(photo_path, "rb") as handle:
        files = {"photo": (Path(photo_path).name, handle, "image/png")}
        payload = {"chat_id": _chat_id(chat_id)}
        if caption:
            payload["caption"] = caption
        resp = requests.post(
            TELEGRAM_API.format(token=_token(), method="sendPhoto"),
            data=payload,
            files=files,
            timeout=60,
        )
    resp.raise_for_status()
    body = resp.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram error: {body}")
    return body["result"]


def format_inr(value):
    return f"\u20b9{value:,.2f}"


def build_caption(name, summary, target_price, triggered_rules, looking_ahead=None):
    lines = [f"PRICE ALERT: {name}", ""]
    if summary["current"] is not None:
        lines.append(f"Current price: {format_inr(summary['current'])}")
        if summary["change_abs"] is None:
            lines.append("Change since last check: no previous reading")
        else:
            sign = "+" if summary["change_abs"] >= 0 else "-"
            lines.append(
                f"Change since last check: {sign}{format_inr(abs(summary['change_abs']))} "
                f"({summary['change_pct']:+.2f}%)"
            )
        lines.append(f"Lowest seen: {format_inr(summary['lowest'])}")
        if summary["usual"] is not None:
            lines.append(f"Usual price (30-day median): {format_inr(summary['usual'])}")
    else:
        lines.append("Current price: unavailable")

    if target_price is not None:
        lines.append(f"Target: {format_inr(target_price)}")

    lines.append("")
    lines.append("Rules triggered:")
    for item in triggered_rules:
        lines.append(f"- {item['detail']}")

    if looking_ahead:
        lines.append("")
        lines.append("Looking ahead:")
        for line in looking_ahead:
            lines.append(f"- {line}")
    return "\n".join(lines)


def build_block_message(name, checked_at, error_reason, last_known_price=None):
    lines = [
        f"CHECK BLOCKED: {name}",
        "",
        f"Checked at: {checked_at}",
        f"Reason: {error_reason}",
    ]
    if last_known_price is not None:
        lines.append(f"Last known price: {format_inr(last_known_price)}")
    lines.append("")
    lines.append("The tracker ran as scheduled, but the site blocked this read.")
    return "\n".join(lines)


def build_domain_block_message(domain, checked_at, error_reason, affected_names):
    count = len(affected_names)
    shown = affected_names[:5]
    lines = [
        f"SITE PAUSED: {domain}",
        "",
        f"Checked at: {checked_at}",
        f"Reason: {error_reason}",
        f"Products affected: {count}",
        "",
        "Skipped remaining products on this site for this run to avoid hammering it:",
    ]
    for item in shown:
        short = item if len(item) <= 55 else item[:52] + "..."
        lines.append(f"- {short}")
    if count > len(shown):
        lines.append(f"- ...and {count - len(shown)} more")
    lines.append("")
    lines.append("Will retry on the next scheduled run. (Max 1 alert per site per day.)")
    return "\n".join(lines)


def draw_chart(name, history, target_price, output_path=None):
    valid = [row for row in history if row["ok"] and row["price"] is not None]
    if not valid:
        return None

    times = [datetime.fromisoformat(row["checked_at"]) for row in valid]
    prices = [row["price"] for row in valid]

    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=120)
    ax.plot(times, prices, marker="o", linewidth=2, color="#1f6feb", label="Price (INR)")

    if target_price is not None:
        ax.axhline(target_price, color="#d1242f", linestyle="--", linewidth=1.5, label=f"Target ({target_price:,.0f})")

    title = name if len(name) <= 60 else name[:57] + "..."
    ax.set_title(title, fontsize=10)
    ax.set_xlabel("Date")
    ax.set_ylabel("Price (INR)")
    ax.grid(True, alpha=0.3)
    ax.legend(loc="best", fontsize=8)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%d %b %H:%M"))
    fig.autofmt_xdate()
    fig.tight_layout()

    if output_path is None:
        handle, output_path = tempfile.mkstemp(prefix="price_chart_", suffix=".png")
        os.close(handle)
    fig.savefig(output_path)
    plt.close(fig)
    return output_path
