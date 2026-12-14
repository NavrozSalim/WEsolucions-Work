"""Orders Sheet view: the user edits orders like a spreadsheet.

Customer, address and notes edits live in ``MarketplaceOrder.edits_json`` as
``{field: {"value": ..., "was": <marketplace value when first edited>, "at": iso}}``.
Fetch and order-file uploads never write ``edits_json``, so an edit survives them and is
laid over the marketplace data wherever the order is read (Orders page, Excel export,
the order bot's file, tracking uploads, the vendor portal).

Vendor PO, tracking number and carrier save through the same code as the Orders page buttons.
"""
from __future__ import annotations

import uuid

from django.utils import timezone

# Sheet column -> (part, key). "customer" keys are on the buyer, "ship" keys on the shipping address.
ORDER_EDIT_FIELDS = {
    'name': ('customer', 'name'),
    'phone': ('customer', 'phone'),
    'email': ('customer', 'email'),
    'company': ('ship', 'company'),
    'line1': ('ship', 'line1'),
    'line2': ('ship', 'line2'),
    'city': ('ship', 'city'),
    'state': ('ship', 'state'),
    'postcode': ('ship', 'postcode'),
    'country': ('ship', 'country'),
    'notes': ('notes', 'notes'),
}
SHEET_FIELDS = set(ORDER_EDIT_FIELDS) | {'vendor_po', 'tracking', 'carrier'}
MAX_CHANGES = 5000


class SheetError(Exception):
    pass


def _edits(order) -> dict:
    return order.edits_json if isinstance(getattr(order, 'edits_json', None), dict) else {}


def _edited(edits: dict, field: str):
    e = edits.get(field)
    return e if isinstance(e, dict) and 'value' in e else None


def edited_contact(customer: dict | None, address: dict | None, edits) -> tuple[dict, dict]:
    """Buyer and shipping address with the user's edits laid over them (copies; inputs untouched)."""
    cust = dict(customer) if isinstance(customer, dict) else {}
    addr = dict(address) if isinstance(address, dict) else {}
    edits = edits if isinstance(edits, dict) else {}
    for field, (part, key) in ORDER_EDIT_FIELDS.items():
        e = _edited(edits, field)
        if e is None or part == 'notes':
            continue
        if part == 'customer':
            cust[key] = e['value']
        else:
            addr[key] = e['value']
    if _edited(edits, 'name') is not None:
        # One name for the order: the label and the order bot use the same one.
        addr['name'] = cust['name']
        parts = str(cust['name'] or '').split(' ', 1)
        cust['firstName'] = parts[0]
        cust['lastName'] = parts[1] if len(parts) > 1 else ''
    if _edited(edits, 'company') is not None:
        cust['company'] = addr['company']
    return cust, addr


def apply_order_edits(details: dict, edits) -> dict:
    """``build_order_details`` output with the user's sheet edits on top."""
    edits = edits if isinstance(edits, dict) else {}
    if not edits or not isinstance(details, dict):
        return details
    had_address = isinstance(details.get('shippingAddress'), dict)
    cust, addr = edited_contact(details.get('customer'), details.get('shippingAddress'), edits)
    out = {**details, 'customer': cust}
    if had_address or addr:
        out['shippingAddress'] = addr
    notes = _edited(edits, 'notes')
    if notes is not None:
        out['notes'] = notes['value']
    return out


def order_contact(order) -> tuple[dict, dict]:
    """The order's buyer and shipping address as the marketplace sent them, before edits."""
    from .order_service import build_order_details

    d = build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                            line_items=order.line_items_json)
    return d.get('customer') or {}, d.get('shippingAddress') or {}


def _marketplace_value(order, field: str) -> str:
    part, key = ORDER_EDIT_FIELDS[field]
    if part == 'notes':
        return ''
    cust, addr = order_contact(order)
    return str((cust if part == 'customer' else addr).get(key) or '')


def _clean(field: str, value) -> str:
    if field == 'notes':
        return str(value or '').strip()[:2000]
    return ' '.join(str(value or '').split())[:255]


