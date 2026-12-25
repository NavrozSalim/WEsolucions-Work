"""A server with a wrong ENCRYPTION_KEY must not wipe the store keys the other servers can still read."""
import copy
import pickle

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, override_settings

from marketplace.models import Marketplace
from stores.models import Store

RIGHT, WRONG = Fernet.generate_key().decode(), Fernet.generate_key().decode()
KEYS = {'api_token': 'reverb-token', 'shopify_client_secret': 'shop-secret', 'mydeal_production_seller_token': 'seller'}


@override_settings(DEBUG=False, ENCRYPTION_KEY=RIGHT)
class UnreadableKeysTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(username='k', email='k@example.com', password='pw')
        marketplace, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.store = Store.objects.create(user=user, name='S', region='USA', marketplace=marketplace, **KEYS)

    def stored(self):
        with connection.cursor() as cursor:
            cursor.execute(f"SELECT {', '.join(KEYS)} FROM {Store._meta.db_table}")
            return cursor.fetchone()

    def test_saving_with_a_wrong_key_keeps_the_stored_keys(self):
        before = self.stored()
        with override_settings(ENCRYPTION_KEY=WRONG), self.assertLogs('core.fields', 'WARNING'):
            store = Store.objects.get()
            self.assertFalse(any(getattr(store, name) for name in KEYS))  # still reads as "no key", nothing crashes
            store.name = 'Renamed'
            store.save()
            copy.deepcopy(store).save()
            pickle.loads(pickle.dumps(store)).save()
            Store.objects.bulk_update([store], list(KEYS))
            store.full_clean(exclude=['api_token'])
            store.save()
        self.assertEqual(self.stored(), before)
        store = Store.objects.get()
        self.assertEqual(store.name, 'Renamed')
        self.assertEqual({name: getattr(store, name) for name in KEYS}, KEYS)

    def test_a_key_can_still_be_replaced_or_removed_on_purpose(self):
        with override_settings(ENCRYPTION_KEY=WRONG), self.assertLogs('core.fields', 'WARNING'):
            store = Store.objects.get()
            store.api_token, store.shopify_client_secret = 'new-token', ''
            store.save()
            self.assertEqual(Store.objects.get().api_token, 'new-token')
        self.assertEqual(self.stored()[1], '')

    def test_empty_keys_stay_empty(self):
        self.assertIsNone(Store.objects.get().temu_app_key)
