"""A fresh start: take every order of a US store out of the app (``manage.py remove_us_orders``).

The orders are detached from their store, like those of a deleted store (``order_retention``): they are gone from every page
at once, can be linked back from the store wizard's Auto Purchasing step for some days, and are then deleted for good.

Of the orders that were bought, or may be paid, only the numbers stay (``RemovedBoughtOrder``). Such an order can still be
open on the marketplace, and a Fetch brings it back as a new one. It then carries a warning: Process all and the schedule
leave it out, and only its own Process button buys it again.

``--not-open`` takes out only the orders that do not wait for shipment and that nobody worked on here
(``not_open_orders``): a store that is connected to Reverb directly got its shipped and refunded orders of 90 days too.
"""
from __future__ import annotations

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone


class RemoveOrdersError(Exception):
    """Nothing was removed; the text says why."""


def us_stores():
    from stores.models import Store

    from .models import MarketplaceOrder

    return (Store.objects.filter(Exists(MarketplaceOrder.objects.filter(store=OuterRef('pk'))), region='USA', user__isnull=False)
            .select_related('user', 'marketplace').order_by('user__email', 'name'))


def was_bought(order) -> bool:
    """Bought by the bot or by hand, in part too, or stopped at a moment it may have been paid.

    An order that only waits for the laptop is not bought: its job is cancelled with the removal."""
    from .auto_purchase_jobs import may_be_paid
    from .models import PurchaseStatus

    if order.tracked:
        return True
    check = getattr(order, 'purchase_check', None)
    if check is None:
        return False
    return (check.purchase_status in (PurchaseStatus.PURCHASING, PurchaseStatus.PURCHASED)
            or bool((check.vendor_order_number or '').strip()) or may_be_paid(check)
            or any(isinstance(ln, dict) and ln.get('vendor_order_number') for ln in check.lines_json or []))


def bought_keys(store) -> set:
    from .models import MarketplaceOrder, OrderTracking

    orders = (MarketplaceOrder.objects.filter(store=store).select_related('purchase_check')
              .annotate(tracked=Exists(OrderTracking.objects.filter(order=OuterRef('pk'))))
              .only('id', 'external_order_key', 'purchase_check__purchase_status', 'purchase_check__vendor_order_number',
                    'purchase_check__purchase_error', 'purchase_check__lines_json', 'purchase_check__order_id'))
    return {o.external_order_key for o in orders.iterator(chunk_size=500) if o.external_order_key and was_bought(o)}


def remove_orders(stores) -> dict:
    """Remove every order of these stores, all of them or none. Returns {store id: (removed, bought numbers kept)}."""
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    from .models import MarketplaceOrder, OrderPurchaseCheck, OrderTracking, PurchaseStatus, RemovedBoughtOrder, TrackingStatus
    from .order_retention import detach_store_orders

    now, done = timezone.now(), {}
    with transaction.atomic():
        jobs = AutoOrderRun.objects.filter(store__in=stores)
        # Waiting jobs first: a laptop that asks for one now finds it cancelled.
        jobs.filter(status=AutoOrderRun.Status.PENDING).update(
            status=AutoOrderRun.Status.CANCELLED, finished_at=now, message='Cancelled: the orders of the store were removed.')
        busy = [f'{r.store.name} ({r.get_kind_display()})' for r in jobs.filter(status__in=ACTIVE).select_related('store')]
        if busy:
            raise RemoveOrdersError(f'A laptop is working on: {", ".join(sorted(set(busy)))}. Nothing was removed. '
                                    'Wait until it is done, or stop it on the Orders page, then try again.')
        for store in stores:
            keys = bought_keys(store)
            RemovedBoughtOrder.objects.bulk_create(
                [RemovedBoughtOrder(store=store, order_key=k) for k in sorted(keys)], ignore_conflicts=True, batch_size=500)
            MarketplaceOrder.objects.filter(store=store).update(user_id=store.user_id)  # the owner can link them back
            checks = OrderPurchaseCheck.objects.filter(order__store=store)
            checks.filter(purchase_status=PurchaseStatus.QUEUED).update(purchase_status='', purchase_run_id=None)
            checks.filter(tracking_status=TrackingStatus.QUEUED).update(tracking_status='', tracking_run_id=None)
            OrderTracking.objects.filter(order__store=store, upload_status='queued').update(upload_status='', upload_run_id=None)
            checks.update(store=None)
            n = detach_store_orders(store, f'{store.name[:200]} (removed {now:%d/%m/%Y})')
            MarketplaceOrder.objects.filter(store=store).update(store=None)
            done[store.id] = (n, len(keys))
    return done


