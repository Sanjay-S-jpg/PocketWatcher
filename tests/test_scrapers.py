import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

import requests
from bs4 import BeautifulSoup

import scrapers


class FakeResponse:
    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


def make_http_error(status_code, headers=None):
    err = requests.HTTPError(f"{status_code} Error")
    err.response = FakeResponse(status_code, headers)
    return err


class TestCleanUrl(unittest.TestCase):
    def test_amazon_strips_tracking_params(self):
        url = (
            "https://www.amazon.in/Some-Product/dp/B0DWC512JJ/ref=sr_1_3"
            "?crid=ABC&keywords=test&qid=123&th=1"
        )
        self.assertEqual(scrapers.clean_url(url), "https://www.amazon.in/dp/B0DWC512JJ")

    def test_amazon_gp_product_normalized(self):
        url = "https://www.amazon.in/gp/product/b0d2mw6l54?ref_=foo"
        self.assertEqual(scrapers.clean_url(url), "https://www.amazon.in/dp/B0D2MW6L54")

    def test_flipkart_keeps_only_pid(self):
        url = (
            "https://www.flipkart.com/item/p/itm123"
            "?pid=WATGFSRQZYYNGGZG&lid=LST123&otracker=wishlist&iid=abc"
        )
        self.assertEqual(
            scrapers.clean_url(url),
            "https://www.flipkart.com/item/p/itm123?pid=WATGFSRQZYYNGGZG",
        )

    def test_other_site_unchanged(self):
        url = "https://example.com/shop/widget?color=red"
        self.assertEqual(scrapers.clean_url(url), url)

    def test_empty_and_invalid(self):
        self.assertEqual(scrapers.clean_url(""), "")
        self.assertEqual(scrapers.clean_url("  "), "")
        self.assertEqual(scrapers.clean_url("not-a-url"), "not-a-url")


class TestParsePrice(unittest.TestCase):
    def test_inr_formats(self):
        self.assertEqual(scrapers.parse_price("₹1,499.00"), 1499.0)
        self.assertEqual(scrapers.parse_price("₹ 12,999"), 12999.0)
        self.assertEqual(scrapers.parse_price("Rs. 253.50"), 253.5)
        self.assertEqual(scrapers.parse_price("rs 899"), 899.0)
        self.assertEqual(scrapers.parse_price("1999"), 1999.0)

    def test_invalid_or_empty(self):
        self.assertIsNone(scrapers.parse_price(""))
        self.assertIsNone(scrapers.parse_price(None))
        self.assertIsNone(scrapers.parse_price("No price here"))


class TestRetryAfter(unittest.TestCase):
    def test_missing_header_uses_default(self):
        self.assertEqual(scrapers._retry_after_seconds(FakeResponse(429), 4), (4, False))
        self.assertEqual(scrapers._retry_after_seconds(None, 4), (4, False))

    def test_numeric_within_cap(self):
        self.assertEqual(
            scrapers._retry_after_seconds(FakeResponse(429, {"Retry-After": "12"}), 4),
            (12.0, False),
        )

    def test_numeric_exceeds_cap(self):
        delay, too_long = scrapers._retry_after_seconds(
            FakeResponse(429, {"Retry-After": str(scrapers.MAX_RETRY_AFTER + 60)}), 4
        )
        self.assertTrue(too_long)
        self.assertGreater(delay, scrapers.MAX_RETRY_AFTER)

    def test_http_date_short_and_long(self):
        short_dt = datetime.now(timezone.utc) + timedelta(seconds=10)
        delay, too_long = scrapers._retry_after_seconds(
            FakeResponse(429, {"Retry-After": format_datetime(short_dt, usegmt=True)}), 4
        )
        self.assertFalse(too_long)
        self.assertGreaterEqual(delay, 0.0)
        self.assertLessEqual(delay, 12.0)

        long_dt = datetime.now(timezone.utc) + timedelta(minutes=5)
        _, too_long = scrapers._retry_after_seconds(
            FakeResponse(429, {"Retry-After": format_datetime(long_dt, usegmt=True)}), 4
        )
        self.assertTrue(too_long)

    def test_invalid_header_falls_back_to_default(self):
        self.assertEqual(
            scrapers._retry_after_seconds(FakeResponse(429, {"Retry-After": "invalid"}), 4),
            (4, False),
        )


