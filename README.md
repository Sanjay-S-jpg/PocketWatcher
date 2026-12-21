# ProdEstimator

A small personal price tracker for Amazon.in and Flipkart links. It checks your chosen products twice a day, stores every price reading in SQLite, sends Telegram alerts with a graph when a buying rule matches, and gives rough "when might it drop" hints. A local web dashboard lets you add products, review prices, and trigger checks manually.

## Features

- Price tracking for a list of products in `products.csv` (INR targets).
- Dedicated parsers for Amazon and Flipkart (Flipkart uses embedded JSON-LD structured data), plus a generic fallback for other stores.
- SQLite history of every check (price, timestamp, success/failure) and a log of alerts already sent.
- Alert rules:
  - **Target**: current price is at or below your target price.
  - **Unusual discount**: price is 15% or more below the trailing 30-day median (needs 14+ days of data).
  - **Lowest seen**: price is lower than every earlier reading (needs 14+ days of data).
  - **Broken tracker**: the last 3 checks in a row could not read the price.
- One alert per rule per product per day.
- Telegram alerts with a Matplotlib price chart and target line, plus current price, change since last check, lowest and usual price.
- "Looking ahead" hints:
  - Next likely big sale from a calendar of typical Indian sale windows (low confidence).
  - Dip-pattern analysis after 60+ days of readings and 3+ dips (low confidence).
- Weekly Telegram report of hints and patterns (Sunday 1:00 PM).
- Local Flask dashboard: add/delete products, view stats, check one or all products now.
- Windows Task Scheduler tasks for automatic daily runs, weekly report, and dashboard auto-start at logon.

## Project structure

```
ProdEstimator/
  products.csv        tracked products: product_id, name, url, target_price
  main.py             runs one full check cycle
  scrapers.py         fetches pages and extracts product name + price
  database.py         SQLite schema and helpers (prices.db)
  rules.py            alert rule evaluation and summary stats
  notify.py           alert captions, Matplotlib charts, Telegram sending
  predictions.py      sale hints, dip-pattern analysis, weekly report
  web.py              local Flask dashboard server and JSON API
  templates/
    index.html        dashboard frontend (HTML/CSS/JS)
  prices.db           SQLite database (created automatically, git-ignored)
  tracker.log         run log (created automatically, git-ignored)
  .env                Telegram token and chat ID (private, git-ignored)
  requirements.txt    Python dependencies
  .gitignore
```

## Requirements

- Windows with Python 3.11+ (tested on Python 3.11.9)
- Internet access
- Telegram account and a bot created with @BotFather

## Setup

1. Create and activate a virtual environment, then install dependencies:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

2. Create `.env` in the project root with your Telegram credentials:

   ```env
   TELEGRAM_BOT_TOKEN=your_bot_token_here
   TELEGRAM_CHAT_ID=your_chat_id_here
   ```

   To get the chat ID: start a chat with your bot on Telegram, send `/start`, then call `https://api.telegram.org/bot<TOKEN>/getUpdates` and read `message.chat.id`.

3. Edit `products.csv` (or use the dashboard) to add products:

   ```csv
   product_id,name,url,target_price
   skullcandy-method-360-anc,Skullcandy Method 360 ANC Wireless Earbuds,https://www.amazon.in/dp/B0DWC512JJ,6000
   ```

   - `product_id` must be unique; `target_price` can be left blank for no target.
   - The database is created automatically on first run.

## Usage

### Manual check run

```powershell
.\.venv\Scripts\python.exe main.py
```

This loads `products.csv`, scrapes each product, saves price rows, evaluates rules, sends Telegram alerts for new rule hits, and appends details to `tracker.log`.

### Web dashboard

```powershell
.\.venv\Scripts\python.exe web.py
```

Open `http://127.0.0.1:5000` (opens automatically unless `--no-browser`). Optional flags: `--port 5055`, `--no-browser`.

What it can do:

