"""Orders page lights: each store shows only its own bots, and a light is on only when a laptop that can work for
that store is running."""
import hashlib
from datetime import timedelta

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from catalog.models import IngestToken
from marketplace.models import Marketplace
from stores import fetch_laptops
from stores.models import AutoOrderRun, Store

User = get_user_model()
NEXT = '/api/v1/ingest/order-bot/next-job/'
ORDER = 'run,fetch_orders,purchase,lookup_order,read_product'
TRACKING = 'tracking,upload_tracking'


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class StoreBotLightTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='li', email='li@example.com', password='pw12345678')
        self.wms = self.store('WMS', 'reverb', 'USA', 'amazon')
        self.zak = self.store('ZAK', 'reverb', 'USA', 'ebay')
        self.kogan = self.store('Kogan-TFS', 'kogan', 'AU', 'amazon_au')
        self.mydeal = self.store('BW-P&P', 'mydeal', 'AU', 'costco_au')
        self.c = APIClient()
        self.c.force_authenticate(self.user)

    def store(self, name, code, region, vendor):
        mp = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})[0]
        return Store.objects.create(user=self.user, name=name, region=region, api_token='t', marketplace=mp,
                                    auto_buy_vendor=vendor)

    def token(self, label, scopes=('order-bot',), owner=True, **kw):
        raw = f'{label}-' + 'z' * 30
        IngestToken.objects.create(label=label, token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                   token_prefix=raw[:8], scopes=list(scopes),
                                   created_by=self.user if owner is True else owner, **kw)
        return self.laptop(raw)

    def laptop(self, raw):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        return c

    def lights(self, store):
        bots = self.c.get(f'/api/v1/stores/{store.id}/orders/fetch-file/').data['bots']
        return {k: v['online'] for k, v in bots.items()}

    def later(self, minutes, *runs):
        """Move what was recorded so far into the past, as if this many minutes went by."""
        back = timedelta(minutes=minutes)
        for t in IngestToken.objects.all():
            for poll in t.last_poll.values():
                poll['at'] = (timezone.datetime.fromisoformat(poll['at']) - back).isoformat()
                poll['seen'] = {k: (timezone.datetime.fromisoformat(v) - back).isoformat() for k, v in poll['seen'].items()}
            t.last_used_at = t.last_used_at and t.last_used_at - back
            t.save()
        for run in runs:
            run.refresh_from_db()
            run.claimed_at -= back
            run.last_seen_at -= back
            run.save()

    def purchase(self, store):
        return AutoOrderRun.objects.create(
            store=store, user=self.user, account_name='a', vendor=store.auto_buy_vendor, place=True,
            marketplace='reverb', kind=AutoOrderRun.Kind.READ_PRODUCT, status=AutoOrderRun.Status.PENDING)

    def test_a_store_shows_only_the_bots_that_work_for_it(self):
        self.assertEqual(self.lights(self.wms), {'order': False, 'tracking': False})
        self.assertEqual(self.lights(self.kogan), {'order': False, 'tracking': False})
        self.assertEqual(self.lights(self.mydeal), {'order': False, 'tracking': False, 'inventory': False})

    def test_order_bot_light_follows_the_stores_country(self):
        au, us = self.token('au-laptop'), self.token('us-laptop')
        au.get(NEXT, {'kinds': ORDER, 'regions': 'au'})
        self.assertEqual((self.lights(self.kogan)['order'], self.lights(self.wms)['order']), (True, False))
        us.get(NEXT, {'kinds': ORDER, 'regions': 'us'})
        self.assertTrue(self.lights(self.wms)['order'])
        bots = self.c.get(f'/api/v1/stores/{self.wms.id}/orders/fetch-file/').data['bots']
        self.assertEqual(bots['order']['laptop'], 'us-laptop')
        self.later(3)
        au.get(NEXT, {'kinds': ORDER, 'regions': 'au'})
        self.assertEqual((self.lights(self.kogan)['order'], self.lights(self.wms)['order']), (True, False))

    def test_two_laptops_with_the_same_token_do_not_hide_each_other(self):
        shared = self.token('shared')
        for _ in range(2):
            shared.get(NEXT, {'kinds': ORDER, 'regions': 'us'})
            shared.get(NEXT, {'kinds': ORDER, 'regions': 'au'})
        self.assertEqual((self.lights(self.kogan)['order'], self.lights(self.wms)['order']), (True, True))
        self.later(3)
        shared.get(NEXT, {'kinds': ORDER, 'regions': 'au'})
        self.assertEqual((self.lights(self.kogan)['order'], self.lights(self.wms)['order']), (True, False))

    def test_a_laptop_without_countries_serves_every_store(self):
        self.token('old').get(NEXT, {'kinds': ORDER})
        self.assertEqual((self.lights(self.kogan)['order'], self.lights(self.wms)['order']), (True, True))

    def test_busy_bot_stays_online_and_goes_off_when_it_stops_reporting(self):
        us = self.token('us-laptop')
        run = self.purchase(self.wms)
        job = us.get(NEXT, {'kinds': ORDER, 'regions': 'us'}).data
        self.assertEqual(job['job_id'], str(run.id))
        self.later(12, run)
        self.assertFalse(self.lights(self.wms)['order'])  # silent for 12 minutes
        us.get(job['status_url'])  # still working on the order
        self.assertTrue(self.lights(self.wms)['order'])
        self.assertFalse(self.lights(self.kogan)['order'])

    def test_fetch_laptop_has_its_own_light_only_on_its_stores(self):
        _, raw = fetch_laptops.create_token(self.user.id, 'WMS')
        laptop = self.laptop(raw)
        self.assertEqual(self.lights(self.wms), {'order': False, 'fetch': False, 'tracking': False})
        laptop.get(NEXT, {'kinds': 'fetch_orders', 'regions': 'us'})
        self.assertEqual(self.lights(self.wms), {'order': False, 'fetch': True, 'tracking': False})
        self.assertEqual(self.lights(self.zak), {'order': False, 'tracking': False})
        self.c.post(f'/api/v1/stores/{self.wms.id}/orders/fetch-file/')
        job = laptop.get(NEXT, {'kinds': 'fetch_orders', 'regions': 'us'}).data
        self.later(8, AutoOrderRun.objects.get(pk=job['job_id']))
        laptop.get(job['status_url'])
        self.assertTrue(self.lights(self.wms)['fetch'])

    def test_tracking_bot_is_not_the_order_bot(self):
        self.token('tracking').get(NEXT, {'kinds': TRACKING})
        self.assertEqual(self.lights(self.kogan), {'order': False, 'tracking': True})
        self.assertEqual(self.lights(self.wms), {'order': False, 'tracking': False})

    def test_inventory_bot_only_for_the_stores_its_laptop_runs(self):
        other = self.store('BW-TFS', 'mydeal', 'AU', 'amazon_au')
        self.token('inv', ['inventory-bot'], stores=['BW-P&P']).get('/api/v1/ingest/inventory-bot/next-job/')
        self.assertEqual((self.lights(self.mydeal)['inventory'], self.lights(other)['inventory']), (True, False))

    def test_another_users_laptop_and_a_stopped_token_do_not_count(self):
        other = User.objects.create_user(username='o3', email='o3@example.com', password='pw12345678')
        self.token('theirs', owner=other).get(NEXT, {'kinds': ORDER})
        self.token('mine').get(NEXT, {'kinds': ORDER})
        self.assertTrue(self.lights(self.wms)['order'])
        IngestToken.objects.filter(label='mine').update(is_active=False)
        self.assertFalse(self.lights(self.wms)['order'])
