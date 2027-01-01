"""Auto Purchasing laptop jobs: Fetch (download the orders file) and Process (buy one order).

Both are ``stores.AutoOrderRun`` rows picked up by the worker laptop through the
order-bot ingest endpoints:

* ``fetch_orders``: the laptop opens the Kogan / BigW seller portal (or, on the account's own
  fetch laptop, the Reverb orders page) in its signed-in Chrome profile, downloads the open-orders file and uploads it; the server imports it
  (``order_file_import``) and checks every order (``auto_purchase_check``).
* ``purchase``: only after the user clicks Process on an order that passed the check.
  The server writes a one-order orders file, a mapping with each line's vendor URL and
  the checked vendor price as ``Max Price``, and the purchase-accounts file; the laptop
  runs the existing order bot with ``--place``. The bot stops before paying when the
  vendor price is above ``Max Price``.

Nothing is bought without a click, and an order is never sent to buy twice.
"""
from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import openpyxl
from django.conf import settings
from django.db import transaction
from django.utils import timezone

logger = logging.getLogger(__name__)

# Order-file formats the server can rebuild for the bot (bot marketplace argument).
SUPPORTED_MARKETPLACES = ('kogan', 'bigw')
JOB_KINDS_FOR_AGENT = ('fetch_orders', 'purchase')


class AutoPurchaseError(Exception):
    """Shown to the user as-is; ``status_code`` is the HTTP status for the API."""

    def __init__(self, message, status_code=400):
        super().__init__(message)
        self.status_code = status_code


def max_check_age() -> timedelta:
    try:
        minutes = int(getattr(settings, 'AUTO_PURCHASE_MAX_CHECK_AGE_MINUTES', 120) or 120)
    except (TypeError, ValueError):
        minutes = 120
    return timedelta(minutes=max(5, minutes))


def _bot():
    from stores import auto_order_bot as bot

    return bot


def bot_marketplace_or_error(store) -> str:
    mp = _bot().bot_marketplace(store)
    if mp not in SUPPORTED_MARKETPLACES:
        raise AutoPurchaseError(
            'The laptops fetch Kogan, BigW (MyDeal), Reverb and Etsy orders files only. For other stores use '
            "Upload orders, then Upload today's orders."
        )
    return mp


# Stores the laptop cannot fetch a portal file for: their orders come from the marketplace API or
# an uploaded orders file. Process writes their one-order file in a layout the bot already reads:
# Kogan for AU, Reverb for US (Etsy orders too; the bot buys them like Reverb ones).
API_PURCHASE_LAYOUT = {
    ('lasoo', 'AU'): 'kogan',
    ('reverb', 'USA'): 'reverb',
    ('etsy', 'USA'): 'reverb',
}
# Store marketplace code -> "Order Source" written in the Reverb-layout file.
ORDER_SOURCE = {'reverb': 'reverb', 'etsy': 'etsy'}


def purchase_marketplace_or_error(store) -> str:
    """Order-file layout the bot buys this store's orders with (Process / Process all)."""
    mp = _bot().bot_marketplace(store)
    if mp in SUPPORTED_MARKETPLACES:
        return mp
    code = str(getattr(store.marketplace, 'code', '') or '').strip().lower()
    layout = API_PURCHASE_LAYOUT.get((code, store.region))
    if layout:
        return layout
    raise AutoPurchaseError(
        'Auto Purchasing buys Kogan, BigW (MyDeal) and Lasoo orders (AU) and Reverb and Etsy orders (US) only for now.'
    )


def _new_run(store, user, *, kind, marketplace, account_name='', vendor='', order_id=None, place=False):
    from stores.models import AutoOrderRun

    run = AutoOrderRun.objects.create(
        store=store, user=user, kind=kind, marketplace=marketplace,
        account_name=account_name, vendor=vendor, place=place,
        marketplace_order_id=order_id, status=AutoOrderRun.Status.PENDING,
    )
    run_dir = _bot().store_dir(store) / 'runs' / str(run.id)
    (run_dir / 'output').mkdir(parents=True, exist_ok=True)
    run.run_dir = str(run_dir)
    run.save(update_fields=['run_dir'])
    return run


def run_payload(run) -> dict | None:
    if run is None:
        return None
    return {
        'id': str(run.id),
        'kind': run.kind,
        'status': run.status,
        'message': run.message or '',
        'laptop': run.laptop or '',
        'started_at': run.started_at.isoformat() if run.started_at else None,
        'claimed_at': run.claimed_at.isoformat() if run.claimed_at else None,
        'finished_at': run.finished_at.isoformat() if run.finished_at else None,
        'error': (run.stdout or '')[-600:] if run.status in ('failed', 'rejected') else '',
        'attention': (run.attention or '') if run.status == 'running' else '',
    }


# --------------------------------------------------------------------------- Fetch

def latest_fetch(store):
    from stores.models import AutoOrderRun

    return AutoOrderRun.objects.filter(store=store, kind=AutoOrderRun.Kind.FETCH_ORDERS).order_by('-started_at').first()


def _fetch_laptop_marketplace(store, scheduled) -> str:
    """Reverb and Etsy: the account's own laptop downloads the orders file, only when the user clicks Fetch."""
    from stores import fetch_laptops

    code = fetch_laptops.marketplace_code(store)
    if code not in fetch_laptops.FETCH_LAPTOP_MARKETPLACES:
        return ''
    if scheduled:
        raise AutoPurchaseError(f'{code.capitalize()} orders are fetched only when you click Fetch')
    if fetch_laptops.laptop_for(store) is None:
        raise AutoPurchaseError(
            f'No fetch laptop is set up for {store.name} yet. Click Fetch laptops to set one up, or use Upload '
            "orders, then Upload today's orders."
        )
    return code


def start_fetch(store, user, *, scheduled=False):
    """Queue a Fetch for the laptop (one at a time per store). ``scheduled``: started by scheduled ordering,
    not by a click."""
    from stores.models import AutoOrderRun

    if not store.is_auto_purchase:
        raise AutoPurchaseError("Choose an Auto buying vendor on the store's Auto Purchasing step first.")
    marketplace = _fetch_laptop_marketplace(store, scheduled) or bot_marketplace_or_error(store)
    if _bot().runner_mode() == 'local':
        raise AutoPurchaseError('Fetch needs the worker laptop (AUTO_ORDER_BOT_RUNNER is set to local).')
    with transaction.atomic():
        active = (
            AutoOrderRun.objects.select_for_update()
            .filter(store=store, kind=AutoOrderRun.Kind.FETCH_ORDERS, status__in=_bot().ACTIVE)
            .first()
        )
        if active:
            return active, False
        return _new_run(store, user, kind=AutoOrderRun.Kind.FETCH_ORDERS, marketplace=marketplace), True


def import_fetched_file(run, filename: str, data: bytes, note: str = '') -> dict:
    """Laptop uploaded the portal's orders file: import it and check every order. ``note``: what the laptop left
    out of the file and why (Etsy orders without a full address), shown with the result."""
    from .auto_purchase_check import queue_purchase_checks
    from .order_file_import import check_file_is_this_shop, import_order_file

    check_file_is_this_shop(run.store, filename, data)
    result = import_order_file(run.store, run.user, filename, data, fetched=True)
    queued = queue_purchase_checks(run.store, result.get('order_ids') or [])
    if queued.get('queued'):
        result['message'] += f" Checking stock and profit for {queued['queued']} order(s)."
    note = ' '.join(note.split())[:1000]
    if note:
        result['message'] += f' {note}'
    run.message = f"Fetched {filename}. {result['message']}"
    run.save(update_fields=['message'])
    return result


