"""Tracking Bot: the worker laptop reads the vendor's tracking number of purchased orders.

A ``tracking`` job (``stores.AutoOrderRun``) carries an orders file with one row per purchased order
(our order id, the vendor order number, the customer's name). The Tracking Bot on the laptop opens each
order in the purchase account's Chrome profile, clicks Track package and reads the tracking ID and carrier.
Its result file comes back through the order-bot ingest endpoints and is saved as ``OrderTracking`` rows. US: with the day
the package arrives or was delivered (tracking_arrival.py), also for an order that has not shipped yet.
AU stores: the Tracking Bot's own laptop. US stores (Amazon, eBay): the buying laptop of the store, in the browser the
order was bought in, a few orders at a time so an order that has to be bought never waits long.

* Every few hours (Celery beat) and from the Get tracking buttons on the Orders page.
* Only orders bought in the last ``TRACKING_DAYS`` days, with a real vendor order number and no tracking
  the user entered; an order whose packages all have tracking is not checked again by the schedule.
* A number the user typed (Replace) is never changed by the bot.

Upload to the marketplace (Kogan, Big W / MyDeal, Reverb and Etsy stores) happens only when the user asks: **Upload tracking** at
the top of the Orders page shows what is ready (and what is not, and why), then queues one ``upload_tracking`` job
for all of them; the **Upload** button next to a number does the same for that number alone. Tracking jobs only
read. The courier comes from the courier mapping file, or the one the user saved for the carrier
(tracking_couriers); a carrier with no courier is not uploaded. Amazon's own TBA numbers are never uploaded. The outcome is kept on the ``OrderTracking`` row
(``upload_status``); the bot uploads the number and searches the order again to check it.
Kogan and Big W: the Tracking Bot. Reverb and Etsy (US): the store's own fetch laptop, which is signed in to the shop.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta
from pathlib import Path

import openpyxl
from django.db import transaction
from django.utils import timezone

from .auto_purchase_jobs import AutoPurchaseError, _bot, _new_run, purchase_account_for
from .tracking_arrival import arrival_payload, read_arrival
from .tracking_couriers import (NOT_ON, carrier_on, is_tba, names_differ, no_courier_reason,
                               upload_couriers)

logger = logging.getLogger(__name__)

# Purchase-account vendors the Tracking Bot can read: Amazon AU (Track package), Costway AU (shipments page) and
# eBay AU (My eBay > Purchases > Track package). US buying laptops: Amazon and eBay.
TRACKING_VENDORS = ('amazon_au', 'costway_au', 'ebay_au', 'amazon', 'ebay')
TRACKING_FROM = {'AU': 'Amazon AU, Costway AU and eBay AU', 'USA': 'Amazon and eBay'}
TRACKING_DAYS = 30
US_ORDERS_PER_JOB = 10
# The schedule looks at a US order twice a day at most, and at this many of a store each time (every 3 hours): every look
# opens pages in the account that buys.
US_CHECK_EVERY = timedelta(hours=12)
US_ORDERS_PER_SCHEDULE = 20
ORDER_COLUMNS = ['order_ref', 'invoice', 'vendor', 'vendor_order_number', 'customer_name', 'purchased_at']
# Statuses the schedule checks again (found / cancelled orders are left alone).
RECHECK_STATUSES = ('', 'not_shipped', 'partly', 'failed', 'queued')
# Marketplaces a laptop uploads tracking to (bot marketplace code -> name shown).
UPLOAD_MARKETPLACES = {'kogan': 'Kogan', 'bigw': 'Big W', 'reverb': 'Reverb', 'etsy': 'Etsy'}
NO_UPLOAD = 'Upload to the marketplace is for Kogan, Big W, and US Reverb and Etsy stores.'
UPLOAD_COLUMNS = ORDER_COLUMNS + ['tracking_number', 'carrier', 'tracking_id', 'courier']
UPLOAD_DONE = ('verified', 'already', 'manual')


def _customer_name(order) -> str:
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    cust = raw.get('customer') or order.customer_info_json or {}
    name = cust.get('name') if isinstance(cust, dict) else ''
    if not name and isinstance(order.customer_info_json, dict):
        name = order.customer_info_json.get('name') or ''
    edit = (order.edits_json or {}).get('name') if isinstance(order.edits_json, dict) else None
    if isinstance(edit, dict) and edit.get('value'):
        name = edit['value']
    return ' '.join(str(name or '').split())


def order_vendor(check, store) -> str:
    vendors = sorted({ln.get('auto_buy_vendor') for ln in check.lines_json or [] if ln.get('auto_buy_vendor')})
    return vendors[0] if vendors else (store.auto_buy_vendor or '')


def vendor_numbers(check) -> list[str]:
    """The real vendor order numbers of a purchase ("A, B" when several were placed)."""
    raw = (check.vendor_order_number or '').strip()
    if not raw or 'UNREAD' in raw.upper():
        return []
    return [n.strip() for n in re.split(r'[,;\s]+', raw) if n.strip()]


def current_trackings(order):
    from .models import OrderTracking

    return OrderTracking.objects.filter(order=order, replaced_at__isnull=True)


def has_user_tracking(order) -> bool:
    from .models import OrderTracking

    return current_trackings(order).filter(source=OrderTracking.Source.USER).exists()


def active_tracking_run(check):
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    if not check.tracking_run_id:
        return None
    return AutoOrderRun.objects.filter(id=check.tracking_run_id, kind=AutoOrderRun.Kind.TRACKING,
                                       status__in=ACTIVE).first()


def can_get_tracking(check) -> bool:
    """Get tracking is offered for a purchased order with a vendor order number from a supported vendor."""
    from .models import OrderStatus, PurchaseStatus

    if check is None or check.purchase_status != PurchaseStatus.PURCHASED or not vendor_numbers(check):
        return False
    if check.order.is_history:  # complete order uploaded for the record
        return False
    if check.order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        return False
    return order_vendor(check, check.order.store) in TRACKING_VENDORS


def _bought_at(check):
    return check.purchased_at or check.purchase_requested_at or check.updated_at


def due_checks(store, now=None, *, auto=False):
    """Purchased orders of ``store`` that have no tracking yet, or not all of it (see module docstring).
    ``auto``: only the ones the schedule should look at now."""
    from .models import OrderPurchaseCheck, OrderTracking, PurchaseStatus

    now = now or timezone.now()
    since = now - timedelta(days=TRACKING_DAYS)
    qs = (OrderPurchaseCheck.objects.select_related('order', 'order__store')
          .filter(order__store=store, purchase_status=PurchaseStatus.PURCHASED,
                  tracking_status__in=RECHECK_STATUSES)
          .exclude(order__in=OrderTracking.objects.filter(source=OrderTracking.Source.USER,
                                                          replaced_at__isnull=True).values('order')))
    out = []
    for check in qs:
        if not can_get_tracking(check) or _bought_at(check) < since:
            continue
        if active_tracking_run(check) is not None:
            continue
        if auto and store.region == 'USA' and (check.tracking_checked_at or _bought_at(check)) > now - US_CHECK_EVERY:
            continue
        out.append(check)
    if auto and store.region == 'USA':      # the ones nobody looked at for the longest time
        out.sort(key=lambda c: c.tracking_checked_at or _bought_at(c))
        return out[:US_ORDERS_PER_SCHEDULE]
    return out


def selected_tracking_checks(store, order_ids):
    """Get tracking on the selected orders: each purchased order that can get tracking and is not being read."""
    from .models import OrderPurchaseCheck

    out = []
    for check in (OrderPurchaseCheck.objects.select_related('order', 'order__store')
                  .filter(order__store=store, order_id__in=list(order_ids))):
        if can_get_tracking(check) and active_tracking_run(check) is None:
            out.append(check)
    return out


def write_tracking_file(checks, path: Path) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(ORDER_COLUMNS)
    for c in checks:
        bought = _bought_at(c)
        ws.append([str(c.order_id), c.order.invoice_number or c.order.external_order_key or '',
                   order_vendor(c, c.order.store), ', '.join(vendor_numbers(c)), _customer_name(c.order),
                   timezone.localtime(bought).strftime('%Y-%m-%d') if bought else ''])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def _store_tracking_run(store):
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    return AutoOrderRun.objects.filter(store=store, kind=AutoOrderRun.Kind.TRACKING, status__in=ACTIVE).first()


def _has_us_reader(store) -> bool:
    from stores.buying_laptop import tokens, tracking_readers

    return bool(tracking_readers(store, tokens(store.user_id)))


def start_tracking(store, user=None, checks=None, *, auto=False) -> list:
    """Queue Tracking Bot jobs for ``checks`` (default: every due order of the store), one job per purchase
    account (US: per ``US_ORDERS_PER_JOB`` orders). Returns the new runs. ``auto`` (the schedule) does nothing while a
    tracking job of the store is still waiting, so jobs do not pile up while the laptop is off."""
    from .models import TrackingStatus

    us = store.region == 'USA'
    if auto and (_store_tracking_run(store) is not None or (us and not _has_us_reader(store))):
        return []
    checks = due_checks(store, auto=auto) if checks is None else checks
    by_account = {}
    for c in checks:
        vendor = order_vendor(c, store)
        account = purchase_account_for(store, vendor)
        if account is None:
            continue
        by_account.setdefault(account.id, (account, []))[1].append(c)
    marketplace = _bot().bot_marketplace(store) or 'tracking'
    runs, jobs = [], []
    for account, group in by_account.values():
        size = US_ORDERS_PER_JOB if us else len(group)
        jobs += [(account, group[i:i + size]) for i in range(0, len(group), size)]
    for account, group in jobs:
        run = _new_run(store, user or store.user, kind='tracking', marketplace=marketplace,
                       account_name=account.name, vendor=account.vendor)
        run_dir = Path(run.run_dir)
        write_tracking_file(group, run_dir / 'orders.xlsx')
        _bot().write_accounts_file(store.user, run_dir / 'accounts.json')
        run.message = f'{len(group)} order(s) to read tracking for' + (' (schedule)' if auto else '')
        run.save(update_fields=['message'])
        stamp = timezone.localtime().strftime('%d/%m/%Y %H:%M')
        for c in group:
            c.tracking_status = TrackingStatus.QUEUED
            c.tracking_run_id = run.id
            c.tracking_note = f'sent to the laptop {stamp}'
            c.save(update_fields=['tracking_status', 'tracking_run_id', 'tracking_note', 'updated_at'])
        runs.append(run)
        logger.info('Tracking job queued: store %s run %s account %s orders %d', store.id, run.id,
                    account.name, len(group))
    return runs


def start_order_tracking(order, user):
    """Get tracking on one order (also when it already has tracking: a later package may have shipped)."""
    from .models import OrderPurchaseCheck

    check = OrderPurchaseCheck.objects.select_related('order', 'order__store').filter(order=order).first()
    if check is None or not can_get_tracking(check):
        raise AutoPurchaseError(f'Get tracking is for purchased {TRACKING_FROM.get(order.store.region, "")} orders that '
                                'have a vendor order number.', 409)
    if active_tracking_run(check) is not None:
        raise AutoPurchaseError('The laptop is already reading the tracking of this order.', 409)
    runs = start_tracking(order.store, user, [check])
    if not runs:
        raise AutoPurchaseError("No purchase account for this order's vendor on the store's Auto Purchasing step.")
    return runs[0]


# ---- results ---------------------------------------------------------------------------------------------

def _rows_by_order(run) -> dict:
    out = {}
    for r in (run.done_rows or []) + (run.remaining_rows or []):
        ref = str(r.get('order_ref') or '').strip()
        if ref:
            out.setdefault(ref, []).append(r)
    return out


def _add_tracking(order, row, user=None) -> bool:
    """Save a tracking number the bot read unless the order already has it. True when added."""
    from .models import OrderTracking

    number = ' '.join(str(row.get('tracking_number') or '').split())[:255]
    if not number:
        return False
    if current_trackings(order).filter(tracking_number__iexact=number).exists():
        return False
    OrderTracking.objects.create(
        order=order, tracking_number=number, source=OrderTracking.Source.BOT, created_by=user,
        vendor_order_number=str(row.get('vendor_order_number') or '')[:255],
        carrier=' '.join(str(row.get('carrier') or '').split())[:255],
        ship_name=' '.join(str(row.get('ship_name') or '').split())[:255],
    )
    return True


def _save_arrivals(order, rows, check) -> None:
    """The arrival day of each number on the page. The day of what has no number yet is kept on the order (``check``,
    saved by the caller) until its number is there. A page that does not show a day leaves the last one."""
    waiting = None
    for r in rows:
        arrival = read_arrival(order.store, r)
        if arrival is None:
            continue
        number = _number(r.get('tracking_number'))
        if not number:
            waiting = waiting or arrival
            continue
        for t in current_trackings(order):
            if _number(t.tracking_number) == number:
                t.arrival = arrival
                t.save(update_fields=['arrival'])
    if waiting is not None:
        check.tracking_arrival = waiting


def _number(value) -> str:
    return ''.join(str(value or '').split()).upper()


def _set_upload(tracking, row) -> None:
    """Keep the bot's upload outcome for one number (from a result row of the laptop)."""
    tracking.upload_status = str(row.get('upload_status') or '').strip()[:20] or 'failed'
    tracking.upload_note = str(row.get('upload_note') or row.get('error') or '').strip()[:1000]
    tracking.upload_checked_at = timezone.now()
    tracking.save(update_fields=['upload_status', 'upload_note', 'upload_checked_at'])


