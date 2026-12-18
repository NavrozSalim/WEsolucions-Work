"""Amazon US scored proxy pool: scoring, growing cooldowns, and the unchanged public calls."""
import random
import time
from unittest import mock

from django.test import SimpleTestCase

from scrapers import amazon_us_proxies
from scrapers.amazon_us_pool import ScoredProxyPool
from scrapers.costco_au_proxies import CostcoAuProxyPool

URLS = [f"http://user{i}:secret{i}@10.0.0.{i}:8000" for i in range(1, 6)]


def pool(n=5, **kw):
    return ScoredProxyPool(URLS[:n], **kw)


class ScoringTests(SimpleTestCase):
    def test_untried_proxy_starts_at_two_thirds(self):
        self.assertAlmostEqual(pool()._score(0), 2 / 3)

    def test_success_raises_and_blocks_lower_the_score(self):
        p = pool()
        a = p.acquire()
        for _ in range(5):
            p.mark_success(a)
        self.assertGreater(p._score(a.index), 0.85)
        p.mark_blocked(a, 1)
        self.assertLess(p._score(a.index), 0.85)

    def test_good_proxies_get_most_new_picks(self):
        p = pool(2)
        good, bad = p.acquire(), None
        for _ in range(20):
            p._record(good.index, True)
        other = 1 - good.index
        for _ in range(20):
            p._record(other, False)
        random.seed(3)
        picks = [p._next_free_index(time.monotonic()) for _ in range(300)]
        self.assertGreater(picks.count(good.index), 250)
        self.assertGreater(picks.count(other), 0)  # a poor proxy is still tried now and then

    def test_cooling_and_excluded_proxies_are_not_picked(self):
        p = pool(3)
        now = time.monotonic()
        p._cooldown_until[0] = now + 100
        for _ in range(50):
            self.assertEqual(p._next_free_index(now, exclude=1), 2)

    def test_all_cooling_falls_back_to_the_soonest(self):
        p = pool(3)
        now = time.monotonic()
        p._cooldown_until.update({0: now + 300, 1: now + 100, 2: now + 200})
        self.assertEqual(p._next_free_index(now), 1)
        self.assertIsNone(p._next_free_index(now, allow_cooling=False))


class CooldownTests(SimpleTestCase):
    def _cooldown(self, p, a):
        return p._cooldown_until[a.index] - time.monotonic()

    def test_repeat_blocks_double_the_cooldown_and_success_resets_it(self):
        p = pool(1)
        a = p.acquire()
        seen = []
        for _ in range(3):
            p.mark_blocked(a, 300)
            seen.append(round(self._cooldown(p, a)))
            p._cooldown_until[a.index] = 0  # the cooldown ended
        self.assertEqual(seen, [300, 600, 1200])
        p.mark_success(a)
        p.mark_blocked(a, 300)
        self.assertEqual(round(self._cooldown(p, a)), 300)

    def test_retries_during_a_cooldown_do_not_add_strikes_or_extend_it(self):
        p = pool(1)
        a = p.acquire()
        p.mark_blocked(a, 300)
        first = p._cooldown_until[a.index]
        for _ in range(5):
            p.mark_blocked(a, 300)
        self.assertEqual(p._cooldown_until[a.index], first)
        self.assertEqual(p._strikes[a.index], 1)

    @mock.patch.dict("os.environ", {"AMAZON_US_PROXY_MAX_COOLDOWN_SEC": "900"})
    def test_cooldown_is_capped(self):
        p = pool(1)
        a = p.acquire()
        for _ in range(6):
            p.mark_blocked(a, 300)
            p._cooldown_until[a.index] = 0
        p.mark_blocked(a, 300)
        self.assertLessEqual(round(self._cooldown(p, a)), 900)


class PublicApiTests(SimpleTestCase):
    def test_same_calls_as_the_shared_pool(self):
        self.assertTrue(issubclass(ScoredProxyPool, CostcoAuProxyPool))
        p = pool(2, min_gap_sec=0)
        a = p.acquire()
        self.assertEqual(p.acquire().index, a.index)           # still sticky per thread
        self.assertNotEqual(p.acquire(force_rotate=True).index, a.index)
        p.wait_for_gap(a)
        self.assertEqual(p.size, 2)

    def test_forced_rotation_never_picks_the_proxy_it_leaves(self):
        p = pool(3)
        for _ in range(200):
            a = p.acquire()
            self.assertNotEqual(p.acquire(force_rotate=True).index, a.index)

    def test_stats_and_logs_hide_credentials(self):
        p = pool(2)
        a = p.acquire()
        with self.assertLogs("scrapers.amazon_us.pool", level="WARNING") as cm:
            p.mark_blocked(a, 300)
        text = repr(p.stats()) + "\n".join(cm.output)
        self.assertNotIn("secret", text)
        self.assertNotIn("user1", text)
        self.assertIn("10.0.0.", text)

    @mock.patch.dict("os.environ", {"AMAZON_US_PROXY_URLS": ",".join(URLS[:3])}, clear=False)
    def test_amazon_us_uses_the_scored_pool(self):
        amazon_us_proxies.reset_pool_for_tests()
        self.addCleanup(amazon_us_proxies.reset_pool_for_tests)
        with mock.patch.dict("os.environ", {"AMAZON_US_DISABLE_PROXIES": ""}):
            self.assertIsInstance(amazon_us_proxies.get_pool(), ScoredProxyPool)
            a = amazon_us_proxies.acquire_proxy()
            amazon_us_proxies.mark_blocked(a)
            self.assertEqual(amazon_us_proxies.get_pool().stats()[a.index]["strikes"], 1)
