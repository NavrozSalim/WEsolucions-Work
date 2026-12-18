"""Amazon US pause switch: pause when nearly all pages are refused, test pages after, resume on success."""
import os
from io import StringIO
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings

from scrapers import amazon_us_breaker as breaker
from scrapers.core import ScrapeResult

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "breaker-tests"}}
ENV = {
    "AMAZON_US_BREAKER": "1",
    "AMAZON_US_BREAKER_MIN_TRIES": "10",
    "AMAZON_US_BREAKER_BLOCK_RATIO": "0.9",
    "AMAZON_US_BREAKER_PAUSE_MIN": "5",
    "AMAZON_US_BREAKER_PROBES": "3",
    "AMAZON_US_BREAKER_WINDOW_MIN": "10",
    "AMAZON_US_MIN_REQUEST_GAP_SEC": "0",
}
T0 = 1_800_000_000.0


@override_settings(CACHES=LOCMEM)
class BreakerTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()
        self.now = T0
        self.clock = mock.patch("scrapers.amazon_us_breaker.time.time", side_effect=lambda: self.now)
        self.clock.start()

    def tearDown(self):
        self.clock.stop()
        self.env.stop()
        cache.clear()

    def _refuse(self, n, code="blocked_blocked"):
        for _ in range(n):
            breaker.record(code)

    def test_pauses_when_nearly_all_refused(self):
        self._refuse(9)
        self.assertEqual(breaker.check(), (True, None))  # below the minimum
        self._refuse(1, "blocked_captcha")
        allowed, until = breaker.check()
        self.assertFalse(allowed)
        self.assertEqual(until, T0 + 300)

    def test_successes_keep_it_running(self):
        for _ in range(3):
            breaker.record(success=True)
        self._refuse(12)  # 12 of 15 refused = 80%, under 90%
        self.assertTrue(breaker.check()[0])

    def test_timeouts_and_parse_errors_are_neutral(self):
        self._refuse(20, "timeout")
        self._refuse(20, "not_product_page")
        self.assertTrue(breaker.check()[0])

    def test_test_pages_after_pause_then_resume_on_success(self):
        self._refuse(10)
        self.now = T0 + 301  # pause over
        self.assertEqual([breaker.check()[0] for _ in range(4)], [True, True, True, False])
        breaker.record(success=True)
        self.assertTrue(breaker.check()[0])
        self.assertTrue(breaker.check()[0])
        self.assertIsNone(breaker.status()["paused_until"])

    def test_all_test_pages_refused_pauses_again_same_length(self):
        self._refuse(10)
        self.now = T0 + 301
        for _ in range(3):
            self.assertTrue(breaker.check()[0])
            breaker.record("blocked_blocked")
        allowed, until = breaker.check()
        self.assertFalse(allowed)
        self.assertEqual(until, T0 + 301 + 300)
        self.assertEqual(breaker.status()["pauses_last_24h"], 2)

    def test_missing_fifth_result_pauses_once_then_allows_new_tests(self):
        with mock.patch.dict(os.environ, {"AMAZON_US_BREAKER_PROBES": "5"}):
            self._refuse(10)
            self.now += 301
            for _ in range(4):
                self.assertTrue(breaker.check()[0])
                breaker.record("timeout")
            self.now += 200  # start the timer only after the last slot is taken
            self.assertIsNone(breaker.status()["result_wait_sec"])
            self.assertTrue(breaker.check()[0])
            self.now += breaker.PROBE_TIMEOUT_SEC - 1
            for _ in range(5):
                self.assertEqual(breaker.check(), (False, None))
            st = breaker.status()
            self.assertEqual((st["test_pages_left"], st["test_pages_failed"], st["result_wait_sec"]), (0, 4, 1))
            self.now += 1
            until = self.now + 300
            self.assertEqual(breaker.check(), (False, until))
            breaker.record(success=True)  # a late reply cannot cancel the new pause
            self.now += 10
            self.assertEqual(breaker.check(), (False, until))
            self.assertEqual(breaker.status()["pauses_last_24h"], 2)
            self.now = until
            self.assertEqual([breaker.check()[0] for _ in range(6)], [True] * 5 + [False])
            breaker.record(success=True)
            self.assertFalse(breaker.status()["testing"])
            self.assertIsNone(cache.get(breaker._PROBE_DEADLINE))

    def test_status_recovers_old_exhausted_round_without_sending_a_request(self):
        self._refuse(10)
        self.now += 301
        cache.set(breaker._PROBE_LEFT, -40, 3600)  # old worker kept decrementing
        cache.set(breaker._PROBE_FAILED, 2, 3600)
        output = StringIO()
        call_command("amazon_us_breaker", stdout=output)
        self.assertIn("test pages left 0, failed 2, waiting up to 120s", output.getvalue())
        self.now += 30
        self.assertEqual(breaker.status()["result_wait_sec"], 90)
        self.assertEqual(cache.get(breaker._PROBE_LEFT), -40)
        self.now += 90
        call_command("amazon_us_breaker", stdout=output)
        self.assertIn("PAUSED until", output.getvalue())
        self.assertEqual(breaker.check(), (False, self.now + 300))

    def test_reset_clears_pending_deadline(self):
        self._refuse(10)
        self.now += 301
        for _ in range(3):
            breaker.check()
        self.assertIsNotNone(cache.get(breaker._PROBE_DEADLINE))
        breaker.reset()
        self.assertIsNone(cache.get(breaker._PROBE_DEADLINE))
        self.assertEqual(breaker.check(), (True, None))

    def test_fetch_exception_accounts_for_reserved_test_slot(self):
        from scrapers.amazon_us_scraper import AmazonHTTP

        self._refuse(10)
        self.now += 301
        for _ in range(2):
            self.assertTrue(breaker.check()[0])
            breaker.record("timeout")
        with mock.patch.object(AmazonHTTP, "fetch", side_effect=RuntimeError("broken fetch")), \
                mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "broken fetch"):
                AmazonHTTP.scrape_with_retry("https://www.amazon.com/dp/B0BKT3MP7F", {})
        self.assertEqual(breaker.check(), (False, self.now + 300))

    def test_pages_finishing_during_the_pause_do_not_extend_it(self):
        self._refuse(10)
        self._refuse(10)  # in-flight results after the pause began
        self.now = T0 + 301
        self.assertTrue(breaker.check()[0])

    @mock.patch.dict(os.environ, {"AMAZON_US_MIN_REQUEST_GAP_SEC": "6", "AMAZON_US_SELENIUM_FALLBACK": "1"})
    def test_concurrent_workers_share_gap_and_captcha_uses_only_one_slot(self):
        from scrapers.amazon_us_scraper import AmazonDriver, AmazonHTTP, scrape_amazon_us

        self._refuse(10)
        self.now += 301
        url = "https://www.amazon.com/dp/B0BKT3MP7F"
        with mock.patch.object(AmazonHTTP, "fetch", return_value=ScrapeResult(error_code="blocked_captcha")) as fetch, \
                mock.patch.object(AmazonDriver, "create_us") as create, \
                mock.patch("scrapers.amazon_us_proxies.mark_blocked"), \
                self.assertLogs("scrapers.amazon_us", level="WARNING") as logs:
            for i in range(3):
                out = scrape_amazon_us(url, "USA", {})
                self.assertEqual(out["error_code"], "blocked_recovery")
                self.assertIn("blocked_captcha", out["error_message"])
                self.assertEqual(scrape_amazon_us(url, "USA", {})["error_code"], "blocked_paused")
                self.assertEqual(fetch.call_count, i + 1)
                self.now += 6
        create.assert_not_called()
        self.assertTrue(any("recovery 3/3 asin=B0BKT3MP7F http=blocked_captcha" in s for s in logs.output))
        self.assertIsNotNone(breaker.status()["paused_until"])

    def test_retry_cannot_take_a_recovery_slot(self):
        self._refuse(10)
        self.now += 301
        self.assertEqual(breaker.reserve(allow_probe=False), (False, None, None))
        self.assertEqual(breaker.status()["test_pages_left"], 3)

    @mock.patch.dict(os.environ, {"AMAZON_US_SELENIUM_FALLBACK": "1", "AMAZON_US_SELENIUM_WITH_PROXIES": "1"})
    def test_recovery_clicks_plain_shopping_prompt_once_on_reused_browser(self):
        from scrapers.amazon_us_scraper import AmazonHTTP, scrape_amazon_us

        self._refuse(10)
        self.now += 301
        url = "https://www.amazon.com/dp/B0DPNQ3GX5"
        prompt = ('<html>To continue, please click the “Continue shopping” button below.'
                  '<button>Continue shopping</button></html>')
        product = ('<html><span id="productTitle">Cables</span>'
                   '<div id="corePrice_feature_div"><span class="a-price">'
                   '<span class="a-offscreen">$16.49</span></span></div>'
                   '<div id="availability">Only 4 left in stock</div></html>')
        http = mock.Mock()
        http.get.return_value = mock.Mock(status_code=200, text=prompt, url=url)
        driver = mock.Mock(current_url=url, page_source=prompt)
        button = mock.Mock(text="Continue shopping")
        button.click.side_effect = lambda: setattr(driver, "page_source", product)
        driver.execute_script.return_value = None
        driver.find_elements.side_effect = [[], [button], [mock.Mock()]]
        state = {"amazon_us_driver": driver, "amazon_us_location_set": True}
        with mock.patch.object(AmazonHTTP, "_get_session", return_value=http), \
                mock.patch.object(AmazonHTTP, "_ensure_zip"), \
                mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=True), \
                mock.patch("scrapers.amazon_us_proxies.wait_for_gap"), \
                mock.patch("scrapers.core.save_debug_html"), \
                mock.patch("scrapers.amazon_us_scraper.random_delay"), \
                self.assertLogs("scrapers.amazon_us", level="INFO") as logs:
            out = scrape_amazon_us(url, "USA", state)
        http.get.assert_called_once()
        driver.get.assert_called_once_with(url)
        button.click.assert_called_once()
        self.assertEqual((out["price"], out["stock"]), (16.49, 4))
        self.assertTrue(any("http=blocked_shopping_prompt result=ok" in line for line in logs.output))
        self.assertTrue(any("clicked Continue shopping" in line for line in logs.output))
        self.assertEqual(breaker.status()["window_ok"], 1)
        self.assertFalse(breaker.status()["testing"])

    def test_generic_block_cannot_trigger_browser_recovery(self):
        from scrapers.amazon_us_scraper import AmazonDriver, AmazonHTTP, scrape_amazon_us

        self._refuse(10)
        self.now += 301
        with mock.patch.object(AmazonHTTP, "fetch", return_value=ScrapeResult(error_code="blocked_blocked")), \
                mock.patch("scrapers.amazon_us_proxies.mark_blocked"), \
                mock.patch.object(AmazonDriver, "create_us") as create:
            out = scrape_amazon_us("https://www.amazon.com/dp/B0DPNQ3GX5", "USA", {})
        create.assert_not_called()
        self.assertEqual(out["error_code"], "blocked_recovery")
        self.assertEqual(breaker.status()["test_pages_failed"], 1)

    @mock.patch.dict(os.environ, {"AMAZON_US_SELENIUM_FALLBACK": "1", "AMAZON_US_SELENIUM_WITH_PROXIES": "1"})
    def test_browser_price_on_last_test_resumes_without_recording_http_failure(self):
        from scrapers.amazon_us_scraper import AmazonDriver, AmazonHTTP, AmazonScraper, scrape_amazon_us

        self._refuse(10)
        self.now += 301
        for _ in range(2):
            self.assertTrue(breaker.check()[0])
            breaker.record("timeout")
        url = "https://www.amazon.com/dp/B0BKT3MP7F"
        html = ('<html><span id="productTitle">Test item</span>'
                '<div id="corePrice_feature_div"><span class="a-price">'
                '<span class="a-offscreen">$19.95</span></span></div>'
                '<div id="availability">Only 3 left in stock</div></html>')
        driver = mock.Mock(current_url=url, page_source=html)
        with mock.patch.object(AmazonHTTP, "fetch", return_value=ScrapeResult(error_code="no_price")) as fetch, \
                mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=True), \
                mock.patch.object(AmazonDriver, "create_us", return_value=driver), \
                mock.patch.object(AmazonScraper, "set_zip_on_product_page", return_value=True), \
                mock.patch.object(AmazonDriver, "read_us_product_html", return_value=html), \
                mock.patch.object(AmazonScraper, "scrape_with_retry") as retry:
            out = scrape_amazon_us(url, "USA", {})
        fetch.assert_called_once()
        retry.assert_not_called()
        self.assertEqual((out["price"], out["stock"]), (19.95, 3))
        self.assertFalse(breaker.status()["testing"])
        self.assertIsNone(breaker.status()["paused_until"])
        self.assertEqual(breaker.status()["window_ok"], 1)

    def test_reused_browser_verification_is_one_failed_result(self):
        from scrapers.amazon_us_scraper import AmazonHTTP, AmazonScraper, scrape_amazon_us

        self._refuse(10)
        self.now += 301
        url = "https://www.amazon.com/dp/B0BKT3MP7F"
        driver = mock.Mock(current_url="https://www.amazon.com/checkpoint/continue",
                           page_source="<html>I am human</html>")
        state = {"amazon_us_driver": driver, "amazon_us_location_set": True}
        with mock.patch.dict(os.environ, {"AMAZON_US_SELENIUM_FALLBACK": "1"}), \
                mock.patch.object(AmazonHTTP, "fetch", return_value=ScrapeResult(error_code="no_price")), \
                mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=False), \
                mock.patch("scrapers.amazon_us_scraper.random_delay"), \
                mock.patch.object(AmazonScraper, "solve_captcha") as solve:
            out = scrape_amazon_us(url, "USA", state)
        driver.get.assert_called_once_with(url)
        solve.assert_not_called()
        self.assertIn("blocked_verification", out["error_message"])
        self.assertEqual(breaker.status()["test_pages_failed"], 1)
        self.assertEqual(breaker.status()["test_pages_left"], 2)

    def test_off_switch(self):
        with mock.patch.dict(os.environ, {"AMAZON_US_BREAKER": "0"}):
            self._refuse(50)
            self.assertEqual(breaker.check(), (True, None))

    def test_reset_resumes_at_once(self):
        self._refuse(10)
        self.assertFalse(breaker.check()[0])
        breaker.reset()
        self.assertTrue(breaker.check()[0])


