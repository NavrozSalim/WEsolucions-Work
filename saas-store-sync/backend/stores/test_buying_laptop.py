"""The one-click US buying laptops: their setup file, what they are told, which jobs they get, and their window."""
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
from listings.auto_purchase_jobs import no_account_text, purchase_account_for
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

    @staticmethod
    def link(store, vendor, account):
        return StoreAutoBuyVendor.objects.create(store=store, vendor=vendor, account=account)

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

    def post(self, **data):
        return self.c.post(WINDOW, {'store': str(self.wms.id), **data}, format='json')

    def set_up(self, name='US', stores=('WMS', 'ZAK'), **data):
        res = self.post(**(data or {'name': name, 'stores': list(stores)}))
        self.assertEqual(res.status_code, 200, getattr(res, 'data', ''))
        text = res.content.decode('ascii')
        return self.laptop(re.search(r'SPH_TOKEN=([\w-]+)"', text)[1]), text, res

    def first_laptop(self):
        """The laptop from before there could be several: no list of stores."""
        laptop, _, _ = self.set_up()
        IngestToken.objects.filter(label='US buying laptop').update(stores=[])
        return laptop

    def give(self, laptop_id, *stores):
        return self.c.patch(WINDOW, {'store': str(self.wms.id), 'laptop': laptop_id, 'stores': list(stores)}, format='json')

    def remove(self, laptop_id):
        return self.c.delete(f'{WINDOW}?store={self.wms.id}&laptop={laptop_id}')

    def job(self, store, **kw):
        return AutoOrderRun.objects.create(**{**dict(
            store=store, user=self.user, kind=AutoOrderRun.Kind.PURCHASE, marketplace='reverb', account_name='Amazon US',
            place=True, status=AutoOrderRun.Status.PENDING), **kw})

    def window(self):
        res = self.c.get(WINDOW, {'store': str(self.wms.id)})
        self.assertEqual(res.status_code, 200, res.data)
        return res.data

    def one(self, name='US'):
        return next(row for row in self.window()['laptops'] if row['name'] == name)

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
        self.assertIn('title US buying laptop setup', text)
        # Its files are not replaced while its bot runs: that check comes before the download.
        self.assertLess(text.index('The order bot is running'), text.index('Invoke-WebRequest'))

    def test_a_new_setup_file_only_replaces_that_laptop(self):
        hand, by_hand = self.by_hand()
        first, _, _ = self.set_up(stores=['WMS'])
        other, _, res = self.set_up('ZAK 2', ['ZAK'])
        self.assertIn('ZAK-2-buying-laptop-setup.bat', res['Content-Disposition'])
        self.assertEqual(first.get(NEXT, ASKS).status_code, 200)
        second, _, res = self.set_up(laptop=self.one()['id'])
        self.assertIn('US-buying-laptop-setup.bat', res['Content-Disposition'])
        self.assertIn(first.get(NEXT, ASKS).status_code, (401, 403))
        for laptop in (second, other, by_hand):
            self.assertEqual(laptop.get(NEXT, ASKS).status_code, 200)
        self.assertEqual([[s['name'] for s in row['stores']] for row in self.window()['laptops']], [['WMS'], ['ZAK']])

    def test_adding_a_laptop_needs_a_name_and_stores_of_ones_own(self):
        self.first_laptop()
        for data in ({}, {'name': 'AMH'}, {'name': 'AMH', 'stores': 'ZAK'}):      # an old page asks for "the" laptop
            self.assertIn('Reload', self.post(**data).data['detail'])
        for name in ('', '   ', '"x"', 'A' * 41, 'us', 'US buying laptop'):
            self.assertEqual(self.post(name=name, stores=['ZAK']).status_code, 400, name)
        for stores in ([], ['Kogan'], ['No buying'], ['Foreign'], ['ZAK', 'Nope']):
            self.assertEqual(self.post(name='AMH', stores=stores).status_code, 400, stores)
        self.assertEqual(self.post(laptop='x').status_code, 404)
        self.assertEqual(IngestToken.objects.filter(is_active=True).count(), 1)     # nothing was made or switched off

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
        self.link(self.wms, 'amazon', self.amazon)
        laptop, _, _ = self.set_up()
        res = laptop.get(SETUP)
        self.assertEqual(res.status_code, 200)
        self.assertEqual((res.data['name'], res.data['stores']), ('US', ['WMS', 'ZAK']))
        self.assertCountEqual(res.data['accounts'], [
            {'name': 'Amazon US', 'vendor': 'amazon', 'email': '', 'stores': ['WMS'], 'also_on': ''},
            {'name': 'eBay US', 'vendor': 'ebay', 'email': 'e@example.com', 'stores': ['ZAK'], 'also_on': ''},
            {'name': 'Amazon US 2', 'vendor': 'amazon', 'email': '', 'stores': ['ZAK'], 'also_on': ''}])
        self.assertEqual(self.by_hand()[1].get(SETUP).status_code, 403)
        zak, _, _ = self.set_up('ZAK', ['ZAK'])
        self.assertEqual([laptop.get(SETUP).data['stores'], zak.get(SETUP).data['stores']], [['WMS'], ['ZAK']])
        self.assertEqual([a['name'] for a in laptop.get(SETUP).data['accounts']], ['Amazon US'])
        self.assertCountEqual([a['name'] for a in zak.get(SETUP).data['accounts']], ['eBay US', 'Amazon US 2'])

    def test_the_laptop_hears_that_another_one_has_its_account(self):
        """A store without an account of its own gets the owner's only one, which can be the login of another laptop."""
        self.store('AMH')
        first = self.first_laptop()
        amh, _, _ = self.set_up('AMH', ['AMH'])
        also_on = lambda laptop: {a['name']: a['also_on'] for a in laptop.get(SETUP).data['accounts']}  # noqa: E731
        self.assertEqual((also_on(amh), also_on(first)), ({'Amazon US': 'US'}, {'Amazon US': 'AMH'}))
        self.link(self.wms, 'amazon', self.amazon)
        self.link(Store.objects.get(name='AMH'), 'amazon', self.account('AMH Amazon'))
        self.assertEqual((also_on(amh), also_on(first)), ({'AMH Amazon': ''}, {'Amazon US': ''}))

    # ------------------------------------------------------------ the setup says which stores have one login

    def logins(self, laptop, *groups):
        return laptop.post(SETUP, {'logins': [{'vendor': v, 'stores': list(s)} for v, *s in groups]}, format='json')

    def accounts_now(self):
        from listings.auto_purchase_jobs import purchase_account_for
        from stores.auto_buy import auto_buy_vendor_codes
        return {f'{s.name}/{v}': getattr(purchase_account_for(s, v), 'name', None)
                for s in Store.objects.filter(user=self.user, region='USA') for v in auto_buy_vendor_codes(s)}

    def test_each_login_gets_its_own_account_and_the_other_stores_keep_theirs(self):
        ebay = self.account('eBay US', 'ebay')
        for name in ('AMH', 'AMH-ETSY', 'SSL', 'AHJ-ETSY'):
            store = self.store(name)
            self.link(store, 'amazon', None)
            self.link(store, 'ebay', ebay)
        first = self.first_laptop()
        laptop, _, _ = self.set_up('Laptop2', ['AMH', 'AMH-ETSY', 'SSL', 'AHJ-ETSY'])
        self.assertEqual({a['name'] for a in laptop.get(SETUP).data['accounts']}, {'Amazon US', 'eBay US'})
        res = self.logins(laptop, ('amazon', 'AMH', 'AMH-ETSY'), ('amazon', 'SSL', 'AHJ-ETSY'), ('ebay', 'AMH'))
        self.assertEqual(res.status_code, 200, res.data)
        expected = {
            'WMS/amazon': 'Amazon US', 'ZAK/ebay': 'eBay US',      # had none chosen: still bought after this
            'AMH/amazon': 'AMH Amazon', 'AMH-ETSY/amazon': 'AMH Amazon', 'AMH/ebay': 'AMH eBay', 'AMH-ETSY/ebay': 'eBay US',
            'SSL/amazon': 'SSL Amazon', 'AHJ-ETSY/amazon': 'SSL Amazon', 'SSL/ebay': 'eBay US', 'AHJ-ETSY/ebay': 'eBay US'}
        self.assertEqual(self.accounts_now(), expected)
        self.assertIn({'store': 'AHJ-ETSY', 'vendor': 'amazon', 'account': 'SSL Amazon'}, res.data['needs'])
        self.assertEqual([s for s in first.get(SETUP).data['stores']], ['WMS', 'ZAK'])
        # Setup again: the accounts they have are theirs alone, so nothing changes.
        self.logins(laptop, ('amazon', 'SSL', 'AHJ-ETSY'), ('amazon', 'AMH-ETSY', 'AMH'), ('ebay', 'AMH'))
        self.assertEqual(self.accounts_now(), expected)
        # AHJ-ETSY turns out to have a login of its own.
        self.logins(laptop, ('amazon', 'AHJ-ETSY'), ('amazon', 'SSL'))
        self.assertEqual({**expected, 'AHJ-ETSY/amazon': 'AHJ Amazon', }, self.accounts_now())

    def test_a_login_keeps_an_account_that_only_its_stores_have(self):
        self.store('AMH')
        self.link(self.wms, 'amazon', self.amazon)
        laptop, _, _ = self.set_up('Laptop2', ['AMH'])
        self.link(Store.objects.get(name='AMH'), 'amazon', self.account('Brand account', email='a@example.com'))
        self.logins(laptop, ('amazon', 'AMH'))
        self.assertEqual(self.accounts_now()['AMH/amazon'], 'Brand account')
        StoreAutoBuyVendor.objects.filter(store__name='AMH').update(account=None)
        self.account('amh amazon')      # made by hand, not used by any store
        self.logins(laptop, ('amazon', 'AMH'))
        self.assertEqual(self.accounts_now()['AMH/amazon'], 'amh amazon')

    def test_scheduled_ordering_stays_when_the_account_changes(self):
        row = self.link(self.store('AMH'), 'amazon', self.amazon)
        StoreAutoBuyVendor.objects.filter(pk=row.pk).update(auto_process=True, process_times=['09:00'])
        self.logins(self.set_up('Laptop2', ['AMH'])[0], ('amazon', 'AMH'))
        row.refresh_from_db()
        self.assertEqual((row.account.name, row.auto_process, row.process_times), ('AMH Amazon', True, ['09:00']))
        store = Store.objects.get(name='AMH')
        self.assertEqual(store.auto_buy_account, row.account)

    def test_a_laptop_only_changes_its_own_stores(self):
        self.store('AMH')
        laptop, _, _ = self.set_up('Laptop2', ['AMH'])
        for wrong in ([('amazon', 'WMS')], [('amazon', 'Foreign')], [('ebay', 'AMH')], [('amazon_au', 'AMH')],
                      [('amazon', 'AMH'), ('amazon', 'AMH')], [('amazon',)]):
            self.assertEqual(self.logins(laptop, *wrong).status_code, 400, wrong)
        for body in ({}, {'logins': []}, {'logins': 'x'}, {'logins': ['x']}):
            self.assertIn(laptop.post(SETUP, body, format='json').status_code, (200, 400))
        self.assertEqual(PurchaseAccount.objects.count(), 1)
        self.assertEqual(self.by_hand()[1].post(SETUP, {'logins': []}, format='json').status_code, 403)

    # ------------------------------------------------------------ which laptop an order goes to

    def test_an_order_goes_only_to_the_laptop_of_its_store(self):
        amh = self.store('AMH')
        rest, by_hand = self.first_laptop(), self.by_hand()[1]
        mine, _, _ = self.set_up('AMH', [' amh '])
        for kind in ('purchase', 'read_product', 'lookup_order', 'run'):
            run = self.job(amh, kind=kind)
            asks = {**ASKS, 'kinds': 'run,fetch_orders,purchase,read_product,lookup_order'}
            for laptop in (rest, by_hand):
                self.assertIsNone(laptop.get(NEXT, asks).data['job_id'], kind)
                self.assertEqual(laptop.get(f'/api/v1/ingest/order-bot/jobs/{run.id}/').status_code,
                                 404 if laptop is rest else 200)
            self.assertEqual(mine.get(NEXT, asks).data['job_id'], str(run.id))
            self.assertEqual(mine.get(f'/api/v1/ingest/order-bot/jobs/{run.id}/').status_code, 200)
        run = self.job(self.wms)
        self.assertIsNone(mine.get(NEXT, ASKS).data['job_id'])
        self.assertEqual(rest.get(NEXT, ASKS).data['job_id'], str(run.id))

    def test_the_first_laptop_keeps_every_store_no_other_laptop_was_given(self):
        rest = self.first_laptop()
        self.store('AMH')
        self.assertEqual(rest.get(SETUP).data['stores'], ['AMH', 'WMS', 'ZAK'])
        self.set_up('AMH', ['AMH'])
        self.assertEqual(rest.get(SETUP).data['stores'], ['WMS', 'ZAK'])
        self.store('SSL')
        self.assertEqual([(r['name'], r['takes_the_rest'], [s['name'] for s in r['stores']]) for r in self.window()['laptops']],
                         [('US', True, ['SSL', 'WMS', 'ZAK']), ('AMH', False, ['AMH'])])
        self.assertEqual(self.remove(self.one('AMH')['id']).status_code, 204)
        self.assertEqual(rest.get(SETUP).data['stores'], ['AMH', 'SSL', 'WMS', 'ZAK'])

    def test_a_store_can_go_to_another_laptop(self):
        self.store('AMH')
        self.store('SSL')
        first, _, _ = self.set_up('AMH', ['AMH', 'SSL'])
        second, _, _ = self.set_up('ZAK', ['ZAK'])
        res = self.give(self.one('ZAK')['id'], 'ZAK', 'SSL')
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((first.get(SETUP).data['stores'], second.get(SETUP).data['stores']), (['AMH'], ['SSL', 'ZAK']))
        self.assertEqual(res.data['no_laptop'], ['WMS'])       # both laptops have a list, so nobody buys for this one
        # Its last store cannot be taken away: a laptop without a list would buy for every store.
        for res in (self.give(self.one('ZAK')['id'], 'ZAK', 'AMH'), self.post(name='New', stores=['AMH'])):
            self.assertEqual(res.status_code, 400)
            self.assertIn('AMH buying laptop would have no store left', res.data['detail'])
        self.assertEqual(self.give(self.one('ZAK')['id']).status_code, 400)
        self.assertEqual((first.get(SETUP).data['stores'], second.get(SETUP).data['stores']), (['AMH'], ['SSL', 'ZAK']))

    def test_the_orders_page_shows_the_laptop_of_the_store(self):
        from .auto_order_bot import laptop_online_for, order_bot_status

        amh = self.store('AMH')
        rest = self.first_laptop()
        mine, _, _ = self.set_up('AMH', ['AMH'])
        rest.get(NEXT, ASKS)
        self.assertEqual([order_bot_status(s)['online'] for s in (amh, self.wms)], [False, True])
        self.assertEqual([laptop_online_for(s, 'read_product') for s in (amh, self.wms)], [False, True])
        mine.get(NEXT, ASKS)
        self.assertEqual([order_bot_status(s)['laptop'] for s in (amh, self.wms)], ['AMH buying laptop', 'US buying laptop'])
        self.assertTrue(laptop_online_for(amh, 'read_product'))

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
        self.assertEqual((data['laptops'], data['stores'], data['no_laptop']), ([], ['WMS', 'ZAK'], ['WMS', 'ZAK']))
        self.assertEqual(data['missing_accounts'], [{'store': 'ZAK', 'vendor': 'eBay US', 'choose': False}])
        laptop, _, _ = self.set_up()
        self.assertEqual((self.one()['online'], self.one()['seen_at'], self.window()['no_laptop']), (False, None, []))
        self.assertEqual(self.one()['stores'], [{'name': 'WMS', 'has_card': None}, {'name': 'ZAK', 'has_card': None}])
        laptop.get(NEXT, ASKS)
        self.assertTrue(self.one()['online'])
        self.assertEqual(self.one()['version'], 'abcdef1')
        self.assertEqual(self.one()['stores'], [{'name': 'WMS', 'has_card': True}, {'name': 'ZAK', 'has_card': False}])
        laptop.get(NEXT, {**ASKS, 'cards': ''})
        self.assertEqual([s['has_card'] for s in self.one()['stores']], [False, False])

    def test_window_warns_about_accounts(self):
        self.account('eBay US', 'ebay')
        self.account('Amazon AMH')
        self.assertEqual(self.window()['missing_accounts'], [{'store': 'WMS', 'vendor': 'Amazon US', 'choose': True}])
        self.link(self.wms, 'amazon', self.amazon)
        self.link(self.store('AMH'), 'amazon', self.amazon)
        self.set_up('US', ['WMS', 'ZAK'])
        self.set_up('AMH', ['AMH'])
        data = self.window()
        self.assertEqual(data['missing_accounts'], [])
        self.assertEqual(data['shared_accounts'], [{'name': 'Amazon US', 'laptops': ['AMH', 'US']}])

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
        self.assertEqual(self.one()['busy_store'], 'WMS')
        for res in (self.post(laptop=self.one()['id']), self.remove(self.one()['id'])):
            self.assertEqual(res.status_code, 409)
            self.assertIn('WMS', res.data['detail'])
        # Another laptop can be added, also with that store: the order in work stays where it is.
        self.set_up('WMS 2', ['WMS'])
        self.assertEqual([r['busy_store'] for r in self.window()['laptops']], ['WMS', ''])
        self.assertEqual(laptop.get(f'/api/v1/ingest/order-bot/jobs/{run.id}/').status_code, 200)
        AutoOrderRun.objects.filter(pk=run.pk).update(last_seen_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self.one()['busy_store'], '')
        self.assertEqual(self.remove(self.one()['id']).status_code, 204)

    def test_remove(self):
        _, by_hand = self.by_hand()
        laptop, _, _ = self.set_up(stores=['WMS'])
        other, _, _ = self.set_up('ZAK', ['ZAK'])
        self.assertEqual(self.c.delete(f'{WINDOW}?store={self.wms.id}').status_code, 404)    # which one?
        self.assertEqual(self.remove(self.one()['id']).status_code, 204)
        self.assertEqual(([r['name'] for r in self.window()['laptops']], self.window()['no_laptop']), (['ZAK'], ['WMS']))
        self.assertIn(laptop.get(NEXT, ASKS).status_code, (401, 403))
        self.assertEqual([c.get(NEXT, ASKS).status_code for c in (other, by_hand)], [200, 200])


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class PurchaseAccountOfAStoreTests(TestCase):
    """A US store never buys with the account of another brand without being told to."""

    def setUp(self):
        self.user = User.objects.create_user(username='pa', email='pa@example.com', password='pw12345678')
        self.etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.amh = self.store('AMH-ETSY')
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def store(self, name, region='USA', vendor='amazon'):
        return Store.objects.create(user=self.user, name=name, region=region, api_token='t', marketplace=self.etsy,
                                    auto_buy_vendor=vendor)

    def account(self, name, region='USA', vendor='amazon', **kw):
        return PurchaseAccount.objects.create(user=self.user, name=name, vendor=vendor, region=region, **kw)

    def save(self, store, account_new, vendor='amazon'):
        return self.c.patch(f'/api/v1/stores/{store.id}/', {'auto_buy_vendors': [
            {'vendor': vendor, 'account_new': account_new}]}, format='json')

    def linked(self, store):
        return Store.objects.get(pk=store.pk).auto_buy_entries.get().account

    def test_with_several_accounts_the_store_must_say_which(self):
        self.assertIn('Add a purchase account for Amazon US', no_account_text(self.amh, 'amazon'))
        only = self.account('WMS Amazon')
        self.assertEqual(purchase_account_for(self.amh), only)
        second = self.account('AMH Amazon')
        self.assertIsNone(purchase_account_for(self.amh))
        self.assertIn('Choose the one AMH-ETSY buys with', no_account_text(self.amh, 'amazon'))
        StoreAutoBuyVendor.objects.create(store=self.amh, vendor='amazon', account=second)
        self.assertEqual(purchase_account_for(self.amh), second)

    def test_au_stores_choose_as_before(self):
        kogan = self.store('Kogan', 'AU', 'amazon_au')
        first = self.account('A1', 'AU', 'amazon_au')
        self.account('A2', 'AU', 'amazon_au')
        self.assertEqual(purchase_account_for(kogan), first)

    def test_a_new_us_account_gets_its_own_name(self):
        wms = self.account('WMS Amazon', chrome_profile='Default', email='wms@example.com')
        res = self.save(self.amh, {'name': '  AMH   Amazon ', 'email': 'amh@example.com'})
        self.assertEqual(res.status_code, 200, res.data)
        made = self.linked(self.amh)
        self.assertEqual((made.name, made.email, made.region), ('AMH Amazon', 'amh@example.com', 'USA'))
        res = self.save(self.store('SSL'), {'name': 'amh amazon'})
        self.assertEqual(res.status_code, 400)
        self.assertIn('already have a purchase account named', str(res.data))
        wms.refresh_from_db()
        self.assertEqual(wms.email, 'wms@example.com')

    def test_another_email_is_another_account_even_with_the_same_chrome_profile(self):
        wms = self.account('Amazon US', chrome_profile='Default', email='wms@example.com')
        self.assertEqual(self.save(self.amh, {'chrome_profile': 'Default', 'email': 'amh@example.com'}).status_code, 200)
        self.assertNotEqual(self.linked(self.amh).pk, wms.pk)
        self.assertEqual(self.linked(self.amh).name, 'Amazon US 2')
        wms.refresh_from_db()
        self.assertEqual(wms.email, 'wms@example.com')
        again = self.store('AMH')
        self.assertEqual(self.save(again, {'chrome_profile': 'Default', 'email': 'wms@example.com'}).status_code, 200)
        self.assertEqual(self.linked(again).pk, wms.pk)
