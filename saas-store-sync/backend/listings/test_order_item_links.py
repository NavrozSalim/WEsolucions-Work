"""Add item ID: the user types the Amazon or eBay item of a "Not mapped" order. SKUs and items are made up."""
from decimal import Decimal
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import ProductMapping
from listings.auto_purchase_check import apply_laptop_readings, can_force, check_order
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


REFUSED = {'error_code': 'blocked', 'error_message': 'Pardon our interruption', 'source': 'live'}
LAPTOP = 'listings.auto_purchase_jobs.start_product_read'


def live(price, stock):
    return {'price': Decimal(price), 'inventory': stock, 'source': 'live'}


def pages(**by_id):
    """The vendor pages: what the scraper reads for the item whose ID is in the link."""
    def read(url, *_args):
        return dict(next(got for item_id, got in by_id.items() if url.endswith(item_id.lstrip('_'))))
    return mock.patch(LIVE, side_effect=read)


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
        self.assertEqual((line['vendor_id'], 'linked' in line), (ASIN, False))   # what was typed before is not used any more
        self.save(order, OTHER_ID)     # from a page that did not know the catalog product yet: an alternative of it
        self.assertEqual([it['item_id'] for it in check_order(order).lines_json[0]['link_items']], [ASIN, OTHER_ID])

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

    # ------------------------------------------------------------------ alternatives

    def save_all(self, order, item, alternatives, code=200, queued=False):
        with mock.patch(QUEUE) as queue, self.captureOnCommitCallbacks(execute=True):
            res = self.c.post(f'/api/v1/stores/{self.store.id}/orders/{order.id}/item-links/',
                              {'items': [{'sku': 'ARSL-1-U', 'item': item, 'alternatives': alternatives}]}, format='json')
        self.assertEqual(res.status_code, code, res.data)
        return (res.data, set(queue.call_args.kwargs['args'][1])) if queued else res.data

    def checked(self, order, **found):
        with pages(**{f'_{k.lstrip("_")}': v for k, v in found.items()}) as page:
            check = check_order(order)
        return check, check.lines_json[0], page.call_count

    def test_the_order_knows_its_items_at_once(self):
        order, same = self.order(), self.order('O2')
        line = self.save_all(order, ASIN, [EBAY_ID])['purchase_check']['lines'][0]
        want = [{'vendor': 'amazon', 'item_id': ASIN, 'url': f'https://www.amazon.com/dp/{ASIN}'},
                {'vendor': 'ebay', 'item_id': EBAY_ID, 'url': f'https://www.ebay.com/itm/{EBAY_ID}'}]
        self.assertEqual((line['linked'], line['link_items']), (True, want))
        self.assertEqual(OrderPurchaseCheck.objects.get(order=same).lines_json[0]['link_items'], want)

    def test_the_alternative_is_only_used_when_the_first_item_cannot_be_bought(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        check, line, opened = self.checked(order, **{ASIN: live('10.00', 4), EBAY_ID: live('5.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], line['item_no'], opened), ('buyable', ASIN, 0, 1))
        for first, why in ((live('10.00', 0), 'out of stock'), (live('29.00', 4), 'loss'),
                           ({'price': Decimal('10'), 'inventory': None}, 'stock unknown'), (REFUSED, 'page not read')):
            with self.subTest(why=why):
                check, line, _ = self.checked(order, **{ASIN: first, EBAY_ID: live('12.00', 4)})
                self.assertEqual((check.status, check.reasons, check.earning_cents), ('buyable', [], 3000 - 300 - 1200))
                self.assertEqual((line['vendor_id'], line['auto_buy_vendor'], line['item_no'], 'options' in line),
                                 (EBAY_ID, 'ebay', 1, False))
                self.assertEqual([(t['vendor_id'], t['why']) for t in line['tried']], [(ASIN, why)])

    def changed(self, asin='B0TEST0002'):
        return {**live('5.00', 9), 'page_asin': asin}

    def test_another_product_on_the_amazon_page_is_not_ready_to_buy(self):
        product = Product.objects.create(vendor=self.amazon, vendor_sku=ASIN, owner=self.user,
                                         vendor_url=f'https://www.amazon.com/dp/{ASIN}')
        ProductMapping.objects.create(store=self.store, product=product, marketplace_child_sku='ARSL-1-U')
        check, line, opened = self.checked(self.order(), **{ASIN: self.changed()})
        self.assertEqual((check.status, line['result'], opened), ('blocked', 'other_product', 2))     # it looks once more
        self.assertEqual(check.reasons, [
            f'Product changed: ARSL-1-U (the link has ASIN {ASIN}, Amazon opens B0TEST0002 now; if it is the right product, '
            'click Add alternative and type B0TEST0002)'])
        self.assertEqual(line['opens'], 'B0TEST0002')
        # the other product's price and stock are not used, and Force process cannot buy it
        self.assertEqual((line['vendor_price_cents'], line['vendor_stock'], check.earning_cents, can_force(check)),
                         (None, None, None, False))
        with mock.patch(LAPTOP) as laptop, pages(**{f'_{ASIN}': self.changed()}):
            self.assertEqual(check_order(order=check.order, retry_round=0).status, 'blocked')
        laptop.assert_not_called()      # the page was read: nothing for the laptop to do
        for asin in (ASIN, ASIN.lower(), None, ''):   # the right product, or the page does not say
            self.assertEqual(self.checked(check.order, **{ASIN: self.changed(asin)})[0].status, 'buyable')

    # ------------------------------------------------------------------ alternatives of a catalog product

    def mapped(self, vendor_sku='CAT-1', url=f'https://www.amazon.com/dp/{ASIN}'):
        product = Product.objects.create(vendor=self.amazon, vendor_sku=vendor_sku, owner=self.user, vendor_url=url)
        return ProductMapping.objects.create(store=self.store, product=product, marketplace_child_sku='ARSL-1-U')

    def test_every_order_that_is_not_bought_can_have_an_alternative(self):
        self.mapped()
        order, same, bought = self.order(), self.order('O2'), self.order('O3')
        for found, want in ((live('10.00', 4), 'buyable'), (live('10.00', 0), 'blocked'), (self.changed(), 'blocked'),
                            (live('40.00', 4), 'blocked'), (REFUSED, 'blocked')):
            OrderItemLink.objects.all().delete()
            for o in (order, same):
                self.assertEqual(self.checked(o, **{ASIN: found})[0].status, want, found)
            OrderPurchaseCheck.objects.filter(order=bought).update(purchase_status='purchased')
            data, queued = self.save_all(order, 'catalog', [EBAY_ID], queued=True)
            self.assertEqual(queued, {str(order.id), str(same.id)})   # the other order is ready too, and knows it at once
            for o in (order, same):
                line = OrderPurchaseCheck.objects.get(order=o).lines_json[0]
                self.assertEqual([it['item_id'] for it in line['link_items']], ['CAT-1', EBAY_ID])
            self.assertNotIn('linked', OrderPurchaseCheck.objects.get(order=bought).lines_json[0])
            self.save_all(bought, 'catalog', [EBAY_ID], code=409)
        # in stock: the catalog product is bought, the alternative is only kept for later
        check, line, opened = self.checked(order, **{ASIN: live('10.00', 4), EBAY_ID: live('5.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], opened), ('buyable', 'CAT-1', 1))

    def test_an_alternative_for_a_product_of_a_vendor_this_store_does_not_buy_from(self):
        product = Product.objects.create(vendor=self.ebay, vendor_sku='CAT-2', owner=self.user,
                                         vendor_url=f'https://www.ebay.com/itm/{EBAY_ID}')
        ProductMapping.objects.create(store=self.store, product=product, marketplace_child_sku='ARSL-1-U')
        set_auto_buy_entries(self.store, [('amazon', None)])
        order = self.order()
        self.assertEqual(order.purchase_check.lines_json[0]['result'], 'other_vendor')
        self.save_all(order, 'catalog', [ASIN])
        check, line, _ = self.checked(order, **{ASIN: live('10.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], line['tried'][0]['why']), ('buyable', ASIN, 'not a vendor of this store'))

    def test_the_catalog_product_stays_first_and_the_alternative_is_bought_when_it_cannot(self):
        mapping = self.mapped()
        order, same = self.order(), self.order('O2')
        for o in (order, same):
            self.checked(o, **{ASIN: live('10.00', 0)})
        data, queued = self.save_all(order, 'catalog', [EBAY_ID], queued=True)
        self.assertEqual(queued, {str(order.id), str(same.id)})
        catalog = {'catalog': True, 'vendor_name': self.amazon.name, 'item_id': 'CAT-1', 'url': f'https://www.amazon.com/dp/{ASIN}'}
        ebay = {'vendor': 'ebay', 'item_id': EBAY_ID, 'url': f'https://www.ebay.com/itm/{EBAY_ID}'}
        for o in (order, same):   # shown at once
            line = OrderPurchaseCheck.objects.get(order=o).lines_json[0]
            self.assertEqual((line['linked'], line['link_items']), (True, [catalog, ebay]))
        check, line, _ = self.checked(order, **{ASIN: live('10.00', 0), EBAY_ID: live('12.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], line['item_no'], line['link_items']), ('buyable', EBAY_ID, 1, [catalog, ebay]))
        self.assertEqual([(t['vendor_id'], t['why']) for t in line['tried']], [('CAT-1', 'out of stock')])
        check, line, opened = self.checked(order, **{ASIN: live('10.00', 4), EBAY_ID: live('5.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], line['item_no'], line['mapping_id'], opened),
                         ('buyable', 'CAT-1', 0, str(mapping.id), 1))
        mapping.delete()    # not in the catalog any more: the typed item is what is left
        self.assertEqual(self.checked(order, **{EBAY_ID: live('12.00', 4)})[1]['link_items'], [ebay])
        self.assertEqual((Product.objects.count(), ProductMapping.objects.count()), (1, 0))

    def test_the_new_asin_of_a_changed_product_is_the_alternative(self):
        self.mapped()
        order = self.order()
        self.checked(order, **{ASIN: self.changed()})
        self.save_all(order, 'catalog', ['B0TEST0002'])
        check, line, _ = self.checked(order, **{ASIN: self.changed(), 'B0TEST0002': {**live('12.00', 4), 'page_asin': 'B0TEST0002'}})
        self.assertEqual((check.status, line['vendor_url']), ('buyable', 'https://www.amazon.com/dp/B0TEST0002'))
        self.assertEqual([(t['vendor_id'], t['why']) for t in line['tried']], [('CAT-1', 'another product opens')])

    def test_an_alternative_can_be_put_before_the_catalog_product_and_removed(self):
        self.mapped()
        order = self.order()
        self.checked(order, **{ASIN: live('10.00', 0)})
        self.save_all(order, EBAY_ID, ['catalog'])
        check, line, opened = self.checked(order, **{EBAY_ID: live('12.00', 4), ASIN: live('10.00', 4)})
        self.assertEqual((line['vendor_id'], line['item_no'], opened), (EBAY_ID, 0, 1))
        check, line, _ = self.checked(order, **{EBAY_ID: live('12.00', 0), ASIN: live('10.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], line['item_no']), ('buyable', 'CAT-1', 1))
        line = self.save_all(order, 'catalog', [])['purchase_check']['lines'][0]
        self.assertEqual(('linked' in line, OrderItemLink.objects.count()), (False, 0))
        self.assertNotIn('linked', self.checked(order, **{ASIN: live('10.00', 4)})[1])

    def test_alternatives_of_a_catalog_product_that_cannot_be_saved(self):
        self.mapped(url=f'https://www.amazon.com/Some-Thing/dp/{ASIN}?th=1')
        order = self.order()
        with mock.patch(LIVE, return_value=live('10.00', 0)):
            check_order(order)
        for items, text in (([ASIN], 'twice'), ([EBAY_ID, EBAY_ID], 'twice'), (['nonsense'], 'Type an Amazon ASIN'),
                            ([f'12345678901{n}' for n in range(5)], '5 items at most')):
            self.assertIn(text, self.save_all(order, 'catalog', items, code=400)['detail'])
        self.assertEqual(OrderItemLink.objects.count(), 0)

    def test_the_laptop_reads_the_catalog_product_before_its_alternative(self):
        self.mapped()
        order = self.order()
        self.checked(order, **{ASIN: live('10.00', 0)})
        self.save_all(order, 'catalog', [EBAY_ID])
        with mock.patch(LAPTOP) as laptop, pages(**{f'_{ASIN}': REFUSED, f'_{EBAY_ID}': live('12.00', 4)}):
            check = check_order(order, retry_round=0)
            self.assertEqual((check.status, laptop.call_args.args[1][0]['vendor_id']), ('checking', 'CAT-1'))
            apply_laptop_readings(order, check, [{'sku': 'ARSL-1-U', 'status': 'product_read', 'vendor_price': '10', 'stock_seen': 0}])
        self.assertEqual((check.status, check.lines_json[0]['vendor_id'], laptop.call_count), ('buyable', EBAY_ID, 1))

    def test_an_alternative_is_used_when_amazon_opens_another_product(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        check, line, _ = self.checked(order, **{ASIN: self.changed(), EBAY_ID: {**live('12.00', 4), 'page_asin': 'B0TEST0002'}})
        self.assertEqual((check.status, line['vendor_id']), ('buyable', EBAY_ID))   # only Amazon links have an ASIN
        self.assertEqual([(t['vendor_id'], t['why']) for t in line['tried']], [(ASIN, 'another product opens')])

    def test_the_laptop_says_that_another_product_opened(self):
        order = self.order()
        self.save(order, ASIN)
        with mock.patch(LAPTOP), mock.patch(LIVE, return_value=dict(REFUSED)):
            check = check_order(order, retry_round=0)
        apply_laptop_readings(order, check, [{'sku': 'ARSL-1-U', 'status': 'failed', 'error': (
            f'Amazon opened ASIN B0TEST0002, this order needs {ASIN}; its price was not used')}])
        self.assertEqual((check.status, check.lines_json[0]['result']), ('blocked', 'other_product'))
        self.assertIn(f'the link has ASIN {ASIN}, Amazon opens B0TEST0002 now', check.reasons[0])

    def test_when_no_item_can_be_bought_the_order_says_it_of_each(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        check, line, _ = self.checked(order, **{ASIN: live('10.00', 0), EBAY_ID: live('10.00', 0)})
        self.assertEqual((check.status, line['vendor_id']), ('blocked', ASIN))
        self.assertEqual(check.reasons, [
            'Out of stock: ARSL-1-U (Vendor stock 0, order needs 1.)'
            f'. Not possible either: {self.ebay.name} {EBAY_ID} (out of stock)'])
        # two losses: the smaller one, which Force process can buy
        check, line, _ = self.checked(order, **{ASIN: live('40.00', 4), EBAY_ID: live('30.00', 4)})
        self.assertEqual((check.status, line['vendor_id'], check.earning_cents), ('blocked', EBAY_ID, -300))
        self.assertEqual([r.split(':')[0] for r in check.reasons], ['Loss'])

    def test_the_laptop_reads_the_first_item_before_an_alternative_is_taken(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        for stock, want in ((5, (ASIN, 0)), (0, (EBAY_ID, 1))):
            with mock.patch(LAPTOP) as laptop, pages(**{f'_{ASIN}': REFUSED, f'_{EBAY_ID}': live('12.00', 4)}):
                check = check_order(order, retry_round=0)
                self.assertEqual((check.status, laptop.call_args.args[1][0]['vendor_id']), ('checking', ASIN))
                apply_laptop_readings(order, check, [{'sku': 'ARSL-1-U', 'status': 'product_read', 'vendor_price': '10',
                                                      'stock_seen': stock}])
            line = check.lines_json[0]
            self.assertEqual((check.status, (line['vendor_id'], line['item_no']), laptop.call_count), ('buyable', want, 1))

    def test_the_laptop_also_reads_the_alternative_when_the_scraper_could_not(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        sold_out = [{'sku': 'ARSL-1-U', 'status': 'product_read', 'vendor_price': '10', 'stock_seen': 0}]
        in_stock = [{'sku': 'ARSL-1-U', 'status': 'product_read', 'vendor_price': '12', 'stock_seen': 3}]
        for answer, want in ((in_stock, ('buyable', EBAY_ID)), (sold_out, ('blocked', ASIN)), ([], ('blocked', ASIN))):
            with mock.patch(LAPTOP) as laptop, mock.patch(LIVE, return_value=dict(REFUSED)):
                check = check_order(order, retry_round=0)
                apply_laptop_readings(order, check, sold_out)
                self.assertEqual((check.status, laptop.call_args.args[1][0]['vendor_id']), ('checking', EBAY_ID))
                apply_laptop_readings(order, check, answer)
            self.assertEqual((check.status, check.lines_json[0]['vendor_id'], laptop.call_count), (*want, 2))
            self.assertNotIn('options', check.lines_json[0])

    def test_without_a_laptop_the_alternative_is_used_at_once_and_a_refused_page_is_tried_again(self):
        order = self.order()
        self.save_all(order, ASIN, [EBAY_ID])
        for other, want in ((live('12.00', 4), 'buyable'), (live('12.00', 0), 'checking')):
            with mock.patch(LAPTOP, return_value=None), pages(**{f'_{ASIN}': REFUSED, f'_{EBAY_ID}': other}):
                self.assertEqual(check_order(order, retry_round=0).status, want)

    def test_alternatives_are_kept_changed_and_removed(self):
        order = self.order()
        items = lambda: [it['item_id'] for it in OrderItemLink.objects.get().items()]  # noqa: E731
        self.save_all(order, ASIN, [EBAY_ID, OTHER_ID])
        self.save(order, 'B0TEST0002')                  # only the first is changed
        self.assertEqual(items(), ['B0TEST0002', EBAY_ID, OTHER_ID])
        self.save(order, OTHER_ID)                      # an alternative becomes the first
        self.assertEqual(items(), [OTHER_ID, EBAY_ID])
        self.save_all(order, OTHER_ID, [])
        self.assertEqual(items(), [OTHER_ID])

    def test_alternatives_that_cannot_be_saved(self):
        order = self.order()
        self.assertIn('twice', self.save_all(order, ASIN, [f'https://www.amazon.com/dp/{ASIN}'], code=400)['detail'])
        self.save_all(order, ASIN, ['nonsense'], code=400)
        self.assertIn('5 items', self.save_all(order, ASIN, [f'12345678901{n}' for n in range(5)], code=400)['detail'])
        set_auto_buy_entries(self.store, [('amazon', None)])
        self.assertIn('does not buy from eBay US', self.save_all(order, ASIN, [EBAY_ID], code=400)['detail'])
        self.assertEqual(OrderItemLink.objects.count(), 0)

    def test_another_account_cannot_save(self):
        order = self.order()
        self.c.force_authenticate(get_user_model().objects.create_user(username='x', email='x@example.com', password='pass12345'))
        self.save(order, EBAY_ID, code=404)
        self.assertEqual(OrderItemLink.objects.count(), 0)
