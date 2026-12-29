import json
import os
import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
    "Accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/avif,image/webp,*/*;q=0.8"
    ),
}

BLOCK_MARKERS = (
    "robot check",
    "api-services-support@amazon.com",
    "enter the characters you see below",
    "type the characters you see in this image",
    "sorry, we just need to make sure you're not a robot",
    "errors/validatecaptcha",
)

RETRY_STATUSES = {500, 502, 503, 504}
NO_FALLBACK_STATUSES = {403, 429, 503, 529}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
RETRY_DELAYS = (4, 10)
MAX_RETRY_AFTER = 30
BROWSER_RETRY_DELAY = 6

SHORT_URL_HOSTS = {
    "amzn.in": "amazon.in",
    "amzn.to": "amazon.in",
    "amzn.eu": "amazon.in",
    "a.co": "amazon.in",
    "dl.flipkart.com": "flipkart.com",
    "fkrt.it": "flipkart.com",
    "fkrt.cc": "flipkart.com",
    "fkrt.co": "flipkart.com",
}

_AMAZON_ASIN_RE = re.compile(r"/(?:dp|gp/product|product)/([A-Z0-9]{10})", re.I)


def is_short_url(url):
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host in SHORT_URL_HOSTS


def canonical_domain(url):
    host = (urlparse((url or "").strip()).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return SHORT_URL_HOSTS.get(host, host or "unknown")


def _expand_short_url(url, session=None, max_hops=4):
    """Resolve mobile share short links without downloading the full target page.

    Returns (final_url, prefetched_html, error_info).
    error_info is None or dict with keys {"error", "blocked"}.
    """
    current = (url or "").strip()
    if not is_short_url(current):
        return current, None, None

    sess = session or requests.Session()
    headers = HEADERS if not sess.headers.get("User-Agent") else None
    for _ in range(max_hops):
        try:
            resp = sess.get(current, headers=headers, allow_redirects=False, timeout=20)
        except requests.RequestException as exc:
            return current, None, {"error": f"fetch failed: {exc}", "blocked": None}

        if resp.status_code in REDIRECT_STATUSES:
            location = (resp.headers.get("Location") or "").strip()
            if not location:
                return current, None, {"error": f"redirect {resp.status_code} missing Location", "blocked": None}
            next_url = clean_url(urljoin(current, location))
            current = next_url
            if not is_short_url(current):
                return current, None, None
            continue

        if resp.status_code >= 400:
            blocked = None
            if resp.status_code == 429:
                blocked = "blocked_429"
            elif resp.status_code == 403:
                blocked = "blocked_403"
            elif resp.status_code == 529:
                blocked = "blocked_529"
            return (
                current,
                None,
                {
                    "error": f"fetch failed: {resp.status_code} error for url: {current}",
                    "blocked": blocked,
                },
            )

        return clean_url(resp.url or current), resp.text, None

    return current, None, None


def clean_url(url):
    """Strip search/session tracking parameters for cleaner canonical fetches."""
    raw = (url or "").strip()
    if not raw:
        return raw
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if not parsed.scheme or not host:
        return raw

    if "amazon." in host:
        match = _AMAZON_ASIN_RE.search(parsed.path + "/")
        if match:
            asin = match.group(1).upper()
            return urlunparse((parsed.scheme, parsed.netloc, f"/dp/{asin}", "", "", ""))
    elif "flipkart." in host:
        pid = parse_qs(parsed.query).get("pid", [None])[0]
        if pid:
            return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", urlencode({"pid": pid}), ""))

    return raw


def _retry_after_seconds(response, default_delay):
    """Parse Retry-After (seconds or HTTP-date). Returns (delay, exceeded_cap)."""
    if response is None:
        return default_delay, False
    raw = (response.headers.get("Retry-After") or "").strip()
    if not raw:
        return default_delay, False
    delay = None
    try:
        delay = float(raw)
    except ValueError:
        try:
            dt = parsedate_to_datetime(raw)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            delay = (dt - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError):
            return default_delay, False
    delay = max(0.0, delay)
    if delay > MAX_RETRY_AFTER:
        return delay, True
    return delay, False


def _is_blocked(html):
    lowered = html.lower()
    return any(marker in lowered for marker in BLOCK_MARKERS)


def make_session():
    session = requests.Session()
    session.headers.update(HEADERS)
    return session


def fetch_html(url, session=None):
    session = session or requests.Session()
    headers = HEADERS if not session.headers.get("User-Agent") else None
    resp = session.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.text


def fetch_html_playwright(url):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(f"playwright not installed ({exc})") from exc

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                user_agent=HEADERS["User-Agent"],
                locale="en-IN",
                viewport={"width": 1366, "height": 768},
            )
            page = context.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if response is not None and response.status >= 400:
                raise RuntimeError(f"HTTP {response.status}")
            try:
                page.wait_for_selector(
                    "#productTitle, .Nx9bqj, ._30jeq3, [itemprop='price'], "
                    "meta[property='product:price:amount']",
                    timeout=10000,
                )
            except Exception:
                pass
            page.wait_for_timeout(1000)
            return page.content()
        finally:
            browser.close()


