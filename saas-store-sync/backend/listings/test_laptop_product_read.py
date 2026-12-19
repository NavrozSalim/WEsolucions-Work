"""Auto Purchasing: a vendor page the scraper could not read is opened on the order laptop instead."""
import hashlib
import io
import shutil
import tempfile
from datetime import timedelta
from unittest import mock

import openpyxl
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import IngestToken, ProductMapping
from listings.auto_purchase_check import run_purchase_checks
from listings.auto_purchase_jobs import clear_stuck_read_jobs
from listings.models import Environment, MarketplaceOrder, OrderPurchaseCheck, OrderStatus
from marketplace.models import Marketplace
from products.models import Product
from stores.models import AutoOrderRun, PurchaseAccount, Store, StoreVendorPriceSettings
from vendor.models import Vendor

User = get_user_model()
_MEDIA = tempfile.mkdtemp(prefix='lpr-test-')
LIVE = 'listings.auto_purchase_check._live_price_stock'
NEXT = '/api/v1/ingest/order-bot/next-job/'
KINDS = {'kinds': 'run,fetch_orders,purchase,lookup_order,read_product'}
BLOCKED = {'error_code': 'blocked', 'error_message': 'Pardon our interruption', 'source': 'live'}
NEXT_ROUND = 'listings.auto_purchase_check._queue_next_round'


def result_xlsx(rows):
    cols = ['order_id', 'sku', 'buy_qty', 'vendor', 'vendor_url', 'stock_seen', 'status', 'vendor_order_number',
            'error', 'screenshot', 'delivery_date', 'delivery_days', 'delivery_fee', 'delivery_text',
            'checkout_total', 'vendor_price']
    wb = openpyxl.Workbook()
    wb.active.append(cols)
    for r in rows:
        wb.active.append([r.get(c, '') for c in cols])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def sheet(content: bytes):
    rows = list(openpyxl.load_workbook(io.BytesIO(content)).worksheets[0].iter_rows(values_only=True))
    return [dict(zip(rows[0], r)) for r in rows[1:]]


@override_settings(MEDIA_ROOT=_MEDIA, AUTO_ORDER_BOT_RUNNER='laptop', DEBUG=True,
                   ENCRYPTION_KEY=Fernet.generate_key().decode())
class LaptopProductReadTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        self.user = User.objects.create_user(username='lpr', email='lpr@example.com', password='pw12345678')
        self.kogan = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})[0]
        self.amazon = Vendor.objects.get_or_create(code='amazonau', defaults={'name': 'AmazonAU'})[0]
        self.store = Store.objects.create(
            user=self.user, name='Kogan-TFS', region='AU', api_token='t', marketplace=self.kogan,
            auto_buy_vendor='amazon_au',
        )
        StoreVendorPriceSettings.objects.create(store=self.store, vendor=self.amazon,
                                                marketplace_fees_percentage='15')
        PurchaseAccount.objects.create(user=self.user, name='au-amazon', vendor='amazon_au', region='AU',
                                       chrome_profile='P1')
        raw = 'laptop-1-' + 'z' * 30
        self.token = IngestToken.objects.create(
            label='laptop-1', token_hash=hashlib.sha256(raw.encode()).hexdigest(), token_prefix=raw[:8],
            scopes=['order-bot'], created_by=self.user, last_used_at=timezone.now(),
        )
        self.poll(['AU'])
        self.laptop = APIClient()
        self.laptop.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        sleeper = mock.patch('listings.auto_purchase_check.time.sleep')
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def poll(self, regions, kinds=KINDS['kinds'], ago=timedelta(0)):
        """The laptop asked for a job (as its agent does every few seconds)."""
        self.token.last_used_at = timezone.now() - ago
        self.token.last_poll = {'order': {'at': (timezone.now() - ago).isoformat(), 'kinds': kinds.split(','),
                                          'regions': regions}}
        self.token.save()

    def order(self, key='ORD1', skus=('TFS-KAZ-1-New',), price_cents=3848):
        lines = []
        for i, sku in enumerate(skus):
            product = Product.objects.create(vendor=self.amazon, vendor_sku=f'B0TEST000{i}', owner=self.user,
                                             vendor_url=f'https://www.amazon.com.au/dp/B0TEST000{i}')
            ProductMapping.objects.create(store=self.store, product=product, marketplace_child_sku=sku,
                                          is_active=True)
            lines.append({'sku': sku, 'title': sku, 'quantity': 1, 'priceCents': price_cents})
        return MarketplaceOrder.objects.create(
            store=self.store, user=self.user, external_order_key=key, invoice_number=key,
            environment=Environment.PRODUCTION, status=OrderStatus.PAID, line_items_json=lines,
            customer_info_json={'name': 'Jo Buyer', 'shippingAddress': {
                'line1': '1 Test St', 'city': 'Taree', 'state': 'NSW', 'postcode': '2430', 'country': 'AU'}},
            raw_response_json={'source': 'order_file', 'fileFormat': 'kogan'},
        )

    def check_with_blocked_scraper(self, order):
        with mock.patch(LIVE, return_value=dict(BLOCKED)), mock.patch(NEXT_ROUND) as next_round:
            counts = run_purchase_checks(str(self.store.id), [str(order.id)], retry_round=0)
        return counts, next_round

    def finish(self, job, rows, code=0):
        data = {'exit_code': code, 'stdout': '', 'remaining': SimpleUploadedFile('kogan-remaining.xlsx', result_xlsx(rows))}
        return self.laptop.post(job['complete_url'], data, format='multipart')

    # ------------------------------------------------------------------ hand-over

    def test_refused_page_goes_to_the_laptop_instead_of_another_scraper_round(self):
        order = self.order()
        counts, next_round = self.check_with_blocked_scraper(order)
        self.assertEqual(counts['laptop'], 1)
        next_round.assert_not_called()
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'checking')
        self.assertIn('order laptop', check.reasons[0])
        run = AutoOrderRun.objects.get(kind='read_product')
        self.assertEqual((run.status, run.marketplace_order_id, run.account_name, run.place),
                         ('pending', order.id, 'au-amazon', False))

    def test_laptop_reads_the_page_and_the_order_is_decided(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        job = self.laptop.get(NEXT, KINDS).data
        self.assertEqual((job['kind'], job['account'], job['place']), ('read_product', 'au-amazon', False))

        orders = sheet(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        self.assertEqual([(r['OrderID'], r['ProductCode'], r['DeliveryPostCode']) for r in orders],
                         [('ORD1', 'TFS-KAZ-1-New', '2430')])
        mapping = sheet(b''.join(self.laptop.get(job['files']['mapping']).streaming_content))
        self.assertEqual([(r['SKU'], r['Vendor'], r['Vendor URL'], r['Vendor SKU']) for r in mapping],
                         [('TFS-KAZ-1-New', 'amazon_au', 'https://www.amazon.com.au/dp/B0TEST0000', 'B0TEST0000')])
        self.assertEqual(self.laptop.get(job['files']['accounts']).status_code, 200)

        done = self.finish(job, [{'order_id': 'ORD1', 'sku': 'TFS-KAZ-1-New', 'buy_qty': 1, 'stock_seen': 5,
                                  'status': 'product_read', 'vendor_price': 20.99}])
        self.assertEqual(done.status_code, 200, done.data)
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'buyable')
        self.assertEqual(check.reasons, [])
        ln = check.lines_json[0]
        self.assertEqual((ln['vendor_price_cents'], ln['vendor_stock'], ln['price_source'], ln['result']),
                         (2099, 5, 'laptop', 'ok'))
        self.assertEqual((check.total_sale_cents, check.fee_cents, check.cost_cents, check.earning_cents),
                         (3848, 577, 2099, 1172))
        self.assertIsNotNone(check.checked_at)

    def test_laptop_price_that_makes_a_loss_blocks_the_order(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        job = self.laptop.get(NEXT, KINDS).data
        self.finish(job, [{'order_id': 'ORD1', 'sku': 'TFS-KAZ-1-New', 'buy_qty': 1, 'stock_seen': 5,
                           'status': 'product_read', 'vendor_price': 45.00}])
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'blocked')
        self.assertTrue(check.reasons[0].startswith('Loss:'))

    def test_laptop_reports_no_stock(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        job = self.laptop.get(NEXT, KINDS).data
        self.finish(job, [{'order_id': 'ORD1', 'sku': 'TFS-KAZ-1-New', 'buy_qty': 1, 'stock_seen': 0,
                           'status': 'product_read', 'vendor_price': 20.99}])
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual((check.status, check.lines_json[0]['result']), ('blocked', 'out_of_stock'))

    def test_laptop_could_not_read_the_page_either(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        job = self.laptop.get(NEXT, KINDS).data
        self.finish(job, [{'order_id': 'ORD1', 'sku': 'TFS-KAZ-1-New', 'buy_qty': 1, 'status': 'product_read',
                           'error': 'price not readable on the product page'}])
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'blocked')
        self.assertIn('Scrape failed', check.reasons[0])
        self.assertIn('price not readable', check.reasons[0])

    def test_lines_the_scraper_read_keep_their_reading_and_only_the_failed_one_goes_to_the_laptop(self):
        order = self.order(skus=('SKU-A', 'SKU-B'), price_cents=3000)

        def scrape(url, store, vendor_code, session):
            if url.endswith('B0TEST0000'):
                return {'price': __import__('decimal').Decimal('10.00'), 'inventory': 9, 'source': 'live'}
            return dict(BLOCKED)

        with mock.patch(LIVE, side_effect=scrape), mock.patch(NEXT_ROUND):
            run_purchase_checks(str(self.store.id), [str(order.id)], retry_round=0)
        job = self.laptop.get(NEXT, KINDS).data
        orders = sheet(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        self.assertEqual([r['ProductCode'] for r in orders], ['SKU-B'])
        self.finish(job, [{'order_id': 'ORD1', 'sku': 'SKU-B', 'buy_qty': 1, 'stock_seen': 4,
                           'status': 'product_read', 'vendor_price': 12.00}])
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'buyable')
        self.assertEqual([(ln['price_source'], ln['vendor_price_cents']) for ln in check.lines_json],
                         [('live', 1000), ('laptop', 1200)])
        self.assertEqual(check.cost_cents, 2200)

    # ------------------------------------------------------------------ no hand-over

    def test_no_laptop_online_keeps_the_scraper_retry_rounds(self):
        self.poll(['AU'], ago=timedelta(minutes=10))
        order = self.order()
        counts, next_round = self.check_with_blocked_scraper(order)
        self.assertEqual(counts['retry'], 1)
        next_round.assert_called_once()
        self.assertFalse(AutoOrderRun.objects.filter(kind='read_product').exists())

    def test_only_the_other_countrys_laptop_online_keeps_the_scraper_retry_rounds(self):
        self.poll(['USA'])  # the US laptop is on; this is an AU store
        order = self.order()
        counts, next_round = self.check_with_blocked_scraper(order)
        self.assertEqual(counts['retry'], 1)
        next_round.assert_called_once()
        self.assertFalse(AutoOrderRun.objects.filter(kind='read_product').exists())

    def test_laptop_without_regions_takes_every_country(self):
        self.poll([])
        counts, _ = self.check_with_blocked_scraper(self.order())
        self.assertEqual(counts['laptop'], 1)

    def test_older_agent_that_does_not_read_pages_is_not_counted(self):
        self.poll(['AU'], kinds='run,fetch_orders,purchase,lookup_order')
        counts, _ = self.check_with_blocked_scraper(self.order())
        self.assertEqual(counts['retry'], 1)

    def test_token_of_another_owner_is_not_counted(self):
        other = User.objects.create_user(username='other', email='other@example.com', password='pw12345678')
        self.token.created_by = other
        self.token.save()
        counts, _ = self.check_with_blocked_scraper(self.order())
        self.assertEqual(counts['retry'], 1)

    def test_next_job_records_the_laptops_countries(self):
        self.token.last_poll = {}
        self.token.save()
        self.laptop.get(NEXT, {**KINDS, 'regions': 'au'})
        self.token.refresh_from_db()
        poll = self.token.last_poll['order']
        self.assertEqual((poll['regions'], 'read_product' in poll['kinds']), (['AU'], True))
        counts, _ = self.check_with_blocked_scraper(self.order())
        self.assertEqual(counts['laptop'], 1)

    def test_switched_off_by_setting(self):
        order = self.order()
        with mock.patch.dict('os.environ', {'AUTO_PURCHASE_LAPTOP_FALLBACK': '0'}):
            counts, _ = self.check_with_blocked_scraper(order)
        self.assertEqual(counts['retry'], 1)
        self.assertFalse(AutoOrderRun.objects.filter(kind='read_product').exists())

    def test_a_direct_recheck_call_is_not_handed_over(self):
        from listings.auto_purchase_check import check_order

        order = self.order()
        with mock.patch(LIVE, return_value=dict(BLOCKED)):
            check = check_order(order)
        self.assertEqual(check.status, 'blocked')
        self.assertFalse(AutoOrderRun.objects.filter(kind='read_product').exists())

    # ------------------------------------------------------------------ stuck / superseded

    def test_job_no_laptop_took_is_ended_and_the_order_is_blocked(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        self.assertEqual(clear_stuck_read_jobs(), 0)
        AutoOrderRun.objects.filter(kind='read_product').update(started_at=timezone.now() - timedelta(minutes=45))
        self.assertEqual(clear_stuck_read_jobs(), 1)
        check = OrderPurchaseCheck.objects.get(order=order)
        self.assertEqual(check.status, 'blocked')
        self.assertIn('Scrape failed', check.reasons[0])
        self.assertEqual(AutoOrderRun.objects.get(kind='read_product').status, 'failed')

    def test_a_late_reading_does_not_overwrite_a_newer_check(self):
        order = self.order()
        self.check_with_blocked_scraper(order)
        job = self.laptop.get(NEXT, KINDS).data
        OrderPurchaseCheck.objects.filter(order=order).update(requested_at=timezone.now() + timedelta(seconds=5))
        self.finish(job, [{'order_id': 'ORD1', 'sku': 'TFS-KAZ-1-New', 'buy_qty': 1, 'stock_seen': 5,
                           'status': 'product_read', 'vendor_price': 20.99}])
        self.assertEqual(OrderPurchaseCheck.objects.get(order=order).status, 'checking')
