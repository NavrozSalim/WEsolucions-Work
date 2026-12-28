"""Auto Purchasing Phases 4-6: laptop Fetch, Process (buy one order), and the retired whole-file runs."""
import hashlib
import io
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

import openpyxl
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import IngestToken
from listings.auto_purchase_check import check_payload
from listings.auto_purchase_jobs import active_lookup, mark_purchased, process_all, start_order_lookup
from listings.models import Environment, MarketplaceOrder, OrderPurchaseCheck, OrderStatus
from listings.test_order_file_import import BIGW_CSV, kogan_xlsx
from listings.tasks import clear_stuck_tracking_jobs
from marketplace.models import Marketplace
from stores.models import AutoOrderRun, PurchaseAccount, Store

User = get_user_model()
_MEDIA = tempfile.mkdtemp(prefix='apj-test-')
NEXT = '/api/v1/ingest/order-bot/next-job/'
ALL_KINDS = {'kinds': 'run,fetch_orders,purchase'}
ASYNC = 'listings.tasks.check_auto_purchase_orders.apply_async'


def xlsx_rows(content: bytes):
    rows = list(openpyxl.load_workbook(io.BytesIO(content)).worksheets[0].iter_rows(values_only=True))
    return [dict(zip(rows[0], r)) for r in rows[1:]]