def parse_price(text):
    if not text:
        return None
    text = text.replace("\u20b9", " ").replace("rs.", " ").replace("rs", " ")
    match = re.search(r"\d[\d,]*(?:\.\d+)?", text)
    if not match:
        return None
    return float(match.group(0).replace(",", ""))


def _first(soup, selectors):
    for selector in selectors:
        node = soup.select_one(selector)
        if node and node.get_text(strip=True):
            return node.get_text(strip=True)
    return None


def _meta_content(soup, selectors):
    for selector in selectors:
        node = soup.select_one(selector)
        if not node:
            continue
        value = node.get("content") or node.get_text(strip=True)
        if value and value.strip():
            return value.strip()
    return None


def _jsonld_products(soup):
    products = []
    for script in soup.find_all("script", type="application/ld+json"):
        raw = (script.string or script.get_text() or "").strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (ValueError, TypeError):
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            node = stack.pop()
            if isinstance(node, dict):
                node_type = node.get("@type")
                types = node_type if isinstance(node_type, list) else [node_type]
                if any(t in ("Product", "IndividualProduct", "ProductGroup") for t in types if isinstance(t, str)):
                    products.append(node)
                for value in node.values():
                    if isinstance(value, (dict, list)):
                        stack.append(value)
            elif isinstance(node, list):
                stack.extend(node)
    return products


def _price_from_offers(offers):
    if isinstance(offers, list):
        for offer in offers:
            price = _price_from_offers(offer)
            if price is not None:
                return price
        return None
    if isinstance(offers, dict):
        for key in ("price", "lowPrice", "highPrice"):
            if offers.get(key) is not None:
                price = parse_price(str(offers[key]))
                if price is not None:
                    return price
        if "offers" in offers:
            return _price_from_offers(offers["offers"])
        return None
    if isinstance(offers, (int, float, str)):
        return parse_price(str(offers))
    return None


def parse_jsonld(soup):
    name = None
    price = None
    for product in _jsonld_products(soup):
        if name is None and isinstance(product.get("name"), str) and product["name"].strip():
            name = product["name"].strip()
        if price is None and "offers" in product:
            price = _price_from_offers(product["offers"])
        if name and price is not None:
            break
    return name, price


UNAVAILABLE_MARKERS = (
    "currently unavailable",
    "temporarily out of stock",
    "we don't know when or if this item will be back in stock",
)

SCHEMA_UNAVAILABLE_TOKENS = (
    "outofstock",
    "soldout",
    "discontinued",
)


def _offer_availabilities(offers):
    found = []
    if isinstance(offers, list):
        for offer in offers:
            found.extend(_offer_availabilities(offer))
    elif isinstance(offers, dict):
        avail = offers.get("availability")
        if isinstance(avail, str) and avail.strip():
            found.append(avail.strip().lower())
        if "offers" in offers:
            found.extend(_offer_availabilities(offers["offers"]))
    return found


def is_flipkart_unavailable(soup):
    availabilities = []
    for product in _jsonld_products(soup):
        if "offers" in product:
            availabilities.extend(_offer_availabilities(product["offers"]))
    if not availabilities:
        return False
    return all(any(token in av for token in SCHEMA_UNAVAILABLE_TOKENS) for av in availabilities)


def is_amazon_unavailable(soup):
    node = soup.select_one("#availability")
    if node:
        text = node.get_text(" ", strip=True).lower()
        if any(marker in text for marker in UNAVAILABLE_MARKERS):
            return True
    out_of_stock = soup.select_one("#outOfStock")
    if out_of_stock and out_of_stock.get_text(strip=True):
        return True
    return False


