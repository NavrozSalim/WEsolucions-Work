"""Reverb price/stock pacing: 60 updates, then a pause, next 60 from the third minute."""
from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase

from store_adapters import reverb_pacer
from store_adapters.reverb_adapter import ReverbAdapter, ReverbAPIError


def _rule(state, now):
    return reverb_pacer.decide(state, now, batch=60, gap=60, period=120)


class DecideTests(SimpleTestCase):
    def test_sixty_go_then_the_next_waits_until_the_third_minute(self):
        state = None
        for i in range(60):
            wait, state = _rule(state, 1000 + i * 0.5)
            self.assertEqual(wait, 0, i)
        wait, state = _rule(state, 1030)
        # Batch began at 1000: next one no sooner than 1120 (start of minute 3).
        self.assertAlmostEqual(wait, 90)
        wait, state = _rule(state, 1120)
        self.assertEqual(wait, 0)
        self.assertEqual(state["count"], 1)

    def test_slow_batch_still_gets_a_full_minute_of_rest(self):
        state = None
        for i in range(60):
            wait, state = _rule(state, 1000 + i * 1.7)  # last update at 1100.3
        wait, _ = _rule(state, 1101)
        self.assertAlmostEqual(wait, 1100.3 + 60 - 1101)

    def test_part_batch_keeps_counting_while_busy(self):
        state = None
        for i in range(30):
            _, state = _rule(state, 1000 + i)
        wait, state = _rule(state, 1050)
        self.assertEqual(wait, 0)
        self.assertEqual(state["count"], 31)
        self.assertEqual(state["start"], 1000)

    def test_part_batch_ends_after_a_rest(self):
        state = None
        for i in range(30):
            _, state = _rule(state, 1000 + i)
        wait, state = _rule(state, 1200)
        self.assertEqual(wait, 0)
        self.assertEqual(state, {"start": 1200, "count": 1, "last": 1200})

    def test_blocked_state_waits_exactly_that_long(self):
        state = reverb_pacer.blocked_state(5000, 45, batch=60, gap=60, period=120)
        wait, _ = _rule(state, 5000)
        self.assertAlmostEqual(wait, 45)
        wait, _ = _rule(state, 5045)
        self.assertEqual(wait, 0)

    def test_account_key_hides_token_and_is_shared_per_token(self):
        key = reverb_pacer.account_key("token-one", "store-1")
        self.assertNotIn("token-one", key)
        self.assertEqual(key, reverb_pacer.account_key("token-one", "store-2"))
        self.assertNotEqual(key, reverb_pacer.account_key("other-token", "store-1"))
        self.assertIn("store-9", reverb_pacer.account_key("", "store-9"))


class _FakeClock:
    def __init__(self, start=10_000.0):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, sec):
        self.now += sec


def _local_env(**extra):
    env = {"REDIS_URL": "", "REVERB_PUSH_PACE": "1"}
    env.update(extra)
    return patch.dict(os.environ, env)


def _adapter(token="tok-a", store_id="store-a"):
    store = MagicMock()
    store.id = store_id
    store.api_token = token
    return ReverbAdapter(store)


