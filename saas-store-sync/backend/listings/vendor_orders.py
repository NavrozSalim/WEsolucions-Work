"""Catalog and managed-listing vendor association, plus a price-free order projection."""
from collections import defaultdict

from django.db import IntegrityError, transaction

from catalog.models import ProductMapping
from listings.models import OrderVendorPO
from listings.order_service import _norm_match_key, build_order_details
from scrapers.file_registry import file_vendor

# First number is V8-10001, so a PO reads like the short id in the plan.
_PO_START = 10000


class _LineSource:
    """A managed listing standing in for a catalog product on one order line."""

    def __init__(self, vendor, vendor_sku):
        self.vendor = vendor
        self.vendor_id = vendor.pk
        self.vendor_sku = vendor_sku or ''


def po_prefix(vendor):
    entry = file_vendor(getattr(vendor, 'code', None))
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


def catalog_index(store):
    """(exact SKU, lower SKU, lower parent SKU, managed-listing sources)."""
    indexes = ({}, {}, {}, {})
    for pm in ProductMapping.objects.filter(store=store).select_related('product__vendor').order_by('-is_active', 'id'):
        if not pm.product_id:
            continue
        child, parent = pm.marketplace_child_sku or '', pm.marketplace_parent_sku or ''
        if child:
            indexes[0].setdefault(child, pm)
            indexes[1].setdefault(child.lower(), pm)
        if parent:
            indexes[2].setdefault(parent.lower(), pm)
    if store is None:
        return indexes
    vendors = _file_vendors_by_kind()
    from listings.models import StoreListing

    listings = StoreListing.objects.filter(store=store).exclude(source_vendor_code='').only(
        'sku', 'external_variant_key', 'external_product_key', 'vendor_id', 'source_vendor_code',
    )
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
    return indexes


def _listing_source(listings, sku):
    return listings.get(_norm_match_key(sku)) if listings and sku else None


def associated_lines(order, indexes=None):
    from listings.auto_purchase_check import catalog_sku_candidates
    details = build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                  line_items=order.line_items_json)
    grouped = defaultdict(list)
    if not order.store_id:
        return details, grouped
    indexes = indexes if indexes is not None else catalog_index(order.store)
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


def scalar(value):
    # Never pass through nested marketplace objects in otherwise harmless fields.
    return value if isinstance(value, (str, int, float, bool)) else ''


def vendor_order_payload(order, vendor, details, grouped, po):
    lines = grouped[vendor.pk]
    single_vendor = set(grouped) == {vendor.pk} and len(lines) == len(details['lineItems'] or [])
    check = getattr(order, 'purchase_check', None)
    number = ''
    # A purchase number belongs to this vendor only when every purchased line does.
    if check and check.purchase_status == 'purchased':
        codes = {line.get('vendor_code') for line in check.lines_json if isinstance(line, dict)}
        if codes == {vendor.code} or (not codes and single_vendor):
            number = check.vendor_order_number
    tracking = []
    for row in order.trackings.all():
        if not row.replaced_at and ((number and row.vendor_order_number == number) or
                                    (single_vendor and not row.vendor_order_number)):
            tracking.append({'number': row.tracking_number, 'carrier': row.carrier})
    # Marketplace shipments lack vendor identity; safe only for single-vendor orders.
    if single_vendor:
        for shipment in order.shipments.all():
            if shipment.tracking_number:
                tracking.append({'number': shipment.tracking_number, 'carrier': shipment.carrier})
    customer = details.get('customer') or {}
    return {
        'id': str(order.pk), 'vendor_po': po.number,
        'ordered_at': scalar(details['dates'].get('orderedAt')) or order.created_at,
        'customer': {key: scalar(customer.get(key)) for key in ('name', 'firstName', 'lastName')},
        'items': [{'sku': scalar(item.get('sku')), 'title': scalar(item.get('title')),
                   'quantity': scalar(item.get('quantity')), 'vendor_id': product.vendor_sku}
                  for item, product in lines],
        'store': {'id': str(order.store_id), 'name': order.store.name},
        'status': order.status, 'shipping_status': order.shipping_status,
        'tracking': tracking, 'vendor_order_number': number,
    }
