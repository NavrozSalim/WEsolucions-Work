"""Add item ID: the user types the Amazon or eBay item of a "Not mapped" order. SKUs and items are made up."""
from decimal import Decimal
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import ProductMapping
from listings.auto_purchase_check import check_order
from listings.auto_purchase_jobs import AutoPurchaseError
from listings.models import Environment, MarketplaceOrder, OrderItemLink, OrderPurchaseCheck, OrderStatus
from listings.order_item_links import parse_item
from marketplace.models import Marketplace
from products.models import Product
from stores.auto_buy import set_auto_buy_entries
from stores.models import Store, StoreVendorPriceSettings
from vendor.models import Vendor

LIVE = 'listings.auto_purchase_check._live_price_stock'
QUEUE = 'listings.tasks.check_auto_purchase_orders.apply_async'
EBAY_ID, OTHER_ID, ASIN = '123456789012', '123456789999', 'B0TEST0001'


def live(price, stock):
    return {'price': Decimal(price), 'inventory': stock, 'source': 'live'}


class ParseItemTests(TestCase):
    def test_ids_and_links(self):
        ebay, amazon = f'https://www.ebay.com/itm/{EBAY_ID}', f'https://www.amazon.com/dp/{ASIN}'
        for text, want in (
            (ASIN, ('amazon', ASIN, amazon)), (' b0test0001 ', ('amazon', ASIN, amazon)),
            ('030640615X', ('amazon', '030640615X', 'https://www.amazon.com/dp/030640615X')),
            (EBAY_ID, ('ebay', EBAY_ID, ebay)), ('1234 5678 9012', ('ebay', EBAY_ID, ebay)),
            (f'https://www.amazon.com/Some-Thing/dp/{ASIN}/ref=sr_1_1?keywords=x', ('amazon', ASIN, amazon)),
            (f'amazon.com/gp/product/{ASIN}', ('amazon', ASIN, amazon)),
            (f'https://www.ebay.com/itm/Some-Thing/{EBAY_ID}?hash=abc', ('ebay', EBAY_ID, ebay)),
            (f'https://www.ebay.com/itm/{EBAY_ID}?var=555&hash=abc', ('ebay', EBAY_ID, f'{ebay}?var=555')),
            (f'https://www.ebay.com/itm/{EBAY_ID}?var=0', ('ebay', EBAY_ID, ebay)),
        ):
            self.assertEqual(parse_item(text), want, text)

    def test_anything_else_is_refused(self):
        for text in ('', None, 'GUITARHOOK', '12345', 'B0TEST', 'https://www.ebay.com/sch/i.html?_nkw=capo', 'http://[bad/',
                     f'https://www.amazon.com.au/dp/{ASIN}', f'https://amazon.com.example.org/dp/{ASIN}',
                     f'https://example.org/itm/{EBAY_ID}', f'javascript:alert(1)//ebay.com/itm/{EBAY_ID}'):
            with self.assertRaises(AutoPurchaseError, msg=text):
                parse_item(text)


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class ItemLinkTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='il', email='il@example.com', password='pass12345')
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        self.amazon = Vendor.objects.get_or_create(code='amazonus', defaults={'name': 'AmazonUS'})[0]
        self.ebay = Vendor.objects.get_or_create(code='ebayus', defaults={'name': 'EbayUS'})[0]
        self.store = self.make_store('Shop')
        sleeper = mock.patch('listings.auto_purchase_check.time.sleep')
        sleeper.start()
        self.addCleanup(sleeper.stop)

    def make_store(self, name, vendors=('amazon', 'ebay'), user=None):
        reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        store = Store.objects.create(user=user or self.user, name=name, region='USA', api_token='t', marketplace=reverb)
        set_auto_buy_entries(store, [(v, None) for v in vendors])
        for vendor in (self.amazon, self.ebay):
            StoreVendorPriceSettings.objects.create(store=store, vendor=vendor, marketplace_fees_percentage=Decimal('10'))
        return store

    def order(self, key='O1', *skus, store=None, checked=True, status=OrderStatus.PAID):
        order = MarketplaceOrder.objects.create(
            store=store or self.store, user=self.user, external_order_key=key, invoice_number=key, status=status,
            environment=Environment.PRODUCTION, raw_response_json={'source': 'order_file'},
            line_items_json=[{'sku': s, 'title': s, 'quantity': 1, 'priceCents': 3000} for s in skus or ('ARSL-1-U',)])
        if checked:
            check_order(order)
        return order

    def save(self, order, item, sku='ARSL-1-U', store=None, code=200):
        """Returns the answer and the ids of the orders that are checked again."""
        with mock.patch(QUEUE) as queue, self.captureOnCommitCallbacks(execute=True):
            res = self.c.post(f'/api/v1/stores/{(store or self.store).id}/orders/{order.id}/item-links/',
                              {'items': [{'sku': sku, 'item': item}]}, format='json')
        self.assertEqual(res.status_code, code, res.data)
        return res.data, set(queue.call_args.kwargs['args'][1]) if queue.called else set()

    def test_a_typed_item_makes_the_order_ready_to_buy(self):
        order = self.order()
        self.assertEqual(order.purchase_check.reasons, ['Not mapped: ARSL-1-U'])
        data, queued = self.save(order, EBAY_ID)
        self.assertEqual((data['message'], data['purchase_check']['status'], queued),
                         ('Saved. Checking this order again.', 'checking', {str(order.id)}))
        with mock.patch(LIVE, return_value=live('10.00', 4)) as page:
            check = check_order(order)
        self.assertEqual((page.call_args.args[0], page.call_args.args[2]), (f'https://www.ebay.com/itm/{EBAY_ID}', 'ebayus'))
        line = check.lines_json[0]
        self.assertEqual((check.status, check.earning_cents), ('buyable', 3000 - 300 - 1000))
        self.assertEqual((line['vendor_id'], line['vendor_url'], line['auto_buy_vendor'], line['linked']),
                         (EBAY_ID, f'https://www.ebay.com/itm/{EBAY_ID}', 'ebay', True))
        # nothing in the catalog: the price and stock sync must not touch the listing
        self.assertEqual((Product.objects.count(), ProductMapping.objects.count()), (0, 0))

    @mock.patch(LIVE, return_value=live('10.00', 4))
    def test_later_orders_with_the_sku_are_found_but_not_in_another_store(self, _page):
        self.save(self.order(), ASIN)
        self.assertEqual(self.order('O2', 'arsl-1-u').purchase_check.lines_json[0]['vendor_url'],
                         f'https://www.amazon.com/dp/{ASIN}')
        self.assertEqual(self.order('O3', store=self.make_store('Shop 2')).purchase_check.lines_json[0]['result'], 'not_mapped')

    @mock.patch(LIVE, return_value=live('10.00', 4))
    def test_open_orders_with_the_same_sku_are_checked_again(self, _page):
        order, same, other = self.order(), self.order('O2'), self.order('O3', 'ARSL-2-U')
        bought, shipped = self.order('O4'), self.order('O5', status=OrderStatus.SHIPPING_COMPLETE)
        OrderPurchaseCheck.objects.filter(order=bought).update(purchase_status='purchased')
        data, queued = self.save(order, EBAY_ID)
        self.assertEqual(queued, {str(order.id), str(same.id)})
        self.assertEqual(data['message'], 'Saved. Checking this order and 1 more order with the same SKU again.')
        self.assertEqual([OrderPurchaseCheck.objects.get(order=o).status for o in (other, bought, shipped)], ['blocked'] * 3)
        # a wrong number can be changed: an order that is ready to buy the old item is checked again first
        for o in (order, same):
            self.assertEqual(check_order(o).status, 'buyable')
        self.assertEqual(self.save(order, OTHER_ID)[1], {str(order.id), str(same.id)})
        self.assertEqual(OrderPurchaseCheck.objects.get(order=same).status, 'checking')
        self.assertEqual(check_order(same).lines_json[0]['vendor_id'], OTHER_ID)
        self.assertEqual(OrderItemLink.objects.count(), 1)

    @mock.patch(LIVE, return_value=live('10.00', 4))
    def test_the_catalog_goes_first(self, _page):
        order = self.order()
        self.save(order, EBAY_ID)
        product = Product.objects.create(vendor=self.amazon, vendor_sku=ASIN, owner=self.user,
                                         vendor_url=f'https://www.amazon.com/dp/{ASIN}')
        ProductMapping.objects.create(store=self.store, product=product, marketplace_child_sku='ARSL-1-U')
        line = check_order(order).lines_json[0]
        self.assertEqual((line['vendor_id'], 'linked' in line), (ASIN, False))
        self.save(order, EBAY_ID, code=409)   # mapped now: not the user's to type

    def test_what_cannot_be_saved(self):
        order = self.order()
        self.save(order, 'nonsense', code=400)
        self.save(order, EBAY_ID, sku='OTHER-SKU', code=409)
        self.save(order, EBAY_ID, sku='', code=400)
        amazon_only = self.make_store('Shop 2', vendors=('amazon',))
        data, _ = self.save(self.order('A1', store=amazon_only), EBAY_ID, store=amazon_only, code=400)
        self.assertIn('does not buy from eBay US', data['detail'])
        self.save(self.order('O2', status=OrderStatus.CANCELLED), EBAY_ID, code=409)
        self.save(self.order('O3', checked=False), EBAY_ID, code=409)
        for status in ('queued', 'purchasing', 'purchased'):
            OrderPurchaseCheck.objects.filter(order=order).update(purchase_status=status)
            self.save(order, EBAY_ID, code=409)
        self.assertEqual(OrderItemLink.objects.count(), 0)

    def test_two_items_are_saved_together_or_not_at_all(self):
        order = self.order('O1', 'ARSL-1-U', 'ARSL-2-U')
        url = f'/api/v1/stores/{self.store.id}/orders/{order.id}/item-links/'
        for second, code, count in (('wrong', 400, 0), (OTHER_ID, 200, 2)):
            with mock.patch(QUEUE):
                res = self.c.post(url, {'items': [{'sku': 'ARSL-1-U', 'item': ASIN}, {'sku': 'ARSL-2-U', 'item': second}]},
                                  format='json')
            self.assertEqual((res.status_code, OrderItemLink.objects.count()), (code, count))

    def test_another_account_cannot_save(self):
        order = self.order()
        self.c.force_authenticate(get_user_model().objects.create_user(username='x', email='x@example.com', password='pass12345'))
        self.save(order, EBAY_ID, code=404)
        self.assertEqual(OrderItemLink.objects.count(), 0)
