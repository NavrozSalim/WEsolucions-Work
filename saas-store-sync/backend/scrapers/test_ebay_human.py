"""Browse eBay like a person: switches, Chrome mouse and scrolling, home page warm-up."""
from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from scrapers import ebay_common, ebay_human
from scrapers.ebay_common import EBAY_MARKET_AU, EBAY_MARKET_US, EbayBrowserSession, EbayHTTP


class _Pointer:
    def __init__(self, log):
        self.log = log

    def move_to_location(self, x, y):
        self.log.append(("move", x, y))


class _Actions:
    def __init__(self, log):
        self.pointer_action = _Pointer(log)


class _Chain:
    """Stands in for selenium's ActionChains and records what the page was told."""

    log: list = []
    fail = False

    def __init__(self, driver, duration=250, devices=None):
        self.w3c_actions = _Actions(_Chain.log)

    def scroll_from_origin(self, origin, dx, dy):
        _Chain.log.append(("scroll", dy))
        return self

    def perform(self):
        if _Chain.fail:
            raise RuntimeError("chrome refused")


def _driver(width=1200, height=800):
    driver = MagicMock()
    driver.execute_script.side_effect = lambda script, *a: (
        width if "innerWidth" in script else height if "innerHeight" in script else None
    )
    return driver


class SwitchTests(SimpleTestCase):
    def _share(self, value, is_au=False):
        name = "EBAY_AU_HUMAN_BROWSE" if is_au else "EBAY_US_HUMAN_BROWSE"
        with patch.dict(os.environ, {name: value}):
            return ebay_human.share(is_au)

    def test_off_by_default(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ebay_human.share(True), 0.0)
            self.assertEqual(ebay_human.share(False), 0.0)
            self.assertFalse(ebay_human.enabled(True))
            self.assertFalse(ebay_human.enabled(False))

    def test_values(self):
        for value, expected in (("1", 1.0), ("on", 1.0), ("TRUE", 1.0), ("0", 0.0), ("off", 0.0),
                                ("0.5", 0.5), ("7", 1.0), ("-1", 0.0), ("abc", 0.0)):
            self.assertEqual(self._share(value), expected, value)
            self.assertEqual(self._share(value, is_au=True), expected, value)

    def test_each_site_has_its_own_switch(self):
        with patch.dict(os.environ, {"EBAY_AU_HUMAN_BROWSE": "1"}, clear=True):
            self.assertTrue(ebay_human.enabled(True))
            self.assertFalse(ebay_human.enabled(False))

    def test_a_share_picks_pages_by_chance(self):
        with patch.dict(os.environ, {"EBAY_US_HUMAN_BROWSE": "0.5"}):
            with patch("scrapers.ebay_human.random.random", return_value=0.4):
                self.assertTrue(ebay_human.enabled(False))
            with patch("scrapers.ebay_human.random.random", return_value=0.6):
                self.assertFalse(ebay_human.enabled(False))

    def test_max_seconds(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ebay_human.max_seconds(), 6.0)
        with patch.dict(os.environ, {"EBAY_HUMAN_BROWSE_MAX_SEC": "9"}):
            self.assertEqual(ebay_human.max_seconds(), 9.0)
        with patch.dict(os.environ, {"EBAY_HUMAN_BROWSE_MAX_SEC": "x"}):
            self.assertEqual(ebay_human.max_seconds(), 6.0)


@patch("scrapers.ebay_human.time.sleep", lambda *_: None)
class ChromeBrowseTests(SimpleTestCase):
    def setUp(self):
        _Chain.log = []
        _Chain.fail = False
        patcher = patch("selenium.webdriver.common.action_chains.ActionChains", _Chain)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_moves_the_mouse_scrolls_down_then_back_up(self):
        self.assertTrue(ebay_human.browse(_driver()))
        moves = [e for e in _Chain.log if e[0] == "move"]
        scrolls = [e[1] for e in _Chain.log if e[0] == "scroll"]
        self.assertGreaterEqual(len(moves), 1)
        self.assertGreaterEqual(len(scrolls), 3)
        self.assertTrue(all(d > 0 for d in scrolls[:-1]))
        self.assertLess(scrolls[-1], 0)  # a little back up at the end
        for _, x, y in moves:
            self.assertTrue(0 <= x <= 1200 and 0 <= y <= 800, (x, y))

    def test_no_time_left_means_no_scrolling(self):
        self.assertTrue(ebay_human.browse(_driver(), budget=0.5))
        self.assertEqual([e for e in _Chain.log if e[0] == "scroll"], [])

    def test_a_refusing_chrome_does_not_raise(self):
        _Chain.fail = True
        driver = _driver()
        self.assertFalse(ebay_human.browse(driver))

    def test_scroll_falls_back_to_a_script(self):
        driver = _driver()
        with patch("selenium.webdriver.common.actions.wheel_input.ScrollOrigin.from_viewport",
                   side_effect=RuntimeError("no wheel")):
            ebay_human._scroll(driver, 10, 10, 300)
        driver.execute_script.assert_called_with("window.scrollBy(0, arguments[0]);", 300)

    def test_unknown_window_size_uses_a_default(self):
        driver = MagicMock()
        driver.execute_script.side_effect = RuntimeError("no page")
        self.assertEqual(ebay_human._viewport(driver), (1200, 800))

    def test_nudge_moves_once_and_never_raises(self):
        ebay_human.nudge(_driver())
        self.assertEqual(len([e for e in _Chain.log if e[0] == "move"]), 1)
        _Chain.fail = True
        ebay_human.nudge(_driver())