class TestBlockAndUnavailableDetection(unittest.TestCase):
    def test_captcha_markers(self):
        self.assertTrue(scrapers._is_blocked("<html>Robot Check</html>"))
        self.assertTrue(scrapers._is_blocked("Enter the characters you see below"))
        self.assertTrue(scrapers._is_blocked("action='/errors/validateCaptcha'"))
        self.assertFalse(scrapers._is_blocked("<html><title>Normal Product</title></html>"))

    def test_amazon_unavailable(self):
        oos = BeautifulSoup(
            '<div id="availability"><span>Currently unavailable.</span></div>', "lxml"
        )
        self.assertTrue(scrapers.is_amazon_unavailable(oos))

        temp_oos = BeautifulSoup(
            '<div id="availability"><span>Temporarily out of stock.</span></div>', "lxml"
        )
        self.assertTrue(scrapers.is_amazon_unavailable(temp_oos))

        oos_box = BeautifulSoup('<div id="outOfStock">Out of stock</div>', "lxml")
        self.assertTrue(scrapers.is_amazon_unavailable(oos_box))

        in_stock = BeautifulSoup('<div id="availability"><span>In stock</span></div>', "lxml")
        self.assertFalse(scrapers.is_amazon_unavailable(in_stock))

        low_stock = BeautifulSoup(
            '<div id="availability"><span>Only 2 left in stock.</span></div>', "lxml"
        )
        self.assertFalse(scrapers.is_amazon_unavailable(low_stock))


class TestParsers(unittest.TestCase):
    def test_amazon_buybox_price(self):
        soup = BeautifulSoup(
            """
            <span id="productTitle">Headphones</span>
            <div id="availability"><span>In stock</span></div>
            <div id="corePrice_feature_div"><span class="a-price"><span class="a-offscreen">₹6,999.00</span></span></div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup), ("Headphones", 6999.0))

    def test_amazon_desktop_price_display(self):
        soup = BeautifulSoup(
            """
            <span id="productTitle">Keyboard</span>
            <div id="corePriceDisplay_desktop_feature_div"><span class="a-price"><span class="a-offscreen">₹1,299</span></span></div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup), ("Keyboard", 1299.0))

    def test_amazon_prefers_selling_price_over_mrp_strike_and_supports_whole_span(self):
        soup_mrp_first = BeautifulSoup(
            """
            <span id="productTitle">Earbuds</span>
            <div id="corePrice_feature_div">
              <span class="a-price a-text-price" data-a-strike="true"><span class="a-offscreen">₹9,999.00</span></span>
              <span class="a-price priceToPay"><span class="a-offscreen">₹6,499.00</span></span>
            </div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup_mrp_first), ("Earbuds", 6499.0))

        soup_whole_only = BeautifulSoup(
            """
            <span id="productTitle">Watch</span>
            <div id="corePriceDisplay_desktop_feature_div">
              <span class="a-price a-text-price"><span class="a-offscreen">₹2,999.00</span></span>
              <span class="a-price priceToPay">
                <span class="a-price-whole">1,599<span class="a-price-decimal">.</span></span>
                <span class="a-price-fraction">50</span>
              </span>
            </div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup_whole_only), ("Watch", 1599.5))

        soup_mrp_only = BeautifulSoup(
            """
            <span id="productTitle">MRP Only</span>
            <div id="corePrice_feature_div">
              <span class="a-price a-text-price" data-a-strike="true"><span class="a-offscreen">₹9,999.00</span></span>
            </div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup_mrp_only), ("MRP Only", None))

    def test_amazon_apex_and_buybox_selectors(self):
        apex = BeautifulSoup(
            """
            <span id="productTitle">Apex Item</span>
            <div class="apexPriceToPay"><span class="a-offscreen">₹2,499.00</span></div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(apex), ("Apex Item", 2499.0))

        buybox = BeautifulSoup(
            """
            <span id="productTitle">Buybox Item</span>
            <span id="price_inside_buybox">₹3,199.00</span>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(buybox), ("Buybox Item", 3199.0))

    def test_amazon_unavailable_ignores_decoy_and_jsonld(self):
        soup = BeautifulSoup(
            """
            <span id="productTitle">Nothing Ear (a)</span>
            <div id="availability"><span>Currently unavailable. We don't know when or if this item will be back in stock.</span></div>
            <div class="sponsored"><span class="a-price"><span class="a-offscreen">₹1,764.00</span></span></div>
            <script type="application/ld+json">{"@type": "Product", "name": "Ear", "offers": {"price": 6999}}</script>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup), ("Nothing Ear (a)", None))

    def test_amazon_ignores_unscoped_aprice_decoy(self):
        soup = BeautifulSoup(
            """
            <span id="productTitle">Nothing Ear (a)</span>
            <div class="carousel"><span class="a-price"><span class="a-offscreen">₹1,764.00</span></span></div>
            """,
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup), ("Nothing Ear (a)", None))

    def test_amazon_jsonld_fallback(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{"@type": "Product", "name": "Earbuds", "offers": {"price": "4999"}}</script>',
            "lxml",
        )
        self.assertEqual(scrapers.parse_amazon(soup), ("Earbuds", 4999.0))

    def test_flipkart_dom_and_jsonld_fallback(self):
        dom = BeautifulSoup(
            '<span class="VU-ZE">Watch</span><div class="Nx9bqj">₹1,489</div>', "lxml"
        )
        self.assertEqual(scrapers.parse_flipkart(dom), ("Watch", 1489.0))

        ld = BeautifulSoup(
            '<script type="application/ld+json">[{"@type": "Product", "name": "Perfume", "offers": [{"lowPrice": 292}]}]</script>',
            "lxml",
        )
        self.assertEqual(scrapers.parse_flipkart(ld), ("Perfume", 292.0))

    def test_generic_meta_and_jsonld(self):
        soup = BeautifulSoup(
            '<h1>Widget</h1><meta property="product:price:amount" content="349.50">',
            "lxml",
        )
        self.assertEqual(scrapers.parse_generic(soup), ("Widget", 349.5))

    def test_jsonld_ignores_malformed_script(self):
        soup = BeautifulSoup(
            '<script type="application/ld+json">{bad json</script>', "lxml"
        )
        self.assertEqual(scrapers.parse_jsonld(soup), (None, None))


