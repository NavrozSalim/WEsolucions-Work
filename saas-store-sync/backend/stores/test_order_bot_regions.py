"""Order bot laptops per country: a laptop that says ``regions=us`` only gets US store jobs, and the other way round."""
import hashlib

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import IngestToken
from marketplace.models import Marketplace
from stores.models import AutoOrderRun, Store

User = get_user_model()
NEXT = '/api/v1/ingest/order-bot/next-job/'


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class OrderBotRegionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='obr', email='obr@example.com', password='pw12345678')
        kogan = Marketplace.objects.get_or_create(code='kogan', defaults={'name': 'Kogan'})[0]
        etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        au = Store.objects.create(user=self.user, name='Kogan-TFS', region='AU', api_token='t', marketplace=kogan,
                                  auto_buy_vendor='amazon_au')
        us = Store.objects.create(user=self.user, name='Etsy US', region='USA', api_token='t', marketplace=etsy,
                                  auto_buy_vendor='amazon')
        # The AU job waits longer, so a laptop without regions would take it first.
        self.au_run = self._run(au, 'kogan')
        self.us_run = self._run(us, 'reverb')
        raw = 'laptop-obr-' + 'z' * 30
        IngestToken.objects.create(label='laptop-obr', token_hash=hashlib.sha256(raw.encode()).hexdigest(),
                                   token_prefix=raw[:8], scopes=['order-bot'], created_by=self.user)
        self.laptop = APIClient()
        self.laptop.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')

    def _run(self, store, marketplace):
        return AutoOrderRun.objects.create(store=store, user=self.user, account_name='acct', vendor='amazon',
                                           marketplace=marketplace, kind=AutoOrderRun.Kind.FETCH_ORDERS,
                                           status=AutoOrderRun.Status.PENDING)

    def claim(self, **params):
        return self.laptop.get(NEXT, {'kinds': 'run,fetch_orders,purchase', **params}).data

    def test_us_laptop_skips_the_older_au_job(self):
        job = self.claim(regions='us')
        self.assertEqual((job['job_id'], job['region']), (str(self.us_run.id), 'us'))
        self.assertIsNone(self.claim(regions='us')['job_id'])  # the AU job is never handed to it
        self.au_run.refresh_from_db()
        self.assertEqual(self.au_run.status, AutoOrderRun.Status.PENDING)

    def test_au_laptop_gets_only_au_jobs(self):
        job = self.claim(regions='au')
        self.assertEqual((job['job_id'], job['region']), (str(self.au_run.id), 'au'))
        self.assertIsNone(self.claim(regions='au')['job_id'])

    def test_laptop_without_regions_takes_any_job_as_before(self):
        self.assertEqual(self.claim()['job_id'], str(self.au_run.id))
        self.assertEqual(self.claim()['job_id'], str(self.us_run.id))

    def test_both_regions_and_unknown_words(self):
        self.assertEqual(self.claim(regions='US, au')['job_id'], str(self.au_run.id))
        # Only unknown words: treated as nothing sent (every region).
        self.assertEqual(self.claim(regions='nz')['job_id'], str(self.us_run.id))