def apply_tracking_result(run) -> None:
    """Laptop finished a tracking job: save the numbers it read and each order's tracking status."""
    from .models import OrderPurchaseCheck, TrackingStatus

    rows = _rows_by_order(run)
    now = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    tail = ' / '.join((run.stdout or '').strip().splitlines()[-2:])[:200]
    for check in OrderPurchaseCheck.objects.select_related('order').filter(tracking_run_id=run.id):
        order = check.order
        mine = rows.get(str(order.id), [])
        notes = []
        with transaction.atomic():
            if not mine:
                status = TrackingStatus.FAILED
                notes.append(f'the laptop job {run.status}' + (f' ({tail})' if tail else '') +
                             ' before reading this order')
            else:
                statuses = {str(r.get('status') or '').strip() for r in mine}
                found = [r for r in mine if r.get('status') == 'found' and str(r.get('tracking_number') or '').strip()]
                if has_user_tracking(order):
                    notes.append('kept the tracking you entered')
                else:
                    added = sum(_add_tracking(order, r) for r in found)
                    if added:
                        notes.append(f'{added} tracking number(s) read')
                _save_arrivals(order, mine, check)
                # The bot uploaded the numbers it read to the marketplace: keep the outcome on each number.
                for r in found:
                    if not str(r.get('upload_status') or '').strip():
                        continue
                    t = next((x for x in current_trackings(order)
                              if _number(x.tracking_number) == _number(r.get('tracking_number'))), None)
                    if t is not None:
                        _set_upload(t, r)
                if found and 'not_shipped' in statuses:
                    status = TrackingStatus.PARTLY
                elif found:
                    status = TrackingStatus.FOUND
                elif 'not_shipped' in statuses:
                    status = TrackingStatus.NOT_SHIPPED
                elif 'cancelled' in statuses:
                    status = TrackingStatus.CANCELLED
                else:
                    status = TrackingStatus.FAILED
                if status in (TrackingStatus.FOUND, TrackingStatus.CANCELLED):
                    check.tracking_arrival = None       # each number has its own now
                for r in mine:
                    if str(r.get('name_ok') or '').lower() == 'no':
                        notes.append(f"the name on the vendor's tracking page ({r.get('ship_name')}) is not "
                                     f"the customer ({_customer_name(order)})")
                    err = str(r.get('error') or '').strip()
                    if err and err not in notes:
                        notes.append(err)
            check.tracking_status = status
            check.tracking_checked_at = timezone.now()
            check.tracking_note = f'{now}: ' + ('; '.join(dict.fromkeys(notes)) or check.get_tracking_status_display())
            check.save(update_fields=['tracking_status', 'tracking_checked_at', 'tracking_note', 'tracking_arrival', 'updated_at'])


