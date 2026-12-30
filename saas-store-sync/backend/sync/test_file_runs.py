"""Costway, Vevor and V8 run times do not wait for a slow browser scrape of the same store."""
from __future__ import annotations

from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch

from django.core.cache import cache
from django.utils import timezone

from catalog.models import CatalogActivityLog, ProductMapping, StoreCatalogCeleryScrapeState
from scrapers.v8_ingest import build_v8_stock_map_from_rows
from stores.models import Store
from sync import run_schedules as rs
from sync.models import ScheduledRun, StoreSyncRun, SyncSchedule, VendorSchedule
from sync.push_listings_lock import release_push_listings_lock, try_acquire_push_listings_lock
from sync.test_run_schedules import Base
from vendor.models import Vendor


def _vendor(code):
    return Vendor.objects.filter(code__iexact=code).first() or Vendor.objects.create(code=code, name=code)


class FileBase(Base):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        self.vevor, self.costway, self.v8 = _vendor('vevorau'), _vendor('costwayau'), _vendor('v8')
        for vendor in (self.vevor, self.costway, self.v8):
            self._vendor_row(vendor, rs.KIND_UPDATE, cycles=0)

    def _waiting(self, vendor=None, kind=rs.KIND_UPDATE, minutes_ago=0):
        run = ScheduledRun.objects.create(store=self.store, vendor=vendor, kind=kind, status='waiting')
        ScheduledRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(minutes=minutes_ago))
        return run

    def _scrape_row(self, vendor=None):
        return StoreCatalogCeleryScrapeState.objects.create(
            store=self.store, scrape_vendor_id=str(vendor.id) if vendor else '',
        )

    def _start(self):
        return rs.start_waiting_runs(enqueue=lambda _id: None)


class FileRunQueueTests(FileBase):
    def test_which_vendors_only_read_a_file(self):
        for code, kind in {
            'vevorau': 'vevor', 'VevorAU': 'vevor', 'vevor_au': 'vevor', 'costway': 'costway', 'CostwayAU': 'costway',
            'V8': 'v8', 'ebayau': '', 'amazonau': '', 'costcoau': '', 'nora': '', '': '',
        }.items():
            with self.subTest(code=code):
                self.assertEqual(rs._file_kind(self.store, Vendor(code=code)), kind)
        self.assertEqual(rs._file_kind(self.store, None), '')

    def test_starts_next_to_a_slow_scrape_and_the_run_that_waits_for_it(self):
        self._running(rs.KIND_UPDATE, vendor=self.amazon)
        self._scrape_row()
        browser_run = self._waiting(self.costco, minutes_ago=10)  # older, but needs the store free
        for vendor in (self.vevor, self.costway, self.v8):
            with self.subTest(vendor=vendor.code):
                run = self._waiting(vendor)
                self.assertEqual(self._start(), [str(run.id)])
                ScheduledRun.objects.filter(pk=run.pk).update(status='success')
        browser_run.refresh_from_db()
        self.assertEqual(browser_run.status, 'waiting')

    def test_one_file_run_at_a_time(self):
        self._scrape_row()
        first, second = self._waiting(self.vevor, minutes_ago=2), self._waiting(self.costway)
        self.assertEqual(self._start(), [str(first.id)])
        self.assertEqual(self._start(), [])
        second.refresh_from_db()
        self.assertTrue(second.summary['wait_logged'])
        log = CatalogActivityLog.objects.filter(store=self.store, action_type='scheduled_update_waiting').latest('created_at')
        self.assertIn(f'{self.vevor.name} is running', log.message)

    def test_a_browser_run_still_waits_for_a_file_run(self):
        self._running(rs.KIND_UPDATE, vendor=self.vevor)
        self._waiting(self.amazon)
        self.assertEqual(self._start(), [])

    def test_waits_for_a_marketplace_push(self):
        run = self._waiting(self.vevor)
        self.assertTrue(try_acquire_push_listings_lock(str(self.store.id), 'manual-sync'))
        self.assertEqual(self._start(), [])
        release_push_listings_lock(str(self.store.id), 'manual-sync')
        pushing = self._running(rs.KIND_UPDATE, vendor=self.amazon)
        ScheduledRun.objects.filter(pk=pushing.pk).update(summary={'phase': 'push'})
        self.assertEqual(self._start(), [])
        ScheduledRun.objects.filter(pk=pushing.pk).update(summary={'phase': 'done'})
        self.assertEqual(self._start(), [str(run.id)])

    def test_waits_for_a_scrape_of_the_same_vendor(self):
        run = self._waiting(self.v8)
        row = self._scrape_row(self.v8)
        self.assertEqual(self._start(), [])
        row.delete()
        self.assertEqual(self._start(), [str(run.id)])

    def test_waits_for_update_now(self):
        self._waiting(self.vevor)
        StoreSyncRun.objects.create(store=self.store, status='running')
        self.assertEqual(self._start(), [])

    def test_waits_for_a_store_wide_run_that_covers_it(self):
        # Vevor has its own Scheduled Update times, but no own Auto Scraping times.
        run = self._waiting(self.vevor)
        store_wide = self._running(rs.KIND_SCRAPE)
        self.assertEqual(self._start(), [])
        ScheduledRun.objects.filter(pk=store_wide.pk).update(kind=rs.KIND_UPDATE)
        self.assertEqual(self._start(), [str(run.id)])

    def test_managed_stores_still_run_one_at_a_time(self):
        Store.objects.filter(pk=self.store.pk).update(management_mode='full_store')
        self._running(rs.KIND_UPDATE, vendor=self.amazon)
        self._waiting(self.vevor)
        self.assertEqual(self._start(), [])

    def test_day_with_a_scrape_that_holds_the_store_for_hours(self):
        """Kogan-TFS, December 2026: these runs were skipped after 3 hours, for days."""
        SyncSchedule.objects.filter(pk=self.update.pk).update(run_times=['06:00', '14:00'], timezone='UTC')
        VendorSchedule.objects.filter(store=self.store, vendor=self.v8).update(
            run_times=[f'{h:02d}:00' for h in range(0, 24, 3)], timezone='UTC')
        VendorSchedule.objects.filter(store=self.store, vendor=self.vevor).update(run_times=['09:00', '15:00'], timezone='UTC')
        VendorSchedule.objects.filter(store=self.store, vendor=self.costway).update(run_times=['09:30', '15:30'], timezone='UTC')
        start = datetime(2026, 12, 28, 5, 58, tzinfo=dt_timezone.utc)
        clock = {'now': start}
        scrape_ends = []

        def enqueue(run_id):
            run = ScheduledRun.objects.get(pk=run_id)
            if run.vendor_id is None:  # the other vendors: the run gives up, its scrape goes on for 7 hours
                self._scrape_row()
                scrape_ends.append(clock['now'] + timedelta(hours=7))
            ScheduledRun.objects.filter(pk=run_id).update(status='success', finished_at=clock['now'])

        with patch('django.utils.timezone.now', lambda: clock['now']):
            while clock['now'] < start + timedelta(hours=14):
                if scrape_ends and clock['now'] >= scrape_ends[-1]:
                    StoreCatalogCeleryScrapeState.objects.filter(store=self.store).delete()
                rs.check_due(rs.KIND_UPDATE, clock['now'])
                rs.start_waiting_runs(clock['now'], enqueue=enqueue)
                clock['now'] += timedelta(minutes=4)

        self.assertTrue(scrape_ends)
        for vendor, times in ((self.vevor, 2), (self.costway, 2), (self.v8, 5)):
            with self.subTest(vendor=vendor.code):
                runs = ScheduledRun.objects.filter(store=self.store, vendor=vendor)
                self.assertEqual([r.status for r in runs], ['success'] * times)
                self.assertTrue(all(r.started_at - r.slot_at < timedelta(minutes=15) for r in runs))


