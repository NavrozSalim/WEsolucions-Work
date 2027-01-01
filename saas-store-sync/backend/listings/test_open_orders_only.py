"""US stores that are connected to Reverb or Etsy directly: only orders that wait for shipment come in, and every one of them."""
from datetime import timedelta
from io import StringIO
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone

from listings import order_service
from listings.models import Environment, MarketplaceOrder, OrderPurchaseCheck, OrderShipment, OrderStatus, OrderTracking
from listings.order_retention import detached_groups, link_detached_orders
from marketplace.models import Marketplace
from store_adapters.etsy_adapter import EtsyAdapter
from store_adapters.reverb_adapter import ReverbAdapter
from stores.models import Store
from users.models import User


def reverb_raw(key, status):
    return {'order_number': key, 'status': status, 'sku': 'A', 'title': 'Item A', 'quantity': 1,
            'total': {'amount_cents': 1000, 'currency': 'USD'}, 'buyer_name': 'Buyer'}


def etsy_raw(key, **flags):
    return {'receipt_id': key, 'was_paid': True, 'created_timestamp': 1790000000, 'name': 'Buyer', 'transactions': [], **flags}


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
@patch('listings.auto_purchase_check.queue_purchase_checks', return_value={'queued': 0})
class OpenOrdersOnlyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='own', email='own@example.com', password='pass12345')

    def store(self, code='reverb', region='USA', vendor='amazon', **more):
        mp = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})[0]
        return Store.objects.create(user=self.user, name=f'{code} {region} {vendor}', region=region, api_token='t', marketplace=mp,
                                    auto_buy_vendor=vendor, management_mode='full_store', **more)

    def order(self, store, key, status, **more):
        return MarketplaceOrder.objects.create(
            store=store, external_order_key=key, invoice_number=key, environment=Environment.PRODUCTION, status=status, **more)

    def saved(self, store):
        return dict(MarketplaceOrder.objects.filter(store=store).values_list('external_order_key', 'status'))

    def fetch(self, store, waiting, changed):
        adapter = MagicMock()
        adapter.iter_orders_selling_all.side_effect = lambda endpoint='all', **days: iter(
            waiting if endpoint == 'awaiting_shipment' else changed)
        with patch('listings.reverb.orders.get_adapter', return_value=adapter):
            res = order_service.fetch(self.user, store)
        return res, [c.kwargs for c in adapter.iter_orders_selling_all.call_args_list]

    def test_reverb_takes_every_order_that_waits_for_shipment_and_no_other(self, _queue):
        store = self.store()
        waiting = [reverb_raw('1', 'paid'), reverb_raw('2', 'paid'), reverb_raw('3', 'payment_pending')]
        changed = [*waiting, *(reverb_raw(str(10 + i), s) for i, s in enumerate(
            ('shipped', 'received', 'refunded', 'cancelled', 'unpaid', 'picked_up')))]
        res, calls = self.fetch(store, waiting, changed)
        self.assertEqual(self.saved(store), {'1': 'paid', '2': 'paid'})
        self.assertEqual((res['ok'], res['message']), (True, 'Reverb: 2 order(s) awaiting shipment. 2 new, 0 already here.'))
        self.assertEqual(calls[0], {'endpoint': 'awaiting_shipment'})   # whatever its date
        # Later: 1 is shipped, 2 is refunded, 4 is new; an order that is not here does not come in when it changes.
        res, _ = self.fetch(store, [reverb_raw('4', 'paid')], [
            reverb_raw('1', 'shipped'), reverb_raw('2', 'refunded'), reverb_raw('4', 'paid'), reverb_raw('10', 'received')])
        self.assertEqual(self.saved(store), {'1': 'sent', '2': 'refunded', '4': 'paid'})
        self.assertEqual(res['message'], 'Reverb: 1 order(s) awaiting shipment. 1 new, 0 already here.')

    def test_other_stores_stay_as_they_are(self, _queue):
        for store in (self.store(region='AU', vendor='amazon_au'), self.store(vendor='')):
            res, calls = self.fetch(store, [], [reverb_raw('1', 'paid'), reverb_raw('2', 'received')])
            self.assertEqual(self.saved(store), {'1': 'paid', '2': 'shipping_complete'})
            self.assertEqual((len(calls), res['message']), (1, 'Retrieved 2 order(s) from Reverb.'))

    def test_etsy_takes_every_order_that_waits_for_shipment_and_no_other(self, _queue):
        store = self.store('etsy')
        self.order(store, '7', OrderStatus.PAID)
        adapter = MagicMock()
        adapter.get_shop_receipts.side_effect = lambda was_shipped=None, **q: {'results': (
            [etsy_raw(1), etsy_raw(2, is_refunded=True)] if was_shipped is False else
            [etsy_raw(1), etsy_raw(3, was_shipped=True), etsy_raw(7, was_shipped=True)])}
        with patch('listings.etsy.orders.get_adapter', return_value=adapter):
            res = order_service.fetch(self.user, store)
        self.assertEqual(self.saved(store), {'1': 'paid', '7': 'sent'})
        self.assertEqual(res['message'], 'Etsy: 1 order(s) awaiting shipment. 1 new, 0 already here.')
        self.assertNotIn('min_created', adapter.get_shop_receipts.call_args_list[0].kwargs)

    def test_what_is_asked_from_the_marketplace(self, _queue):
        reverb = ReverbAdapter.__new__(ReverbAdapter)
        with patch.object(ReverbAdapter, '_request', return_value={'orders': [reverb_raw('1', 'paid')]}) as asked:
            self.assertEqual(len(list(reverb.iter_orders_selling_all(endpoint='awaiting_shipment'))), 1)
        self.assertEqual(asked.call_args.args[:2], ('GET', '/api/my/orders/selling/awaiting_shipment'))
        etsy = EtsyAdapter.__new__(EtsyAdapter)
        with patch.object(EtsyAdapter, '_request', return_value={}) as asked, \
                patch.object(EtsyAdapter, 'resolve_shop_id', return_value=5):
            etsy.get_shop_receipts(was_shipped=False, was_canceled=False)
        self.assertEqual(asked.call_args.kwargs['params'], {
            'limit': 100, 'offset': 0, 'was_paid': 'true', 'was_shipped': 'false', 'was_canceled': 'false'})

    def run_command(self, answer):
        out = StringIO()
        with patch('builtins.input', return_value=answer):
            call_command('remove_us_orders', '--not-open', stdout=out)
        return out.getvalue()

    def test_orders_that_are_not_open_can_be_removed(self, _queue):
        mms, au, temu = self.store(), self.store(region='AU', vendor='amazon_au'), self.store('temu')
        for i, status in enumerate((OrderStatus.SENT, OrderStatus.SHIPPING_COMPLETE, OrderStatus.REFUNDED, OrderStatus.CANCELLED,
                                    OrderStatus.NEW)):
            self.order(mms, f'1{i}', status)
            self.order(au, f'1{i}', status)
            self.order(temu, f'1{i}', status)
        # These stay: open, uploaded for the record, bought, waiting to be bought, tracked or shipped here, not paid (file).
        self.order(mms, 'open', OrderStatus.PAID)
        self.order(mms, 'history', OrderStatus.SHIPPING_COMPLETE, is_history=True)
        for state in ('purchased', 'queued'):
            OrderPurchaseCheck.objects.create(order=self.order(mms, state, OrderStatus.SENT), store=mms, purchase_status=state)
        OrderTracking.objects.create(order=self.order(mms, 'tracked', OrderStatus.SENT), tracking_number='T1')
        OrderShipment.objects.create(order=self.order(mms, 'shipped here', OrderStatus.SENT))
        self.order(mms, 'file', OrderStatus.NEW, raw_response_json={'source': 'order_file'})
        kept = {'open', 'history', 'purchased', 'queued', 'tracked', 'shipped here', 'file'}
        out = self.run_command('')
        self.assertIn('reverb USA amazon (Reverb): 5 of 12 orders (2 shipped, 1 cancelled, 1 not paid, 1 refunded)', out)
        self.assertIn('Nothing was removed.', out)
        self.assertEqual(mms.marketplace_orders.count(), 12)
        self.assertIn('Removed 5 orders.', self.run_command('REMOVE'))
        self.assertEqual((set(self.saved(mms)), au.marketplace_orders.count(), temu.marketplace_orders.count()), (kept, 5, 5))
        self.assertIn('The US stores have no such orders.', self.run_command('REMOVE'))
        name = detached_groups(self.user)[0]['store_name']
        self.assertTrue(name.startswith('reverb USA amazon (not open, removed '))
        self.assertEqual(link_detached_orders(self.user, mms, name)['linked'], 5)