def mark_stale_tracking(run) -> None:
    """A tracking job that never reported back: the orders are checked again on the next schedule."""
    apply_tracking_result(run)


# ---- Upload button: send one tracking number to the marketplace ------------------------------------------

def upload_marketplace(store) -> str:
    """'kogan' / 'bigw' / 'reverb' / 'etsy' when a laptop can upload tracking to this store's marketplace, else ''."""
    from stores.fetch_laptops import marketplace_code

    if store is None:
        return ''
    if by_fetch_laptop(marketplace_code(store)):
        return marketplace_code(store) if store.region == 'USA' else ''
    mp = _bot().bot_marketplace(store) or ''
    return mp if mp in UPLOAD_MARKETPLACES else ''


def by_fetch_laptop(marketplace) -> bool:
    """Uploaded by the store's own fetch laptop, which is signed in to the shop, not by the Tracking Bot."""
    from stores.fetch_laptops import FETCH_LAPTOP_MARKETPLACES

    return marketplace in FETCH_LAPTOP_MARKETPLACES


def upload_worker(store) -> tuple[str, bool]:
    """(which bot uploads for this store, whether it is on now)."""
    from stores import auto_order_bot, fetch_laptops

    if by_fetch_laptop(upload_marketplace(store)):
        return 'fetch laptop', bool((fetch_laptops.status_for(store) or {}).get('online'))
    return 'Tracking Bot', auto_order_bot.tracking_bot_online(store)


