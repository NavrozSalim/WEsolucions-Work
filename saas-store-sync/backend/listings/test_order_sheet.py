"""Orders Sheet view: edits save, survive Fetch, and reach the order bot's file."""
import tempfile
from pathlib import Path

import openpyxl
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from listings.auto_purchase_check import order_postcode
from listings.auto_purchase_jobs import write_order_file
from listings.models import (
    Environment, MarketplaceOrder, OrderPurchaseCheck, OrderStatus, OrderTracking, PurchaseStatus,
)
from listings.order_upsert import persist_marketplace_order
from marketplace.models import Marketplace
from stores.models import Store

User = get_user_model()

ADDRESS = {'name': 'Elena Legkova', 'line1': '1 Old St', 'line2': '', 'city': 'Carlton', 'state': 'VIC',
           'postcode': '3053', 'country': 'AU'}


class OrdersSheetTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='sheet', email='sheet@example.com', password='pw12345678')
        kogan = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})[0]
        self.store = Store.objects.create(user=self.user, name='Kogan-TFS', region='AU', api_token='t',
                                          marketplace=kogan, auto_buy_vendor='amazon_au')
        customer = {'name': 'Elena Legkova', 'phone': '0400000000', 'email': 'e@example.com',
                    'shippingAddress': dict(ADDRESS)}
        self.order = MarketplaceOrder.objects.create(
            store=self.store, user=self.user, external_order_key='K1', invoice_number='K1',
            environment=Environment.PRODUCTION, status=OrderStatus.PAID,
            customer_info_json=customer, line_items_json=[{'sku': 'S1', 'title': 'Tee', 'quantity': 1}],
            raw_response_json={'source': 'order_file', 'customer': customer},
        )
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        self.url = f'/api/v1/stores/{self.store.id}/orders/sheet/'

    def save(self, *changes):
        return self.c.post(self.url, {'changes': [{'order_id': str(self.order.id), 'field': f, 'value': v}
                                                  for f, v in changes]}, format='json')

    def listed(self):
        res = self.c.get(f'/api/v1/stores/{self.store.id}/orders/')
        return next(o for o in res.data['orders'] if o['id'] == str(self.order.id))

    def test_edits_show_on_the_orders_page_and_keep_the_marketplace_value(self):
        res = self.save(('line1', '22 New Rd'), ('postcode', '3000'), ('name', 'Elena  Smith'), ('notes', 'Leave at door'))
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['saved'], res.data['errors']), (4, []))
        self.assertEqual(res.data['orders'][0]['details']['shippingAddress']['line1'], '22 New Rd')
        row = self.listed()
        d = row['details']
        self.assertEqual(d['shippingAddress']['line1'], '22 New Rd')
        self.assertEqual(d['shippingAddress']['postcode'], '3000')
        self.assertEqual(d['shippingAddress']['city'], 'Carlton')  # not edited: marketplace value
        self.assertEqual(d['customer']['name'], 'Elena Smith')  # spaces tidied
        self.assertEqual(d['shippingAddress']['name'], 'Elena Smith')
        self.assertEqual(d['notes'], 'Leave at door')
        self.assertEqual(row['edits']['line1']['was'], '1 Old St')

    def test_edits_survive_a_fetch_that_rewrites_the_order(self):
        self.save(('line1', '22 New Rd'))
        fresh = {'name': 'Elena Legkova', 'shippingAddress': {**ADDRESS, 'line1': '1 Old St'}}
        persist_marketplace_order(
            store=self.store, external_order_key='K1', environment=Environment.PRODUCTION,
            defaults={'customer_info_json': fresh, 'raw_response_json': {'customer': fresh}, 'invoice_number': 'K1'},
        )
        self.assertEqual(self.listed()['details']['shippingAddress']['line1'], '22 New Rd')

    def test_null_or_the_marketplace_value_reverts_the_cell(self):
        self.save(('city', 'Fitzroy'), ('phone', '0411111111'))
        self.save(('city', None), ('phone', '0400000000'))
        self.order.refresh_from_db()
        self.assertEqual(self.order.edits_json, {})
        self.assertEqual(self.listed()['details']['shippingAddress']['city'], 'Carlton')

    def test_order_bot_file_and_postcode_use_the_edits(self):
        self.save(('line1', '22 New Rd'), ('postcode', '3000'), ('name', 'Elena Smith'), ('phone', '0499999999'))
        self.order.refresh_from_db()
        self.assertEqual(order_postcode(self.order), '3000')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'o.xlsx'
            write_order_file(self.order, 'kogan', path)
            ws = openpyxl.load_workbook(path).active
            head = [c.value for c in ws[1]]
            row = dict(zip(head, [c.value for c in ws[2]]))
        self.assertEqual(row['DeliveryName'], 'Elena Smith')
        self.assertEqual(row['DeliveryAddress1'], '22 New Rd')
        self.assertEqual(row['DeliveryPostCode'], '3000')
        self.assertEqual(row['DeliveryPhone'], '0499999999')
        self.assertEqual(row['DeliverySuburb'], 'Carlton')

    def test_tracking_carrier_and_vendor_po(self):
        res = self.save(('vendor_po', '111-222'), ('carrier', 'AusPost'))
        self.assertEqual(res.data['saved'], 0)
        self.assertEqual(len(res.data['errors']), 2)  # not purchased; no tracking yet
        OrderPurchaseCheck.objects.create(order=self.order, store=self.store, status='buyable', lines_json=[],
                                          purchase_status=PurchaseStatus.PURCHASED, vendor_order_number='',
                                          purchased_at=timezone.now())
        res = self.save(('vendor_po', '111-222'), ('tracking', 'TRK1'), ('carrier', 'AusPost'))
        self.assertEqual((res.data['saved'], res.data['errors']), (3, []))
        self.assertEqual(OrderPurchaseCheck.objects.get(order=self.order).vendor_order_number, '111-222')
        cur = OrderTracking.objects.get(order=self.order, replaced_at__isnull=True)
        self.assertEqual((cur.tracking_number, cur.carrier), ('TRK1', 'AusPost'))
        res = self.save(('tracking', 'TRK2'))
        self.assertEqual(res.data['orders'][0]['tracking']['current'][0]['tracking_number'], 'TRK2')
        self.assertEqual(OrderTracking.objects.filter(order=self.order).count(), 2)  # TRK1 kept as history
        self.assertEqual(len(self.save(('tracking', '')).data['errors']), 1)

    def test_other_stores_orders_and_read_only_columns_are_refused(self):
        other = Store.objects.create(user=User.objects.create_user(username='o', email='o@example.com', password='pw12345678'),
                                     name='Other', region='AU', api_token='t', marketplace=self.store.marketplace)
        res = self.c.post(f'/api/v1/stores/{other.id}/orders/sheet/',
                          {'changes': [{'order_id': str(self.order.id), 'field': 'city', 'value': 'X'}]}, format='json')
        self.assertIn(res.status_code, (403, 404))
        res = self.save(('total', '1'), ('status', 'paid'))
        self.assertEqual(res.data['saved'], 0)
        self.assertEqual(len(res.data['errors']), 2)
        self.order.refresh_from_db()
        self.assertEqual(self.order.edits_json, {})
