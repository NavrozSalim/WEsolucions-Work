"""Security expectations. Failures reproduce findings; no real data is used."""
from datetime import timedelta
from unittest.mock import Mock, patch
from urllib.parse import urlparse, parse_qs
import uuid

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken
from catalog.models import ProductMapping, IngestToken
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from users.models import Organization, Membership, EmailOTP
from users.permissions_defs import ALL_PERMISSIONS
from vendor.models import Vendor

User = get_user_model()
PASSWORD = 'Local-Audit-Only!Pass123'


class LocalSecurityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(
            username='owner@audit.invalid', email='owner@audit.invalid',
            password=PASSWORD, account_type='super_user', email_verified=True)
        self.org = Organization.objects.create(name='Audit A', owner=self.owner)
        self.owner.organization = self.org
        self.owner.save(update_fields=['organization'])
        self.member = User.objects.create_user(
            username='member@audit.invalid', email='member@audit.invalid',
            password=PASSWORD, account_type='user_account', organization=self.org)
        Membership.objects.create(user=self.member, organization=self.org,
                                  permissions={key: False for key in ALL_PERMISSIONS})
        self.outsider = User.objects.create_user(
            username='outsider@audit.invalid', email='outsider@audit.invalid',
            password=PASSWORD)
        self.market, _ = Marketplace.objects.get_or_create(
            code='audit', defaults={'name': 'Audit Marketplace'})
        self.store = Store.objects.create(user=self.owner, name='Audit store',
            region='AU', marketplace=self.market, api_token='synthetic-store-secret')
        self.other_store = Store.objects.create(user=self.outsider,
            name='Other audit store', region='AU', marketplace=self.market,
            api_token='synthetic-other-secret')
        self.vendor = Vendor.objects.first()
        self.product = Product.objects.create(owner=self.owner, vendor=self.vendor,
            vendor_sku='audit-sku', vendor_url='https://vendor.audit.invalid/item')
        self.mapping = ProductMapping.objects.create(store=self.store, product=self.product)
        self.client = APIClient()

    def login_as(self, user):
        token = RefreshToken.for_user(user)
        self.client.credentials(HTTP_AUTHORIZATION='Bearer ' + str(token.access_token))
        return token

    def test_legacy_registration_cannot_bypass_verified_signup(self):
        response = self.client.post('/api/v1/auth/register/', {
            'email': 'unverified@audit.invalid', 'password': PASSWORD,
        }, format='json')
        created = User.objects.filter(email='unverified@audit.invalid').first()
        self.assertFalse(created and created.has_product_permission('stores'),
            f'Unverified legacy registration created full-access account (HTTP {response.status_code})')

    def test_legacy_registration_rejects_one_character_password(self):
        response = self.client.post('/api/v1/auth/register/', {
            'email': 'weak@audit.invalid', 'password': 'x',
        }, format='json')
        self.assertNotEqual(response.status_code, 201, 'One-character password accepted')

    def test_restricted_member_cannot_clear_catalog(self):
        self.login_as(self.member)
        self.assertFalse(self.member.has_product_permission('catalog'))
        response = self.client.delete(f'/api/v1/stores/{self.store.pk}/catalog/clear/')
        self.assertEqual(response.status_code, 403,
            f'Disabled catalog permission bypassed: HTTP {response.status_code}; '
            f'listing still exists={ProductMapping.objects.filter(pk=self.mapping.pk).exists()}')

    def test_restricted_member_cannot_update_store(self):
        self.login_as(self.member)
        response = self.client.patch(f'/api/v1/stores/{self.store.pk}/', {'name': 'Changed'}, format='json')
        self.assertEqual(response.status_code, 403)

    def test_other_tenant_cannot_read_store(self):
        self.login_as(self.outsider)
        self.assertEqual(self.client.get(f'/api/v1/stores/{self.store.pk}/').status_code, 404)

    def test_other_tenant_cannot_clear_catalog(self):
        self.login_as(self.outsider)
        self.assertEqual(self.client.delete(f'/api/v1/stores/{self.store.pk}/catalog/clear/').status_code, 404)
        self.assertTrue(ProductMapping.objects.filter(pk=self.mapping.pk).exists())

    def test_cannot_create_mapping_in_another_tenants_store(self):
        self.login_as(self.outsider)
        product = Product.objects.create(owner=self.outsider, vendor=self.vendor,
            vendor_sku='foreign-insert', vendor_url='https://vendor.audit.invalid/foreign')
        response = self.client.post(f'/api/v1/stores/{self.other_store.pk}/products/',
            {'store': str(self.store.pk), 'product': str(product.pk), 'title': 'Injected'}, format='json')
        self.assertFalse(ProductMapping.objects.filter(store=self.store, product=product).exists(),
            f'Created mapping in another tenant store through own URL: HTTP {response.status_code}')

    def test_cannot_link_another_tenants_product(self):
        self.login_as(self.outsider)
        response = self.client.post(f'/api/v1/stores/{self.other_store.pk}/products/',
            {'store': str(self.other_store.pk), 'product': str(self.product.pk)}, format='json')
        self.assertIn(response.status_code, (400, 403, 404),
            f'Foreign product accepted and its vendor data disclosed: HTTP {response.status_code}')

    def test_cannot_move_mapping_into_another_tenants_store(self):
        self.login_as(self.owner)
        response = self.client.patch(f'/api/v1/stores/{self.store.pk}/products/{self.mapping.pk}/',
            {'store': str(self.other_store.pk)}, format='json')
        self.mapping.refresh_from_db()
        self.assertEqual(self.mapping.store_id, self.store.pk,
            f'Writable store field moved mapping across tenants: HTTP {response.status_code}')

    def test_store_response_hides_credentials(self):
        self.login_as(self.owner)
        response = self.client.get(f'/api/v1/stores/{self.store.pk}/')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'synthetic-store-secret', response.content)

    def test_member_cannot_access_platform_admin(self):
        self.login_as(self.member)
        self.assertEqual(self.client.get('/api/v1/auth/platform/users/').status_code, 403)

    def test_unauthenticated_store_access_rejected(self):
        self.assertEqual(self.client.get('/api/v1/stores/').status_code, 401)

    def test_ingest_requires_bearer_token(self):
        response = self.client.post('/api/v1/ingest/heb/', {'items': []}, format='json')
        self.assertIn(response.status_code, (401, 403))

    def test_disabled_account_cannot_refresh_token(self):
        refresh = RefreshToken.for_user(self.owner)
        self.owner.is_active = False
        self.owner.save(update_fields=['is_active'])
        response = self.client.post('/api/v1/auth/refresh/', {'refresh': str(refresh)}, format='json')
        self.assertEqual(response.status_code, 401)

    def test_password_change_revokes_old_refresh_token(self):
        refresh = RefreshToken.for_user(self.owner)
        self.owner.set_password('Changed-Audit-Password123!')
        self.owner.save(update_fields=['password'])
        response = self.client.post('/api/v1/auth/refresh/', {'refresh': str(refresh)}, format='json')
        self.assertEqual(response.status_code, 401, 'Old refresh token survives password change')

    def test_login_throttle_cannot_be_bypassed_with_forwarded_header(self):
        payload = {'email': self.owner.email, 'password': 'wrong', 'account_type': 'super_user'}
        for _ in range(5):
            self.assertEqual(self.client.post('/api/v1/auth/login/', payload, format='json',
                HTTP_X_FORWARDED_FOR='198.51.100.10,203.0.113.1').status_code, 401)
        self.assertEqual(self.client.post('/api/v1/auth/login/', payload, format='json',
            HTTP_X_FORWARDED_FOR='198.51.100.10,203.0.113.1').status_code, 429)
        response = self.client.post('/api/v1/auth/login/', payload, format='json',
            HTTP_X_FORWARDED_FOR='198.51.100.11,203.0.113.1')
        self.assertEqual(response.status_code, 429, 'Client-supplied X-Forwarded-For resets login limit')

    def test_catalog_job_status_checks_job_ownership(self):
        self.login_as(self.owner)
        fake_result = Mock(status='SUCCESS', result={'marker': 'other-tenant-result'})
        fake_result.ready.return_value = True
        fake_result.successful.return_value = True
        with patch('celery.result.AsyncResult', return_value=fake_result):
            response = self.client.get(f'/api/v1/stores/{self.store.pk}/catalog/jobs/{uuid.uuid4()}/')
        self.assertIn(response.status_code, (403, 404), 'Arbitrary task result returned through owned store')

    def test_sync_job_status_checks_job_ownership(self):
        self.login_as(self.owner)
        fake_result = Mock(status='SUCCESS', result={'marker': 'other-tenant-result'})
        fake_result.ready.return_value = True
        fake_result.successful.return_value = True
        with patch('celery.result.AsyncResult', return_value=fake_result):
            response = self.client.get(f'/api/v1/stores/{self.store.pk}/sync/jobs/{uuid.uuid4()}/')
        self.assertIn(response.status_code, (403, 404), 'Arbitrary task result returned through owned store')

    @override_settings(GOOGLE_CLIENT_ID='audit-client', GOOGLE_CLIENT_SECRET='audit-secret')
    def test_google_callback_does_not_put_tokens_in_url(self):
        session = self.client.session
        session['oauth_state'] = 'audit-state'
        session.save()
        token_response = Mock()
        token_response.json.return_value = {'access_token': 'synthetic-google-token'}
        user_response = Mock()
        user_response.json.return_value = {'email': self.owner.email, 'id': 'audit-id', 'verified_email': True}
        with patch('requests.post', return_value=token_response), patch('requests.get', return_value=user_response):
            response = self.client.get('/api/v1/auth/google/callback/?state=audit-state&code=audit-code')
        self.assertEqual(response.status_code, 302)
        query = parse_qs(urlparse(response['Location']).query)
        self.assertFalse('access' in query or 'refresh' in query, 'Bearer tokens included in redirect URL')

    def test_otp_attempt_limit_rejects_correct_code_after_exhaustion(self):
        EmailOTP.objects.create(email='otp@audit.invalid', code='123456',
            purpose='super_user_signup', attempts=5,
            expires_at=timezone.now() + timedelta(minutes=5), payload={})
        response = self.client.post('/api/v1/auth/super-user/verify-otp/',
            {'email': 'otp@audit.invalid', 'code': '123456'}, format='json')
        self.assertEqual(response.status_code, 400)
        self.assertTrue(EmailOTP.objects.get(email='otp@audit.invalid').is_used)

    def test_discovery_upload_rejects_private_network_url(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        self.login_as(self.owner)
        upload = SimpleUploadedFile('audit.csv', b'url\nhttp://127.0.0.1:9/internal\n', 'text/csv')
        with patch('discovery.views.dispatch_next'):
            response = self.client.post('/api/v1/discovery/jobs/', {
                'marketplace': 'amazon_us', 'mode': 'category', 'zip_code': '10001', 'file': upload,
            }, format='multipart')
        self.assertEqual(response.status_code, 400,
            f'Private network URL accepted as scrape job: HTTP {response.status_code}')

    def test_discovery_fetch_blocks_private_network_url_before_request(self):
        from discovery.engine import _fetch_once
        session = Mock()
        session.get.return_value.text = 'synthetic internal response'
        try:
            _fetch_once('http://127.0.0.1:9/internal', session=session)
        except Exception:
            pass
        self.assertFalse(session.get.called, 'Private URL reached HTTP client without validation')

    def test_catalog_csv_does_not_export_live_formula(self):
        import csv
        import io
        self.mapping.title = '=1+1'
        self.mapping.save(update_fields=['title'])
        self.login_as(self.owner)
        response = self.client.get(f'/api/v1/stores/{self.store.pk}/products/export/')
        self.assertEqual(response.status_code, 200)
        rows = list(csv.DictReader(io.StringIO(response.content.decode('utf-8-sig'))))
        self.assertNotEqual(rows[0]['Title'], '=1+1', 'Untrusted title is exported as spreadsheet formula')
