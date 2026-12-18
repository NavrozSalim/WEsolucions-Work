"""Amazon US pause switch: pause when nearly all pages are refused, test pages after, resume on success."""
import os
from types import SimpleNamespace
from unittest import mock

from django.core.cache import cache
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

    def test_pages_finishing_during_the_pause_do_not_extend_it(self):
        self._refuse(10)
        self._refuse(10)  # in-flight results after the pause began
        self.now = T0 + 301
        self.assertTrue(breaker.check()[0])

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

    def test_real_blocks_still_hit_the_limit(self):
        from catalog.scrape_failure import leave_pending_after_block

        pm = mock.Mock(failed_sync_count=0)
        self.assertTrue(leave_pending_after_block(pm, "blocked_captcha"))
        self.assertTrue(leave_pending_after_block(pm, "blocked_captcha"))
        self.assertFalse(leave_pending_after_block(pm, "blocked_captcha"))
