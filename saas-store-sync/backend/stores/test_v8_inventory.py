"""V8 vendor: the store's V8 file sets stock and AU Price by Vendor ID."""
import io
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase, override_settings
from openpyxl import Workbook
from rest_framework.test import APIClient

from catalog.celery_scrape_state import set_celery_scrape_state
from catalog.models import ProductMapping, StoreCatalogCeleryScrapeState
from catalog.tasks import _process_store_wide_scrape_mappings
from listings import listing_service
from listings import scrape_progress as scrape_prog
from listings.models import InventorySyncStatus, ListingStatus, StoreListing
from listings.template_routing import validate_source_vendor_for_store
from marketplace.models import Marketplace
from products.models import Product
from scrapers.v8_ingest import V8FileError, build_v8_stock_map_from_rows, load_v8_stock_map
from stores.models import (
    Store,
    StoreInventoryRangeMultiplier,
    StorePriceRange,
    StorePriceRangeMargin,
    StoreVendorInventorySettings,
    StoreVendorPriceSettings,
)
from stores.v8 import get_v8_inventory_settings, load_store_v8_stock_map
from vendor.models import Vendor

User = get_user_model()

HEADER = ['SKU', 'Inventory', 'In-transit inventory', 'AU Price']


def _xlsx(rows, header=HEADER) -> bytes:
    price_at = next(
        (
            i for i, cell in enumerate(header)
            if str(cell).strip().lower().replace(' ', '') == 'auprice'
        ),
        None,
    )
    wb = Workbook()
    ws = wb.active
    ws.append(header)
    for row in rows:
        padded = list(row)
        if price_at is not None and len(padded) <= price_at:
            padded.extend([''] * (price_at - len(padded)))
            padded.append(10)
        ws.append(padded)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _upload(data: bytes, name='Product data.xlsx'):
    return SimpleUploadedFile(
        name, data,
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


class V8FileRulesTests(SimpleTestCase):
    def test_reads_sku_inventory_and_au_price(self):
        stock = build_v8_stock_map_from_rows([
            HEADER,
            ['C002-box', 52, 0, 41.39],
            ['C005-200*80X4', 0, 20, 48.59],
        ])
        self.assertEqual(stock['c002-box']['inventory'], 52)
        self.assertEqual(stock['c002-box']['price'], Decimal('41.39'))
        self.assertEqual(stock['c005-200*80x4']['inventory'], 0)
        self.assertEqual(stock['c005-200*80x4']['price'], Decimal('48.59'))

    def test_au_price_is_column_h_not_nz_price(self):
        header = ['SKU', 'Inventory', 'C', 'D', 'E', 'F', 'G', 'AU Price', 'NZ Price']
        stock = build_v8_stock_map_from_rows([
            header,
            ['A1', 5, '', '', '', '', '', '$41', '$54'],
        ])
        self.assertEqual(stock['a1']['inventory'], 5)
        self.assertEqual(stock['a1']['price'], Decimal('41.00'))

    def test_au_price_header_ignores_case_and_spaces(self):
        stock = build_v8_stock_map_from_rows([
            ['SKU', 'Inventory', ' au  price '],
            ['A1', 3, '$1,234.50'],
        ])
        self.assertEqual(stock['a1']['price'], Decimal('1234.50'))

    def test_missing_au_price_column_is_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'AU Price'):
            build_v8_stock_map_from_rows([['SKU', 'Inventory'], ['A1', 3]])

    def test_blank_au_price_is_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'Row 2: AU Price is empty'):
            build_v8_stock_map_from_rows([HEADER, ['A1', 3, 0, None]])

    def test_text_au_price_is_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'Row 2: AU Price "n/a" is not a number'):
            build_v8_stock_map_from_rows([HEADER, ['A1', 3, 0, 'n/a']])

    def test_column_b_must_be_inventory(self):
        with self.assertRaisesRegex(V8FileError, 'Column B must be headed "Inventory" \\(it is "Stock"\\)'):
            build_v8_stock_map_from_rows([['SKU', 'Stock', 'AU Price'], ['A1', 3, 10]])

    def test_column_b_heading_ignores_case_and_spaces(self):
        stock = build_v8_stock_map_from_rows([['SKU', ' INVENTORY ', 'AU Price'], ['A1', 3, 10]])
        self.assertEqual(stock['a1']['inventory'], 3)
        self.assertEqual(stock['a1']['price'], Decimal('10.00'))

    def test_empty_column_b_heading_is_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'it is empty'):
            build_v8_stock_map_from_rows([['SKU'], ['A1']])

    def test_duplicate_sku_is_rejected_with_rows(self):
        with self.assertRaises(V8FileError) as ctx:
            build_v8_stock_map_from_rows([
                HEADER,
                ['A1', 1, 0, 10],
                ['F200-Silver-2pcs', 21, 0, 10],
                ['F200-Silver-2pcs', 21, 0, 10],
            ])
        self.assertIn('1 SKU appears more than once: F200-Silver-2pcs (rows 3, 4)', str(ctx.exception))

    def test_duplicate_ignores_case_and_spaces(self):
        with self.assertRaisesRegex(V8FileError, 'more than once'):
            build_v8_stock_map_from_rows([HEADER, ['Ab-1', 1, 0, 4], [' ab-1 ', 2, 0, 4]])

    def test_blank_inventory_is_zero_and_empty_rows_are_skipped(self):
        stock = build_v8_stock_map_from_rows([HEADER, ['A1', None, None, 12], [None, None], ['', 5, 0, 1]])
        self.assertEqual(
            stock,
            {'a1': {'sku': 'A1', 'inventory': 0, 'price': Decimal('12.00'), 'row': 2}},
        )

    def test_text_inventory_is_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'Row 2: Inventory "lots" is not a number'):
            build_v8_stock_map_from_rows([HEADER, ['A1', 'lots', 0, 10]])

    def test_negative_inventory_is_zero(self):
        stock = build_v8_stock_map_from_rows([HEADER, ['A1', -4, 0, 8]])
        self.assertEqual(stock['a1']['inventory'], 0)

    def test_number_sku_matches_as_text(self):
        stock = build_v8_stock_map_from_rows([HEADER, [12345.0, 7, 0, 4]])
        self.assertEqual(stock['12345']['inventory'], 7)
        self.assertEqual(stock['12345']['price'], Decimal('4.00'))

    def test_reads_xlsx_and_csv(self):
        self.assertEqual(load_v8_stock_map(_xlsx([['A1', 4, 0, 9]]), 'v8.xlsx')['a1']['price'], Decimal('9.00'))
        csv_bytes = 'SKU,Inventory,AU Price\nB2,9,3.5\n'.encode()
        self.assertEqual(load_v8_stock_map(csv_bytes, 'v8.csv')['b2']['inventory'], 9)
        self.assertEqual(load_v8_stock_map(csv_bytes, 'v8.csv')['b2']['price'], Decimal('3.50'))

    def test_other_file_types_are_rejected(self):
        with self.assertRaisesRegex(V8FileError, 'Excel \\(.xlsx\\) or CSV'):
            load_v8_stock_map(b'x', 'v8.pdf')


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class V8UploadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='v8_up', email='v8_up@example.com', password='pass12345')
        mp, _ = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})
        self.store = Store.objects.create(
            user=self.user, name='V8 Store', region='AU', api_token='tok', marketplace=mp,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _post(self, data, name='Product data.xlsx'):
        return self.client.post(
            f'/api/v1/stores/{self.store.id}/v8-inventory/', {'file': _upload(data, name)}, format='multipart',
        )

    def test_vendor_is_seeded(self):
        self.assertTrue(Vendor.objects.filter(code='v8', name='V8').exists())

    def test_upload_saves_file_and_creates_inventory_settings(self):
        res = self._post(_xlsx([['C002-box', 52], ['C005', 0]]))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(res.data['skus'], 2)
        inv = get_v8_inventory_settings(self.store)
        self.assertIsNotNone(inv)
        self.assertEqual(inv.nora_inventory_original_name, 'Product data.xlsx')
        self.assertEqual(inv.range_multipliers.count(), 1)
        stock = load_store_v8_stock_map(self.store)
        self.assertEqual(stock['c002-box']['inventory'], 52)

    def test_wrong_column_b_is_rejected_and_nothing_saved(self):
        res = self._post(_xlsx([['A1', 1]], header=['SKU', 'Qty']))
        self.assertEqual(res.status_code, 400)
        self.assertIn('Column B must be headed "Inventory"', res.data['detail'])
        self.assertIsNone(get_v8_inventory_settings(self.store))

    def test_duplicate_sku_is_rejected_and_old_file_kept(self):
        self.assertEqual(self._post(_xlsx([['A1', 5]])).status_code, 200)
        res = self._post(_xlsx([['A1', 1], ['A1', 2]]), name='bad.xlsx')
        self.assertEqual(res.status_code, 400)
        self.assertIn('A1 (rows 2, 3)', res.data['detail'])
        stock = load_store_v8_stock_map(self.store)
        self.assertEqual(stock['a1']['inventory'], 5)
        self.assertEqual(get_v8_inventory_settings(self.store).nora_inventory_original_name, 'Product data.xlsx')

    def test_new_upload_replaces_the_old_file(self):
        self._post(_xlsx([['A1', 5]]))
        self._post(_xlsx([['B2', 8]]), name='new.xlsx')
        stock = load_store_v8_stock_map(self.store)
        self.assertNotIn('a1', stock)
        self.assertEqual(stock['b2']['inventory'], 8)
        self.assertEqual(StoreVendorInventorySettings.objects.filter(store=self.store).count(), 1)

    def test_wizard_check_saves_nothing(self):
        ok = self.client.post(
            '/api/v1/stores/v8-inventory-check/', {'file': _upload(_xlsx([['A1', 1]]))}, format='multipart',
        )
        self.assertEqual(ok.status_code, 200, ok.data)
        self.assertEqual(ok.data['skus'], 1)
        bad = self.client.post(
            '/api/v1/stores/v8-inventory-check/',
            {'file': _upload(_xlsx([['A1', 1], ['a1', 2]]))},
            format='multipart',
        )
        self.assertEqual(bad.status_code, 400)
        self.assertIn('more than once', bad.data['detail'])
        self.assertIsNone(get_v8_inventory_settings(self.store))


def _v8_settings(store, data: bytes, multiplier='1'):
    vendor = Vendor.objects.get(code='v8')
    inv = StoreVendorInventorySettings.objects.create(
        store=store, vendor=vendor, rule_type='multiplier',
        nora_inventory_original_name='v8.xlsx', inventory_file_bytes=data,
    )
    StoreInventoryRangeMultiplier.objects.create(
        inventory_settings=inv, from_value=Decimal('0'), to_value=Decimal('999999999'),
        range_type='multiplier', multiplier=Decimal(multiplier),
    )
    return vendor


def _v8_margin(store, percent='20'):
    """Percentage margin on V8. Selling price = AU Price / (1 - percent/100), tax and fees 0."""
    vendor = Vendor.objects.get(code='v8')
    band = StorePriceRange.objects.create(from_value=Decimal('0'), to_value=None)
    settings_row = StoreVendorPriceSettings.objects.create(
        store=store,
        vendor=vendor,
        purchase_tax_percentage=Decimal('0'),
        marketplace_fees_percentage=Decimal('0'),
        rounding_option='none',
    )
    StorePriceRangeMargin.objects.create(
        price_settings=settings_row,
        price_range=band,
        margin_type='percentage',
        margin_percentage=Decimal(percent),
    )
    return settings_row


class V8ManagedListingTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='v8_mg', email='v8_mg@example.com', password='pw')
        lasoo, _ = Marketplace.objects.get_or_create(code='lasoo', defaults={'name': 'Lasoo'})
        self.store = Store.objects.create(
            user=self.user, name='Lasoo V8', region='AU', api_token='', marketplace=lasoo,
            management_mode='full_store', lasoo_environment='staging', lasoo_staging_auth_key='k',
        )

    def tearDown(self):
        scrape_prog.clear_scrape_progress(self.store.id)

    def _listing(self, sku, vendor_id, *, url=''):
        return StoreListing.objects.create(
            user=self.user, store=self.store, external_product_key=sku, external_variant_key=sku,
            sku=sku, title=sku, vendor_url=url, vendor_id=vendor_id, source_vendor_code='v8',
            status=ListingStatus.READY, inventory_sync_status=InventorySyncStatus.PENDING,
            vendor_price=Decimal('30.00'), sale_price=Decimal('49.95'), original_price=Decimal('49.95'),
            inventory=3,
        )

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_au_price_plus_store_margin(self, mock_price, _close):
        _v8_settings(self.store, _xlsx([['C002-box', 52, 0, 40], ['C005', 0, 0, 10]]))
        _v8_margin(self.store, '20')
        found = self._listing('MY-SKU-1', ' c002-BOX ', url='https://example.com/not-used')
        zero = self._listing('MY-SKU-2', 'C005')
        result = listing_service.scrape_listings(self.user, self.store)
        self.assertEqual((result['scraped'], result['failed']), (2, 0))
        mock_price.assert_not_called()
        found.refresh_from_db()
        self.assertEqual(found.inventory_sync_status, InventorySyncStatus.SCRAPED)
        self.assertEqual(found.inventory, 52)
        self.assertEqual(found.vendor_price, Decimal('40.00'))
        self.assertEqual(found.sale_price, Decimal('50.00'))
        self.assertEqual(found.original_price, Decimal('50.00'))
        zero.refresh_from_db()
        self.assertEqual(zero.inventory, 0)
        self.assertEqual(zero.vendor_price, Decimal('10.00'))
        self.assertEqual(zero.sale_price, Decimal('12.50'))

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_other_vendor_margin_does_not_change_v8_price(self, mock_price, _close):
        _v8_settings(self.store, _xlsx([['A1', 4, 0, 40]]))
        other = Vendor.objects.create(code='otherau', name='Other AU')
        band = StorePriceRange.objects.create(from_value=Decimal('0'), to_value=None)
        other_price = StoreVendorPriceSettings.objects.create(
            store=self.store, vendor=other, purchase_tax_percentage=Decimal('0'),
            marketplace_fees_percentage=Decimal('0'), rounding_option='none',
        )
        StorePriceRangeMargin.objects.create(
            price_settings=other_price, price_range=band, margin_type='percentage',
            margin_percentage=Decimal('50'),
        )
        listing = self._listing('S1', 'A1')
        listing_service.scrape_listings(self.user, self.store)
        listing.refresh_from_db()
        self.assertEqual(listing.vendor_price, Decimal('40.00'))
        self.assertEqual(listing.sale_price, Decimal('40.00'))

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_store_inventory_range_applies(self, mock_price, _close):
        _v8_settings(self.store, _xlsx([['A1', 10]]), multiplier='0.5')
        listing = self._listing('S1', 'A1')
        listing_service.scrape_listings(self.user, self.store)
        listing.refresh_from_db()
        self.assertEqual(listing.inventory, 5)

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_vendor_id_not_in_file_fails_with_stock_zero(self, mock_price, _close):
        _v8_settings(self.store, _xlsx([['A1', 10]]))
        listing = self._listing('S1', 'MISSING')
        result = listing_service.scrape_listings(self.user, self.store)
        self.assertEqual((result['scraped'], result['failed']), (0, 1))
        listing.refresh_from_db()
        self.assertEqual(listing.inventory_sync_status, InventorySyncStatus.FAILED)
        self.assertEqual(listing.inventory, 0)
        self.assertIn('Vendor ID "MISSING" not in V8 file', listing.last_scrape_error)
        self.assertEqual(listing.sale_price, Decimal('49.95'))

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_no_file_fails_and_keeps_stock(self, mock_price, _close):
        listing = self._listing('S1', 'A1')
        result = listing_service.scrape_listings(self.user, self.store)
        self.assertEqual(result['failed'], 1)
        listing.refresh_from_db()
        self.assertEqual(listing.inventory_sync_status, InventorySyncStatus.FAILED)
        self.assertIn('Upload the V8 file', listing.last_scrape_error)
        self.assertEqual(listing.inventory, 3)

    @patch('scrapers.close_amazon_session')
    @patch('scrapers.get_price_and_stock')
    def test_blank_vendor_id_fails_with_reason(self, mock_price, _close):
        _v8_settings(self.store, _xlsx([['A1', 10]]))
        listing = self._listing('S1', '')
        listing_service.scrape_listings(self.user, self.store)
        listing.refresh_from_db()
        self.assertEqual(listing.inventory_sync_status, InventorySyncStatus.FAILED)
        self.assertIn('Vendor ID is required for V8', listing.last_scrape_error)

    def test_listing_form_requires_vendor_id(self):
        vendor = Vendor.objects.get(code='v8')
        StoreVendorPriceSettings.objects.create(store=self.store, vendor=vendor)
        errors = validate_source_vendor_for_store(self.store, {'vendor_name': 'V8', 'vendor_id': ''})
        self.assertTrue(any('Vendor ID is required when Vendor is V8' in e for e in errors), errors)
        data = {'vendor_name': 'V8', 'vendor_id': 'A1'}
        self.assertEqual(validate_source_vendor_for_store(self.store, data), [])
        self.assertEqual(data['source_vendor_code'], 'v8')


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class V8InventoryOnlyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='v8_io', email='v8_io@example.com', password='pass12345')
        mp, _ = Marketplace.objects.get_or_create(code='kogan_v8', defaults={'name': 'Kogan V8'})
        self.store = Store.objects.create(
            user=self.user, name='Kogan V8', region='AU', api_token='tok', marketplace=mp,
        )
        self.vendor = Vendor.objects.get(code='v8')
        set_celery_scrape_state(self.store, task_id='root-v8', scope=StoreCatalogCeleryScrapeState.Scope.STORE)

    def _mapping(self, sku, vendor_id):
        product = Product.objects.create(
            vendor=self.vendor, vendor_sku=sku, owner=self.user, inventory_vendor_id=vendor_id,
        )
        return ProductMapping.objects.create(
            store=self.store, product=product, marketplace_id=sku, sync_status='pending', is_active=True,
            store_price=Decimal('25.00'), store_stock=4,
        )

    def _run(self):
        qs = ProductMapping.objects.filter(store=self.store).select_related('product', 'product__vendor')
        return _process_store_wide_scrape_mappings(
            qs.order_by('id'), store=self.store, store_id=str(self.store.id), session={},
            emit_stall_log=False,
        )

    @patch('scrapers.get_price_and_stock')
    def test_au_price_plus_store_margin(self, mock_price):
        _v8_settings(self.store, _xlsx([['C002-box', 52, 0, 40]]), multiplier='0.5')
        _v8_margin(self.store, '20')
        pm = self._mapping('MKT-1', 'C002-BOX')
        stats = self._run()
        mock_price.assert_not_called()
        pm.refresh_from_db()
        self.assertEqual(pm.sync_status, 'scraped')
        self.assertEqual(pm.store_stock, 26)
        self.assertEqual(pm.store_price, Decimal('50.00'))
        self.assertEqual(pm.product.vendor_prices.order_by('-scraped_at').first().price, Decimal('40.00'))
        self.assertIsNone(pm.scrape_error)
        self.assertEqual((stats['rows_succeeded'], stats['failed']), (1, 0))

    @patch('scrapers.get_price_and_stock')
    def test_vendor_id_not_in_file_fails_with_stock_zero(self, mock_price):
        _v8_settings(self.store, _xlsx([['A1', 9]]))
        pm = self._mapping('MKT-2', 'NOPE')
        stats = self._run()
        mock_price.assert_not_called()
        pm.refresh_from_db()
        self.assertEqual(pm.sync_status, 'failed')
        self.assertEqual(pm.store_stock, 0)
        self.assertIn('not in V8 file', pm.scrape_error)
        self.assertEqual(stats['failed'], 1)

    @patch('scrapers.get_price_and_stock')
    def test_vendor_sku_is_not_used_when_vendor_id_is_blank(self, mock_price):
        _v8_settings(self.store, _xlsx([['MKT-3', 9]]))
        pm = self._mapping('MKT-3', '')
        self._run()
        pm.refresh_from_db()
        self.assertEqual(pm.sync_status, 'failed')
        self.assertIn('Vendor ID is required for V8', pm.scrape_error)


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class FileVendorCatalogCardTests(TestCase):
    """The Catalog vendor card shows the file and lets the user upload or replace it."""

    def setUp(self):
        from catalog.scrape_progress import invalidate_scrape_progress_cache

        self.user = User.objects.create_user(username='v8_card', email='v8_card@example.com', password='pass12345')
        mp, _ = Marketplace.objects.get_or_create(code='kogan_card', defaults={'name': 'Kogan Card'})
        self.store = Store.objects.create(
            user=self.user, name='Kogan Card', region='AU', api_token='tok', marketplace=mp,
        )
        self.vendor = Vendor.objects.get(code='v8')
        product = Product.objects.create(
            vendor=self.vendor, vendor_sku='MKT-1', owner=self.user, inventory_vendor_id='A1',
        )
        ProductMapping.objects.create(
            store=self.store, product=product, marketplace_id='MKT-1', sync_status='pending', is_active=True,
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        invalidate_scrape_progress_cache(self.store.id)

    def _card(self):
        from catalog.scrape_progress import get_scrape_progress_payload

        return get_scrape_progress_payload(self.store)['vendors']['v8']

    def test_card_without_file(self):
        card = self._card()
        self.assertEqual(card['runner'], 'file')
        self.assertEqual(card['label'], 'V8')
        self.assertEqual(card['file']['kind'], 'v8')
        self.assertFalse(card['file']['has_file'])

    def test_upload_shows_on_card_right_away(self):
        self._card()  # fills the progress cache
        res = self.client.post(
            f'/api/v1/stores/{self.store.id}/v8-inventory/',
            {'file': _upload(_xlsx([['A1', 5]]), name='V8 stock.xlsx')}, format='multipart',
        )
        self.assertEqual(res.status_code, 200, res.data)
        card = self._card()
        self.assertTrue(card['file']['has_file'])
        self.assertEqual(card['file']['name'], 'V8 stock.xlsx')
        self.assertIsNotNone(card['file']['uploaded_at'])
        self.assertEqual(card['file']['vendor_id'], str(self.vendor.id))

    def test_wallkoala_and_nora_cards_are_file_vendors(self):
        from catalog.scrape_progress import file_vendor_kind

        self.assertEqual(file_vendor_kind('wallkoala'), 'wallkoala')
        self.assertEqual(file_vendor_kind('noraau'), 'nora')
        self.assertEqual(file_vendor_kind('V8'), 'v8')
        self.assertEqual(file_vendor_kind('amazonau'), '')
