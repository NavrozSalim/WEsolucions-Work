"""US Auto Purchasing: Reverb and Etsy order files, today's upload, and Process in the Reverb layout.

Customers here are made up; the columns are the marketplaces' own export columns.
"""
import hashlib
import shutil
import tempfile
from datetime import timedelta

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import IngestToken
from listings.models import Environment, MarketplaceOrder, OrderPurchaseCheck, OrderStatus
from listings.order_file_import import OrderFileError, parse_order_file, store_today
from listings.order_service import build_order_details
from listings.test_auto_purchase_jobs import ALL_KINDS, NEXT, xlsx_rows
from marketplace.models import Marketplace
from stores.models import PurchaseAccount, Store

User = get_user_model()

REVERB_HEADER = (
    'Order ID,Date,Quantity,SKU,Title,Buyer Name,Buyer Address 1,Buyer Address 2,Buyer City,Buyer State,'
    'Buyer Postal Code,Buyer Country,Buyer Phone,Shipping Provider,Shipping Service,Shipping Cost,Product Price,'
    'Order Amount,Order Subtotal,Tax Amount,Tax Rate,Tax Remitting Country,Tax Responsible Party,Order Total,'
    'Seller Cost,Payment Method,Paid Date,Order Status,Discount Code,Storage Location,Order Source,Order Payout,'
    'Payment Processing Fee,Cross Border Fee,Payout Currency Exchange Fee,Selling Fee,Bump Fee,0% Financing Fee,'
    'Shipping Label Fee,Trade-in for Cash Service,Total Fees And Taxes,Refund Status,Refund Amount,Listing Date,'
    'Product Type,Subcategory 1\n'
)


def reverb_row(order_id='90000001', day='2026-12-11', qty='1', sku='ARSL-TEST1-U', status='paid',
               zip_code='93103-3005', phone='8055550100', subtotal='37.38', line2='""'):
    return (
        f'{order_id},{day},{qty},{sku},"XLR Cables 3ft, 6 Pack",Test School,630 Example St,{line2},Santa Barbara,CA,'
        f'{zip_code},US,{phone},,,0.00,42.48,{subtotal},{subtotal},3.45,0.0925,US,reverb,40.83,"",direct_checkout,'
        f'{day},{status},SP12OFF,,reverb,31.48,1.79,0.00,0.00,1.87,2.24,0.00,0.00,0.00,9.35,"",$0.00,2026-12-01,'
        'Accessories,Cables\n'
    )


ETSY_HEADER = (
    'Order ID,Order Date,Ship By Date,Status,Buyer Name,Street Address,City,State,ZIP Code,Country,Item Title,SKU,'
    'Variations,Personalization,Quantity,Item Price,Item Subtotal,Shipping Cost,Order Total,Currency,'
    'Tracking Number,Buyer Note\n'
)


def etsy_row(order_id='5000000001', day='14/12/2026', status='Open', sku='SSL-TEST1-NEW', zip_code='08081',
             street='"828 Example St, Unit 1015"', title='"Tissue Paper 14&quot; x 20&quot; Gift&#39;s"',
             price='11.98', shipping='0', qty='1'):
    return (
        f'{order_id},{day},17/12/2026,{status},Pat Example,{street},Sicklerville,NJ,{zip_code},United States,'
        f'{title},{sku},,,{qty},{price},{price},{shipping},12.94,USD,,\n'
    )


def csv_bytes(header, *rows):
    return (header + ''.join(rows)).encode()


