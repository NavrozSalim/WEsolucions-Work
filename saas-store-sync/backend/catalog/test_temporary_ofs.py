"""Temporary OFS: one file per store, hold list, and stock forced to 0."""
from __future__ import annotations

import csv
import io
import tempfile
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from catalog.models import MydealTemplateRow, MydealUploadRun, ProductMapping, TemporaryOfsSku, TemporaryOfsUpload
from catalog.mydeal_templates import MYDEAL_INVENTORY_HEADERS, _export_inventory_csv
from catalog.temporary_ofs import apply_workbook, clamp_mapping_stock, invalidate_ofs_keys
from listings.models import StoreListing
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from vendor.models import Vendor

User = get_user_model()
_MEDIA = tempfile.mkdtemp(prefix='temporary-ofs-')


def _xlsx(rows, name='ofs.xlsx') -> SimpleUploadedFile:
    book = Workbook()
    sheet = book.active
    for row in rows:
        sheet.append(row)
    buf = io.BytesIO()
    book.save(buf)
    return SimpleUploadedFile(
        name,
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode(), MEDIA_ROOT=_MEDIA)
class TemporaryOfsTests(TestCase):
    def setUp(self):
        invalidate_ofs_keys()
        self.mp, _ = Marketplace.objects.get_or_create(code='mydeal', defaults={'name': 'MyDeal'})
        self.vendor = Vendor.objects.get(code='amazonau')
        self.user = User.objects.create_user(
            username='ofs_u', email='ofs_u@example.com', password='pass12345',
        )
        self.store = Store.objects.create(
            user=self.user,
            name='OFS Store',
            region='AU',
            api_token='tok',
            marketplace=self.mp,
            mydeal_setup_method='upload',
        )
        self.product = Product.objects.create(
            owner=self.user, vendor=self.vendor, vendor_sku='VSKU-1',
        )
        self.other = Product.objects.create(
            owner=self.user, vendor=self.vendor, vendor_sku='VSKU-2',
        )
        self.mapping = ProductMapping.objects.create(
            store=self.store,
            product=self.product,
            marketplace_child_sku='MD-SKU-1',
            store_price=Decimal('50.00'),
            store_stock=12,
            is_active=True,
        )
        self.other_mapping = ProductMapping.objects.create(
            store=self.store,
            product=self.other,
            marketplace_child_sku='MD-SKU-2',
            store_price=Decimal('20.00'),
            store_stock=9,
            is_active=True,
        )
        MydealTemplateRow.objects.create(
            store=self.store,
            kind=MydealTemplateRow.Kind.INVENTORY,
            row_number=1,
            deal_id='D1',
            variant_id='V1',
            external_id='E1',
            sku='MD-SKU-1',
            deal_title='Patio',
            discontinued='FALSE',
            mydeal_approved='Approved',
        )
        MydealTemplateRow.objects.create(
            store=self.store,
            kind=MydealTemplateRow.Kind.INVENTORY,
            row_number=2,
            deal_id='D2',
            variant_id='V2',
            external_id='E2',
            sku='MD-SKU-2',
            deal_title='Chair',
            discontinued='FALSE',
            mydeal_approved='Approved',
        )
        self.listing = StoreListing.objects.create(
            user=self.user,
            store=self.store,
            external_product_key='P1',
            external_variant_key='MD-SKU-1',
            sku='MD-SKU-1',
            inventory=8,
            infinite_quantity=True,
            title='Patio',
        )
        self.client = APIClient()
        self.client.force_authenticate(user=self.user)

    def _apply(self, rows, name='ofs.xlsx'):
        return apply_workbook(self.store, self.user, _xlsx(rows, name))

    def test_add_zeros_stock_now_and_queues_marketplace_file(self):
        result = self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add']], name='first.xlsx')
        self.mapping.refresh_from_db()
        self.listing.refresh_from_db()
        self.assertEqual(self.mapping.store_stock, 0)
        self.assertEqual(self.mapping.store_price, Decimal('50.00'))
        self.assertEqual(self.listing.inventory, 0)
        self.assertFalse(self.listing.infinite_quantity)
        self.assertEqual(
            set(TemporaryOfsSku.objects.filter(store=self.store).values_list('sku_key', flat=True)),
            {'md-sku-1'},
        )
        self.assertEqual(result['added'], 1)
        self.assertEqual(result['sku_count'], 1)
        self.assertIn('queued', result['marketplace'].lower())
        self.assertEqual(MydealUploadRun.objects.filter(store=self.store).count(), 1)
        run = MydealUploadRun.objects.get(store=self.store)
        self.assertEqual(run.kinds, ['inventory'])

        self.mapping.store_stock = 12
        self.mapping.save(update_fields=['store_stock'])
        text = _export_inventory_csv(self.store).decode('utf-8')
        rows = list(csv.reader(text.splitlines()))
        self.assertEqual(rows[0], MYDEAL_INVENTORY_HEADERS)
        by_sku = {row[3]: row[6] for row in rows[1:]}
        self.assertEqual(by_sku['MD-SKU-1'], '0')
        self.assertEqual(by_sku['MD-SKU-2'], '9')
        self.assertEqual(clamp_mapping_stock(self.mapping, 40), 0)

    def test_new_file_replaces_the_list_and_does_not_restore_stock(self):
        self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add']])
        result = self._apply(
            [['SKU', 'STATUS'], ['MD-SKU-2', 'Add'], ['GONE', 'Add']],
            name='second.xlsx',
        )
        self.mapping.refresh_from_db()
        self.other_mapping.refresh_from_db()
        self.assertEqual(
            set(TemporaryOfsSku.objects.filter(store=self.store).values_list('sku', flat=True)),
            {'MD-SKU-2'},
        )
        self.assertEqual(self.mapping.store_stock, 0)
        self.assertEqual(self.other_mapping.store_stock, 0)
        self.assertEqual(result['removed'], 1)
        self.assertEqual(result['added'], 1)
        self.assertEqual(result['unmatched'], ['GONE'])
        self.assertEqual(clamp_mapping_stock(self.mapping, 40), 40)
        self.assertEqual(clamp_mapping_stock(self.other_mapping, 15), 0)
        upload = TemporaryOfsUpload.objects.get(store=self.store)
        self.assertEqual(upload.original_filename, 'second.xlsx')

    def test_remove_and_omitted_skus_leave_the_list(self):
        self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add'], ['MD-SKU-2', 'Add']])
        self.other_mapping.store_stock = 9
        self.other_mapping.save(update_fields=['store_stock'])
        result = self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add'], ['md-sku-2', 'Remove']])
        self.assertEqual(result['kept'], 1)
        self.assertEqual(result['removed'], 1)
        self.other_mapping.refresh_from_db()
        self.assertEqual(self.other_mapping.store_stock, 9)
        self.assertEqual(clamp_mapping_stock(self.other_mapping, 15), 15)

    def test_bad_status_keeps_the_previous_file(self):
        self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add']], name='keep.xlsx')
        with self.assertRaises(ValueError) as caught:
            self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Hold']])
        self.assertIn('Add or Remove', str(caught.exception))
        self.assertEqual(
            list(TemporaryOfsSku.objects.filter(store=self.store).values_list('sku_key', flat=True)),
            ['md-sku-1'],
        )
        self.assertEqual(self.store.temporary_ofs_upload.original_filename, 'keep.xlsx')

    def test_unknown_file_changes_nothing(self):
        with self.assertRaises(ValueError) as caught:
            self._apply([['SKU', 'STATUS'], ['NOT-HERE', 'Add']])
        self.assertIn('on this store', str(caught.exception))
        self.assertFalse(TemporaryOfsSku.objects.filter(store=self.store).exists())
        self.assertFalse(TemporaryOfsUpload.objects.filter(store=self.store).exists())

    def test_template_upload_and_last_file_download(self):
        base = f'/api/v1/stores/{self.store.id}/mydeal/temporary-ofs/'
        missing = self.client.get(base + 'file/')
        self.assertEqual(missing.status_code, 404)

        template = self.client.get(base + 'template/')
        self.assertEqual(template.status_code, 200)
        book = load_workbook(io.BytesIO(template.content))
        self.assertEqual([cell.value for cell in next(book.active.iter_rows(max_row=1))], ['SKU', 'STATUS'])

        uploaded = self.client.post(base, {'file': _xlsx([['SKU', 'STATUS'], ['MD-SKU-1', 'Add']], 'round.xlsx')})
        self.assertEqual(uploaded.status_code, 200, uploaded.content)
        self.assertEqual(uploaded.data['sku_count'], 1)

        saved = self.client.get(base + 'file/')
        self.assertEqual(saved.status_code, 200)
        self.assertIn('round.xlsx', saved['Content-Disposition'])
        saved_book = load_workbook(io.BytesIO(b''.join(saved.streaming_content)))
        values = list(saved_book.active.iter_rows(values_only=True))
        self.assertEqual(values[0][:2], ('SKU', 'STATUS'))
        self.assertEqual(values[1][:2], ('MD-SKU-1', 'Add'))

        status = self.client.get(base)
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.data['has_file'])
        self.assertEqual(status.data['filename'], 'round.xlsx')

    @patch('listings.mydeal.client.MyDealClient')
    @patch('listings.mydeal.unmapped_delete._catalog_entries')
    def test_api_store_sends_quantity_zero(self, catalog_entries, client_cls):
        self.store.mydeal_setup_method = 'api'
        self.store.save(update_fields=['mydeal_setup_method'])
        catalog_entries.return_value = [{
            'sku': 'MD-SKU-1',
            'external_product_id': 'P1',
            'buyable_sku': 'MD-SKU-1',
            'external_buyable_id': 'MD-SKU-1',
            'quantity': 4,
            'unlimited': False,
            'price': Decimal('10.00'),
            'rrp': Decimal('12.00'),
        }]
        result_ok = type('Result', (), {'ok': True, 'message': ''})()
        client_cls.return_value.update_quantity_price.return_value = result_ok

        result = self._apply([['SKU', 'STATUS'], ['MD-SKU-1', 'Add']])
        self.assertIn('stock 0', result['marketplace'])
        sent = client_cls.return_value.update_quantity_price.call_args[0][0]
        quantities = [
            buyable['Quantity']
            for group in sent
            for buyable in group['BuyableProducts']
            if buyable['SKU'] == 'MD-SKU-1'
        ]
        self.assertEqual(quantities, [0])
        self.assertEqual(MydealUploadRun.objects.filter(store=self.store).count(), 0)

    @patch('catalog.marketplace_push.push_product_mapping_to_marketplace', return_value=(True, None))
    def test_other_marketplace_store_accepts_the_file(self, push):
        kogan, _ = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})
        store = Store.objects.create(
            user=self.user,
            name='Kogan OFS',
            region='AU',
            api_token='tok-k',
            marketplace=kogan,
        )
        mapping = ProductMapping.objects.create(
            store=store,
            product=self.product,
            marketplace_child_sku='KG-SKU-1',
            marketplace_id='KG-1',
            store_price=Decimal('30.00'),
            store_stock=6,
            is_active=True,
        )
        result = apply_workbook(store, self.user, _xlsx([['SKU', 'STATUS'], ['KG-SKU-1', 'Add']]))
        mapping.refresh_from_db()
        self.assertEqual(mapping.store_stock, 0)
        self.assertEqual(result['sku_count'], 1)
        self.assertIn('stock 0 sent for 1 product', result['marketplace'])
        push.assert_called_once()
        self.assertEqual(push.call_args[0][0].store_stock, 0)


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode(), MEDIA_ROOT=_MEDIA)
class HeldSkuWithoutPriceTests(TestCase):
    """A held SKU that has no store price yet still goes to 0 on the marketplace."""

    def setUp(self):
        invalidate_ofs_keys()
        self.mp, _ = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})
        self.vendor = Vendor.objects.get(code='amazonau')
        self.user = User.objects.create_user(
            username='ofs_np', email='ofs_np@example.com', password='pass12345',
        )
        self.store = Store.objects.create(
            user=self.user, name='Kogan NP', region='AU', api_token='tok-np', marketplace=self.mp,
        )
        product = Product.objects.create(owner=self.user, vendor=self.vendor, vendor_sku='NP-1')
        self.held = ProductMapping.objects.create(
            store=self.store, product=product, marketplace_child_sku='NP-HELD',
            marketplace_id='NP-HELD', store_price=None, store_stock=5, is_active=True,
        )
        other = Product.objects.create(owner=self.user, vendor=self.vendor, vendor_sku='NP-2')
        self.free = ProductMapping.objects.create(
            store=self.store, product=other, marketplace_child_sku='NP-FREE',
            marketplace_id='NP-FREE', store_price=None, store_stock=5, is_active=True,
        )
        TemporaryOfsSku.objects.create(store=self.store, sku_key='np-held', sku='NP-HELD')
        invalidate_ofs_keys()

    @patch('store_adapters.get_adapter')
    def test_held_sku_without_price_sends_stock_zero_only(self, get_adapter):
        from catalog.marketplace_push import push_product_mapping_to_marketplace

        adapter = get_adapter.return_value
        ok, err = push_product_mapping_to_marketplace(self.held, self.store)
        self.assertTrue(ok)
        self.assertIsNone(err)
        adapter.update_inventory.assert_called_once_with('NP-HELD', 0)
        adapter.update_product.assert_not_called()

    @patch('store_adapters.get_adapter')
    def test_sku_not_held_and_without_price_is_still_refused(self, get_adapter):
        from catalog.marketplace_push import push_product_mapping_to_marketplace

        ok, err = push_product_mapping_to_marketplace(self.free, self.store)
        self.assertFalse(ok)
        self.assertEqual(err, 'no_store_price')
        get_adapter.return_value.update_inventory.assert_not_called()

    def test_every_push_sends_zero_and_resets_a_wrong_row(self):
        """A scrape worker on old code wrote vendor stock into a held row."""
        from catalog.marketplace_rrp import adapter_push_kwargs

        ProductMapping.objects.filter(pk=self.held.pk).update(store_stock=25, store_price=Decimal('190.37'))
        self.held.refresh_from_db()
        kwargs = adapter_push_kwargs(self.store, self.held, self.held.store_price, self.held.store_stock)
        self.assertEqual(kwargs['stock'], 0)
        self.held.refresh_from_db()
        self.assertEqual(self.held.store_stock, 0)

        ProductMapping.objects.filter(pk=self.free.pk).update(store_stock=25, store_price=Decimal('10.00'))
        self.free.refresh_from_db()
        kwargs = adapter_push_kwargs(self.store, self.free, self.free.store_price, self.free.store_stock)
        self.assertEqual(kwargs['stock'], 25)
        self.free.refresh_from_db()
        self.assertEqual(self.free.store_stock, 25)
