"""manage.py remove_us_orders: a fresh start for the US stores; a bought order that comes in again has a warning."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from listings.auto_purchase_check import check_payload, mark_checking
from listings.auto_purchase_jobs import PAID_WARNING, mark_purchased, process_all, start_purchase
from listings.models import (
    Environment, MarketplaceOrder, OrderItemLink, OrderPurchaseCheck, OrderStatus, OrderTracking, RemovedBoughtOrder,
)
from listings.order_file_import import etsy_fetch_wanted, import_order_file, store_today
from listings.order_retention import purge_expired_detached_orders
from listings.remove_orders import is_bought_before, warn_bought_before
from listings.test_us_order_files import ETSY_HEADER, REVERB_HEADER, csv_bytes, etsy_row, reverb_row
from listings.us_order_status import us_status
from marketplace.models import Marketplace
from stores.models import AutoOrderRun, PurchaseAccount, Store
from users.models import User


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class RemoveUsOrdersTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='own', email='own@example.com', password='pass12345')
        self.reverb, self.etsy, self.au = (
            self.store('Shop', 'reverb'), self.store('Shop-ETSY', 'etsy'), self.store('Shop AU', 'kogan', 'AU'))

    def store(self, name, code, region='USA', user=None):
        mp = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})[0]
        return Store.objects.create(user=user or self.user, name=name, region=region, api_token='t', marketplace=mp,
                                    auto_buy_vendor='amazon')

    def order(self, store, key, status=OrderStatus.PAID, **check):
        order = MarketplaceOrder.objects.create(
            store=store, external_order_key=key, invoice_number=key, environment=Environment.PRODUCTION, status=status)
        if check:
            OrderPurchaseCheck.objects.create(order=order, store=store, **check)
        return order

    def run_command(self, *answers):
        out = StringIO()
        with patch('builtins.input', side_effect=answers) as asked:
            call_command('remove_us_orders', stdout=out)
        self.assertEqual(asked.call_count, len(answers))
        return out.getvalue()

    def kept(self, store):
        return sorted(RemovedBoughtOrder.objects.filter(store=store).values_list('order_key', flat=True))

    def test_nothing_is_removed_without_the_word(self):
        self.order(self.reverb, '1', purchase_status='purchased')
        for answer in ('', 'y', 'remove', EOFError()):
            out = self.run_command(answer)
            self.assertIn('Shop (Reverb): 1 orders, 1 of them bought', out)
            self.assertIn('Nothing was removed.', out)
        self.assertEqual((self.reverb.marketplace_orders.count(), RemovedBoughtOrder.objects.count()), (1, 0))

    def test_all_us_orders_are_removed_and_bought_numbers_are_kept(self):
        self.order(self.reverb, 'new')
        self.order(self.reverb, 'ready', status='paid', purchase_status='')
        self.order(self.reverb, 'failed', purchase_status='failed', purchase_error='The item is out of stock.')
        self.order(self.reverb, 'bought', purchase_status='purchased')
        self.order(self.reverb, 'maybe', purchase_status='failed', purchase_error=PAID_WARNING)
        self.order(self.reverb, 'part', purchase_status='failed', lines_json=[{'sku': 'A', 'vendor_order_number': '1-2'}, {'sku': 'B'}])
        self.order(self.reverb, 'number', purchase_status='failed', vendor_order_number='1-3')
        OrderTracking.objects.create(order=self.order(self.reverb, 'tracked'), tracking_number='T1')
        self.order(self.etsy, '5000000001', status=OrderStatus.CANCELLED)
        au = self.order(self.au, 'au', purchase_status='purchased')
        link = OrderItemLink.objects.create(store=self.reverb, sku='A', vendor='amazon', item_id='B0TEST0001', url='https://x.test/')
        out = self.run_command('REMOVE')
        self.assertIn('Removed 9 orders. 5 bought order numbers are kept.', out)
        self.assertEqual([s.marketplace_orders.count() for s in (self.reverb, self.etsy, self.au)], [0, 0, 1])
        self.assertEqual(self.kept(self.reverb), ['bought', 'maybe', 'number', 'part', 'tracked'])
        self.assertEqual((self.kept(self.etsy), self.kept(self.au)), ([], []))
        self.assertFalse(OrderPurchaseCheck.objects.filter(store=self.reverb).exists())
        au.refresh_from_db()
        self.assertEqual((au.store, au.detached_at, au.purchase_check.store), (self.au, None, self.au))
        self.assertTrue(OrderItemLink.objects.filter(pk=link.pk).exists())  # the typed item IDs stay
        self.assertIn('The US stores have no orders.', self.run_command())

    def test_each_owner_is_asked_apart(self):
        other = User.objects.create_user(username='b', email='zz@example.com', password='pass12345')
        theirs = self.store('Theirs', 'etsy', user=other)
        self.order(self.reverb, '1')
        self.order(theirs, '2')
        self.assertIn('US stores of zz@example.com', self.run_command('REMOVE', ''))
        self.assertEqual((self.reverb.marketplace_orders.count(), theirs.marketplace_orders.count()), (0, 1))

    def test_jobs_of_the_laptops(self):
        order = self.order(self.reverb, 'waits', purchase_status='queued')
        self.order(self.etsy, '5000000001')
        job = AutoOrderRun.objects.create(store=self.reverb, kind='purchase', status='pending', marketplace_order_id=order.id)
        busy = AutoOrderRun.objects.create(store=self.etsy, kind='purchase', status='running')
        au = AutoOrderRun.objects.create(store=self.au, kind='purchase', status='running')
        with self.assertRaisesMessage(CommandError, 'A laptop is working on: Shop-ETSY (Buy one order)'):
            self.run_command('REMOVE')
        job.refresh_from_db()
        self.assertEqual((job.status, self.reverb.marketplace_orders.count(), self.etsy.marketplace_orders.count()), ('pending', 1, 1))
        AutoOrderRun.objects.filter(pk=busy.pk).update(status='finished')
        self.run_command('REMOVE')
        job.refresh_from_db()
        au.refresh_from_db()
        self.assertEqual((job.status, au.status, self.kept(self.reverb)), ('cancelled', 'running', []))

    def ready(self, *keys):
        """The check of these orders ended well: in stock, in profit."""
        PurchaseAccount.objects.get_or_create(user=self.user, name='us', vendor='amazon', region='USA')
        line = {'sku': 'A', 'quantity': 1, 'priceCents': 5000, 'vendor_url': 'https://www.amazon.com/dp/B0TEST0001',
                'vendor_id': 'B0TEST0001', 'vendor_price_cents': 2000}
        OrderPurchaseCheck.objects.filter(order__external_order_key__in=keys).update(
            status='buyable', lines_json=[line], checked_at=timezone.now(), earning_cents=1000, cost_cents=2000)

    def test_a_fetch_takes_every_open_order_again_also_the_bought_ones(self):
        today = store_today(self.etsy)
        self.order(self.reverb, '90000001', purchase_status='purchased')
        self.order(self.reverb, '90000002')
        self.order(self.etsy, '5000000001', purchase_status='purchased')
        self.run_command('REMOVE')
        self.assertEqual(etsy_fetch_wanted(self.etsy)['known'], [])     # the laptop opens it too
        day = today.strftime('%d/%m/%Y')
        files = (
            (self.reverb, '90000001', ['90000001', '90000002', '90000003'], csv_bytes(
                REVERB_HEADER, *(reverb_row(order_id=f'9000000{i}', day=today.isoformat()) for i in (1, 2, 3)))),
            (self.etsy, '5000000001', ['5000000001', '5000000002'], csv_bytes(
                ETSY_HEADER, etsy_row(order_id='5000000001', day=day), etsy_row(order_id='5000000002', day=day))),
        )
        for store, bought, keys, data in files:
            with self.subTest(store.name):
                res = import_order_file(store, self.user, 'orders.csv', data, fetched=True)
                self.assertEqual((res['created'], res['in_file'], len(res['order_ids'])), (len(keys), len(keys), len(keys)))
                self.assertIn(f'Bought before the orders were removed: 1 ({bought}). They are not bought by themselves', res['message'])
                self.assertEqual(sorted(store.marketplace_orders.values_list('external_order_key', 'status')),
                                 [(k, 'paid') for k in keys])
                mark_checking(store, res['order_ids'])      # it is checked as every new order
                checks = {c.order.external_order_key: c for c in OrderPurchaseCheck.objects.filter(store=store)}
                self.assertEqual({k: (c.status, is_bought_before(c)) for k, c in checks.items()},
                                 {k: ('checking', k == bought) for k in keys})
                shown = check_payload(checks[bought])
                self.assertEqual((shown['bought_before'], shown['may_be_paid'], shown['vendor_order_number']), (True, True, ''))
                self.assertEqual(us_status(checks[bought].order, checks[bought]), 'attention')
                self.ready(*keys)
                res = process_all(store, self.user)     # also Process selected and the schedule
                self.assertEqual((res['queued'], res['not_sent']), (len(keys) - 1, []))
                self.assertIn(f'1 order(s) left out because they may be paid already: check the vendor account, '
                              f'then click Process on the order: {bought}.', res['message'])
                again = import_order_file(store, self.user, 'orders.csv', data, fetched=True)
                self.assertEqual((again['created'], store.marketplace_orders.count()), (0, len(keys)))

    def test_only_its_own_process_button_buys_it_again(self):
        self.order(self.reverb, '1', purchase_status='purchased')
        self.run_command('REMOVE')
        again = self.order(self.reverb, '1', status='paid', purchase_status='')     # came in without the warning
        self.ready('1')
        self.assertIn('bought before the orders were removed', process_all(self.reverb, self.user)['not_sent'][0])
        again = MarketplaceOrder.objects.get(pk=again.pk)
        self.assertTrue(is_bought_before(again.purchase_check))
        self.assertEqual(process_all(self.reverb, self.user)['queued'], 0)
        run = start_purchase(again, self.user)
        again.purchase_check.refresh_from_db()
        self.assertEqual((again.purchase_check.purchase_status, again.purchase_check.purchase_run_id, self.kept(self.reverb)),
                         ('queued', run.id, []))    # from now on a normal order

    def test_it_can_be_marked_as_purchased(self):
        self.order(self.reverb, '1', purchase_status='purchased')
        self.run_command('REMOVE')
        again = self.order(self.reverb, '1')
        warn_bought_before(again)
        check = mark_purchased(again, self.user, '111-222')
        self.assertEqual((check.purchase_status, check.vendor_order_number, is_bought_before(check)), ('purchased', '111-222', False))
        warn_bought_before(again)       # a bought order keeps what it is
        self.assertEqual(OrderPurchaseCheck.objects.get(order=again).purchase_status, 'purchased')

    def test_removed_orders_can_be_linked_back_for_some_days(self):
        self.order(self.reverb, '1', purchase_status='purchased', vendor_order_number='1-2')
        self.run_command('REMOVE')
        c = APIClient()
        c.force_authenticate(self.user)
        url = f'/api/v1/stores/{self.reverb.id}/orders/detached/'
        group = c.get(url).data['groups'][0]
        self.assertTrue(group['store_name'].startswith('Shop (removed '))
        self.assertEqual(c.post(url, {'store_name': group['store_name']}, format='json').data['linked'], 1)
        check = self.reverb.marketplace_orders.get().purchase_check
        self.assertEqual((check.store, check.vendor_order_number, self.kept(self.reverb)), (self.reverb, '1-2', []))
        self.run_command('REMOVE')
        MarketplaceOrder.objects.update(detached_at=timezone.now() - timedelta(days=8))
        purge_expired_detached_orders()
        self.assertEqual((MarketplaceOrder.objects.count(), self.kept(self.reverb)), (0, ['1']))