class TestScrapeFlow(unittest.TestCase):
    def setUp(self):
        self.env_patch = patch.dict("os.environ", {"PLAYWRIGHT_FALLBACK": "1"})
        self.env_patch.start()

    def tearDown(self):
        self.env_patch.stop()

    def test_429_without_retry_after_stops_immediately_no_fallback(self):
        calls = {"http": 0, "pw": 0, "sleeps": []}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(429)

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ), patch.object(scrapers.time, "sleep", lambda s: calls["sleeps"].append(s)):
            res = scrapers.scrape("https://www.flipkart.com/p?pid=ABC")

        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "blocked_429")
        self.assertEqual(calls, {"http": 1, "pw": 0, "sleeps": []})

    def test_429_with_short_retry_after_retries_once_no_fallback(self):
        calls = {"http": 0, "pw": 0, "sleeps": []}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(429, {"Retry-After": "5"})

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ), patch.object(scrapers.time, "sleep", lambda s: calls["sleeps"].append(s)):
            res = scrapers.scrape("https://www.flipkart.com/p?pid=ABC")

        self.assertEqual(res["blocked"], "blocked_429")
        self.assertEqual(calls, {"http": 2, "pw": 0, "sleeps": [5.0]})

    def test_429_with_long_retry_after_stops_immediately(self):
        calls = {"http": 0, "pw": 0, "sleeps": []}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(429, {"Retry-After": "120"})

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ), patch.object(scrapers.time, "sleep", lambda s: calls["sleeps"].append(s)):
            res = scrapers.scrape("https://www.flipkart.com/p?pid=ABC")

        self.assertEqual(res["blocked"], "blocked_429")
        self.assertEqual(calls, {"http": 1, "pw": 0, "sleeps": []})

    def test_403_stops_immediately_no_fallback(self):
        calls = {"http": 0, "pw": 0}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(403)

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ):
            res = scrapers.scrape("https://example.com/item")

        self.assertEqual(res["blocked"], "blocked_403")
        self.assertEqual(calls, {"http": 1, "pw": 0})

    def test_404_stops_immediately_not_marked_blocked(self):
        calls = {"http": 0, "pw": 0}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(404)

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ):
            res = scrapers.scrape("https://example.com/missing")

        self.assertFalse(res["ok"])
        self.assertIsNone(res["blocked"])
        self.assertEqual(calls, {"http": 1, "pw": 0})

    def test_503_retries_once_and_skips_playwright(self):
        calls = {"http": 0, "pw": 0, "sleeps": []}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(503)

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ), patch.object(scrapers.time, "sleep", lambda s: calls["sleeps"].append(s)):
            res = scrapers.scrape("https://www.amazon.in/dp/B000000001")

        self.assertFalse(res["ok"])
        self.assertEqual(calls, {"http": 2, "pw": 0, "sleeps": [scrapers.RETRY_DELAYS[0]]})

    def test_503_with_long_retry_after_stops_immediately(self):
        calls = {"http": 0, "pw": 0, "sleeps": []}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(503, {"Retry-After": "120"})

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ), patch.object(scrapers.time, "sleep", lambda s: calls["sleeps"].append(s)):
            res = scrapers.scrape("https://www.amazon.in/dp/B000000001")

        self.assertFalse(res["ok"])
        self.assertEqual(calls, {"http": 1, "pw": 0, "sleeps": []})

    def test_captcha_stops_immediately_no_fallback(self):
        calls = {"http": 0, "pw": 0}

        def fake_http(url, session=None):
            calls["http"] += 1
            return "<html>Sorry, we just need to make sure you're not a robot</html>"

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ):
            res = scrapers.scrape("https://www.amazon.in/dp/B000000001")

        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "captcha")
        self.assertEqual(calls, {"http": 1, "pw": 0})

    def test_transient_network_error_uses_playwright_fallback(self):
        calls = {"http": 0, "pw": 0}
        html = "<html><h1>Item</h1><meta property='product:price:amount' content='499'></html>"

        def fake_http(url, session=None):
            calls["http"] += 1
            raise requests.ConnectionError("connection reset")

        def fake_pw(url):
            calls["pw"] += 1
            return html

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", fake_pw
        ), patch.object(scrapers.time, "sleep", lambda s: None):
            res = scrapers.scrape("https://example.com/item")

        self.assertTrue(res["ok"])
        self.assertEqual(res["price"], 499.0)
        self.assertEqual(res["html"], html)
        self.assertEqual(calls, {"http": 3, "pw": 1})

    def test_playwright_captcha_marks_blocked(self):
        def fake_http(url, session=None):
            raise requests.ConnectionError("reset")

        with patch.object(scrapers, "fetch_html", fake_http), patch.object(
            scrapers, "fetch_html_playwright", lambda u: "<html>Robot Check</html>"
        ), patch.object(scrapers.time, "sleep", lambda s: None):
            res = scrapers.scrape("https://www.amazon.in/dp/B000000001")

        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "captcha")

    def test_amazon_unavailable_error_message_and_html_returned(self):
        html = (
            "<html><span id='productTitle'>Ear</span>"
            "<div id='availability'>Currently unavailable.</div>"
            "<span class='a-price'><span class='a-offscreen'>₹1,764</span></span></html>"
        )
        with patch.object(scrapers, "fetch_html", lambda u, session=None: html):
            res = scrapers.scrape("https://www.amazon.in/dp/B0D2MW6L54")

        self.assertFalse(res["ok"])
        self.assertIsNone(res["price"])
        self.assertEqual(res["error"], "product currently unavailable (out of stock)")
        self.assertEqual(res["html"], html)

    def test_successful_scrape_returns_html(self):
        html = (
            "<html><span id='productTitle'>Ear</span>"
            "<div id='corePrice_feature_div'><span class='a-offscreen'>₹6,999</span></div></html>"
        )
        with patch.object(scrapers, "fetch_html", lambda u, session=None: html):
            res = scrapers.scrape("https://www.amazon.in/dp/B0D2MW6L54")

        self.assertTrue(res["ok"])
        self.assertEqual(res["name"], "Ear")
        self.assertEqual(res["price"], 6999.0)
        self.assertEqual(res["html"], html)