def _is_strikethrough(node):
    cur = node
    while cur is not None and getattr(cur, "attrs", None) is not None:
        classes = cur.get("class") or []
        if "a-text-price" in classes or "basisPrice" in classes:
            return True
        if cur.get("data-a-strike") == "true":
            return True
        cur = cur.parent
    return False


def _first_non_strike_offscreen(soup, container_selectors):
    for selector in container_selectors:
        for container in soup.select(selector):
            for node in container.select(".a-offscreen"):
                if _is_strikethrough(node):
                    continue
                text = node.get_text(strip=True)
                if text:
                    return text
    return None


def _amazon_whole_price(soup, container_selectors):
    for selector in container_selectors:
        for container in soup.select(selector):
            if _is_strikethrough(container):
                continue
            whole_node = container.select_one(".a-price-whole")
            if not whole_node:
                continue
            whole = whole_node.get_text(strip=True).rstrip(".")
            if not whole:
                continue
            frac_node = container.select_one(".a-price-fraction")
            frac = frac_node.get_text(strip=True) if frac_node else ""
            raw = f"{whole}.{frac}" if frac else whole
            price = parse_price(raw)
            if price is not None:
                return price
    return None


def parse_amazon(soup):
    name = _first(soup, ["#productTitle"])
    if is_amazon_unavailable(soup):
        return name, None
    price_text = _first(
        soup,
        [
            "#corePrice_feature_div .priceToPay .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen",
            "#corePrice_feature_div .apexPriceToPay .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .apexPriceToPay .a-offscreen",
            "#corePrice_feature_div .a-price:not(.a-text-price):not([data-a-strike='true']) .a-offscreen",
            "#corePriceDisplay_desktop_feature_div .a-price:not(.a-text-price):not([data-a-strike='true']) .a-offscreen",
            ".priceToPay .a-offscreen",
            ".apexPriceToPay .a-offscreen",
            "#tp_price_block_total_price_ww .a-offscreen",
            "#price_inside_buybox",
            "#newBuyBoxPrice",
            "#priceblock_ourprice",
            "#priceblock_dealprice",
            "#priceblock_saleprice",
        ],
    )
    if not price_text:
        price_text = _first_non_strike_offscreen(
            soup,
            [
                "#corePrice_feature_div",
                "#corePriceDisplay_desktop_feature_div",
            ],
        )
    price = parse_price(price_text)
    if price is None:
        price = _amazon_whole_price(
            soup,
            [
                "#corePrice_feature_div .priceToPay",
                "#corePriceDisplay_desktop_feature_div .priceToPay",
                "#corePrice_feature_div .a-price:not(.a-text-price):not([data-a-strike='true'])",
                "#corePriceDisplay_desktop_feature_div .a-price:not(.a-text-price):not([data-a-strike='true'])",
            ],
        )
    if price is None or not name:
        ld_name, ld_price = parse_jsonld(soup)
        name = name or ld_name
        if price is None:
            price = ld_price
    return name, price


def parse_flipkart(soup):
    name = _first(
        soup,
        [
            "span.VU-ZE",
            "span.B_NuCI",
            "h1 span",
            "h1",
        ],
    )
    ld_name, ld_price = parse_jsonld(soup)
    if not name:
        name = ld_name
    if is_flipkart_unavailable(soup):
        return name, None
    price_text = _first(
        soup,
        [
            "div.Nx9bqj",
            "div._30jeq3",
            "div._16Jk6d",
            "[class*='Nx9bqj']",
        ],
    )
    price = parse_price(price_text)
    if price is None:
        price = ld_price
    return name, price


def parse_generic(soup):
    name = _first(soup, ["h1"])
    price_text = _meta_content(
        soup,
        [
            'meta[property="product:price:amount"]',
            'meta[property="og:price:amount"]',
            '[itemprop="price"]',
        ],
    )
    price = parse_price(price_text)
    ld_name, ld_price = parse_jsonld(soup)
    if not name:
        name = ld_name
    if price is None:
        price = ld_price
    return name, price


