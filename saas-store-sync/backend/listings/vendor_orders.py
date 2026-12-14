"""Catalog and managed-listing vendor association, plus a price-free order projection."""
from collections import defaultdict
from datetime import timedelta

from django.db import IntegrityError, transaction

from catalog.models import ProductMapping
from listings.models import OrderVendorPO
from listings.order_service import _norm_match_key, build_order_details
from scrapers.file_registry import file_vendor

# First number is V8-10001. Wallkoala is WLK and Nora is NO.
_PO_START = 10000
_PO_PREFIX = {'v8': 'V8', 'wallkoala': 'WLK', 'nora': 'NO'}


class _LineSource:
    """A managed listing standing in for a catalog product on one order line."""

    def __init__(self, vendor, vendor_sku):
        self.vendor = vendor
        self.vendor_id = vendor.pk
        self.vendor_sku = vendor_sku or ''


def po_prefix(vendor):
    entry = file_vendor(getattr(vendor, 'code', None))
    if entry and entry.kind in _PO_PREFIX:
        return _PO_PREFIX[entry.kind]
    label = entry.kind if entry else (getattr(vendor, 'code', None) or 'V')
    return str(label).upper()


def _file_vendors_by_kind():
    from vendor.models import Vendor

    found = {}
    for vendor in Vendor.objects.all():
        entry = file_vendor(vendor.code)
        if entry and entry.kind not in found:
            found[entry.kind] = vendor
    return found


def _add_mappings(indexes, mappings):
    for pm in mappings:
        if not pm.product_id:
            continue
        child, parent = pm.marketplace_child_sku or '', pm.marketplace_parent_sku or ''
        if child:
            indexes[0].setdefault(child, pm)
            indexes[1].setdefault(child.lower(), pm)
        if parent:
            indexes[2].setdefault(parent.lower(), pm)


def _add_listings(indexes, listings):
    vendors = _file_vendors_by_kind()
    for listing in listings:
        entry = file_vendor(listing.source_vendor_code)
        vendor = vendors.get(entry.kind) if entry else None
        if vendor is None:
            continue
        source = _LineSource(vendor, (listing.vendor_id or listing.sku or '').strip())
        for raw in (listing.sku, listing.external_variant_key, listing.external_product_key):
            key = _norm_match_key(raw)
            if key:
                indexes[3].setdefault(key, source)


def _store_listings(store):
    from listings.models import StoreListing

    return StoreListing.objects.filter(store=store).exclude(source_vendor_code='').only(
        'sku', 'external_variant_key', 'external_product_key', 'vendor_id', 'source_vendor_code',
    )


def catalog_index(store):
    """(exact SKU, lower SKU, lower parent SKU, managed-listing sources) for the whole store.

    Loads every mapping and listing of the store: use it once for many orders (lists, scans),
    never once per order. One order uses :func:`order_catalog_index`.
    """
    indexes = ({}, {}, {}, {})
    _add_mappings(indexes, ProductMapping.objects.filter(store=store).select_related('product__vendor')
                  .order_by('-is_active', 'id'))
    if store is None:
        return indexes
    _add_listings(indexes, _store_listings(store))
    return indexes


def _order_skus(order, details) -> list:
    from listings.auto_purchase_check import catalog_sku_candidates

    out = []
    for item in details['lineItems'] or []:
        if isinstance(item, dict):
            for sku in catalog_sku_candidates(order.store, str(item.get('sku') or '')):
                if sku and sku not in out:
                    out.append(sku)
    return out


def orders_catalog_index(store, orders):
    """The :func:`catalog_index` entries for the SKUs of many orders of one store.

    The orders list uses it: it matches like the whole-store index for these orders, but reads
    only the mappings and listings whose SKU is on one of them.
    """
    from django.db.models import Q
    from django.db.models.functions import Lower, Trim

    indexes = ({}, {}, {}, {})
    if store is None:
        return indexes
    skus = []
    for order in orders:
        details = build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                      line_items=order.line_items_json)
        skus.extend(_order_skus(order, details))
    lowered = sorted({s.lower() for s in skus} - {''})
    if not lowered:
        return indexes
    _add_mappings(indexes, ProductMapping.objects.filter(store=store).annotate(
        _child_lc=Lower('marketplace_child_sku'), _parent_lc=Lower('marketplace_parent_sku'),
    ).filter(Q(_child_lc__in=lowered) | Q(_parent_lc__in=lowered))
        .select_related('product__vendor').order_by('-is_active', 'id'))
    keys = sorted({_norm_match_key(s) for s in skus} - {''})
    _add_listings(indexes, _store_listings(store).annotate(
        _sku_k=Lower(Trim('sku')), _variant_k=Lower(Trim('external_variant_key')),
        _product_k=Lower(Trim('external_product_key')),
    ).filter(Q(_sku_k__in=keys) | Q(_variant_k__in=keys) | Q(_product_k__in=keys)))
    return indexes


