"""Page permissions are checked on the server: every signed-in route refuses a member without the page's permission."""
import re
import uuid
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from django.urls import get_resolver
from django.urls.resolvers import URLResolver
from rest_framework.exceptions import APIException
from rest_framework.permissions import AllowAny
from rest_framework.test import APIClient

from marketplace.models import Marketplace
from stores.models import Store
from users.drf_permissions import needs_permission
from users.models import Membership, Organization, User
from users.permissions_defs import PERMISSION_KEYS

# Signed-in routes that are open to every member, and why.
OPEN_ROUTES = {
    'user_profile': 'the own account',
    'marketplace-list': 'names for dropdowns', 'marketplace-detail': 'names for dropdowns',
    'vendor-list': 'names for dropdowns', 'vendor-detail': 'names for dropdowns',
    'aliexpress_connect': 'the own AliExpress link', 'aliexpress_status': 'the own AliExpress link',
    'aliexpress_disconnect': 'the own AliExpress link',
}
# The view itself refuses everyone but the Super User.
OWNER_ROUTES = {'team_members': 'get', 'team_member_detail': 'delete', 'organization_plan': 'patch'}

S = '/api/v1/stores/{id}/'
CATALOG = [
    ('get', '/api/v1/catalog/stores/'), ('get', '/api/v1/marketplaces/'), ('get', '/api/v1/stores/{id}/'),
    ('get', S + 'products/'), ('patch', S + 'products/{id}/'), ('post', S + 'products/{id}/reset_sync_status/'),
    ('get', S + 'products/export/'), ('get', S + 'catalog/activity-logs/'), ('post', S + 'catalog/reset-pending/'),
    ('get', S + 'catalog/uploads/'), ('get', S + 'catalog/uploads/{id}/'), ('get', S + 'catalog/uploads/{id}/errors/'),
    ('delete', S + 'catalog/uploads/{id}/delete/'), ('post', S + 'catalog/upload/'), ('get', S + 'sync/jobs/x/'),
    ('post', S + 'catalog/sync/'), ('post', S + 'catalog/scrape/'), ('get', S + 'catalog/scrape/progress/'),
    ('post', S + 'catalog/scrape/cancel/'), ('get', S + 'catalog/jobs/x/'), ('get', '/api/v1/catalog/sample-template/'),
    ('post', S + 'catalog/push-listings/'), ('get', S + 'catalog/push-listings/progress/'),
    ('post', S + 'catalog/push-listings/cancel/'), ('post', S + 'catalog/critical-zero/'),
    ('post', S + 'catalog/failed-zero/'), ('get', S + 'mydeal/templates/status/'), ('post', S + 'mydeal/templates/upload/'),
    ('get', S + 'mydeal/templates/export/'), ('get', S + 'mydeal/upload-runs/'), ('post', S + 'mydeal/upload-runs/'),
    ('get', S + 'mydeal/upload-runs/{id}/'), ('post', S + 'mydeal/upload-runs/{id}/cancel/'),
    ('get', S + 'mydeal/temporary-ofs/'), ('post', S + 'mydeal/temporary-ofs/'),
    ('get', S + 'mydeal/temporary-ofs/template/'), ('get', S + 'mydeal/temporary-ofs/file/'),
    ('post', S + 'catalog/auto-bot/prepare/'), ('get', S + 'catalog/auto-bot/file/'), ('post', S + 'catalog/auto-bot/send/'),
    ('get', S + 'listings/'), ('post', S + 'listings/'), ('put', S + 'listings/{id}/'), ('delete', S + 'listings/{id}/'),
    ('post', S + 'listings/photos/'), ('get', S + 'listings/template/'), ('post', S + 'listings/template/'),
    ('post', S + 'listings/bulk-upload/'), ('get', S + 'listings/uploads/'), ('delete', S + 'listings/uploads/{id}/'),
    ('get', S + 'listings/uploads/{id}/errors/'), ('get', S + 'listings/uploads/{id}/export/'),
    ('post', S + 'listings/publish/'), ('get', S + 'listings/publish/progress/'), ('post', S + 'listings/scrape/'),
    ('get', S + 'listings/scrape/progress/'), ('post', S + 'listings/scrape/cancel/'),
    ('post', S + 'listings/push-inventory/'), ('get', S + 'listings/push-inventory/progress/'),
    ('post', S + 'listings/reset-inventory/'), ('post', S + 'listings/critical-inventory/'),
    ('get', S + 'listings/inventory-export/'), ('get', S + 'listings/marketplace-lookup/'),
    ('post', S + 'listings/marketplace-lookup/'), ('get', S + 'listings/marketplace-lookup/progress/'),
    ('post', S + 'listings/marketplace-lookup/cancel/'), ('get', S + 'listings/marketplace-lookup/download/'),
    ('get', S + 'listings/reverb/categories/'), ('get', S + 'listings/reverb/conditions/'),
    ('get', S + 'listings/bunnings/categories/'), ('get', S + 'listings/bunnings/logistics/'),
    ('get', S + 'listings/bunnings/attributes/'), ('get', S + 'listings/bunnings/error-report/'),
]
AUTO_BOT = [
    ('get', '/api/v1/auto-bot/jobs/'), ('post', '/api/v1/auto-bot/jobs/'), ('delete', '/api/v1/auto-bot/jobs/{id}/'),
    ('post', '/api/v1/auto-bot/jobs/{id}/cancel/'), ('post', '/api/v1/auto-bot/jobs/{id}/continue/'),
    ('get', '/api/v1/auto-bot/jobs/{id}/download/done/'), ('get', '/api/v1/auto-bot/templates/reverb_create/'),
    ('get', '/api/v1/auto-bot/laptops/'), ('post', '/api/v1/auto-bot/laptops/setup/'),
    ('delete', '/api/v1/auto-bot/laptops/{id}/'),
]
# What the website calls on each page (frontend/src/pages and the components they use).
PAGES = {
    'dashboard': [
        ('get', '/api/v1/analytics/dashboard/'), ('get', '/api/v1/analytics/charts/'),
        ('get', '/api/v1/analytics/live-jobs/'), ('get', '/api/v1/stores/'),
    ],
    'stores': [
        ('get', '/api/v1/stores/'), ('post', '/api/v1/stores/'), ('get', '/api/v1/stores/{id}/'),
        ('patch', '/api/v1/stores/{id}/'), ('delete', '/api/v1/stores/{id}/'), ('post', S + 'test-connection/'),
        ('get', '/api/v1/marketplaces/'), ('get', '/api/v1/vendors/'), ('get', '/api/v1/purchase-accounts/'),
        ('get', S + 'sync/schedule/'), ('put', S + 'sync/schedule/'), ('post', S + 'sync/update/'),
        ('get', S + 'sync/jobs/x/'), ('post', S + 'listings/scrape/cancel/'),
        ('get', S + 'mydeal/templates/status/'), ('post', S + 'mydeal/templates/upload/'),
    ],
    'catalog': CATALOG + AUTO_BOT,
    'scraping': [('get', '/api/v1/discovery/options/'), ('get', '/api/v1/discovery/jobs/')],
    'orders': [
        ('get', '/api/v1/catalog/stores/'), ('get', S + 'orders/'), ('get', S + 'listings/bunnings/carriers/'),
        ('get', S + 'listings/reverb/shipping-providers/'), ('get', '/api/v1/fetch-laptops/'),
        ('get', '/api/v1/buying-laptop/'),
    ],
    'tickets': [
        ('get', '/api/v1/catalog/stores/'), ('get', S + 'tickets/'), ('get', S + 'tickets/export/'),
        ('post', S + 'tickets/{id}/reply/'), ('post', S + 'tickets/test/'),
    ],
}


