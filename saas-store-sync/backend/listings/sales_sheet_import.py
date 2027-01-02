"""Orders "Upload order history" of the sheet that "Export Excel" gives a Reverb or Etsy store (``order_profit_sheet``):
the same file goes out and comes in (the owner's wish, 2027-01-02). Every month of the file is read.

The sheet has no delivery address and no SKU, so its orders are kept for the record and never bought. An order that is
not bought in the sheet is left out: as a record it would stop the open order on the marketplace from being bought.
Total sale, Store Fee, Earning, Total purchase and Profit are formulas of the sheet and are not read.
"""
from __future__ import annotations

import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from .order_file_import import (
    SALES_SHEET,
    OrderFileError,
    ParsedFile,
    ParsedOrder,
    _add_history_values,
    _cents,
    _history_columns,
    _marketplace_day,
    _qty,
    _split_name,
)

KNOWN_BY = {'order', 'product', 'purchase tid'}
REQUIRED = ('Order', 'Date', 'Product', 'Qty', 'Sale Price per unit', 'Purchase Price', 'Purchase TID')
EXAMPLE = 'EXAMPLE'   # the template's example row: an order number that starts with it is not read
NO_BUYING = ('This is the sales sheet of Export Excel. It has no delivery address and no SKU, so its orders cannot be '
             'bought. Choose Upload order history to keep them as records.')
_CLOSED = ('cancelled', 'refunded')
_SHIPPED = ('completed', 'shipping complete', 'shipping submitted', 'sent', 'shipped')
# The export's own Status text (``order_status``)
_TRACKING = re.compile(r'tracking (?P<number>[^,(]*\d[^,(]*?)(?: \((?P<carrier>[^)]*)\))?(?:,|$)')
_BOUGHT_ON = re.compile(r'Purchased(?: by you)? on (\d{1,2} [A-Z][a-z]{2} \d{4})')
_ORDER_TOTAL = re.compile(r'order total \$([\d,]+\.\d{2})')


def _head(text: str) -> str:
    return ' '.join(text.split()).casefold()


def is_sales_sheet(rows: list) -> bool:
    return bool(rows) and KNOWN_BY <= {_head(h) for h in rows[0]}


def _amount(raw: str, what: str, where: str) -> Decimal | None:
    """A money cell; None when it is blank. A .csv of the sheet shows 0 as ' $-   '."""
    text = raw.replace('$', '').replace(',', '').strip()
    if text in ('', '-'):
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite() or value < 0:
        raise OrderFileError(f'Row {where}: {what} "{raw}" is not an amount.')
    return value


def parse_sales_sheet(tables: list) -> ParsedFile:
    """``tables``: (name, rows) of every sheet of the file; the ones that are no sales sheet are not read."""
    orders: dict[str, ParsedOrder] = {}
    skipped: list = []
    lines = 0
    for name, rows in tables:
        if not is_sales_sheet(rows):
            continue
        heads = [_head(h) for h in rows[0]]
        index = {h: i for i, h in reversed(list(enumerate(heads))) if h}   # the first column with that name
        missing = [c for c in REQUIRED if c.casefold() not in index]
        if missing:
            raise OrderFileError(f'The sheet "{name}" is missing columns: {", ".join(missing)}. '
                                 'Use the file of Export Excel or Download template.')
        # "Payment Method" is there twice: how the customer paid, and after the purchase price how the vendor was paid.
        after = index['purchase price'] + 1
        if 'payment method' in heads[after:]:
            index['paid with'] = heads.index('payment method', after)
        history_cols = _history_columns(index)
        for number, row in enumerate(rows[1:], start=2):

            def g(col, _row=row, _index=index):
                i = _index.get(col.casefold())
                return _row[i].strip() if i is not None and i < len(_row) else ''

            order_id = g('Order')
            if order_id.upper().startswith(EXAMPLE):
                continue
            if not order_id:
                if g('Product'):    # else an empty row, or the totals under the list
                    skipped.append((number, f'"{name}": no order number'))
                continue
            order = orders.get(order_id)
            if order is None:
                order = orders[order_id] = _new_order(order_id, g)
            _add_row(order, g, f'{number} of "{name}"')
            _add_history_values(order, g, history_cols)
            lines += 1

    taken, not_bought = [], []
    for order in orders.values():
        if order.status_raw or any(ln['sheet']['bought'] for ln in order.purchase):
            if not any(ln['sheet']['bought'] for ln in order.purchase):
                order.purchase = []
            taken.append(order)
        else:
            not_bought.append(order.order_id)
    return ParsedFile(file_format=SALES_SHEET, orders=taken, line_count=lines, skipped=skipped, not_bought=not_bought)