def check_upload_laptop(store, marketplace) -> None:
    from stores.fetch_laptops import laptop_for

    if by_fetch_laptop(marketplace) and laptop_for(store) is None:
        label = UPLOAD_MARKETPLACES[marketplace]
        raise AutoPurchaseError(f'No fetch laptop is set up for {store.name}. Click Fetch laptops to set one up, or put the '
                                f'number on {label} yourself and switch on Uploaded.', 409)


def is_vendor_own_number(number) -> bool:
    """Amazon's own delivery numbers (TBA...) are not uploaded to a marketplace."""
    return is_tba(number)


def can_upload(order, tracking) -> bool:
    return bool(upload_marketplace(order.store) and not order.is_history and (order.invoice_number or '').strip()
                and tracking.upload_status != 'manual'
                and tracking.replaced_at is None and tracking.tracking_number
                and not is_vendor_own_number(tracking.tracking_number))


def upload_run(tracking):
    """The upload job this number is in now, or None."""
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    if tracking.upload_status != 'queued' or not tracking.upload_run_id:
        return None
    return AutoOrderRun.objects.filter(id=tracking.upload_run_id, kind=AutoOrderRun.Kind.UPLOAD_TRACKING,
                                       status__in=ACTIVE).only('id', 'status', 'attention').first()