- **Add product**: paste a link, optional name and target price. Duplicate Amazon ASINs / Flipkart `pid`s are rejected. The product is scraped immediately; the scraped name and first price are saved. If the price can't be read, the product is still added and marked as unreadable.
- **Product cards**: current price, change since last check, target progress, lowest price, 30-day median, reading count, last check time, store badge, link to the store.
- **Check now / Check all now**: runs the same check-and-alert flow as `main.py`.
- **Delete**: removes the product from `products.csv`; price history remains in the database.

### Hints and weekly report

```powershell
.\.venv\Scripts\python.exe predictions.py          # print report
.\.venv\Scripts\python.exe predictions.py --send   # print and send to Telegram
```

- Sale windows in `predictions.py` are typical dates for Indian sales (New Year, Republic Day, Holi, Prime Day/mid-year, Freedom, Great Indian Festival/Big Billion Days, Diwali/Black Friday) and are always labelled low confidence.
- Dip analysis requires at least 60 days of readings and at least 3 dip episodes. A dip is a reading at least 10% below the median of the previous 30 days of readings. Consecutive dip readings form one episode; the program reports frequency, average duration, average depth, and estimates the next dip from the average gap between episode starts.

## Scheduled tasks (Windows)

These tasks are registered under Task Scheduler for the current user:

| Task | Schedule | Command |
|---|---|---|
| `PriceTracker` | Daily 12:00 and 21:30 | `.venv\Scripts\pythonw.exe main.py` |
| `PriceTrackerWeeklyReport` | Sunday 13:00 | `.venv\Scripts\pythonw.exe predictions.py --send` |
| `PriceTrackerWeb` | At logon (+10 s delay) | `.venv\Scripts\pythonw.exe web.py --no-browser` |

Notes:

- Tasks run only while the user is logged on. Missed scheduled runs start as soon as possible after the machine is available (`StartWhenAvailable`).
- The dashboard task runs continuously and restarts up to 3 times on failure. Stop it from Task Scheduler (`End`) or Task Manager (`pythonw.exe`).
- To recreate/register a task manually, use `Register-ScheduledTask` with the project directory as working directory.

## Alert delivery

Alerts are sent as a Telegram photo message: a line chart of price history with a dashed target line, and a caption containing current price, change since the previous check (rupees and percent), lowest seen, usual price (30-day median), target, triggered rules, and "Looking ahead" hints. If no valid prices exist yet, the message is sent as text only. Sent alerts are recorded in the `alerts` table to prevent duplicate alerts for the same product and rule on the same day.

## Data storage

`prices.db` has two tables:

- `prices(id, product_id, price, checked_at, ok)` — one row per check. `ok = 0` means the price could not be read and `price` is null.
- `alerts(id, product_id, rule, price, sent_at, alert_day)` — alerts already sent, used for daily de-duplication.

## Scraper notes

- **Amazon**: `requests` + BeautifulSoup with desktop headers; parses title and price selectors with JSON-LD fallback.
- **Flipkart**: parses JSON-LD Product data (`name`, `offers.price`) with DOM selector fallbacks.
- **Other stores**: generic `<h1>`, Open Graph/product meta tags, `itemprop="price"`, and JSON-LD. JavaScript-only sites will likely return "price not found"; a browser-based fallback (Playwright) is not included.
- If Amazon shows a captcha/robot-check page, the run stores a failed reading; 3 consecutive failures trigger the broken-tracker alert.
- Store HTML changes may require updating selectors in `scrapers.py`.

## Troubleshooting

- **Check `tracker.log`** for a history of checks, prices, alerts, and errors.
- **Telegram alerts not arriving**: confirm both `.env` values are correct, you have sent `/start` to the bot, and the bot is not blocked.
- **Dashboard not loading**: verify `PriceTrackerWeb` is running in Task Scheduler and port 5000 is not used by another program (run `web.py --port 5055`).
- **Price not read**: open the product link and confirm the page loads in a normal browser; some stores block automated requests or render prices with JavaScript.

## Security

- Keep `.env` private; it is git-ignored. Never commit your bot token or chat ID.
- The dashboard has no login and binds to `127.0.0.1` only; do not expose it to the public internet without adding authentication.