class _Allowed(APIException):
    status_code = 418


def permission_check_only():
    """Answer 418 as soon as the permission check passed, so no view code runs."""
    return mock.patch('rest_framework.views.APIView.check_throttles', side_effect=_Allowed)


def signed_in_routes():
    """(name, path, methods) of every API route that needs a sign-in."""
    def walk(resolver, prefix=''):
        for pattern in resolver.url_patterns:
            route = prefix + str(pattern.pattern)
            if isinstance(pattern, URLResolver):
                yield from walk(pattern, route)
            elif route.startswith('api/v1/') and 'format' not in route:
                yield route, pattern

    for route, pattern in walk(get_resolver()):
        view = getattr(pattern.callback, 'cls', None) or getattr(pattern.callback, 'view_class', None)
        if AllowAny in view.permission_classes or not view.permission_classes or pattern.name == 'api-root':
            continue  # public, bot token, or the router's list of links
        path = re.sub(r'\(\?P<\w+>\[\^/\.\]\+\)|<uuid:\w+>', str(uuid.uuid4()), route)
        path = '/' + re.sub(r'<\w+:\w+>', 'x', path).replace('^', '').replace('$', '')
        actions = getattr(pattern.callback, 'actions', None)
        methods = actions or [m for m in ('get', 'post', 'put', 'patch', 'delete') if hasattr(view, m)]
        yield pattern.name, path, sorted(methods)