def scrape(url, session=None):
    result = {
        "ok": False,
        "name": None,
        "price": None,
        "error": None,
        "blocked": None,
        "html": None,
        "resolved_url": None,
    }
    fallback = os.environ.get("PLAYWRIGHT_FALLBACK", "").lower() in ("1", "true", "yes")
    effective_url = clean_url(url)
    html = None
    allow_browser_fallback = True
    rate_limit_retried = False
    server_503_retried = False

    if is_short_url(effective_url):
        resolved_url, prefetched_html, resolve_err = _expand_short_url(effective_url, session=session)
        effective_url = clean_url(resolved_url)
        if not is_short_url(effective_url) and effective_url != clean_url(url):
            result["resolved_url"] = effective_url
        if resolve_err is not None:
            result["error"] = resolve_err["error"]
            result["blocked"] = resolve_err["blocked"]
            return result
        if prefetched_html is not None:
            if _is_blocked(prefetched_html):
                result["error"] = "blocked by site (captcha/robot check)"
                result["blocked"] = "captcha"
                return result
            html = prefetched_html

    fetch_url = effective_url
    for attempt in range(len(RETRY_DELAYS) + 1):
        if html is not None:
            break
        last_attempt = attempt == len(RETRY_DELAYS)
        try:
            candidate = fetch_html(fetch_url, session=session)
        except requests.RequestException as exc:
            resp = getattr(exc, "response", None)
            status = getattr(resp, "status_code", None)
            result["error"] = f"fetch failed: {exc}"
            if status in NO_FALLBACK_STATUSES:
                allow_browser_fallback = False
            if status == 429:
                result["blocked"] = "blocked_429"
                # Only retry HTTP 429 once if the server explicitly gave a short Retry-After.
                has_retry_after = bool(resp is not None and (resp.headers.get("Retry-After") or "").strip())
                if has_retry_after and not rate_limit_retried and not last_attempt:
                    delay, too_long = _retry_after_seconds(resp, RETRY_DELAYS[attempt])
                    if not too_long:
                        rate_limit_retried = True
                        time.sleep(delay)
                        continue
                break
            if status == 403:
                result["blocked"] = "blocked_403"
                break
            if status == 529:
                result["blocked"] = "blocked_529"
                break
            if status == 503:
                if server_503_retried or last_attempt:
                    break
                delay, too_long = _retry_after_seconds(resp, RETRY_DELAYS[attempt])
                if too_long:
                    break
                server_503_retried = True
                time.sleep(delay)
                continue
            if status is not None and status not in RETRY_STATUSES:
                return result
            if not last_attempt:
                delay, too_long = _retry_after_seconds(resp, RETRY_DELAYS[attempt])
                if too_long:
                    break
                time.sleep(delay)
                continue
            break
        if _is_blocked(candidate):
            result["error"] = "blocked by site (captcha/robot check)"
            result["blocked"] = "captcha"
            allow_browser_fallback = False
            break
        html = candidate
        result["error"] = None
        break

    if html is None:
        if not fallback or not allow_browser_fallback:
            return result
        previous = result["error"] or "fetch failed"
        browser_error = None
        for attempt in range(2):
            try:
                candidate = fetch_html_playwright(fetch_url)
            except Exception as exc:
                browser_error = exc
                err_text = str(exc)
                if "HTTP 429" in err_text:
                    result["blocked"] = "blocked_429"
                    break
                if "HTTP 403" in err_text:
                    result["blocked"] = "blocked_403"
                    break
                if "HTTP 529" in err_text:
                    result["blocked"] = "blocked_529"
                    break
                if "not installed" in err_text or "HTTP 503" in err_text:
                    break
            else:
                if not _is_blocked(candidate):
                    html = candidate
                    break
                browser_error = "blocked by site (captcha/robot check)"
                result["blocked"] = "captcha"
                break
            if attempt == 0:
                time.sleep(BROWSER_RETRY_DELAY)
        if html is None:
            result["error"] = f"{previous}; browser fallback failed: {browser_error}"
            return result

    soup = BeautifulSoup(html, "lxml")
    host = (urlparse(effective_url).hostname or "").lower()

    if "amazon." in host:
        name, price = parse_amazon(soup)
    elif "flipkart." in host:
        name, price = parse_flipkart(soup)
    else:
        name, price = parse_generic(soup)

    result["name"] = name
    result["price"] = price
    result["html"] = html
    if price is None:
        if ("amazon." in host and is_amazon_unavailable(soup)) or (
            "flipkart." in host and is_flipkart_unavailable(soup)
        ):
            result["error"] = "product currently unavailable (out of stock)"
            return result
        page_title = soup.title.get_text(strip=True) if soup.title else ""
        result["error"] = f"price not found (page title: {page_title[:80]!r})"
        return result

    result["ok"] = True
    return result
