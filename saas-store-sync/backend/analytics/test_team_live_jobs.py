"""The Dashboard's running jobs cover the whole team's stores, and nobody else's."""
from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from catalog.models import HebScrapeJob, StoreCatalogCeleryScrapeState
from marketplace.models import Marketplace
from stores.models import Store
from sync.push_listings_lock import try_acquire_push_listings_lock
from users.models import Membership, Organization, User
from users.permissions_defs import PERMISSION_KEYS


class TeamLiveJobsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.reverb, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.owner, self.org, self.store = self.team('boss')
        self.rival, _, self.rival_store = self.team('rival')
        self.member = User.objects.create_user(username='m@t.test', email='m@t.test', password='x', account_type='user_account', organization=self.org)
        Membership.objects.create(user=self.member, organization=self.org, permissions={k: k == 'dashboard' for k in PERMISSION_KEYS})

    def tearDown(self):
        cache.clear()

    def team(self, name):
        owner = User.objects.create_user(username=f'{name}@t.test', email=f'{name}@t.test', password='x', account_type='super_user')
        org = Organization.objects.create(name=name, owner=owner)
        owner.organization = org
        owner.save()
        return owner, org, Store.objects.create(user=owner, name=name, marketplace=self.reverb, region='USA', api_token='t')

    def jobs(self, user):
        client = APIClient()
        client.force_authenticate(user)
        response = client.get('/api/v1/analytics/live-jobs/')
        self.assertEqual(response.status_code, 200, response.data)
        return sorted((job['kind'], job['store_name']) for job in response.data['jobs'])

    def test_team_sees_the_same_jobs_and_other_teams_see_none_of_them(self):
        StoreCatalogCeleryScrapeState.objects.create(store=self.store)
        HebScrapeJob.objects.create(store=self.store, requested_by=self.owner, vendor_code='heb')
        HebScrapeJob.objects.create(requested_by=self.owner, vendor_code='costco')
        self.assertTrue(try_acquire_push_listings_lock(str(self.store.pk), 'task-1'))
        expected = [('celery_scrape', 'boss'), ('desktop_scrape', 'All stores'), ('desktop_scrape', 'boss'), ('push', 'boss')]
        self.assertEqual(self.jobs(self.owner), expected)
        self.assertEqual(self.jobs(self.member), expected)
        self.assertEqual(self.jobs(self.rival), [])

    def test_owner_sees_a_job_a_member_started(self):
        HebScrapeJob.objects.create(store=self.store, requested_by=self.member, vendor_code='heb')
        self.assertEqual(self.jobs(self.owner), [('desktop_scrape', 'boss')])
