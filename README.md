# ProdEstimator

A personal price tracker for Amazon.in and Flipkart links. It supports **both** scheduled cloud checks (GitHub Actions cron) and scheduled local checks with automatic GitHub sync (`run_local.py`), stores every price reading in SQLite, sends Telegram alerts with a graph when a buying rule matches, and gives rough "when might it drop" hints. A web dashboard (GitHub Pages, plus an optional local Flask version) lets you add products, review prices, and trigger checks manually.

## Features

- **Dual scheduling modes** (pick one at a time so the database stays in sync):
  - **Local auto-sync mode (active):** runs twice daily (1:00 PM and 9:00 PM IST) from your home IP via Windows Task Scheduler (`run_local.py`), pulls latest `products.csv`/`state/`, checks prices, and pushes updated `state/` to GitHub Pages.
  - **Cloud cron mode (supported, currently paused):** runs via GitHub Actions `schedule:` in `.github/workflows/check.yml`; uncomment the `schedule:` block anytime to switch back.
- Price tracking for a list of products in `products.csv` (INR targets).
- Dedicated parsers for Amazon and Flipkart (Flipkart uses embedded JSON-LD structured data), plus a generic fallback for other stores.
- Amazon out-of-stock detection (`#availability` / `#outOfStock`) with scoped buy-box selectors so unrelated sponsored/carousel prices are ignored.
- Rate-limit hardening: per-domain circuit breaker, domain interleaving, `Retry-After` (seconds and HTTP-date) handling, and consolidated deduplicated site-pause alerts (max 1 per domain per day).
- Raw HTML debugging snapshots saved locally to `raw_html/` whenever a price rule triggers (`target`, `discount`, or `lowest`).
- SQLite history of every check (price, timestamp, success/failure) and a log of alerts already sent.
- Unit test suite in `tests/` (70 tests covering scrapers, database, rules, circuit breaker, notifications, predictions, and local sync).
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
- Weekly Telegram report of hints and patterns (Sunday 1:00 PM IST).
- Cloud dashboard on GitHub Pages: view products and prices, add/remove products and trigger checks from the browser.
- Optional local Flask dashboard for development/offline use.

## Project structure

```
ProdEstimator/
  products.csv          tracked products: product_id, name, url, target_price
  main.py               runs one full check cycle (interleaving, circuit breaker, HTML snapshots)
  run_local.py          local wrapper with ON/OFF toggles that auto-syncs state/ to GitHub
  scrapers.py           fetches pages and extracts product name + price
  database.py           SQLite schema and helpers
  rules.py              alert rule evaluation and summary stats
  notify.py             alert captions, domain-pause summaries, Matplotlib charts, Telegram sending
  predictions.py        sale hints, dip-pattern analysis, weekly report
  export_state.py       writes state/state.json for the online dashboard
  tests/                unit test suite (run tests/test_all.py)
  state/
    prices.db           shared cloud copy of the price database
    tracker.log         shared cloud copy of the run log
    state.json          dashboard data snapshot (written after every check)
  raw_html/             local HTML snapshots saved when price rules trigger (git-ignored)
  trigger.txt           touched by the dashboard to start a check via GitHub Actions
  docs/
    index.html          static GitHub Pages dashboard (reads/writes repo via GitHub API)
  .github/workflows/
    check.yml           cloud cron check (paused when local mode is active) + manual trigger
    weekly-report.yml   scheduled weekly Telegram report
  web.py                optional local Flask dashboard server and JSON API
  templates/index.html  local dashboard frontend
  .env                  Telegram token and chat ID for local runs (private, git-ignored)
  prices.db             local SQLite database (git-ignored)
  tracker.log           local run log (git-ignored)
  local_sync.log        local wrapper sync log (git-ignored)
  requirements.txt      Python dependencies
  .gitignore
```

## Cloud setup (GitHub Actions + GitHub Pages)

The repository is public, which gives unlimited GitHub Actions minutes for standard runners. Each check run takes about a minute.

### 1. Add repository secrets

In GitHub: **Settings -> Secrets and variables -> Actions -> New repository secret**:

| Secret | Value |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather |
| `TELEGRAM_CHAT_ID` | Your Telegram chat ID |

