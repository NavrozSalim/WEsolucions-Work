"""Amazon US proxy rotation: every proxy in use at once, shared gap and cooldown. No network."""
import os
from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, override_settings

from scrapers import amazon_us_proxies
from scrapers.amazon_us_scraper import AmazonHTTP, _PARKED_SESSIONS_KEY, close_amazon_us_session
from scrapers.costco_au_proxies import ProxyAssignment

URLS = [f"http://user{i}:secret{i}@10.0.0.{i}:8000" for i in range(1, 4)]
ENV = {"AMAZON_US_PROXY_URLS": ",".join(URLS), "AMAZON_US_MIN_REQUEST_GAP_SEC": "20"}
URL = "https://www.amazon.com/dp/B000000001"
PAGE = (
    '<html><span id="productTitle">Desk lamp</span>'
    '<div id="corePrice_feature_div"><span class="a-price">'
    '<span class="a-offscreen">$19.95</span></span></div></html>'
)
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "amzus-rotation"}}


@override_settings(CACHES=LOCMEM)
class RotationTests(SimpleTestCase):
    def setUp(self):
        patcher = mock.patch.dict(os.environ, ENV)
        patcher.start()
        self.addCleanup(patcher.stop)
        amazon_us_proxies.reset_pool_for_tests()
        self.addCleanup(amazon_us_proxies.reset_pool_for_tests)
        cache.clear()
        self.addCleanup(cache.clear)

    def test_each_page_goes_to_a_proxy_no_worker_used_within_the_gap(self):
        picked = [amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0) for _ in range(3)]
        self.assertEqual(sorted(a.index for a in picked), [0, 1, 2])
        # All three were used within the gap: the next page has to wait.
        self.assertIsNone(amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0))

    def test_gap_is_shared_by_other_worker_processes(self):
        first = amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0)
        amazon_us_proxies.reset_pool_for_tests()  # another process: its own pool, same Redis
        others = {amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0).index for _ in range(2)}
        self.assertNotIn(first.index, others)

    def test_refused_proxy_is_skipped_by_every_worker_until_its_cooldown_ends(self):
        refused = amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0)
        amazon_us_proxies.mark_blocked(refused)
        amazon_us_proxies.reset_pool_for_tests()  # another process never saw the refusal
        for _ in range(10):
            cache.delete_many([amazon_us_proxies._gap_key(u) for u in URLS])
            got = amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0)
            self.assertNotEqual(got.index, refused.index)

    def test_every_proxy_cooling_falls_back_at_once(self):
        for u in URLS:
            cache.set(amazon_us_proxies._cool_key(u), 1, 300)
        self.assertIsNone(amazon_us_proxies.reserve_ready_proxy())

    def test_rotation_can_be_turned_off(self):
        with mock.patch.dict(os.environ, {"AMAZON_US_PROXY_ROTATE": "0"}):
            self.assertIsNone(amazon_us_proxies.reserve_ready_proxy(max_wait_sec=0))

    def test_shared_keys_never_contain_the_proxy_address(self):
        for u in URLS:
            for key in (amazon_us_proxies._gap_key(u), amazon_us_proxies._cool_key(u)):
                self.assertNotIn("10.0.0", key)
                self.assertNotIn("secret", key)


class FetchRotationTests(SimpleTestCase):
    def _assignment(self, i):
        return ProxyAssignment(index=i, url=URLS[i], label=f"10.0.0.{i + 1}:8000")

    def test_lane_keeps_one_session_per_proxy_and_sets_the_zip_once_each(self):
        page = mock.MagicMock(status_code=200, text=PAGE, url=URL)
        zip_ok = mock.MagicMock(status_code=200)
        zip_ok.json.return_value = {"isAddressUpdated": True}
        order = iter([self._assignment(0), self._assignment(1), self._assignment(0)])
        state = {}
        self.addCleanup(close_amazon_us_session, state)
        with mock.patch("scrapers.amazon_us_proxies.reserve_ready_proxy", side_effect=lambda: next(order)), \
                mock.patch("scrapers.amazon_us_proxies.wait_for_gap") as gap, \
                mock.patch("curl_cffi.requests.Session.get", return_value=page), \
                mock.patch("curl_cffi.requests.Session.post", return_value=zip_ok) as post:
            first = AmazonHTTP.fetch(URL, state)
            s0 = state["amazon_http_session"]
            second = AmazonHTTP.fetch(URL, state)
            s1 = state["amazon_http_session"]
            third = AmazonHTTP.fetch(URL, state)
        self.assertTrue(first.success and second.success and third.success)
        self.assertEqual(first.price, 19.95)
        self.assertIsNot(s0, s1)
        self.assertIs(state["amazon_http_session"], s0)  # back on proxy 0: its own cookies again
        self.assertEqual(s0.proxies["https"], URLS[0])
        self.assertEqual(s1.proxies["https"], URLS[1])
        self.assertEqual(post.call_count, 2)  # ZIP once per proxy, not once per page
        gap.assert_not_called()  # the shared gap already held this proxy back
        self.assertIn(1, state[_PARKED_SESSIONS_KEY])

    def test_close_releases_every_parked_session(self):
        state = {}
        AmazonHTTP._use_proxy(state, self._assignment(0))
        AmazonHTTP._use_proxy(state, self._assignment(1))
        sessions = [state["amazon_http_session"], state[_PARKED_SESSIONS_KEY][0]["amazon_http_session"]]
        with mock.patch("curl_cffi.requests.Session.close") as close:
            close_amazon_us_session(state)
        self.assertEqual(close.call_count, len(sessions))
        self.assertNotIn(_PARKED_SESSIONS_KEY, state)

    def test_no_free_proxy_uses_the_lane_proxy_and_its_gap(self):
        page = mock.MagicMock(status_code=200, text=PAGE, url=URL)
        state = {}
        self.addCleanup(close_amazon_us_session, state)
        with mock.patch("scrapers.amazon_us_proxies.reserve_ready_proxy", return_value=None), \
                mock.patch("scrapers.amazon_us_proxies.acquire_proxy", return_value=self._assignment(2)), \
                mock.patch("scrapers.amazon_us_proxies.wait_for_gap") as gap, \
                mock.patch("curl_cffi.requests.Session.get", return_value=page), \
                mock.patch("curl_cffi.requests.Session.post", side_effect=RuntimeError("no network")):
            self.assertTrue(AmazonHTTP.fetch(URL, state).success)
        gap.assert_called_once()
