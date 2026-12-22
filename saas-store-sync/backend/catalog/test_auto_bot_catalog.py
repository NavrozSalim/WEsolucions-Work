"""Catalog page, Send to Auto Bot: which products go in the file, and queueing it."""
from __future__ import annotations

import io
import shutil
import tempfile
from decimal import Decimal

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.test import TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from catalog.excel_ingest_views import remember_stores
from catalog.models import HebScrapeJob, ProductMapping, TemporaryOfsSku
from catalog.temporary_ofs import invalidate_ofs_keys
from catalog.test_auto_bot_ingest import make_token, xlsx
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store, StoreVendorPriceSettings
from vendor.models import Vendor

User = get_user_model()
_MEDIA = tempfile.mkdtemp(prefix='auto_bot_catalog_')


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode(), MEDIA_ROOT=_MEDIA)
class SendToAutoBotTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(_MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        invalidate_ofs_keys()
        self.reverb, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.vendor, _ = Vendor.objects.get_or_create(code='amazonus', defaults={'name': 'AmazonUS'})
        self.vendor2, _ = Vendor.objects.get_or_create(code='ebayus', defaults={'name': 'EbayUS'})
        self.user = User.objects.create_user(username='cat_a', email='cat_a@example.com', password='pass12345')
        self.other = User.objects.create_user(username='cat_b', email='cat_b@example.com', password='pass12345')
        self.store = self.make_store(self.reverb)
        self.api = APIClient()
        self.api.force_authenticate(self.user)

    def make_store(self, marketplace, name='mms'):
        return Store.objects.create(
            user=self.user, name=name, region='USA', api_token='tok', marketplace=marketplace,
        )

    def add(self, sku, price='10.00', stock=5, status='scraped', vendor=None, **extra):
        product = Product.objects.create(
            owner=self.user, vendor=vendor or self.vendor, vendor_sku=f'V-{Product.objects.count()}',
        )
        return ProductMapping.objects.create(
            store=self.store, product=product, marketplace_child_sku=sku,
            store_price=Decimal(price) if price is not None else None,
            store_stock=stock, sync_status=status, is_active=True, **extra,
        )

    def url(self, tail, store=None):
        return f'/api/v1/stores/{(store or self.store).id}/catalog/auto-bot/{tail}/'

    def prepare(self, api=None, **body):
        body.setdefault('scope', 'all')
        return (api or self.api).post(self.url('prepare'), body, format='json')

    def send(self, snapshot):
        return self.api.post(self.url('send'), {'snapshot': snapshot}, format='json')

    def rows(self, content):
        return [list(r) for r in load_workbook(io.BytesIO(content)).active.iter_rows(values_only=True)]

    # --- rows

    def test_pending_products_are_never_in_the_file(self):
        self.add('READY')
        self.add('WAIT', status='pending')
        for scope in ('all', 'changed'):
            data = self.prepare(scope=scope).json()
            self.assertEqual([r['sku'] for r in data['preview']], ['READY'])
            self.assertEqual(data['skipped']['pending'], 1)

    def test_file_has_the_store_name_and_marketplace_sku(self):
        self.add('=A1', price='97.805', stock=3)
        self.add('', marketplace_parent_sku='PARENT', price='5')
        data = self.prepare().json()
        self.assertEqual(data['store_name'], 'MMS')
        resp = self.api.get(self.url('file'), {'snapshot': data['snapshot']})
        self.assertEqual(self.rows(b''.join(resp.streaming_content)), [
            ['store_name', 'sku', 'price', 'quantity'],
            ['MMS', '=A1', 97.81, 3],
            ['MMS', 'PARENT', 5, 5],
        ])

    def test_failed_goes_with_no_price_and_held_goes_with_zero(self):
        self.add('BAD', price='489.99', stock=0, status='failed')
        self.add('BAD3', price='489.99', stock=0, status='needs_attention')
        self.add('HELD', price='20', stock=9)
        TemporaryOfsSku.objects.create(store=self.store, sku_key='held', sku='HELD')
        invalidate_ofs_keys()
        got = {r['sku']: (r['price'], r['quantity']) for r in self.prepare().json()['preview']}
        self.assertEqual(got, {'BAD': ('', '0'), 'BAD3': ('', '0'), 'HELD': ('20.00', '0')})

    def test_products_that_cannot_be_sent_are_counted(self):
        self.add('')
        self.add('NOPRICE', price=None)
        self.add('SAME')
        self.add('SAME')
        self.add('CLASH', stock=1)
        self.add('CLASH', stock=2)
        data = self.prepare().json()
        self.assertEqual([r['sku'] for r in data['preview']], ['SAME'])
        self.assertEqual(
            (data['skipped']['no_sku'], data['skipped']['not_ready'], data['skipped']['duplicate']), (1, 1, 3),
        )

    def test_one_vendor_only(self):
        StoreVendorPriceSettings.objects.create(store=self.store, vendor=self.vendor2)
        self.add('AMZ')
        self.add('EBAY', vendor=self.vendor2)
        data = self.prepare(vendor_id=str(self.vendor2.id)).json()
        self.assertEqual([r['sku'] for r in data['preview']], ['EBAY'])

    def test_status_stock_and_search_filters(self):
        self.add('GTR-IN', stock=5)
        self.add('GTR-OUT', stock=0, status='synced')
        self.add('GTR-BAD', price='489.99', stock=0, status='failed')
        self.add('GTR-HELD', stock=9)
        self.add('GTR-WAIT', status='pending')
        self.add('DRUM', stock=2)
        TemporaryOfsSku.objects.create(store=self.store, sku_key='gtr-held', sku='GTR-HELD')
        invalidate_ofs_keys()

        def skus(**body):
            data = self.prepare(**body).json()
            self.assertEqual(data['count'], len(data['preview']))
            return {r['sku'] for r in data['preview']}, data['skipped']['pending']

        self.assertEqual(skus(status='failed'), ({'GTR-BAD'}, 0))
        self.assertEqual(skus(stock='in'), ({'GTR-IN', 'DRUM'}, 1))
        self.assertEqual(skus(stock='out'), ({'GTR-OUT', 'GTR-BAD', 'GTR-HELD'}, 1))
        self.assertEqual(skus(search='gtr', stock='in'), ({'GTR-IN'}, 1))
        self.assertEqual(skus(search='drum'), ({'DRUM'}, 0))
        self.assertEqual(skus(search='gtr', status='synced', stock='in'), (set(), 0))

    def test_pending_and_unknown_filters_are_refused(self):
        self.add('A')
        for body in ({'status': 'pending'}, {'status': 'nope'}, {'stock': 'nope'}):
            self.assertEqual(self.prepare(**body).status_code, 400, body)

    def test_a_filter_cannot_hide_a_sku_clash(self):
        self.add('CLASH', stock=0)
        self.add('CLASH', stock=5, status='synced')
        for body in ({'stock': 'in'}, {'status': 'synced'}):
            data = self.prepare(**body).json()
            self.assertEqual((data['count'], data['skipped']['duplicate']), (0, 1), body)

    def test_filtered_file_is_the_one_sent(self):
        self.add('IN', stock=5)
        self.add('OUT', stock=0)
        snapshot = self.prepare(stock='in').json()['snapshot']
        self.prepare()  # an older request finishing later must not replace what the user checked
        self.assertEqual(self.send(snapshot).status_code, 201)
        with HebScrapeJob.objects.get().input_file.open('rb') as fh:
            self.assertEqual([r[1] for r in self.rows(fh.read())[1:]], ['IN'])

    def test_changed_only_compares_with_finished_files(self):
        self.add('SAME', price='10', stock=5)
        self.add('PRICE', price='11', stock=5)
        self.add('STOCK', price='10', stock=6)
        self.add('NEW')
        self.add('OUT', price='489.99', stock=0, status='failed')

        def finished(user, rows):
            job = HebScrapeJob(
                requested_by=user, vendor_code='reverb', job_type='reverb-stock', store_name='MMS',
                status=HebScrapeJob.Status.DONE,
            )
            job.done_file.save('done.xlsx', ContentFile(xlsx('d.xlsx', rows).read()), save=False)
            job.save()

        finished(self.user, [['MMS', s, '10.00', '5'] for s in ('SAME', 'PRICE', 'STOCK', 'OUT')])
        finished(self.user, [['MMS', 'OUT', '', '0']])
        finished(self.other, [['MMS', 'NEW', '10.00', '5']])  # another account's MMS
        data = self.prepare(scope='changed').json()
        self.assertEqual({r['sku'] for r in data['preview']}, {'PRICE', 'STOCK', 'NEW'})
        self.assertEqual(data['skipped']['unchanged'], 2)

    # --- sending

    def test_sent_file_is_the_checked_one_without_rows_that_went_pending(self):
        kept = self.add('KEEP', price='10')
        gone = self.add('GONE')
        snapshot = self.prepare().json()['snapshot']
        ProductMapping.objects.filter(pk=kept.pk).update(store_price=Decimal('99'))
        ProductMapping.objects.filter(pk=gone.pk).update(sync_status='pending')
        resp = self.send(snapshot)
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()['removed'], 1)
        _, raw = make_token('lap', ['reverb'], self.user)
        laptop = APIClient()
        laptop.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        job = laptop.get('/api/v1/ingest/reverb/next-job/').json()
        self.assertEqual((job['store_name'], job['job_type']), ('MMS', 'reverb-stock'))
        content = b''.join(laptop.get(job['file_url']).streaming_content)
        self.assertEqual(self.rows(content)[1:], [['MMS', 'KEEP', 10, 5]])

    def test_second_job_for_the_store_is_refused_until_the_first_ends(self):
        self.add('A')
        self.assertEqual(self.send(self.prepare().json()['snapshot']).status_code, 201)
        data = self.prepare().json()
        self.assertTrue(data['active_job'])
        self.assertEqual(self.send(data['snapshot']).status_code, 409)
        HebScrapeJob.objects.update(status=HebScrapeJob.Status.CANCELLED)
        self.assertEqual(self.send(data['snapshot']).status_code, 201)

    def test_old_snapshot_and_empty_file_are_refused(self):
        self.add('A', status='pending')
        old = self.prepare().json()['snapshot']
        for _ in range(4):
            new = self.prepare().json()['snapshot']
        self.assertEqual(self.send('nonsense').status_code, 410)
        self.assertEqual(self.send(old).status_code, 410)
        self.assertEqual(self.api.get(self.url('file'), {'snapshot': old}).status_code, 410)
        self.assertEqual(self.send(new).status_code, 400)
        self.assertEqual(HebScrapeJob.objects.count(), 0)

    def test_other_users_and_other_marketplaces_are_refused(self):
        api = APIClient()
        api.force_authenticate(self.other)
        self.assertEqual(self.prepare(api=api).status_code, 404)
        walmart, _ = Marketplace.objects.get_or_create(code='walmart', defaults={'name': 'Walmart'})
        store = self.make_store(walmart, 'WM')
        self.assertEqual(self.api.post(self.url('prepare', store), {}, format='json').status_code, 400)

    def test_laptop_state(self):
        self.add('A')

        def state():
            return self.prepare().json()['laptop']['state']

        self.assertEqual(state(), 'none')
        tok, _ = make_token('lap', ['reverb'], self.user)
        self.assertEqual(state(), 'offline')
        tok.last_used_at = timezone.now()
        tok.save()
        self.assertEqual(state(), 'free')
        HebScrapeJob.objects.create(
            requested_by=self.user, vendor_code='reverb', job_type='reverb-sku', store_name='IQ',
            status=HebScrapeJob.Status.CLAIMED, claimed_at=timezone.now(), claimed_by_token=tok,
        )
        self.assertEqual(state(), 'busy')
        remember_stores(tok, {'IQ'})
        self.assertEqual(state(), 'none')