class PacedAdapterTests(SimpleTestCase):
    def setUp(self):
        reverb_pacer.reset_local_state()
        self.clock = _FakeClock()
        clock_patch = patch.object(reverb_pacer, "_clock", self.clock)
        clock_patch.start()
        self.addCleanup(clock_patch.stop)
        self.addCleanup(reverb_pacer.reset_local_state)

    def _push(self, adapter, n, sent_at):
        def fake_request(method, path, json=None, **kw):
            sent_at.append(self.clock.now)
            self.clock.now += 0.3  # Reverb answer time
            return {}

        with patch.object(adapter, "_request", side_effect=fake_request), \
                patch.object(adapter, "_push_stopped", return_value=False):
            for i in range(n):
                adapter._paced_update(f"/api/listings/{i}", {"inventory": 1}, sleep=self.clock.sleep)

    def test_130_updates_go_60_then_pause_then_60_from_minute_three(self):
        sent_at = []
        with _local_env():
            self._push(_adapter(), 130, sent_at)
        t0 = sent_at[0]
        first = [t - t0 for t in sent_at[:60]]
        self.assertLess(max(first), 60)
        self.assertGreaterEqual(sent_at[60] - t0, 120)
        self.assertGreaterEqual(sent_at[60] - sent_at[59], 60)
        self.assertLess(sent_at[119] - sent_at[60], 60)
        self.assertGreaterEqual(sent_at[120] - sent_at[60], 120)
        for i in range(1, 130):
            if i % 60:
                self.assertLess(sent_at[i] - sent_at[i - 1], 1, i)

    def test_two_stores_on_one_reverb_account_share_the_batch(self):
        sent_at = []
        with _local_env():
            self._push(_adapter(store_id="s1"), 40, sent_at)
            self._push(_adapter(store_id="s2"), 21, sent_at)
        self.assertGreaterEqual(sent_at[60] - sent_at[0], 120)

    def test_pacing_off(self):
        sent_at = []
        with _local_env(REVERB_PUSH_PACE="0"):
            self._push(_adapter(), 130, sent_at)
        self.assertLess(sent_at[-1] - sent_at[0], 60)

    def test_429_pauses_then_retries_same_update(self):
        adapter = _adapter()
        calls = []

        def fake_request(method, path, json=None, **kw):
            calls.append(self.clock.now)
            if len(calls) == 1:
                raise ReverbAPIError("Reverb API PUT: 429", status_code=429, retry_after=30)
            return {}

        with _local_env(), patch.object(adapter, "_request", side_effect=fake_request), \
                patch.object(adapter, "_push_stopped", return_value=False):
            adapter._paced_update("/api/listings/123", {"inventory": 2}, sleep=self.clock.sleep)
        self.assertEqual(len(calls), 2)
        self.assertGreaterEqual(calls[1] - calls[0], 30)

    def test_429_gives_up_after_three_retries(self):
        adapter = _adapter()
        err = ReverbAPIError("Reverb API PUT: 429", status_code=429)
        with _local_env(), patch.object(adapter, "_request", side_effect=err) as req, \
                patch.object(adapter, "_push_stopped", return_value=False):
            with self.assertRaises(ReverbAPIError):
                adapter._paced_update("/api/listings/1", {"inventory": 0}, sleep=self.clock.sleep)
        self.assertEqual(req.call_count, 4)

    def test_other_errors_are_not_retried(self):
        adapter = _adapter()
        err = ReverbAPIError("Reverb API PUT: 422", status_code=422)
        with _local_env(), patch.object(adapter, "_request", side_effect=err) as req:
            with self.assertRaises(ReverbAPIError):
                adapter._paced_update("/api/listings/1", {"inventory": 0}, sleep=self.clock.sleep)
        self.assertEqual(req.call_count, 1)

    def test_stop_while_waiting_ends_the_update_without_sending(self):
        adapter = _adapter()
        with _local_env(), patch.object(adapter, "_request", return_value={}) as req, \
                patch.object(adapter, "_push_stopped", return_value=False):
            for i in range(60):
                adapter._paced_update(f"/api/listings/{i}", {"inventory": 1}, sleep=self.clock.sleep)
        self.assertEqual(req.call_count, 60)
        with _local_env(), patch.object(adapter, "_request", return_value={}) as req, \
                patch.object(adapter, "_push_stopped", return_value=True):
            with self.assertRaisesMessage(ReverbAPIError, "stopped"):
                adapter._paced_update("/api/listings/x", {"inventory": 1}, sleep=self.clock.sleep)
        req.assert_not_called()


class ReverbManagedPushTests(TestCase):
    def setUp(self):
        from marketplace.models import Marketplace
        from stores.models import Store

        User = get_user_model()
        self.user = User.objects.create_user(username="rv", email="rv@example.com", password="pw")
        reverb, _ = Marketplace.objects.get_or_create(code="reverb", defaults={"name": "Reverb"})
        self.store = Store.objects.create(
            user=self.user, name="Reverb Store", region="USA",
            api_token="tok", marketplace=reverb, management_mode="full_store",
        )

    def _listings(self, n):
        from listings.models import ListingStatus, StoreListing

        for i in range(n):
            StoreListing.objects.create(
                user=self.user,
                store=self.store,
                sku=f"RV-{i}",
                external_product_key=str(900000 + i),
                external_variant_key=f"RV-{i}",
                title=f"Item {i}",
                status=ListingStatus.UPLOADED_PRODUCTION,
            )

    @patch("listings.tasks.push_store_inventory.apply_async")
    def test_push_over_one_batch_runs_in_background(self, mock_apply):
        from listings import listing_service

        self._listings(61)
        mock_apply.return_value = MagicMock(id="rv-job")
        with _local_env():
            result = listing_service.push_inventory(self.user, self.store, allow_async=True)
        self.assertTrue(result["async"])
        self.assertEqual(result["queued"], 61)
        self.assertIn("Reverb", result["message"])
        self.assertEqual(mock_apply.call_args.kwargs.get("queue"), "ingest")

    @patch("listings.tasks.push_store_inventory.apply_async")
    @patch("store_adapters.reverb_adapter.ReverbAdapter.update_product", return_value=True)
    def test_small_push_stays_in_the_request(self, mock_update, mock_apply):
        from listings import listing_service

        self._listings(3)
        with _local_env():
            result = listing_service.push_inventory(self.user, self.store, allow_async=True)
        mock_apply.assert_not_called()
        self.assertFalse(result.get("async"))
        self.assertEqual(mock_update.call_count, 3)
