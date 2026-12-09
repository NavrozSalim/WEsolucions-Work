import io
import tempfile
from unittest.mock import patch

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from openpyxl import Workbook
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from catalog.models import ProductMapping
from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderTracking, OrderVendorPO
from listings.serializers import MarketplaceOrderSerializer
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store, StoreVendorInventorySettings
from users.models import Organization, User, VendorInventoryUpload
from vendor.models import Vendor


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class VendorPortalTests(TestCase):
    def setUp(self):
        cache.clear()
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.owner = User.objects.create_user(username='owner', email='owner@example.com', password='password', account_type='super_user', email_verified=True)
        self.org = Organization.objects.create(owner=self.owner, name='Org', seat_limit=1)
        self.owner.organization = self.org
        self.owner.save()
        self.other_owner = User.objects.create_user(username='other', email='other@example.com', password='password', account_type='super_user')
        self.other_org = Organization.objects.create(owner=self.other_owner, name='Other')
        self.other_owner.organization = self.other_org
        self.other_owner.save()
        self.v8 = Vendor.objects.get(code='v8')
        self.wall = Vendor.objects.get(code='wallkoala')
        self.vendor_user = self.make_vendor(self.org, self.v8, 'v8-login')
        self.vendor_client = self.client_for(self.vendor_user)
        self.owner_client = self.client_for(self.owner)
        marketplace, _ = Marketplace.objects.get_or_create(code='lasoo', defaults={'name': 'Lasoo'})
        self.stores = [Store.objects.create(user=self.owner, name=f'Store {i}', marketplace=marketplace, api_token='', region='AU') for i in range(2)]
        self.other_store = Store.objects.create(user=self.other_owner, name='Other', marketplace=marketplace, api_token='', region='AU')

    def make_vendor(self, org, vendor, login_id):
        return User.objects.create_user(username=login_id, email=login_id + '@vendor.invalid', password='password', account_type='vendor', organization=org, vendor=vendor, login_id=login_id)

    def client_for(self, user):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {RefreshToken.for_user(user).access_token}')
        return client

    def upload(self, content=b'SKU,Inventory,AU Price,NZ Price\nA1,7,10,999\n', name='stock.csv', client=None):
        return (client or self.vendor_client).post('/api/v1/vendor-portal/inventory/', {'file': SimpleUploadedFile(name, content)}, format='multipart')

    def map_product(self, vendor, sku, store=None):
        store = store or self.stores[0]
        product = Product.objects.create(owner=store.user, vendor=vendor, vendor_sku=sku)
        return ProductMapping.objects.create(store=store, product=product, marketplace_child_sku=sku)

    def order(self, lines=None, store=None, key='order'):
        return MarketplaceOrder.objects.create(
            store=store or self.stores[0], external_order_key=key, total_amount_cents=12345,
            customer_info_json={'name': 'Customer', 'profit': 999},
            raw_response_json={'orderDate': '2026-12-01T10:00:00Z', 'secret': 'marketplace', 'total': 999},
            line_items_json=lines or [{'sku': 'V8-SKU', 'title': 'V8 item', 'quantity': 2, 'priceCents': 999, '_raw': {'profit': 99}}],
        )

    def test_team_file_registry_and_seat_exemption(self):
        team = self.owner_client.get('/api/v1/auth/team/').data
        self.assertEqual({v['id'] for v in team['file_vendors']}, {str(v.pk) for v in Vendor.objects.filter(code__in=['v8', 'wallkoala', 'noraau'])})
        self.assertEqual(team['organization']['occupied_seats'], 1)
        result = self.owner_client.post('/api/v1/auth/team/', {'account_type': 'vendor', 'login_id': 'Wall.Login', 'password': 'password', 'vendor': str(self.wall.pk)})
        self.assertEqual(result.status_code, 201, result.data)
        self.assertEqual(result.data['login_id'], 'wall.login')
        email_login = self.owner_client.post('/api/v1/auth/team/', {
            'account_type': 'vendor', 'login_id': 'Nora@Gmail.com', 'password': 'password', 'vendor': str(Vendor.objects.get(code='noraau').pk),
        })
        self.assertEqual(email_login.status_code, 201, email_login.data)
        self.assertEqual(email_login.data['login_id'], 'nora@gmail.com')
        self.assertEqual(self.org.occupied_seats(), 1)

    def test_duplicate_vendor_and_login_and_non_file_vendor_rejected(self):
        payload = {'account_type': 'vendor', 'login_id': 'new-login', 'password': 'password', 'vendor': str(self.v8.pk)}
        self.assertEqual(self.owner_client.post('/api/v1/auth/team/', payload).status_code, 400)
        payload.update(vendor=str(self.wall.pk), login_id='V8-LOGIN')
        self.assertEqual(self.owner_client.post('/api/v1/auth/team/', payload).status_code, 400)
        web = Vendor.objects.create(code='web-only', name='Web only')
        payload.update(vendor=str(web.pk), login_id='web-login')
        self.assertEqual(self.owner_client.post('/api/v1/auth/team/', payload).status_code, 400)
        other = self.client_for(self.other_owner).post('/api/v1/auth/team/', {**payload, 'vendor': str(self.v8.pk)})
        self.assertEqual(other.status_code, 201)

    def test_login_type_gate_and_no_permission_escalation(self):
        client = APIClient()
        response = client.post('/api/v1/auth/login/', {'account_type': 'vendor', 'login_id': 'V8-LOGIN', 'password': 'password'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.data['user']['permissions']['orders'])
        self.assertTrue(response.data['user']['permissions']['vendor_orders'])
        for mode in ['user_account', 'super_user', '']:
            self.assertEqual(client.post('/api/v1/auth/login/', {'account_type': mode, 'email': self.vendor_user.email, 'password': 'password'}).status_code, 401)

    def test_all_non_portal_server_routes_are_closed(self):
        for route in ['stores/', 'analytics/dashboard/', 'vendors/', 'auth/team/', 'auth/platform/stats/', f'stores/{self.stores[0].pk}/orders/', f'stores/{self.stores[0].pk}/tickets/']:
            response = self.vendor_client.get('/api/v1/' + route)
            self.assertEqual(response.status_code, 403, route)
        for action in ['process', 'purchase-check', 'recheck-order-id']:
            response = self.vendor_client.post(f'/api/v1/stores/{self.stores[0].pk}/orders/{self.order(key=action).pk}/{action}/', {'force': True})
            self.assertEqual(response.status_code, 403)
        self.assertEqual(self.vendor_client.get('/api/v1/auth/profile/').status_code, 200)
        self.assertEqual(self.vendor_client.post('/api/v1/vendor-portal/orders/').status_code, 403)
        self.assertEqual(self.owner_client.get('/api/v1/vendor-portal/orders/').status_code, 403)

    def test_reset_disable_remove_and_immutable_vendor(self):
        url = f'/api/v1/auth/team/{self.vendor_user.pk}/'
        self.assertEqual(self.owner_client.patch(url, {'vendor': str(self.wall.pk)}).status_code, 400)
        self.assertEqual(self.owner_client.patch(url, {'permissions': {'team': True}}, format='json').status_code, 400)
        self.assertEqual(self.owner_client.patch(url, {'password': 'new-password'}).status_code, 200)
        self.vendor_user.refresh_from_db()
        self.assertTrue(self.vendor_user.check_password('new-password'))
        self.assertEqual(self.owner_client.patch(url, {'is_active': False}, format='json').status_code, 200)
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').status_code, 401)
        self.assertEqual(self.owner_client.delete(url).status_code, 204)

    def test_upload_writes_every_org_store_preserves_bytes_and_export(self):
        response = self.upload()
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data['row_count'], 1)
        self.assertEqual(response.data['store_count'], 2)
        settings = StoreVendorInventorySettings.objects.filter(vendor=self.v8)
        self.assertEqual(set(settings.values_list('store_id', flat=True)), {s.pk for s in self.stores})
        row = VendorInventoryUpload.objects.get()
        for inv in settings:
            self.assertEqual(bytes(inv.inventory_file_bytes), bytes(row.original_file))
        export = self.vendor_client.get(f'/api/v1/vendor-portal/inventory/{row.pk}/export/')
        self.assertEqual(export.content, bytes(row.original_file))
        self.assertIn('stock.csv', export['Content-Disposition'])

    def test_rejected_file_logged_exportable_and_previous_inventory_unchanged(self):
        self.upload()
        before = bytes(StoreVendorInventorySettings.objects.first().inventory_file_bytes)
        response = self.upload(b'SKU,Qty,AU Price\nA1,9,50\n', 'bad.csv')
        self.assertEqual(response.status_code, 400)
        failed = VendorInventoryUpload.objects.get(status='failed')
        self.assertIn('Column B', failed.error)
        self.assertEqual(bytes(StoreVendorInventorySettings.objects.first().inventory_file_bytes), before)
        self.assertEqual(self.vendor_client.get(f'/api/v1/vendor-portal/inventory/{failed.pk}/export/').content, bytes(failed.original_file))
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/inventory/').data['count'], 2)

    def test_failed_store_write_rolls_back_all_stores(self):
        from stores.inventory_file import save_inventory_file
        self.upload()
        before = bytes(StoreVendorInventorySettings.objects.first().inventory_file_bytes)
        calls = []
        def fail_second(*args):
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError('Test storage failure')
            return save_inventory_file(*args)
        with self.assertLogs('users.vendor_views', level='ERROR'), patch('stores.inventory_file.save_inventory_file', side_effect=fail_second):
            response = self.upload(b'SKU,Inventory,AU Price\nA1,88,90\n')
        self.assertEqual(response.status_code, 500)
        self.assertEqual(VendorInventoryUpload.objects.get(status='failed').store_count, 0)
        for inv in StoreVendorInventorySettings.objects.all():
            self.assertEqual(bytes(inv.inventory_file_bytes), before)

    def test_logs_and_exports_are_isolated_by_org_and_vendor(self):
        self.upload()
        row = VendorInventoryUpload.objects.get()
        for user in [self.make_vendor(self.other_org, self.v8, 'other-v8'), self.make_vendor(self.org, self.wall, 'wall')]:
            client = self.client_for(user)
            self.assertEqual(client.get('/api/v1/vendor-portal/inventory/').data['count'], 0)
            self.assertEqual(client.get(f'/api/v1/vendor-portal/inventory/{row.pk}/export/').status_code, 404)

    def test_nora_and_wallkoala_use_existing_parsers(self):
        from stores.wallkoala import load_store_wallkoala_feed
        from stores.nora import load_store_nora_stock_map
        wall_user = self.make_vendor(self.org, self.wall, 'wall')
        response = self.upload(b'Vendor ID,Vendor Price,Vendor Inventory,Vendor Shipping Price\nW1,20,5,99\n', client=self.client_for(wall_user))
        self.assertEqual(response.status_code, 201, response.data)
        feed = load_store_wallkoala_feed(self.stores[0])
        self.assertEqual(next(iter(feed.values()))['price'], 20)
        nora = Vendor.objects.get(code='noraau')
        nora_user = self.make_vendor(self.org, nora, 'nora')
        wb = Workbook(); wb.active.title = 'Export inventory'
        wb.active.append(['BarCode'] + [''] * 9 + ['Available inventory'])
        wb.active.append(['NORA-1'] + [''] * 9 + [12])
        out = io.BytesIO(); wb.save(out)
        response = self.upload(out.getvalue(), 'nora.xlsx', self.client_for(nora_user))
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(load_store_nora_stock_map(self.stores[0])['NORA-1'], 12)

    def test_mixed_order_scoped_allowlist_and_permanent_po(self):
        self.map_product(self.v8, 'V8-SKU')
        self.map_product(self.wall, 'WALL-SKU')
        order = self.order(lines=[{'sku': 'V8-SKU', 'title': 'Allowed item', 'quantity': 2, 'price': 999, '_raw': {'secret': 99}}, {'sku': 'WALL-SKU', 'title': 'Other vendor item', 'quantity': 1, 'total': 555}])
        self.assertEqual(order.vendor_pos.count(), 2)
        self.map_product(self.v8, 'V8-SKU', self.other_store)
        self.order(store=self.other_store, key='foreign')
        OrderPurchaseCheck.objects.create(order=order, store=order.store, purchase_status='purchased', vendor_order_number='WALL-PRIVATE', lines_json=[{'vendor_code': self.wall.code}])
        OrderTracking.objects.create(order=order, vendor_order_number='WALL-PRIVATE', tracking_number='OTHER-TRACKING')
        response = self.vendor_client.get('/api/v1/vendor-portal/orders/')
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data['count'], 1)
        row = response.data['results'][0]
        self.assertEqual(set(row), {'id', 'vendor_po', 'ordered_at', 'customer', 'items', 'store', 'status', 'shipping_status', 'tracking', 'vendor_order_number'})
        self.assertEqual(len(row['items']), 1)
        self.assertEqual(set(row['items'][0]), {'sku', 'title', 'quantity', 'vendor_id'})
        self.assertEqual(row['items'][0]['sku'], 'V8-SKU')
        self.assertNotIn('profit', row['customer'])
        self.assertIn('shippingAddress', row['customer'])
        self.assertEqual(row['vendor_order_number'], '')
        self.assertEqual(row['tracking'], [])
        self.assertEqual(row['ordered_at'], '2026-12-01T10:00:00Z')
        number = row['vendor_po']
        self.assertEqual(number, 'V8-10001')
        self.assertEqual(OrderVendorPO.objects.get(order=order, vendor=self.wall).number, 'WLK-10001')
        order.status = 'paid'; order.save()
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').data['results'][0]['vendor_po'], number)
        owner_data = MarketplaceOrderSerializer(order).data
        self.assertIn(number, [po['number'] for po in owner_data['vendor_pos']])
        self.vendor_user.delete()
        self.assertTrue(OrderVendorPO.objects.filter(number=number).exists())

    def test_single_vendor_purchase_number_and_tracking_visible(self):
        self.map_product(self.v8, 'V8-SKU')
        order = self.order()
        OrderPurchaseCheck.objects.create(order=order, store=order.store, purchase_status='purchased', vendor_order_number='V8-123', lines_json=[{'vendor_code': 'v8'}])
        OrderTracking.objects.create(order=order, vendor_order_number='V8-123', tracking_number='TRACK-123', carrier='Post')
        row = self.vendor_client.get('/api/v1/vendor-portal/orders/').data['results'][0]
        self.assertEqual(row['vendor_order_number'], 'V8-123')
        self.assertEqual(row['tracking'], [{'number': 'TRACK-123', 'carrier': 'Post'}])

    def test_late_catalog_mapping_creates_po_and_unmatched_order_hidden(self):
        order = self.order()
        self.assertEqual(order.vendor_pos.count(), 0)
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').data['count'], 0)
        self.map_product(self.v8, 'V8-SKU')
        self.assertEqual(order.vendor_pos.count(), 1)
        response = self.vendor_client.get('/api/v1/vendor-portal/orders/')
        self.assertEqual(response.data['count'], 1)
        self.assertEqual(order.vendor_pos.count(), 1)

    def test_organization_deletion_removes_vendor_logins(self):
        pk = self.vendor_user.pk
        self.org.delete()
        self.assertFalse(User.objects.filter(pk=pk).exists())

    def test_new_registry_entry_appears_in_team(self):
        from scrapers.file_registry import FILE_VENDORS, FileVendor
        future = Vendor.objects.create(code='future-file', name='Future file vendor')
        entry = FileVendor('future', 'Future file vendor', lambda code: code == 'future-file', lambda data, name: {}, ('.csv',))
        with patch('scrapers.file_registry.FILE_VENDORS', (*FILE_VENDORS, entry)):
            team = self.owner_client.get('/api/v1/auth/team/').data
            self.assertIn(str(future.pk), [v['id'] for v in team['file_vendors']])
            response = self.owner_client.post('/api/v1/auth/team/', {'account_type': 'vendor', 'login_id': 'future', 'password': 'password', 'vendor': str(future.pk)})
            self.assertEqual(response.status_code, 201)

    def test_managed_listing_without_catalog_gets_a_vendor_po(self):
        from listings.models import StoreListing
        order = self.order(lines=[{'sku': 'LISTING-SKU', 'title': 'Managed item', 'quantity': 3}], key='listing-only')
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').data['count'], 0)
        StoreListing.objects.create(
            user=self.owner, store=self.stores[0], external_product_key='P1', external_variant_key='LISTING-SKU',
            sku='LISTING-SKU', vendor_id='C002-box', source_vendor_code='v8', title='Managed item',
        )
        row = self.vendor_client.get('/api/v1/vendor-portal/orders/').data['results'][0]
        self.assertEqual(row['vendor_po'], 'V8-10001')
        self.assertEqual(row['items'][0]['vendor_id'], 'C002-box')
        self.assertEqual(row['items'][0]['quantity'], 3)

    def test_vendor_po_prefixes(self):
        from listings.vendor_orders import po_prefix
        self.assertEqual(po_prefix(self.v8), 'V8')
        self.assertEqual(po_prefix(self.wall), 'WLK')
        self.assertEqual(po_prefix(Vendor.objects.get(code='noraau')), 'NO')

    def test_vendor_po_numbers_increase_for_the_same_vendor(self):
        self.map_product(self.v8, 'V8-SKU')
        self.order(key='one')
        self.order(key='two')
        numbers = list(OrderVendorPO.objects.filter(vendor=self.v8).order_by('number').values_list('number', flat=True))
        self.assertEqual(numbers, ['V8-10001', 'V8-10002'])

    def test_vendor_can_filter_orders(self):
        mapped = self.map_product(self.v8, 'V8-SKU')
        ProductMapping.objects.create(store=self.stores[1], product=mapped.product, marketplace_child_sku='V8-SKU')
        amanda = self.order(key='amanda')
        amanda.status = 'paid'
        amanda.customer_info_json = {'name': 'Amanda Bryant', 'email': 'amanda@example.com'}
        amanda.save()
        julie = self.order(key='julie', store=self.stores[1])
        julie.status = 'shipping_submitted'
        julie.shipping_status = 'submitted'
        julie.customer_info_json = {'name': 'Julie Campbell'}
        julie.save()
        OrderVendorPO.objects.filter(order=amanda, vendor=self.v8).update(tracking_number='TRACK-1', vendor_reference='PO-9')

        def listed(**params):
            response = self.vendor_client.get('/api/v1/vendor-portal/orders/', params)
            self.assertEqual(response.status_code, 200, response.data)
            return response.data

        self.assertEqual(listed(q='Amanda')['count'], 1)
        self.assertEqual(listed(q='WLK')['count'], 0)
        self.assertEqual(listed(status='paid')['count'], 1)
        self.assertEqual(listed(shipping='submitted')['count'], 1)
        self.assertEqual(listed(store=str(self.stores[1].pk))['count'], 1)
        self.assertEqual(listed(fulfilment='has_tracking')['count'], 1)
        self.assertEqual(listed(fulfilment='needs_ids')['count'], 1)
        self.assertIn('Paid', [row['label'] for row in listed()['filter_choices']['statuses']])
        self.assertEqual(len(listed()['filter_choices']['stores']), 2)

    def test_vendor_can_save_order_and_tracking_ids(self):
        self.map_product(self.v8, 'V8-SKU')
        order = self.order()
        order.customer_info_json = {
            'name': 'Timothy Godwin', 'email': 'tim@example.com', 'phone': '0400000000', 'profit': 50,
        }
        order.save(update_fields=['customer_info_json'])
        saved = self.vendor_client.patch(f'/api/v1/vendor-portal/orders/{order.pk}/', {
            'vendor_order_number': 'NORA-PO-9', 'tracking_number': 'TRACK-9', 'carrier': 'AusPost',
        }, format='json')
        self.assertEqual(saved.status_code, 200, saved.data)
        self.assertEqual(saved.data['vendor_order_number'], 'NORA-PO-9')
        self.assertEqual(saved.data['tracking'], [{'number': 'TRACK-9', 'carrier': 'AusPost'}])
        self.assertEqual(saved.data['customer']['email'], 'tim@example.com')
        self.assertNotIn('profit', saved.data['customer'])
        # No Auto Purchasing check is invented; the owner sees the IDs on the Vendor PO instead.
        self.assertFalse(OrderPurchaseCheck.objects.filter(order=order).exists())
        po = MarketplaceOrderSerializer(order).data['vendor_pos'][0]
        self.assertEqual((po['vendor_reference'], po['tracking_number'], po['carrier']), ('NORA-PO-9', 'TRACK-9', 'AusPost'))
        # An existing check gets the number.
        check = OrderPurchaseCheck.objects.create(order=order, store=order.store, status='buyable')
        self.vendor_client.patch(f'/api/v1/vendor-portal/orders/{order.pk}/', {'vendor_order_number': 'NORA-PO-10'}, format='json')
        check.refresh_from_db()
        self.assertEqual((check.vendor_order_number, check.status), ('NORA-PO-10', 'buyable'))
        self.assertEqual(self.client_for(self.make_vendor(self.org, self.wall, 'wall-ids')).patch(
            f'/api/v1/vendor-portal/orders/{order.pk}/', {'vendor_order_number': 'NO'}, format='json',
        ).status_code, 404)

    def test_unmapped_lines_do_not_disclose_shared_tracking(self):
        from listings.models import OrderShipment
        self.map_product(self.v8, 'V8-SKU')
        order = self.order(lines=[{'sku': 'V8-SKU', 'title': 'V8', 'quantity': 1}, {'sku': 'UNKNOWN', 'title': 'Unknown vendor', 'quantity': 1}])
        OrderShipment.objects.create(order=order, tracking_number='SHARED-TRACKING')
        OrderPurchaseCheck.objects.create(order=order, store=order.store, purchase_status='purchased', vendor_order_number='UNKNOWN-ORDER')
        row = self.vendor_client.get('/api/v1/vendor-portal/orders/').data['results'][0]
        self.assertEqual(row['tracking'], [])
        self.assertEqual(row['vendor_order_number'], '')

    def test_orders_are_paged_in_the_database(self):
        self.map_product(self.v8, 'V8-SKU')
        for i in range(55):
            self.order(key=f'page-{i}')
        first = self.vendor_client.get('/api/v1/vendor-portal/orders/').data
        self.assertEqual((first['count'], len(first['results'])), (55, 50))
        self.assertIsNotNone(first['next'])
        second = self.vendor_client.get('/api/v1/vendor-portal/orders/?page=2').data
        self.assertEqual(len(second['results']), 5)
        ids = {r['id'] for r in first['results']} | {r['id'] for r in second['results']}
        self.assertEqual(len(ids), 55)

    def test_orders_written_without_signals_are_picked_up(self):
        from django.db.models.signals import post_save
        from listings.vendor_signals import associate_order_vendors
        self.map_product(self.v8, 'V8-SKU')
        post_save.disconnect(associate_order_vendors, sender=MarketplaceOrder)
        try:
            order = self.order(key='quiet')
        finally:
            post_save.connect(associate_order_vendors, sender=MarketplaceOrder)
        self.assertEqual(order.vendor_pos.count(), 0)
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').data['count'], 1)
        # Later quiet writes are found by the incremental pass too.
        post_save.disconnect(associate_order_vendors, sender=MarketplaceOrder)
        try:
            later = self.order(key='quiet-2')
        finally:
            post_save.connect(associate_order_vendors, sender=MarketplaceOrder)
        self.assertEqual(self.vendor_client.get('/api/v1/vendor-portal/orders/').data['count'], 2)
        self.assertEqual(later.vendor_pos.count(), 1)

    def test_backfill_command_assigns_pos(self):
        from django.core.management import call_command
        from django.db.models.signals import post_save
        from listings.vendor_signals import associate_order_vendors
        self.map_product(self.v8, 'V8-SKU')
        post_save.disconnect(associate_order_vendors, sender=MarketplaceOrder)
        try:
            order = self.order(key='old')
        finally:
            post_save.connect(associate_order_vendors, sender=MarketplaceOrder)
        call_command('backfill_vendor_pos', stdout=io.StringIO())
        self.assertEqual(order.vendor_pos.get().number, 'V8-10001')

    def test_refresh_token_stops_for_disabled_and_deleted_vendor(self):
        refresh = str(RefreshToken.for_user(self.vendor_user))
        ok = APIClient().post('/api/v1/auth/refresh/', {'refresh': refresh}, format='json')
        self.assertEqual(ok.status_code, 200)
        self.vendor_user.is_active = False
        self.vendor_user.save()
        self.assertEqual(APIClient().post('/api/v1/auth/refresh/', {'refresh': refresh}, format='json').status_code, 401)
        self.vendor_user.is_active = True
        self.vendor_user.save()
        self.vendor_user.delete()
        self.assertEqual(APIClient().post('/api/v1/auth/refresh/', {'refresh': refresh}, format='json').status_code, 401)

    def test_vendor_ids_show_for_owner_and_members_with_orders_access(self):
        from users.models import Membership
        from users.permissions_defs import DEFAULT_MEMBER_PERMISSIONS
        self.map_product(self.v8, 'V8-SKU')
        order = self.order()
        self.vendor_client.patch(f'/api/v1/vendor-portal/orders/{order.pk}/', {
            'vendor_order_number': 'V8-ORDER-1', 'tracking_number': 'TRK-1', 'carrier': 'AusPost',
        }, format='json')
        url = f'/api/v1/stores/{self.stores[0].pk}/orders/'

        def vendor_pos(client):
            response = client.get(url)
            self.assertEqual(response.status_code, 200, response.data)
            row = next(o for o in response.data['orders'] if o['id'] == str(order.pk))
            return [(po['number'], po['vendor_reference'], po['tracking_number'], po['carrier']) for po in row['vendor_pos']]

        expected = [('V8-10001', 'V8-ORDER-1', 'TRK-1', 'AusPost')]
        self.assertEqual(vendor_pos(self.owner_client), expected)
        member = User.objects.create_user(username='m@example.com', email='m@example.com', password='password', account_type='user_account', organization=self.org)
        Membership.objects.create(user=member, organization=self.org, permissions={**DEFAULT_MEMBER_PERMISSIONS, 'orders': True})
        self.assertEqual(vendor_pos(self.client_for(member)), expected)
        # Orders access turned off: every order endpoint refuses, reads and writes alike.
        no_orders = User.objects.create_user(username='n@example.com', email='n@example.com', password='password', account_type='user_account', organization=self.org)
        Membership.objects.create(user=no_orders, organization=self.org, permissions={**DEFAULT_MEMBER_PERMISSIONS, 'orders': False})
        blocked = self.client_for(no_orders)
        self.assertEqual(blocked.get(url).status_code, 403)
        self.assertEqual(blocked.get(url + 'export/').status_code, 403)
        self.assertEqual(blocked.post(f'{url}{order.pk}/vendor-order-number/', {'vendor_order_number': 'X'}, format='json').status_code, 403)
        # Turning access back on works straight away.
        Membership.objects.filter(user=no_orders).update(permissions={**DEFAULT_MEMBER_PERMISSIONS, 'orders': True})
        self.assertEqual(self.client_for(User.objects.get(pk=no_orders.pk)).get(url).status_code, 200)
        # Another organization's owner cannot read it.
        self.assertIn(self.client_for(self.other_owner).get(url).status_code, (403, 404))