def upload_pending(tracking) -> bool:
    return upload_run(tracking) is not None


def write_upload_file(items, path: Path) -> None:
    """The upload job's file: one row per (order, tracking, courier to pick on the marketplace)."""
    from .models import OrderPurchaseCheck

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(UPLOAD_COLUMNS)
    for order, tracking, courier in items:
        check = OrderPurchaseCheck.objects.filter(order=order).first()
        ws.append([str(order.id), order.invoice_number or order.external_order_key or '',
                   order_vendor(check, order.store) if check else '', tracking.vendor_order_number or '',
                   _customer_name(order), '', tracking.tracking_number, tracking.carrier or '', str(tracking.id),
                   courier])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)


def upload_courier(order, tracking, marketplace) -> tuple[str, str]:
    """(carrier name, courier to pick for it on this marketplace); courier '' when there is none."""
    name = carrier_on(marketplace, tracking.carrier, tracking.tracking_number)
    courier = upload_couriers(order.store.user, marketplace).get(name, '') if name else ''
    return name, courier


def upload_plan(store) -> dict:
    """Upload tracking window: the numbers ready to upload, the ones not uploaded with the reason, and counts.

    One number per order (the marketplace takes one). Not uploaded: Amazon TBA numbers, a carrier with no saved
    courier, a shipping name that is not the customer's, a second number of the same order.
    """
    from .models import MarketplaceOrder

    mp = upload_marketplace(store)
    out = {'marketplace': mp, 'label': UPLOAD_MARKETPLACES.get(mp, ''), 'ready': [], 'skipped': [],
           'already': 0, 'uploading': 0}
    if not mp:
        return out
    couriers = upload_couriers(store.user, mp)
    orders = (MarketplaceOrder.objects.filter(store=store, is_history=False).exclude(invoice_number='')
              .prefetch_related('trackings').order_by('created_at'))
    for order in orders:
        rows = [t for t in order.trackings.all() if t.replaced_at is None and t.tracking_number]
        if not rows:
            continue
        if any(t.upload_status in UPLOAD_DONE for t in rows):
            out['already'] += 1
            continue
        if any(upload_pending(t) for t in rows):
            out['uploading'] += 1
            continue
        picked = None
        customer = _customer_name(order)
        for t in rows:
            name = carrier_on(mp, t.carrier, t.tracking_number)
            item = {'order_id': str(order.id), 'invoice': order.invoice_number, 'customer': customer,
                    'tracking_id': str(t.id), 'tracking_number': t.tracking_number, 'carrier': t.carrier or '',
                    'carrier_name': name, 'courier': couriers.get(name, '') if name else '',
                    'failed_before': t.upload_status in ('failed', 'not_verified')}
            if is_tba(t.tracking_number):
                out['skipped'].append({**item, 'kind': 'tba', 'reason': "Amazon TBA number: only Amazon can track it"})
            elif t.ship_name and names_differ(t.ship_name, customer):
                out['skipped'].append({**item, 'kind': 'name', 'reason': f"shipped to {t.ship_name}, not {customer}"})
            elif not item['courier']:
                out['skipped'].append({**item, 'kind': 'courier', 'reason': (
                    no_courier_reason(name, mp, out['label']) if name else
                    f"carrier '{t.carrier or 'not shown'}' unknown")})
            elif picked is not None:
                out['skipped'].append({**item, 'kind': 'extra', 'reason': (
                    f"the marketplace takes one number per order; {picked['tracking_number']} is uploaded")})
            else:
                picked = item
        if picked is not None:
            out['ready'].append(picked)
    return out


