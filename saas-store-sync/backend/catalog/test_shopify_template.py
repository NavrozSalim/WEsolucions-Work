"""A Shopify store's catalog file has the same columns as a Kogan store's, and one SKU stays one product."""
from __future__ import annotations

import csv
import io

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from openpyxl import Workbook
from rest_framework.test import APIClient

from catalog.marketplace_templates import export_headers_for_store, upload_row_to_cells
from catalog.models import ProductMapping
from catalog.services import validate_and_create_upload
from catalog.tasks import run_catalog_sync
from listings.auto_purchase_check import find_catalog_mapping
from listings.shopify.catalog import EXPORT_HEADERS
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from vendor.models import Vendor

COLUMNS = ['Vendor Name', 'Vendor ID', 'Marketplace Name', 'Store Name', 'SKU', 'Vendor URL', 'Action']
STORE = 'P&P-Shopify-AU'
SKU = 'COW-25577270-PV10568-New'
URL = 'http://au.costway.com/178cm-multi-level-cat-tree.html'


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class ShopifyCatalogTemplateTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='shop_tpl', email='shop_tpl@example.com', password='pass12345',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)
        for code, name in (('costwayau', 'CostwayAU'), ('amazonus', 'AmazonUS'), ('ebayus', 'EbayUS')):
            Vendor.objects.get_or_create(code=code, defaults={'name': name})
        self.costway = Vendor.objects.get(code='costwayau')
        self.shopify = self._store('shopify', 'Shopify', STORE)
        self.kogan = self._store('kogan', 'Kogan', 'P&P')

    def _store(self, code, marketplace_name, name):
        marketplace, _ = Marketplace.objects.get_or_create(code=code, defaults={'name': marketplace_name})
        return Store.objects.create(user=self.user, name=name, region='AU', api_token='', marketplace=marketplace)

    def _template(self, store, **params):
        res = self.client.get('/api/v1/catalog/sample-template/', {'store_id': str(store.id), **params})
        self.assertEqual(res.status_code, 200)
        return res['Content-Disposition'], list(csv.reader(io.StringIO(res.content.decode('utf-8'))))

    def _upload(self, header, *rows):
        book = Workbook()
        for row in (header, *rows):
            book.active.append(row)
        out = io.BytesIO()
        book.save(out)
        return validate_and_create_upload(
            user=self.user, store=self.shopify, file_obj=io.BytesIO(out.getvalue()), filename='shopify.xlsx',
        )

    def _sync(self, header, *rows, **options):
        upload, errors = self._upload(header, *rows)
        self.assertEqual(errors, [])
        result = run_catalog_sync(str(upload.id), **options)
        self.assertEqual(result['errors'], 0)
        return upload, result

    def _row(self, sku=SKU, vendor_id='PV10568', url=URL, action='Add', vendor='CostwayAU'):
        return [vendor, vendor_id, 'Shopify', STORE, sku, url, action]

    def _old_mapping(self, **fields):
        """A row from before this template: the product is saved under its Vendor ID."""
        product = Product.objects.create(
            owner=self.user, vendor=self.costway, vendor_sku='PV10568', inventory_vendor_id='PV10568', vendor_url=URL,
        )
        return ProductMapping.objects.create(store=self.shopify, product=product, **fields)

    def _active(self):
        return ProductMapping.objects.filter(store=self.shopify, is_active=True)

    def test_the_shopify_template_is_the_kogan_one(self):
        name, shopify = self._template(self.shopify)
        _, kogan = self._template(self.kogan)
        self.assertIn('catalog_upload_template_shopify.csv', name)
        self.assertEqual(shopify[0], COLUMNS)
        self.assertEqual(shopify[0], kogan[0])
        self.assertEqual([[c.replace('Shopify', 'Kogan') for c in row] for row in shopify[1:]], kogan[1:])

    def test_the_shopify_delete_template_has_the_same_columns(self):
        name, rows = self._template(self.shopify, action='delete')
        self.assertIn('catalog_delete_template_shopify.csv', name)
        self.assertEqual(rows[0], COLUMNS)
        self.assertEqual(rows[1][-1], 'Delete')

    def test_the_downloaded_template_can_be_uploaded_with_the_store_name_filled_in(self):
        _, rows = self._template(self.shopify)
        _, result = self._sync(*[[c.replace('My Store', STORE) for c in row] for row in rows])
        self.assertEqual(result['added'], 2)

    def test_a_costway_row_keeps_its_vendor_id_and_link(self):
        self._sync(COLUMNS, self._row())
        pm = self._active().get()
        self.assertEqual((pm.marketplace_child_sku, pm.marketplace_parent_sku), (SKU, SKU))
        self.assertEqual((pm.product.inventory_vendor_id, pm.product.vendor_url), ('PV10568', URL))
        self.assertEqual(find_catalog_mapping(self.shopify, SKU).id, pm.id)

    def test_uploading_the_same_file_again_adds_nothing(self):
        self._sync(COLUMNS, self._row())
        _, result = self._sync(COLUMNS, self._row())
        self.assertEqual((result['added'], result['updated']), (0, 1))
        self.assertEqual(self._active().count(), 1)

    def test_a_sku_from_an_earlier_upload_is_updated_not_added_again(self):
        for fields in (
            {'marketplace_parent_sku': SKU},
            {'marketplace_parent_sku': SKU, 'marketplace_child_sku': SKU, 'marketplace_id': '11'},
        ):
            with self.subTest(fields=fields):
                old = self._old_mapping(**fields)
                _, result = self._sync(COLUMNS, self._row())
                self.assertEqual((result['added'], result['updated']), (0, 1))
                pm = self._active().get()
                self.assertEqual((pm.id, pm.marketplace_child_sku), (old.id, SKU))
                self.assertEqual(pm.marketplace_id, fields.get('marketplace_id'))
                Product.objects.filter(owner=self.user).delete()

    def test_replacing_the_catalog_turns_the_earlier_row_on_again(self):
        old = self._old_mapping(marketplace_parent_sku=SKU)
        self._sync(COLUMNS, self._row(), replace_store_catalog=True)
        self.assertEqual(self._active().get().id, old.id)

    def test_a_renamed_costway_vendor_id_is_still_the_same_row(self):
        """Files may have PV10568 or 25577270-PV10568. The long one stays: only that is in the Costway file."""
        for saved, in_file in (('25577270-PV10568', 'PV10568'), ('PV10568', '25577270-PV10568')):
            for shared in (False, True):
                with self.subTest(saved=saved, in_file=in_file, shared=shared):
                    old = self._old_mapping(marketplace_parent_sku=SKU)
                    Product.objects.filter(pk=old.product_id).update(inventory_vendor_id=saved)
                    if shared:
                        ProductMapping.objects.create(
                            store=self.kogan, product=old.product, marketplace_parent_sku=SKU,
                        )
                    _, result = self._sync(COLUMNS, self._row(vendor_id=in_file))
                    self.assertEqual((result['added'], result['updated']), (0, 1))
                    pm = self._active().get()
                    self.assertEqual((pm.id, pm.product.inventory_vendor_id), (old.id, '25577270-PV10568'))
                    Product.objects.filter(owner=self.user).delete()

    def test_a_new_vendor_id_does_not_change_the_product_of_another_store(self):
        old = self._old_mapping(marketplace_parent_sku=SKU, marketplace_id='11')
        other = ProductMapping.objects.create(store=self.kogan, product=old.product, marketplace_parent_sku=SKU)
        self._sync(COLUMNS, self._row(vendor_id='OTHER-1'))
        other.refresh_from_db()
        self.assertEqual(other.product.inventory_vendor_id, 'PV10568')
        pm = self._active().get()
        self.assertEqual((pm.id, pm.marketplace_id, pm.product.inventory_vendor_id), (old.id, '11', 'OTHER-1'))

    def test_two_skus_with_the_same_vendor_id_stay_two_products(self):
        _, result = self._sync(COLUMNS, self._row('SHOP-A'), self._row('SHOP-B'))
        self.assertEqual((result['added'], result['updated']), (2, 0))

    def test_update_and_delete_find_new_and_earlier_rows(self):
        self._old_mapping(marketplace_parent_sku=SKU)
        self._sync(COLUMNS, self._row('SHOP-A', 'HW66001WH'))
        new_url = 'http://au.costway.com/new-link.html'
        self._sync(COLUMNS, self._row(url=new_url, action='Update'))
        self.assertEqual(find_catalog_mapping(self.shopify, SKU).product.vendor_url, new_url)
        self._sync(COLUMNS, self._row(action='Delete'))
        self.assertEqual([pm.marketplace_child_sku for pm in self._active()], ['SHOP-A'])

    def test_the_file_of_download_products_not_in_catalog_still_works(self):
        row = dict.fromkeys(EXPORT_HEADERS, '')
        row.update({
            'Vendor Name': 'CostwayAU', 'Vendor URL': URL, 'Is Variation': 'No', 'Store Name': STORE, 'Action': 'Add',
            'Marketplace Parent SKU': SKU, 'Marketplace Child SKU': SKU, 'Marketplace ID': '11',
        })
        self._sync(EXPORT_HEADERS, list(row.values()))
        self.assertEqual(self._active().get().marketplace_id, '11')
        _, result = self._sync(COLUMNS, self._row())
        self.assertEqual((result['added'], result['updated']), (0, 1))
        self.assertEqual(self._active().get().marketplace_id, '11')

    def test_a_downloaded_upload_has_the_template_columns(self):
        upload, _ = self._sync(COLUMNS, self._row())
        self.assertEqual(export_headers_for_store(self.shopify), COLUMNS)
        self.assertEqual(upload_row_to_cells(upload.rows.get(), self.shopify), self._row())

    def test_a_file_without_a_sku_or_vendor_column_is_refused(self):
        for missing, text in (({'SKU'}, 'listing SKU'), ({'Vendor URL', 'Vendor ID'}, 'Vendor URL')):
            keep = [i for i, column in enumerate(COLUMNS) if column not in missing]
            upload, errors = self._upload([COLUMNS[i] for i in keep], [self._row()[i] for i in keep])
            self.assertIsNone(upload)
            self.assertIn('Shopify', errors[0])
            self.assertIn(text, errors[0])
