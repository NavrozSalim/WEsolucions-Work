"""Store Name in a listing file finds the team's stores, and never guesses between two teammates' stores."""
import shutil
import tempfile
from unittest import mock

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from listings.listing_service import run_queued_bulk_import
from listings.models import StoreListing
from listings.template_routing import resolve_row_store
from marketplace.models import Marketplace
from stores.models import Store
from users.models import Membership, Organization, User
from users.permissions_defs import PERMISSION_KEYS

MEDIA = tempfile.mkdtemp()


@override_settings(MEDIA_ROOT=MEDIA)
class TeamStoreNameTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.lasoo, _ = Marketplace.objects.get_or_create(code='lasoo', defaults={'name': 'Lasoo'})
        self.reverb, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.owner = User.objects.create_user(username='boss@t.test', email='boss@t.test', password='x', account_type='super_user')
        self.org = Organization.objects.create(name='Org', owner=self.owner)
        self.owner.organization = self.org
        self.owner.save()
        self.member, self.second = self.add_member('m1'), self.add_member('m2')
        self.rival = User.objects.create_user(username='rival@t.test', email='rival@t.test', password='x')
        self.page = self.add_store(self.owner, 'Main')

    def add_member(self, name):
        user = User.objects.create_user(username=f'{name}@t.test', email=f'{name}@t.test', password='x', account_type='user_account', organization=self.org)
        Membership.objects.create(user=user, organization=self.org, permissions={k: k == 'catalog' for k in PERMISSION_KEYS})
        return user

    def add_store(self, user, name, marketplace=None, **extra):
        return Store.objects.create(
            user=user, name=name, marketplace=marketplace or self.lasoo, region='AU', api_token='',
            management_mode='full_store', lasoo_environment='staging', lasoo_staging_auth_key='k', **extra)

    def find(self, user, name, marketplace='', page=None):
        store, errors = resolve_row_store(user, page or self.page, {'store_name': name, 'marketplace_name': marketplace})
        return errors[0] if errors else store

    def test_member_file_lands_on_the_store_the_owner_owns(self):
        other = self.add_store(self.owner, 'Second')
        content = (
            'Action,SKU,Title,Description,Brand,Image URLs,Inventory,Original Price,Sale Price,Store Name\n'
            'Create,T-1,Tee,Desc,Brand,https://img.example.com/a.jpg,1,10,9,Main\n'
            'Create,T-2,Tee,Desc,Brand,https://img.example.com/a.jpg,1,10,9,second\n'
        ).encode()
        client = APIClient()
        client.force_authenticate(self.member)
        with mock.patch('listings.tasks.ingest_listing_bulk_upload.delay') as job:
            response = client.post(f'/api/v1/stores/{self.page.pk}/listings/bulk-upload/',
                                   {'file': SimpleUploadedFile('a.csv', content), 'action': 'create'}, format='multipart')
        self.assertEqual(response.status_code, 202, response.data)
        run_queued_bulk_import(*job.call_args.args)
        self.assertEqual({(row.sku, row.store_id) for row in StoreListing.objects.all()}, {('T-1', self.page.pk), ('T-2', other.pk)})

    def test_owner_reaches_a_members_store_and_the_marketplace_still_narrows(self):
        theirs = self.add_store(self.member, 'Helper')
        self.assertEqual(self.find(self.owner, 'Helper'), theirs)
        self.assertEqual(self.find(self.owner, 'Helper', 'Lasoo'), theirs)
        self.assertIn('No store named "Helper" and marketplace "Reverb"', self.find(self.owner, 'Helper', 'Reverb'))

    def test_other_teams_and_removed_stores_are_not_found(self):
        self.add_store(self.rival, 'Foreign')
        self.add_store(self.owner, 'Old', orphaned_at=timezone.now())
        for user in (self.owner, self.member):
            for name in ('Foreign', 'Old'):
                self.assertIn(f'No store named "{name}"', self.find(user, name))

    def test_same_name_uses_the_open_stores_account_then_the_own_store(self):
        mine = self.add_store(self.member, 'Main')
        self.assertEqual(self.find(self.member, 'Main'), self.page)
        self.assertEqual(self.find(self.member, 'Main', page=mine), mine)
        own = self.add_store(self.member, 'Twin')
        self.add_store(self.second, 'Twin')
        self.assertEqual(self.find(self.member, 'Twin'), own)

    def test_two_teammates_with_the_same_store_name_is_an_error_not_a_guess(self):
        self.add_store(self.member, 'Twin')
        self.add_store(self.second, 'Twin')
        for marketplace in ('', 'Lasoo'):
            self.assertIn('More than one person in your team', self.find(self.owner, 'Twin', marketplace))
        self.add_store(self.second, 'Pair', self.reverb)
        lasoo = self.add_store(self.member, 'Pair')
        self.assertIn('Set Marketplace Name', self.find(self.owner, 'Pair'))
        self.assertEqual(self.find(self.owner, 'Pair', 'Lasoo'), lasoo)