def _new_order(order_id: str, g) -> ParsedOrder:
    first, last = _split_name(g('Customer'))
    return ParsedOrder(
        order_id=order_id, marketplace=g('Portal'), currency='USD',
        customer={'firstName': first, 'lastName': last, 'name': ' '.join(g('Customer').split()), 'email': '', 'phone': '',
                  'company': '', 'shippingAddress': {}},
    )


def _add_row(order: ParsedOrder, g, where: str) -> None:
    """One row of the sheet: an item of the order, and how it was bought."""
    qty = _qty(g('Qty'), where)
    status = [part.strip() for part in g('Status').split(' · ')]
    price = _amount(g('Sale Price per unit'), 'Sale Price per unit', where) or Decimal('0')
    total = _ORDER_TOTAL.search(g('Status'))
    if not price and total and not order.lines:   # cancelled or refunded: the sheet counts 0 and says the total here
        price = Decimal(total[1].replace(',', '')) / qty
    price = price.quantize(Decimal('0.01'))
    order.lines.append({
        'sku': '', 'title': g('Product'), 'quantity': qty, 'unit_price': price, 'commission': None,
        'shipping': _amount(g('Total Shipping'), 'Total Shipping', where), 'line_ref': '',
    })
    order.ordered_at = order.ordered_at or _marketplace_day(g('Date'), month_first=True)
    tax = _amount(g('Total Sales Tax'), 'Total Sales Tax', where)
    if tax is not None:
        order.extra['taxAmount'] = str(Decimal(order.extra.get('taxAmount') or '0') + tax)
    if status[0].casefold().startswith(_CLOSED + _SHIPPED):
        order.status_raw = order.status_raw or status[0]
    for part in status:
        found = _TRACKING.match(part)
        if found and found['number'].strip().casefold() not in (t.casefold() for t, _ in order.trackings):
            order.trackings.append((found['number'].strip()[:255], (found['carrier'] or '').strip()[:255]))
        found = _BOUGHT_ON.match(part)
        if found and not order.purchased_on:
            try:
                order.purchased_on = datetime.strptime(found[1], '%d %b %Y').date()
            except ValueError:
                pass

    cost, tid = _amount(g('Purchase Price'), 'Purchase Price', where), ' '.join(g('Purchase TID').split())[:255]
    fee = _amount(g('Shipping Purchased'), 'Shipping Purchased', where)
    vendor_tax = _amount(g('Purchase Tax'), 'Purchase Tax', where)
    order.purchase.append({
        'sku': '', 'title': g('Product'), 'quantity': qty,
        'unit_sale_cents': _cents(price), 'sale_cents': _cents(price * qty),
        'vendor_code': '', 'vendor_name': g('Purchase Store')[:100], 'vendor_id': g('Item #')[:100], 'vendor_url': '',
        'vendor_price_cents': _cents(cost), 'cost_cents': None if cost is None else _cents(cost * qty),
        'vendor_order_number': tid, 'result': 'ok', 'message': '',
        # The purchase columns as they are in the sheet: the next Export Excel gives the same ones back.
        'sheet': {
            'bought': bool(tid or cost or any(part.startswith('Purchased') for part in status)),
            'price': float(cost or 0), 'shipping': None if fee is None else float(fee), 'tax': float(vendor_tax or 0),
            'method': g('paid with')[:40],
        },
    })


def orders_of_store(store, parsed: ParsedFile) -> None:
    """Keep the rows of this store's marketplace (the Portal column; empty is fine too) and add the vendor links."""
    from stores.credentials import marketplace_kind

    kind = marketplace_kind(store.marketplace)
    mine = [o for o in parsed.orders if not o.marketplace or kind in o.marketplace.casefold()]
    others = len(parsed.orders) - len(mine)
    if others and not mine:
        raise OrderFileError(f'The Portal column says {parsed.orders[0].marketplace}, but {store.name} is on '
                             f'{store.marketplace.name}. Nothing was added.')
    if others:
        parsed.skipped.append((0, f'{others} order(s) of another Portal'))
    parsed.orders = mine
    for order in mine:
        order.marketplace = store.marketplace.name
        for line in order.purchase:
            _add_link(store, line)


def _add_link(store, line: dict) -> None:
    """The link of the item that was bought, for the Source column. Only for US stores."""
    from .auto_purchase_jobs import AutoPurchaseError
    from .order_item_links import parse_item

    if store.region != 'USA' or not line['vendor_id']:
        return
    try:
        vendor, _item, url = parse_item(line['vendor_id'])
    except AutoPurchaseError:
        return
    if vendor in line['vendor_name'].casefold():
        line.update(vendor_url=url, vendor_code=vendor, auto_buy_vendor=vendor)