class FileRunExecuteTests(FileBase):
    def _execute(self, vendor, **patches):
        run = self._running(rs.KIND_UPDATE, vendor=vendor)
        with patch('sync.tasks._run_browser_scrape_for_scheduled_update') as browser, \
                patch('sync.tasks._execute_store_push_listings_only', return_value={'pushed': 1}) as push:
            result = rs.execute_run(str(run.id))
        browser.assert_not_called()
        run.refresh_from_db()
        return run, result, push

    def test_v8_run_reads_its_file_and_leaves_other_vendors_alone(self):
        other = self._mapping('e1', 'pending', self.amazon)
        hit, miss = self._mapping('v1', 'synced', self.v8), self._mapping('v2', 'synced', self.v8)
        for pm, vendor_id in ((hit, 'C002-box'), (miss, 'gone')):
            type(pm.product).objects.filter(pk=pm.product_id).update(inventory_vendor_id=vendor_id)
        ProductMapping.objects.filter(pk=miss.pk).update(store_price=9, store_stock=4)
        file_map = build_v8_stock_map_from_rows([['SKU', 'Inventory', 'AU Price'], ['C002-box', 52, 41.39]])
        with patch('stores.v8.load_store_v8', return_value=(file_map, self.v8.id)), \
                patch('catalog.marketplace_push.push_product_mapping_to_marketplace') as row_push:
            run, result, push = self._execute(self.v8)
        for pm in (other, hit, miss):
            pm.refresh_from_db()
        self.assertEqual((hit.sync_status, hit.store_stock), ('scraped', 52))
        self.assertEqual((miss.sync_status, miss.store_stock), ('failed', 0))
        self.assertEqual(other.sync_status, 'pending')
        row_push.assert_not_called()  # sent once at the end instead
        self.assertEqual(push.call_args.kwargs['vendor_id'], self.v8.id)
        self.assertEqual((result['push'], result['failed_after']), ('done', [1]))
        self.assertEqual(run.summary['phase'], 'done')

    def test_vevor_and_costway_read_only_their_own_feed(self):
        self._mapping('x1', 'synced', self.vevor)
        self._mapping('c1', 'synced', self.costway)
        with patch('catalog.tasks.run_vevor_au_ingest', return_value={'status': 'ok'}) as vevor, \
                patch('catalog.tasks.invoke_costway_au_ingest', return_value={'status': 'ok'}) as costway:
            self._execute(self.vevor)
            self.assertEqual((vevor.call_count, costway.call_count), (1, 0))
            self._execute(self.costway)
            self.assertEqual((vevor.call_count, costway.call_count), (1, 1))

    def test_a_feed_that_fails_is_logged(self):
        self._mapping('c1', 'synced', self.costway)
        with patch('catalog.tasks.invoke_costway_au_ingest', side_effect=TimeoutError()):
            run, _result, _push = self._execute(self.costway)
        self.assertNotEqual(run.status, 'failed')
        warn = CatalogActivityLog.objects.get(store=self.store, action_type='scheduled_run_warning')
        self.assertIn('Costway AU feed refresh did not finish (TimeoutError)', warn.message)

    def test_the_other_run_skips_a_feed_that_is_being_read(self):
        self._running(rs.KIND_UPDATE, vendor=self.vevor)
        self._mapping('x1', 'pending', self.vevor)
        self._mapping('c1', 'pending', self.costway)
        with patch('catalog.tasks.run_vevor_au_ingest') as vevor, \
                patch('catalog.tasks.invoke_costway_au_ingest', return_value={'status': 'ok'}) as costway, \
                patch('sync.tasks._run_browser_scrape_for_scheduled_update', return_value={}):
            rs._catalog_scrape_pass(self.store, 'scheduled_update', lambda force=False: None)
        vevor.assert_not_called()
        costway.assert_called_once()


