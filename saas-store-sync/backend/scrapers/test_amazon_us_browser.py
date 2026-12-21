"""Amazon US session and lazy-loading tests. No network or Chrome required."""
import os
from unittest.mock import MagicMock, PropertyMock, patch

from curl_cffi import requests as curl_requests
from django.test import SimpleTestCase

from discovery.engine import _amazon_browser_html
from scrapers.amazon_us_scraper import (
    AmazonDriver, AmazonHTTP, AmazonScraper, close_amazon_us_session, scrape_amazon_us,
)
from scrapers.core import ScrapeResult
from scrapers.stop_signal import ScrapeStopped


URL = "https://www.amazon.com/dp/B000000001"
PRODUCT = '<html><span id="productTitle">Desk lamp</span></html>'
LOADED = PRODUCT.replace(
    '</html>',
    '<div id="corePrice_feature_div"><span class="a-price">'
    '<span class="a-offscreen">$19.95</span></span></div></html>',
)


class AmazonUSCookieTests(SimpleTestCase):
    @patch("scrapers.amazon_us_proxies.acquire_proxy", return_value=None)
    def test_http_preferences_are_scoped_and_session_cookies_are_reused(self, _proxy):
        state = {}
        self.addCleanup(close_amazon_us_session, state)
        client = AmazonHTTP._get_session(state)
        client.cookies.set("sample", "retained", domain=".amazon.com", secure=True)
        self.assertIs(AmazonHTTP._get_session(state), client)
        jar = {c.name: c for c in client.cookies.jar}
        self.assertEqual({n: c.value for n, c in jar.items()}, {
            "i18n-prefs": "USD", "lc-main": "en_US", "sample": "retained",
        })
        # Scoped to amazon.com over HTTPS only: never sent to amazon.com.au,
        # plain http or other sites.
        self.assertTrue(all(c.domain == ".amazon.com" and c.secure for c in jar.values()))

    @patch("scrapers.amazon_us_proxies.acquire_proxy", return_value=None)
    def test_http_session_talks_like_chrome(self, _proxy):
        # Amazon US answers Python's plain HTTP client with its checkpoint page,
        # so the HTTP session must be curl_cffi impersonating Chrome, with
        # Chrome's own headers rather than a rotated User-Agent from another browser.
        state = {}
        self.addCleanup(close_amazon_us_session, state)
        client = AmazonHTTP._get_session(state)
        self.assertIsInstance(client, curl_requests.Session)
        self.assertEqual(client.impersonate, "chrome")
        self.assertNotIn("User-Agent", client.headers)

    def test_client_errors_become_scrape_failures(self):
        from curl_cffi.requests import exceptions as curl_errors

        cases = (
            (curl_errors.Timeout("slow"), "timeout"),
            (curl_errors.ConnectionError("refused"), "connection_error"),
            (curl_errors.RequestException("tls"), "request_error"),
        )
        for exc, code in cases:
            session = MagicMock()
            session.get.side_effect = exc
            with patch.object(AmazonHTTP, "_get_session", return_value=session), \
                    patch.object(AmazonHTTP, "_ensure_zip"), \
                    patch("scrapers.amazon_us_proxies.wait_for_gap"):
                self.assertEqual(AmazonHTTP.fetch(URL, {}).error_code, code)

    @patch.object(AmazonDriver, "create")
    def test_browser_seeds_only_us_preferences_without_a_page_load(self, create):
        driver = AmazonDriver.create_us()
        self.assertIs(driver, create.return_value)
        driver.get.assert_not_called()
        command, params = driver.execute_cdp_cmd.call_args.args
        self.assertEqual(command, "Network.setCookies")
        cookies = params["cookies"]
        self.assertEqual({c["name"]: c["value"] for c in cookies}, {"i18n-prefs": "USD", "lc-main": "en_US"})
        self.assertTrue(all(c["domain"] == ".amazon.com" and c["secure"] for c in cookies))

    def test_one_off_call_releases_its_cookie_session(self):
        client = MagicMock()

        def fetch(url, state, *, first_allowed):
            self.assertTrue(first_allowed)
            state["amazon_http_session"] = client
            return ScrapeResult.ok(12, 1)

        with patch.object(AmazonHTTP, "scrape_with_retry", side_effect=fetch):
            scrape_amazon_us(URL, "USA")
            client.close.assert_called_once()
            state = {}
            scrape_amazon_us(URL, "USA", state)
            client.close.assert_called_once()
            close_amazon_us_session(state)
            self.assertEqual(client.close.call_count, 2)


