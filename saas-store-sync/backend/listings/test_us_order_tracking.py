"""Get tracking for US stores: the buying laptop reads it (Amazon US, eBay US), after the orders that wait to be bought."""
import hashlib
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from unittest.mock import patch

import openpyxl
from django.utils import timezone

from catalog.models import IngestToken
from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderTracking
from listings.order_tracking import US_ORDERS_PER_JOB, US_ORDERS_PER_SCHEDULE, due_checks, start_tracking, tracking_payload
from listings.tasks import queue_order_tracking
from marketplace.models import Marketplace
from rest_framework.test import APIClient
from stores.models import AutoOrderRun, PurchaseAccount, Store

from .test_order_tracking import NEXT, TRACKING, TrackingTestBase

BUYER = {'kinds': 'run,fetch_orders,purchase,lookup_order,read_product,tracking', 'regions': 'us'}
OLD_BUYER = {'kinds': 'run,fetch_orders,purchase,lookup_order,read_product', 'regions': 'us'}
A1, E1 = '111-2272946-3274202', '25-12345-67890'


def at_time(*when):
    return patch('django.utils.timezone.now', return_value=datetime(*when, tzinfo=dt_timezone.utc))


class UsTrackingTests(TrackingTestBase):
    """``self.laptop`` (from the base) is a plain order bot token, as the AU Tracking Bot has."""

    def setUp(self):
        super().setUp()
        self.au = self.store
        self.reverb = Marketplace.objects.get_or_create(code='reverb', defaults={'name': 'Reverb'})[0]
        self.store = self.amh = self.us_store('AMH')
        self.ssl = self.us_store('SSL', auto_buy_vendor='ebay')
        self.amazon = PurchaseAccount.objects.create(user=self.user, name='AMH Amazon', vendor='amazon', region='USA')
        PurchaseAccount.objects.create(user=self.user, name='SSL eBay', vendor='ebay', region='USA')

    def us_store(self, name, **kw):
        return Store.objects.create(**{**dict(user=self.user, name=name, region='USA', api_token='t',
                                              marketplace=self.reverb, auto_buy_vendor='amazon'), **kw})

    def buying_laptop(self, label='Laptop2 buying laptop', stores=()):
        raw = f'{label}-' + 'q' * 30
        IngestToken.objects.create(label=label, token_hash=hashlib.sha256(raw.encode()).hexdigest(), token_prefix=raw[:8],
                                   scopes=['order-bot', 'order-buy'], created_by=self.user, stores=list(stores))
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f'Bearer {raw}')
        return c

    def of(self, store, *args, **kw):
        self.store = store
        return self.purchased(*args, **kw)

    def button(self, store, path='get-tracking/', **data):
        self.store = store
        return self.c.post(self.url(path), data, format='json')

    def lights(self, store):
        return self.c.get(f'/api/v1/stores/{store.id}/orders/fetch-file/').data['bots']

    # ------------------------------------------------------------ who reads it

    def test_the_laptop_that_bought_it_reads_it(self):
        mine, other = self.buying_laptop(stores=['AMH']), self.buying_laptop('US buying laptop')
        order = self.of(self.amh, 'R1', A1)
        res = self.button(self.amh)
        self.assertEqual(res.status_code, 202, res.data)
        self.assertIn("the store's buying laptop", res.data['message'])
        for laptop, asks in ((self.laptop, TRACKING), (self.laptop, {'kinds': 'tracking', 'regions': 'us'}), (other, BUYER),
                             (mine, OLD_BUYER)):
            self.assertIsNone(laptop.get(NEXT, asks).data['job_id'])
        self.laptop = mine
        job = mine.get(NEXT, BUYER).data
        self.assertEqual((job['kind'], job['region'], job['account'], job['store_name'], job['place']),
                         ('tracking', 'us', 'AMH Amazon', 'AMH', False))
        self.complete(job, [{'order_ref': order.id, 'vendor_order_number': A1, 'status': 'found',
                             'tracking_number': '1Z999AA10123456784', 'carrier': 'UPS', 'name_ok': 'yes'}])
        tracking = order.trackings.get()
        self.assertEqual((tracking.tracking_number, tracking.carrier), ('1Z999AA10123456784', 'UPS'))
        self.assertEqual(self.check(order).tracking_status, 'found')

    def read(self, order, *rows, at='2026-12-31T14:00:00+00:00'):
        """Get tracking on one order; ``rows``: what the laptop sends back. Returns the tracking part of the page."""
        self.assertEqual(self.button(self.amh, f'{order.id}/get-tracking/').status_code, 202)
        job = self.laptop.get(NEXT, BUYER).data
        self.complete(job, [{'order_ref': order.id, 'vendor_order_number': A1, 'read_at': at, **r} for r in rows])
        return tracking_payload(MarketplaceOrder.objects.get(id=order.id), self.check(order))

    def test_the_arrival_day_is_saved_with_the_number(self):
        self.laptop = self.buying_laptop(stores=['AMH'])
        order = self.of(self.amh, 'R1', A1)
        with at_time(2026, 12, 31, 14, 5):      # a Thursday
            page = self.read(order, {'status': 'not_shipped', 'arrival': 'Arriving Monday'})
            self.assertEqual((page['status'], page['current']), ('not_shipped', []))
            self.assertEqual({k: page['arrival'][k] for k in ('text', 'first', 'last', 'delivered', 'passed')}, {
                'text': 'Arriving Monday', 'first': '2027-01-04', 'last': '2027-01-04', 'delivered': False, 'passed': False})
            ups = {'status': 'found', 'tracking_number': '1Z999AA10123456784', 'carrier': 'UPS'}
            page = self.read(order, {**ups, 'arrival': 'Arrives by Mon, Jan 4 8:00pm'})
            self.assertIsNone(page['arrival'])      # it has its number now
            self.assertEqual(page['current'][0]['arrival']['first'], '2027-01-04')
            self.assertEqual(self.read(order, ups)['current'][0]['arrival']['first'], '2027-01-04')     # no day on the page
        with at_time(2027, 1, 5, 15, 0):
            self.assertTrue(tracking_payload(order, self.check(order))['current'][0]['arrival']['passed'])
            page = self.read(order, {**ups, 'arrival': 'Delivered yesterday'}, at='2027-01-05T14:59:00+00:00')
            arrival = page['current'][0]['arrival']
            self.assertEqual((arrival['first'], arrival['delivered'], arrival['passed']), ('2027-01-04', True, False))
        self.assertEqual(order.trackings.count(), 1)

    def test_the_arrival_day_goes_to_the_number_the_user_entered_when_it_is_the_same(self):
        self.laptop = self.buying_laptop(stores=['AMH'])
        order = self.of(self.amh, 'R1', A1)
        OrderTracking.objects.create(order=order, tracking_number='1z999aa10123456784', source=OrderTracking.Source.USER)
        OrderTracking.objects.create(order=order, tracking_number='MINE', source=OrderTracking.Source.USER)
        with at_time(2026, 12, 31, 14, 5):
            page = self.read(order, {'status': 'found', 'tracking_number': '1Z999AA10123456784', 'arrival': 'Arriving tomorrow'},
                             {'status': 'not_shipped', 'arrival': 'Arriving Jan 5 - 8'})
        self.assertEqual([(t['arrival'] or {}).get('first') for t in page['current']], ['2027-01-01', None])
        self.assertEqual((page['status'], page['arrival']['first'], page['arrival']['last']), ('partly', '2027-01-05', '2027-01-08'))

    def test_a_laptop_that_sends_no_arrival_day_works_as_before(self):
        self.laptop = self.buying_laptop(stores=['AMH'])
        page = self.read(self.of(self.amh, 'R1', A1), {'status': 'found', 'tracking_number': 'N1'}, at='')
        self.assertEqual((page['current'][0]['tracking_number'], page['current'][0]['arrival'], page['arrival']), ('N1', None, None))

    def test_the_first_laptop_reads_the_stores_no_other_laptop_has(self):
        first = self.buying_laptop('US buying laptop')
        self.buying_laptop(stores=['AMH'])
        self.of(self.amh, 'R1', A1)
        self.of(self.ssl, 'E1', E1, vendor='ebay')
        for store in (self.amh, self.ssl):
            self.assertEqual(len(start_tracking(store)), 1)
        job = first.get(NEXT, BUYER).data
        self.assertEqual((job['store_name'], job['account']), ('SSL', 'SSL eBay'))
        self.assertIsNone(first.get(NEXT, BUYER).data['job_id'])

    def test_au_tracking_stays_with_the_tracking_bot(self):
        laptop = self.buying_laptop()
        self.of(self.au, 'K1')
        self.assertEqual(len(start_tracking(self.au)), 1)
        self.assertIsNone(laptop.get(NEXT, BUYER).data['job_id'])
        job = self.laptop.get(NEXT, TRACKING).data
        self.assertEqual((job['kind'], job['region']), ('tracking', 'au'))

    # ------------------------------------------------------------ orders to buy go first

    def test_an_order_to_buy_never_waits_for_tracking_jobs(self):
        laptop = self.buying_laptop(stores=['AMH'])
        for i in range(US_ORDERS_PER_JOB + 2):
            self.of(self.amh, f'R{i}', f'111-2272946-{1000000 + i}')
        runs = start_tracking(self.amh)
        sizes = [openpyxl.load_workbook(f'{r.run_dir}/orders.xlsx').active.max_row - 1 for r in runs]
        self.assertEqual(sizes, [US_ORDERS_PER_JOB, 2])
        self.assertEqual(laptop.get(NEXT, BUYER).data['kind'], 'tracking')
        AutoOrderRun.objects.create(store=self.amh, user=self.user, account_name='AMH Amazon', vendor='amazon', place=True,
                                    marketplace='reverb', kind=AutoOrderRun.Kind.PURCHASE, status=AutoOrderRun.Status.PENDING)
        self.assertEqual([laptop.get(NEXT, BUYER).data.get('kind') for _ in range(3)], ['purchase', 'tracking', None])

    def test_the_jobs_of_one_click_are_shown_as_one(self):
        self.laptop = self.buying_laptop(stores=['AMH'])
        orders = [self.of(self.amh, f'R{i}', f'111-2272946-{1000000 + i}') for i in range(US_ORDERS_PER_JOB + 2)]
        start_tracking(self.amh)

        def line():
            run = self.c.get(self.url('fetch-file/')).data['tracking_run']
            return run['status'], run['left'], run['orders'], run['found']
        self.assertEqual(line(), ('pending', 2, 12, 0))
        for left, end in ((1, 'pending'), (0, 'finished')):
            job = self.laptop.get(NEXT, BUYER).data
            self.assertEqual(line()[0], 'running')
            refs = OrderPurchaseCheck.objects.filter(tracking_run_id=job['job_id']).values_list('order_id', flat=True)
            self.complete(job, [{'order_ref': ref, 'status': 'found', 'tracking_number': f'9400{ref}'} for ref in refs])
            self.assertEqual(line()[:3], (end, left, 12))
        self.assertEqual(line(), ('finished', 0, 12, len(orders)))

    # ------------------------------------------------------------ the schedule

    def test_the_schedule_looks_at_an_order_twice_a_day(self):
        self.of(self.amh, 'NEW', A1, days_ago=0.1)
        looked = self.of(self.amh, 'LOOKED', '111-2272946-3274203')
        later = self.of(self.amh, 'LATER', '111-2272946-3274204')
        now = timezone.now()
        for order, hours in ((looked, 3), (later, 13)):
            OrderPurchaseCheck.objects.filter(order=order).update(tracking_status='not_shipped',
                                                                  tracking_checked_at=now - timedelta(hours=hours))
        self.assertEqual([c.order_id for c in due_checks(self.amh, auto=True)], [later.id])
        self.assertEqual(len(due_checks(self.amh)), 3)      # the button takes all of them

    def test_the_schedule_takes_the_longest_waiting_orders_a_few_at_a_time(self):
        self.buying_laptop(stores=['AMH'])
        orders = [self.of(self.amh, f'R{i}', f'111-2272946-{1000000 + i}', days_ago=i + 1) for i in range(US_ORDERS_PER_SCHEDULE + 4)]
        self.assertEqual({c.order_id for c in due_checks(self.amh, auto=True)}, {o.id for o in orders[4:]})
        self.assertEqual(len(start_tracking(self.amh, auto=True)), 2)
        self.assertEqual(len(due_checks(self.amh)), 4)

    def test_the_schedule_makes_no_jobs_without_a_buying_laptop(self):
        self.of(self.amh, 'R1', A1)
        self.assertEqual(queue_order_tracking(), 0)
        self.buying_laptop(stores=['SSL'])
        self.assertEqual(queue_order_tracking(), 0)         # that one buys for SSL only
        self.buying_laptop('US buying laptop')
        self.assertEqual(queue_order_tracking(), 1)
        self.assertEqual(queue_order_tracking(), 0)         # one is waiting already

    # ------------------------------------------------------------ Orders page

    def test_the_light_is_the_buying_laptop(self):
        laptop = self.buying_laptop(stores=['AMH'])
        self.laptop.get(NEXT, TRACKING)                     # the AU Tracking Bot asks for every country
        self.assertFalse(self.lights(self.amh)['tracking']['online'])
        self.assertTrue(self.lights(self.au)['tracking']['online'])
        laptop.get(NEXT, OLD_BUYER)                         # its bot cannot read tracking yet
        self.assertEqual([self.lights(self.amh)[k]['online'] for k in ('order', 'tracking')], [True, False])
        laptop.get(NEXT, BUYER)
        light = self.lights(self.amh)['tracking']
        self.assertEqual((light['online'], light['laptop']), (True, 'Laptop2 buying laptop'))
        self.assertFalse(self.lights(self.ssl)['tracking']['online'])

    def test_a_laptop_that_reads_tracking_is_not_shown_offline(self):
        laptop = self.buying_laptop(stores=['AMH'])
        self.of(self.amh, 'R1', A1)
        run, = start_tracking(self.amh)
        laptop.get(NEXT, BUYER)
        back = timedelta(minutes=9)
        for t in IngestToken.objects.filter(label='Laptop2 buying laptop'):
            for poll in t.last_poll.values():
                poll['at'] = (timezone.datetime.fromisoformat(poll['at']) - back).isoformat()
                poll['seen'] = {k: (timezone.datetime.fromisoformat(v) - back).isoformat() for k, v in poll['seen'].items()}
            t.save()
        AutoOrderRun.objects.filter(pk=run.pk).update(claimed_at=timezone.now() - back, last_seen_at=timezone.now())
        self.assertEqual([self.lights(self.amh)[k]['online'] for k in ('order', 'tracking')], [True, True])

    def test_texts_name_the_us_shops_and_reverb_can_be_uploaded_to(self):
        res = self.button(self.amh)
        self.assertIn('Amazon and eBay', res.data['message'])
        self.assertNotIn('AU', res.data['message'])
        order = self.of(self.amh, 'R1', A1)
        res = self.button(self.amh, f'{order.id}/get-tracking/')
        self.assertEqual(res.status_code, 202, res.data)
        self.assertIn('That laptop is not online', res.data['message'])
        res = self.button(self.amh, f'{order.id}/get-tracking/')
        self.assertEqual(res.status_code, 409)
        tracking = self.c.get(self.url()).data['orders'][0]['tracking']
        self.assertEqual((tracking['upload_to'], tracking['run_state']), ('Reverb', 'waiting'))
