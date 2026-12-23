"""An Etsy store can be added without API details when it is Inventory only."""
from unittest import mock

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from marketplace.models import Marketplace
from stores import fetch_laptops
from stores.models import Store
from vendor.models import Vendor

SCHEDULE = {'enabled': True, 'timezone': 'America/New_York', 'days': [0, 1, 2, 3, 4, 5, 6], 'times': ['03:00'],
            'interval': 'daily', 'hour': 3, 'minute': 0}
DETAILS = '{"api_key":"key:secret","access_token":"t"}'


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class EtsyWithoutApiTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='ea', email='ea@example.com', password='pass12345')
        self.etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.vendor = Vendor.objects.get_or_create(code='amazon', defaults={'name': 'Amazon US'})[0]
        self.client = APIClient()
        self.client.force_authenticate(self.user)
        check = mock.patch('store_adapters.etsy_adapter.EtsyAdapter.test_etsy_connection', return_value=(True, '', None))
        self.check = check.start()
        self.addCleanup(check.stop)

    def add(self, **over):
        return self.client.post('/api/v1/stores/', {
            'name': 'WMS-ETSY', 'management_mode': 'inventory_only', 'marketplace_id': str(self.etsy.id), 'region': 'USA',
            'api_token': '', 'auto_buy_vendor': 'amazon', 'sync_schedule': SCHEDULE,
            'vendor_price_settings': [{'vendor_id': str(self.vendor.id), 'range_margins': [
                {'from_value': 0, 'to_value': 999999999, 'margin_type': 'percentage', 'margin_percentage': 25}]}],
            'vendor_inventory_settings': [{'vendor_id': str(self.vendor.id), 'range_multipliers': [
                {'from_value': 0, 'to_value': 999999999, 'range_type': 'multiplier', 'multiplier': 1}]}],
            **over}, format='json')

    def test_added_and_ready_for_fetch(self):
        res = self.add()
        self.assertEqual(res.status_code, 201, res.data)
        store = Store.objects.get()
        self.assertEqual((store.api_token, store.connection_status, store.management_mode),
                         ('', 'pending', 'inventory_only'))  # pending: nothing is sent to Etsy, and it is no error
        self.assertTrue(store.is_auto_purchase)
        self.check.assert_not_called()
        self.assertEqual(fetch_laptops.status_for(store)['set_up'], False)
        fetch_laptops.create_token(self.user.id, 'WMS')
        self.assertEqual(fetch_laptops.status_for(store)['set_up'], True)

    def test_two_accounts_without_details_are_two_stores(self):
        self.assertEqual(self.add().status_code, 201)
        self.assertEqual(self.add(name='ZAK-ETSY').status_code, 201)
        self.assertEqual(Store.objects.count(), 2)

    def test_managed_store_still_needs_the_details(self):
        res = self.add(management_mode='full_store')
        self.assertEqual(res.status_code, 400)
        self.assertIn('api_token', res.data)

    def test_details_are_checked_when_given_also_later(self):
        self.assertEqual(self.add(api_token='{"api_key":"x"}').status_code, 400)
        self.assertEqual(self.add().status_code, 201)
        store = Store.objects.get()
        res = self.client.patch(f'/api/v1/stores/{store.id}/', {'name': 'WMS-ETSY'}, format='json')
        self.assertEqual(res.status_code, 200, res.data)
        test = self.client.post(f'/api/v1/stores/{store.id}/test-connection/')
        self.assertIn('no Etsy API details', test.data['message'])
        store.refresh_from_db()
        self.assertEqual(store.connection_status, 'pending')
        self.assertEqual(self.client.patch(f'/api/v1/stores/{store.id}/', {'api_token': DETAILS}, format='json').status_code, 200)
        store.refresh_from_db()
        self.assertEqual(store.connection_status, 'connected')

    def test_other_marketplaces_still_need_a_key(self):
        reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        res = self.add(marketplace_id=str(reverb.id))
        self.assertEqual((res.status_code, list(res.data)), (400, ['api_token']))
