"""Fetch laptops: one laptop per account downloads its own shop's Reverb orders file and never buys."""
import io
import re
import zipfile
from datetime import timedelta
from pathlib import Path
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
from listings.auto_purchase_check import mark_checking
from listings.auto_purchase_jobs import AutoPurchaseError, process_all, start_fetch, start_purchase
from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderTracking
from listings.order_file_import import store_today
from marketplace.models import Marketplace
from stores import order_bot_package
from stores.models import AutoOrderRun, Store

User = get_user_model()
NEXT = '/api/v1/ingest/order-bot/next-job/'
LAPTOPS = '/api/v1/fetch-laptops/'
HEADER = ('Order ID,SKU,Buyer Name,Order Source,Date,Quantity,Title,Order Status,Buyer Address 1,Buyer City,'
          'Buyer State,Buyer Postal Code,Buyer Country,Product Price')


def reverb_csv(*orders):
    """orders: (order id, status[, sku[, date]])."""
    rows = [f'{o[0]},{o[2] if len(o) > 2 else "GTR-1"},Ann Lee,reverb,{o[3] if len(o) > 3 else "12/20/2026"},1,Guitar,'
            f'{o[1]},1 Main St,Austin,TX,'
            f'78701,US,90.00' for o in orders]
    return SimpleUploadedFile('orders.csv', '\n'.join([HEADER, *rows]).encode())


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode(), FRONTEND_URL='https://app.example.com')
class FetchLaptopTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='fl', email='fl@example.com', password='pw12345678')
        self.reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        self.etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.wms = self.store('WMS')
        self.zak = self.store('ZAK')
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        queue = mock.patch('listings.auto_purchase_check.queue_purchase_checks', return_value={'queued': 1})
        self.queue = queue.start()
        self.addCleanup(queue.stop)

    def store(self, name, marketplace=None, user=None, **kw):
        return Store.objects.create(**{**dict(
            user=user or self.user, name=name, region='USA', api_token='t', marketplace=marketplace or self.reverb,
            auto_buy_vendor='amazon'), **kw})

    def laptop(self, raw):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        return c

    def set_up(self, account='WMS'):
        res = self.c.post(LAPTOPS, {'account': account}, format='json')
        self.assertEqual(res.status_code, 200, getattr(res, 'data', ''))
        text = res.content.decode('ascii')
        return self.laptop(re.search(r'SPH_TOKEN=([\w-]+)"', text)[1]), text, res

    def buying_laptop(self):
        import hashlib

        raw = 'buying-' + 'z' * 30
        IngestToken.objects.create(label='us-laptop', token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                   token_prefix=raw[:8], scopes=['order-bot'], created_by=self.user)
        return self.laptop(raw)

    def ask(self, laptop, **params):
        return laptop.get(NEXT, {'kinds': 'run,fetch_orders,purchase', 'regions': 'us', **params}).data

    def fetch_url(self, store=None):
        return f'/api/v1/stores/{(store or self.wms).id}/orders/fetch-file/'

    # ---------------------------------------------------------------- setup file and list

    def test_setup_file_for_an_account(self):
        _, text, res = self.set_up()
        self.assertIn('WMS-fetch-laptop-setup.bat', res['Content-Disposition'])
        self.assertIn('set "SPH_SERVER=https://app.example.com"\r\nset "SPH_TOKEN=', text)
        self.assertNotIn('{{', text)
        self.assertNotIn('\n', text.replace('\r\n', ''))
        token = IngestToken.objects.get()
        self.assertEqual((token.stores, token.scopes, token.created_by), (
            ['WMS', 'WMS-ETSY'], ['order-bot', 'order-fetch'], self.user))

    def test_setup_file_knows_the_marketplaces_of_the_account(self):
        self.store('WMS-ETSY', self.etsy)
        self.store('AHJ-ETSY', self.etsy)
        for account, shops in (('WMS', 'reverb,etsy'), ('ZAK', 'reverb'), ('AHJ', 'etsy')):
            text = self.c.post(LAPTOPS, {'account': account}, format='json').content.decode()
            self.assertIn(f'set "SPH_ACCOUNT={account}"\r\nset "SPH_SHOPS={shops}"\r\n', text)

    def test_new_setup_file_replaces_the_old_laptop_only_for_that_account(self):
        old, _, _ = self.set_up()
        zak, _, _ = self.set_up('ZAK')
        new, _, _ = self.set_up()
        self.assertEqual(old.get(NEXT).status_code, 403)
        self.assertEqual((new.get(NEXT).status_code, zak.get(NEXT).status_code), (200, 200))

    def test_only_own_us_auto_buy_accounts(self):
        other = User.objects.create_user(username='ot', email='ot@example.com', password='pw12345678')
        self.store('INHA', user=other)
        self.store('MANUAL', auto_buy_vendor='')
        self.store('WMS-ETSY', self.etsy)
        rows = self.c.get(LAPTOPS).data['accounts']
        self.assertEqual([r['account'] for r in rows], ['WMS', 'ZAK'])
        self.assertEqual([(s['name'], s['can_fetch']) for s in rows[0]['stores']], [('WMS', True), ('WMS-ETSY', True)])
        self.assertIsNone(rows[0]['laptop'])
        for account in ('INHA', 'MANUAL', '', 'x" & del'):
            self.assertEqual(self.c.post(LAPTOPS, {'account': account}, format='json').status_code, 400)
        self.assertFalse(IngestToken.objects.exists())

    def test_list_shows_the_laptop_and_removing_it_stops_it(self):
        laptop, _, _ = self.set_up()
        row = self.c.get(LAPTOPS).data['accounts'][0]['laptop']
        self.assertEqual((row['online'], row['seen_at']), (False, None))
        self.ask(laptop, version='a' * 40, shop='wms-music', profile='WMS Reverb')
        row = self.c.get(LAPTOPS).data['accounts'][0]['laptop']
        self.assertEqual((row['online'], row['version'], row['shop'], row['profile'], row['label']),
                         (True, 'aaaaaaa', 'wms-music', 'WMS Reverb', 'WMS fetch laptop'))
        other = APIClient()
        other.force_authenticate(User.objects.create_user(username='o2', email='o2@example.com', password='pw12345678'))
        self.assertEqual(other.delete(f"{LAPTOPS}{row['id']}/").status_code, 404)
        self.assertEqual(self.c.delete(f"{LAPTOPS}{row['id']}/").status_code, 204)
        self.assertEqual(laptop.get(NEXT).status_code, 403)

    # ---------------------------------------------------------------- who gets which job

    def test_fetch_goes_only_to_the_stores_own_laptop(self):
        buying = self.buying_laptop()
        wms, _, _ = self.set_up()
        zak, _, _ = self.set_up('ZAK')
        self.assertEqual(self.c.post(self.fetch_url()).status_code, 202)
        self.assertIsNone(self.ask(buying)['job_id'])
        self.assertIsNone(self.ask(zak)['job_id'])
        job = self.ask(wms)
        self.assertEqual((job['kind'], job['marketplace'], job['store_name']), ('fetch_orders', 'reverb', 'WMS'))
        self.assertEqual(zak.get(job['status_url']).status_code, 404)
        self.assertEqual(wms.get(job['status_url']).status_code, 200)

    def test_an_account_stays_online_without_taking_a_job(self):
        """One laptop fetches for several accounts: during a fetch of one, it reports for the others with kinds=none."""
        wms, _, _ = self.set_up()
        self.assertEqual(self.c.post(self.fetch_url()).status_code, 202)
        self.assertIsNone(self.ask(wms, kinds='none', shop='wms-music')['job_id'])
        row = self.c.get(LAPTOPS).data['accounts'][0]['laptop']
        self.assertEqual((row['online'], row['shop']), (True, 'wms-music'))
        self.assertEqual(self.ask(wms)['store_name'], 'WMS')  # the fetch still waits for its turn

    def test_fetch_laptop_never_gets_a_purchase_or_its_files(self):
        wms, _, _ = self.set_up()
        run = AutoOrderRun.objects.create(store=self.wms, user=self.user, account_name='a', vendor='amazon', place=True,
                                          marketplace='reverb', kind=AutoOrderRun.Kind.PURCHASE,
                                          status=AutoOrderRun.Status.PENDING)
        self.assertIsNone(self.ask(wms)['job_id'])
        for path in ('', 'file/orders/', 'file/accounts/'):
            self.assertEqual(wms.get(f'/api/v1/ingest/order-bot/jobs/{run.id}/{path}').status_code, 404)
        self.assertEqual(self.ask(self.buying_laptop())['job_id'], str(run.id))

    def test_fetch_laptop_does_not_make_the_buying_bot_look_online(self):
        wms, _, _ = self.set_up()
        self.ask(wms)
        data = self.c.get(self.fetch_url()).data
        self.assertFalse(data['laptop_online'])
        self.assertEqual((data['fetch_laptop']['set_up'], data['fetch_laptop']['online']), (True, True))
        self.assertEqual(self.c.get(self.fetch_url(self.zak)).data['fetch_laptop']['set_up'], False)

    # ---------------------------------------------------------------- Fetch

    def test_fetch_needs_a_laptop_and_says_when_it_is_off(self):
        res = self.c.post(self.fetch_url())
        self.assertEqual(res.status_code, 400)
        self.assertIn('No fetch laptop is set up for WMS', res.data['detail'])
        self.set_up()
        self.assertIn('WMS fetch laptop is off right now', self.c.post(self.fetch_url()).data['message'])

    def test_scheduled_ordering_does_not_fetch_reverb(self):
        self.set_up()
        with self.assertRaisesMessage(AutoPurchaseError, 'only when you click Fetch'):
            start_fetch(self.wms, self.user, scheduled=True)
        self.assertFalse(AutoOrderRun.objects.exists())

    def upload(self, laptop, *orders):
        self.c.post(self.fetch_url())
        job = self.ask(laptop)
        res = laptop.post(job['upload_url'], {'file': reverb_csv(*orders)}, format='multipart')
        laptop.post(job['complete_url'], {'exit_code': 0 if res.status_code == 200 else 1}, format='multipart')
        return res

    def test_fetched_file_adds_the_open_orders_and_buys_nothing(self):
        wms, _, _ = self.set_up()
        res = self.upload(wms, ('100', 'paid'), ('99', 'shipped'), ('98', 'shipped', ''))  # an old order without SKU
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(list(MarketplaceOrder.objects.values_list('store__name', 'external_order_key')), [('WMS', '100')])
        self.queue.assert_called_once()
        self.assertFalse(AutoOrderRun.objects.exclude(kind=AutoOrderRun.Kind.FETCH_ORDERS).exists())
        self.assertEqual(self.c.get(self.fetch_url()).data['fetch']['status'], 'finished')

    def test_etsy_store_is_fetched_by_the_accounts_laptop(self):
        etsy = self.store('WMS-ETSY', self.etsy)
        wms, _, _ = self.set_up()
        with self.assertRaisesMessage(AutoPurchaseError, 'Etsy orders are fetched only when you click Fetch'):
            start_fetch(etsy, self.user, scheduled=True)
        head = ('Order ID,Order Date,Ship By Date,Status,Buyer Name,Street Address,City,State,ZIP Code,Country,'
                'Item Title,SKU,Quantity,Item Price\r\n')
        def row(key, ago, status='Open'):
            day = (store_today(etsy) - timedelta(days=ago)).strftime('%d/%m/%Y') if ago is not None else ''
            return f'{key},{day},,{status},Test Buyer,"12 Main St, Apt 4",Springfield,IL,62704,,Stand,A1,2,5.00\r\n'

        for rows, count, note in ((row('3456789012', 0), 1, 'Left out 1: 3456789013 (no ZIP code).'), ('', 1, '')):  # then none
            self.assertEqual(self.c.post(self.fetch_url(etsy)).status_code, 202)
            job = self.ask(wms)
            self.assertEqual((job['marketplace'], job['store_name']), ('etsy', 'WMS-ETSY'))
            self.assertEqual(job['since'], (store_today(etsy) - timedelta(days=2)).isoformat())
            file = SimpleUploadedFile('etsy-orders-2026-12-23.csv', ('\ufeff' + head + rows).encode())
            res = wms.post(job['upload_url'], {'file': file, 'note': note}, format='multipart')
            self.assertEqual(res.status_code, 200, res.data)
            wms.post(job['complete_url'], {'exit_code': 0}, format='multipart')
            shown = self.c.get(self.fetch_url(etsy)).data['fetch']
            self.assertEqual(shown['status'], 'finished')
            self.assertIn(note, shown['message'])
            self.assertEqual(MarketplaceOrder.objects.filter(store=etsy).count(), count)
        self.assertEqual(job['known'], ['3456789012'])  # the laptop does not open this order again

        # Only open orders of today and the 2 days before that are not here yet, also when the extension saves them all.
        kept = MarketplaceOrder.objects.get(external_order_key='3456789012')
        MarketplaceOrder.objects.filter(pk=kept.pk).update(total_amount_cents=777)
        for key in ('3456789020', '3456789021'):    # they came in before the customer paid
            MarketplaceOrder.objects.create(store=etsy, user=self.user, external_order_key=key, environment='production',
                                            status='new', raw_response_json={'source': 'order_file'})
        self.queue.reset_mock()
        self.c.post(self.fetch_url(etsy))
        job = self.ask(wms)
        self.assertEqual(job['known'], ['3456789012'])
        rows = ''.join([row('3456789012', 0), row('3456789014', 1), row('3456789015', 2), row('3456789016', 3),
                        row('3456789017', None), row('3456789018', 0, 'Completed'), row('3456789019', 1, 'Canceled'),
                        row('3456789020', 9)])
        res = wms.post(job['upload_url'], {'file': SimpleUploadedFile('etsy.csv', (head + rows).encode())}, format='multipart')
        self.assertEqual(res.status_code, 200, res.data)
        wms.post(job['complete_url'], {'exit_code': 0}, format='multipart')
        self.assertEqual(
            dict(MarketplaceOrder.objects.filter(store=etsy).values_list('external_order_key', 'status')),
            {'3456789012': 'paid', '3456789014': 'paid', '3456789015': 'paid', '3456789020': 'paid', '3456789021': 'new'})
        kept.refresh_from_db()
        self.assertEqual(kept.total_amount_cents, 777)  # an order that is here is left as it is, and not checked again
        checked = MarketplaceOrder.objects.filter(external_order_key__in=['3456789014', '3456789015', '3456789020'])
        self.assertEqual(set(self.queue.call_args.args[1]), {str(o.id) for o in checked})
        self.assertIn(
            'Etsy orders file: 6 open order(s). 2 new, 1 already here. 1 order(s) that waited for payment are paid now. '
            f'Placed before {job["since"]} and not added: 1 (3456789016). Without an order date and not added: 1 (3456789017).',
            self.c.get(self.fetch_url(etsy)).data['fetch']['message'])
        address = MarketplaceOrder.objects.get(external_order_key='3456789012').customer_info_json['shippingAddress']
        self.assertEqual((address['line1'], address['city'], address['state'], address['postcode']),
                         ('12 Main St, Apt 4', 'Springfield', 'IL', '62704'))
        self.assertFalse(AutoOrderRun.objects.exclude(kind=AutoOrderRun.Kind.FETCH_ORDERS).exists())

    def day(self, ago):
        return (store_today(self.wms) - timedelta(days=ago)).strftime('%m/%d/%Y')

    def saved(self):
        return dict(MarketplaceOrder.objects.filter(store=self.wms).values_list('external_order_key', 'status'))

    def test_recent_missing_orders_are_added_in_any_status_and_never_bought_by_themselves(self):
        day = self.day
        known = MarketplaceOrder.objects.create(store=self.wms, user=self.user, external_order_key='200',
                                                environment='production', status='paid')
        wms, _, _ = self.set_up()
        file = [
            ('100', 'paid', 'GTR-1', day(9)), ('200', 'shipped', 'GTR-1', day(1)),
            # Shipped: the last 2 days.
            ('101', 'shipped', 'GTR-1', day(2)), ('102', 'received', 'GTR-1', day(0)), ('103', 'picked_up', 'GTR-1', day(1)),
            ('104', 'shipped', 'GTR-1', day(3)),
            # Every other status: today and yesterday.
            ('105', 'refunded', 'GTR-1', day(1)), ('106', 'cancelled', 'GTR-1', day(0)),
            ('107', 'payment_pending', 'GTR-1', day(1)), ('108', 'something_new', 'GTR-1', day(1)),
            ('115', 'refunded', 'GTR-1', day(2)), ('116', 'cancelled', 'GTR-1', day(2)), ('117', 'unpaid', 'GTR-1', day(2)),
            ('109', 'shipped', '', day(1)), ('110', 'cancelled', 'GTR-1', ''),  # no SKU; no date
        ]
        res = self.upload(wms, *file)
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual(self.saved(), {
            '100': 'paid', '200': 'paid', '101': 'shipping_complete', '102': 'shipping_complete', '103': 'shipping_complete',
            '105': 'refunded', '106': 'cancelled', '107': 'new', '108': 'new'})
        new = MarketplaceOrder.objects.get(external_order_key='100')
        self.queue.assert_called_once_with(self.wms, [str(new.id)])  # only the open order is checked
        message = self.c.get(self.fetch_url()).data['fetch']['message']
        self.assertIn('1 new, 0 updated. 7 missing order(s) of the last days added that are not open on Reverb: 3 shipped, '
                      '1 cancelled, 1 refunded, 2 not paid yet. They are not bought by themselves.', message)
        self.assertIn('1 recent order(s) that are not open could not be added: 109 (Order ID or SKU is blank).', message)
        known.refresh_from_db()
        self.assertIsNone(known.line_items_json)  # an order that is here already is left as it is

        self.upload(wms, *file)  # the next Fetch does not add them again
        self.assertEqual(len(self.saved()), 9)
        self.assertNotIn('missing order(s)', self.c.get(self.fetch_url()).data['fetch']['message'])

        # Checked by hand and ready to buy: only the shipped order's own Process button can still buy it.
        for key in ('101', '105', '106', '107', '108'):
            order = MarketplaceOrder.objects.get(external_order_key=key)
            if key != '107':
                OrderPurchaseCheck.objects.create(order=order, store=self.wms, status='buyable', checked_at=timezone.now())
        ids = [str(o.id) for o in MarketplaceOrder.objects.filter(external_order_key__in=['101', '105', '106', '107'])]
        self.assertEqual(process_all(self.wms, self.user, order_ids=ids)['queued'], 0)
        for ago in (0, 1, 2):
            self.assertEqual(process_all(self.wms, self.user, ordered_on=store_today(self.wms) - timedelta(days=ago))['queued'], 0)
        self.assertEqual(process_all(self.wms, self.user)['queued'], 0)
        for key, says in (('105', 'is refunded'), ('106', 'is cancelled'), ('107', 'has not paid'), ('108', 'has not paid')):
            with self.assertRaisesMessage(AutoPurchaseError, says):
                start_purchase(MarketplaceOrder.objects.get(external_order_key=key), self.user)
        self.assertFalse(AutoOrderRun.objects.exclude(kind=AutoOrderRun.Kind.FETCH_ORDERS).exists())

    def test_unpaid_order_is_checked_once_the_customer_has_paid(self):
        wms, _, _ = self.set_up()
        old = self.day(6)
        for key in ('300', '301', '302'):  # they came in days ago, before the customer paid
            self.upload(wms, (key, 'payment_pending', 'GTR-1', self.day(0)))
        self.assertEqual(self.saved(), {'300': 'new', '301': 'new', '302': 'new'})
        ids = dict(MarketplaceOrder.objects.values_list('external_order_key', 'id'))

        # Recheck all, Recheck selected and an order's own Recheck leave them alone.
        self.assertEqual(mark_checking(self.wms, list(ids.values())), [])
        self.assertFalse(OrderPurchaseCheck.objects.exists())
        res = self.c.post(f'/api/v1/stores/{self.wms.id}/orders/{ids["300"]}/purchase-check/')
        self.assertEqual(res.status_code, 409, res.data)
        self.assertIn('has not paid', res.data['detail'])

        self.queue.reset_mock()
        self.upload(wms, ('300', 'paid', 'GTR-1', old), ('301', 'cancelled', 'GTR-1', old), ('302', 'unpaid', 'GTR-1', old),
                    ('303', 'cancelled', 'GTR-1', old))
        self.assertEqual(self.saved(), {'300': 'paid', '301': 'cancelled', '302': 'new'})
        self.queue.assert_called_once_with(self.wms, [str(ids['300'])])
        self.assertEqual(mark_checking(self.wms, [ids['300']]), [str(ids['300'])])
        self.assertIn('1 order(s) that waited for payment are closed on Reverb now',
                      self.c.get(self.fetch_url()).data['fetch']['message'])

    def test_file_of_another_shop_is_refused(self):
        for key in ('50', '51', '52'):
            MarketplaceOrder.objects.create(store=self.zak, user=self.user, external_order_key=key, environment='production')
        wms, _, _ = self.set_up()
        res = self.upload(wms, ('50', 'shipped'), ('51', 'shipped'), ('52', 'shipped'), ('60', 'paid'))
        self.assertEqual(res.status_code, 400)
        self.assertIn('looks like the ZAK shop, not WMS', res.data['error'])
        self.assertFalse(MarketplaceOrder.objects.filter(store=self.wms).exists())

    def test_fetch_cut_off_by_a_restart_can_be_clicked_again(self):
        wms, _, _ = self.set_up()
        self.c.post(self.fetch_url())
        first = self.ask(wms)['job_id']
        self.assertIsNone(self.ask(wms)['job_id'])  # the laptop asks again: the first fetch is over
        run = AutoOrderRun.objects.get(pk=first)
        self.assertEqual(run.status, 'failed')
        self.assertIn('restarted during this fetch', run.stdout)
        self.assertEqual(self.c.post(self.fetch_url()).status_code, 202)

    # ---------------------------------------------------------------- upload tracking to Reverb

    def tracked(self, key, number='1Z999AA10123456784', carrier='UPS', store=None):
        order = MarketplaceOrder.objects.create(
            user=self.user, store=store or self.wms, external_order_key=key, invoice_number=key, environment='production',
            status='paid', customer_info_json={'name': 'Ann Lee'}, line_items_json=[{'sku': 'GTR-1', 'quantity': 1}])
        return order, OrderTracking.objects.create(order=order, tracking_number=number, carrier=carrier)

    def orders_url(self, path, store=None):
        return f'/api/v1/stores/{(store or self.wms).id}/orders/{path}'

    def send_number(self, order, tracking):
        return self.c.post(self.orders_url(f'{order.id}/upload-tracking/', order.store),
                           {'tracking_id': str(tracking.id)}, format='json')

    def report(self, laptop, job, rows, **data):
        book, out = openpyxl.Workbook(), io.BytesIO()
        book.active.append(['order_ref', 'invoice', 'tracking_number', 'upload_status', 'upload_note'])
        for row in rows:
            book.active.append(row)
        book.save(out)
        return laptop.post(job['complete_url'] if 'exit_code' in data else job['progress_url'],
                           {'done': SimpleUploadedFile(f"{job['marketplace']}-done.xlsx", out.getvalue()), **data}, format='multipart')

    BOTH = 'fetch_orders,upload_tracking'

    def test_tracking_goes_to_reverb_on_the_stores_own_laptop(self):
        wms, _, _ = self.set_up()
        zak, _, _ = self.set_up('ZAK')
        order, t = self.tracked('10000001', carrier='Fed ex')
        res = self.send_number(order, t)
        self.assertEqual(res.status_code, 202, res.data)
        self.assertIn('to Reverb on the laptop (fetch laptop).', res.data['message'])
        self.assertIn('fetch laptop is not online', res.data['message'])
        self.assertEqual((res.data['tracking']['upload_to'], res.data['tracking']['current'][0]['upload_pending']),
                         ('Reverb', True))
        again = self.send_number(order, t)
        self.assertEqual((again.status_code, 'fetch laptop is already uploading' in again.data['detail']), (409, True))
        everything = 'run,fetch_orders,purchase,tracking,upload_tracking'
        self.assertIsNone(self.ask(zak, kinds=self.BOTH)['job_id'])
        self.assertIsNone(self.ask(self.buying_laptop(), kinds=everything)['job_id'])
        self.assertIsNone(self.ask(wms, kinds='fetch_orders')['job_id'])     # an older bot on the laptop
        job = self.ask(wms, kinds=everything)
        self.assertEqual((job['kind'], job['marketplace'], job['store_name'], list(job['files'])),
                         ('upload_tracking', 'reverb', 'WMS', ['orders']))
        for kind in ('accounts', 'mapping'):
            self.assertEqual(wms.get(job['files']['orders'].replace('orders', kind)).status_code, 404)
        run = AutoOrderRun.objects.get(pk=job['job_id'])
        self.assertFalse((Path(run.run_dir) / 'accounts.json').exists())
        self.assertEqual(zak.get(job['files']['orders']).status_code, 404)
        rows = list(openpyxl.load_workbook(io.BytesIO(b''.join(
            wms.get(job['files']['orders']).streaming_content))).worksheets[0].iter_rows(values_only=True))
        got = dict(zip(rows[0], rows[1]))
        self.assertEqual((got['order_ref'], got['invoice'], got['tracking_number'], got['courier']),
                         (str(order.id), '10000001', '1Z999AA10123456784', 'FedEx'))

        wms.post(job['progress_url'], {'attention': 'Reverb is signed out'}, format='multipart')
        row = self.c.get(self.orders_url('')).data['orders'][0]['tracking']['current'][0]
        self.assertEqual(row['upload_attention'], 'Reverb is signed out')
        self.assertEqual(self.report(wms, job, [[str(order.id), '10000001', t.tracking_number, 'verified', 'Reverb shows it']],
                                     exit_code=0, stdout='1 tracking number(s) on Reverb.').status_code, 200)
        t.refresh_from_db()
        self.assertEqual((t.upload_status, t.upload_note), ('verified', 'Reverb shows it'))
        plan = self.c.get(self.orders_url('upload-tracking/')).data
        self.assertEqual((plan['ready'], plan['already']), ([], 1))     # done: not offered again

    def test_reverb_upload_needs_a_laptop_and_never_takes_tba(self):
        order, t = self.tracked('10000001')
        res = self.send_number(order, t)
        self.assertEqual((res.status_code, 'No fetch laptop is set up for WMS' in res.data['detail']), (409, True))
        self.assertEqual(self.c.post(self.orders_url('upload-tracking/'), {}, format='json').status_code, 409)
        self.set_up()
        order, t = self.tracked('10000002', 'TBA317439766000', 'Amazon')
        res = self.send_number(order, t)
        self.assertEqual((res.status_code, 'TBA' in res.data['detail']), (409, True))
        self.assertFalse(AutoOrderRun.objects.exists())

    def test_tracking_goes_to_etsy_on_the_accounts_laptop(self):
        wms, _, _ = self.set_up()
        zak, _, _ = self.set_up('ZAK')
        etsy = self.store('WMS-ETSY', self.etsy)
        order, t = self.tracked('4200000001', '9400111899223344556677', 'USPS', store=etsy)
        self.tracked('4200000002', 'TBA317439766000', 'Amazon', store=etsy)
        plan = self.c.get(self.orders_url('upload-tracking/', etsy)).data
        self.assertEqual((plan['label'], [r['courier'] for r in plan['ready']], [r['kind'] for r in plan['skipped']]),
                         ('Etsy', ['USPS'], ['tba']))
        table = self.c.get(self.orders_url('tracking-couriers/', etsy)).data
        self.assertEqual((table['marketplace'], [r['carrier'] for r in table['rows']]),
                         ('etsy', ['USPS', 'UPS', 'FedEx', 'DHL']))
        res = self.c.post(self.orders_url('upload-tracking/', etsy), {}, format='json')
        self.assertEqual((res.status_code, res.data['queued']), (202, 1), res.data)
        self.assertIn('to Etsy on the laptop (fetch laptop).', res.data['message'])
        self.assertIsNone(self.ask(zak, kinds=self.BOTH)['job_id'])
        self.assertIsNone(self.ask(self.buying_laptop(), kinds='run,tracking,upload_tracking')['job_id'])
        job = self.ask(wms, kinds=self.BOTH)
        self.assertEqual((job['kind'], job['marketplace'], job['store_name'], list(job['files'])),
                         ('upload_tracking', 'etsy', 'WMS-ETSY', ['orders']))
        done = [[str(order.id), '4200000001', t.tracking_number, 'verified', 'Etsy shows it']]
        self.assertEqual(self.report(wms, job, done, exit_code=0, stdout='1 tracking number(s) on Etsy.').status_code, 200)
        t.refresh_from_db()
        self.assertEqual((t.upload_status, t.upload_note), ('verified', 'Etsy shows it'))
        payload = self.c.get(self.orders_url('', etsy)).data['orders']
        self.assertEqual({o['tracking']['upload_to'] for o in payload}, {'Etsy'})

    def test_only_us_reverb_and_etsy_stores_upload_on_the_fetch_laptop(self):
        self.set_up()
        for marketplace in (self.reverb, self.etsy):
            Store.objects.filter(name='WMS AU').delete()
            order, t = self.tracked('1', store=self.store('WMS AU', marketplace, region='AU', auto_buy_vendor='amazon_au'))
            res = self.send_number(order, t)
            self.assertEqual((res.status_code, 'US Reverb and Etsy' in res.data['detail']), (409, True))

    def test_reverb_plan_and_carriers(self):
        self.set_up()
        for i, carrier in enumerate(('USPS', 'Shipped with UPS', 'OnTrac', 'Amazon', 'FedEx')):
            self.tracked(f'1000000{i}', 'TBA317439766000' if carrier == 'Amazon' else f'94001000000000000{i}', carrier)
        plan = self.c.get(self.orders_url('upload-tracking/')).data
        self.assertEqual(sorted(r['courier'] for r in plan['ready']), ['FedEx', 'UPS', 'USPS'])
        self.assertEqual({r['invoice']: r['kind'] for r in plan['skipped']}, {'10000002': 'courier', '10000003': 'tba'})
        table = self.c.get(self.orders_url('tracking-couriers/')).data
        self.assertEqual((table['marketplace'], [r['carrier'] for r in table['rows']]),
                         ('reverb', ['USPS', 'UPS', 'FedEx', 'DHL', 'OnTrac']))
        self.c.post(self.orders_url('tracking-couriers/'), {'rows': [{'carrier': 'OnTrac', 'courier': 'OnTrac'}]}, format='json')
        plan = self.c.get(self.orders_url('upload-tracking/')).data
        self.assertEqual(sorted(r['courier'] for r in plan['ready']), ['FedEx', 'OnTrac', 'UPS', 'USPS'])

    def test_upload_cut_off_by_a_restart_keeps_what_was_done(self):
        wms, _, _ = self.set_up()
        first, second = self.tracked('10000001'), self.tracked('10000002', '1Z999AA10123456785')
        self.assertEqual(self.c.post(self.orders_url('upload-tracking/'), {}, format='json').data['queued'], 2)
        job = self.ask(wms, kinds=self.BOTH)
        self.report(wms, job, [[str(first[0].id), '10000001', first[1].tracking_number, 'verified', 'ok']])
        self.assertIsNone(self.ask(wms, kinds=self.BOTH)['job_id'])
        for _, t in (first, second):
            t.refresh_from_db()
        self.assertEqual((first[1].upload_status, second[1].upload_status), ('verified', 'failed'))
        self.assertIn('before it reported this number', second[1].upload_note)
        self.assertEqual(self.send_number(*second).status_code, 202)

    def test_a_fetch_laptop_that_uploads_is_not_the_tracking_bot_or_the_order_bot(self):
        wms, _, _ = self.set_up()
        self.ask(wms, kinds=self.BOTH)
        bots = self.c.get(self.fetch_url()).data['bots']
        self.assertEqual((bots['order']['online'], bots['fetch']['online'], bool((bots['tracking'] or {}).get('online'))),
                         (False, True, False))

    # ---------------------------------------------------------------- the bot's files

    def github_zip(self, **extra):
        out = io.BytesIO()
        with zipfile.ZipFile(out, 'w') as z:
            for name, text in {'agent.py': 'x', 'setup/setup.ps1': 'y', 'tests/test_a.py': 'z', **extra}.items():
                z.writestr(f'NavrozSalim-Order-Bot-abc/{name}', text)
        return out.getvalue()

    def test_package_is_handed_out_with_a_token_and_kept_when_github_is_down(self):
        wms, _, _ = self.set_up()
        url = '/api/v1/ingest/order-bot/package/'
        self.assertIn(APIClient().get(url).status_code, (401, 403))

        with mock.patch.object(order_bot_package.requests, 'get', side_effect=self.github) as get:
            res = wms.get(url)
            self.assertEqual(wms.get(url).status_code, 200)
            self.assertEqual(get.call_count, 2)  # version and zip once, then from the cache
        with zipfile.ZipFile(io.BytesIO(res.content)) as z:
            self.assertEqual(sorted(z.namelist()), ['agent.py', 'setup/setup.ps1', 'version.txt'])
        cache.delete(order_bot_package.VERSION_KEY)
        with mock.patch.object(order_bot_package.requests, 'get', side_effect=OSError('down')):
            self.assertEqual(wms.get(url).content, res.content)
            self.assertEqual(wms.get(url + 'version/').data['version'], 'a' * 40)
            cache.clear()
            self.assertEqual(wms.get(url).status_code, 503)

    def test_a_push_reaches_the_laptops_within_a_minute_and_github_is_asked_once(self):
        wms, _, _ = self.set_up()
        url = '/api/v1/ingest/order-bot/package/version/'
        with mock.patch.object(order_bot_package.requests, 'get', side_effect=self.github) as get, \
                mock.patch.object(order_bot_package.cache, 'set', wraps=cache.set) as kept:
            for _ in range(3):
                self.assertEqual(wms.get(url).data['version'], 'a' * 40)
        self.assertEqual(get.call_count, 1)
        self.assertIn(mock.call(order_bot_package.VERSION_KEY, 'a' * 40, 60), kept.call_args_list)

    def github(self, url, headers, timeout):
        """GitHub as on 2026-12-23: the API refuses callers without a token, git's own addresses work."""
        if url.startswith('https://api.github.com/') and 'Authorization' not in headers:
            return mock.Mock(status_code=429, text='{"message":"This endpoint is temporarily being throttled."}')
        refs = f"001e# service=git-upload-pack\n0000015b{'b' * 40} HEAD\0multi_ack\n" \
               f"003f{'c' * 40} refs/heads/main-old\n003d{'a' * 40} refs/heads/main\n0000"
        text = 'a' * 40 if '/commits/' in url else refs
        return mock.Mock(status_code=200, text=text, content=self.github_zip())

    def test_private_repo_is_read_with_the_token(self):
        with override_settings(ORDER_BOT_GITHUB_TOKEN='t'), \
                mock.patch.object(order_bot_package.requests, 'get', side_effect=self.github) as get:
            self.assertEqual(order_bot_package.package()[0], 'a' * 40)
        for call in get.call_args_list:
            self.assertTrue(call.args[0].startswith('https://api.github.com/'))
            self.assertEqual(call.kwargs['headers']['Authorization'], 'Bearer t')

    def test_the_log_says_what_github_answered_and_the_laptop_gets_503(self):
        wms, _, _ = self.set_up()
        busy = mock.Mock(status_code=429, text='slow down')
        with mock.patch.object(order_bot_package.requests, 'get', return_value=busy), \
                self.assertLogs('stores.order_bot_package', 'WARNING') as logs:
            self.assertEqual(wms.get('/api/v1/ingest/order-bot/package/').status_code, 503)
        self.assertIn('GitHub answered 429: slow down', logs.output[0])

    def test_package_with_an_unsafe_name_is_refused(self):
        with self.assertRaises(order_bot_package.PackageError):
            order_bot_package.repack(self.github_zip(**{'../evil.py': 'x'}), 'a' * 40)

    def test_laptop_seen_long_ago_is_offline(self):
        from stores.fetch_laptops import status_for

        wms, _, _ = self.set_up()
        self.ask(wms)
        token = IngestToken.objects.get()
        token.last_poll['order']['seen'] = {'USA': (timezone.now() - timedelta(minutes=5)).isoformat()}
        token.save()
        self.assertFalse(status_for(self.wms)['online'])