def set_order_edit(order, field: str, value) -> bool:
    """Set one edit in memory (the caller saves). ``value=None`` goes back to the marketplace value.

    Typing the marketplace value back also drops the edit. Returns True when something changed.
    """
    if field not in ORDER_EDIT_FIELDS:
        raise SheetError('This column cannot be edited.')
    edits = dict(_edits(order))
    before = _edited(edits, field)
    if value is None:
        if field not in edits:
            return False
        edits.pop(field)
    else:
        value = _clean(field, value)
        if before is not None and before['value'] == value:
            return False
        was = before['was'] if before is not None and 'was' in before else _marketplace_value(order, field)
        if value == was:
            if field not in edits:
                return False
            edits.pop(field)
        else:
            edits[field] = {'value': value, 'was': was, 'at': timezone.now().isoformat()}
    order.edits_json = edits
    return True


def _set_tracking(order, user, value):
    from .auto_purchase_jobs import AutoPurchaseError
    from .order_tracking import current_trackings, replace_tracking

    number = ' '.join(str(value or '').split())
    cur = current_trackings(order).order_by('-created_at').first()
    if not number:
        raise AutoPurchaseError('A tracking number cannot be cleared here.')
    if cur is not None and cur.tracking_number == number:
        return False
    replace_tracking(order, user, number, '', cur.id if cur else None)
    return True


def _set_carrier(order, value):
    from .auto_purchase_jobs import AutoPurchaseError
    from .order_tracking import current_trackings

    carrier = ' '.join(str(value or '').split())[:255]
    cur = current_trackings(order).order_by('-created_at').first()
    if cur is None:
        raise AutoPurchaseError('Add a tracking number first.')
    if cur.carrier == carrier:
        return False
    cur.carrier = carrier
    cur.save(update_fields=['carrier'])
    return True


def _set_vendor_po(order, value):
    from .auto_purchase_jobs import set_vendor_order_number
    from .models import OrderPurchaseCheck

    number = ' '.join(str(value or '').split())
    check = OrderPurchaseCheck.objects.filter(order=order).first()
    if check is not None and (check.vendor_order_number or '') == number:
        return False
    set_vendor_order_number(order, number)
    return True


def apply_sheet_changes(store, user, changes) -> dict:
    """Save a batch of cell changes ``[{order_id, field, value}]`` (typed, pasted, cleared or undone).

    Each cell saves on its own: one bad cell does not stop the rest. Returns the ids of the
    orders that changed and an error per cell that did not save.
    """
    from .auto_purchase_jobs import AutoPurchaseError
    from .models import MarketplaceOrder

    if not isinstance(changes, list):
        raise SheetError('Send a list of changes.')
    if len(changes) > MAX_CHANGES:
        raise SheetError(f'Too many cells at once (most {MAX_CHANGES}).')
    ids = set()
    for c in changes:
        try:
            ids.add(str(uuid.UUID(str((c or {}).get('order_id')))))
        except (ValueError, TypeError, AttributeError):
            pass
    orders = {str(o.pk): o for o in MarketplaceOrder.objects.filter(store=store, id__in=ids)}
    dirty, touched, errors, saved = {}, set(), [], 0
    for c in changes:
        c = c if isinstance(c, dict) else {}
        oid, field, value = str(c.get('order_id') or ''), str(c.get('field') or ''), c.get('value')
        order = orders.get(oid)
        try:
            if order is None:
                raise SheetError('Order not found. Reload the page.')
            if field not in SHEET_FIELDS:
                raise SheetError('This column cannot be edited.')
            if field in ORDER_EDIT_FIELDS:
                changed = set_order_edit(order, field, value)
                if changed:
                    dirty[oid] = order
            elif field == 'tracking':
                changed = _set_tracking(order, user, value)
            elif field == 'carrier':
                changed = _set_carrier(order, value)
            else:
                changed = _set_vendor_po(order, value)
        except (SheetError, AutoPurchaseError) as exc:
            errors.append({'order_id': oid, 'field': field, 'detail': str(exc)})
            continue
        saved += 1
        if changed:
            touched.add(oid)
    for order in dirty.values():
        order.save(update_fields=['edits_json', 'updated_at'])
    return {'saved': saved, 'errors': errors, 'touched': sorted(touched)}
