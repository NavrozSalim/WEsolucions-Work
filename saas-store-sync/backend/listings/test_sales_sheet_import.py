"""Upload order history of the sheet that Export Excel gives Reverb and Etsy stores. The customers are made up."""
import io
from datetime import datetime, timedelta

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderStatus, OrderTracking
from listings.order_file_import import import_order_file, store_today
from listings.test_order_profit_sheet import HEADERS
from listings.test_us_order_files import ETSY_HEADER, REVERB_HEADER, csv_bytes, etsy_row, reverb_row
from marketplace.models import Marketplace
from stores.models import Store

XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
COLUMNS = dict(zip('ABCDEFGHIJKLMNOPQRSTUVWXYZ', HEADERS)) | {'AA': 'Status'}


def sheet(*rows, title='December 2026', heads=HEADERS, more=()):
    """A file with one sheet; each row is {column letter: value}. ``more``: (title, rows) of further sheets."""
    wb = Workbook()
    wb.remove(wb.active)
    for name, its_rows in ((title, rows), *more):
        ws = wb.create_sheet(name)
        ws.append(list(heads))
        for r, row in enumerate(its_rows, start=2):
            for letter, value in row.items():
                ws[f'{letter}{r}'] = value
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def row(order='90000001', **cells):
    """A bought order of one item."""
    return {'B': datetime(2026, 12, 11), 'C': 'Reverb', 'D': order, 'F': 'Test School', 'I': 'XLR Cables', 'J': 1, 'K': 20,
            'L': 0, 'M': 1.5, 'R': 9, 'S': 2.99, 'T': 0.72, 'W': 'Card-1234', 'X': '111-1111111-1111111', 'Y': 'Amazon',
            'Z': 'B0TEST0001', **cells}


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class SalesSheetUploadTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='ss', email='ss@example.com', password='pass12345')
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        self.s = self.store('reverb')

    def store(self, code, name='Alpha6', region='USA', vendor='amazon'):
        mp = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})[0]
        return Store.objects.create(user=self.user, name=name, region=region, api_token='t', marketplace=mp,
                                    auto_buy_vendor=vendor)

    def upload(self, data, store=None, name='sheet.xlsx', code=200, **mode):
        res = self.c.post(f'/api/v1/stores/{(store or self.s).id}/orders/import-file/',
                          {'file': SimpleUploadedFile(name, data, content_type=XLSX), **(mode or {'history': '1'})},
                          format='multipart')
        self.assertEqual(res.status_code, code, res.data)
        return res.data

    def download(self, store=None, code=200, **params):
        res = self.c.get(f'/api/v1/stores/{(store or self.s).id}/orders/export/', params)
        self.assertEqual(res.status_code, code)
        return res

    def cells(self, data, last='Z'):
        """{sheet name: rows}, without the Status column: 'A' to ``last``."""
        wb = load_workbook(io.BytesIO(data))
        return {ws.title: [[c.value for c in r] for r in ws[f'A1:{last}{ws.max_row}']] for ws in wb}

    def bought(self, order, *lines, number='111-1111111-1111111', **fields):
        return OrderPurchaseCheck.objects.create(order=order, store=order.store, vendor_order_number=number, lines_json=list(lines),
                                                 status='buyable', purchase_status='purchased', **fields)

    # ------------------------------------------------------------------ out and in again

    def test_an_exported_file_comes_back_the_same(self):
        import_order_file(self.s, self.user, 'orders.csv', csv_bytes(
            REVERB_HEADER, reverb_row('1', qty='2', subtotal='40.00'), reverb_row('2', day='2026-11-30'),
            reverb_row('3', day='2026-12-20')))
        orders = {o.external_order_key: o for o in MarketplaceOrder.objects.all()}
        self.bought(orders['1'], {'sku': 'ARSL-TEST1-U', 'vendor_code': 'amazon', 'vendor_id': 'B0TEST0001', 'vendor_price_cents': 900,
                                  'delivery_fee_cents': 299, 'checkout_total_cents': 2243, 'paid_with': 'Card-1234'},
                    purchased_at=datetime(2026, 12, 12, 18, tzinfo=store_zone()))
        OrderTracking.objects.create(order=orders['1'], tracking_number='9400100000000000000001', carrier='USPS',
                                     vendor_order_number='111-1111111-1111111', upload_status='verified')
        # a coupon at checkout: the price of one piece has more than two decimals
        self.bought(orders['2'], {'sku': 'ARSL-TEST1-U', 'vendor_code': 'ebay', 'vendor_id': '123456789012',
                                  'vendor_price_cents': 900, 'delivery_fee_cents': 0, 'checkout_total_cents': 805},
                    number='12-34567-89012')
        self.bought(orders['3'], {'sku': 'ARSL-TEST1-U', 'vendor_code': 'amazon', 'vendor_id': 'B0TEST0003'}, number='')
        first = self.download().content
        MarketplaceOrder.objects.all().delete()

        said = self.upload(first)['message']
        self.assertIn('Sales sheet: 3 order(s). 3 new, 0 updated.', said)
        self.assertIn('Saved 2 vendor order ID(s) and 1 tracking number(s).', said)
        again = self.download().content
        self.assertEqual(self.cells(again), self.cells(first))
        self.assertEqual([sorted(self.cells(again))], [['December 2026', 'November 2026']])
        status = {r[3]: r[26] for r in self.cells(again, 'AA')['December 2026']}
        self.assertEqual(status['1'], 'Shipping complete · Purchased by you on 12 Dec 2026 · '
                                      'tracking 9400100000000000000001 (USPS), on Reverb')
        # and once more: nothing new, nothing doubled
        self.assertIn('0 new, 3 updated', self.upload(again)['message'])
        self.assertEqual(self.cells(self.download().content, 'AA'), self.cells(again, 'AA'))
        self.assertEqual((MarketplaceOrder.objects.count(), OrderTracking.objects.count()), (3, 1))

    def test_an_order_with_two_items_keeps_its_own_purchases(self):
        store = self.store('etsy', 'Alpha6-E')
        import_order_file(store, self.user, 'orders.csv', csv_bytes(
            ETSY_HEADER, etsy_row(shipping='4.99').replace('12.94', '30.40'),
            etsy_row(sku='SSL-TEST2-NEW', shipping='4.99', title='"=Second item"').replace('12.94', '30.40')))
        self.bought(MarketplaceOrder.objects.get(), *(
            {'sku': sku, 'vendor_code': 'amazon', 'vendor_id': item, 'vendor_price_cents': cents, 'vendor_order_number': number}
            for sku, item, cents, number in (('SSL-TEST1-NEW', 'B0TEST0001', 500, '111-1'), ('SSL-TEST2-NEW', 'B0TEST0002', 700, '111-2'))
        ), number='111-1, 111-2')
        first = self.download(store).content
        MarketplaceOrder.objects.all().delete()
        self.upload(first, store)
        self.assertEqual(self.cells(self.download(store).content), self.cells(first))
        order = MarketplaceOrder.objects.get()
        self.assertEqual((order.purchase_check.vendor_order_number, order.total_amount_cents), ('111-1, 111-2', 2895))

    # ------------------------------------------------------------------ what comes in

    def test_a_sheet_order_is_a_record_and_never_bought(self):
        self.upload(sheet(row()))
        o = MarketplaceOrder.objects.get()
        self.assertEqual((o.is_history, o.status, o.external_order_key, o.customer_info_json['name'], o.total_amount_cents),
                         (True, OrderStatus.SHIPPING_COMPLETE, '90000001', 'Test School', 2000))
        check = o.purchase_check
        self.assertEqual((check.purchase_status, check.vendor_order_number), ('purchased', '111-1111111-1111111'))
        listed = self.c.get(f'/api/v1/stores/{self.s.id}/orders/').data['orders'][0]['purchase_check']
        self.assertEqual(listed['lines'][0]['vendor_url'], 'https://www.amazon.com/dp/B0TEST0001')
        # still open on Reverb: a Fetch does not make it an order to buy
        import_order_file(self.s, self.user, 'orders.csv', csv_bytes(REVERB_HEADER, reverb_row()), fetched=True)
        o.refresh_from_db()
        self.assertEqual((MarketplaceOrder.objects.count(), o.is_history, o.status), (1, True, OrderStatus.SHIPPING_COMPLETE))

    def test_orders_that_are_not_bought_are_left_out_and_named(self):
        empty = {'R': 0, 'S': None, 'T': 0, 'W': None, 'X': None, 'Y': None, 'Z': None}
        said = self.upload(sheet(
            row('1', **empty, AA='Ready to buy, not bought yet'), row('2', **empty),
            row('3', **empty, AA='Needs attention · Cannot be bought: Not mapped'),
            row('4', **{**empty, 'K': 0, 'L': None, 'M': None}, AA='Cancelled · order total $1,234.50'),
            row('5', **{**empty, 'K': 0}, AA='Refunded'), row('6', **empty, AA='Completed · Cannot be bought: Not mapped'),
            row('7', **{**empty, 'X': 'by phone'}), row('8', **empty, AA='Purchased by you on 12 Dec 2026 · no tracking yet'),
            row('9', AA='Needs attention · Purchased on 12 Dec 2026 · tracking could not be read')))['message']
        self.assertIn('Left out because the sheet does not say that they are bought: 3 (1, 2, 3).', said)
        self.assertEqual(
            dict(MarketplaceOrder.objects.values_list('external_order_key', 'status')),
            {'4': OrderStatus.CANCELLED, '5': OrderStatus.REFUNDED,
             **{k: OrderStatus.SHIPPING_COMPLETE for k in '6789'}})
        self.assertEqual(MarketplaceOrder.objects.get(external_order_key='4').total_amount_cents, 123450)
        self.assertEqual(sorted(OrderPurchaseCheck.objects.values_list('order__external_order_key', flat=True)), ['7', '8', '9'])
        self.assertEqual(OrderTracking.objects.count(), 0)
        self.assertEqual(self.cells(self.download().content, 'AA')['December 2026'][1][26], 'Cancelled · order total $1,234.50')

    def test_orders_that_are_on_the_page_stay_as_they_are(self):
        import_order_file(self.s, self.user, 'orders.csv', csv_bytes(REVERB_HEADER, reverb_row()))
        before = MarketplaceOrder.objects.values().get()
        said = self.upload(sheet(row(F='Another Name', K=1), row('2')))['message']
        self.assertIn('1 new, 0 updated. 1 are on the Orders page already and stay as they are.', said)
        self.assertEqual(MarketplaceOrder.objects.values().get(external_order_key='90000001'), before)
        self.assertFalse(OrderPurchaseCheck.objects.filter(order__external_order_key='90000001').exists())

    def test_a_history_order_of_the_shops_own_file_only_gets_its_purchase(self):
        import_order_file(self.s, self.user, 'orders.csv', csv_bytes(REVERB_HEADER, reverb_row()), history=True)
        before = MarketplaceOrder.objects.values('customer_info_json', 'line_items_json', 'raw_response_json', 'status').get()
        self.upload(sheet(row(F='Another Name', K=1)))
        o = MarketplaceOrder.objects.filter(external_order_key='90000001')
        self.assertEqual(o.values(*before).get(), before)
        self.assertEqual(o.get().purchase_check.vendor_order_number, '111-1111111-1111111')

    def test_a_corrected_sheet_changes_its_own_orders(self):
        self.upload(sheet(row()))
        self.upload(sheet(row(F='New Name', K=25, R=10.5, X='222-2', AA='Refunded')))
        o = MarketplaceOrder.objects.get()
        self.assertEqual((o.customer_info_json['name'], o.total_amount_cents, o.status, o.purchase_check.vendor_order_number),
                         ('New Name', 2500, OrderStatus.REFUNDED, '222-2'))

    def test_every_month_is_read_and_other_rows_are_not(self):
        totals = {'K': 500, 'N': 500, 'V': 100}
        said = self.upload(sheet(
            row('1'), {}, totals, {'I': 'No number', 'J': 1}, row('2', C='Etsy'), row('EXAMPLE-1'),
            more=[('November 2026', [row('3', B='11/30/2026')]), ('October 2026', [])]))['message']
        self.assertIn('Not read: row 5 of "December 2026": no order number; 1 order(s) of another Portal.', said)
        self.assertEqual({o.external_order_key: o.raw_response_json['orderDate'] for o in MarketplaceOrder.objects.all()},
                         {'1': '2026-12-11', '3': '2026-11-30'})

    def test_a_csv_of_the_sheet(self):
        heads = ','.join(HEADERS)
        line = ('1,12/16/2026,Reverb,90000001,S01,Test School,Bank,90000001,"Cable, 3ft",2," $1,020.00 "," $-   ",3.45,,,,,'
                ' $9.00 ,,1.44,,,Card-1234,111-1,Amazon,B0TEST0001,"Completed · tracking 9400 1000 (USPS), arriving 4 Jan 2027, on Reverb"')
        self.upload(f'{heads}\n{line}\n'.encode('utf-8-sig'), name='sheet.csv')
        o = MarketplaceOrder.objects.get()
        self.assertEqual((o.raw_response_json['orderDate'], o.total_amount_cents, o.line_items_json[0]['title']),
                         ('2026-12-16', 204000, 'Cable, 3ft'))
        self.assertEqual(list(OrderTracking.objects.values_list('tracking_number', 'carrier')), [('9400 1000', 'USPS')])

    # ------------------------------------------------------------------ what is refused

    def test_the_sheet_cannot_be_uploaded_as_orders_to_buy(self):
        self.assertIn('Choose Upload order history', self.upload(sheet(row()), code=400, today='1')['detail'])
        self.assertIn('no delivery address', self.upload(sheet(row()), code=400, today='')['detail'])
        self.assertEqual(MarketplaceOrder.objects.count(), 0)

    def test_wrong_cells_name_the_row_and_nothing_is_added(self):
        for cells, want in (({'J': 'two'}, 'Row 3 of "December 2026": Quantity "two"'),
                            ({'R': 'free'}, 'Row 3 of "December 2026": Purchase Price "free" is not an amount.')):
            with self.subTest(want):
                self.assertIn(want, self.upload(sheet(row('1'), row('2', **cells)), code=400)['detail'])
        heads = [h for h in HEADERS if h != 'Qty']
        self.assertIn('missing columns: Qty', self.upload(sheet(row(), heads=heads), code=400)['detail'])
        self.assertEqual(MarketplaceOrder.objects.count(), 0)

    def test_only_for_reverb_and_etsy_stores(self):
        etsy, kogan = self.store('etsy', 'E'), self.store('kogan', 'K', 'AU', 'amazon')
        self.assertIn('The Portal column says Reverb, but E is on Etsy.', self.upload(sheet(row()), etsy, code=400)['detail'])
        self.assertIn('K is a Kogan store', self.upload(sheet(row()), kogan, code=400)['detail'])
        self.assertIn('Reverb and Etsy stores only', self.download(kogan, code=400, template='1').data['detail'])
        self.assertEqual(MarketplaceOrder.objects.count(), 0)

    # ------------------------------------------------------------------ the template

    def test_the_template_is_the_export_sheet(self):
        res = self.download(template='1')
        self.assertIn('filename="Alpha6 orders template.xlsx"', res['Content-Disposition'])
        wb = load_workbook(io.BytesIO(res.content))
        ws = wb.active
        self.assertEqual([c.value for c in ws[1]], HEADERS)
        self.assertEqual((ws.max_row, ws['C2'].value, ws['N2'].value), (2, 'Reverb', '=J2*K2+M2+L2'))
        self.assertIn('0 new, 0 updated', self.upload(res.content)['message'])   # the example row is not an order
        day = store_today(self.s) - timedelta(days=3)
        for letter, value in {'B': day, 'D': 70001, 'F': 'Pat Example', 'I': 'Pedal', 'J': 1, 'K': 50, 'X': '111-7'}.items():
            ws[f'{letter}3'] = value
        out = io.BytesIO()
        wb.save(out)
        self.assertIn('1 new', self.upload(out.getvalue())['message'])
        o = MarketplaceOrder.objects.get()
        self.assertEqual((o.external_order_key, o.raw_response_json['orderDate'], o.purchase_check.vendor_order_number),
                         ('70001', day.isoformat(), '111-7'))


def store_zone():
    from zoneinfo import ZoneInfo

    return ZoneInfo('America/New_York')
