"""Orders "Add item ID": the user says which Amazon or eBay item a "Not mapped" SKU is.

The user types an ASIN or an eBay item number (or pastes the item's link); the app builds the vendor link from it:
https://www.amazon.com/dp/<ASIN> or https://www.ebay.com/itm/<item number>. It is kept per store and SKU
(``OrderItemLink``), so every later order with that SKU is found too, and it is used for checking and buying orders only:
no catalog product is made, so the price and stock sync never touches the listing. A catalog product with a vendor link
goes before it. US vendors only.

"Add alternative": a SKU can have more items, in order. The check buys the first that is in stock and makes money
(``pick_item`` in ``auto_purchase_check``). A catalog product that is out of stock or became another product can have
alternatives too: it stays in the list (``CATALOG``), first unless the user puts an alternative before it.
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs, urlparse

from django.db import transaction

from .auto_purchase_check import (
    _AUTO_BUY_CODES,
    AUTO_BUY_LABELS,
    LINE_NOT_MAPPED,
    can_say_item,
    catalog_item,
    queue_purchase_checks,
)
from .auto_purchase_jobs import AutoPurchaseError
from .models import PURCHASE_LOCKED, OrderItemLink, OrderPurchaseCheck, OrderStatus

ASIN = re.compile(r'^(B[0-9A-Z]{9}|[0-9]{9}[0-9X])$')   # books have their ISBN
EBAY_ITEM = re.compile(r'^[0-9]{11,15}$')
_AMAZON_PATH = re.compile(r'/(?:dp|gp/product|gp/aw/d)/([0-9A-Z]{10})(?:/|$)', re.I)
_EBAY_PATH = re.compile(r'/itm/(?:[^/]+/)?([0-9]{11,15})(?:/|$)')
MAX_ITEMS = 5   # of one SKU; ``MAX_ITEMS`` in ItemIdModal.jsx is the same
CATALOG = 'catalog'   # what the page sends for the SKU's catalog product; the same word as in ItemIdModal.jsx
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
    """Open orders of the store, not bought, with one of these SKUs on a line the user can say the item of."""
    checks = (
        OrderPurchaseCheck.objects.filter(order__store=store, order__is_history=False)
        .exclude(order__status__in=[OrderStatus.CANCELLED, OrderStatus.REFUNDED, OrderStatus.SHIPPING_COMPLETE])
        .exclude(purchase_status__in=PURCHASE_LOCKED)
        .only('order_id', 'lines_json', 'purchase_status', 'purchase_error')
    )
    return [check.order_id for check in checks if _open_lines(check).keys() & skus]


def _sku(line: dict) -> str:
    return str(line.get('sku') or '').strip().upper()


def _open_lines(check) -> dict:
    """{SKU: line} of the lines the user can say the item of."""
    return {_sku(ln): ln for ln in check.lines_json or [] if isinstance(ln, dict) and can_say_item(check, ln)}


def _has_catalog(line: dict) -> bool:
    """The SKU of this line has a catalog product with a vendor link."""
    if line.get('linked'):
        return any(it.get('catalog') for it in line.get('link_items') or [])
    return line.get('result') != LINE_NOT_MAPPED


def _show_items(order_ids, saved: dict) -> None:
    """Put the saved items on the orders' lines at once, so the page shows them while the orders are checked again."""
    for check in OrderPurchaseCheck.objects.select_for_update().filter(order_id__in=order_ids):
        for line in check.lines_json or []:
            link = saved.get(_sku(line))
            if link is None or not can_say_item(check, line):
                continue
            product = catalog_item(line) if _has_catalog(line) else None
            items = [product if it.get('catalog') else it for it in link.items(mapped=product is not None)]
            if any(not it.get('catalog') for it in items):
                line.update(linked=True, link_items=items)
            else:   # the last alternative was removed: only the catalog product is left
                line.pop('linked', None)
                line.pop('link_items', None)
        check.save(update_fields=['lines_json'])


def _first_twice(urls: list) -> int | None:
    return next((n for n, url in enumerate(urls) if url in urls[:n]), None)


def _plain_url(url: str) -> str:
    """The link as the app would build it, to see that a typed item is the catalog product itself."""
    try:
        return parse_item(url)[2]
    except AutoPurchaseError:
        return url


def save_item_links(order, user, items) -> str:
    """Save ``items`` ([{'sku', 'item', 'alternatives': [...]}, ...]) of an order and check it again, with every open order
    of the same SKU. Without ``alternatives`` the SKU keeps the ones it has. For a SKU with a catalog product one of them is
    ``CATALOG``, where that product stands in the order; it goes first when it is not there.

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
    buys_from, lines, new = auto_buy_vendor_codes(store), _open_lines(check), {}
    for it in items:
        sku = str(it.get('sku') or '').strip().upper()
        if not sku:
            raise AutoPurchaseError('This item has no SKU, so the app cannot keep its item ID. Buy it by hand and click '
                                    'Mark as purchased.', 400)
        if sku not in lines:
            raise AutoPurchaseError('This order has changed. Reload the page.', 409)
        others = it.get('alternatives')
        typed = [it.get('item'), *(others if isinstance(others, list) else [])]
        mapped = _has_catalog(lines[sku])
        if mapped:
            typed = typed if CATALOG in typed else [CATALOG, *(t for t in typed if t)]
            product = (CATALOG, '', _plain_url(catalog_item(lines[sku])['url']))
        found = [product if mapped and text == CATALOG else parse_item(text) for text in typed]
        if len(found) > MAX_ITEMS:
            raise AutoPurchaseError(f'A SKU can have {MAX_ITEMS} items at most.', 400)
        twice = _first_twice([url for _, _, url in found])
        if twice is not None:
            item_id = found[twice][1] or next(f[1] for f in found if f[2] == found[twice][2])
            raise AutoPurchaseError(f'{item_id} is there twice. An alternative has to be another item.', 400)
        for vendor, item_id, _ in found:
            if vendor == CATALOG:
                continue
            label = AUTO_BUY_LABELS[vendor]
            if vendor not in buys_from:
                raise AutoPurchaseError(f'{item_id} is an item of {label}, but this store does not buy from {label}. Add it '
                                        "on the store's Auto Purchasing step first.", 400)
            if link_vendor(store, vendor) is None:
                raise AutoPurchaseError(f'{label} is not set up as a vendor in this app yet.', 400)
        rows = [{'catalog': True} if vendor == CATALOG else {'vendor': vendor, 'item_id': item_id, 'url': url}
                for vendor, item_id, url in found]
        if mapped:
            new[sku] = {'alternatives': rows if len(rows) > 1 else [], 'created_by': user}
            continue
        new[sku] = {**rows[0], 'created_by': user}
        if isinstance(others, list):
            new[sku]['alternatives'] = rows[1:]
    with transaction.atomic():
        saved = {}
        for sku, fields in new.items():
            link, _ = OrderItemLink.objects.update_or_create(store=store, sku=sku, defaults=fields)
            if link.url and any(a.get('url') == link.url for a in link.alternatives):   # was made the first item
                link.alternatives = [a for a in link.alternatives if a.get('url') != link.url]
                link.save(update_fields=['alternatives', 'updated_at'])
            saved[sku] = link
            if not link.url and not link.alternatives:
                OrderItemLink.objects.filter(pk=link.pk).delete()
        ids = {order.id, *_same_sku_orders(store, set(new))}
        _show_items(ids, saved)
        queued = queue_purchase_checks(store, ids)['queued']
    others = queued - 1
    more = f' and {others} more order{"s" if others != 1 else ""} with the same SKU' if others > 0 else ''
    return f'Saved. Checking this order{more} again.'
