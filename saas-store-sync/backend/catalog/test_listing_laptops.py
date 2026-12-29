"""One-click listing laptops: the Store list, who gets which job, live progress, the Etsy hold and the setup file."""
from __future__ import annotations

import io
import shutil
import tempfile
import zipfile
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone
from openpyxl import load_workbook
from rest_framework.test import APIClient

from catalog import listing_bot_package as bots
from catalog import listing_laptops as ll
from catalog.auto_bot_catalog import laptop_state
from catalog.models import HebScrapeJob, IngestToken
from catalog.test_auto_bot_ingest import make_token, xlsx
from users.models import Organization

User = get_user_model()
MEDIA = tempfile.mkdtemp(prefix='listing_laptops_')
LIST = ['MMS', 'AMH', 'TSS', 'ZAK', 'WMS', 'INHA', 'SSL', 'IQ', 'ZYCOM']


@override_settings(MEDIA_ROOT=MEDIA, FRONTEND_URL='https://app.example.com')
class ListingLaptopTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(username='ll_a', email='ll_a@example.com')
        self.mate = User.objects.create_user(username='ll_m', email='ll_m@example.com')
        self.other = User.objects.create_user(username='ll_b', email='ll_b@example.com')
        org = Organization.objects.create(name='Team', owner=self.user)
        User.objects.filter(id__in=[self.user.id, self.mate.id]).update(organization=org)
        self.user.refresh_from_db()
        self.mate.refresh_from_db()
        self.page, self.mate_page, self.other_page = (self.client_for(u) for u in (self.user, self.mate, self.other))

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    @staticmethod
    def laptop(raw):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        return client

    def setup_file(self, account='AMH', page=None):
        res = (page or self.page).post('/api/v1/auto-bot/laptops/setup/', {'account': account}, format='json')
        return res, (res.content.decode() if res.status_code == 200 else '')

    def new_laptop(self, account='AMH', page=None):
        """A set-up laptop that has asked for work once."""
        res, text = self.setup_file(account, page)
        self.assertEqual(res.status_code, 200, res.content)
        client = self.laptop(text.split('set "SPH_TOKEN=')[1].split('"')[0])
        self.poll(client, 'reverb', account)
        return client

    @staticmethod
    def poll(client, vendor, stores='AMH', **more):
        return client.get(f'/api/v1/ingest/{vendor}/next-job/', {'stores': stores, 'version': '1-2-3', **more}).json()

    def send(self, job_type='etsy-stock', stores=('AMH',), store='', page=None):
        rows = [[s, f'SKU-{n}', 10, 2] for n, s in enumerate(stores)]
        return (page or self.page).post('/api/v1/auto-bot/jobs/', {
            'job_type': job_type, 'store_name': store, 'file': xlsx('p.xlsx', rows)}, format='multipart')

    def job(self, **kw):
        res = self.send(**kw)
        self.assertEqual(res.status_code, 201, res.content)
        return res.json()['jobs'][0]

    def row(self, job_id, page=None):
        return next(j for j in (page or self.page).get('/api/v1/auto-bot/jobs/').json()['jobs'] if j['id'] == job_id)

    def account(self, name='AMH', page=None):
        data = (page or self.page).get('/api/v1/auto-bot/laptops/').json()
        return next(a for a in data['accounts'] if a['account'] == name)

    # --- the Store list and names

    def test_store_list_per_job(self):
        types = {t['value']: t['stores'] for t in self.page.get('/api/v1/auto-bot/jobs/').json()['job_types']}
        self.assertEqual([s['label'] for s in types['reverb-stock']], LIST)
        self.assertEqual([s['label'] for s in types['etsy-create']], [f'{s}-ETSY' for s in LIST])
        self.assertEqual([s['value'] for s in types['etsy-create']], LIST)

    def test_an_etsy_file_may_say_amh_or_amh_etsy(self):
        jobs = self.send(stores=('AMH', 'amh-etsy', 'IQ-ETSY')).json()['jobs']
        self.assertEqual([(j['store_name'], j['store_label'], j['file_name']) for j in jobs],
                         [('AMH', 'AMH-ETSY', 'p - AMH-ETSY.xlsx'), ('IQ', 'IQ-ETSY', 'p - IQ-ETSY.xlsx')])
        sheet = load_workbook(HebScrapeJob.objects.get(id=jobs[0]['id']).input_file.open('rb')).active
        self.assertEqual([r[0] for r in sheet.iter_rows(min_row=2, values_only=True)], ['AMH', 'AMH'])
        chosen = self.send(stores=('AMH-ETSY', 'IQ'), store='AMH-ETSY').json()['jobs']
        self.assertEqual([j['store_name'] for j in chosen], ['AMH'])

    def test_an_etsy_store_in_a_reverb_job_is_refused(self):
        res = self.send('reverb-stock', stores=('AMH', 'AMH-ETSY'))
        self.assertEqual(res.status_code, 400)
        self.assertIn('Row 3 is for AMH-ETSY, an Etsy store', res.json()['error'])

    def test_a_chosen_store_fills_rows_without_a_store_name(self):
        job = self.job(job_type='reverb-stock', stores=('', 'AMH'), store='AMH')
        sheet = load_workbook(HebScrapeJob.objects.get(id=job['id']).input_file.open('rb')).active
        self.assertEqual([r[0] for r in sheet.iter_rows(min_row=2, values_only=True)], ['AMH', 'AMH'])
        self.assertEqual(self.send('reverb-stock', stores=('', 'AMH')).status_code, 400)

    # --- setup file and laptop

    def test_setup_file(self):
        res, text = self.setup_file('AMH')
        self.assertIn('AMH-listing-laptop-setup.bat', res['Content-Disposition'])
        for part in ('set "SPH_ACCOUNT=AMH"', 'https://app.example.com', '/api/v1/ingest/listing-bot/package/',
                     r'app\runner\setup\listing.ps1', 'SellerPilotListingBot'):
            self.assertIn(part, text)
        self.assertNotIn('{{', text)
        self.assertNotRegex(text, r'(?<!\r)\n')
        token = IngestToken.objects.get()
        self.assertEqual((token.scopes, token.stores, token.created_by), (['reverb', 'etsy', 'listing-laptop'], ['AMH'], self.user))
        self.assertEqual(self.setup_file('MZM')[0].status_code, 400)

    def test_zycom_has_a_laptop_of_its_own_and_can_share_one(self):
        self.assertIsNone(self.account('ZYCOM')['laptop'])
        self.assertEqual(self.account('ZYCOM')['stores'], ['ZYCOM', 'ZYCOM-ETSY'])
        amh, zycom = self.new_laptop('AMH'), self.new_laptop('ZYCOM')
        jobs = [self.job(job_type='reverb-stock', stores=('ZYCOM',)), self.job(stores=('ZYCOM-ETSY',), store='ZYCOM')]
        self.assertEqual([j['store_label'] for j in jobs], ['ZYCOM', 'ZYCOM-ETSY'])
        self.assertFalse(self.poll(amh, 'reverb', 'AMH', accounts='AMH,ZYCOM').get('job_id'))
        self.assertEqual(self.poll(zycom, 'reverb', 'ZYCOM', accounts='AMH,ZYCOM')['job_id'], jobs[0]['id'])
        self.assertEqual(self.account('AMH')['laptop']['shares_with'], ['ZYCOM'])

    def test_laptop_states_on_the_page(self):
        self.assertIsNone(self.account()['laptop'])
        _, text = self.setup_file()
        self.assertFalse(self.account()['laptop']['started'])
        client = self.laptop(text.split('set "SPH_TOKEN=')[1].split('"')[0])
        self.poll(client, 'etsy')
        laptop = self.account(page=self.mate_page)['laptop']
        self.assertEqual((laptop['started'], laptop['online'], laptop['version']), (True, True, '1-2-3'))
        self.assertIsNone(self.account(page=self.other_page)['laptop'])
        self.assertEqual(self.page.get('/api/v1/auto-bot/laptops/').json()['laptops'], [])

    def test_a_new_file_replaces_the_laptop_but_not_while_it_works(self):
        client = self.new_laptop()
        job = self.job()
        self.assertEqual(self.poll(client, 'etsy')['job_id'], job['id'])
        res, _ = self.setup_file(page=self.mate_page)
        self.assertEqual(res.status_code, 409)
        self.assertIn('AMH-ETSY', res.json()['error'])
        laptop = self.account()['laptop']['id']
        self.assertEqual(self.page.delete(f'/api/v1/auto-bot/laptops/{laptop}/').status_code, 409)
        self.assertEqual(self.other_page.delete(f'/api/v1/auto-bot/laptops/{laptop}/').status_code, 404)
        IngestToken.objects.update(last_used_at=timezone.now() - timedelta(minutes=11))   # switched off halfway
        self.new_laptop(page=self.mate_page)
        self.assertEqual(IngestToken.objects.filter(is_active=True).count(), 1)
        self.assertEqual(self.poll_status(client), 403)
        self.assertEqual(self.row(job['id'])['status'], 'failed')

    @staticmethod
    def poll_status(client):
        return client.get('/api/v1/ingest/etsy/next-job/').status_code

    # --- who gets which job

    def test_only_its_account_and_its_team(self):
        client = self.new_laptop()
        self.job(stores=('IQ',))
        self.job(page=self.other_page)
        self.assertIsNone(self.poll(client, 'etsy')['job_id'])
        mates = self.job(page=self.mate_page)
        self.assertEqual(self.poll(client, 'etsy')['job_id'], mates['id'])

    def test_a_running_listing_laptop_goes_before_a_laptop_set_up_by_hand(self):
        _, raw = make_token('worker-1', ['reverb', 'etsy'], None)
        hand = self.laptop(raw)
        first = self.job()
        self.setup_file()                       # downloaded, but the laptop is not started yet
        self.assertEqual(self.poll(hand, 'etsy', 'AMH,IQ')['job_id'], first['id'])
        hand.post(f'/api/v1/ingest/etsy/jobs/{first["id"]}/complete/', {'status': 'done'}, format='json')
        client = self.new_laptop()
        own, others = self.job(), self.job(page=self.other_page)
        iq = self.job(stores=('IQ',))
        self.assertEqual(self.poll(hand, 'etsy', 'AMH,IQ')['job_id'], others['id'])
        hand.post(f'/api/v1/ingest/etsy/jobs/{others["id"]}/complete/', {'status': 'done'}, format='json')
        self.assertEqual(self.poll(hand, 'etsy', 'AMH,IQ')['job_id'], iq['id'])
        self.assertEqual(self.poll(client, 'etsy')['job_id'], own['id'])

    def test_a_laptop_signed_in_to_one_marketplace(self):
        """No Etsy login yet: the page says so, and the Etsy job is free for a laptop set up by hand."""
        client = self.new_laptop()
        self.assertEqual(self.account()['laptop']['missing'], [])       # an older bot does not tell
        self.poll(client, 'reverb', shops='reverb')
        self.assertEqual(self.account()['laptop']['missing'], ['Etsy'])
        etsy, reverb = self.job(), self.job(job_type='reverb-stock')
        self.assertEqual((self.row(etsy['id'])['has_laptop'], self.row(reverb['id'])['has_laptop']), (False, True))
        _, raw = make_token('worker-1', ['reverb', 'etsy'], None)
        hand = self.laptop(raw)
        self.assertIsNone(self.poll(hand, 'reverb')['job_id'])
        self.assertEqual(self.poll(hand, 'etsy')['job_id'], etsy['id'])
        hand.post(f'/api/v1/ingest/etsy/jobs/{etsy["id"]}/complete/', {'status': 'done'}, format='json')
        self.assertEqual(self.poll(client, 'reverb', shops='reverb')['job_id'], reverb['id'])
        client.post(f'/api/v1/ingest/reverb/jobs/{reverb["id"]}/complete/', {'status': 'done'}, format='json')
        self.poll(client, 'reverb', shops='reverb,etsy')                # signed in to Etsy now
        self.assertEqual(self.account()['laptop']['missing'], [])
        etsy = self.job()
        self.assertIsNone(self.poll(hand, 'etsy')['job_id'])
        self.assertEqual(self.poll(client, 'etsy', shops='reverb,etsy')['job_id'], etsy['id'])

    def test_one_laptop_with_several_accounts(self):
        """It has a token for each account. While it works for MMS, AMH is not shown as switched off."""
        amh, mms = self.new_laptop(), self.new_laptop('MMS')
        self.poll(amh, 'reverb', accounts='AMH,MMS')
        self.assertEqual(self.account()['laptop']['shares_with'], [])       # only one of them says so
        self.poll(mms, 'reverb', 'MMS', accounts='AMH,MMS')
        self.assertEqual((self.account()['laptop']['shares_with'], self.account('MMS')['laptop']['shares_with']), (['MMS'], ['AMH']))
        waiting, job = self.job(job_type='reverb-stock'), self.job(job_type='reverb-stock', stores=('MMS',))
        self.assertEqual(self.poll(mms, 'reverb', 'MMS', accounts='AMH,MMS')['job_id'], job['id'])   # never the job of AMH
        IngestToken.objects.filter(label='AMH listing laptop').update(last_used_at=timezone.now() - timedelta(minutes=30))
        row = self.account()['laptop']
        self.assertEqual((row['online'], row['busy_with'], row['job_label']), (True, 'MMS', ''))
        self.assertEqual(self.account('MMS')['laptop']['busy_with'], '')
        state = lambda: laptop_state(ll.tokens([self.user.id]), 'reverb', 'AMH')['state']
        self.assertEqual(state(), 'busy')
        mms.post(f'/api/v1/ingest/reverb/jobs/{job["id"]}/complete/', {'status': 'done'}, format='json')
        self.assertEqual((state(), self.account()['laptop']['busy_with']), ('free', ''))
        self.assertEqual(self.poll(amh, 'reverb', accounts='AMH,MMS')['job_id'], waiting['id'])
        new = self.new_laptop('MMS')                                        # MMS is moved to its own laptop
        self.assertEqual(self.account()['laptop']['shares_with'], [])
        self.assertEqual((self.poll_status(mms), self.poll_status(new)), (403, 200))
        IngestToken.objects.filter(label='AMH listing laptop').update(last_used_at=timezone.now() - timedelta(minutes=30))
        self.assertFalse(self.account()['laptop']['online'])

    def test_reverb_and_etsy_of_an_account_never_run_together(self):
        client = self.new_laptop()
        _, raw = make_token('worker-1', ['reverb', 'etsy'], None)
        self.job(job_type='reverb-stock', page=self.other_page)
        self.assertTrue(self.poll(self.laptop(raw), 'reverb', 'AMH')['job_id'])
        self.job()
        self.assertIsNone(self.poll(client, 'etsy')['job_id'])

    def test_a_lost_answer_gives_the_same_job_and_a_restart_ends_it(self):
        client = self.new_laptop()
        job = self.job()
        self.assertEqual(self.poll(client, 'etsy')['job_id'], job['id'])
        self.assertEqual(self.poll(client, 'etsy')['job_id'], job['id'])
        client.post(f'/api/v1/ingest/etsy/jobs/{job["id"]}/progress/', {'done': 1, 'total': 3}, format='json')
        self.assertIsNone(self.poll(client, 'etsy')['job_id'])
        row = self.row(job['id'])
        self.assertEqual(row['status'], 'failed')
        self.assertIn('restarted', row['note'])

    # --- live progress

    def test_live_progress_and_needs_you(self):
        client = self.new_laptop()
        job = self.job()
        self.poll(client, 'etsy')
        url = f'/api/v1/ingest/etsy/jobs/{job["id"]}/progress/'
        res = client.post(url, {'done': 2, 'total': 5, 'sku': 'A1', 'waiting': 'Etsy shows a sign-in page'}, format='json')
        self.assertEqual(res.json(), {'cancelled': False})
        live = self.row(job['id'])['live']
        self.assertEqual((live['done'], live['total'], live['sku'], live['waiting']), (2, 5, 'A1', 'Etsy shows a sign-in page'))
        self.assertEqual(self.account()['laptop']['live']['waiting'], 'Etsy shows a sign-in page')
        self.assertEqual(self.laptop('x' * 30).post(url, {}, format='json').status_code, 403)
        self.page.post(f'/api/v1/auto-bot/jobs/{job["id"]}/cancel/')
        self.assertEqual(client.post(url, {'done': 3}, format='json').json(), {'cancelled': True})
        self.assertIsNone(self.row(job['id'])['live'])

    # --- Etsy restricted the shop

    def finish(self, client, job, code):
        client.post('/api/v1/ingest/etsy/', {'job_id': job['id'], 'exit_code': code, 'note': 'stopped'}, format='multipart')
        client.post(f'/api/v1/ingest/etsy/jobs/{job["id"]}/complete/', {'status': 'failed'}, format='json')

    def test_etsy_restriction_holds_the_shop_until_continue(self):
        client = self.new_laptop()
        job = self.job()
        self.poll(client, 'etsy')
        self.finish(client, job, 4)
        waiting, reverb = self.job(page=self.mate_page), self.job(job_type='reverb-stock')
        self.assertIsNone(self.poll(client, 'etsy')['job_id'])
        self.assertTrue(self.row(job['id'])['held'])
        self.assertTrue(self.row(waiting['id'], self.mate_page)['held'])
        self.assertFalse(self.row(reverb['id'])['held'])
        self.assertEqual(self.poll(client, 'reverb')['job_id'], reverb['id'])    # the Reverb shop goes on
        client.post(f'/api/v1/ingest/reverb/jobs/{reverb["id"]}/complete/', {'status': 'done'}, format='json')
        self.assertEqual(self.page.delete(f'/api/v1/auto-bot/jobs/{job["id"]}/').status_code, 409)
        other = f'/api/v1/auto-bot/jobs/{waiting["id"]}/continue/'
        self.assertEqual(self.other_page.post(other).status_code, 404)
        self.assertEqual(self.mate_page.post(other).json(), {'continued': 1})
        self.assertFalse(self.row(job['id'])['held'])
        self.assertEqual(self.poll(client, 'etsy')['job_id'], waiting['id'])
        self.assertEqual(self.page.delete(f'/api/v1/auto-bot/jobs/{job["id"]}/').status_code, 204)

    def test_another_team_is_not_held_and_other_exit_codes_do_not_hold(self):
        client = self.new_laptop()
        job = self.job()
        self.poll(client, 'etsy')
        self.finish(client, job, 3)
        self.assertFalse(self.row(job['id'])['held'])
        again = self.job()
        self.assertEqual(self.poll(client, 'etsy')['job_id'], again['id'])
        self.finish(client, again, 4)
        others = self.job(page=self.other_page)
        _, raw = make_token('worker-1', ['reverb', 'etsy'], None)
        self.assertEqual(self.poll(self.laptop(raw), 'etsy', 'AMH')['job_id'], others['id'])

    # --- the bots' files

    def test_only_a_listing_laptop_gets_the_bots(self):
        client = self.new_laptop()
        _, raw = make_token('worker-1', ['reverb', 'etsy'], None)
        with mock.patch.object(bots, 'package', return_value=('1-2-3', b'zip')), \
                mock.patch.object(bots, 'latest', return_value=('1-2-3', {})):
            res = client.get('/api/v1/ingest/listing-bot/package/')
            self.assertEqual((res.content, res['X-Bot-Version']), (b'zip', '1-2-3'))
            self.assertEqual(client.get('/api/v1/ingest/listing-bot/package/version/').json(), {'version': '1-2-3'})
            self.assertEqual(self.laptop(raw).get('/api/v1/ingest/listing-bot/package/').status_code, 403)
        with mock.patch.object(bots, 'latest', side_effect=bots.PackageError('later')):
            self.assertEqual(client.get('/api/v1/ingest/listing-bot/package/version/').status_code, 503)


