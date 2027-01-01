"""The four statuses of a US order (``us_order_status``), and a tracking number the user put on the marketplace already."""
from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from listings.models import MarketplaceOrder, OrderPurchaseCheck, OrderTracking
from listings.us_order_status import has_us_statuses, us_status
from marketplace.models import Marketplace
from stores.models import Store

BOUGHT = {'status': 'buyable', 'purchase_status': 'purchased', 'vendor_order_number': '111-1'}


@override_settings(DEBUG=True, ENCRYPTION_KEY=Fernet.generate_key().decode())
class UsOrderStatusTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username='us', email='us@example.com', password='pass12345')
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        etsy = Marketplace.objects.get_or_create(code='etsy', defaults={'name': 'Etsy'})[0]
        self.store = Store.objects.create(user=self.user, name='WMS-ETSY', region='USA', api_token='t', marketplace=etsy,
                                          auto_buy_vendor='amazon')
        self.n = 0

    def order(self, check=None, uploads=(), **fields):
        self.n += 1
        order = MarketplaceOrder.objects.create(store=self.store, user=self.user, external_order_key=str(self.n),
                                                invoice_number=str(self.n), **{'status': 'paid', **fields})
        if check is not None:
            OrderPurchaseCheck.objects.create(order=order, store=self.store, **{'status': 'buyable', **check})
        for i, status in enumerate(uploads):
            OrderTracking.objects.create(order=order, tracking_number=f'94{self.n}{i}', carrier='USPS', upload_status=status)
        return order

    def status(self, order):
        order = MarketplaceOrder.objects.select_related('purchase_check').get(pk=order.pk)
        return us_status(order, getattr(order, 'purchase_check', None))

    def test_which_status_an_order_has(self):
        for want, order in (
            ('ready', self.order({})), ('ready', self.order({'status': 'checking'})),
            ('ready', self.order({'purchase_status': 'queued'})), ('ready', self.order({'purchase_status': 'purchasing'})),
            ('attention', self.order({'status': 'blocked', 'reasons': ['Not mapped: X']})),
            ('attention', self.order({'purchase_status': 'failed'})), ('attention', self.order()),
            ('purchased', self.order(BOUGHT)), ('purchased', self.order(BOUGHT, [''])),
            ('purchased', self.order(BOUGHT, ['queued'])),
            ('completed', self.order(BOUGHT, ['manual'])), ('completed', self.order(BOUGHT, ['verified'])),
            ('completed', self.order(BOUGHT, ['failed', 'already'])), ('completed', self.order(status='shipping_complete')),
            ('attention', self.order(BOUGHT, ['failed'])), ('attention', self.order(BOUGHT, ['not_verified'])),
            ('attention', self.order({**BOUGHT, 'tracking_status': 'cancelled'})),
            ('', self.order({}, status='cancelled')), ('', self.order(BOUGHT, ['verified'], status='refunded')),
            ('', self.order({}, is_history=True)),
            ('', self.order(status='new', raw_response_json={'source': 'order_file'})),
        ):
            with self.subTest(want=want, order=order.invoice_number):
                self.assertEqual(self.status(order), want)

    def test_a_number_that_was_replaced_does_not_count(self):
        order = self.order(BOUGHT, ['verified'])
        OrderTracking.objects.filter(order=order).update(replaced_at=timezone.now())
        self.assertEqual(self.status(order), 'purchased')

    def test_only_us_stores_that_buy_by_themselves(self):
        self.assertTrue(has_us_statuses(self.store))
        for fields in ({'region': 'AU', 'auto_buy_vendor': 'amazon_au'}, {'region': 'USA', 'auto_buy_vendor': ''}):
            self.assertFalse(has_us_statuses(Store(**fields)))

    def test_mark_uploaded_completes_the_order_and_undo_takes_it_back(self):
        order = self.order(BOUGHT)
        t = OrderTracking.objects.create(order=order, tracking_number='TBA316654872000', carrier='Amazon')
        url = f'/api/v1/stores/{self.store.id}/orders/{order.id}/mark-uploaded/'
        self.assertEqual(self.status(order), 'purchased')
        res = self.c.post(url, {'tracking_id': str(t.id)}, format='json')
        self.assertEqual((res.status_code, res.data['tracking']['current'][0]['upload_status']), (200, 'manual'), res.data)
        self.assertEqual(self.status(order), 'completed')
        self.assertEqual(self.c.delete(f'{url}?tracking_id={t.id}').status_code, 200)
        self.assertEqual(self.status(order), 'purchased')

    def test_a_typed_number_that_is_on_the_marketplace_already(self):
        order = self.order(BOUGHT)
        url = f'/api/v1/stores/{self.store.id}/orders/{order.id}/tracking/'
        res = self.c.post(url, {'tracking_number': '94001', 'carrier': 'USPS'}, format='json')
        self.assertEqual((res.status_code, self.status(order)), (200, 'purchased'), res.data)
        old = res.data['tracking']['current'][0]['id']
        res = self.c.post(url, {'tracking_number': '94002', 'carrier': 'USPS', 'tracking_id': old, 'uploaded': True}, format='json')
        self.assertEqual((res.status_code, self.status(order)), (200, 'completed'), res.data)
        self.assertEqual(res.data['message'], f'Tracking 94002 replaced and marked as uploaded for {order.invoice_number}.')
        self.assertEqual([(r['tracking_number'], r['upload_status']) for r in res.data['tracking']['current']], [('94002', 'manual')])
