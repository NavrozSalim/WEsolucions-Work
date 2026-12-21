"""Tests for scrape-failure handling (zero stock + marketplace push)."""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

from django.test import SimpleTestCase

from catalog.scrape_failure import (
    FALLBACK_LISTING_PRICE,
    apply_no_vendor_price_fallback,
    fail_product_mapping,
)


class FailProductMappingTests(SimpleTestCase):
    def test_sets_zero_stock_and_marks_failed(self):
        pm = MagicMock()
        pm.failed_sync_count = 0
        pm.store_id = 'store-1'
        store = MagicMock()
        store.connection_status = 'connected'

        with patch('catalog.scrape_failure._push_zero_stock_for_failed') as mock_push:
            fail_product_mapping(pm, 'scrape_failed', 'timeout', store=store)

        self.assertEqual(pm.store_stock, 0)
        self.assertEqual(pm.failed_sync_count, 1)
        self.assertEqual(pm.sync_status, 'failed')
        self.assertIn('scrape_failed', pm.scrape_error)
        pm.save.assert_called_once()
        mock_push.assert_called_once_with(pm, store)

    def test_needs_attention_after_three_failures(self):
        pm = MagicMock()
        pm.failed_sync_count = 2
        store = MagicMock()
        store.connection_status = 'disconnected'

        with patch('catalog.scrape_failure._push_zero_stock_for_failed'):
            fail_product_mapping(pm, 'blocked', store=store)

        self.assertEqual(pm.sync_status, 'needs_attention')

    def test_push_zero_uses_marketplace_push(self):
        pm = MagicMock()
        pm.store_price = Decimal('12.50')
        store = MagicMock()
        store.connection_status = 'connected'

        with (
            patch('catalog.marketplace_push.push_product_mapping_to_marketplace', return_value=(True, None)) as mock_push,
            patch(
                'sync.tasks._build_store_vendor_pricing_inventory_caches',
                return_value=({}, None, {}, None),
            ),
            patch('catalog.marketplace_catalog.store_is_sears', return_value=False),
        ):
            from catalog.scrape_failure import _push_zero_stock_for_failed

            _push_zero_stock_for_failed(pm, store)

        mock_push.assert_called_once()
        self.assertEqual(mock_push.call_args[0][0], pm)
        self.assertEqual(mock_push.call_args[0][1], store)

    def test_push_zero_defers_sears_to_bulk(self):
        pm = MagicMock()
        pm.store_price = Decimal('12.50')
        store = MagicMock()
        store.connection_status = 'connected'

        with (
            patch('catalog.marketplace_push.push_product_mapping_to_marketplace') as mock_push,
            patch('catalog.marketplace_catalog.store_is_sears', return_value=True),
        ):
            from catalog.scrape_failure import _push_zero_stock_for_failed

            _push_zero_stock_for_failed(pm, store)

        mock_push.assert_not_called()


class ApplyNoVendorPriceFallbackTests(SimpleTestCase):
    def test_sets_fallback_price_and_zero_stock(self):
        pm = MagicMock()
        pm.failed_sync_count = 0
        store = MagicMock()
        store.connection_status = 'connected'

        with patch('catalog.scrape_failure._push_fallback_listing') as mock_push:
            apply_no_vendor_price_fallback(pm, 'no_price', 'missing', store=store)

        self.assertEqual(pm.store_price, FALLBACK_LISTING_PRICE)
        self.assertEqual(pm.store_stock, 0)
        self.assertEqual(pm.sync_status, 'failed')
        self.assertEqual(pm.failed_sync_count, 1)
        self.assertIn('no_price', pm.scrape_error)
        self.assertIn('489.99', pm.scrape_error)
        pm.save.assert_called_once()
        mock_push.assert_called_once_with(pm, store, None, None)

    def test_fallback_listing_defers_sears_to_bulk(self):
        pm = MagicMock()
        store = MagicMock()
        store.connection_status = 'connected'

        with (
            patch('catalog.marketplace_push.push_product_mapping_to_marketplace') as mock_push,
            patch('catalog.marketplace_push.apply_post_scrape_marketplace_push') as mock_post,
            patch('catalog.marketplace_catalog.store_is_sears', return_value=True),
        ):
            from catalog.scrape_failure import _push_fallback_listing

            _push_fallback_listing(pm, store)

        mock_push.assert_not_called()
        mock_post.assert_not_called()


class TurnedOffStoreTests(SimpleTestCase):
    """A failed scrape on a turned-off store changes the row here and sends nothing to the marketplace."""

    def _store(self):
        store = MagicMock()
        store.connection_status = 'connected'
        store.is_active = False
        return store

    def test_failed_scrape_saves_zero_locally_but_sends_nothing(self):
        pm = MagicMock()
        pm.failed_sync_count = 0
        pm.store_price = Decimal('12.50')
        with patch('catalog.marketplace_push.push_product_mapping_to_marketplace') as mock_push:
            fail_product_mapping(pm, 'blocked', 'browser_blocked', store=self._store())
        self.assertEqual(pm.store_stock, 0)
        self.assertEqual(pm.sync_status, 'failed')
        mock_push.assert_not_called()

    def test_no_price_fallback_saves_locally_but_sends_nothing(self):
        pm = MagicMock()
        pm.failed_sync_count = 0
        with patch('catalog.marketplace_push.push_product_mapping_to_marketplace') as mock_push:
            apply_no_vendor_price_fallback(pm, 'no_price', 'unknown_error', store=self._store())
        self.assertEqual(pm.store_price, FALLBACK_LISTING_PRICE)
        self.assertEqual(pm.store_stock, 0)
        mock_push.assert_not_called()

    def test_turned_on_store_still_sends_zero(self):
        pm = MagicMock()
        pm.store_price = Decimal('12.50')
        store = self._store()
        store.is_active = True
        with (
            patch('catalog.marketplace_push.push_product_mapping_to_marketplace', return_value=(True, None)) as mock_push,
            patch('sync.tasks._build_store_vendor_pricing_inventory_caches', return_value=({}, None, {}, None)),
            patch('catalog.marketplace_catalog.store_is_sears', return_value=False),
            patch('catalog.scrape_failure._push_held_for_auto_scrape', return_value=False),
        ):
            from catalog.scrape_failure import _push_zero_stock_for_failed

            _push_zero_stock_for_failed(pm, store)
        mock_push.assert_called_once()
