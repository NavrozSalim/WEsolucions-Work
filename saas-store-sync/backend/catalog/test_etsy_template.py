"""An Etsy store's catalog file has the same columns as a Reverb store's, and its rows find the order's SKU."""
from __future__ import annotations

import csv
import io

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.marketplace_templates import export_headers_for_store, upload_row_to_cells
from catalog.models import ProductMapping
from catalog.services import validate_and_create_upload
from catalog.tasks import run_catalog_sync
from listings.auto_purchase_check import find_catalog_mapping
from marketplace.models import Marketplace
from stores.models import Store
from vendor.models import Vendor

COLUMNS = ['Vendor Name', 'Vendor ID', 'Marketplace Name', 'Store Name', 'SKU', 'Vendor URL', 'Action']
ASIN_URL = 'https://www.amazon.com/dp/B0TEST1234'


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class EtsyCatalogTemplateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='etsy_tpl', email='etsy_tpl@example.com', password='pass12345',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        for code, name in (('amazonus', 'AmazonUS'), ('ebayus', 'EbayUS')):
            Vendor.objects.get_or_create(code=code, defaults={'name': name})
        self.etsy = self._store('etsy', 'Etsy', 'WMS-ETSY')
        self.reverb = self._store('reverb', 'Reverb', 'WMS')

    def _store(self, code, marketplace_name, name):
        marketplace, _ = Marketplace.objects.get_or_create(code=code, defaults={'name': marketplace_name})
        return Store.objects.create(user=self.user, name=name, region='USA', api_token='', marketplace=marketplace)

    def _template(self, store, **params):
        res = self.client.get('/api/v1/catalog/sample-template/', {'store_id': str(store.id), **params})
        self.assertEqual(res.status_code, 200)
        return res['Content-Disposition'], list(csv.reader(io.StringIO(res.content.decode('utf-8'))))

    def _upload(self, header, *rows):
        out = io.StringIO()
        csv.writer(out).writerows([header, *rows])
        return validate_and_create_upload(
            user=self.user, store=self.etsy, file_obj=io.BytesIO(out.getvalue().encode()), filename='etsy.csv',
        )

    def _sync(self, header, *rows):
        upload, errors = self._upload(header, *rows)
        self.assertEqual(errors, [])
        return upload, run_catalog_sync(str(upload.id))

    def _row(self, sku, vendor_id='', url=ASIN_URL, action='Add', vendor='AmazonUS'):
        return [vendor, vendor_id, 'Etsy', 'WMS-ETSY', sku, url, action]

    def test_the_etsy_template_is_the_reverb_one(self):
        name, etsy = self._template(self.etsy)
        _, reverb = self._template(self.reverb)
        self.assertIn('catalog_upload_template_etsy.csv', name)
        self.assertEqual(etsy[0], COLUMNS)
        self.assertEqual(etsy[0], reverb[0])
        self.assertEqual([[c.replace('Etsy', 'Reverb') for c in row] for row in etsy[1:]], reverb[1:])

    def test_the_etsy_delete_template_has_the_same_columns(self):
        name, rows = self._template(self.etsy, action='delete')
        self.assertIn('catalog_delete_template_etsy.csv', name)
        self.assertEqual(rows[0], COLUMNS)
        self.assertEqual(rows[1][-1], 'Delete')

    def test_the_downloaded_template_can_be_uploaded_with_the_store_name_filled_in(self):
        _, rows = self._template(self.etsy)
        _, result = self._sync(*[[c.replace('My Store', 'WMS-ETSY') for c in row] for row in rows])
        self.assertEqual((result['added'], result['errors']), (2, 0))

    def test_an_order_sku_is_found_in_the_uploaded_catalog(self):
        self._sync(COLUMNS, self._row('ETSY-1'), self._row('ETSY-2', '256000000001', '', vendor='EbayUS'))
        first, second = (find_catalog_mapping(self.etsy, sku) for sku in ('ETSY-1', 'etsy-2'))
        self.assertEqual(first.product.vendor_url, ASIN_URL)
        self.assertEqual(second.product.vendor.code, 'ebayus')
        self.assertIsNone(find_catalog_mapping(self.etsy, 'ETSY-3'))

    def test_two_skus_with_the_same_amazon_item_stay_two_products(self):
        _, result = self._sync(COLUMNS, self._row('ETSY-RED', 'B0TEST1234'), self._row('ETSY-BLUE', 'B0TEST1234'))
        self.assertEqual((result['added'], result['updated']), (2, 0))
        self.assertNotEqual(
            find_catalog_mapping(self.etsy, 'ETSY-RED').id, find_catalog_mapping(self.etsy, 'ETSY-BLUE').id,
        )

    def test_update_and_delete_only_touch_their_own_sku(self):
        self._sync(COLUMNS, self._row('ETSY-RED', 'B0TEST1234'), self._row('ETSY-BLUE', 'B0TEST1234'))
        new_url = 'https://www.amazon.com/dp/B0TEST9999'
        self._sync(COLUMNS, self._row('ETSY-RED', 'B0TEST1234', new_url, 'Update'))
        self._sync(COLUMNS, self._row('ETSY-BLUE', 'B0TEST1234', action='Delete'))
        self.assertEqual(find_catalog_mapping(self.etsy, 'ETSY-RED').product.vendor_url, new_url)
        active = ProductMapping.objects.filter(store=self.etsy, is_active=True)
        self.assertEqual([pm.marketplace_child_sku for pm in active], ['ETSY-RED'])

    def test_a_downloaded_upload_has_the_template_columns(self):
        upload, _ = self._sync(COLUMNS, self._row('ETSY-1'))
        self.assertEqual(export_headers_for_store(self.etsy), COLUMNS)
        self.assertEqual(upload_row_to_cells(upload.rows.get(), self.etsy), self._row('ETSY-1'))

    def test_a_file_with_the_old_columns_still_works(self):
        header = [
            'Vendor Name', 'Vendor ID', 'Is Variation', 'Variation ID', 'Marketplace Name', 'Store Name',
            'Marketplace Parent SKU', 'Marketplace Child SKU', 'Marketplace ID', 'Vendor SKU', 'Vendor URL', 'Action',
        ]
        rows = [
            ['AmazonUS', '', 'Yes', '', 'Etsy', 'WMS-ETSY', 'SHIRT', sku, '', '', ASIN_URL, 'Add']
            for sku in ('SHIRT-S', 'SHIRT-M')
        ]
        _, result = self._sync(header, *rows)
        self.assertEqual((result['added'], result['errors']), (2, 0))
        self.assertEqual(find_catalog_mapping(self.etsy, 'SHIRT-M').marketplace_parent_sku, 'SHIRT')

    def test_a_file_without_a_sku_or_vendor_column_is_refused(self):
        for missing, text in (({'SKU'}, 'listing SKU'), ({'Vendor URL', 'Vendor ID'}, 'Vendor URL')):
            keep = [i for i, column in enumerate(COLUMNS) if column not in missing]
            upload, errors = self._upload([COLUMNS[i] for i in keep], [self._row('ETSY-1')[i] for i in keep])
            self.assertIsNone(upload)
            self.assertIn(text, errors[0])