def result_xlsx(rows):
    cols = ['order_id', 'sku', 'buy_qty', 'vendor', 'vendor_url', 'stock_seen', 'status',
            'vendor_order_number', 'error', 'screenshot']
    cols += [k for k in ('delivery_date', 'delivery_days', 'delivery_fee', 'delivery_text', 'checkout_total',
                          'paid_with')
             if any(k in r for r in rows)]
    wb = openpyxl.Workbook()
    wb.active.append(cols)
    for r in rows:
        wb.active.append([r.get(c, '') for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@override_settings(MEDIA_ROOT=_MEDIA, AUTO_ORDER_BOT_RUNNER='laptop', DEBUG=True,
                   ENCRYPTION_KEY=Fernet.generate_key().decode())
class AutoPurchaseJobTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()  # the laptop calls of earlier tests count for the rate limit
        self.user = User.objects.create_user(username='apj', email='apj@example.com', password='pw12345678')
        self.kogan = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})[0]
        self.mydeal = Marketplace.objects.get_or_create(code='mydeal', defaults={'name': 'MyDeal'})[0]
        self.store = Store.objects.create(
            user=self.user, name='Kogan-TFS', region='AU', api_token='t', marketplace=self.kogan,
            auto_buy_vendor='amazon_au',
        )
        self.account = PurchaseAccount.objects.create(
            user=self.user, name='au-amazon', vendor='amazon_au', region='AU', chrome_profile='P1',
        )
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        raw = 'laptop-1-' + 'z' * 30
        IngestToken.objects.create(label='laptop-1', token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                   token_prefix=raw[:8], scopes=['order-bot'], created_by=self.user)
        self.laptop = APIClient()
        self.laptop.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')

    # ------------------------------------------------------------------ helpers

    def url(self, path=''):
        return f'/api/v1/stores/{self.store.id}/orders/{path}'

    def buyable_order(self, key='TJPQ6RDG', lines=None, checked_ago=timedelta(minutes=5)):
        lines = lines or [
            {'sku': 'TFS-KAZ-1-New', 'quantity': 1, 'priceCents': 5921, 'vendor_url': 'https://www.amazon.com.au/dp/B01',
             'vendor_id': 'B01', 'vendor_price_cents': 3000},
            {'sku': 'TFS-KAZ-2-New', 'quantity': 2, 'priceCents': 1649, 'vendor_url': 'https://www.amazon.com.au/dp/B02',
             'vendor_id': 'B02', 'vendor_price_cents': 800},
        ]
        order = MarketplaceOrder.objects.create(
            store=self.store, user=self.user, external_order_key=key, invoice_number=key,
            environment=Environment.PRODUCTION, status=OrderStatus.PAID,
            customer_info_json={'name': 'Jason Oakley', 'phone': '0411885304'},
            line_items_json=[{'sku': ln['sku'], 'title': ln['sku'], 'quantity': ln['quantity'],
                              'priceCents': ln['priceCents']} for ln in lines],
            raw_response_json={
                'source': 'order_file', 'fileFormat': 'kogan',
                'customer': {'name': 'Jason Oakley', 'phone': '0411885304', 'shippingAddress': {
                    'line1': '24 Marsden Terrace', 'line2': '', 'city': 'Taree', 'state': 'NSW',
                    'postcode': '2430', 'country': 'AU'}},
            },
        )
        OrderPurchaseCheck.objects.create(
            order=order, store=self.store, status='buyable', lines_json=lines,
            checked_at=timezone.now() - checked_ago, earning_cents=1000, cost_cents=4600,
        )
        return order

    def claim(self, kinds=ALL_KINDS):
        return self.laptop.get(NEXT, kinds).data

    def check(self, order):
        return OrderPurchaseCheck.objects.get(order=order)

    def complete(self, job, code=0, done=None, remaining=None, stdout=''):
        data = {'exit_code': code, 'stdout': stdout}
        if done is not None:
            data['done'] = SimpleUploadedFile('kogan-done.xlsx', result_xlsx(done))
        if remaining is not None:
            data['remaining'] = SimpleUploadedFile('kogan-remaining.xlsx', result_xlsx(remaining))
        return self.laptop.post(job['complete_url'], data, format='multipart')

    # ------------------------------------------------------------------ Fetch

    def test_fetch_queues_one_job_per_store(self):
        first = self.c.post(self.url('fetch-file/'))
        self.assertEqual(first.status_code, 202)
        again = self.c.post(self.url('fetch-file/'))
        self.assertEqual(again.status_code, 200)
        self.assertEqual(first.data['fetch']['id'], again.data['fetch']['id'])
        self.assertIn('No laptop is online', first.data['message'])
        run = AutoOrderRun.objects.get(store=self.store)
        self.assertEqual((run.kind, run.status, run.marketplace), ('fetch_orders', 'pending', 'kogan'))

    def test_old_agent_does_not_get_fetch_or_purchase_jobs(self):
        self.c.post(self.url('fetch-file/'))
        self.c.post(self.url(f'{self.buyable_order().id}/process/'))
        self.assertIsNone(self.laptop.get(NEXT).data['job_id'])
        self.assertEqual(AutoOrderRun.objects.filter(status='pending').count(), 2)

    @mock.patch(ASYNC)
    def test_fetch_round_trip_imports_and_checks(self, mock_async):
        self.c.post(self.url('fetch-file/'))
        job = self.claim()
        self.assertEqual(job['kind'], 'fetch_orders')
        self.assertNotIn('files', job)
        self.assertEqual(self.c.get(self.url('fetch-file/')).data['fetch']['status'], 'running')
        with self.captureOnCommitCallbacks(execute=True):
            up = self.laptop.post(job['upload_url'], {'file': SimpleUploadedFile('OpenOrders.xlsx', kogan_xlsx())},
                                  format='multipart')
        self.assertEqual(up.status_code, 200, up.data)
        self.assertEqual(up.data['orders'], 3)
        self.assertNotIn('order_ids', up.data)
        mock_async.assert_called_once()
        self.assertEqual(MarketplaceOrder.objects.filter(store=self.store).count(), 3)
        self.complete(job, 0, stdout=up.data['message'])
        status = self.c.get(self.url('fetch-file/')).data['fetch']
        self.assertEqual(status['status'], 'finished')
        self.assertIn('Fetched OpenOrders.xlsx', status['message'])
        self.assertIn('Checking stock and profit for 3 order(s)', status['message'])

    def test_fetch_shows_action_needed_while_bot_waits(self):
        self.c.post(self.url('fetch-file/'))
        job = self.claim()
        msg = "Sign-in needed for the BigW seller portal ('Profile 5' profile). Solve it in the bot's Chrome window"
        self.assertEqual(self.laptop.post(job['progress_url'], {'attention': msg}, format='multipart').status_code, 200)
        self.assertEqual(self.c.get(self.url('fetch-file/')).data['fetch']['attention'], msg)
        self.laptop.post(job['progress_url'], {'attention': ''}, format='multipart')  # solved
        self.assertEqual(self.c.get(self.url('fetch-file/')).data['fetch']['attention'], '')
        self.laptop.post(job['progress_url'], {'attention': msg}, format='multipart')
        self.complete(job, 1, stdout='Sign-in needed')
        self.assertEqual(self.c.get(self.url('fetch-file/')).data['fetch']['attention'], '')  # cleared when done

    def test_purchase_shows_action_needed_while_bot_waits(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.laptop.post(job['progress_url'], {'attention': 'Captcha on AMAZON AU (Default profile)'}, format='multipart')
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertEqual(listed['TJPQ6RDG']['purchase_check']['attention'], 'Captcha on AMAZON AU (Default profile)')
        self.laptop.post(job['progress_url'], {}, format='multipart')  # plain progress keeps it
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertTrue(listed['TJPQ6RDG']['purchase_check']['attention'])

    def test_fetch_upload_of_wrong_file_is_refused(self):
        self.c.post(self.url('fetch-file/'))
        job = self.claim()
        up = self.laptop.post(job['upload_url'], {'file': SimpleUploadedFile('p.csv', BIGW_CSV.encode())},
                              format='multipart')
        self.assertEqual(up.status_code, 400)
        self.assertIn('BigW orders file', up.data['error'])
        self.complete(job, 1, stdout='Upload refused: ' + up.data['error'])
        status = self.c.get(self.url('fetch-file/')).data['fetch']
        self.assertEqual(status['status'], 'failed')
        self.assertIn('could not be imported', status['message'])

    def test_fetch_needs_auto_purchase_store_and_supported_marketplace(self):
        self.store.auto_buy_vendor = ''
        self.store.save()
        self.assertEqual(self.c.post(self.url('fetch-file/')).status_code, 400)
        reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        us = Store.objects.create(user=self.user, name='R', region='USA', api_token='t', marketplace=reverb,
                                  auto_buy_vendor='amazon')
        res = self.c.post(f'/api/v1/stores/{us.id}/orders/fetch-file/')
        self.assertEqual(res.status_code, 400)
        self.assertIn('No fetch laptop is set up for R yet', res.data['detail'])
        us.marketplace = Marketplace.objects.get_or_create(code='temu', defaults={'name': 'Temu'})[0]
        us.save()
        res = self.c.post(f'/api/v1/stores/{us.id}/orders/fetch-file/')
        self.assertEqual(res.status_code, 400)
        self.assertIn('Kogan, BigW (MyDeal), Reverb and Etsy', res.data['detail'])

    # ------------------------------------------------------------------ Process

    def test_process_writes_one_order_files_with_max_price(self):
        order = self.buyable_order()
        res = self.c.post(self.url(f'{order.id}/process/'))
        self.assertEqual(res.status_code, 202, res.data)
        self.assertEqual(res.data['purchase_check']['purchase_status'], 'queued')
        job = self.claim()
        self.assertEqual((job['kind'], job['place'], job['account'], job['order_id']),
                         ('purchase', True, 'au-amazon', str(order.id)))
        self.assertEqual(self.check(order).purchase_status, 'purchasing')

        orders = xlsx_rows(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        self.assertEqual([(r['OrderID'], r['ProductCode'], r['Quantity']) for r in orders],
                         [('TJPQ6RDG', 'TFS-KAZ-1-New', 1), ('TJPQ6RDG', 'TFS-KAZ-2-New', 2)])
        self.assertEqual((orders[0]['DeliveryName'], orders[0]['DeliverySuburb'], orders[0]['DeliveryPostCode']),
                         ('Jason Oakley', 'Taree', '2430'))
        mapping = xlsx_rows(b''.join(self.laptop.get(job['files']['mapping']).streaming_content))
        self.assertEqual([(r['SKU'], r['Vendor'], r['Max Price']) for r in mapping],
                         [('TFS-KAZ-1-New', 'amazon_au', '30.00'), ('TFS-KAZ-2-New', 'amazon_au', '8.00')])
        self.assertEqual(self.laptop.get(job['files']['accounts']).status_code, 200)

    def test_lasoo_order_goes_to_the_laptop_in_kogan_layout(self):
        """A Lasoo (API) order is bought with a Kogan-layout file; a blank saved SKU takes the check's SKU."""
        lasoo = Marketplace.objects.get_or_create(code='lasoo', defaults={'name': 'Lasoo'})[0]
        self.store.marketplace = lasoo
        self.store.save()
        lines = [{'sku': 'COW-75749804-SP38881-New', 'quantity': 1, 'priceCents': 27576,
                  'vendor_url': 'http://au.costway.com/hoop.html', 'vendor_id': 'SP38881',
                  'vendor_price_cents': 16295}]
        order = self.buyable_order(key='1086968', lines=lines)
        order.line_items_json = [{'sku': '', 'title': 'Hoop', 'quantity': 1, 'priceCents': 27576}]
        order.raw_response_json = {'id': 1086968, 'lineItems': []}  # API invoice: no 'customer' blob
        order.customer_info_json = {'firstName': 'Craig', 'lastName': 'Forbes', 'phone': '0400000000',
                                    'shippingAddress': {'line1': '1 Test St', 'line2': '', 'city': 'Caloundra',
                                                        'state': 'QLD', 'postcode': '4504', 'country': 'AU'}}
        order.save()

        res = self.c.post(self.url(f'{order.id}/process/'))
        self.assertEqual(res.status_code, 202, res.data)
        job = self.claim()
        self.assertEqual((job['kind'], job['marketplace'], job['order_id']), ('purchase', 'kogan', str(order.id)))
        orders = xlsx_rows(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        self.assertEqual(
            (orders[0]['OrderID'], orders[0]['ProductCode'], orders[0]['DeliveryName'], orders[0]['DeliveryPostCode']),
            ('1086968', 'COW-75749804-SP38881-New', 'Craig Forbes', '4504'),
        )
        mapping = xlsx_rows(b''.join(self.laptop.get(job['files']['mapping']).streaming_content))
        self.assertEqual(mapping[0]['SKU'], 'COW-75749804-SP38881-New')

    def test_lasoo_store_still_cannot_fetch_a_portal_file(self):
        lasoo = Marketplace.objects.get_or_create(code='lasoo', defaults={'name': 'Lasoo'})[0]
        self.store.marketplace = lasoo
        self.store.save()
        self.assertEqual(self.c.post(self.url('fetch-file/')).status_code, 400)

    def test_purchased_result_saves_vendor_order_number(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.complete(job, 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': '249-1'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': '249-1'},
        ], remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number, c.purchase_error), ('purchased', '249-1', ''))
        self.assertIsNotNone(c.purchased_at)
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertEqual(listed['TJPQ6RDG']['purchase_check']['vendor_order_number'], '249-1')

    def test_amazon_split_order_keeps_each_items_number(self):
        """One checkout, Amazon made two orders: each line keeps its own number, the order lists both once."""
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased',
             'vendor_order_number': '503-5172413-7311817'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased',
             'vendor_order_number': '503-0595304-9777401'},
        ], remaining=[])
        c = self.check(order)
        self.assertEqual(c.vendor_order_number, '503-5172413-7311817, 503-0595304-9777401')
        self.assertEqual([ln.get('vendor_order_number') for ln in c.lines_json],
                         ['503-5172413-7311817', '503-0595304-9777401'])

    def test_split_order_not_matched_lists_each_number_once(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        both = '503-5172413-7311817, 503-0595304-9777401'
        self.complete(self.claim(), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased',
             'vendor_order_number': '503-5172413-7311817'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': both,
             'error': 'Amazon split this purchase into 2 orders; which one holds this item was not found'},
        ], remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', both))
        self.assertIn('split this purchase', c.purchase_error)

    def test_price_went_up_is_a_failed_purchase_that_can_be_retried(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.complete(job, 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'price_changed',
             'error': 'vendor price 34.00 is above the checked price 30.00'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'skipped_status'},
        ])
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('price_changed', c.purchase_error)
        self.assertIn('34.00', c.purchase_error)
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)

    # ------------------------------------------------------------------ delivery and profit at checkout

    def costed_order(self, key='TJPQ6RDG'):
        return self.buyable_order(key, lines=[
            {'sku': 'TFS-KAZ-1-New', 'quantity': 1, 'priceCents': 5921, 'vendor_url': 'https://www.amazon.com.au/dp/B01',
             'vendor_id': 'B01', 'vendor_price_cents': 3000, 'cost_cents': 3000, 'shipping_cents': 0, 'result': 'ok'},
            {'sku': 'TFS-KAZ-2-New', 'quantity': 2, 'priceCents': 1649, 'vendor_url': 'https://www.amazon.com.au/dp/B02',
             'vendor_id': 'B02', 'vendor_price_cents': 800, 'cost_cents': 1600, 'shipping_cents': 0, 'result': 'ok'},
        ])

    def test_mapping_max_total_keeps_the_order_in_profit(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        mapping = xlsx_rows(b''.join(self.laptop.get(self.claim()['files']['mapping']).streaming_content))
        # earning 10.00 shared by cost (30.00 / 16.00), less 1 cent: the order cannot go below +0.01
        self.assertEqual([(r['SKU'], r['Max Price'], r['Max Total']) for r in mapping],
                         [('TFS-KAZ-1-New', '30.00', '36.51'), ('TFS-KAZ-2-New', '8.00', '19.48')])

    def test_no_max_total_without_a_known_profit(self):
        from listings.auto_purchase_jobs import line_max_totals

        check = OrderPurchaseCheck(lines_json=[{'cost_cents': 3000}], earning_cents=-250)
        self.assertEqual(line_max_totals(check), [None])
        check.earning_cents = None
        self.assertEqual(line_max_totals(check), [None])

    def test_purchase_saves_delivery_date_and_shows_late_delivery(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': '249-1',
             'delivery_date': '2026-11-26', 'delivery_days': 7, 'delivery_fee': 0, 'delivery_text': 'Thursday 26 Nov FREE',
             'checkout_total': 30.0, 'paid_with': 'Card-1234'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': '249-1',
             'delivery_date': '2026-12-03', 'delivery_days': 14, 'delivery_fee': 0, 'delivery_text': 'Thursday 3 Dec FREE',
             'checkout_total': 16.0},
        ], remaining=[])
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'purchased')
        self.assertEqual(c.lines_json[1]['delivery_date'], '2026-12-03')
        self.assertEqual([ln.get('paid_with') for ln in c.lines_json], ['Card-1234', None])   # older bots send none
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        delivery = listed['TJPQ6RDG']['purchase_check']['delivery']
        self.assertEqual((delivery['date'], delivery['days'], delivery['late'], delivery['fee_cents']),
                         ('2026-12-03', 14, True, 0))

    def test_delivery_fee_loss_is_shown_for_review_and_can_be_forced(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'loss_after_delivery',
             'error': 'checkout total 44.99 (delivery 14.99) is above Max Total 36.51', 'delivery_date': '2026-11-24',
             'delivery_days': 5, 'delivery_fee': 14.99, 'checkout_total': 44.99},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
        ])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.status, c.earning_cents), ('failed', 'blocked', 1000 - 1499))
        self.assertTrue(c.reasons[0].startswith('Loss: earning -4.99 after the delivery fee at checkout'))
        self.assertIn('Loss after the delivery fee at checkout, not bought', c.purchase_error)
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertTrue(listed['TJPQ6RDG']['purchase_check']['can_force'])
        res = self.c.post(self.url(f'{order.id}/process/'), {'force': True}, format='json')
        self.assertEqual(res.status_code, 202, res.data)
        mapping = xlsx_rows(b''.join(self.laptop.get(self.claim()['files']['mapping']).streaming_content))
        self.assertEqual([r['Max Total'] for r in mapping], [None, None])  # forced: no profit guard

    def test_delivery_too_late_is_a_failed_purchase_with_the_reason(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'delivery_too_late',
             'error': 'not bought: earliest delivery is Mon 07 Dec 2026 (18 days); more than 15 days'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
        ])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.status), ('failed', 'buyable'))
        self.assertIn('Delivery too late, not bought', c.purchase_error)
        self.assertIn('18 days', c.purchase_error)

    def shown(self, order):
        return {o['id']: o for o in self.c.get(self.url()).data['orders']}[str(order.id)]['purchase_check']

    def force(self, order):
        """Click Force process; the message shown and the mapping the laptop gets."""
        res = self.c.post(self.url(f'{order.id}/process/'), {'force': True}, format='json')
        self.assertEqual(res.status_code, 202, res.data)
        job = self.claim()
        return res.data['message'], job, xlsx_rows(b''.join(self.laptop.get(job['files']['mapping']).streaming_content))

    def too_late(self, order, job):
        self.complete(job, 0, done=[], remaining=[
            {'order_id': order.invoice_number, 'sku': sku, 'status': 'delivery_too_late',
             'error': 'not bought: earliest delivery is Thu 31 Dec 2026 (8 days); more than 7 days'}
            for sku in ('TFS-KAZ-1-New', 'TFS-KAZ-2-New')])

    def test_a_late_delivery_can_be_forced_and_keeps_the_profit_limit(self):
        order = self.costed_order()
        self.assertEqual(self.shown(order)['force_reasons'], [])
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.assertFalse(self.shown(order)['can_force'])   # being bought
        self.assertNotIn('Late Delivery OK', xlsx_rows(
            b''.join(self.laptop.get(job['files']['mapping']).streaming_content))[0])
        self.too_late(order, job)
        shown = self.shown(order)
        self.assertEqual((shown['can_force'], shown['force_reasons'], shown['forced_late']), (True, ['late'], False))

        message, job, mapping = self.force(order)
        self.assertIn('(late delivery accepted)', message)
        self.assertEqual([(r['Late Delivery OK'], r['Max Price'], r['Max Total']) for r in mapping],
                         [('yes', '30.00', '36.51'), ('yes', '8.00', '19.48')])
        c = self.check(order)
        self.assertIsNotNone(c.forced_at)
        self.assertIsNone(c.forced_loss_cents)
        self.assertTrue(self.shown(order)['forced_late'])

        # The delivery fee now makes a loss: the bot stops again, and Force accepts both.
        self.complete(job, 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'loss_after_delivery', 'error': 'above Max Total',
             'delivery_date': '2026-12-31', 'delivery_days': 8, 'delivery_fee': 14.99, 'checkout_total': 44.99}])
        self.assertEqual(self.shown(order)['force_reasons'], ['loss', 'late'])
        message, _, mapping = self.force(order)
        self.assertIn('(forced at a loss, late delivery accepted)', message)
        self.assertEqual([(r['Late Delivery OK'], r['Max Total']) for r in mapping], [('yes', None)] * 2)

    def test_an_order_that_failed_late_before_can_be_forced_also_after_a_recheck(self):
        order = self.costed_order()
        OrderPurchaseCheck.objects.filter(order=order).update(
            purchase_status='failed', purchase_error='IS-4420: Delivery too late, not bought (not bought: 8 days)')
        self.assertEqual(self.shown(order)['force_reasons'], ['late'])
        OrderPurchaseCheck.objects.filter(order=order).update(status='checking')
        self.assertEqual(self.shown(order)['force_reasons'], [])

    def test_process_after_a_force_does_not_accept_late_again(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.too_late(order, self.claim())
        self.force(order)
        run = AutoOrderRun.objects.order_by('-started_at').first()
        self.c.post(self.url(f'{order.id}/stop/'))
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)
        self.assertIsNone(self.check(order).forced_at)
        self.assertFalse(self.shown(order)['forced_late'])
        self.assertNotEqual(self.check(order).purchase_run_id, run.id)

    def test_other_failures_cannot_be_forced(self):
        order = self.costed_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'out_of_stock', 'error': 'need 1'}])
        self.assertEqual(self.shown(order)['force_reasons'], [])
        OrderPurchaseCheck.objects.filter(order=order).update(
            status='blocked', reasons=['Out of stock: X'], purchase_error='X: Delivery too late, not bought')
        self.assertEqual(self.shown(order)['force_reasons'], [])
        res = self.c.post(self.url(f'{order.id}/process/'), {'force': True}, format='json')
        self.assertEqual(res.status_code, 409)
        self.assertIn('a loss or a late delivery', res.data['detail'])

    def test_partly_bought_order_is_locked(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.complete(job, 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': '249-9'},
        ], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'out_of_stock', 'error': 'need 2'},
        ])
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'purchased')
        self.assertIn('Only some items were bought', c.purchase_error)
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 409)

    def test_crashed_job_marks_purchase_failed(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 3, stdout='Chrome did not open debug port 9222')
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('Chrome did not open', c.purchase_error)

    def test_line_the_bot_never_finished_says_so_with_its_log(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 1, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': ''},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
        ], stdout='order TJPQ6RDG sku TFS-KAZ-1-New\nTargetClosedError: Target page has been closed')
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('stopped before finishing', c.purchase_error)
        self.assertIn('Target page has been closed', c.purchase_error)

    def test_chrome_start_failure_shows_the_bots_one_line_reason(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 3, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': ''},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
        ], stdout='order TJPQ6RDG sku TFS-KAZ-1-New\n'
                  '2026-12-15 STOPPED: Chrome did not start: could not start Chrome on profile P (Error: closed). '
                  '2 Chrome process(es) are already open on this profile.\n'
                  '2026-12-15 15:28:33,467 run finished, exit code 3')
        err = self.check(order).purchase_error
        self.assertIn('Chrome did not start', err)
        self.assertIn('2 Chrome process(es) are already open', err)
        self.assertNotIn('run finished', err)

    def test_stop_before_the_laptop_starts(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        res = self.c.post(self.url(f'{order.id}/stop/'))
        self.assertEqual(res.status_code, 200)
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('Stopped by you', c.purchase_error)
        self.assertIn('not started', c.purchase_error)
        self.assertEqual(AutoOrderRun.objects.get(id=c.purchase_run_id).status, 'cancelled')
        self.assertFalse(self.claim().get('job_id'))  # the laptop does not get the stopped job
        # it can be processed again
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)

    def test_stop_while_buying_then_laptop_reports_nothing_bought(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.assertEqual(self.c.post(self.url(f'{order.id}/stop/')).status_code, 200)
        self.assertIn('being stopped', self.check(order).purchase_error)
        self.complete(job, 1, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': ''},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
        ], stdout='terminated')
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertTrue(c.purchase_error.startswith('Stopped by you'))
        self.assertIn('Bot:', c.purchase_error)

    def test_stop_after_it_already_paid_keeps_it_purchased(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.c.post(self.url(f'{order.id}/stop/'))
        self.complete(job, 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': '249-7'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': '249-7'},
        ], remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', '249-7'))
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 409)

    def test_type_vendor_order_number_on_unread_order(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': 'UNREAD',
             'error': 'order placed but number not read; check the vendor account'},
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': 'UNREAD',
             'error': 'order placed but number not read; check the vendor account'},
        ], remaining=[])
        self.assertEqual(self.check(order).vendor_order_number, 'UNREAD')
        res = self.c.post(self.url(f'{order.id}/vendor-order-number/'), {'vendor_order_number': ' 503-7159982-8255043 '},
                          format='json')
        self.assertEqual(res.status_code, 200)
        c = self.check(order)
        self.assertEqual((c.vendor_order_number, c.purchase_status), ('503-7159982-8255043', 'purchased'))
        self.assertNotIn('not read', c.purchase_error)
        self.assertEqual(res.data['purchase_check']['vendor_order_number'], '503-7159982-8255043')
        blank = self.c.post(self.url(f'{order.id}/vendor-order-number/'), {'vendor_order_number': ' '}, format='json')
        self.assertEqual(blank.status_code, 400)

    def test_vendor_order_number_only_on_purchased_orders(self):
        order = self.buyable_order()
        res = self.c.post(self.url(f'{order.id}/vendor-order-number/'), {'vendor_order_number': '1'}, format='json')
        self.assertEqual(res.status_code, 409)

    LOOKUP = {'kinds': 'run,fetch_orders,purchase,lookup_order'}

    def _bought_unread(self, order=None):
        order = order or self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': s, 'status': 'purchased', 'vendor_order_number': 'UNREAD',
             'error': 'order placed but number not read; check the vendor account'}
            for s in ('TFS-KAZ-1-New', 'TFS-KAZ-2-New')], remaining=[])
        return order

    def test_recheck_order_id_finds_number(self):
        order = self._bought_unread()
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertTrue(listed['TJPQ6RDG']['purchase_check']['can_recheck_order_id'])
        res = self.c.post(self.url(f'{order.id}/recheck-order-id/'))
        self.assertEqual(res.status_code, 202)
        self.assertTrue(res.data['purchase_check']['order_id_lookup_pending'])
        self.assertEqual(self.c.post(self.url(f'{order.id}/recheck-order-id/')).status_code, 409)  # already sent
        self.assertFalse(self.claim().get('job_id'))  # an old laptop agent does not get it
        job = self.claim(self.LOOKUP)
        self.assertEqual(job['kind'], 'lookup_order')
        self.assertEqual(self.laptop.get(job['files']['orders']).status_code, 200)
        self.complete(job, 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': s, 'status': 'order_found', 'vendor_order_number': '503-7159982-8255043'}
            for s in ('TFS-KAZ-1-New', 'TFS-KAZ-2-New')], remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', '503-7159982-8255043'))
        self.assertNotIn('not read', c.purchase_error)
        self.assertIn('found 503-7159982-8255043', c.purchase_error)
        listed = {o['invoice_number']: o for o in self.c.get(self.url()).data['orders']}
        self.assertFalse(listed['TJPQ6RDG']['purchase_check']['can_recheck_order_id'])

    def test_recheck_order_id_on_stopped_order_that_was_placed(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.c.post(self.url(f'{order.id}/stop/'))
        self.complete(job, 1, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': s, 'status': ''} for s in ('TFS-KAZ-1-New', 'TFS-KAZ-2-New')])
        self.assertEqual(self.check(order).purchase_status, 'failed')
        self.assertEqual(self.c.post(self.url(f'{order.id}/recheck-order-id/')).status_code, 202)
        self.complete(self.claim(self.LOOKUP), 0, done=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'order_found', 'vendor_order_number': '503-1'},
        ], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'order_not_found', 'error': 'no match'}])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', '503-1'))
        self.assertIn('placed before it was stopped', c.purchase_error)
        self.assertNotIn('Stopped by you', c.purchase_error)

    def test_recheck_order_id_not_found_keeps_status(self):
        order = self._bought_unread()
        self.c.post(self.url(f'{order.id}/recheck-order-id/'))
        self.complete(self.claim(self.LOOKUP), 0, done=[], remaining=[
            {'order_id': 'TJPQ6RDG', 'sku': s, 'status': 'order_not_found',
             'error': "no matching order (product title and customer name) in the vendor's order list"}
            for s in ('TFS-KAZ-1-New', 'TFS-KAZ-2-New')])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', 'UNREAD'))
        self.assertIn('Order ID recheck: not found', c.purchase_error)
        self.assertEqual(self.c.post(self.url(f'{order.id}/recheck-order-id/')).status_code, 202)  # can try again

    def test_recheck_order_id_refused_when_not_needed(self):
        order = self.buyable_order()
        self.assertEqual(self.c.post(self.url(f'{order.id}/recheck-order-id/')).status_code, 409)  # never processed
        order = self._bought_unread(order)
        self.c.post(self.url(f'{order.id}/vendor-order-number/'), {'vendor_order_number': '503-9'}, format='json')
        self.assertEqual(self.c.post(self.url(f'{order.id}/recheck-order-id/')).status_code, 409)  # has a number

    def test_stop_refused_when_not_buying(self):
        order = self.buyable_order()
        self.assertEqual(self.c.post(self.url(f'{order.id}/stop/')).status_code, 409)

    def test_order_cannot_be_sent_to_buy_twice(self):
        order = self.buyable_order()
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)
        second = self.c.post(self.url(f'{order.id}/process/'))
        self.assertEqual(second.status_code, 409)
        self.assertEqual(AutoOrderRun.objects.filter(kind='purchase').count(), 1)

    @mock.patch(ASYNC)
    def test_recheck_skips_orders_being_bought(self, mock_async):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        with self.captureOnCommitCallbacks(execute=True):
            res = self.c.post(self.url('purchase-check/'))
        self.assertEqual(res.data['queued'], 0)
        mock_async.assert_not_called()
        self.assertEqual(self.check(order).status, 'buyable')

    def test_process_refuses_blocked_stale_or_no_account(self):
        blocked = self.buyable_order(key='B1')
        OrderPurchaseCheck.objects.filter(order=blocked).update(status='blocked')
        self.assertEqual(self.c.post(self.url(f'{blocked.id}/process/')).status_code, 409)

        stale = self.buyable_order(key='S1', checked_ago=timedelta(hours=3))
        res = self.c.post(self.url(f'{stale.id}/process/'))
        self.assertEqual(res.status_code, 409)
        self.assertIn('Recheck', res.data['detail'])

        never = MarketplaceOrder.objects.create(store=self.store, user=self.user, external_order_key='N1',
                                                environment=Environment.PRODUCTION, line_items_json=[])
        self.assertEqual(self.c.post(self.url(f'{never.id}/process/')).status_code, 409)

        self.account.delete()
        res = self.c.post(self.url(f'{self.buyable_order(key="A1").id}/process/'))
        self.assertEqual(res.status_code, 400)
        self.assertIn('purchase account for Amazon AU', res.data['detail'])
        self.assertFalse(AutoOrderRun.objects.filter(kind='purchase').exists())

    def test_stale_purchase_job_warns_before_buying_again(self):
        from stores import auto_order_bot as bot

        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        AutoOrderRun.objects.filter(kind='purchase').update(started_at=timezone.now() - timedelta(hours=13))
        bot.expire_stale(AutoOrderRun.objects.filter(store=self.store))
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('Check the vendor account', c.purchase_error)

    BOUGHT = [
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'purchased', 'vendor_order_number': '249-7'},
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'purchased', 'vendor_order_number': '249-7'},
    ]
    NOTHING = [
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': ''},
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': ''},
    ]

    def silent_purchase(self, minutes=31):
        """An order the laptop took and then went silent on, after the 5-minute task."""
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        job = self.claim()
        self.silence(minutes)
        return order, job

    def silence(self, minutes=31):
        AutoOrderRun.objects.filter(status='running').update(last_seen_at=timezone.now() - timedelta(minutes=minutes))
        clear_stuck_tracking_jobs()

    def test_silent_laptop_frees_the_order_with_a_warning(self):
        order, job = self.silent_purchase(minutes=29)
        self.assertEqual(self.check(order).purchase_status, 'purchasing')  # not silent for long enough
        self.silence()
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertIn('It may be paid already: check the vendor account', c.purchase_error)
        self.assertEqual(self.laptop.get(job['status_url']).data['status'], 'cancelled')  # a laptop that is back stops

    def test_order_waiting_for_a_laptop_or_a_reporting_laptop_is_left_alone(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        AutoOrderRun.objects.update(started_at=timezone.now() - timedelta(days=2))
        clear_stuck_tracking_jobs()
        self.assertEqual(self.check(order).purchase_status, 'queued')
        job = self.claim()
        AutoOrderRun.objects.update(claimed_at=timezone.now() - timedelta(hours=5), last_seen_at=timezone.now() - timedelta(hours=5))
        self.laptop.get(job['status_url'])  # waits for a sign-in for hours, but reports
        clear_stuck_tracking_jobs()
        self.assertEqual(self.check(order).purchase_status, 'purchasing')

    def test_silent_order_is_only_bought_again_with_its_own_process_button(self):
        order, _ = self.silent_purchase()
        other = self.buyable_order(key='OTHER1')
        OrderPurchaseCheck.objects.filter(order=order).update(checked_at=timezone.now())  # Fetch checks it again
        for only in (None, [str(order.id)]):
            result = process_all(self.store, self.user, order_ids=only)
            self.assertEqual(result['queued'], 0 if only else 1, result)
            self.assertIn('check the vendor account, then click Process on the order: TJPQ6RDG', result['message'])
        self.assertEqual((self.check(order).purchase_status, self.check(other).purchase_status), ('failed', 'queued'))
        self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)

    # The bot's log as it prints it: one order up to the checkout, then what each case adds.
    LOG = ('2026-12-25 13:00:01,100 kogan run: 2 lines, account au-amazon (amazon_au), PLACE\n'
           '2026-12-25 13:00:01,200     start Chrome: au-amazon\n'
           '2026-12-25 13:00:09,200     clear cart (prev 8.0s, total 8s)\n'
           '2026-12-25 13:00:40,200     checkout: read Order Total (prev 31.0s, total 39s)\n')
    PAY = '2026-12-25 13:00:44,900     place order (prev 4.7s, total 44s)\n'
    TIMEOUT = "2026-12-25 13:01:15,000     FAILED at step 'place order': TimeoutError: Timeout 30000ms exceeded\n"
    UNPAID = "2026-12-25 13:01:15,000     FAILED at step 'place order': VendorError: PayPal did not open; nothing paid; buttons: Pay\n"
    FAILED_ROWS = [
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-1-New', 'status': 'failed', 'error': 'it stopped'},
        {'order_id': 'TJPQ6RDG', 'sku': 'TFS-KAZ-2-New', 'status': 'failed', 'error': 'it stopped'},
    ]

    def test_process_all_leaves_out_orders_that_may_be_paid(self):
        nothing, failed = self.NOTHING, self.FAILED_ROWS
        cases = [  # name, Stop clicked, the bot's log, its rows, may be paid
            ('stopped at Place order', True, self.LOG + self.PAY, nothing, True),
            ('stopped before Place order', True, self.LOG, nothing, False),
            ('stopped, no log', True, 'terminated', nothing, True),
            ('crashed at Place order', False, self.LOG + self.PAY, nothing, True),
            ('error after the click on Place order', False, self.LOG + self.PAY + self.TIMEOUT, failed, True),
            ('payment refused, the bot says nothing paid', False, self.LOG + self.PAY + self.UNPAID, failed, False),
            ('two items, the first may be paid', False, self.LOG + self.PAY + self.TIMEOUT + self.PAY + self.UNPAID, failed, True),
            ('crashed before Place order', False, self.LOG, nothing, False),
            ('crashed, no log', False, 'closed', nothing, True),
            ('no rows at all', False, '', [], True),
            ('Chrome did not start', False, self.LOG[:140] + 'STOPPED: Chrome did not start', nothing, False),
            ('laptop off its VPN', False, 'Public IP is wrong. Nothing was bought or fetched.', [], False),
            ('too late', False, self.LOG, [{**r, 'status': 'delivery_too_late'} for r in failed], False),
        ]
        for name, stop, log, rows, may_be_paid in cases:
            with self.subTest(name):
                cache.clear()
                AutoOrderRun.objects.all().delete()
                MarketplaceOrder.objects.all().delete()
                order = self.buyable_order()
                self.c.post(self.url(f'{order.id}/process/'))
                job = self.claim()
                if stop:
                    self.c.post(self.url(f'{order.id}/stop/'))
                    self.assertEqual(process_all(self.store, self.user)['queued'], 0)  # the laptop has not answered yet
                self.complete(job, 1, done=[], remaining=rows, stdout=log)
                c = self.check(order)
                self.assertEqual('It may be paid already' in c.purchase_error, may_be_paid, c.purchase_error)
                self.assertEqual(c.purchase_error.startswith('Stopped by you'), stop)
                self.assertEqual(check_payload(c)['may_be_paid'], may_be_paid)
                OrderPurchaseCheck.objects.filter(order=order).update(checked_at=timezone.now())  # Fetch checks it again
                self.assertEqual(process_all(self.store, self.user)['queued'], 0 if may_be_paid else 1)
                if may_be_paid:
                    self.assertEqual(self.c.post(self.url(f'{order.id}/process/')).status_code, 202)

    def test_order_id_recheck_keeps_or_ends_the_paid_warning(self):
        order = self.buyable_order()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(self.claim(), 1, done=[], remaining=self.NOTHING, stdout=self.LOG + self.PAY)
        for rows, queued, status in (([], 0, 'failed'), ([{**r, 'status': 'order_found'} for r in self.BOUGHT], 0, 'purchased')):
            start_order_lookup(order, self.user)
            self.complete(self.claim({'kinds': 'lookup_order'}), 0, done=rows, remaining=[])
            self.assertEqual(process_all(self.store, self.user)['queued'], queued)
            c = self.check(order)
            self.assertEqual((c.purchase_status, 'It may be paid already' in c.purchase_error), (status, status == 'failed'))

    def test_laptop_that_comes_back_still_reports_what_it_did(self):
        order, job = self.silent_purchase()
        self.complete(job, 1, done=[], remaining=self.NOTHING, stdout='terminated')
        c = self.check(order)
        self.assertEqual(c.purchase_status, 'failed')
        self.assertTrue(c.purchase_error.startswith('The laptop stopped reporting'))
        self.assertIn('Bot:', c.purchase_error)
        self.complete(job, 0, done=self.BOUGHT, remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number, c.purchase_error), ('purchased', '249-7', ''))

    def test_late_result_stops_a_second_purchase_that_has_not_started(self):
        order, job = self.silent_purchase()
        self.c.post(self.url(f'{order.id}/process/'))
        second = self.check(order).purchase_run_id
        self.complete(job, 0, done=self.BOUGHT, remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', '249-7'))
        self.assertEqual(AutoOrderRun.objects.get(id=second).status, 'cancelled')
        self.assertFalse(self.claim().get('job_id'))

    def test_late_result_without_a_purchase_leaves_the_second_one_waiting(self):
        order, job = self.silent_purchase()
        self.c.post(self.url(f'{order.id}/process/'))
        self.complete(job, 1, done=[], remaining=self.NOTHING)
        self.assertEqual(self.check(order).purchase_status, 'queued')
        self.assertTrue(self.claim().get('job_id'))

    def test_late_result_does_not_undo_an_order_marked_purchased_by_hand(self):
        order, job = self.silent_purchase()
        mark_purchased(order, self.user, '111-2')
        self.complete(job, 1, done=[], remaining=self.NOTHING)
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number, c.purchase_error), ('purchased', '111-2', ''))
        self.complete(job, 0, done=self.BOUGHT, remaining=[])
        c = self.check(order)
        self.assertEqual((c.purchase_status, c.vendor_order_number), ('purchased', '111-2'))
        self.assertIn('bought this order too: 249-7', c.purchase_error)

    def test_silent_fetch_and_order_id_lookup_can_be_clicked_again(self):
        self.c.post(self.url('fetch-file/'))
        self.assertTrue(self.claim().get('job_id'))
        self.assertEqual(self.c.post(self.url('fetch-file/')).status_code, 200)  # still busy: no second job
        self.silence()
        self.assertEqual(self.c.post(self.url('fetch-file/')).status_code, 202)
        AutoOrderRun.objects.all().delete()
        order, _ = self.silent_purchase()
        start_order_lookup(order, self.user)
        self.assertTrue(self.claim({'kinds': 'lookup_order'}).get('job_id'))
        self.silence()
        self.assertIsNone(active_lookup(order.id))
        self.assertTrue(self.check(order).purchase_error.startswith('The laptop stopped reporting'))  # warning kept

    def test_bigw_order_file_layout(self):
        store = Store.objects.create(user=self.user, name='BW', region='AU', api_token='t', marketplace=self.mydeal,
                                     auto_buy_vendor='amazon_au')
        self.store = store
        order = self.buyable_order(key='1023584140')
        MarketplaceOrder.objects.filter(id=order.id).update(store=store)
        OrderPurchaseCheck.objects.filter(order=order).update(store=store)
        res = self.c.post(f'/api/v1/stores/{store.id}/orders/{order.id}/process/')
        self.assertEqual(res.status_code, 202, res.data)
        job = self.claim()
        self.assertEqual(job['marketplace'], 'bigw')
        rows = xlsx_rows(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        self.assertEqual((rows[0]['Order No'], rows[0]['Status'], rows[0]['Suburb']), ('1023584140', 'Purchased', 'Taree'))

    # ------------------------------------------------------------------ Phase 6

    def test_whole_file_runs_are_retired(self):
        res = self.c.post(f'/api/v1/stores/{self.store.id}/auto-order-bot/runs/', {'account': 'au-amazon'})
        self.assertEqual(res.status_code, 410)
        self.assertIn('Orders page', res.data['detail'])
        up = self.c.post(f'/api/v1/stores/{self.store.id}/auto-order-bot/files/orders/',
                         {'file': SimpleUploadedFile('o.xlsx', kogan_xlsx())}, format='multipart')
        self.assertEqual(up.status_code, 410)
        info = self.c.get(f'/api/v1/stores/{self.store.id}/auto-order-bot/').data
        self.assertEqual((info['legacy_runs'], info['auto_buy_vendor'], info['auto_buy_label']),
                         (False, 'amazon_au', 'Amazon AU'))

    def test_bot_page_lists_laptop_jobs(self):
        self.c.post(self.url('fetch-file/'))
        runs = self.c.get(f'/api/v1/stores/{self.store.id}/auto-order-bot/runs/').data['runs']
        self.assertEqual(runs[0]['kind'], 'fetch_orders')