class ListingPackageTests(SimpleTestCase):
    FILES = {
        'runner': ['poller.py', 'setup/listing.ps1', 'ingest.env.example', 'tests/test_x.py'],
        'reverb': ['shared/reverb_edit.py', 'stores.json'],
        'etsy': ['etsy_edit.py', 'stores.json', 'config/stores.json', 'tests/test_traffic.py'],
    }

    def setUp(self):
        cache.clear()

    @staticmethod
    def zip_of(names):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z:
            for name in names:
                z.writestr(f'Repo-abc/{name}', name)
        return buf.getvalue()

    def github(self, files=None):
        files = files or self.FILES
        folder_of = {repo: folder for folder, repo in bots.REPOS.items()}
        return (mock.patch.object(bots.github, 'read_version', side_effect=lambda src: folder_of[src[0]][0] * 40),
                mock.patch.object(bots.github, 'read_zip', side_effect=lambda v, src: self.zip_of(files[folder_of[src[0]]])))

    def test_three_repos_in_one_zip_without_store_settings_and_tests(self):
        read_version, read_zip = self.github()
        with read_version as asked, read_zip:
            version, data = bots.package()
            bots.package()
        self.assertEqual(version, 'rrrrrrr-rrrrrrr-eeeeeee')
        self.assertEqual(asked.call_count, 3)    # once per repo, then kept for a minute
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            self.assertEqual(sorted(z.namelist()), ['etsy/etsy_edit.py', 'reverb/shared/reverb_edit.py', 'runner/poller.py',
                                                   'runner/setup/listing.ps1', 'version.txt'])
            self.assertEqual(z.read('version.txt').decode(), version)

    def test_github_down_keeps_the_last_good_copy(self):
        read_version, read_zip = self.github()
        with read_version, read_zip:
            good = bots.package()
        cache.delete(bots.VERSION_KEY)
        with mock.patch.object(bots.github, 'read_version', side_effect=OSError('down')):
            self.assertEqual(bots.package(), good)
        cache.clear()
        with mock.patch.object(bots.github, 'read_version', side_effect=OSError('down')), self.assertRaises(bots.PackageError):
            bots.package()

    def test_bots_without_the_setup_are_not_handed_out(self):
        read_version, read_zip = self.github({**self.FILES, 'runner': ['poller.py']})
        with read_version, read_zip, self.assertRaisesRegex(bots.PackageError, 'Push them first'):
            bots.package()

    def test_names(self):
        self.assertEqual(ll.store_label('etsy', 'AMH'), 'AMH-ETSY')
        self.assertEqual(ll.store_label('reverb', 'AMH'), 'AMH')
