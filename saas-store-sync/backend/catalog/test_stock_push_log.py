"""Stock push history: pushes that take a listing to 0 or back are saved with the reason."""
from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone

from catalog import stock_push_log
from catalog.marketplace_push import mark_mapping_pushed, push_product_mapping_to_marketplace
from catalog.models import ProductMapping, StockPushLog, TemporaryOfsSku
from catalog.stock_push_log import record_stock_push
from catalog.temporary_ofs import invalidate_ofs_keys
from listings.models import StoreListing
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from vendor.models import Vendor, VendorPrice

User = get_user_model()


@override_settings(ENCRYPTION_KEY=Fernet.generate_key().decode())
class StockPushLogTests(TestCase):
    def setUp(self):
        invalidate_ofs_keys()
        self.mp, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.vendor = Vendor.objects.get(code='amazonau')
        self.user = User.objects.create_user(username='spl', email='spl@example.com', password='pass12345')
        self.store = Store.objects.create(
            user=self.user, name='MMS test', region='AU', api_token='tok', marketplace=self.mp,
        )
        self.product = Product.objects.create(owner=self.user, vendor=self.vendor, vendor_sku='V-1')
        self.pm = ProductMapping.objects.create(
            store=self.store,
            product=self.product,
            marketplace_child_sku='MMS-1',
            marketplace_id='111',
            store_price=Decimal('25.00'),
            store_stock=5,
            sync_status='scraped',
            is_active=True,
        )

    def _logs(self):
        return list(StockPushLog.objects.filter(store=self.store).order_by('created_at'))

    def test_only_changes_to_and_from_zero_are_saved(self):
        record_stock_push(self.pm, 5, source='scheduled_update')  # first push, in stock
        self.assertEqual(self._logs(), [])
        self.pm.refresh_from_db()
        self.assertEqual(self.pm.last_pushed_stock, 5)

        self.pm.store_stock = 0
        self.pm.save()
        record_stock_push(self.pm, 0, source='scheduled_update')
        record_stock_push(self.pm, 0, source='scheduled_update')  # still 0: no new row
        record_stock_push(self.pm, 3, source='scheduled_update')
        record_stock_push(self.pm, 4, source='scheduled_update')  # 3 -> 4: no row

        logs = self._logs()
        self.assertEqual([(l.previous_stock, l.stock) for l in logs], [(5, 0), (0, 3)])
        self.assertEqual(logs[0].source, 'scheduled_update')
        self.assertEqual(logs[0].sku, 'MMS-1')
        self.assertEqual(logs[0].reason, 'Vendor out of stock')
        self.assertEqual(logs[1].reason, 'Back in stock')
        self.pm.refresh_from_db()
        self.assertEqual(self.pm.last_pushed_stock, 4)

    def test_reason_scrape_failed(self):
        self.pm.sync_status = 'failed'
        self.pm.scrape_error = 'amazon_captcha: blocked'
        record_stock_push(self.pm, 0, source='scrape_failed')
        self.assertEqual(self._logs()[0].reason, 'Scrape failed: amazon_captcha: blocked')

    def test_reason_stock_rule_when_vendor_has_stock(self):
        VendorPrice.objects.create(product=self.product, price=Decimal('10'), stock=1)
        record_stock_push(self.pm, 0, source='scheduled_update')
        self.assertEqual(self._logs()[0].reason, 'Stock rule turned vendor stock 1 into 0')

    def test_reason_temporary_ofs(self):
        TemporaryOfsSku.objects.create(store=self.store, sku_key='mms-1', sku='MMS-1')
        invalidate_ofs_keys()
        record_stock_push(self.pm, 0, source='temporary_ofs')
        self.assertEqual(self._logs()[0].reason, 'Temporary OFS list')

    def test_failed_zero_push_is_saved_and_state_kept(self):
        self.pm.last_pushed_stock = 5
        self.pm.save()
        record_stock_push(self.pm, 0, source='push_listings', ok=False, error='HTTP 500')
        log = self._logs()[0]
        self.assertFalse(log.ok)
        self.assertEqual(log.error, 'HTTP 500')
        self.pm.refresh_from_db()
        self.assertEqual(self.pm.last_pushed_stock, 5)

    def test_marketplace_push_records_source(self):
        self.pm.store_stock = 0
        self.pm.save()
        adapter = MagicMock()
        with patch('store_adapters.get_adapter', return_value=adapter), \
                patch('sync.tasks._resolve_listing_id_for_pm', return_value='111'):
            ok, _err = push_product_mapping_to_marketplace(self.pm, self.store, source='push_listings')
        self.assertTrue(ok)
        adapter.update_product.assert_called_once()
        log = self._logs()[0]
        self.assertEqual((log.stock, log.source, log.ok), (0, 'push_listings', True))
        # Marking it pushed afterwards does not add a second row.
        mark_mapping_pushed(self.pm, source='push_listings')
        self.assertEqual(len(self._logs()), 1)

    def test_marketplace_push_failure_records_failed_row(self):
        self.pm.store_stock = 0
        self.pm.save()
        adapter = MagicMock()
        adapter.update_product.side_effect = RuntimeError('refused')
        with patch('store_adapters.get_adapter', return_value=adapter), \
                patch('sync.tasks._resolve_listing_id_for_pm', return_value='111'):
            ok, _err = push_product_mapping_to_marketplace(self.pm, self.store, source='scrape_failed')
        self.assertFalse(ok)
        log = self._logs()[0]
        self.assertEqual((log.ok, log.error, log.source), (False, 'refused', 'scrape_failed'))

    def test_managed_store_listing(self):
        listing = StoreListing.objects.create(
            user=self.user, store=self.store, external_product_key='999',
            external_variant_key='MMS-L1', sku='MMS-L1', inventory=0,
            inventory_sync_status='failed', last_scrape_error='ebay_blocked',
        )
        record_stock_push(listing, 0, source='manual_push', price=Decimal('9.99'))
        log = self._logs()[0]
        self.assertEqual(log.store_listing_id, listing.id)
        self.assertIsNone(log.product_mapping_id)
        self.assertEqual(log.sku, 'MMS-L1')
        self.assertEqual(log.reason, 'Scrape failed: ebay_blocked')
        listing.refresh_from_db()
        self.assertEqual(listing.last_pushed_stock, 0)

    def test_old_rows_are_pruned(self):
        old = StockPushLog.objects.create(store=self.store, sku='OLD', stock=0, source='push')
        StockPushLog.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=40))
        stock_push_log._last_prune = 0.0
        record_stock_push(self.pm, 0, source='scheduled_update')
        self.assertFalse(StockPushLog.objects.filter(pk=old.pk).exists())

    def test_recording_never_breaks_a_push(self):
        with patch('catalog.models.StockPushLog.objects.create', side_effect=RuntimeError('db down')):
            record_stock_push(self.pm, 0, source='scheduled_update')  # no exception