@override_settings(CACHES=LOCMEM)
class ScraperUsesBreakerTests(SimpleTestCase):
    def setUp(self):
        cache.clear()
        self.env = mock.patch.dict(os.environ, ENV)
        self.env.start()

    def tearDown(self):
        self.env.stop()
        cache.clear()

    def test_paused_scrape_sends_nothing_and_says_so(self):
        from scrapers.amazon_us_scraper import AmazonHTTP, scrape_amazon_us

        for _ in range(10):
            breaker.record("blocked_blocked")
        with mock.patch.object(AmazonHTTP, "fetch") as fetch, \
                mock.patch("scrapers.amazon_us_scraper.AmazonDriver.create") as chrome:
            out = scrape_amazon_us("https://www.amazon.com/dp/B0DPNQ3GX5", "USA", {})
        fetch.assert_not_called()
        chrome.assert_not_called()
        self.assertEqual(out["error_code"], "blocked_paused")
        self.assertIn("paused", out["error_message"])

    def test_each_fetch_is_counted(self):
        from scrapers.amazon_us_scraper import AmazonHTTP

        refused = ScrapeResult(success=False, error_code="blocked_captcha", error_message="Blocked: captcha")
        with mock.patch.object(AmazonHTTP, "fetch", return_value=refused), \
                mock.patch("scrapers.amazon_us_proxies.proxies_configured", return_value=False), \
                mock.patch("scrapers.amazon_us_scraper.backoff_delay"):
            for _ in range(4):
                AmazonHTTP.scrape_with_retry("https://www.amazon.com/dp/B0DPNQ3GX5", {})
        # 3 tries per call: the 10th refusal paused it, so the 4th call stopped early
        self.assertFalse(breaker.check()[0])