# --------------------------------------------------------------------------- Process

def owner_accounts(store, vendor):
    """The purchase accounts the store's owner has for this vendor in the store's country."""
    from stores.models import PurchaseAccount

    return PurchaseAccount.objects.filter(user=store.user, vendor=vendor, region=store.region).order_by('created_at', 'id')


def purchase_account_for(store, vendor=None):
    """The account set for ``vendor`` on the store's Auto Purchasing step; otherwise the owner's first one.

    None for a US store that has no account set while the owner has several: the first one can belong to another
    brand, and its laptop, card and IP would not fit. ``vendor`` defaults to the store's first Auto buying vendor.
    """
    from stores.auto_buy import auto_buy_entries

    entries = auto_buy_entries(store)
    vendor = vendor or (entries[0][0] if entries else store.auto_buy_vendor)
    for v, linked in entries:
        if v == vendor and linked is not None and linked.vendor == vendor and linked.region == store.region:
            return linked
    found = list(owner_accounts(store, vendor)[:2])
    if len(found) > 1 and store.region == 'USA':
        return None
    return found[0] if found else None


def no_account_text(store, vendor) -> str:
    """Why ``purchase_account_for`` found no account, and what to do."""
    from listings.auto_purchase_check import AUTO_BUY_LABELS

    label = AUTO_BUY_LABELS.get(vendor, vendor)
    if owner_accounts(store, vendor).exists():
        return (f'You have more than one purchase account for {label}. Choose the one {store.name} buys with on the '
                "store's Auto Purchasing step first (Store Settings → Edit).")
    return f"Add a purchase account for {label} on the store's Auto Purchasing step first (Store Settings → Edit)."


def _money(cents) -> str:
    return f'{Decimal(cents) / 100:.2f}'


def write_order_file(order, marketplace: str, path: Path, skus: list | None = None, *,
                     only: set | None = None, force_skus: bool = False) -> None:
    """The one order, in the marketplace's export layout the order bot reads.

    ``skus`` are the SKUs the purchase check matched, line by line. They fill a line whose saved
    SKU is blank (Lasoo orders fetched before the nested ``item.variantSKU`` was read), so the
    order file and the mapping file name the same SKU. ``force_skus`` writes them over the saved
    SKU too, and ``only`` (line positions) leaves the other lines out: used when the laptop only reads
    the product pages the scraper could not.
    """
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    cust = raw.get('customer') if isinstance(raw.get('customer'), dict) else None
    cust = cust or order.customer_info_json or {}
    if not cust.get('name'):
        cust = {**cust, 'name': ' '.join(p for p in (cust.get('firstName'), cust.get('lastName')) if p)}
    addr = cust.get('shippingAddress') or {}
    from .order_sheet import edited_contact

    cust, addr = edited_contact(cust, addr, order.edits_json)  # the user's Sheet edits win
    items = []
    for i, it in enumerate(it for it in (order.line_items_json or []) if isinstance(it, dict)):
        if only is not None and i not in only:
            continue
        if skus and i < len(skus) and skus[i] and (force_skus or not (it.get('sku') or '').strip()):
            it = {**it, 'sku': skus[i]}
        items.append(it)
    wb = openpyxl.Workbook()
    ws = wb.active
    if marketplace == 'kogan':
        headers = ['OrderID', 'ProductCode', 'DeliveryName', 'DeliverySuburb', 'Quantity', 'Product Description',
                   'DeliveryAddress1', 'DeliveryAddress2', 'DeliveryState', 'DeliveryPostCode', 'DestCountry',
                   'DeliveryPhone']
        ws.append(headers)
        for it in items:
            ws.append([order.invoice_number, it.get('sku'), cust.get('name'), addr.get('city'), it.get('quantity'),
                       it.get('title'), addr.get('line1'), addr.get('line2'), addr.get('state'), addr.get('postcode'),
                       addr.get('country') or 'AU', cust.get('phone')])
    elif marketplace == 'reverb':
        # The order bot's Reverb columns; only "paid" lines are bought. A blank phone or second address
        # line stays blank (the Etsy file has neither).
        code = str(getattr(order.store.marketplace, 'code', '') or '').strip().lower()
        headers = ['Order ID', 'SKU', 'Buyer Name', 'Order Source', 'Quantity', 'Title', 'Order Status',
                   'Buyer Address 1', 'Buyer Address 2', 'Buyer City', 'Buyer State', 'Buyer Postal Code',
                   'Buyer Country', 'Buyer Phone']
        ws.append(headers)
        for it in items:
            ws.append([order.invoice_number, it.get('sku'), cust.get('name'), ORDER_SOURCE.get(code, 'reverb'),
                       it.get('quantity'), it.get('title'), 'paid', addr.get('line1'), addr.get('line2') or '',
                       addr.get('city'), addr.get('state'), str(addr.get('postcode') or ''),
                       addr.get('country') or 'US', cust.get('phone') or ''])
    else:  # bigw
        headers = ['Order No', 'SKU', 'Order Group No', 'Source', 'Quantity', 'Product Name', 'Status', 'Name',
                   'Company Name', 'Address', 'Address 2', 'Suburb', 'Postcode', 'State', 'Phone']
        ws.append(headers)
        for it in items:
            ws.append([order.invoice_number, it.get('sku'), raw.get('orderGroupNo') or '', raw.get('marketplace') or 'BigW',
                       it.get('quantity'), it.get('title'), 'Purchased', cust.get('name'),
                       cust.get('company') or addr.get('company') or '', addr.get('line1'), addr.get('line2'),
                       addr.get('city'), addr.get('postcode'), addr.get('state'), cust.get('phone')])
    wb.save(path)