def _queue_upload(store, user, items, mp, message):
    run = _new_run(store, user or store.user, kind='upload_tracking', marketplace=mp,
                   vendor=(store.auto_buy_vendor or 'marketplace')[:30])
    run_dir = Path(run.run_dir)
    write_upload_file(items, run_dir / 'orders.xlsx')
    if not by_fetch_laptop(mp):     # a fetch laptop does not get the purchase accounts
        _bot().write_accounts_file(store.user, run_dir / 'accounts.json')
    run.message = message
    run.save(update_fields=['message'])
    stamp = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    for _, tracking, _ in items:
        tracking.upload_status = 'queued'
        tracking.upload_run_id = run.id
        tracking.upload_note = f'sent to the laptop {stamp}'
        tracking.save(update_fields=['upload_status', 'upload_run_id', 'upload_note'])
    return run


def start_store_upload(store, user, tracking_ids=None):
    """Upload tracking (top of the Orders page): one job that uploads every ready number of the store (or only
    ``tracking_ids`` of them, the ones the user saw in the window). Returns (run, count)."""
    from .models import OrderTracking

    mp = upload_marketplace(store)
    if not mp:
        raise AutoPurchaseError(NO_UPLOAD, 409)
    check_upload_laptop(store, mp)
    plan = upload_plan(store)
    ready = plan['ready']
    if tracking_ids is not None:
        wanted = {str(i) for i in tracking_ids}
        ready = [r for r in ready if r['tracking_id'] in wanted]
    if not ready:
        raise AutoPurchaseError('No tracking is ready to upload.', 409)
    by_id = {str(t.id): t for t in OrderTracking.objects.select_related('order', 'order__store')
             .filter(id__in=[r['tracking_id'] for r in ready])}
    items = [(by_id[r['tracking_id']].order, by_id[r['tracking_id']], r['courier'])
             for r in ready if r['tracking_id'] in by_id]
    run = _queue_upload(store, user, items, mp,
                        f'Upload {len(items)} tracking number(s) to {UPLOAD_MARKETPLACES[mp]}')
    logger.info('Tracking upload queued: store %s run %s numbers %d', store.id, run.id, len(items))
    return run, len(items)


def start_upload(order, user, tracking_id):
    """Upload button: queue an ``upload_tracking`` job that uploads this number to the marketplace order and
    checks it there. Returns the run."""
    store = order.store
    tracking = current_trackings(order).filter(id=tracking_id).first() if tracking_id else None
    if tracking is None:
        raise AutoPurchaseError('That tracking number was replaced or removed. Reload the page.', 409)
    mp = upload_marketplace(store)
    if not mp:
        raise AutoPurchaseError(NO_UPLOAD, 409)
    if is_vendor_own_number(tracking.tracking_number):
        raise AutoPurchaseError("Amazon's own TBA numbers are not uploaded to the marketplace.", 409)
    if not (order.invoice_number or '').strip():
        raise AutoPurchaseError('This order has no marketplace order number to upload to.', 409)
    if order.is_history:
        raise AutoPurchaseError('This is an old order uploaded for the record; its tracking is not uploaded.', 409)
    if tracking.upload_status == 'manual':
        raise AutoPurchaseError('This number is already marked as uploaded on the marketplace.', 409)
    if upload_pending(tracking):
        raise AutoPurchaseError(f'The {upload_worker(store)[0]} is already uploading this number.', 409)
    check_upload_laptop(store, mp)
    label = UPLOAD_MARKETPLACES[mp]
    name, courier = upload_courier(order, tracking, mp)
    if not courier:
        if name and name in NOT_ON.get(mp, ()):
            raise AutoPurchaseError(f'{label} has no courier for {name}: upload this number by hand.', 409)
        raise AutoPurchaseError(
            (f'No {label} courier is saved for {name}.' if name else
             f"The carrier '{tracking.carrier or 'not shown'}' is unknown.")
            + ' Add it in Upload tracking > Couriers, then upload.', 409)
    run = _queue_upload(store, user, [(order, tracking, courier)], mp,
                        f'Upload {tracking.tracking_number} to {label} order {order.invoice_number}')
    logger.info('Tracking upload queued: store %s run %s order %s number %s', store.id, run.id, order.id,
                tracking.tracking_number)
    return run


