# ProdEstimator

A personal price tracker for Amazon.in and Flipkart links. It checks your chosen products three times a day in the cloud (GitHub Actions) at 9:00 AM, 1:00 PM and 9:00 PM IST, stores every price reading in SQLite, sends Telegram alerts with a graph when a buying rule matches, and gives rough "when might it drop" hints. A web dashboard (GitHub Pages, plus an optional local Flask version) lets you add products, review prices, and trigger checks manually.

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
- Weekly Telegram report of hints and patterns (Sunday 1:00 PM IST).
- Cloud dashboard on GitHub Pages: view products and prices, add/remove products and trigger checks from the browser.
- Optional local Flask dashboard for development/offline use.

## Project structure

```
ProdEstimator/
  products.csv          tracked products: product_id, name, url, target_price
  main.py               runs one full check cycle
  scrapers.py           fetches pages and extracts product name + price
  database.py           SQLite schema and helpers
  rules.py              alert rule evaluation and summary stats
  notify.py             alert captions, Matplotlib charts, Telegram sending
  predictions.py        sale hints, dip-pattern analysis, weekly report
  export_state.py       writes state/state.json for the online dashboard
  state/
    prices.db           cloud copy of the price database
    tracker.log         cloud copy of the run log
    state.json          dashboard data snapshot (written after every check)
  trigger.txt           touched by the dashboard to start a check via GitHub Actions
  docs/
    index.html          static GitHub Pages dashboard (reads/writes repo via GitHub API)
  .github/workflows/
    check.yml           scheduled checks + manual trigger + state commit
    weekly-report.yml   scheduled weekly Telegram report
  web.py                optional local Flask dashboard server and JSON API
  templates/index.html  local dashboard frontend
  .env                  Telegram token and chat ID for local runs (private, git-ignored)
  prices.db             local SQLite database (git-ignored)
  tracker.log           local run log (git-ignored)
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
| `Price check` | Daily 8:47 AM, 12:53 PM, 8:49 PM | `17 3 * * *`, `23 7 * * *`, `19 15 * * *` | Runs `main.py` (Playwright fallback for JS/transient issues), exports `state/state.json`, writes a Job Summary table, commits cloud state |
| `Weekly report` | Sunday 12:53 PM | `23 7 * * 0` | Runs `predictions.py --send` |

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

- **Amazon**: `requests` + BeautifulSoup with desktop headers and price selectors, JSON-LD fallback.
- **Flipkart**: JSON-LD Product data (`name`, `offers.price`) with DOM selector fallbacks.
- **Other stores**: `<h1>`, Open Graph/product meta tags, `itemprop="price"` and JSON-LD. JavaScript-only sites may return "price not found".
- Cloud runners use datacenter IPs. Amazon and Flipkart can intermittently return CAPTCHA/robot pages, HTTP `503`, or HTTP `429` to GitHub runners. To reduce noise, `scrapers.py` cleans tracking query parameters into canonical product URLs before fetching, spaces product checks by a few seconds, and respects `Retry-After` headers on `429`/`5xx` responses.
- The `Price check` workflow installs Playwright with headless Chromium (`PLAYWRIGHT_FALLBACK=1`) to handle JavaScript-rendered pages or transient `requests` failures. It does **not** bypass or solve CAPTCHAs: if a site explicitly serves a CAPTCHA/robot check (or returns `403`/`429` in the browser), the check stops immediately instead of hammering the site and saves `ok = 0`.
- Retries: plain requests retry up to 3 times on HTTP `429`/`5xx` or network errors (honoring `Retry-After`, capped at 30s). Other `4xx` responses (for example `404`) and CAPTCHA pages stop retrying immediately. The browser fallback retries once only on transient errors (not on `403`, `429`, or CAPTCHAs).
- If blocking becomes persistent from GitHub Actions, 3 failures in a row trigger the broken-tracker alert. Since there is no free, reliable way to bypass CAPTCHAs from datacenter IPs, the best **$0** fallback is running the local Windows scheduled task from your home IP (below).
- Local runs are requests-only by default. To try the browser fallback locally, `pip install playwright`, run `python -m playwright install chromium`, and set `PLAYWRIGHT_FALLBACK=1`.
- If a store changes its HTML, update selectors in `scrapers.py`.

## Optional Windows scheduled tasks

These local tasks were used before the cloud setup and can be enabled as a fallback:

| Task | Schedule | Command |
|---|---|---|
| `PriceTracker` | Daily 12:00 and 21:30 | `.venv\Scripts\pythonw.exe main.py` |
| `PriceTrackerWeeklyReport` | Sunday 13:00 | `.venv\Scripts\pythonw.exe predictions.py --send` |
| `PriceTrackerWeb` | At logon (+10 s delay) | `.venv\Scripts\pythonw.exe web.py --no-browser` |

Enable/disable with `Enable-ScheduledTask` / `Disable-ScheduledTask` in PowerShell. Running both local and cloud checks at the same time is not recommended: each keeps its own database, so price history and alert de-duplication would diverge.

## Security

- Never commit `.env` or paste tokens into source files. Cloud runs use GitHub Secrets.
- The dashboard token is stored only in the browser and should be a fine-grained token limited to this repository with **Contents: Read and write**.
- Anyone can view the public dashboard and repository (products, targets, price history); only someone with a valid token can edit.