def order_catalog_index(order, details=None):
    """The :func:`catalog_index` entries for this order's SKUs only.

    Gives the same matches as the whole-store index for this order, but reads only the rows
    whose SKU is on the order. Saving an order runs it, so an orders file of 50 orders no
    longer reads the whole catalog 50 times.
    """
    from django.db.models import Q
    from django.db.models.functions import Lower, Trim

    indexes = ({}, {}, {}, {})
    if not order.store_id:
        return indexes
    if details is None:
        details = build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                      line_items=order.line_items_json)
    skus = _order_skus(order, details)
    lowered = sorted({s.lower() for s in skus})
    if not lowered:
        return indexes
    _add_mappings(indexes, ProductMapping.objects.filter(store_id=order.store_id).annotate(
        _child_lc=Lower('marketplace_child_sku'), _parent_lc=Lower('marketplace_parent_sku'),
    ).filter(Q(_child_lc__in=lowered) | Q(_parent_lc__in=lowered))
        .select_related('product__vendor').order_by('-is_active', 'id'))
    keys = sorted({_norm_match_key(s) for s in skus} - {''})
    _add_listings(indexes, _store_listings(order.store_id).annotate(
        _sku_k=Lower(Trim('sku')), _variant_k=Lower(Trim('external_variant_key')),
        _product_k=Lower(Trim('external_product_key')),
    ).filter(Q(_sku_k__in=keys) | Q(_variant_k__in=keys) | Q(_product_k__in=keys)))
    return indexes


def _listing_source(listings, sku):
    return listings.get(_norm_match_key(sku)) if listings and sku else None


def associated_lines(order, indexes=None):
    from listings.auto_purchase_check import catalog_sku_candidates
    from listings.order_sheet import apply_order_edits
    details = apply_order_edits(build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                                    line_items=order.line_items_json), order.edits_json)
    grouped = defaultdict(list)
    if not order.store_id:
        return details, grouped
    indexes = indexes if indexes is not None else order_catalog_index(order, details)
    exact, lower, parent = indexes[0], indexes[1], indexes[2]
    listings = indexes[3] if len(indexes) > 3 else {}
    for item in details['lineItems'] or []:
        if not isinstance(item, dict):
            continue
        mapping = None
        source = None
        for sku in catalog_sku_candidates(order.store, str(item.get('sku') or '')):
            mapping = exact.get(sku) or lower.get(sku.lower()) or parent.get(sku.lower())
            if mapping:
                break
            source = source or _listing_source(listings, sku)
        if mapping:
            grouped[mapping.product.vendor_id].append((item, mapping.product))
        elif source:
            grouped[source.vendor_id].append((item, source))
    return details, grouped


def allocate_vendor_po(order, vendor):
    """Stable short PO, such as V8-10001. An existing number is never replaced."""
    from vendor.models import Vendor

    prefix = po_prefix(vendor)
    for _ in range(5):
        try:
            with transaction.atomic():
                found = OrderVendorPO.objects.filter(order=order, vendor=vendor).first()
                if found:
                    return found
                Vendor.objects.select_for_update().get(pk=vendor.pk)
                highest = _PO_START
                stem = f'{prefix}-'
                for number in OrderVendorPO.objects.filter(number__startswith=stem).values_list('number', flat=True):
                    tail = number[len(stem):]
                    if tail.isdigit():
                        highest = max(highest, int(tail))
                return OrderVendorPO.objects.create(
                    order=order, vendor=vendor, number=f'{stem}{highest + 1}',
                )
        except IntegrityError:
            continue
    raise IntegrityError(f'Could not allocate a Vendor PO for {prefix}')


def ensure_vendor_pos(order, grouped=None):
    if grouped is None:
        _, grouped = associated_lines(order)
    existing = {po.vendor_id: po for po in order.vendor_pos.all()}
    for vendor_id, lines in grouped.items():
        vendor = lines[0][1].vendor
        if vendor_id not in existing and file_vendor(vendor.code):
            existing[vendor_id] = allocate_vendor_po(order, vendor)
    return existing