def apply_upload_result(run) -> None:
    """Laptop finished an upload job: keep the outcome on each number it was sent with."""
    from .models import OrderTracking

    rows = _rows_by_order(run)
    tail = ' / '.join((run.stdout or '').strip().splitlines()[-2:])[:200]
    for t in OrderTracking.objects.filter(upload_run_id=run.id, upload_status='queued'):
        row = next((r for r in rows.get(str(t.order_id), [])
                    if _number(r.get('tracking_number')) == _number(t.tracking_number)), None)
        if row is None:
            # Reverb, Etsy: the click can have been the last thing before it stopped. Upload again is safe: the bot looks first.
            row = {'upload_status': 'failed',
                   'upload_note': f'the laptop job {run.status}' + (f' ({tail})' if tail else '')
                   + (' before it reported this number' if by_fetch_laptop(run.marketplace) else ' before uploading')}
        _set_upload(t, row)


def mark_stale_upload(run) -> None:
    if by_fetch_laptop(run.marketplace) and not run.done_rows:     # what it uploaded before it stopped
        run.done_rows = _bot().read_workbook(_bot().output_paths(run)['done'])
        run.save(update_fields=['done_rows'])
    apply_upload_result(run)


# ---- user: Replace / add a tracking number ---------------------------------------------------------------

def mark_uploaded(order, user, tracking_id, uploaded: bool = True):
    """"Uploaded on marketplace" tickbox: the user pasted this number on the marketplace order themselves.

    Ticked: the number counts as uploaded (``upload_status`` 'manual'), the Upload button goes and no bot
    uploads it. Unticked: back to not uploaded. Works on every marketplace.
    """
    tracking = current_trackings(order).filter(id=tracking_id).first() if tracking_id else None
    if tracking is None:
        raise AutoPurchaseError('That tracking number was replaced or removed. Reload the page.', 409)
    if uploaded:
        if upload_pending(tracking):
            raise AutoPurchaseError(f'The {upload_worker(order.store)[0]} is uploading this number right now.', 409)
        who = (getattr(user, 'get_full_name', lambda: '')() or getattr(user, 'username', '') or 'you').strip()
        tracking.upload_status = 'manual'
        tracking.upload_note = f"marked uploaded by {who} {timezone.localtime().strftime('%d/%m/%Y %H:%M')}"
        tracking.upload_checked_at = timezone.now()
        tracking.upload_marked_by = user
    elif tracking.upload_status == 'manual':
        tracking.upload_status = ''
        tracking.upload_note = ''
        tracking.upload_checked_at = None
        tracking.upload_marked_by = None
    tracking.save(update_fields=['upload_status', 'upload_note', 'upload_checked_at', 'upload_marked_by'])
    return tracking


def replace_tracking(order, user, number: str, carrier: str = '', tracking_id=None, uploaded: bool = False):
    """The user types a tracking number: it replaces ``tracking_id`` (kept as history) or is added.
    The Tracking Bot does not change an order that has a number the user entered.
    ``uploaded``: the user put it on the marketplace already (``mark_uploaded``)."""
    from .models import OrderPurchaseCheck, OrderTracking, TrackingStatus

    number = ' '.join(str(number or '').split())[:255]
    carrier = ' '.join(str(carrier or '').split())[:255]
    if not number:
        raise AutoPurchaseError('Enter the tracking number.')
    old = None
    if tracking_id:
        old = current_trackings(order).filter(id=tracking_id).first()
        if old is None:
            raise AutoPurchaseError('That tracking number was already replaced or removed. Reload the page.', 409)
    with transaction.atomic():
        new = OrderTracking.objects.create(
            order=order, tracking_number=number, carrier=carrier or (old.carrier if old else ''),
            vendor_order_number=old.vendor_order_number if old else '', source=OrderTracking.Source.USER,
            replaces=old, created_by=user,
        )
        if old is not None:
            old.replaced_at = timezone.now()
            old.replaced_by = user
            old.save(update_fields=['replaced_at', 'replaced_by'])
        check = OrderPurchaseCheck.objects.filter(order=order).first()
        if check is not None:
            check.tracking_status = TrackingStatus.FOUND
            check.tracking_note = (f"{timezone.localtime().strftime('%d/%m/%Y %H:%M')}: "
                                   + (f'you replaced {old.tracking_number} with {number}' if old
                                      else f'you entered {number}'))
            check.save(update_fields=['tracking_status', 'tracking_note', 'updated_at'])
        if uploaded:
            new = mark_uploaded(order, user, new.id)
    return new