class ParseUsFilesTests(TestCase):
    def test_reverb_dates_are_month_first(self):
        # The real Reverb export writes 12/16/2026 (16 December); a day-first reader could not read it.
        parsed = parse_order_file('orders_export.csv', csv_bytes(
            REVERB_HEADER, reverb_row(order_id='90000001', day='12/16/2026'),
            reverb_row(order_id='90000002', day='12/12/2026'),
        ))
        self.assertEqual([o.ordered_at for o in parsed.orders], ['2026-12-16', '2026-12-12'])

    def test_the_order_date_is_the_day_that_the_file_says(self):
        # With a time or with the month in words the date could not be read, and the app showed the day of the import.
        for kind, ways in {
            'reverb': {'12/31/2026': '2026-12-31', '12/31/2026 2:05 PM': '2026-12-31', '1/2/2027': '2027-01-02',
                       '2026-12-31 23:05:00 -0600': '2026-12-31', '2026-12-31T23:05:00-06:00': '2026-12-31'},
            'etsy': {'31/12/2026': '2026-12-31', '2/1/2027': '2027-01-02', '31/12/2026 23:05': '2026-12-31',
                     '"Dec 31, 2026"': '2026-12-31', '31 December 2026': '2026-12-31', '"Sept. 3, 2026"': '2026-09-03'},
            'none': {'': None, 'Today': None, '31/31/2026': None, '"Foo 3, 2026"': None, '"Dec 31"': None},
        }.items():
            for written, want in ways.items():
                with self.subTest(kind=kind, written=written):
                    data = (csv_bytes(REVERB_HEADER, reverb_row(day=written)) if kind == 'reverb'
                            else csv_bytes(ETSY_HEADER, etsy_row(day=written)))
                    self.assertEqual(parse_order_file('orders.csv', data).orders[0].ordered_at, want)

    def test_reverb_file_reads_address_phone_and_fees(self):
        parsed = parse_order_file('orders_export.csv', csv_bytes(
            REVERB_HEADER, reverb_row(), reverb_row(order_id='90000002', status='shipped'),
            reverb_row(order_id='90000003', phone="'+1 203-555-0100'", zip_code='06511'),
        ))
        self.assertEqual(parsed.file_format, 'reverb')
        self.assertEqual([o.order_id for o in parsed.orders], ['90000001', '90000003'])
        self.assertEqual(len(parsed.skipped), 1)  # the shipped order is not bought again
        o = parsed.orders[0]
        self.assertEqual((o.currency, o.ordered_at, o.marketplace), ('USD', '2026-12-11', 'Reverb'))
        addr = o.customer['shippingAddress']
        self.assertEqual((addr['line1'], addr['line2'], addr['city'], addr['state'], addr['postcode'], addr['country']),
                         ('630 Example St', '', 'Santa Barbara', 'CA', '93103-3005', 'US'))
        self.assertEqual(o.customer['phone'], '8055550100')
        line = o.lines[0]
        self.assertEqual((line['title'], str(line['unit_price']), str(line['commission'])),
                         ('XLR Cables 3ft, 6 Pack', '37.38', '5.90'))
        third = parsed.orders[1]
        self.assertEqual(third.customer['phone'], '+1 203-555-0100')
        self.assertEqual(third.customer['shippingAddress']['postcode'], '06511')

    def test_reverb_unit_price_is_the_subtotal_per_unit(self):
        parsed = parse_order_file('r.csv', csv_bytes(REVERB_HEADER, reverb_row(qty='2', subtotal='40.00')))
        line = parsed.orders[0].lines[0]
        self.assertEqual((line['quantity'], str(line['unit_price'])), (2, '20.00'))
        self.assertEqual(str(parsed.orders[0].subtotal), '40.00')

    def test_etsy_file_keeps_blank_phone_and_line2_and_decodes_titles(self):
        parsed = parse_order_file('etsy-orders.csv', csv_bytes(
            ETSY_HEADER, etsy_row(), etsy_row(order_id='5000000002', status='Completed'),
        ))
        self.assertEqual(parsed.file_format, 'etsy')
        self.assertEqual(len(parsed.orders), 1)
        self.assertEqual(len(parsed.skipped), 1)
        o = parsed.orders[0]
        self.assertEqual((o.ordered_at, o.extra['shipBy'], o.currency), ('2026-12-14', '2026-12-17', 'USD'))
        self.assertEqual(o.customer['phone'], '')
        addr = o.customer['shippingAddress']
        self.assertEqual((addr['line1'], addr['line2'], addr['postcode'], addr['country']),
                         ('828 Example St, Unit 1015', '', '08081', 'US'))
        self.assertEqual(o.lines[0]['title'], "Tissue Paper 14\" x 20\" Gift's")

    def test_etsy_order_with_two_items_counts_shipping_once(self):
        parsed = parse_order_file('e.csv', csv_bytes(
            ETSY_HEADER, etsy_row(shipping='4.99'), etsy_row(sku='SSL-TEST2-NEW', shipping='4.99'),
        ))
        o = parsed.orders[0]
        self.assertEqual(len(o.lines), 2)
        self.assertEqual(str(o.shipping), '4.99')
        self.assertEqual(str(o.total), '28.95')

    def test_etsy_file_without_address_is_refused_with_a_reason(self):
        old = ('Order ID,Order Date,Buyer Name,Country,Item Title,SKU,Quantity,Item Price,Item Subtotal,Currency\n'
               '5000000001,08/12/2026,Pat Example,United States,Thing,AS-1,1,31.71,31.71,USD\n').encode()
        with self.assertRaisesMessage(OrderFileError, 'no shipping address'):
            parse_order_file('etsy-orders.csv', old)

    def test_us_zip_from_excel_gets_its_leading_zero_back(self):
        from listings.order_file_import import _us_zip

        self.assertEqual(_us_zip('6511'), '06511')
        self.assertEqual(_us_zip('931033005'), '93103-3005')
        self.assertEqual(_us_zip('93103-3005'), '93103-3005')


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class UsUploadTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='usof', email='usof@example.com', password='pass12345')
        self.reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        self.etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def _store(self, mp, name):
        return Store.objects.create(user=self.user, name=name, region='USA', api_token='t', marketplace=mp,
                                    auto_buy_vendor='amazon')

    def _post(self, store, name, data, **flags):
        return self.c.post(f'/api/v1/stores/{store.id}/orders/import-file/',
                           {'file': SimpleUploadedFile(name, data), **flags}, format='multipart')

    def test_etsy_today_upload_adds_only_todays_orders_in_new_york_time(self):
        store = self._store(self.etsy, 'Etsy US')
        today = store_today(store)
        data = csv_bytes(ETSY_HEADER, etsy_row(day=today.strftime('%d/%m/%Y')),
                         etsy_row(order_id='5000000009', day=(today - timedelta(days=1)).strftime('%d/%m/%Y')))
        res = self._post(store, 'etsy-orders.csv', data, today='1')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['in_file'], res.data['created'], res.data['other_days']), (2, 1, 1))
        self.assertIn('no phone numbers', res.data['message'])
        o = MarketplaceOrder.objects.get(store=store)
        self.assertEqual((o.external_order_key, o.status), ('5000000001', OrderStatus.PAID))
        self.assertEqual(o.raw_response_json['currency'], 'USD')
        self.assertEqual(o.customer_info_json['phone'], '')
        # Etsy's "Ship by" day is on the order for the Shipping address box.
        order = self.c.get(f'/api/v1/stores/{store.id}/orders/').data['orders'][0]
        self.assertEqual(order['details']['dates']['shipBy'], '2026-12-17')
        self.assertIsNone(build_order_details({'fileFormat': 'reverb', 'shipBy': '2026-12-17'})['dates']['shipBy'])

    def test_reverb_upload_leaves_an_api_order_with_the_same_id_alone(self):
        store = self._store(self.reverb, 'Reverb US')
        today = store_today(store).isoformat()
        MarketplaceOrder.objects.create(
            store=store, user=self.user, external_order_key='90000001', invoice_number='90000001',
            environment=Environment.PRODUCTION, status=OrderStatus.PAID, raw_response_json={'id': 90000001},
        )
        res = self._post(store, 'orders_export.csv',
                         csv_bytes(REVERB_HEADER, reverb_row(day=today), reverb_row(order_id='90000002', day=today)),
                         today='1')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data['created'], res.data['already']), (1, 1))
        self.assertEqual(MarketplaceOrder.objects.filter(store=store).count(), 2)
        self.assertEqual(MarketplaceOrder.objects.get(external_order_key='90000001').raw_response_json, {'id': 90000001})

    def test_an_order_without_a_date_in_the_file_is_said(self):
        store = self._store(self.reverb, 'Reverb US')
        res = self._post(store, 'orders_export.csv', csv_bytes(REVERB_HEADER, reverb_row(day=''), reverb_row(order_id='90000002')))
        self.assertEqual((res.status_code, res.data['created']), (200, 2), res.data)
        self.assertIn('Without an order date in the file: 1 (90000001).', res.data['message'])
        self.assertIsNone(MarketplaceOrder.objects.get(external_order_key='90000001').raw_response_json['orderDate'])
        self.assertNotIn('Without', self._post(store, 'o.csv', csv_bytes(REVERB_HEADER, reverb_row())).data['message'])

    def test_etsy_file_into_reverb_store_is_refused(self):
        store = self._store(self.reverb, 'Reverb US')
        res = self._post(store, 'etsy.csv', csv_bytes(ETSY_HEADER, etsy_row()))
        self.assertEqual(res.status_code, 400)
        self.assertIn('Etsy orders file', res.data['detail'])


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class UsProcessTests(TestCase):
    """Process on a US Etsy store sends the laptop a one-order file in the Reverb layout."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=self.tmp, AUTO_ORDER_BOT_RUNNER='laptop')
        override.enable()
        self.addCleanup(override.disable)
        self.user = User.objects.create_user(username='usp', email='usp@example.com', password='pw12345678')
        etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.store = Store.objects.create(user=self.user, name='Etsy US', region='USA', api_token='t',
                                          marketplace=etsy, auto_buy_vendor='amazon')
        PurchaseAccount.objects.create(user=self.user, name='us-amazon', vendor='amazon', region='USA',
                                       chrome_profile='P1')
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        raw = 'laptop-us-' + 'z' * 30
        IngestToken.objects.create(label='laptop-us', token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                   token_prefix=raw[:8], scopes=['order-bot'], created_by=self.user)
        self.laptop = APIClient()
        self.laptop.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')

    def test_etsy_order_goes_to_the_laptop_in_reverb_layout_with_blank_phone(self):
        from listings.order_file_import import import_order_file

        import_order_file(self.store, self.user, 'etsy-orders.csv', csv_bytes(ETSY_HEADER, etsy_row()))
        order = MarketplaceOrder.objects.get(store=self.store)
        lines = [{'sku': 'SSL-TEST1-NEW', 'quantity': 1, 'priceCents': 1198,
                  'vendor_url': 'https://www.amazon.com/dp/B0TEST', 'vendor_id': 'B0TEST', 'vendor_price_cents': 600}]
        OrderPurchaseCheck.objects.create(order=order, store=self.store, status='buyable', lines_json=lines,
                                          checked_at=timezone.now(), earning_cents=400, cost_cents=600)

        res = self.c.post(f'/api/v1/stores/{self.store.id}/orders/{order.id}/process/')
        self.assertEqual(res.status_code, 202, res.data)
        job = self.laptop.get(NEXT, ALL_KINDS).data
        self.assertEqual((job['kind'], job['marketplace']), ('purchase', 'reverb'))
        rows = xlsx_rows(b''.join(self.laptop.get(job['files']['orders']).streaming_content))
        r = rows[0]
        self.assertEqual((r['Order ID'], r['SKU'], r['Order Source'], r['Order Status']),
                         ('5000000001', 'SSL-TEST1-NEW', 'etsy', 'paid'))
        self.assertEqual((r['Buyer Address 1'], r['Buyer Postal Code'], r['Buyer Country'], r['Buyer State']),
                         ('828 Example St, Unit 1015', '08081', 'US', 'NJ'))
        self.assertIn(r['Buyer Phone'], ('', None))
        self.assertIn(r['Buyer Address 2'], ('', None))