_SCAN_OVERLAP = timedelta(minutes=2)


def _query_date(value):
    from datetime import date

    text = str(value or '').strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def filter_vendor_pos(pos, params):
    """Narrow a vendor's PO list. ``params`` is the request query dict."""
    from django.db.models import Q, TextField
    from django.db.models.functions import Cast
    from listings.models import OrderStatus

    query = ' '.join(str(params.get('q') or '').split())
    if query:
        pos = pos.annotate(
            _customer_text=Cast('order__customer_info_json', TextField()),
            _items_text=Cast('order__line_items_json', TextField()),
            _raw_text=Cast('order__raw_response_json', TextField()),
        ).filter(
            Q(number__icontains=query)
            | Q(vendor_reference__icontains=query)
            | Q(tracking_number__icontains=query)
            | Q(carrier__icontains=query)
            | Q(order__invoice_number__icontains=query)
            | Q(order__external_order_key__icontains=query)
            | Q(order__store__name__icontains=query)
            | Q(_customer_text__icontains=query)
            | Q(_items_text__icontains=query)
            | Q(_raw_text__icontains=query)
        )
    status = (params.get('status') or '').strip()
    if status and status != 'all' and status in OrderStatus.values:
        pos = pos.filter(order__status=status)
    shipping = (params.get('shipping') or '').strip()
    if shipping and shipping != 'all':
        pos = pos.filter(order__shipping_status=shipping[:30])
    store_id = (params.get('store') or '').strip()
    if store_id and store_id != 'all':
        pos = pos.filter(order__store_id=store_id)
    date_from = _query_date(params.get('date_from'))
    date_to = _query_date(params.get('date_to'))
    if date_from:
        pos = pos.filter(order__created_at__date__gte=date_from)
    if date_to:
        pos = pos.filter(order__created_at__date__lte=date_to)
    fulfilment = (params.get('fulfilment') or '').strip()
    if fulfilment == 'needs_ids':
        pos = pos.filter(vendor_reference='', tracking_number='')
    elif fulfilment == 'has_tracking':
        pos = pos.exclude(tracking_number='')
    elif fulfilment == 'missing_tracking':
        pos = pos.filter(tracking_number='')
    elif fulfilment == 'has_order_number':
        pos = pos.exclude(vendor_reference='')
    return pos


def vendor_filter_choices(pos):
    """Stores and statuses on this vendor's orders, for the filter menus."""
    from listings.models import OrderStatus

    labels = dict(OrderStatus.choices)
    stores = []
    seen_stores = set()
    statuses = []
    seen_status = set()
    shipping = []
    seen_shipping = set()
    for store_id, store_name, status, ship in pos.values_list(
        'order__store_id', 'order__store__name', 'order__status', 'order__shipping_status',
    ):
        if store_id and store_id not in seen_stores:
            seen_stores.add(store_id)
            stores.append({'id': str(store_id), 'name': store_name})
        if status and status not in seen_status:
            seen_status.add(status)
            statuses.append({'value': status, 'label': labels.get(status, status.replace('_', ' ').title())})
        if ship and ship not in seen_shipping:
            seen_shipping.add(ship)
            shipping.append({'value': ship, 'label': ship.replace('_', ' ').title()})
    stores.sort(key=lambda row: row['name'].lower())
    statuses.sort(key=lambda row: row['label'])
    shipping.sort(key=lambda row: row['label'])
    return {'stores': stores, 'statuses': statuses, 'shipping': shipping}


def scan_vendor_pos(organization_id, stores, full=False):
    """Give a Vendor PO to orders changed since this organization's last scan (all orders the first time).

    Signals already cover ordinary saves; this catches writes that skip them. Returns how many
    orders were looked at.
    """
    from django.core.cache import cache
    from django.utils import timezone
    from listings.models import MarketplaceOrder

    key = f'vendor-po-scan:{organization_id}'
    started = timezone.now()
    since = None if full else cache.get(key)
    orders = MarketplaceOrder.objects.filter(store__in=stores)
    if since is not None:
        orders = orders.filter(updated_at__gte=since - _SCAN_OVERLAP)
    orders = orders.select_related('store__marketplace').prefetch_related('vendor_pos').order_by('pk')
    indexes = {}
    seen = 0
    for order in orders.iterator(chunk_size=200):
        if order.store_id not in indexes:
            indexes[order.store_id] = catalog_index(order.store)
        _, grouped = associated_lines(order, indexes[order.store_id])
        if grouped:
            ensure_vendor_pos(order, grouped)
        seen += 1
    cache.set(key, started, timeout=None)
    return seen