def last_tracking_run(store) -> dict | None:
    """The store's latest tracking jobs for the status line: status, when, orders and numbers read. Jobs that were made
    together (one per purchase account, US: per 10 orders) count as one; ``left`` of them still have to run."""
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    from .models import OrderPurchaseCheck

    runs = AutoOrderRun.objects.filter(store=store, kind=AutoOrderRun.Kind.TRACKING)
    last = runs.order_by('-started_at').first()
    if last is None:
        return None
    together = list(runs.filter(started_at__gt=last.started_at - timedelta(minutes=1)).order_by('started_at'))
    left = [r for r in together if r.status in ACTIVE]
    run = (next((r for r in left if r.status == AutoOrderRun.Status.RUNNING), None) or next(iter(left), None)
           or next((r for r in together if r.status != AutoOrderRun.Status.FINISHED), last))
    rows = [row for r in together for row in r.done_rows or []]
    return {
        'id': str(last.id),
        'left': len(left),
        'status': run.status,
        'laptop': run.laptop or '',
        'started_at': run.started_at.isoformat() if run.started_at else None,
        'finished_at': run.finished_at.isoformat() if run.finished_at else None,
        'orders': OrderPurchaseCheck.objects.filter(tracking_run_id__in=[r.id for r in together]).count(),
        'found': sum(1 for r in rows if r.get('status') == 'found' and r.get('tracking_number')),
        'error': (run.stdout or '').strip().splitlines()[-1][:300] if run.status in ('failed', 'rejected') and
        (run.stdout or '').strip() else '',
    }


def tracking_payload(order, check=None) -> dict:
    """What the Orders page shows: current numbers, replaced ones, and the bot's status for the order."""
    rows = list(order.trackings.all())
    run = active_tracking_run(check) if check is not None and check.tracking_status == 'queued' else None
    mp = upload_marketplace(order.store)

    def one(t):
        uploading = upload_run(t)
        return {'id': str(t.id), 'tracking_number': t.tracking_number, 'carrier': t.carrier,
                'arrival': arrival_payload(t.arrival, order.store),
                'ship_name': t.ship_name, 'source': t.source, 'vendor_order_number': t.vendor_order_number,
                'created_at': t.created_at.isoformat() if t.created_at else None,
                'replaced_at': t.replaced_at.isoformat() if t.replaced_at else None,
                'replaces': str(t.replaces_id) if t.replaces_id else None,
                'upload_status': t.upload_status, 'upload_note': t.upload_note,
                'upload_checked_at': t.upload_checked_at.isoformat() if t.upload_checked_at else None,
                'upload_pending': uploading is not None,
                # The laptop waits for a person (a sign-in or "are you human" page).
                'upload_attention': uploading.attention if uploading and uploading.status == 'running' else '',
                'can_upload': bool(mp) and can_upload(order, t),
                'can_mark_uploaded': t.replaced_at is None and uploading is None,
                'vendor_own_number': is_vendor_own_number(t.tracking_number)}

    return {
        'upload_to': UPLOAD_MARKETPLACES.get(mp, ''),
        'current': [one(t) for t in rows if t.replaced_at is None],
        'replaced': [one(t) for t in rows if t.replaced_at is not None],
        'status': (check.tracking_status if check else '') or '',
        'note': (check.tracking_note if check else '') or '',
        'checked_at': check.tracking_checked_at.isoformat() if check and check.tracking_checked_at else None,
        'arrival': arrival_payload(check.tracking_arrival, order.store) if check else None,     # of what has no number yet
        'can_get': bool(check and can_get_tracking(check)),
        'pending': run is not None,
        # 'waiting': queued, the Tracking Bot has not started it; 'running': the bot is reading it now.
        'run_state': ('running' if run.status == 'running' else 'waiting') if run is not None else '',
    }

