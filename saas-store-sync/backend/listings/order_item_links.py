"""Orders "Add item ID": the user says which Amazon or eBay item a "Not mapped" SKU is.

The user types an ASIN or an eBay item number (or pastes the item's link); the app builds the vendor link from it:
https://www.amazon.com/dp/<ASIN> or https://www.ebay.com/itm/<item number>. It is kept per store and SKU
(``OrderItemLink``), so every later order with that SKU is found too, and it is used for checking and buying orders only:
no catalog product is made, so the price and stock sync never touches the listing. A catalog product with a vendor link
always goes first. US vendors only.

"Add alternative": a SKU can have more items, in order. The check buys the first that is in stock and makes money
(``pick_item`` in ``auto_purchase_check``).
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from django.db import transaction

from .auto_purchase_check import _AUTO_BUY_CODES, AUTO_BUY_LABELS, LINE_NOT_MAPPED, queue_purchase_checks
from .auto_purchase_jobs import AutoPurchaseError
from .models import PURCHASE_LOCKED, OrderItemLink, OrderPurchaseCheck, OrderStatus

ASIN = re.compile(r'^(B[0-9A-Z]{9}|[0-9]{9}[0-9X])$')   # books have their ISBN
EBAY_ITEM = re.compile(r'^[0-9]{11,15}$')
_AMAZON_PATH = re.compile(r'/(?:dp|gp/product|gp/aw/d)/([0-9A-Z]{10})(?:/|$)', re.I)
_EBAY_PATH = re.compile(r'/itm/(?:[^/]+/)?([0-9]{11,15})(?:/|$)')
MAX_ITEMS = 5   # of one SKU; ``MAX_ITEMS`` in ItemIdModal.jsx is the same
WHAT_TO_TYPE = 'Type an Amazon ASIN (10 letters and numbers, like B0ABCD1234) or an eBay item number (12 digits).'


def _link(vendor: str, item_id: str, variation: str = '') -> tuple[str, str, str]:
    if vendor == 'amazon':
        return vendor, item_id, f'https://www.amazon.com/dp/{item_id}'
    return vendor, item_id, f'https://www.ebay.com/itm/{item_id}' + (f'?var={variation}' if variation else '')


def parse_item(text) -> tuple[str, str, str]:
    """(auto-buy vendor, item id, vendor link) of what the user typed. Raises AutoPurchaseError when it is no item."""
    text = ''.join(str(text or '').split())
    if ASIN.match(text.upper()):
        return _link('amazon', text.upper())
    if EBAY_ITEM.match(text):
        return _link('ebay', text)
    if '/' in text:
        try:
            url = urlparse(text if '://' in text else f'https://{text}')
            host = (url.hostname or '').lower()
        except ValueError:
            raise AutoPurchaseError(WHAT_TO_TYPE, 400)
        if host == 'amazon.com' or host.endswith('.amazon.com'):
            found = _AMAZON_PATH.search(url.path)
            if found and ASIN.match(found.group(1).upper()):
                return _link('amazon', found.group(1).upper())
        elif host == 'ebay.com' or host.endswith('.ebay.com'):
            found = _EBAY_PATH.search(url.path)
            if found:   # the chosen size or colour of a listing with variations is kept
                variation = (parse_qs(url.query).get('var') or [''])[0]
                return _link('ebay', found.group(1), variation if variation.isdigit() and int(variation) else '')
        else:
            raise AutoPurchaseError('Only links of www.amazon.com and www.ebay.com can be used. ' + WHAT_TO_TYPE, 400)
    raise AutoPurchaseError(WHAT_TO_TYPE, 400)


def find_item_link(store, candidates):
    """The saved item of the first of these SKUs that has one, or None."""
    keys = [c.upper() for c in candidates if c]
    if not keys:
        return None
    links = {link.sku: link for link in OrderItemLink.objects.filter(store=store, sku__in=keys)}
    return next((links[k] for k in keys if k in links), None)


def link_vendor(store, vendor_code: str):
    """The catalog vendor of an auto-buy vendor: the one this store has fees for, else any. None when there is none."""
    from vendor.models import Vendor

    vendors = Vendor.objects.filter(code__in=_AUTO_BUY_CODES[vendor_code])
    return vendors.filter(store_vendor_price_settings__store=store).first() or vendors.order_by('code').first()


def _same_sku_orders(store, skus: set) -> list:
    """Open orders of the store, not bought, with one of these SKUs on a line that is not mapped or uses a typed item."""
    checks = (
        OrderPurchaseCheck.objects.filter(order__store=store, order__is_history=False)
        .exclude(order__status__in=[OrderStatus.CANCELLED, OrderStatus.REFUNDED, OrderStatus.SHIPPING_COMPLETE])
        .exclude(purchase_status__in=PURCHASE_LOCKED)
        .values_list('order_id', 'lines_json')
    )
    return [order_id for order_id, lines in checks if _open_lines(lines).keys() & skus]


def _open_lines(lines) -> dict:
    """{SKU: line} of the lines the user can say the item of."""
    return {
        str(ln.get('sku') or '').strip().upper(): ln for ln in lines or []
        if isinstance(ln, dict) and (ln.get('result') == LINE_NOT_MAPPED or ln.get('linked'))
    }


def _show_items(order_ids, saved: dict) -> None:
    """Put the saved items on the orders' lines at once, so the page shows them while the orders are checked again."""
    for check in OrderPurchaseCheck.objects.select_for_update().filter(order_id__in=order_ids):
        for line in check.lines_json or []:
            items = saved.get(str(line.get('sku') or '').strip().upper())
            if items and (line.get('result') == LINE_NOT_MAPPED or line.get('linked')):
                line.update(linked=True, link_items=items)
        check.save(update_fields=['lines_json'])


