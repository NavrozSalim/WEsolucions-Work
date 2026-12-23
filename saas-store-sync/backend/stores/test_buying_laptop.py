"""The one-click US buying laptop: its setup file, what it is told, which jobs it gets, and its window."""
import hashlib
import re
from datetime import timedelta

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import IngestToken
from marketplace.models import Marketplace
from stores.models import AutoOrderRun, PurchaseAccount, Store, StoreAutoBuyVendor

User = get_user_model()
NEXT = '/api/v1/ingest/order-bot/next-job/'
SETUP = '/api/v1/ingest/order-bot/buy-setup/'
WINDOW = '/api/v1/buying-laptop/'
ASKS = {'kinds': 'run,fetch_orders,purchase,read_product', 'regions': 'us', 'version': 'abcdef1234', 'cards': 'WMS'}


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode(), FRONTEND_URL='https://app.example.com')
class BuyingLaptopTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='bl', email='bl@example.com', password='pw12345678')
        self.other = User.objects.create_user(username='bl2', email='bl2@example.com', password='pw12345678')
        self.reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        self.wms = self.store('WMS')
        self.zak = self.store('ZAK', auto_buy_vendor='ebay')
        self.au = self.store('Kogan', region='AU', auto_buy_vendor='amazon_au')
        self.plain = self.store('No buying', auto_buy_vendor='')
        self.foreign = self.store('Foreign', user=self.other)
        self.amazon = self.account('Amazon US')
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def store(self, name, user=None, **kw):
        return Store.objects.create(**{**dict(user=user or self.user, name=name, region='USA', api_token='t',
                                              marketplace=self.reverb, auto_buy_vendor='amazon'), **kw})

    def account(self, name, vendor='amazon', user=None, **kw):
        return PurchaseAccount.objects.create(user=user or self.user, name=name, vendor=vendor, region='USA', **kw)

    def laptop(self, raw):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        return c

    def by_hand(self, label='us-laptop', **kw):
        raw = f'hand-{label}-' + 'z' * 30
        token = IngestToken.objects.create(**{**dict(
            label=label, token_hash=hashlib.sha256(raw.encode()).hexdigest(), token_prefix=raw[:8],
            scopes=['order-bot'], created_by=self.user), **kw})
        return token, self.laptop(raw)

    def set_up(self):
        res = self.c.post(WINDOW, {'store': str(self.wms.id)}, format='json')
        self.assertEqual(res.status_code, 200, getattr(res, 'data', ''))
        text = res.content.decode('ascii')
        return self.laptop(re.search(r'SPH_TOKEN=([\w-]+)"', text)[1]), text, res

    def job(self, store, **kw):
        return AutoOrderRun.objects.create(**{**dict(
            store=store, user=self.user, kind=AutoOrderRun.Kind.PURCHASE, marketplace='reverb', account_name='Amazon US',
            place=True, status=AutoOrderRun.Status.PENDING), **kw})

    def window(self):
        res = self.c.get(WINDOW, {'store': str(self.wms.id)})
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    # ------------------------------------------------------------ setup file

    def test_setup_file(self):
        _, text, res = self.set_up()
        self.assertIn('US-buying-laptop-setup.bat', res['Content-Disposition'])
        self.assertEqual(res['Cache-Control'], 'no-store')
        self.assertIn('set "SPH_SERVER=https://app.example.com"', text)
        self.assertIn(r'set "SPH_ROOT=%USERPROFILE%\SellerPilotOrderBot"', text)
        self.assertIn(r'app\setup\buyer.ps1', text)
        self.assertNotIn('SPH_ACCOUNT', text)
        self.assertNotIn('SellerPilotFetchBot', text)
        self.assertNotRegex(text, r'\{\{|\}\}|\{[a-z]+\}')     # every placeholder is filled in
        self.assertNotIn('\n', text.replace('\r\n', ''))
        # Its files are not replaced while its bot runs: that check comes before the download.
        self.assertLess(text.index('The order bot is running'), text.index('Invoke-WebRequest'))

    def test_a_new_setup_file_only_replaces_the_one_click_laptop(self):
        hand, by_hand = self.by_hand()
        first, _, _ = self.set_up()
        self.assertEqual(first.get(NEXT, ASKS).status_code, 200)
        second, _, _ = self.set_up()
        self.assertIn(first.get(NEXT, ASKS).status_code, (401, 403))
        self.assertEqual(second.get(NEXT, ASKS).status_code, 200)
        self.assertEqual(by_hand.get(NEXT, ASKS).status_code, 200)

    def test_only_for_us_stores_that_buy_and_only_ones_own(self):
        for store in (self.au, self.plain):
            for call in (self.c.get, self.c.delete):
                self.assertEqual(call(f'{WINDOW}?store={store.id}').status_code, 400)
            self.assertEqual(self.c.post(WINDOW, {'store': str(store.id)}, format='json').status_code, 400)
        for store_id in (self.foreign.id, 'x', ''):
            self.assertEqual(self.c.get(WINDOW, {'store': str(store_id)}).status_code, 404)
            self.assertEqual(self.c.post(WINDOW, {'store': str(store_id)}, format='json').status_code, 404)
        self.assertFalse(IngestToken.objects.exists())
        self.assertIn(APIClient().post(WINDOW, {'store': str(self.wms.id)}, format='json').status_code, (401, 403))

    # ------------------------------------------------------------ what the laptop is told

    def test_the_laptop_hears_its_stores_and_accounts(self):
        ebay = self.account('eBay US', 'ebay', email='e@example.com')
        second = self.account('Amazon US 2')
        self.account('Not used by a store')
        StoreAutoBuyVendor.objects.create(store=self.zak, vendor='ebay', account=ebay)
        StoreAutoBuyVendor.objects.create(store=self.zak, vendor='amazon', account=second)
        laptop, _, _ = self.set_up()
        res = laptop.get(SETUP)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data['stores'], ['WMS', 'ZAK'])
        self.assertCountEqual(res.data['accounts'], [
            {'name': 'Amazon US', 'vendor': 'amazon', 'email': '', 'stores': ['WMS']},
            {'name': 'eBay US', 'vendor': 'ebay', 'email': 'e@example.com', 'stores': ['ZAK']},
            {'name': 'Amazon US 2', 'vendor': 'amazon', 'email': '', 'stores': ['ZAK']}])
        self.assertEqual(self.by_hand()[1].get(SETUP).status_code, 403)

    # ------------------------------------------------------------ jobs

    def test_it_gets_us_jobs_of_its_owner_only(self):
        laptop, _, _ = self.set_up()
        self.job(self.au)
        self.job(self.foreign)
        self.job(self.wms, kind=AutoOrderRun.Kind.FETCH_ORDERS, place=False)   # the fetch laptop's work
        for regions in ('us', 'au', 'us,au', ''):   # whatever it asks for
            self.assertIsNone(laptop.get(NEXT, {**ASKS, 'regions': regions}).data['job_id'])
        run = self.job(self.wms)
        res = laptop.get(NEXT, ASKS)
        self.assertEqual((res.data['job_id'], res.data['store_name'], res.data['region']), (str(run.id), 'WMS', 'us'))

    def test_laptops_set_up_by_hand_work_as_before(self):
        self.set_up()
        _, by_hand = self.by_hand('au-laptop')
        run = self.job(self.au, account_name='Amazon AU')
        self.assertEqual(by_hand.get(NEXT, {**ASKS, 'regions': 'au'}).data['job_id'], str(run.id))

    # ------------------------------------------------------------ the window

    def test_window_from_nothing_to_online(self):
        data = self.window()
        self.assertIsNone(data['laptop'])
        self.assertEqual(data['stores'], [{'name': 'WMS', 'has_card': None}, {'name': 'ZAK', 'has_card': None}])
        self.assertEqual(data['missing_accounts'], [{'store': 'ZAK', 'vendor': 'eBay US'}])
        laptop, _, _ = self.set_up()
        self.assertEqual((self.window()['laptop']['online'], self.window()['laptop']['seen_at']), (False, None))
        laptop.get(NEXT, ASKS)
        data = self.window()
        self.assertTrue(data['laptop']['online'])
        self.assertEqual(data['laptop']['version'], 'abcdef1')
        self.assertEqual(data['stores'], [{'name': 'WMS', 'has_card': True}, {'name': 'ZAK', 'has_card': False}])
        laptop.get(NEXT, {**ASKS, 'cards': ''})
        self.assertEqual([s['has_card'] for s in self.window()['stores']], [False, False])

    def test_window_names_other_laptops_that_take_us_orders(self):
        _, us = self.by_hand('old-us')
        _, au = self.by_hand('au-laptop')
        self.by_hand('never-started')
        us.get(NEXT, ASKS)
        au.get(NEXT, {**ASKS, 'regions': 'au'})
        self.set_up()[0].get(NEXT, ASKS)
        others = self.window()['others']
        self.assertEqual([(o['label'], o['online']) for o in others], [('old-us', True)])

    def test_nothing_is_replaced_or_removed_while_it_works_on_an_order(self):
        laptop, _, _ = self.set_up()
        run = self.job(self.wms)
        self.assertEqual(laptop.get(NEXT, ASKS).data['job_id'], str(run.id))
        self.assertEqual(self.window()['laptop']['busy_store'], 'WMS')
        for res in (self.c.post(WINDOW, {'store': str(self.wms.id)}, format='json'),
                    self.c.delete(f'{WINDOW}?store={self.wms.id}')):
            self.assertEqual(res.status_code, 409)
            self.assertIn('WMS', res.data['detail'])
        self.assertEqual(laptop.get(f'/api/v1/ingest/order-bot/jobs/{run.id}/').status_code, 200)
        AutoOrderRun.objects.filter(pk=run.pk).update(last_seen_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self.window()['laptop']['busy_store'], '')
        self.assertEqual(self.c.delete(f'{WINDOW}?store={self.wms.id}').status_code, 204)

    def test_remove(self):
        _, by_hand = self.by_hand()
        laptop, _, _ = self.set_up()
        self.assertEqual(self.c.delete(f'{WINDOW}?store={self.wms.id}').status_code, 204)
        self.assertIsNone(self.window()['laptop'])
        self.assertIn(laptop.get(NEXT, ASKS).status_code, (401, 403))
        self.assertEqual(by_hand.get(NEXT, ASKS).status_code, 200)