def not_open_orders(store) -> dict:
    """{order id: its status in words} of the orders that do not wait for shipment: shipped, cancelled, refunded, not paid.

    Only Reverb and Etsy, whose Fetch does not bring them back. An order that was bought, sent to buy, tracked or shipped with
    this app stays, and so does an old order that was uploaded for the record."""
    from stores.credentials import marketplace_kind

    from .models import PURCHASE_LOCKED, MarketplaceOrder, OrderShipment, OrderStatus, OrderTracking
    from .order_file_import import is_waiting_for_payment

    if marketplace_kind(store.marketplace) not in ('reverb', 'etsy'):
        return {}
    words = {OrderStatus.SENT: 'shipped', OrderStatus.SHIPPING_COMPLETE: 'shipped', OrderStatus.CANCELLED: 'cancelled',
             OrderStatus.REFUNDED: 'refunded', OrderStatus.NEW: 'not paid'}
    orders = (MarketplaceOrder.objects.filter(store=store, is_history=False, status__in=list(words), vendor_pos__isnull=True)
              .exclude(Exists(OrderShipment.objects.filter(order=OuterRef('pk'))))
              .select_related('purchase_check').annotate(tracked=Exists(OrderTracking.objects.filter(order=OuterRef('pk')))))
    return {
        o.id: words[o.status] for o in orders.iterator(chunk_size=500)
        if not was_bought(o) and not is_waiting_for_payment(o)
        and getattr(getattr(o, 'purchase_check', None), 'purchase_status', '') not in PURCHASE_LOCKED
    }


def remove_not_open(found: dict) -> int:
    """Remove these orders (``{store: not_open_orders(store)}``), all of them or none. They can be linked back for some days."""
    from .models import MarketplaceOrder, OrderPurchaseCheck
    from .order_retention import detach_store_orders

    n = 0
    with transaction.atomic():
        for store, ids in found.items():
            ids = list(ids)
            MarketplaceOrder.objects.filter(store=store, id__in=ids).update(user_id=store.user_id)
            n += detach_store_orders(store, f'{store.name[:180]} (not open, removed {timezone.now():%d/%m/%Y})', ids)
            OrderPurchaseCheck.objects.filter(order_id__in=ids).update(store=None)
            MarketplaceOrder.objects.filter(store=store, id__in=ids).update(store=None)
    return n


BOUGHT_BEFORE = 'Bought before the orders were removed.'


def is_bought_before(check) -> bool:
    from .models import PurchaseStatus

    return check.purchase_status == PurchaseStatus.FAILED and (check.purchase_error or '').startswith(BOUGHT_BEFORE)


def warn_bought_before(order) -> None:
    """Put the warning on an order that came in again. ``may_be_paid`` knows it by its words."""
    from .models import PURCHASE_LOCKED, OrderPurchaseCheck, PurchaseCheckStatus, PurchaseStatus

    check, _ = OrderPurchaseCheck.objects.get_or_create(
        order=order, defaults={'store': order.store, 'status': PurchaseCheckStatus.BLOCKED})
    if check.purchase_status not in PURCHASE_LOCKED:
        check.purchase_status = PurchaseStatus.FAILED
        check.purchase_error = f'{BOUGHT_BEFORE} Check the vendor account before you click Process: it would be bought twice.'
        check.save(update_fields=['purchase_status', 'purchase_error', 'updated_at'])


def removed_bought_keys(store):
    """Numbers of the removed orders that were bought, the newest order numbers first."""
    from .models import RemovedBoughtOrder

    return RemovedBoughtOrder.objects.filter(store=store).order_by('-order_key').values_list('order_key', flat=True)