class ListingProtectionTests(SimpleTestCase):
    def _product(self, code, name):
        return SimpleNamespace(vendor=SimpleNamespace(code=code, name=name))

    def test_amazon_blocks_keep_the_listing(self):
        from catalog.scrape_failure import is_vendor_block

        amazon = self._product("amazonus", "AmazonUS")
        for code in ("blocked_blocked", "blocked_captcha", "captcha", "captcha_unsolved", "dog_page", "blocked_paused"):
            self.assertTrue(is_vendor_block(amazon, {"price": None, "error_code": code}), code)

    def test_amazon_real_failures_still_fail(self):
        from catalog.scrape_failure import is_vendor_block

        amazon = self._product("amazonus", "AmazonUS")
        for code in ("no_price", "not_found", "not_product_page", "timeout", ""):
            self.assertFalse(is_vendor_block(amazon, {"price": None, "error_code": code}), code)
        self.assertFalse(is_vendor_block(amazon, {"price": 10.0, "error_code": "blocked_blocked"}))

    def test_ebay_unchanged(self):
        from catalog.scrape_failure import is_vendor_block

        ebay = self._product("ebayus", "eBay US")
        self.assertTrue(is_vendor_block(ebay, {"price": None, "error_code": "blocked"}))
        self.assertFalse(is_vendor_block(ebay, {"price": None, "error_code": "blocked_blocked"}))

    def test_pause_does_not_count_toward_the_retry_limit(self):
        from catalog.scrape_failure import leave_pending_after_block

        pm = mock.Mock(failed_sync_count=2)
        self.assertTrue(leave_pending_after_block(pm, "blocked_paused", "Amazon US scraping paused"))
        self.assertEqual(pm.failed_sync_count, 2)
        self.assertTrue(pm.scrape_error.startswith("blocked_paused"))

    def test_failed_recovery_does_not_zero_a_listing_at_the_retry_limit(self):
        from catalog.scrape_failure import is_vendor_block, leave_pending_after_block

        pm = mock.Mock(failed_sync_count=2)
        amazon = self._product("amazonus", "AmazonUS")
        self.assertTrue(is_vendor_block(amazon, {"price": None, "error_code": "blocked_recovery"}))
        self.assertTrue(leave_pending_after_block(pm, "blocked_recovery", "Test failed"))
        self.assertEqual(pm.failed_sync_count, 2)
        pm.save.assert_called_once_with(update_fields=["scrape_error"])

    def test_real_blocks_still_hit_the_limit(self):
        from catalog.scrape_failure import leave_pending_after_block

        pm = mock.Mock(failed_sync_count=0)
        self.assertTrue(leave_pending_after_block(pm, "blocked_captcha"))
        self.assertTrue(leave_pending_after_block(pm, "blocked_captcha"))
        self.assertFalse(leave_pending_after_block(pm, "blocked_captcha"))
