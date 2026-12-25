"""A store's listings belong to the store: publish, delete, refresh, push and zero work whoever in the team added them."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from listings import listing_service
from listings.errors import MarketplaceError
from listings.models import InventorySyncStatus, ListingStatus, ListingUpload, StoreListing
from marketplace.models import Marketplace
from stores.models import Store
from sync.run_schedules import _managed_failed_count
from users.models import Membership, Organization, User
from users.permissions_defs import PERMISSION_KEYS

SERVICE = 'listings.listing_service.'
PUBLISHERS = {
    'reverb': SERVICE + '_publish_reverb', 'etsy': SERVICE + '_publish_etsy', 'lasoo': SERVICE + '_publish_lasoo',
    'mydeal': 'listings.mydeal.products.publish_listings', 'bunnings': 'listings.bunnings.products.publish_listings',
    'temu': 'listings.temu.products.publish_listings', 'shopify': 'listings.shopify.products.publish_listings',
}
PUSHERS = {
    'mydeal': 'listings.mydeal.products.push_inventory', 'bunnings': 'listings.bunnings.products.push_inventory',
    'temu': 'listings.temu.products.push_inventory', 'shopify': 'listings.shopify.products.push_inventory',
}
EVERYONE = ['BOSS', 'GONE', 'HELPER']


class TeamListingsTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.owner = User.objects.create_user(username='boss@t.test', email='boss@t.test', password='x', account_type='super_user')
        self.org = Organization.objects.create(name='Org', owner=self.owner)
        self.owner.organization = self.org
        self.owner.save()
        self.member = User.objects.create_user(username='m@t.test', email='m@t.test', password='x', account_type='user_account', organization=self.org)
        Membership.objects.create(user=self.member, organization=self.org, permissions={k: k == 'catalog' for k in PERMISSION_KEYS})

    def add_store(self, code='reverb', status=ListingStatus.READY, name='Main', **listing):
        """A store with one listing added by the owner, one by a member and one by an account that was removed."""
        marketplace, _ = Marketplace.objects.get_or_create(code=code, defaults={'name': code.title()})
        store = Store.objects.create(user=self.owner, name=name, marketplace=marketplace, region='AU', api_token='t', management_mode='full_store')
        for sku, user in (('BOSS', self.owner), ('HELPER', self.member), ('GONE', None)):
            StoreListing.objects.create(
                user=user, store=store, sku=sku, external_variant_key=sku, external_product_key=sku, status=status,
                environment='production', **{'inventory': 5, 'vendor_url': 'https://vendor.example/' + sku, **listing})
        return store

    def call(self, user, method, store, path, data=None):
        client = APIClient()
        client.force_authenticate(user)
        return getattr(client, method)(f'/api/v1/stores/{store.pk}/listings/{path}', data or {}, format='json' if method != 'get' else None)

    @staticmethod
    def skus(listings):
        return sorted(listing.sku for listing in listings)

    def test_everyone_publishes_all_listings_on_every_marketplace(self):
        for code, target in PUBLISHERS.items():
            store = self.add_store(code, name=code)
            for user in (self.owner, self.member):
                with self.subTest(marketplace=code, user=user.email), \
                        mock.patch(SERVICE + '_collect_publishable', side_effect=lambda store, rows: rows), \
                        mock.patch(target, return_value={'ok': True, 'published': 3}) as publisher:
                    listing_service.publish(user, store)
                    self.assertEqual(self.skus(publisher.call_args.args[2]), EVERYONE)

    def test_publish_button_sends_as_many_listings_as_it_shows(self):
        store = self.add_store()
        shown = self.call(self.owner, 'get', store, '?view=created&page=1').data['publishable_count']
        with mock.patch(SERVICE + '_collect_publishable', side_effect=lambda store, rows: rows), \
                mock.patch(PUBLISHERS['reverb'], return_value={'ok': True, 'published': 3}) as publisher:
            response = self.call(self.owner, 'post', store, 'publish/')
            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(len(publisher.call_args.args[2]), shown)
            helper = StoreListing.objects.get(store=store, sku='HELPER')
            self.call(self.owner, 'post', store, 'publish/', {'listing_ids': [str(helper.pk)]})
            self.assertEqual(self.skus(publisher.call_args.args[2]), ['HELPER'])

    def test_background_publish_queues_all_listings(self):
        store = self.add_store('bunnings')
        with mock.patch(SERVICE + '_collect_publishable', side_effect=lambda store, rows: rows), \
                mock.patch('listings.tasks.publish_store_listings.apply_async') as job:
            job.return_value.id = 'job-1'
            response = self.call(self.member, 'post', store, 'publish/')
        self.assertEqual(response.status_code, 202, response.data)
        self.assertEqual(set(job.call_args.kwargs['args'][2]), {str(pk) for pk in store.managed_listings.values_list('pk', flat=True)})

    def test_two_people_cannot_publish_the_same_store_at_once(self):
        store, other = self.add_store(), self.add_store(name='Other')
        seen = []

        def busy(user, current, listings):
            if current == store:
                with self.assertRaisesMessage(MarketplaceError, 'already running'):
                    listing_service.publish(self.member, store)
                seen.append(listing_service.publish(self.member, other)['ok'])
            return {'ok': True}

        with mock.patch(SERVICE + '_collect_publishable', side_effect=lambda store, rows: rows), \
                mock.patch(PUBLISHERS['reverb'], side_effect=busy):
            listing_service.publish(self.owner, store)
        self.assertEqual(seen, [True])
        # Free again after a publish that worked, and after one that failed.
        for error in (RuntimeError('down'), None):
            with mock.patch(SERVICE + '_publish', side_effect=error, return_value={'ok': True}):
                if error:
                    self.assertRaises(RuntimeError, listing_service.publish, self.owner, store)
                else:
                    self.assertTrue(listing_service.publish(self.member, store)['ok'])

    def test_delete_by_file_and_with_an_upload_stay_inside_the_store(self):
        store, other = self.add_store(), self.add_store(name='Other')
        result = listing_service.bulk_import(self.owner, store, 'd.csv', b'Action,SKU\nDelete System,HELPER\n', action='delete_system')
        self.assertEqual(result['imported'], 1, result)
        self.assertEqual(self.skus(store.managed_listings.all()), ['BOSS', 'GONE'])
        upload = ListingUpload.objects.create(user=self.member, store=store, filename='a.csv')
        with mock.patch(SERVICE + '_keys_from_upload_rows', return_value=['GONE']), \
                mock.patch(SERVICE + '_delete_listings_marketplace', return_value=1) as marketplace:
            listing_service.delete_upload(self.member, store, upload, delete_system=True)
        self.assertEqual(self.skus(marketplace.call_args.args[1]), ['GONE'])
        self.assertEqual(self.skus(store.managed_listings.all()), ['BOSS'])
        self.assertEqual(self.skus(other.managed_listings.all()), EVERYONE)

    def test_refresh_reset_and_the_schedule_cover_all_listings(self):
        store = self.add_store(status=ListingStatus.UPLOADED_PRODUCTION, inventory_sync_status=InventorySyncStatus.FAILED)
        self.assertEqual(_managed_failed_count(store), 3)
        self.assertEqual(listing_service.reset_inventory_status(self.owner, store)['updated'], 3)
        with mock.patch('listings.tasks.scrape_store_listings.apply_async') as job:
            job.return_value.id = 'job-1'
            self.assertEqual(listing_service.start_scrape_async(self.owner, store)['total'], 3)
        self.assertEqual(self.skus(listing_service._scrapeable_listings_qs(store, job.call_args.kwargs['args'][2])), EVERYONE)

    def test_stock_push_covers_all_listings(self):
        for code, target in PUSHERS.items():
            store = self.add_store(code, ListingStatus.UPLOADED_PRODUCTION, name=code)
            with self.subTest(marketplace=code), mock.patch(target, return_value={'ok': True, 'updated': 3}) as push:
                listing_service.push_inventory(self.owner, store)
                self.assertEqual(self.skus(push.call_args.args[0]), EVERYONE)
        store = self.add_store('lasoo', ListingStatus.UPLOADED_PRODUCTION, name='lasoo')
        with mock.patch(SERVICE + '_push_lasoo_inventory', return_value={'ok': True}) as push:
            listing_service.push_inventory(self.member, store)
            self.assertEqual(self.skus(push.call_args.args[2]), EVERYONE)
        for code in ('reverb', 'etsy'):
            store = self.add_store(code, ListingStatus.UPLOADED_PRODUCTION, name=code)
            with self.subTest(marketplace=code), mock.patch(SERVICE + 'get_adapter') as adapter:
                adapter.return_value.lookup_listing_by_sku.return_value = '123456789'
                result = listing_service.push_inventory(self.owner, store)
                self.assertEqual((result['pushed'], result['failed']), (3, 0), result)
                self.assertEqual(adapter.return_value.update_product.call_count, 3)

    def test_emergency_zero_covers_all_listings_of_this_store_only(self):
        store = self.add_store(status=ListingStatus.UPLOADED_PRODUCTION)
        other = self.add_store(status=ListingStatus.UPLOADED_PRODUCTION, name='Other')
        with mock.patch(SERVICE + 'push_inventory', return_value={'ok': True, 'pushed': 3}) as push:
            result = listing_service.critical_zero_inventory(self.owner, store)
        self.assertEqual(len(push.call_args.kwargs['listing_ids']), 3)
        self.assertTrue(result['ok'], result)
        self.assertEqual(set(store.managed_listings.values_list('inventory', flat=True)), {0})
        self.assertEqual(set(other.managed_listings.values_list('inventory', flat=True)), {5})