class ModulePermissionTests(TestCase):
    def setUp(self):
        cache.clear()
        self.owner = User.objects.create_user(username='boss@t.test', email='boss@t.test', password='x', account_type='super_user')
        self.org = Organization.objects.create(name='Org', owner=self.owner)
        self.owner.organization = self.org
        self.owner.save()
        reverb, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.store = Store.objects.create(user=self.owner, name='S1', marketplace=reverb, region='USA', api_token='t')

    def member(self, *permissions):
        name = f'{uuid.uuid4().hex}@t.test'
        user = User.objects.create_user(username=name, email=name, password='x', account_type='user_account', organization=self.org)
        Membership.objects.create(user=user, organization=self.org, permissions={k: k in permissions for k in PERMISSION_KEYS})
        return self.client_for(user)

    @staticmethod
    def client_for(user):
        client = APIClient()
        client.force_authenticate(user)
        return client

    def call(self, client, method, path, data=None):
        return getattr(client, method)(path.format(id=self.store.pk), data or {}, format='json' if method != 'get' else None)

    def test_every_signed_in_route_refuses_a_member_without_permissions(self):
        client = self.member()
        routes = list(signed_in_routes())
        self.assertGreater(len(routes), 150)
        still_open = []
        with permission_check_only():
            for name, path, methods in routes:
                for method in methods:
                    code = self.call(client, method, path).status_code
                    if name in OPEN_ROUTES or name in OWNER_ROUTES:
                        self.assertEqual(code, 418, (name, method))
                    elif code != 403:
                        still_open.append((name, method, code))
        self.assertEqual(still_open, [], 'Add needs_permission(...) to these views, or name them in OPEN_ROUTES.')
        self.assertLessEqual({*OPEN_ROUTES, *OWNER_ROUTES}, {name for name, _, _ in routes})
        for name, path, _ in routes:
            if name in OWNER_ROUTES:
                self.assertEqual(self.call(client, OWNER_ROUTES[name], path).status_code, 403, name)

    def test_each_page_works_with_only_its_own_permission(self):
        with permission_check_only():
            for permission, calls in PAGES.items():
                client = self.member(permission)
                for method, path in calls:
                    with self.subTest(page=permission, call=f'{method} {path}'):
                        self.assertEqual(self.call(client, method, path).status_code, 418)

    def test_owner_standalone_and_platform_staff_keep_everything(self):
        standalone = User.objects.create_user(username='solo@t.test', email='solo@t.test', password='x')
        staff = User.objects.create_user(username='st@t.test', email='st@t.test', password='x', account_type='user_account', is_staff=True)
        with permission_check_only():
            for user in (self.owner, standalone, staff):
                client = self.client_for(user)
                for method, path in PAGES['dashboard'] + CATALOG[:4] + PAGES['tickets'] + PAGES['orders']:
                    with self.subTest(user=user.email, call=f'{method} {path}'):
                        self.assertEqual(self.call(client, method, path).status_code, 418)

    def test_tickets_member_cannot_zero_the_stock_or_read_other_pages(self):
        client = self.member('tickets')
        self.assertEqual(self.call(client, 'get', S + 'tickets/').status_code, 200)
        with mock.patch('sync.tasks.run_store_critical_zero_inventory') as task:
            response = self.call(client, 'post', S + 'catalog/critical-zero/', {'confirm': True, 'store_id': str(self.store.pk)})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(task.mock_calls, [])
        for path in (S + 'listings/', S + 'products/', '/api/v1/analytics/dashboard/', '/api/v1/stores/', S + 'auto-order-bot/runs/'):
            self.assertEqual(self.call(client, 'get', path).status_code, 403, path)

    def test_turning_a_permission_off_works_at_once(self):
        user = User.objects.create_user(username='m@t.test', email='m@t.test', password='x', account_type='user_account', organization=self.org)
        membership = Membership.objects.create(user=user, organization=self.org, permissions={k: True for k in PERMISSION_KEYS})
        self.assertEqual(self.call(self.client_for(user), 'get', S + 'listings/').status_code, 200)
        membership.permissions = {**membership.permissions, 'catalog': False}
        membership.save()
        self.assertEqual(self.call(self.client_for(User.objects.get(pk=user.pk)), 'get', S + 'listings/').status_code, 403)

    def test_a_misspelled_permission_is_an_error(self):
        for keys in ((), ('catalogue',)):
            with self.assertRaises(ValueError):
                needs_permission(*keys)