class AmazonUSScrollTests(SimpleTestCase):
    def test_no_scroll_on_challenge_or_block(self):
        for message in ("Robot Check", "Access denied", "Click the button below to continue shopping"):
            driver = MagicMock(page_source=f"<html>{message}</html>")
            self.assertEqual(AmazonDriver.read_us_product_html(driver), driver.page_source)
            driver.execute_script.assert_not_called()

    @patch("scrapers.amazon_us_scraper.time.sleep")
    def test_scroll_restores_position_and_reads_updated_product(self, _sleep):
        driver = MagicMock()
        type(driver).page_source = PropertyMock(side_effect=[PRODUCT, LOADED])
        driver.execute_script.return_value = 0
        self.assertEqual(AmazonDriver.read_us_product_html(driver), LOADED)
        self.assertEqual(driver.execute_script.call_count, 2)
        self.assertEqual(driver.execute_script.call_args.args[1], 0)

    def test_stop_restores_position_and_propagates(self):
        driver = MagicMock(page_source=PRODUCT)
        driver.execute_script.return_value = 37
        with patch("scrapers.amazon_us_scraper.time.sleep", side_effect=ScrapeStopped):
            with self.assertRaises(ScrapeStopped):
                AmazonDriver.read_us_product_html(driver)
        self.assertEqual(driver.execute_script.call_args.args[1], 37)

    def test_scroll_failure_keeps_original_html(self):
        driver = MagicMock(page_source=PRODUCT)
        driver.execute_script.side_effect = RuntimeError("Script unavailable")
        self.assertEqual(AmazonDriver.read_us_product_html(driver), PRODUCT)

    @patch("scrapers.amazon_us_scraper.time.sleep")
    def test_short_page_needs_no_pause_or_return_scroll(self, sleep):
        driver = MagicMock(page_source=PRODUCT)
        driver.execute_script.return_value = None
        self.assertEqual(AmazonDriver.read_us_product_html(driver), PRODUCT)
        driver.execute_script.assert_called_once()
        sleep.assert_not_called()

    @patch.dict(os.environ, {"AMAZON_US_SELENIUM_FALLBACK": "1"})
    @patch("scrapers.amazon_us_proxies.proxies_configured", return_value=False)
    @patch.object(AmazonHTTP, "scrape_with_retry", return_value=ScrapeResult(error_code="no_price"))
    @patch.object(AmazonDriver, "create_us")
    @patch.object(AmazonScraper, "set_zip_on_product_page", return_value=True)
    @patch.object(AmazonDriver, "read_us_product_html", return_value=LOADED)
    @patch("scrapers.amazon_us_scraper.random_delay")
    @patch("scrapers.amazon_us_scraper.time.sleep")
    def test_first_and_later_products_share_browser(self, _sleep, _delay, read, setup, create, _http, _proxy):
        state = {}
        self.addCleanup(close_amazon_us_session, state)
        driver = create.return_value
        driver.page_source = PRODUCT
        for url in (URL, URL + "?second"):
            self.assertEqual(scrape_amazon_us(url, "USA", state)["price"], 19.95)
        create.assert_called_once()
        setup.assert_called_once_with(driver, URL, probe=False)
        driver.get.assert_called_once_with(URL + "?second")
        self.assertEqual(read.call_count, 2)
        driver.quit.assert_not_called()

    @patch("scrapers.core.random_delay")
    @patch.object(AmazonDriver, "create_us")
    @patch.object(AmazonScraper, "set_zip_on_product_page", return_value=True)
    @patch.object(AmazonDriver, "read_us_product_html", return_value=LOADED)
    def test_discovery_reuses_zip_page_then_navigates_once_per_product(self, read, setup, create, _delay):
        state = {}
        self.assertEqual(_amazon_browser_html(URL, "amazon_us", state), LOADED)
        self.assertEqual(_amazon_browser_html(URL + "?second", "amazon_us", state), LOADED)
        setup.assert_called_once_with(create.return_value, URL)
        create.return_value.get.assert_called_once_with(URL + "?second")
        self.assertEqual(read.call_count, 2)

    @patch("scrapers.core.random_delay")
    @patch("scrapers.amazon_au_scraper._ensure_au_location")
    @patch.object(AmazonDriver, "create")
    def test_discovery_au_keeps_its_own_browser_settings(self, create, setup, _delay):
        driver = create.return_value
        driver.page_source = LOADED
        url = "https://www.amazon.com.au/dp/B000000001"
        state = {}
        self.assertEqual(_amazon_browser_html(url, "amazon_au", state), LOADED)
        setup.assert_called_once_with(driver, state)
        driver.execute_cdp_cmd.assert_not_called()
        driver.execute_script.assert_not_called()


class AmazonUSChromeFallbackTests(SimpleTestCase):
    """Chrome costs 40-120 s a product: use it only where it can still help."""

    def _scrape(self, http_code):
        from scrapers import amazon_us_scraper

        http = ScrapeResult(error_code=http_code, error_message=http_code)
        with patch.object(amazon_us_scraper.amazon_us_breaker, "reserve", return_value=(True, None, None)), \
                patch.object(AmazonHTTP, "scrape_with_retry", return_value=http), \
                patch.object(amazon_us_scraper, "_browser_fallback", return_value=http) as chrome:
            result = amazon_us_scraper._scrape_in_session(URL, {})
        return result, chrome

    def test_removed_product_skips_chrome(self):
        for code in ("not_found", "http_404", "http_410"):
            result, chrome = self._scrape(code)
            chrome.assert_not_called()
            self.assertEqual(result["error_code"], code)
            self.assertIsNone(result["price"])

    def test_missing_price_still_tries_chrome(self):
        for code in ("no_price", "map_price_unavailable", "blocked_blocked"):
            _result, chrome = self._scrape(code)
            chrome.assert_called_once()

    def test_chrome_does_not_reload_a_page_that_was_not_a_product_page(self):
        failed = ScrapeResult(error_code="not_product_page", error_message="Not a product page")
        with patch.object(AmazonScraper, "fetch_and_parse", return_value=failed) as fetch, \
                patch("scrapers.amazon_us_scraper.backoff_delay"):
            result = AmazonScraper.scrape_with_retry(URL, MagicMock())
        self.assertEqual(fetch.call_count, 1)
        self.assertEqual(result.error_code, "not_product_page")

    def test_chrome_still_retries_a_parse_failure_once(self):
        failed = ScrapeResult(error_code="parse_failed", error_message="parse")
        with patch.object(AmazonScraper, "fetch_and_parse", return_value=failed) as fetch, \
                patch("scrapers.amazon_us_scraper.backoff_delay"):
            AmazonScraper.scrape_with_retry(URL, MagicMock())
        self.assertEqual(fetch.call_count, 2)