def line_max_totals(check) -> list:
    """Most each line may cost at the vendor's checkout (items + delivery) with the order still in profit.

    Cents per line, or None (no profit guard) when the earning is unknown or not above 0 (Force process).
    The order's earning is shared over the lines by what they cost; the order keeps at least 1 cent.
    """
    lines = check.lines_json or []
    earning = check.earning_cents
    if not lines or earning is None or earning <= 0 or any(ln.get('cost_cents') is None for ln in lines):
        return [None] * len(lines)
    spends = [int(ln.get('cost_cents') or 0) + int(ln.get('shipping_cents') or 0) for ln in lines]
    room = earning - 1
    total = sum(spends)
    shares = [room * s // total for s in spends] if total > 0 else [0] * len(lines)
    shares[-1] += room - sum(shares)  # rounding goes to the last line
    return [s + sh for s, sh in zip(spends, shares)]


def write_mapping_file(check, vendor: str, path: Path, *, profit_guard: bool = True, late_ok: bool = False) -> None:
    """SKU | Vendor | Vendor URL | Vendor SKU | Max Price | Max Total (| Late Delivery OK).

    Max Price: the checked vendor price per unit. Max Total: the most the line may cost at checkout
    (items + delivery fee) and still make a profit; the bot does not buy above it. Blank for Force process of a loss.
    Late Delivery OK (only for Force process of a late delivery): the bot takes the earliest delivery, whatever its date.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['SKU', 'Vendor', 'Vendor URL', 'Vendor SKU', 'Max Price', 'Max Total']
              + (['Late Delivery OK'] if late_ok else []))
    totals = line_max_totals(check) if profit_guard else [None] * len(check.lines_json or [])
    for ln, max_total in zip(check.lines_json or [], totals):
        ws.append([ln['sku'], vendor, ln['vendor_url'], ln.get('vendor_id') or '', _money(ln['vendor_price_cents']),
                   _money(max_total) if max_total is not None else ''] + (['yes'] if late_ok else []))
    wb.save(path)


def start_purchase(order, user, *, force=False):
    """User clicked Process: validate, lock the order and queue the purchase for the laptop.

    ``force`` (Force process) also buys an order whose only problem is a loss, a delivery later than the bot's
    limit, or both. Only the problem the user was shown is accepted: a late delivery keeps the profit limit.
    """
    from stores.models import AutoOrderRun

    from .auto_purchase_check import force_reasons
    from .models import OrderPurchaseCheck, OrderStatus, PurchaseCheckStatus, PurchaseStatus, PURCHASE_LOCKED
    from .order_file_import import is_waiting_for_payment
    from .remove_orders import is_bought_before, warn_bought_before

    store = order.store
    bought_before = store.removed_bought_orders.filter(order_key=order.external_order_key)
    if order.is_history:
        raise AutoPurchaseError('This is an old order uploaded for the record; it is not bought.', 409)
    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        raise AutoPurchaseError(f'This order is {order.get_status_display().lower()}; it is not bought.', 409)
    if is_waiting_for_payment(order):
        raise AutoPurchaseError('The customer has not paid this order yet; it is not bought.', 409)
    if not store.is_auto_purchase:
        raise AutoPurchaseError("Choose an Auto buying vendor on the store's Auto Purchasing step first.")
    marketplace = purchase_marketplace_or_error(store)
    if bought_before.exists():      # it came in without the warning: the first click only shows it
        check = OrderPurchaseCheck.objects.filter(order=order).first()
        if check is not None and check.purchase_status not in PURCHASE_LOCKED and not is_bought_before(check):
            warn_bought_before(order)
            raise AutoPurchaseError('This order was bought before the orders were removed. Check the vendor account; '
                                    'click Process again only if it has to be bought once more.', 409)
    with transaction.atomic():
        check = OrderPurchaseCheck.objects.select_for_update().filter(order=order).first()
        if check is not None and check.purchase_status in PURCHASE_LOCKED:
            raise AutoPurchaseError('This order is already being bought or was bought.', 409)
        accepted = force_reasons(check) if check is not None and force else []
        if check is None or (check.status != PurchaseCheckStatus.BUYABLE and not accepted):
            if check is not None and force:
                raise AutoPurchaseError(
                    'Force process only buys an order whose only problem is a loss or a late delivery. '
                    'Fix the other problems first.',
                    409,
                )
            raise AutoPurchaseError('This order has not passed the stock and profit check.', 409)
        loss, late = 'loss' in accepted, 'late' in accepted
        if not check.checked_at or timezone.now() - check.checked_at > max_check_age():
            raise AutoPurchaseError('The check is too old. Click Recheck, then Process.', 409)
        lines = check.lines_json or []
        if not lines or any(not ln.get('vendor_url') or ln.get('vendor_price_cents') is None for ln in lines):
            raise AutoPurchaseError('A line has no vendor URL or price. Click Recheck.', 409)
        vendors = {ln.get('auto_buy_vendor') or store.auto_buy_vendor for ln in lines}
        if len(vendors) != 1:
            raise AutoPurchaseError('The lines are from different vendors; buy this order by hand.', 409)
        vendor = vendors.pop()
        account = purchase_account_for(store, vendor)
        if account is None:
            raise AutoPurchaseError(no_account_text(store, vendor))

        run = _new_run(
            store, user, kind=AutoOrderRun.Kind.PURCHASE, marketplace=marketplace,
            account_name=account.name, vendor=account.vendor, order_id=order.id, place=True,
        )
        run_dir = Path(run.run_dir)
        write_order_file(order, marketplace, run_dir / 'orders.xlsx', skus=[ln.get('sku') for ln in lines])
        write_mapping_file(check, account.vendor, run_dir / 'mapping.xlsx', profit_guard=not loss, late_ok=late)
        _bot().write_accounts_file(store.user, run_dir / 'accounts.json')
        run.command = json.dumps(_bot().build_command(
            store, marketplace, account.name, run_dir / 'orders.xlsx', run_dir / 'mapping.xlsx',
            run_dir / 'accounts.json', run_dir / 'output', True,
        ))
        run.save(update_fields=['command'])

        check.purchase_status = PurchaseStatus.QUEUED
        check.purchase_run_id = run.id
        check.purchase_requested_at = timezone.now()
        check.purchase_requested_by = user
        check.purchase_error = ''
        check.vendor_order_number = ''
        check.purchased_at = None
        check.forced_at = timezone.now() if accepted else None
        check.forced_loss_cents = check.earning_cents if loss else None
        check.lines_json = [{**ln, 'late_accepted': late} for ln in lines]
        check.save(update_fields=[
            'purchase_status', 'purchase_run_id', 'purchase_requested_at', 'purchase_requested_by',
            'purchase_error', 'vendor_order_number', 'purchased_at', 'forced_at', 'forced_loss_cents',
            'lines_json', 'updated_at',
        ])
        bought_before.delete()      # the user decided to buy it: from now on a normal order
    logger.info('Auto purchase queued: order %s run %s account %s', order.id, run.id, account.name)
    return run


# --------------------------------------------------------------------------- Read product pages (scraper fallback)

READ_PENDING_MINUTES = 30   # no laptop took the job
READ_SILENT_MINUTES = 15    # the laptop took it, then stopped reporting
READ_NOTE = 'The order laptop did not report the page'


def active_product_read(order_id):
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    return AutoOrderRun.objects.filter(
        kind=AutoOrderRun.Kind.READ_PRODUCT, marketplace_order_id=order_id, status__in=ACTIVE,
    ).order_by('-started_at').first()


def write_read_mapping_file(lines: list, vendor: str, path: Path) -> None:
    """SKU | Vendor | Vendor URL | Vendor SKU for the pages to read (no Max Price: nothing is bought)."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['SKU', 'Vendor', 'Vendor URL', 'Vendor SKU'])
    for ln in lines:
        ws.append([ln['sku'], vendor, ln['vendor_url'], ln.get('vendor_id') or ''])
    wb.save(path)


def start_product_read(order, lines: list, failed: list):
    """The scraper could not read ``lines[i]`` for i in ``failed``: queue the order laptop to open those pages.

    The laptop opens each product in the purchase account's Chrome (the customer's postcode set, the variant
    picked) and reports price and stock; nothing is bought. Returns the run, or None when it cannot be queued
    (no order laptop of the store's country online, laptop runner off, no purchase account for the vendor, lines of several vendors,
    or a marketplace the bot has no order layout for): the caller then keeps the scraper's own result.
    """
    from stores.auto_order_bot import ACTIVE, laptop_online_for
    from stores.models import AutoOrderRun

    store = order.store
    if not store.is_auto_purchase or _bot().runner_mode() == 'local' or not store.user_id:
        return None
    try:
        marketplace = purchase_marketplace_or_error(store)
    except AutoPurchaseError:
        return None
    # A laptop of the store's country that takes these jobs; the other country's laptop never would.
    if not laptop_online_for(store, AutoOrderRun.Kind.READ_PRODUCT):
        return None
    wanted = [lines[i] for i in failed]
    if any(not ln.get('vendor_url') or not ln.get('sku') for ln in wanted):
        return None
    vendors = {ln.get('auto_buy_vendor') or store.auto_buy_vendor for ln in wanted}
    if len(vendors) != 1 or not next(iter(vendors)):
        return None
    account = purchase_account_for(store, next(iter(vendors)))
    if account is None:
        return None
    spec = {'vendor': account.vendor, 'marketplace': marketplace, 'indices': list(failed),
            'skus': [ln.get('sku') for ln in lines],
            'lines': [{'sku': ln['sku'], 'vendor_url': ln['vendor_url'], 'vendor_id': ln.get('vendor_id') or ''}
                      for ln in wanted]}
    with transaction.atomic():
        AutoOrderRun.objects.filter(
            kind=AutoOrderRun.Kind.READ_PRODUCT, marketplace_order_id=order.id, status__in=ACTIVE,
        ).update(status=AutoOrderRun.Status.CANCELLED, finished_at=timezone.now())  # an older, superseded read
        # Made on a scraper worker, but the laptop downloads its files from the web server: only the job is
        # saved here; the files are written by the web server when the laptop asks (ensure_read_files).
        run = AutoOrderRun.objects.create(
            store=store, user=store.user, kind=AutoOrderRun.Kind.READ_PRODUCT, marketplace=marketplace,
            account_name=account.name, vendor=account.vendor, place=False, marketplace_order_id=order.id,
            status=AutoOrderRun.Status.PENDING, command=json.dumps({'read_products': spec}),
        )
        run.run_dir = str(_bot().store_dir(store) / 'runs' / str(run.id))
        run.save(update_fields=['run_dir'])
    return run


def ensure_read_files(run) -> Path:
    """Write a read job's orders / mapping / accounts files in its run folder (web server side); returns it."""
    from .models import MarketplaceOrder

    spec = (json.loads(run.command or '{}') or {}).get('read_products') or {}
    run_dir = Path(run.run_dir)
    (run_dir / 'output').mkdir(parents=True, exist_ok=True)
    order = MarketplaceOrder.objects.select_related('store__marketplace').get(id=run.marketplace_order_id)
    write_order_file(order, spec['marketplace'], run_dir / 'orders.xlsx', skus=spec.get('skus'),
                     only=set(spec.get('indices') or []), force_skus=True)
    write_read_mapping_file(spec['lines'], spec['vendor'], run_dir / 'mapping.xlsx')
    _bot().write_accounts_file(run.store.user, run_dir / 'accounts.json')
    return run_dir


def apply_read_result(run) -> None:
    """Laptop finished reading the pages: decide the order from what it saw (or say it could not read them)."""
    from stores.models import AutoOrderRun

    _finish_read(run, '' if run.status == AutoOrderRun.Status.FINISHED else f'the laptop job {run.status}')


def mark_stale_read(run, why: str = '') -> None:
    """A read job nobody took or that stopped reporting: the order is decided without the laptop's reading."""
    _finish_read(run, why or f'{READ_NOTE} in time')


def _finish_read(run, why: str) -> None:
    from .auto_purchase_check import apply_laptop_readings
    from .models import PURCHASE_LOCKED, MarketplaceOrder, OrderPurchaseCheck, PurchaseCheckStatus

    order = MarketplaceOrder.objects.filter(id=run.marketplace_order_id).first()
    check = OrderPurchaseCheck.objects.filter(order=order).first() if order else None
    if check is None:
        return
    with transaction.atomic():
        check = OrderPurchaseCheck.objects.select_for_update().get(pk=check.pk)
        # A newer check (Recheck) or a purchase has taken over: this reading is out of date.
        if (check.status != PurchaseCheckStatus.CHECKING or check.purchase_status in PURCHASE_LOCKED
                or (check.requested_at and check.requested_at > run.started_at)):
            return
        invoice = (order.invoice_number or '').strip()
        rows = [r for r in (run.done_rows or []) + (run.remaining_rows or [])
                if str(r.get('order_id') or '').strip() == invoice]
        if not rows and not why:
            tail = ' / '.join((run.stdout or '').strip().splitlines()[-2:])
            why = 'the laptop sent no result' + (f' ({tail[:200]})' if tail else '')
        apply_laptop_readings(order, check, rows, why)
    logger.info('Laptop product read applied: order %s run %s -> %s', order.id, run.id, check.status)


def clear_stuck_read_jobs(now=None) -> int:
    """End read jobs no laptop took (READ_PENDING_MINUTES) or that went silent (READ_SILENT_MINUTES).

    Their orders are then decided on what the scraper saw, so no order waits in Checking for ever.
    """
    from datetime import timedelta as td

    from stores.models import AutoOrderRun

    now = now or timezone.now()
    ended = 0
    for run in AutoOrderRun.objects.filter(
        kind=AutoOrderRun.Kind.READ_PRODUCT, status__in=[AutoOrderRun.Status.PENDING, AutoOrderRun.Status.RUNNING],
    ):
        if run.status == AutoOrderRun.Status.PENDING:
            stale = run.started_at < now - td(minutes=READ_PENDING_MINUTES)
            why = f'no order laptop took the job in {READ_PENDING_MINUTES} minutes'
        else:
            last = run.last_seen_at or run.claimed_at or run.started_at
            stale = last < now - td(minutes=READ_SILENT_MINUTES)
            why = 'the order laptop stopped reporting'
        if not stale:
            continue
        run.status = AutoOrderRun.Status.FAILED
        run.finished_at = now
        run.stdout = ((run.stdout or '') + f'\nEnded: {why}.').strip()
        run.save(update_fields=['status', 'finished_at', 'stdout'])
        mark_stale_read(run, why)
        ended += 1
    return ended


def order_vendor(store, check) -> str:
    """The Auto buying vendor an order is bought from (its lines' vendor, else the store's)."""
    vendors = {ln.get('auto_buy_vendor') for ln in (check.lines_json or []) if ln.get('auto_buy_vendor')}
    if len(vendors) == 1:
        return vendors.pop()
    return '' if vendors else (store.auto_buy_vendor or '')


def stamp_day(stamp, tz_name: str = ''):
    """The day of a time the marketplace sent (text or seconds since 1970), in ``tz_name``; None when it is no time."""
    from datetime import date, datetime
    from zoneinfo import ZoneInfo

    try:
        tz = ZoneInfo(tz_name or 'UTC')
    except Exception:
        tz = ZoneInfo('UTC')
    when = stamp if isinstance(stamp, datetime) else None
    if isinstance(stamp, (int, float)) and stamp > 0:
        when = datetime.fromtimestamp(stamp / 1000 if stamp > 1e11 else stamp, tz=ZoneInfo('UTC'))
    elif isinstance(stamp, str) and stamp.strip():
        text = stamp.strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', text):
            return date.fromisoformat(text)  # a day already (orders files)
        try:
            when = datetime.fromisoformat(text.replace('Z', '+00:00'))
        except ValueError:
            when = None
        if when is not None and when.tzinfo is None:
            return when.date()  # marketplace local time
    return when.astimezone(tz).date() if when else None


def order_day(order, tz_name: str = ''):
    """The day the customer placed ``order``, in ``tz_name`` (None when unknown).

    The marketplace's own order date (orders file ``orderDate``, API ``orderedAt`` / ``createdAt``);
    an order without one counts from the day it came into the app.
    """
    from .order_service import _order_dates

    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    return stamp_day(_order_dates(raw).get('orderedAt'), tz_name) or stamp_day(order.created_at, tz_name)


def process_all(store, user, vendor: str = '', order_ids=None, *, ordered_on=None, tz_name: str = '') -> dict:
    """Process all orders: queue every order that is ready to buy (in profit, no errors, check fresh).

    ``vendor`` (e.g. 'amazon_au') limits it to the orders bought from that vendor; '' = every vendor.
    ``ordered_on`` (a date, with ``tz_name``) limits it to the orders placed that day (scheduled ordering);
    ready orders from other days are left for the person.
    Loss orders, blocked orders, old (history) orders and orders already queued or bought are skipped.
    The laptop buys the queued orders one at a time.
    """
    from .auto_purchase_check import AUTO_BUY_LABELS
    from .models import PURCHASE_LOCKED, MarketplaceOrder, PurchaseCheckStatus

    vendor = (vendor or '').strip().lower()

    if not store.is_auto_purchase:
        raise AutoPurchaseError("Choose an Auto buying vendor on the store's Auto Purchasing step first.")
    purchase_marketplace_or_error(store)
    candidates = list(
        MarketplaceOrder.objects.filter(
            store=store, is_history=False, purchase_check__status=PurchaseCheckStatus.BUYABLE,
        )
        .exclude(purchase_check__purchase_status__in=PURCHASE_LOCKED)
        .exclude(status__in=['cancelled', 'refunded', 'shipping_complete'])
        .select_related('purchase_check')
        .order_by('created_at')
    )
    if vendor:
        candidates = [o for o in candidates if order_vendor(store, o.purchase_check) == vendor]
    other_days = 0
    if ordered_on is not None:
        same_day = [o for o in candidates if order_day(o, tz_name) == ordered_on]
        other_days = len(candidates) - len(same_day)
        candidates = same_day
    not_ready = 0
    if order_ids is not None:  # Process selected: only the ticked orders that are ready to buy
        wanted = {str(i) for i in order_ids}
        candidates = [o for o in candidates if str(o.id) in wanted]
        not_ready = len(wanted) - len(candidates)
    unsure = [o for o in candidates if may_be_paid(o.purchase_check)]
    candidates = [o for o in candidates if o not in unsure]
    queued, failed = [], []
    for order in candidates:
        try:
            start_purchase(order, user)
            queued.append(order.invoice_number or str(order.id))
        except AutoPurchaseError as exc:
            failed.append(f'{order.invoice_number or order.id}: {exc}')
    where = ' from ' + AUTO_BUY_LABELS.get(vendor, vendor) if vendor else ''
    if ordered_on is not None:
        where += f' placed on {ordered_on:%d/%m/%Y}'
    msg = f'{len(queued)} order(s){where} sent to the laptop to buy.'
    if other_days:
        msg += f' {other_days} ready order(s) from other days left for you to process.'
    if unsure:
        msg += (f' {len(unsure)} order(s) left out because they may be paid already: check the vendor account, '
                'then click Process on the order: '
                + ', '.join(o.invoice_number or str(o.id) for o in unsure[:5]) + (' ...' if len(unsure) > 5 else '') + '.')
    if not_ready:
        msg += f' {not_ready} selected order(s) skipped (not ready to buy, already bought or closed).'
    if failed:
        msg += f' {len(failed)} not sent: ' + '; '.join(failed[:5]) + (' ...' if len(failed) > 5 else '')
    return {'queued': len(queued), 'not_sent': failed, 'other_days': other_days, 'message': msg}


def mark_purchasing(run) -> None:
    """The laptop claimed the purchase job."""
    from .models import OrderPurchaseCheck, PurchaseStatus

    OrderPurchaseCheck.objects.filter(purchase_run_id=run.id, purchase_status=PurchaseStatus.QUEUED).update(
        purchase_status=PurchaseStatus.PURCHASING,
    )


UNREAD_NOTE = 'order placed but number not read'


def set_vendor_order_number(order, number: str):
    """User typed the vendor's order number on a purchased order (the bot could not read it)."""
    from .models import OrderPurchaseCheck, PurchaseStatus

    number = ' '.join(str(number or '').split())[:255]
    if not number:
        raise AutoPurchaseError('Enter the vendor order number.')
    check = OrderPurchaseCheck.objects.filter(order=order).first()
    if check is None or check.purchase_status != PurchaseStatus.PURCHASED:
        raise AutoPurchaseError('Only a purchased order has a vendor order number.', status_code=409)
    check.vendor_order_number = number
    # Drop the bot's "number not read" notes; keep anything else (e.g. only some items bought).
    parts = [p for p in (check.purchase_error or '').split('; ') if p and UNREAD_NOTE not in p]
    check.purchase_error = '; '.join(parts)
    check.save(update_fields=['vendor_order_number', 'purchase_error', 'updated_at'])
    return check


def mark_purchased(order, user, number: str):
    """Mark as purchased: the user bought the order by hand (order bot not working) and types the vendor's
    order number. The order is then Purchased, the same as after the bot, so tracking can follow."""
    from django.utils import timezone

    from .models import (
        OrderPurchaseCheck, OrderStatus, PurchaseCheckStatus, PurchaseStatus,
    )

    number = ' '.join(str(number or '').split())[:255]
    if not number:
        raise AutoPurchaseError('Enter the vendor order number.')
    if order.is_history:
        raise AutoPurchaseError('This is an old order uploaded for the record.', 409)
    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        raise AutoPurchaseError(f'This order is {order.get_status_display().lower()}.', 409)
    with transaction.atomic():
        check = OrderPurchaseCheck.objects.select_for_update().filter(order=order).first()
        if check is None:
            check = OrderPurchaseCheck.objects.create(
                order=order, store=order.store, status=PurchaseCheckStatus.BLOCKED, reasons=[],
            )
        if check.purchase_status in (PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING):
            raise AutoPurchaseError('The laptop is buying this order. Stop it first.', 409)
        if check.purchase_status == PurchaseStatus.PURCHASED:
            raise AutoPurchaseError('This order is already purchased. Edit its vendor order number instead.', 409)
        check.purchase_status = PurchaseStatus.PURCHASED
        check.purchased_manually = True
        check.vendor_order_number = number
        check.purchase_error = ''
        check.purchased_at = timezone.now()
        check.purchase_requested_by = user
        if check.status == PurchaseCheckStatus.CHECKING:
            check.status = PurchaseCheckStatus.BLOCKED
        check.save()
    return check


LOOKUP_NOTE = 'Order ID recheck'


def needs_order_number(check) -> bool:
    """A processed order (bought, or failed/stopped after it was sent) with no real vendor order number."""
    from .models import PurchaseStatus

    if check is None or not check.purchase_run_id:
        return False
    if check.purchase_status not in (PurchaseStatus.PURCHASED, PurchaseStatus.FAILED):
        return False
    number = (check.vendor_order_number or '').strip()
    return not number or 'UNREAD' in number.upper()


def active_lookup(order_id):
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    return AutoOrderRun.objects.filter(
        kind=AutoOrderRun.Kind.LOOKUP_ORDER, marketplace_order_id=order_id, status__in=ACTIVE,
    ).order_by('-started_at').first()


def _set_lookup_note(check, text):
    parts = [p for p in (check.purchase_error or '').split('; ') if p and not p.startswith(LOOKUP_NOTE)]
    check.purchase_error = '; '.join(parts + ([f'{LOOKUP_NOTE}: {text}'] if text else []))[:1000]


def start_order_lookup(order, user):
    """Recheck order ID: the laptop opens the vendor's order list in the purchase account and finds this
    order's number (by product title and customer name). Nothing is bought."""
    from stores.models import AutoOrderRun

    from .models import OrderPurchaseCheck

    store = order.store
    check = OrderPurchaseCheck.objects.filter(order=order).first()
    if not needs_order_number(check):
        raise AutoPurchaseError('Recheck order ID is for processed orders that have no vendor order number.', 409)
    if active_lookup(order.id) is not None:
        raise AutoPurchaseError('The laptop is already looking up this order ID.', 409)
    marketplace = purchase_marketplace_or_error(store)
    lines = check.lines_json or []
    vendors = {ln.get('auto_buy_vendor') or store.auto_buy_vendor for ln in lines} or {store.auto_buy_vendor}
    vendor = sorted(v for v in vendors if v)[0] if any(vendors) else ''
    account = purchase_account_for(store, vendor) if vendor else None
    if account is None:
        raise AutoPurchaseError(no_account_text(store, vendor) if vendor else
                                "No purchase account for this order's vendor on the store's Auto Purchasing step.")
    run = _new_run(store, user, kind=AutoOrderRun.Kind.LOOKUP_ORDER, marketplace=marketplace,
                   account_name=account.name, vendor=account.vendor, order_id=order.id, place=False)
    run_dir = Path(run.run_dir)
    write_order_file(order, marketplace, run_dir / 'orders.xlsx', skus=[ln.get('sku') for ln in lines])
    write_mapping_file(check, account.vendor, run_dir / 'mapping.xlsx')
    _bot().write_accounts_file(store.user, run_dir / 'accounts.json')
    run.command = json.dumps(_bot().build_command(
        store, marketplace, account.name, run_dir / 'orders.xlsx', run_dir / 'mapping.xlsx',
        run_dir / 'accounts.json', run_dir / 'output', False,
    ) + ['--lookup-orders'])
    run.save(update_fields=['command'])
    _set_lookup_note(check, f"sent to the laptop {timezone.localtime().strftime('%d/%m/%Y %H:%M')}")
    check.save(update_fields=['purchase_error', 'updated_at'])
    logger.info('Order ID lookup queued: order %s run %s account %s', order.id, run.id, account.name)
    return run


def apply_lookup_result(run) -> None:
    """Laptop finished Recheck order ID: save the order number it found (the order was placed), or say not found."""
    from .models import MarketplaceOrder, OrderPurchaseCheck, PurchaseStatus

    order = MarketplaceOrder.objects.filter(id=run.marketplace_order_id).first()
    check = OrderPurchaseCheck.objects.filter(order=order).first() if order else None
    if check is None:
        return
    invoice = (order.invoice_number or '').strip()
    rows = [r for r in (run.done_rows or []) + (run.remaining_rows or [])
            if str(r.get('order_id') or '').strip() == invoice]
    numbers = []
    for r in rows:
        if r.get('status') == 'order_found':
            numbers += [n for n in split_order_numbers(r.get('vendor_order_number')) if n not in numbers]
    now = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    if numbers:
        was_failed = check.purchase_status == PurchaseStatus.FAILED
        check.vendor_order_number = ', '.join(numbers)[:255]
        check.purchase_status = PurchaseStatus.PURCHASED
        check.purchased_at = check.purchased_at or timezone.now()
        keep = [p for p in (check.purchase_error or '').split('; ')
                if p and UNREAD_NOTE not in p and not p.startswith(LOOKUP_NOTE)
                and not p.startswith((STOPPED_PREFIX, SILENT_PREFIX, PAID_WARNING))]
        check.purchase_error = '; '.join(keep)
        _note_line_numbers(check, {str(r.get('sku') or '').strip().upper(): r for r in rows}, 'order_found',
                           keep_others=True)
        _set_lookup_note(check, f"found {check.vendor_order_number} in the vendor's orders ({now})"
                         + ('; the order had been placed before it was stopped' if was_failed else ''))
    else:
        why = '; '.join(str(r.get('error') or r.get('status') or '') for r in rows if r.get('error'))
        if not rows:
            tail = ' / '.join((run.stdout or '').strip().splitlines()[-2:])
            why = f'the laptop job {run.status}' + (f' ({tail[:200]})' if tail else '')
        why = why or "no matching order in the vendor's order list"
        _set_lookup_note(check, f'not found ({now}): {why}')
    check.save(update_fields=['vendor_order_number', 'purchase_status', 'purchased_at', 'purchase_error',
                              'lines_json', 'updated_at'])


def split_order_numbers(value) -> list[str]:
    """'503-1, 503-2' -> ['503-1', '503-2'] (one item can carry several numbers when Amazon split the order)."""
    return [n.strip() for n in str(value or '').split(',') if n.strip()]


def _note_line_numbers(check, by_sku, status, *, keep_others=False) -> None:
    """Each line's own vendor order number on the check's lines: the bot buys an order's items in one cart, and
    Amazon may still split it into several orders, so the items of one order can have different numbers."""
    lines = []
    for ln in check.lines_json or []:
        ln = dict(ln)
        r = by_sku.get(str(ln.get('sku') or '').strip().upper()) or {}
        number = ', '.join(split_order_numbers(r.get('vendor_order_number'))) if r.get('status') == status else ''
        if number:
            ln['vendor_order_number'] = number[:255]
        elif not keep_others:
            ln.pop('vendor_order_number', None)
        lines.append(ln)
    check.lines_json = lines


STOPPED_PREFIX = 'Stopped by you'
SILENT_PREFIX = 'The laptop stopped reporting'  # it was switched off or lost its internet during the job
PURCHASE_SILENT_MINUTES = 30  # it reports every few seconds, also while it waits for a sign-in or a captcha


PAID_WARNING = 'It may be paid already: check the vendor account before you click Process again.'

# The bot's own log: its steps ("2026-12-15 15:28:33,467     place order (prev 3.1s, total 60s)").
_BOT_STEPS = re.compile(r'\(prev [\d.]+s, total \d+s\)|^\S+ \S+ {2,}start Chrome\b', re.M)
_PAY_STEP = re.compile(r'^\S+ \S+ {2,}place order\b', re.M)
_PAY_FAILED = re.compile(r"FAILED at step '(?:place order|read order numbers?)'.*")


def may_be_paid(check) -> bool:
    """The last purchase stopped at a moment it may have been paid: the order's message says to check the vendor
    account. Only the order's own Process button buys it again, never Process all, Process selected or a schedule."""
    from .models import PurchaseStatus

    return (check.purchase_status == PurchaseStatus.FAILED
            and 'check the vendor account' in (check.purchase_error or '').lower())


def _may_have_paid(run, line_results) -> bool:
    """Nothing is reported as bought: can the order be paid all the same? Yes when the bot got to Place order and does
    not say that nothing was paid. Without its steps in the log: yes when it stopped halfway an item.
    ``line_results``: the bot's row of each line (None = no row)."""
    log = run.stdout or ''
    failed = _PAY_FAILED.findall(log)
    unpaid = sum('nothing paid' in line for line in failed)
    if len(_PAY_STEP.findall(log)) > unpaid or len(failed) > unpaid:
        return True
    if _BOT_STEPS.search(log) or 'Nothing was bought' in log or run.exit_code == 2:  # 2: the bot refused the files
        return False
    return any(not str((r or {}).get('status') or '').strip() for r in line_results)


def stop_purchase(order, user):
    """User clicked Stop: cancel this order's laptop run. The laptop kills the bot within a few seconds.

    Anything the bot finished before it stopped is still recorded when the laptop reports back
    (a line already paid for stays Purchased, so it cannot be bought twice).
    """
    from stores.auto_order_bot import ACTIVE
    from stores.models import AutoOrderRun

    from .models import OrderPurchaseCheck, PurchaseStatus

    check = OrderPurchaseCheck.objects.filter(order=order).first()
    if check is None or check.purchase_status not in (PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING):
        raise AutoPurchaseError('This order is not being bought.', status_code=409)
    run = AutoOrderRun.objects.filter(id=check.purchase_run_id).first() if check.purchase_run_id else None
    was_running = bool(run and run.status == AutoOrderRun.Status.RUNNING)
    if run is not None and run.status in ACTIVE:
        run.status = AutoOrderRun.Status.CANCELLED
        run.finished_at = timezone.now()
        run.save(update_fields=['status', 'finished_at'])
    who = (getattr(user, 'get_full_name', lambda: '')() or getattr(user, 'email', '') or '').strip()
    check.purchase_status = PurchaseStatus.FAILED
    check.purchase_error = (
        f"{STOPPED_PREFIX}{' (' + who + ')' if who else ''} at {timezone.localtime().strftime('%d/%m/%Y %H:%M')}. "
        + (f'The laptop bot is being stopped. {PAID_WARNING} If it did pay, the order shows as Purchased in a moment.'
           if was_running else 'It had not started on the laptop yet.')
    )[:1000]
    check.save(update_fields=['purchase_status', 'purchase_error', 'updated_at'])
    return check


# Bot line statuses that need a person, with the words shown on the Orders page.
BOT_STATUS_LABELS = {
    'loss_after_delivery': 'Loss after the delivery fee at checkout, not bought',
    'delivery_too_late': 'Delivery too late, not bought',
}


def _result_cents(value):
    text = str(value if value is not None else '').replace('$', '').replace(',', '').strip()
    if not text:
        return None
    try:
        return int((Decimal(text) * 100).quantize(Decimal('1')))
    except Exception:
        return None


def _result_int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def _apply_delivery(check, by_sku) -> list:
    """Copy the delivery the bot picked at checkout onto the check's lines. Returns loss notes per line.

    A line the bot did not buy because the checkout total (with the delivery fee) made a loss lowers the
    order's earning by what it cost above the check, so the order shows as a loss and can be Force processed.
    """
    from .auto_purchase_check import _money as money

    lines = [dict(ln) for ln in check.lines_json or []]
    notes, extra = [], 0
    for ln in lines:
        r = by_sku.get(str(ln.get('sku') or '').strip().upper()) or {}
        if r.get('status') == 'delivery_too_late':
            ln['delivery_late'] = True  # kept until the next Recheck: Force process accepts it
        if str(r.get('delivery_date') or '').strip():
            ln['delivery_date'] = str(r['delivery_date']).strip()[:10]
            ln['delivery_days'] = _result_int(r.get('delivery_days'))
        fee, total = _result_cents(r.get('delivery_fee')), _result_cents(r.get('checkout_total'))
        if fee is not None:
            ln['delivery_fee_cents'] = fee
        if str(r.get('delivery_text') or '').strip():
            ln['delivery_text'] = str(r['delivery_text']).strip()[:200]
        if total is not None:
            ln['checkout_total_cents'] = total
        if r.get('status') == 'purchased' and str(r.get('paid_with') or '').strip():
            ln['paid_with'] = str(r['paid_with']).strip()[:40]   # "Card-1234": for the Excel export
        if r.get('status') == 'loss_after_delivery' and total is not None:
            spend = int(ln.get('cost_cents') or 0) + int(ln.get('shipping_cents') or 0)
            ln['checkout_extra_cents'] = total - spend
            extra += total - spend
            fee_txt = 'free' if fee == 0 else money(fee) if fee is not None else 'not shown'
            notes.append(f"{ln.get('sku')}: checkout total {money(total)} with delivery {fee_txt}")
    check.lines_json = lines
    if notes and check.earning_cents is not None:
        check.earning_cents -= extra
    return notes


def _bot_tail(stdout, limit=400) -> str:
    """The bot's last words for an error message: its own STOPPED / REJECTED / FAILED line when it printed one
    (a raw tail of the last log lines can cut a multi-line message in the middle), else the last 3 lines."""
    lines = [ln.strip() for ln in (stdout or '').strip().splitlines() if ln.strip()]
    marked = [ln for ln in lines if any(m in ln for m in ('STOPPED', 'REJECTED', 'FAILED at step'))]
    return ' / '.join(marked[-2:] or lines[-3:])[:limit]


def _bought_before_processed_again(run):
    """A late result of a job that was ended, for an order that was processed again since. When it did buy and the
    new job has not started, that job is cancelled and this result counts, so the order is not bought twice."""
    from stores.models import AutoOrderRun

    from .models import OrderPurchaseCheck, PurchaseStatus

    if not any(r.get('status') == 'purchased' for r in (run.done_rows or []) + (run.remaining_rows or [])):
        return None
    check = OrderPurchaseCheck.objects.filter(
        order_id=run.marketplace_order_id, purchase_status=PurchaseStatus.QUEUED).first()
    if check is None or not AutoOrderRun.objects.filter(
        id=check.purchase_run_id, status=AutoOrderRun.Status.PENDING,
    ).update(status=AutoOrderRun.Status.CANCELLED, finished_at=timezone.now()):
        logger.warning('Late purchase result of run %s for order %s was not used', run.id, run.marketplace_order_id)
        return None
    check.purchase_run_id = run.id
    check.save(update_fields=['purchase_run_id', 'updated_at'])
    return check


def apply_purchase_result(run) -> None:
    """Called when a purchase job finishes: copy the bot's per-line result onto the order."""
    from .models import MarketplaceOrder, OrderPurchaseCheck, PurchaseStatus

    check = (OrderPurchaseCheck.objects.filter(purchase_run_id=run.id).first()
             or _bought_before_processed_again(run))
    if check is None:
        return
    order = MarketplaceOrder.objects.filter(id=run.marketplace_order_id).first()
    invoice = (order.invoice_number if order else '') or ''
    rows = [
        r for r in (run.done_rows or []) + (run.remaining_rows or [])
        if str(r.get('order_id') or '').strip() == invoice.strip()
    ]
    by_sku = {str(r.get('sku') or '').strip().upper(): r for r in rows}
    wanted = [str(ln.get('sku') or '').strip().upper() for ln in check.lines_json or []]
    bought = [s for s in wanted if (by_sku.get(s) or {}).get('status') == 'purchased']
    numbers = []
    for s in bought:
        numbers += [n for n in split_order_numbers(by_sku[s].get('vendor_order_number')) if n not in numbers]
    if check.purchase_status == PurchaseStatus.PURCHASED:
        # Marked purchased by hand or found by Recheck order ID meanwhile: a late result never puts it back to failed.
        extra = [n for n in numbers if n not in split_order_numbers(check.vendor_order_number)]
        if extra:
            check.purchase_error = f"The laptop bought this order too: {', '.join(extra)}. Check the vendor account."
            check.save(update_fields=['purchase_error', 'updated_at'])
        return
    problems = []
    tail = _bot_tail(run.stdout)
    for s in wanted:
        r = by_sku.get(s)
        if r is None:
            problems.append(f'{s}: no result from the laptop')
        elif not str(r.get('status') or '').strip():
            # The bot stopped in the middle of this line (crash, closed browser): say so with its last log lines.
            problems.append(f'{s}: the laptop bot stopped before finishing this item'
                            + (f' ({tail[:400]})' if tail else ''))
        elif r.get('status') != 'purchased':
            label = BOT_STATUS_LABELS.get(r.get('status')) or r.get('status')
            problems.append(f"{s}: {label}" + (f" ({r.get('error')})" if r.get('error') else ''))
        elif r.get('error'):
            problems.append(f"{s}: {r.get('error')}")
    if not rows and run.status in ('failed', 'rejected', 'cancelled'):
        tail = (run.stdout or '').strip().splitlines()[-3:]
        problems.append(f'Laptop job {run.status}' + (f": {' / '.join(tail)}" if tail else ''))

    check.vendor_order_number = ', '.join(numbers)[:255]
    loss_notes = _apply_delivery(check, by_sku)
    _note_line_numbers(check, by_sku, 'purchased')
    fields = ['purchase_status', 'purchased_at', 'purchase_error', 'vendor_order_number', 'lines_json', 'updated_at']
    if loss_notes:
        # Not bought because of the delivery fee: the order now shows as a loss for review (Force process).
        from .auto_purchase_check import _money as money
        from .models import PurchaseCheckStatus

        check.status = PurchaseCheckStatus.BLOCKED
        check.reasons = [f'Loss: earning {money(check.earning_cents)} after the delivery fee at checkout ('
                         + '; '.join(loss_notes) + ')']
        fields += ['status', 'reasons', 'earning_cents']
    if bought and len(bought) == len(wanted):
        check.purchase_status = PurchaseStatus.PURCHASED
        check.purchased_at = timezone.now()
        check.purchase_error = '; '.join(problems)
    elif bought:
        # Some items were bought: lock the order so the rest is not bought twice by mistake.
        check.purchase_status = PurchaseStatus.PURCHASED
        check.purchased_at = timezone.now()
        check.purchase_error = 'Only some items were bought; buy the rest by hand. ' + '; '.join(problems)
    else:
        # Keep who stopped it and when ('Stopped by you ... at 25/12/2026 13:05.'), then what the bot reported.
        ended = re.match(rf'(?:{STOPPED_PREFIX}|{SILENT_PREFIX}).*?\d\d:\d\d\)?\.', check.purchase_error or '')
        warning = PAID_WARNING if _may_have_paid(run, [by_sku.get(s) for s in wanted]) else ''
        said = '; '.join(problems) or 'The laptop did not buy this order.'
        parts = [ended.group(0), warning, f'Bot: {said}'] if ended else [warning, said]
        check.purchase_status = PurchaseStatus.FAILED
        check.purchase_error = ' '.join(p for p in parts if p)[:1000]
    check.save(update_fields=fields)
    logger.info('Auto purchase result order %s: %s %s', run.marketplace_order_id, check.purchase_status,
                check.vendor_order_number)


def clear_stuck_order_jobs(now=None) -> int:
    """End Order bot jobs a laptop took and then went silent on for PURCHASE_SILENT_MINUTES (switched off, no internet).

    A purchase is ended like Stop: a laptop that comes back stops the bot, and what it did buy is still saved.
    Nothing is bought again by itself. A lookup or fetch only has to be clicked again.
    """
    from stores.models import AutoOrderRun

    from .models import OrderPurchaseCheck, PurchaseStatus

    now = now or timezone.now()
    kinds = AutoOrderRun.Kind
    ended = 0
    for run in AutoOrderRun.objects.filter(
        status=AutoOrderRun.Status.RUNNING, claimed_at__isnull=False,
        kind__in=[kinds.PURCHASE, kinds.LOOKUP_ORDER, kinds.FETCH_ORDERS],
    ):
        last = run.last_seen_at or run.claimed_at
        if last >= now - timedelta(minutes=PURCHASE_SILENT_MINUTES):
            continue
        buying = run.kind == kinds.PURCHASE
        run.status = AutoOrderRun.Status.CANCELLED if buying else AutoOrderRun.Status.FAILED
        run.finished_at, run.attention = now, ''
        run.stdout = f"{run.stdout or ''}\n{SILENT_PREFIX}. Last seen {timezone.localtime(last):%d/%m %H:%M}.".strip()
        # Only if it is still silent: the laptop may be sending its result at this moment.
        if not AutoOrderRun.objects.filter(
            pk=run.pk, status=AutoOrderRun.Status.RUNNING, last_seen_at=run.last_seen_at,
        ).update(status=run.status, finished_at=now, attention='', stdout=run.stdout):
            continue
        if buying:
            OrderPurchaseCheck.objects.filter(
                purchase_run_id=run.id, purchase_status__in=[PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING],
            ).update(
                purchase_status=PurchaseStatus.FAILED, updated_at=now,
                purchase_error=(
                    f'{SILENT_PREFIX} while it was buying this order (last seen '
                    f'{timezone.localtime(last):%d/%m/%Y %H:%M}). {PAID_WARNING} Recheck order ID can look for it.'
                ),
            )
        elif run.kind == kinds.LOOKUP_ORDER:
            apply_lookup_result(run)
        logger.warning('Order bot job %s (%s) silent since %s: ended', run.id, run.kind, last)
        ended += 1
    return ended


def mark_stale_purchase(run) -> None:
    """A purchase job that never reported back. It may have bought: say so before allowing Process again."""
    from .models import OrderPurchaseCheck, PurchaseStatus

    OrderPurchaseCheck.objects.filter(
        purchase_run_id=run.id, purchase_status__in=[PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING],
    ).update(
        purchase_status=PurchaseStatus.FAILED,
        purchase_error=(
            'No result came back from the laptop. Check the vendor account for this order '
            'before you click Process again.'
        ),
    )
