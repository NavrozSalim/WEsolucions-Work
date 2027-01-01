"""Export Excel of Reverb and Etsy stores: the monthly sales and purchase sheet. The customers are made up."""
import io
from datetime import datetime, timezone
from uuid import uuid4

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from openpyxl import load_workbook
from rest_framework.test import APIClient

from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderShipment, OrderStatus, OrderTracking
from listings.order_file_import import import_order_file
from listings.test_us_order_files import ETSY_HEADER, REVERB_HEADER, csv_bytes, etsy_row, reverb_row
from marketplace.models import Marketplace
from stores.models import AutoOrderRun, Store

HEADERS = ['S.no', 'Date', 'Portal', 'Order', 'Sales Order', 'Customer', 'Payment Method', 'Sell TID', 'Product', 'Qty',
           'Sale Price per unit', 'Total Shipping', 'Total Sales Tax', 'Total sale', 'Store Fee', 'PayPal / Stripe Fee',
           'Earning', 'Purchase Price', 'Shipping Purchased', 'Purchase Tax', 'Total purchase', 'Profit',
           'Payment Method', 'Purchase TID', 'Purchase Store', 'Item #', 'Status']


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class ProfitSheetTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='ps', email='ps@example.com', password='pass12345')
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def store(self, code, name='Alpha6'):
        mp = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})[0]
        return Store.objects.create(user=self.user, name=name, region='USA', api_token='t', marketplace=mp,
                                    auto_buy_vendor='amazon')

    def add(self, store, header, *rows):
        import_order_file(store, self.user, 'orders.csv', csv_bytes(header, *rows))

    def export(self, store, **params):
        res = self.c.get(f'/api/v1/stores/{store.id}/orders/export/', params)
        self.assertEqual(res.status_code, 200)
        return load_workbook(io.BytesIO(res.content)), res['Content-Disposition']

    def bought(self, order, *lines, number='111-1111111-1111111', **fields):
        OrderPurchaseCheck.objects.filter(order=order).delete()
        return OrderPurchaseCheck.objects.create(
            order=order, store=order.store, vendor_order_number=number,
            lines_json=[{'vendor_code': 'amazon', 'vendor_id': 'B0TEST0001', **ln} for ln in lines],
            **{'status': 'buyable', 'purchase_status': 'purchased', **fields})

    def cells(self, ws, row, letters):
        return [ws[f'{letter}{row}'].value for letter in letters]

    def test_a_bought_reverb_order_fills_the_owners_columns(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row(qty='2', subtotal='40.00'))
        self.bought(MarketplaceOrder.objects.get(), {
            'sku': 'ARSL-TEST1-U', 'vendor_price_cents': 900, 'delivery_fee_cents': 299, 'checkout_total_cents': 2243,
            'paid_with': 'Card-1234'})
        wb, disposition = self.export(store)
        self.assertIn('filename="Alpha6 December 2026.xlsx"', disposition)
        self.assertEqual(wb.sheetnames, ['December 2026'])
        ws = wb.active
        self.assertEqual([c.value for c in ws[1]], HEADERS)
        self.assertEqual(self.cells(ws, 2, 'ABCDEFGH'), [
            1, datetime(2026, 12, 11), 'Reverb', '90000001', 'S01', 'Test School', 'Bank', '=D2'])
        self.assertEqual(self.cells(ws, 2, 'IJKLM'), ['XLR Cables 3ft, 6 Pack', 2, 20, 0, 3.45])
        self.assertEqual(self.cells(ws, 2, 'NOPQ'), ['=J2*K2+M2+L2', '=+N2*0.1', None, '=+N2-O2'])
        # 2 x 9.00 + 2.99 delivery + 1.44 tax = the 22.43 paid at checkout
        self.assertEqual(self.cells(ws, 2, 'RSTUV'), [9, 2.99, 1.44, '=J2*R2+S2+T2', '=Q2-U2'])
        self.assertEqual(self.cells(ws, 2, 'WXYZ'), ['Card-1234', '111-1111111-1111111', 'Amazon', 'B0TEST0001'])
        self.assertEqual((ws['A1'].fill.fgColor.rgb, ws['A1'].font.color.rgb, ws['A1'].font.b), ('FF7030A0', 'FFFFFFFF', True))
        self.assertEqual((ws['I2'].border.left.style, ws['I2'].alignment.horizontal), ('thin', 'center'))
        self.assertIn('"$"', ws['K2'].number_format)
        self.assertEqual(round(ws.column_dimensions['I'].width, 1), 62.4)
        self.assertEqual((ws['AA1'].fill.fgColor.rgb, ws['AA2'].alignment.horizontal), ('FF7030A0', 'left'))

    def test_etsy_tax_and_shipping_are_counted_once_per_order(self):
        store = self.store('etsy')
        self.add(store, ETSY_HEADER, etsy_row(), etsy_row(order_id='5000000002', shipping='4.99').replace('12.94', '30.40'),
                 etsy_row(order_id='5000000002', sku='SSL-TEST2-NEW', shipping='4.99').replace('12.94', '30.40'))
        ws = self.export(store)[0].active
        self.assertEqual(self.cells(ws, 2, 'ACDFJKLM'), [1, 'Etsy', '5000000001', 'Pat Example', 1, 11.98, 0, 0.96])
        self.assertEqual(self.cells(ws, 3, 'DEKLM'), ['5000000002', 'S02', 11.98, 4.99, 1.45])
        self.assertEqual(self.cells(ws, 4, 'DEKLM'), ['5000000002', 'S03', 11.98, None, None])

    def test_months_are_separate_sheets_oldest_order_first(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row('1', day='2026-12-20'), reverb_row('2', day='2026-11-30'),
                 reverb_row('3', day='2026-12-02'))
        wb, disposition = self.export(store)
        self.assertEqual(wb.sheetnames, ['December 2026', 'November 2026'])
        self.assertEqual([[r[3], r[4]] for r in wb['December 2026'].iter_rows(min_row=2, values_only=True)],
                         [['3', 'S01'], ['1', 'S02']])
        self.assertEqual(wb['November 2026']['E2'].value, 'S01')
        self.assertIn('Alpha6 November 2026 to December 2026.xlsx', disposition)

    def days(self, store, **params):
        """The order numbers of the file, sheet by sheet, and the file's name."""
        wb, disposition = self.export(store, **params)
        return ({ws.title: [r[3] for r in ws.iter_rows(min_row=2, values_only=True)] for ws in wb},
                disposition.split('filename=')[1].strip('"'))

    def test_only_the_orders_of_the_chosen_days(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, *(reverb_row(key, day=day) for key, day in (
            ('1', '2026-11-30'), ('2', '2026-12-01'), ('3', '2026-12-15'), ('4', '2026-12-16'), ('5', '2026-12-31'))))
        for (first, last), want in {
            ('2026-12-01', '2026-12-15'): ({'December 2026': ['2', '3']}, 'Alpha6 1 Dec 2026 to 15 Dec 2026.xlsx'),
            ('2026-12-15', '2026-12-15'): ({'December 2026': ['3']}, 'Alpha6 15 Dec 2026.xlsx'),
            ('2026-12-16', ''): ({'December 2026': ['4', '5']}, 'Alpha6 from 16 Dec 2026.xlsx'),
            ('', '2026-12-01'): ({'December 2026': ['2'], 'November 2026': ['1']}, 'Alpha6 until 1 Dec 2026.xlsx'),
            # a whole month has the name it always had
            ('2026-12-01', '2026-12-31'): ({'December 2026': ['2', '3', '4', '5']}, 'Alpha6 December 2026.xlsx'),
            ('2026-11-01', '2026-12-31'): ({'December 2026': ['2', '3', '4', '5'], 'November 2026': ['1']},
                                           'Alpha6 November 2026 to December 2026.xlsx'),
        }.items():
            with self.subTest(first=first, last=last):
                self.assertEqual(self.days(store, date_from=first, date_to=last), want)
        ws = self.export(store, date_from='2026-12-15', date_to='2026-12-15')[0].active
        self.assertEqual(self.cells(ws, 2, 'ABDE'), [1, datetime(2026, 12, 15), '3', 'S01'])

    def test_the_day_of_the_import_is_never_shown_as_the_order_date(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row('1', day=''))
        ws = self.export(store)[0].active   # on the sheet of the month it came in, its Date is empty
        self.assertEqual(self.cells(ws, 2, 'ABD'), [1, None, '1'])

    def test_the_day_of_a_us_store_is_the_day_in_new_york(self):
        reverb, etsy = self.store('reverb'), self.store('etsy', 'Shop')
        evening = datetime(2026, 12, 31, 3, 30, tzinfo=timezone.utc)   # 10:30 pm on the 30th in New York
        for store, key, raw in (
            (reverb, 'utc', {'createdAt': '2026-12-31T03:30:00Z'}),
            (reverb, 'own time', {'createdAt': '2026-12-30T21:30:00-06:00'}),
            (reverb, 'file', {'orderDate': '2026-12-31'}),   # a file has the day only: it stays as the marketplace wrote it
            (etsy, 'api', {'created_timestamp': int(evening.timestamp())}),
            (etsy, 'no date', {}),
        ):
            order = MarketplaceOrder.objects.create(store=store, user=self.user, external_order_key=key, invoice_number=key,
                                                    status=OrderStatus.PAID, raw_response_json=raw)
            MarketplaceOrder.objects.filter(pk=order.pk).update(created_at=evening)
        day = {'date_from': '2026-12-30', 'date_to': '2026-12-30'}
        self.assertEqual(sorted(self.days(reverb, **day)[0]['December 2026']), ['own time', 'utc'])
        self.assertEqual(sorted(self.days(etsy, **day)[0]['December 2026']), ['api', 'no date'])
        self.assertEqual(self.days(reverb, date_from='2026-12-31')[0], {'December 2026': ['file']})

    def test_chosen_days_and_status_go_together(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, *(reverb_row(str(n), day=f'2026-12-0{n}') for n in range(1, 5)))
        for key, status in (('2', OrderStatus.CANCELLED), ('3', OrderStatus.NEW), ('4', OrderStatus.CANCELLED)):
            MarketplaceOrder.objects.filter(external_order_key=key).update(status=status)
        self.assertEqual(self.days(store, status='cancelled', date_to='2026-12-03')[0], {'December 2026': ['2']})
        self.assertEqual(self.days(store, status='open')[0], {'December 2026': ['1', '3']})   # new and paid

    def test_no_file_when_the_days_have_no_order_or_are_wrong(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row(day='2026-12-11'))
        for params, want in (
            ({'date_from': '2026-10-01', 'date_to': '2026-10-31'},
             'There are no orders for these days: 1 Oct 2026 to 31 Oct 2026.'),
            ({'date_from': '2026-12-11', 'status': 'refunded'},
             'There are no orders with this status for these days: from 11 Dec 2026.'),
            ({'date_from': '2026-12-15', 'date_to': '2026-12-01'}, 'The first day is after the last day.'),
            ({'date_from': '12/01/2026'}, '"12/01/2026" is not a date.'),
        ):
            with self.subTest(params=params):
                res = self.c.get(f'/api/v1/stores/{store.id}/orders/export/', params)
                self.assertEqual((res.status_code, res.data['detail']), (400, want))

    def statuses(self, store, **params):
        """The Status column by order number."""
        ws = self.export(store, **params)[0].active
        return {r[3]: r[26] for r in ws.iter_rows(min_row=2, values_only=True)}

    def test_cancelled_refunded_and_unpaid_orders_are_listed_without_a_sale(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, *(reverb_row(str(n)) for n in range(1, 6)))
        for key, status in (('2', OrderStatus.CANCELLED), ('3', OrderStatus.REFUNDED), ('4', OrderStatus.NEW),
                            ('5', OrderStatus.SHIPPING_COMPLETE)):
            MarketplaceOrder.objects.filter(external_order_key=key).update(status=status)
        self.assertEqual(self.statuses(store), {
            '1': 'Needs attention · Paid, not checked yet', '2': 'Cancelled · order total $40.83', '3': 'Refunded · order total $40.83',
            '4': 'Not paid yet · order total $40.83', '5': 'Completed · Shipping complete'})
        ws = self.export(store)[0].active
        self.assertEqual({r[3]: r[10:13] for r in ws.iter_rows(min_row=2, values_only=True)}, {
            '1': (37.38, 0, 3.45), '5': (37.38, 0, 3.45), **{key: (0, None, None) for key in '234'}})
        self.assertEqual(list(self.statuses(store, status='cancelled')), ['2'])    # chosen on the page: that is what comes

    def test_status_says_what_happened_with_the_purchase(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order, line = MarketplaceOrder.objects.get(), {'sku': 'ARSL-TEST1-U'}
        noon = datetime(2026, 12, 12, 17, tzinfo=timezone.utc)
        for line_fields, fields, want in (
            ({}, {'purchase_status': '', 'status': 'checking'}, 'Ready to buy · Checking'),
            ({}, {'purchase_status': ''}, 'Ready to buy, not bought yet'),
            ({}, {'purchase_status': '', 'status': 'blocked', 'reasons': ['Out of stock', 'Loss: earning -2.10']},
             'Needs attention · Cannot be bought: Out of stock; Loss: earning -2.10'),
            ({}, {'purchase_status': 'queued'}, 'Ready to buy · Waiting to buy'),
            ({}, {'purchase_status': 'purchasing'}, 'Ready to buy · Buying now'),
            ({}, {'purchase_status': 'failed', 'purchase_error': 'Delivery too late,\nnot bought'},
             'Needs attention · Purchase failed: Delivery too late, not bought'),
            ({'delivery_date': '2026-12-18', 'delivery_days': 6}, {'purchased_at': noon},
             'Purchased on 12 Dec 2026 · expected delivery 18 Dec 2026 · no tracking yet'),
            ({'delivery_date': '2026-12-24', 'delivery_days': 12}, {'purchased_at': noon, 'purchase_error': 'Check it.'},
             'Purchased on 12 Dec 2026 · expected delivery 24 Dec 2026 (later than 8 days) · note: Check it. · no tracking yet'),
            ({'delivery_date': '2026-12-24'}, {'purchased_manually': True, 'tracking_status': 'not_shipped'},
             'Purchased by you · not shipped by the vendor yet'),
        ):
            self.bought(order, {**line, **line_fields}, **fields)
            self.assertEqual(self.statuses(store), {'90000001': want})
        MarketplaceOrder.objects.update(refunded_amount_cents=500)
        self.assertEqual(self.statuses(store), {
            '90000001': 'Purchased by you · partly refunded $5.00 · not shipped by the vendor yet'})

    def test_status_of_a_closed_order_keeps_its_purchase(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order, line = MarketplaceOrder.objects.get(), {'sku': 'ARSL-TEST1-U'}
        MarketplaceOrder.objects.update(status=OrderStatus.CANCELLED)
        self.bought(order, line)
        self.assertEqual(self.statuses(store), {'90000001': 'Cancelled · order total $40.83 · Purchased'})
        for error, want in (('Out of stock', ''), ('It may be paid already: check the vendor account.',
                            ' · Purchase failed: It may be paid already: check the vendor account.')):
            self.bought(order, line, purchase_status='failed', purchase_error=error)
            self.assertEqual(self.statuses(store), {'90000001': 'Cancelled · order total $40.83' + want})

    def test_status_has_the_tracking_numbers(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order = MarketplaceOrder.objects.get()
        self.bought(order, {'sku': 'ARSL-TEST1-U'})
        OrderTracking.objects.create(order=order, tracking_number='OLD1', replaced_at=datetime(2026, 12, 13, tzinfo=timezone.utc))
        OrderTracking.objects.create(order=order, tracking_number='9400TEST1', carrier='USPS')
        self.assertEqual(self.statuses(store), {'90000001': 'Purchased · tracking 9400TEST1 (USPS)'})
        OrderShipment.objects.create(order=order, tracking_number='WRONG1', status='failed')
        OrderShipment.objects.create(order=order, tracking_number='9400test1', carrier='USPS', status='submitted')
        OrderShipment.objects.create(order=order, tracking_number='1ZTEST2', carrier='UPS', status='submitted')
        MarketplaceOrder.objects.update(status=OrderStatus.SHIPPING_COMPLETE)
        self.assertEqual(self.statuses(store), {'90000001': (
            'Completed · Shipping complete · Purchased · tracking 9400TEST1 (USPS), on Reverb · tracking 1ZTEST2 (UPS), on Reverb')})

    def test_the_four_statuses_of_a_us_store_in_the_file_and_as_its_filter(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, *(reverb_row(str(n)) for n in range(1, 7)))
        orders = {o.external_order_key: o for o in MarketplaceOrder.objects.all()}
        line = {'sku': 'ARSL-TEST1-U'}
        self.bought(orders['1'], line, purchase_status='')
        self.bought(orders['2'], line)
        self.bought(orders['3'], line)
        OrderTracking.objects.create(order=orders['3'], tracking_number='94003', carrier='USPS', upload_status='manual')
        self.bought(orders['4'], line)
        OrderTracking.objects.create(order=orders['4'], tracking_number='94004', carrier='USPS', upload_status='failed')
        self.bought(orders['5'], line, purchase_status='', status='blocked', reasons=['Not mapped: X'])
        MarketplaceOrder.objects.filter(external_order_key='6').update(status=OrderStatus.CANCELLED)
        for status, want in (
            ('ready', {'1': 'Ready to buy, not bought yet'}),
            ('purchased', {'2': 'Purchased · no tracking yet'}),
            ('completed', {'3': 'Completed · Purchased · tracking 94003 (USPS), on Reverb'}),
            ('attention', {'4': 'Needs attention · Purchased · tracking 94004 (USPS), upload to Reverb failed',
                           '5': 'Needs attention · Cannot be bought: Not mapped: X'}),
        ):
            self.assertEqual(self.statuses(store, status=status), want)
        self.assertEqual(len(self.statuses(store)), 6)

    def test_an_au_store_keeps_its_own_words(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        self.bought(MarketplaceOrder.objects.get(), {'sku': 'ARSL-TEST1-U'}, purchase_status='failed', purchase_error='Out of stock')
        Store.objects.update(region='AU', auto_buy_vendor='amazon_au')
        self.assertEqual(self.statuses(store), {'90000001': 'Purchase failed: Out of stock'})

    def test_status_has_the_arrival_day_of_the_vendors_page(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order, line = MarketplaceOrder.objects.get(), {'sku': 'ARSL-TEST1-U', 'delivery_date': '2027-01-06', 'delivery_days': 6}
        monday = {'text': 'Arriving Monday', 'first': '2027-01-04', 'last': '2027-01-04', 'delivered': False}
        self.bought(order, line, tracking_status='not_shipped', tracking_arrival=monday)
        self.assertEqual(self.statuses(store), {'90000001': 'Purchased · not shipped by the vendor yet, arriving 4 Jan 2027'})
        self.bought(order, line, tracking_status='found')
        tracking = OrderTracking.objects.create(order=order, tracking_number='94001', carrier='USPS')
        for arrival, want in (
            (None, 'Purchased · expected delivery 6 Jan 2027 · tracking 94001 (USPS)'),
            ({**monday, 'last': '2027-01-08'}, 'Purchased · tracking 94001 (USPS), arriving 4 Jan 2027 to 8 Jan 2027'),
            ({**monday, 'delivered': True}, 'Purchased · tracking 94001 (USPS), delivered 4 Jan 2027'),
        ):
            OrderTracking.objects.filter(pk=tracking.pk).update(arrival=arrival)
            self.assertEqual(self.statuses(store), {'90000001': want})

    def test_payment_method_of_orders_from_before_the_bot_sent_it(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order, number = MarketplaceOrder.objects.get(), '111-1111111-1111111'
        bought = [{'status': 'purchased', 'vendor_order_number': f'{number}, 111-3'}]
        amazon = '      review page now pays with the card ending in 1234 (store Alpha6)'
        ebay = 'store Alpha6, pays with its card ending in 1234\n      pay with the card ending in 1234'
        paid = '2026-12-20 10:00:00,000     place order (prev 3.1s, total 60s)'
        by_hand = {'purchased_manually': True}
        for rows, log, fields, want in (
            (bought, amazon, {}, 'Card-1234'),
            (bought, ebay, {}, 'Card-1234'),
            ([{**bought[0], 'paid_with': 'PayPal'}], '', {}, 'PayPal'),
            (bought, "      store Alpha6 has no card: Amazon's selected card pays", {}, None),
            (bought, amazon + '\n      pay with the card ending in 9999', {}, None),      # two cards: not sure
            ([], f'{amazon}\n{paid}', {}, 'Card-1234'),                                    # found by Recheck order ID
            ([], amazon, {}, None),                                                       # the job never got to pay
            (bought, amazon, by_hand, 'Card-1234'),                                       # the result came late
            (bought, amazon, {**by_hand, 'vendor_order_number': '111-9'}, None),          # bought by hand elsewhere
            ([], f'{amazon}\n{paid}', by_hand, None),
            (bought, amazon, {'purchase_status': 'failed'}, None),
        ):
            with self.subTest(log=log, fields=fields, rows=rows):
                run = AutoOrderRun.objects.create(store=store, kind='purchase', marketplace='reverb', status='finished',
                                                  account_name='a', vendor='amazon', stdout=log, done_rows=rows)
                self.bought(order, {'sku': 'ARSL-TEST1-U'}, **{'number': fields.get('vendor_order_number', number),
                            'purchase_run_id': run.id, **{k: v for k, v in fields.items() if k != 'vendor_order_number'}})
                self.assertEqual(self.export(store)[0].active['W2'].value, want)

    def test_a_big_export_does_not_ask_the_database_per_order(self):
        store = self.store('reverb')

        def queries(count):
            self.add(store, REVERB_HEADER, *(reverb_row(str(n)) for n in range(count)))
            for order in MarketplaceOrder.objects.all():
                self.bought(order, {'sku': 'ARSL-TEST1-U'}, purchase_run_id=uuid4())
            with CaptureQueriesContext(connection) as seen:
                self.export(store)
            return len(seen)

        self.assertEqual(queries(2), queries(12))

    def test_an_order_that_is_not_bought_has_no_purchase_cost(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row())
        order = MarketplaceOrder.objects.get()
        self.bought(order, {'sku': 'ARSL-TEST1-U', 'vendor_price_cents': 900, 'checkout_total_cents': 5000},
                    purchase_status='failed', number='')
        ws = self.export(store)[0].active
        self.assertEqual(self.cells(ws, 2, 'RSTWXYZ'), [0, None, 0, None, None, 'Amazon', 'B0TEST0001'])
        OrderPurchaseCheck.objects.all().delete()                # never checked
        ws = self.export(store)[0].active
        self.assertEqual(self.cells(ws, 2, 'RSTWXYZ'), [0, None, 0, None, None, None, None])

    def test_purchase_cost_always_adds_up_to_what_was_paid(self):
        store = self.store('reverb')
        self.add(store, REVERB_HEADER, reverb_row(qty='2'))
        order, line = MarketplaceOrder.objects.get(), {'sku': 'ARSL-TEST1-U', 'vendor_price_cents': 900}
        for extra, fields, want in (
            ({'checkout_total_cents': 1500}, {}, [7.5, None, 0]),                              # a coupon at checkout
            ({'checkout_total_cents': 1999, 'vendor_price_cents': None}, {}, [9.995, None, 0]),  # no price from the check
            ({'shipping_cents': 0}, {}, [9, 0, 0]),                                            # no checkout total
            ({'checkout_total_cents': 9999}, {'purchased_manually': True}, [9, None, 0]),      # that try was not the buy
        ):
            self.bought(order, {**line, **extra}, number='UNREAD', **fields)
            ws = self.export(store)[0].active
            self.assertEqual(self.cells(ws, 2, 'RSTX'), [*want, None], extra)

    def test_items_of_one_order_have_their_own_purchase(self):
        store = self.store('etsy')
        self.add(store, ETSY_HEADER, etsy_row(), etsy_row(sku='SSL-TEST2-NEW'))
        order = MarketplaceOrder.objects.get()
        first = {'sku': 'SSL-TEST1-NEW', 'vendor_price_cents': 500, 'checkout_total_cents': 540}
        second = {'sku': 'SSL-TEST2-NEW', 'vendor_price_cents': 700, 'vendor_code': 'ebay', 'vendor_id': '123456789012'}
        self.bought(order, {**first, 'vendor_order_number': '111-1'},
                    {**second, 'vendor_order_number': '111-2', 'checkout_total_cents': 750}, number='111-1, 111-2')
        ws = self.export(store)[0].active
        self.assertEqual([self.cells(ws, r, 'RTXYZ') for r in (2, 3)], [
            [5, 0.4, '111-1', 'Amazon', 'B0TEST0001'], [7, 0.5, '111-2', 'eBay', '123456789012']])
        self.bought(order, {**first, 'vendor_order_number': '111-1'}, second, number='111-1')   # only the first was bought
        ws = self.export(store)[0].active
        self.assertEqual([self.cells(ws, r, 'RX') for r in (2, 3)], [[5, '111-1'], [0, None]])
        self.assertEqual([ws[f'AA{r}'].value for r in (2, 3)], [
            'Purchased · no tracking yet', 'This item is not bought, only the others of the order'])
        self.bought(order, {**first, 'vendor_order_number': '111-1'},
                    {**second, 'vendor_order_number': '111-2'}, number='111-1, 111-2')
        for number in ('1', '2'):
            OrderTracking.objects.create(order=order, tracking_number=f'T{number}', vendor_order_number=f'111-{number}')
        ws = self.export(store)[0].active
        self.assertEqual([ws[f'AA{r}'].value for r in (2, 3)], ['Purchased · tracking T1', 'Purchased · tracking T2'])

    def test_text_from_the_marketplace_is_never_a_formula(self):
        store = self.store('etsy')
        self.add(store, ETSY_HEADER, etsy_row(title='"=HYPERLINK(1)"'))
        MarketplaceOrder.objects.update(edits_json={'name': {'value': '=1+1', 'was': 'Pat Example'}})
        ws = self.export(store)[0].active
        self.assertEqual([(ws[c].value, ws[c].data_type) for c in ('F2', 'I2', 'H2')],
                         [('=1+1', 's'), ('=HYPERLINK(1)', 's'), ('=D2', 'f')])

    def test_reverb_api_order_has_the_price_per_piece(self):
        store = self.store('reverb')
        MarketplaceOrder.objects.create(
            user=self.user, store=store, external_order_key='77', invoice_number='77', status=OrderStatus.PAID,
            line_items_json=[{'title': 'Capo', 'sku': 'C-1', 'quantity': 2, 'priceCents': 4000}],
            raw_response_json={'createdAt': '2026-11-05T22:00:00-06:00', 'shippingCents': 500, 'taxCents': 320,
                               '_reverb': {'amount_product_subtotal': {'amount': '40.00', 'amount_cents': 4000}}})
        ws = self.export(store)[0].active
        self.assertEqual(self.cells(ws, 2, 'BJKLM'), [datetime(2026, 11, 5), 2, 20, 5, 3.2])

    def test_no_orders_and_other_marketplaces(self):
        wb, disposition = self.export(self.store('etsy', 'New Shop'))
        self.assertEqual([c.value for c in wb.active[1]], HEADERS)
        self.assertIn('New Shop Orders.xlsx', disposition)
        wb, disposition = self.export(self.store('kogan', 'AU Shop'))
        self.assertEqual((wb.active['A1'].value, 'orders_AU_Shop.xlsx' in disposition), ('Invoice', True))