_ADDRESS_KEYS = ('line1', 'line2', 'city', 'state', 'postcode', 'country', 'company')


def scalar(value):
    # Never pass through nested marketplace objects in otherwise harmless fields.
    return value if isinstance(value, (str, int, float, bool)) else ''


def safe_address(value):
    if not isinstance(value, dict):
        return {key: '' for key in _ADDRESS_KEYS}
    return {key: scalar(value.get(key)) for key in _ADDRESS_KEYS}


def _clean_id(value):
    return ' '.join(str(value or '').split())[:255]


def vendor_order_payload(order, vendor, details, grouped, po):
    lines = grouped[vendor.pk]
    single_vendor = set(grouped) == {vendor.pk} and len(lines) == len(details['lineItems'] or [])
    check = getattr(order, 'purchase_check', None)
    number = (po.vendor_reference or '').strip()
    # A purchase number belongs to this vendor only when every purchased line does.
    if not number and check and check.purchase_status == 'purchased':
        codes = {line.get('vendor_code') for line in check.lines_json if isinstance(line, dict)}
        if codes == {vendor.code} or (not codes and single_vendor):
            number = check.vendor_order_number
    tracking = []
    seen_tracking = set()
    if (po.tracking_number or '').strip():
        tracking.append({'number': po.tracking_number, 'carrier': po.carrier})
        seen_tracking.add(po.tracking_number)
    for row in order.trackings.all():
        if row.replaced_at or row.tracking_number in seen_tracking:
            continue
        if (number and row.vendor_order_number == number) or (single_vendor and not row.vendor_order_number):
            tracking.append({'number': row.tracking_number, 'carrier': row.carrier})
            seen_tracking.add(row.tracking_number)
    # Marketplace shipments lack vendor identity; safe only for single-vendor orders.
    if single_vendor:
        for shipment in order.shipments.all():
            if shipment.tracking_number and shipment.tracking_number not in seen_tracking:
                tracking.append({'number': shipment.tracking_number, 'carrier': shipment.carrier})
                seen_tracking.add(shipment.tracking_number)
    customer = details.get('customer') or {}
    return {
        'id': str(order.pk), 'vendor_po': po.number,
        'ordered_at': scalar(details['dates'].get('orderedAt')) or order.created_at,
        'customer': {
            **{key: scalar(customer.get(key)) for key in ('name', 'firstName', 'lastName', 'email', 'phone', 'company')},
            'shippingAddress': safe_address(details.get('shippingAddress') or customer.get('shippingAddress')),
        },
        'items': [{'sku': scalar(item.get('sku')), 'title': scalar(item.get('title')),
                   'quantity': scalar(item.get('quantity')), 'vendor_id': product.vendor_sku}
                  for item, product in lines],
        'store': {'id': str(order.store_id), 'name': order.store.name},
        'status': order.status, 'shipping_status': order.shipping_status,
        'tracking': tracking, 'vendor_order_number': number,
    }


def save_vendor_ids(order, vendor, po, grouped, *, vendor_order_number='', tracking_number='', carrier=''):
    """Store the IDs the vendor types. A mixed order does not overwrite another vendor's number."""
    from listings.models import OrderPurchaseCheck, OrderTracking

    number = _clean_id(vendor_order_number)
    tracking_number = _clean_id(tracking_number)
    carrier = _clean_id(carrier)
    if not number and not tracking_number:
        raise ValueError('Enter a vendor order number or a tracking number.')
    po.vendor_reference = number
    po.tracking_number = tracking_number
    po.carrier = carrier
    po.save(update_fields=['vendor_reference', 'tracking_number', 'carrier'])
    single_vendor = set(grouped) == {vendor.pk}
    # Only fill in an existing Auto Purchasing check. Creating one here would leave a new
    # "checking" row that the Orders page and the auto-order schedule treat as a running check.
    check = OrderPurchaseCheck.objects.filter(order=order).first() if single_vendor and number else None
    if check is not None:
        check.vendor_order_number = number
        check.save(update_fields=['vendor_order_number', 'updated_at'])
    if tracking_number and not order.trackings.filter(tracking_number=tracking_number, replaced_at__isnull=True).exists():
        OrderTracking.objects.create(
            order=order, vendor_order_number=number, tracking_number=tracking_number,
            carrier=carrier, source=OrderTracking.Source.USER,
        )
    return po
