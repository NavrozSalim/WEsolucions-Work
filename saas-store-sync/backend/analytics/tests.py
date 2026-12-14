"""Dashboard counts must match the Catalog store list."""
from __future__ import annotations

from decimal import Decimal

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import ProductMapping
from listings.models import StoreListing
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from vendor.models import Vendor

User = get_user_model()


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class DashboardCountTests(TestCase):
    def setUp(self):
        cache.clear()
        self.mp, _ = Marketplace.objects.get_or_create(code='mydeal', defaults={'name': 'MyDeal'})
        self.vendor = Vendor.objects.get(code='amazonau')
        self.user = User.objects.create_user(username='dash_u', email='dash_u@example.com', password='pass12345')
        self.client = APIClient()
        self.client.force_authenticate(self.user)

    def _store(self, name, mode):
        return Store.objects.create(
            user=self.user, name=name, region='AU', api_token='tok',
            marketplace=self.mp, management_mode=mode,
        )

    def _mapping(self, store, sku, active=True):
        product = Product.objects.create(owner=self.user, vendor=self.vendor, vendor_sku=sku)
        return ProductMapping.objects.create(
            store=store, product=product, marketplace_child_sku=sku,
            store_price=Decimal('10.00'), store_stock=1, is_active=active,
        )

    def _rows(self):
        res = self.client.get('/api/v1/analytics/dashboard/')
        self.assertEqual(res.status_code, 200, res.content)
        return res.data, {r['store_name']: r for r in res.data['store_breakdown']}

    def test_inactive_mappings_are_not_counted(self):
        store = self._store('Inv Store', 'inventory_only')
        self._mapping(store, 'A1')
        self._mapping(store, 'A2')
        self._mapping(store, 'A3', active=False)
        data, rows = self._rows()
        self.assertEqual(rows['Inv Store']['product_count'], 2)
        self.assertEqual(data['total_products'], 2)

    def test_full_store_counts_its_managed_listings(self):
        store = self._store('Managed Store', 'full_store')
        for i in range(3):
            StoreListing.objects.create(
                store=store, external_product_key=f'P{i}', external_variant_key=f'V{i}', sku=f'S{i}',
            )
        data, rows = self._rows()
        self.assertEqual(rows['Managed Store']['product_count'], 3)
        self.assertEqual(data['total_products'], 3)