def save_item_links(order, user, items) -> str:
    """Save ``items`` ([{'sku', 'item', 'alternatives': [...]}, ...]) of an order and check it again, with every open order
    of the same SKU. Without ``alternatives`` the SKU keeps the ones it has.

    Returns the message for the user; raises AutoPurchaseError and saves nothing when one item is wrong.
    """
    from stores.auto_buy import auto_buy_vendor_codes

    store = order.store
    check = OrderPurchaseCheck.objects.filter(order=order).first()
    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        raise AutoPurchaseError(f'This order is {order.status}.', 409)
    if check is None:
        raise AutoPurchaseError('This order is not checked yet. Click Recheck first.', 409)
    if check.purchase_status in PURCHASE_LOCKED:
        raise AutoPurchaseError('This order is being bought or is already bought.', 409)
    items = [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
    if not items:
        raise AutoPurchaseError(WHAT_TO_TYPE, 400)
    buys_from, lines, new = auto_buy_vendor_codes(store), _open_lines(check.lines_json), {}
    for it in items:
        sku = str(it.get('sku') or '').strip().upper()
        if not sku:
            raise AutoPurchaseError('This item has no SKU, so the app cannot keep its item ID. Buy it by hand and click '
                                    'Mark as purchased.', 400)
        if sku not in lines:
            raise AutoPurchaseError('This order has changed. Reload the page.', 409)
        others = it.get('alternatives')
        found = [parse_item(text) for text in [it.get('item'), *(others if isinstance(others, list) else [])]]
        if len(found) > MAX_ITEMS:
            raise AutoPurchaseError(f'A SKU can have {MAX_ITEMS} items at most.', 400)
        for n, (vendor, item_id, url) in enumerate(found):
            label = AUTO_BUY_LABELS[vendor]
            if vendor not in buys_from:
                raise AutoPurchaseError(f'{item_id} is an item of {label}, but this store does not buy from {label}. Add it '
                                        "on the store's Auto Purchasing step first.", 400)
            if link_vendor(store, vendor) is None:
                raise AutoPurchaseError(f'{label} is not set up as a vendor in this app yet.', 400)
            if url in [f[2] for f in found[:n]]:
                raise AutoPurchaseError(f'{item_id} is there twice. An alternative has to be another item.', 400)
        rows = [{'vendor': vendor, 'item_id': item_id, 'url': url} for vendor, item_id, url in found]
        new[sku] = {**rows[0], 'created_by': user}
        if isinstance(others, list):
            new[sku]['alternatives'] = rows[1:]
    with transaction.atomic():
        saved = {}
        for sku, fields in new.items():
            link, _ = OrderItemLink.objects.update_or_create(store=store, sku=sku, defaults=fields)
            if any(a['url'] == link.url for a in link.alternatives):   # an alternative that was made the first item
                link.alternatives = [a for a in link.alternatives if a['url'] != link.url]
                link.save(update_fields=['alternatives', 'updated_at'])
            saved[sku] = link.items()
        ids = {order.id, *_same_sku_orders(store, set(new))}
        _show_items(ids, saved)
        queued = queue_purchase_checks(store, ids)['queued']
    others = queued - 1
    more = f' and {others} more order{"s" if others != 1 else ""} with the same SKU' if others > 0 else ''
    return f'Saved. Checking this order{more} again.'