class TestShortUrls(unittest.TestCase):
    def test_is_short_url_and_canonical_domain(self):
        self.assertTrue(scrapers.is_short_url("https://amzn.in/d/0gnqMJz5"))
        self.assertTrue(scrapers.is_short_url("https://dl.flipkart.com/s/Us!jxiuuuN"))
        self.assertFalse(scrapers.is_short_url("https://www.amazon.in/dp/B00HFPIIOI"))
        self.assertEqual(scrapers.canonical_domain("https://amzn.in/d/0gnqMJz5"), "amazon.in")
        self.assertEqual(scrapers.canonical_domain("https://dl.flipkart.com/s/abc"), "flipkart.com")
        self.assertEqual(scrapers.canonical_domain("https://www.flipkart.com/item?pid=1"), "flipkart.com")

    def test_scrape_resolves_short_url_and_uses_final_host(self):
        html = (
            "<html><span id='productTitle'>Mouse</span>"
            "<div id='corePrice_feature_div'><span class='a-offscreen'>₹799</span></div></html>"
        )
        calls = []

        class FakeSess:
            headers = {"User-Agent": "test"}

            def get(self, url, headers=None, allow_redirects=True, timeout=20):
                calls.append((url, allow_redirects))
                resp = FakeResponse(
                    301,
                    {"Location": "https://www.amazon.in/dp/B00HFPIIOI?ref=cm_sw_r_share"},
                )
                return resp

        with patch.object(scrapers, "fetch_html", lambda u, session=None: html):
            res = scrapers.scrape("https://amzn.in/d/0gnqMJz5", session=FakeSess())

        self.assertTrue(res["ok"])
        self.assertEqual(res["name"], "Mouse")
        self.assertEqual(res["price"], 799.0)
        self.assertEqual(res["resolved_url"], "https://www.amazon.in/dp/B00HFPIIOI")
        self.assertEqual(calls, [("https://amzn.in/d/0gnqMJz5", False)])

    def test_short_url_529_stops_immediately_without_fallback(self):
        calls = {"get": 0, "pw": 0}

        class FakeSess:
            headers = {"User-Agent": "test"}

            def get(self, url, headers=None, allow_redirects=True, timeout=20):
                calls["get"] += 1
                return FakeResponse(529)

        with patch.dict("os.environ", {"PLAYWRIGHT_FALLBACK": "1"}), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ):
            res = scrapers.scrape("https://dl.flipkart.com/s/Us!jxiuuuN", session=FakeSess())

        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "blocked_529")
        self.assertIn("529", res["error"])
        self.assertEqual(calls, {"get": 1, "pw": 0})

    def test_529_on_regular_url_stops_immediately_no_fallback(self):
        calls = {"http": 0, "pw": 0}

        def fake_http(url, session=None):
            calls["http"] += 1
            raise make_http_error(529)

        with patch.dict("os.environ", {"PLAYWRIGHT_FALLBACK": "1"}), patch.object(
            scrapers, "fetch_html", fake_http
        ), patch.object(
            scrapers, "fetch_html_playwright", lambda u: calls.__setitem__("pw", calls["pw"] + 1)
        ):
            res = scrapers.scrape("https://www.flipkart.com/item?pid=ABC")

        self.assertFalse(res["ok"])
        self.assertEqual(res["blocked"], "blocked_529")
        self.assertEqual(calls, {"http": 1, "pw": 0})