class PushLockTests(FileBase):
    def _take(self, on_sleep):
        beats = []
        with patch.object(rs.time, 'sleep', side_effect=on_sleep) as sleep:
            got = rs._take_push_lock(str(self.store.id), 'scheduled-run:me', lambda force=False: beats.append(1))
        return got, sleep.call_count, len(beats)

    def _hold(self, owner):
        self.assertTrue(try_acquire_push_listings_lock(str(self.store.id), owner))

    def test_second_run_waits_for_the_first_push(self):
        owner = f'scheduled-run:{self._running(rs.KIND_UPDATE, vendor=self.amazon).id}'
        self._hold(owner)
        polls = []

        def on_sleep(_sec):
            polls.append(1)
            if len(polls) == 3:
                release_push_listings_lock(str(self.store.id), owner)

        self.assertEqual(self._take(on_sleep), (True, 3, 3))

    def test_does_not_wait_for_a_manual_sync_or_a_dead_run(self):
        dead = self._running(heartbeat=timezone.now() - rs.PUSH_STALE - timedelta(hours=1))
        for owner in ('manual-sync-task', f'scheduled-run:{dead.id}'):
            with self.subTest(owner=owner):
                self._hold(owner)
                self.assertEqual(self._take(None), (False, 0, 0))
                release_push_listings_lock(str(self.store.id), owner)

    def test_gives_up_at_the_limit(self):
        self._hold(f'scheduled-run:{self._running(rs.KIND_UPDATE, vendor=self.amazon).id}')
        with patch.object(rs, 'PUSH_LOCK_WAIT_SEC', 0):
            self.assertEqual(self._take(None)[0], False)


class FileRunHoldTests(FileBase):
    def test_a_file_run_holds_only_its_own_rows(self):
        self._running(rs.KIND_UPDATE, vendor=self.vevor)
        self.assertTrue(rs.run_hold_active(self.store.id))
        self.assertTrue(rs.run_hold_active(self.store.id, self.vevor.id))
        self.assertFalse(rs.run_hold_active(self.store.id, self.amazon.id))
        self._running(rs.KIND_UPDATE, vendor=self.costco)  # a browser run holds every row, as before
        self.assertTrue(rs.run_hold_active(self.store.id, self.amazon.id))

    def test_failed_row_of_another_vendor_still_goes_to_stock_zero_at_once(self):
        from catalog.scrape_failure import fail_product_mapping

        self._running(rs.KIND_UPDATE, vendor=self.vevor)
        for vendor, pushes in ((self.amazon, 1), (self.vevor, 0)):
            pm = self._mapping(f'f-{vendor.code}', 'pending', vendor)
            ProductMapping.objects.filter(pk=pm.pk).update(store_price=50, store_stock=7)
            pm.refresh_from_db()
            with self.subTest(vendor=vendor.code), \
                    patch('catalog.marketplace_push.push_product_mapping_to_marketplace', return_value=(True, None)) as push, \
                    patch('sync.tasks._build_store_vendor_pricing_inventory_caches', return_value=({}, None, {}, None)):
                fail_product_mapping(pm, 'scrape_failed', store=self.store)
                self.assertEqual(push.call_count, pushes)