@patch("scrapers.ebay_human.time.sleep", lambda *_: None)
class HomePageWarmUpTests(SimpleTestCase):
    def test_opens_the_home_page_once_per_client(self):
        client = MagicMock()
        client.get.return_value.status_code = 200
        headers = {"User-Agent": "ua", "Referer": "https://www.ebay.com.au/"}

        self.assertTrue(ebay_human.warm_http_client(client, headers, "https://www.ebay.com.au/"))
        self.assertEqual(client.get.call_count, 1)
        args, kwargs = client.get.call_args
        self.assertEqual(args[0], "https://www.ebay.com.au/")
        self.assertEqual(kwargs["headers"]["Referer"], "https://www.google.com/")
        self.assertEqual(kwargs["headers"]["User-Agent"], "ua")
        self.assertEqual(kwargs["impersonate"], "chrome131")
        self.assertEqual(headers["Referer"], "https://www.ebay.com.au/")  # caller's headers untouched

        self.assertFalse(ebay_human.warm_http_client(client, headers, "https://www.ebay.com.au/"))
        self.assertEqual(client.get.call_count, 1)

    def test_a_failed_warm_up_is_not_repeated_and_does_not_raise(self):
        client = MagicMock()
        client.get.side_effect = RuntimeError("proxy down")
        self.assertFalse(ebay_human.warm_http_client(client, {}, "https://www.ebay.com.au/"))
        self.assertFalse(ebay_human.warm_http_client(client, {}, "https://www.ebay.com.au/"))
        self.assertEqual(client.get.call_count, 1)

    def test_no_client_is_ignored(self):
        self.assertFalse(ebay_human.warm_http_client(None, {}, "https://www.ebay.com.au/"))


class AuRequestWarmUpWiringTests(SimpleTestCase):
    def _fetch(self, env):
        client = MagicMock()
        client.get.return_value = MagicMock(status_code=200, text="<html></html>", url="u")
        with patch.dict(os.environ, env, clear=True), \
                patch("scrapers.ebay_au_proxies.proxies_configured", return_value=False), \
                patch.object(EbayHTTP, "_get_client", return_value=client), \
                patch("scrapers.ebay_common.ebay_human.warm_http_client") as warm:
            EbayHTTP.fetch("https://www.ebay.com.au/itm/1", "AU", {}, EBAY_MARKET_AU)
        return warm

    def test_au_requests_open_the_home_page_first_when_on(self):
        warm = self._fetch({"EBAY_AU_HUMAN_BROWSE": "1"})
        warm.assert_called_once()
        self.assertEqual(warm.call_args[0][2], "https://www.ebay.com.au/")

    def test_nothing_changes_when_off(self):
        self._fetch({}).assert_not_called()

    def test_the_us_switch_does_not_touch_au_requests(self):
        self._fetch({"EBAY_US_HUMAN_BROWSE": "1"}).assert_not_called()


class ChromeWiringTests(SimpleTestCase):
    """The item page is browsed after it loads, only when the site's switch is on."""

    def _run(self, market, env, html=None):
        html = html or ("<html>" + ebay_common.PRODUCT_SIGNALS[0] + "x" * 8000 + "</html>")
        driver = MagicMock()
        driver.page_source = html
        driver.current_url = "https://www.ebay.com/itm/1"
        session: dict = {}
        with patch.dict(os.environ, env, clear=True), \
                patch.object(ebay_common.EbayDriver, "get_or_create", return_value=driver), \
                patch.object(EbayBrowserSession, "_apply_region_browser_profile"), \
                patch.object(EbayBrowserSession, "_wait_until_product_or_stable_challenge",
                             return_value=html) as wait, \
                patch.object(EbayBrowserSession, "_finalize_bin_price_hydration", return_value=html), \
                patch.object(EbayHTTP, "import_cookies_from_selenium"), \
                patch("scrapers.ebay_common._human_pause") as pause, \
                patch("scrapers.ebay_common.ebay_human.browse") as browse:
            EbayBrowserSession.warm_and_fetch(
                "https://www.ebay.com/itm/1" if market == EBAY_MARKET_US else "https://www.ebay.com.au/itm/1",
                "USA" if market == EBAY_MARKET_US else "AU", session, market,
            )
        return browse, pause, wait, session

    def test_us_chrome_browses_the_item_when_on(self):
        browse, _, wait, session = self._run(EBAY_MARKET_US, {"EBAY_US_HUMAN_BROWSE": "1"})
        browse.assert_called_once()
        self.assertTrue(wait.call_args.kwargs["human"])
        self.assertTrue(session[ebay_common._ebay_sk(EBAY_MARKET_US, "human_browse")])

    def test_us_chrome_does_not_browse_when_off(self):
        browse, _, wait, session = self._run(EBAY_MARKET_US, {})
        browse.assert_not_called()
        self.assertFalse(wait.call_args.kwargs["human"])
        self.assertFalse(session[ebay_common._ebay_sk(EBAY_MARKET_US, "human_browse")])

    def test_au_chrome_browses_when_the_au_switch_is_on(self):
        browse, pause, _, _ = self._run(EBAY_MARKET_AU, {"EBAY_AU_HUMAN_BROWSE": "1"})
        browse.assert_called_once()
        pause.assert_called()  # the home page warm-up pause

    def test_au_chrome_ignores_the_us_switch(self):
        browse, _, _, _ = self._run(EBAY_MARKET_AU, {"EBAY_US_HUMAN_BROWSE": "1"})
        browse.assert_not_called()

    def test_a_blocked_page_is_not_browsed(self):
        blocked = "<html><head><title>Pardon Our Interruption...</title></head><body>x</body></html>"
        browse, _, _, _ = self._run(EBAY_MARKET_US, {"EBAY_US_HUMAN_BROWSE": "1"}, html=blocked)
        browse.assert_not_called()