class TestFlipkartOutOfStock(unittest.TestCase):
    def test_jsonld_out_of_stock_detected(self):
        html = (
            '<html><script type="application/ld+json">'
            '{"@type": "Product", "name": "Casio F-91W", '
            '"offers": {"price": 1292, "availability": "https://schema.org/OutOfStock"}}'
            '</script><div class="Nx9bqj">₹1,292</div></html>'
        )
        soup = BeautifulSoup(html, "lxml")
        self.assertTrue(scrapers.is_flipkart_unavailable(soup))
        self.assertEqual(scrapers.parse_flipkart(soup), ("Casio F-91W", None))

        with patch.object(scrapers, "fetch_html", lambda u, session=None: html):
            res = scrapers.scrape("https://www.flipkart.com/casio-f91w/p/itm0dbd35985f508")
        self.assertFalse(res["ok"])
        self.assertIsNone(res["price"])
        self.assertEqual(res["name"], "Casio F-91W")
        self.assertEqual(res["error"], "product currently unavailable (out of stock)")

    def test_jsonld_in_stock_and_mixed_offers_remain_available(self):
        in_stock = BeautifulSoup(
            '<script type="application/ld+json">'
            '{"@type": "Product", "name": "Watch", '
            '"offers": {"price": 889, "availability": "https://schema.org/InStock"}}'
            '</script>',
            "lxml",
        )
        self.assertFalse(scrapers.is_flipkart_unavailable(in_stock))
        self.assertEqual(scrapers.parse_flipkart(in_stock), ("Watch", 889.0))

        mixed = BeautifulSoup(
            '<script type="application/ld+json">'
            '{"@type": "Product", "name": "Watch", "offers": ['
            '{"price": 889, "availability": "https://schema.org/OutOfStock"},'
            '{"price": 999, "availability": "https://schema.org/InStock"}]}'
            '</script>',
            "lxml",
        )
        self.assertFalse(scrapers.is_flipkart_unavailable(mixed))

    def test_missing_availability_or_swatch_text_not_flagged(self):
        soup = BeautifulSoup(
            '<html><div class="swatch">Out of stock</div>'
            '<script type="application/ld+json">'
            '{"@type": "Product", "name": "Watch", "offers": {"price": 889}}'
            '</script></html>',
            "lxml",
        )
        self.assertFalse(scrapers.is_flipkart_unavailable(soup))
        self.assertEqual(scrapers.parse_flipkart(soup), ("Watch", 889.0))


if __name__ == "__main__":
    unittest.main()