`.env` is not in the repository; workflows read these secrets as environment variables. To find your chat ID, send `/start` to your bot and open `https://api.telegram.org/bot<TOKEN>/getUpdates`, then read `message.chat.id`.

### 2. Workflows

| Workflow | Schedule (IST) | Cron (UTC) | What it does |
|---|---|---|---|
| `Price check` | Daily 8:47 AM, 12:53 PM, 8:49 PM *(commented out while local mode is active)* | `17 3 * * *`, `23 7 * * *`, `19 15 * * *` | Runs `main.py` (Playwright fallback for transient network errors), exports `state/state.json`, writes a Job Summary table, commits cloud state |
| `Weekly report` | Sunday 12:53 PM | `23 7 * * 0` | Runs `predictions.py --send` |

- **Switching between cloud cron and local mode:** run only one automatic schedule at a time so `state/prices.db` stays a single source of truth.
  - To use **cloud cron**: uncomment the `schedule:` lines in `.github/workflows/check.yml`, push, and either disable `PriceTrackerLocal` or set `LOCAL_TRACKER_ENABLED = False` in `run_local.py`.
  - To use **local mode**: keep `schedule:` commented out in `check.yml` and keep `PriceTrackerLocal` enabled (see [Local auto-sync mode](#local-auto-sync-mode-recommended-for-fewer-blocks)).

- GitHub Actions `schedule` is best-effort and **can be delayed by hours or dropped entirely** during busy periods (especially on `:00` / `:30` marks). The schedules above use odd minutes to reduce contention.
- **Want exact, reliable 3x/day triggers for $0?** Use a free external scheduler like [cron-job.org](https://cron-job.org) to call GitHub's `workflow_dispatch` API at `09:00`, `13:00`, and `21:00` IST:
  - URL: `https://api.github.com/repos/Sanjay-S-jpg/PocketWatcher/actions/workflows/check.yml/dispatches`
  - Method: `POST`
  - Headers: `Authorization: Bearer <fine-grained PAT with Actions: Read and write>`, `Accept: application/vnd.github+json`, `Content-Type: application/json`
  - Body: `{"ref":"main"}`
- `Price check` also runs when `trigger.txt` is pushed (used by the dashboard) and from **Actions -> Price check -> Run workflow**.
- Each check writes a Markdown table to the workflow **Summary** tab showing `OK` vs `FAILED` per product (the job stays green so failed reads still commit `ok = 0` to SQLite and trigger the 3-failure broken alert).
- Each check copies `state/prices.db` and `state/tracker.log` into place before running, then copies them back and commits `state/`, `products.csv` and `state/state.json` using the built-in `GITHUB_TOKEN` (workflow permission `contents: write`). Commits made by `GITHUB_TOKEN` do not re-trigger workflows.
- `concurrency: price-tracker` prevents two check runs from writing state at the same time.
- Workflows set `TZ=Asia/Kolkata` so stored timestamps and daily alert de-duplication use IST.

### 3. Enable the online dashboard (GitHub Pages)

1. In GitHub: **Settings -> Pages -> Build and deployment -> Source: Deploy from a branch**.
2. Choose branch `main`, folder `/docs`, then Save.
3. After a minute the dashboard is at `https://<your-username>.github.io/PocketWatcher/`.

The page is read-only for visitors. To add, remove or check products:

1. Create a fine-grained token at **GitHub -> Settings -> Developer settings -> Personal access tokens -> Fine-grained tokens**.
2. Repository access: only this repository.
3. Repository permissions: **Contents: Read and write**.
4. Open the dashboard, click **Connect**, and paste the token. It is stored only in that browser's `localStorage`.

Dashboard actions:

- **Add product**: appends a row to `products.csv` via the GitHub API, pushes `trigger.txt` to start a check, and polls `state/state.json` until the new product's price (and scraped name) appears.
- **Check now / Check all now**: updates `trigger.txt`, which starts the `Price check` workflow; the page waits for the new `state/state.json`.
- **Delete**: removes the row from `products.csv` and refreshes the cloud state.
- Duplicate checks reject the same Amazon ASIN or Flipkart `pid`.

## Local setup (optional)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Create `.env` in the project root:

```env
TELEGRAM_BOT_TOKEN=your_bot_token_here
TELEGRAM_CHAT_ID=your_chat_id_here
```

Run a local check:

```powershell
.\.venv\Scripts\python.exe main.py
```

Run the local dashboard at `http://127.0.0.1:5000`:

```powershell
.\.venv\Scripts\python.exe web.py
```

Flags: `--port 5055`, `--no-browser`.

Local runs use the root `prices.db` and `tracker.log`, which are separate from the cloud state in `state/`. If cloud runs are active, prefer the online dashboard or edit `products.csv` on GitHub so the cloud copy stays the single source of truth.

Hints and weekly report locally:

```powershell
.\.venv\Scripts\python.exe predictions.py          # print report
.\.venv\Scripts\python.exe predictions.py --send   # print and send to Telegram
```

## Alert rules and hints

- **Target**: current price <= target price; checked every run.
- **Unusual discount**: price <= 85% of the median price over the trailing 30 days; requires at least 14 days of readings.
- **Lowest seen**: price below every earlier reading; requires at least 14 days of readings.
- **Broken tracker**: the last 3 checks in a row failed to read a price.
- Sent alerts are stored in the `alerts` table so the same rule does not alert twice for the same product on the same IST day.

Hints in `predictions.py`:

- **Sale hint**: typical Indian sale windows (New Year, Republic Day, Holi, Prime Day/mid-year, Freedom, Great Indian Festival/Big Billion Days, Diwali/Black Friday). Always labelled low confidence; stores change dates.
- **Dip pattern**: after at least 60 days of readings, finds readings at least 10% below the median of the previous 30 days. Consecutive dip readings form one episode. With at least 3 episodes it reports dips per month, average duration, average depth, and estimates the next dip from the average gap between episode starts. Low confidence; based only on this product's history.

Alert delivery: a Telegram photo of the price chart (current history, dashed target line) with a caption containing current price, change since previous check (rupees and percent), lowest seen, usual price (30-day median), target, triggered rules, and "Looking ahead" hints. Text-only if no valid price exists yet.

## Data storage

`prices.db` (local) and `state/prices.db` (cloud) have two tables:

- `prices(id, product_id, price, checked_at, ok)` - one row per check. `ok = 0` means the price could not be read (`price` is null).
- `alerts(id, product_id, rule, price, sent_at, alert_day)` - alerts already sent, used for daily de-duplication.

## Scraper notes and known risks

- **Amazon**: `requests` + BeautifulSoup with scoped buy-box selectors (`#corePrice_feature_div`, `#corePriceDisplay_desktop_feature_div`, `.priceToPay`, `#priceblock_ourprice`, `#priceblock_dealprice`) and JSON-LD fallback. Unscoped `span.a-price` fallback was removed so sponsored/carousel prices cannot overwrite out-of-stock products. Pages marked unavailable in `#availability` / `#outOfStock` return `product currently unavailable (out of stock)`.
- **Flipkart**: JSON-LD Product data (`name`, `offers.price`) with DOM selector fallbacks.
- **Other stores**: `<h1>`, Open Graph/product meta tags, `itemprop="price"` and JSON-LD. JavaScript-only sites may return "price not found".
- **Rate-limit & block protection**:
  - `scrapers.py` cleans tracking query parameters into canonical product URLs and parses both numeric and HTTP-date `Retry-After` headers.
  - On `HTTP 429`, it retries at most once (only if the server sends a `Retry-After` within `MAX_RETRY_AFTER = 30s`); otherwise it stops immediately.
  - On `HTTP 403`, `429`, `503`, or CAPTCHA/robot-check pages, Playwright fallback is skipped—it never re-requests a rate-limited or blocked response, and does not bypass or solve CAPTCHAs.
  - `main.py` interleaves products across domains (e.g., Amazon ↔ Flipkart) with `PRODUCT_DELAY_SECONDS = 8` between requests.
  - **Per-domain circuit breaker**: when a domain returns `429`, `403`, or a CAPTCHA, remaining products on that domain are skipped for the rest of that run and recorded as `skipped: ...`.
  - **Consolidated block alerts**: sends at most one `SITE PAUSED: <domain>` summary per site per day instead of spamming per product.
- **Raw HTML snapshots**: when a price rule triggers (`target`, `discount`, or `lowest`), the exact HTML is saved locally under `raw_html/<product_name>_<timestamp>_<rules>.html` (git-ignored) so unusual drops can be audited later.
- Cloud runners use shared datacenter IPs, so Amazon and Flipkart block or rate-limit them more often than a home IP. Running via `run_local.py` avoids most `429` throttling on Flipkart, though Amazon can still intermittently show a CAPTCHA to plain HTTP requests.
- Local runs are requests-only by default. To try the browser fallback locally for transient network errors, `pip install playwright`, run `python -m playwright install chromium`, and set `PLAYWRIGHT_FALLBACK=1`.
- If a store changes its HTML, update selectors in `scrapers.py` and add a regression test in `tests/test_scrapers.py`.

## Local auto-sync mode (recommended for fewer blocks)

`run_local.py` wraps local checks so your hosted GitHub Pages dashboard stays automatically updated from your PC:

1. Runs `git pull` (`--ff-only`, falling back to `--rebase --autostash` with safe abort on conflict) to pick up products added/deleted on the website.
2. Copies `state/prices.db` and `state/tracker.log` into place so history stays unified.
3. Runs `main.py` and `export_state.py state/state.json`.
4. Copies the DB/log back to `state/` and commits + pushes only `state/prices.db`, `state/tracker.log`, `state/state.json`, and `products.csv`.

Quick ON/OFF toggles at the top of `run_local.py`:

```python
LOCAL_TRACKER_ENABLED = True   # Set False to skip running completely
AUTO_SYNC_GITHUB = True        # Set False to run locally without git pull/push
RUN_ON_BOOT_IF_MISSED = True   # Set False to skip catch-up runs after PC startup
```

Test locally without syncing to GitHub:

```powershell
.\.venv\Scripts\python.exe run_local.py --no-sync
```

### Windows scheduled tasks

| Task | Schedule | Command | Status |
|---|---|---|---|
| `PriceTrackerLocal` | Daily 1:00 PM and 9:00 PM *(strict — skips if PC is off/asleep)* | `.venv\Scripts\pythonw.exe run_local.py` | Active |
| `PriceTrackerCatchUp` | At logon (+60 s delay; runs only if 1 PM / 9 PM was missed & `RUN_ON_BOOT_IF_MISSED = True`) | `.venv\Scripts\pythonw.exe run_local.py --if-missed` | Active |
| `PriceTracker` | Daily 12:00 and 21:30 | `.venv\Scripts\pythonw.exe main.py` | Disabled (legacy, no GitHub sync) |
| `PriceTrackerWeeklyReport` | Sunday 13:00 | `.venv\Scripts\pythonw.exe predictions.py --send` | Disabled (runs in cloud) |
| `PriceTrackerWeb` | At logon (+10 s delay) | `.venv\Scripts\pythonw.exe web.py --no-browser` | Disabled |

Enable/disable in PowerShell:

```powershell
Disable-ScheduledTask -TaskName "PriceTrackerLocal"   # Turn OFF
Enable-ScheduledTask  -TaskName "PriceTrackerLocal"   # Turn ON
Start-ScheduledTask   -TaskName "PriceTrackerLocal"   # Run once now
```

`PriceTrackerLocal` runs silently with `pythonw.exe` and `CREATE_NO_WINDOW` (no flashing terminal windows) and uses a lock file in `%TEMP%` to prevent overlapping runs. Sync status is logged to `local_sync.log`.

## Unit tests

Run the full unit test suite (no network requests; uses temp directories and SQLite DBs):

```powershell
.\.venv\Scripts\python.exe tests\test_all.py
```

Or using standard `unittest` discovery:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

`tests\test_all.py` prints a pass/fail summary box (`Total`, `Passed`, `Failed`, `Errors`, `Skipped`). Coverage lives in `tests/test_scrapers.py`, `test_database.py`, `test_rules.py`, `test_main.py`, `test_notify.py`, `test_predictions.py`, and `test_run_local.py`.

## Security

- Never commit `.env` or paste tokens into source files. Cloud runs use GitHub Secrets.
- The dashboard token is stored only in the browser and should be a fine-grained token limited to this repository with **Contents: Read and write**.
- Anyone can view the public dashboard and repository (products, targets, price history); only someone with a valid token can edit.
