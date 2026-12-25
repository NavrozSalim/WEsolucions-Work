"""Team members use the schedule and "Update" of the team's stores; other teams stay out."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase
from rest_framework.test import APIClient

from marketplace.models import Marketplace
from stores.models import Store
from sync.models import StoreSyncRun, SyncSchedule
from users.models import Membership, Organization, User
from users.permissions_defs import PERMISSION_KEYS


class TeamStoreSyncAccessTests(TestCase):
    def setUp(self):
        cache.clear()
        self.reverb, _ = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})
        self.owner, self.org, self.store = self.team('boss')
        self.other_owner, _, self.other_store = self.team('rival')
        self.member = self.add_member('helper', 'stores')

    def team(self, name):
        owner = User.objects.create_user(username=f'{name}@t.test', email=f'{name}@t.test', password='x', account_type='super_user')
        org = Organization.objects.create(name=name, owner=owner)
        owner.organization = org
        owner.save()
        return owner, org, Store.objects.create(user=owner, name=name, marketplace=self.reverb, region='USA', api_token='t')

    def add_member(self, name, *permissions):
        user = User.objects.create_user(username=f'{name}@t.test', email=f'{name}@t.test', password='x', account_type='user_account', organization=self.org)
        Membership.objects.create(user=user, organization=self.org, permissions={k: k in permissions for k in PERMISSION_KEYS})
        return user

    def call(self, user, method, path, data=None, store=None):
        client = APIClient()
        client.force_authenticate(user)
        return getattr(client, method)(f'/api/v1/stores/{(store or self.store).pk}/{path}', data or {}, format='json' if method != 'get' else None)

    def test_member_reads_and_saves_the_schedule_of_the_owners_store(self):
        self.assertEqual(self.call(self.member, 'get', 'sync/schedule/').status_code, 200)
        response = self.call(self.member, 'put', 'sync/schedule/', {'schedule_type': 'interval', 'interval_seconds': 7200})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(SyncSchedule.objects.get(store=self.store).interval_seconds, 7200)
        response = self.call(self.member, 'patch', 'sync/schedule/', {'is_active': False})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(SyncSchedule.objects.get(store=self.store).is_active)
        self.assertEqual(self.call(self.owner, 'get', 'sync/schedule/').data['interval_seconds'], 7200)

    def test_member_runs_update_and_follows_the_job(self):
        with mock.patch('sync.tasks.run_store_update') as task:
            task.delay.return_value.id = 'job-1'
            response = self.call(self.member, 'post', 'sync/update/')
            self.assertEqual((response.status_code, response.data['job_id']), (202, 'job-1'))
            task.delay.assert_called_once_with(str(self.store.pk), 'manual')
            task.return_value = {'status': 'ok'}
            self.assertEqual(self.call(self.member, 'post', 'sync/update/', {'run_inline': True}).status_code, 200)
            task.assert_called_once_with(str(self.store.pk), 'manual')
        with mock.patch('celery.result.AsyncResult') as result:
            result.return_value = mock.Mock(status='PENDING', ready=lambda: False)
            self.assertEqual(self.call(self.member, 'get', 'sync/jobs/job-1/').data['status'], 'pending')
            self.assertEqual(self.call(self.other_owner, 'get', 'sync/jobs/job-1/').status_code, 404)
        with mock.patch('sync.tasks.run_store_sync') as task:
            self.assertEqual(self.call(self.member, 'post', 'sync/manual/').status_code, 200)
            task.delay.assert_called_once_with(str(self.store.pk))

    def test_member_sees_the_sync_runs_of_the_team_only(self):
        mine = StoreSyncRun.objects.create(store=self.store)
        theirs = StoreSyncRun.objects.create(store=self.other_store)
        self.assertIn(str(mine.pk), str(self.call(self.member, 'get', 'sync-runs/').data))
        self.assertNotIn(str(theirs.pk), str(self.call(self.member, 'get', 'sync-runs/', store=self.other_store).data))

    def test_another_teams_store_is_not_found(self):
        with mock.patch('sync.tasks.run_store_update') as update, mock.patch('sync.tasks.run_store_sync') as sync:
            for user in (self.member, self.owner):
                for method, path in (('get', 'sync/schedule/'), ('put', 'sync/schedule/'), ('patch', 'sync/schedule/'),
                                     ('post', 'sync/update/'), ('post', 'sync/manual/'), ('get', 'sync/jobs/x/')):
                    with self.subTest(user=user.email, call=f'{method} {path}'):
                        self.assertEqual(self.call(user, method, path, store=self.other_store).status_code, 404)
        self.assertEqual(update.mock_calls + sync.mock_calls, [])
        self.assertFalse(SyncSchedule.objects.exists())

    def test_member_without_store_settings_is_refused(self):
        member = self.add_member('viewer', 'dashboard', 'catalog', 'orders', 'tickets')
        with mock.patch('sync.tasks.run_store_update') as task:
            self.assertEqual(self.call(member, 'post', 'sync/update/').status_code, 403)
            self.assertEqual(self.call(member, 'put', 'sync/schedule/', {'is_active': False}).status_code, 403)
        self.assertEqual(task.mock_calls, [])
