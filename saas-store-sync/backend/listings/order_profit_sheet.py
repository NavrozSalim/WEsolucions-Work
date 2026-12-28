"""Orders "Export Excel" of Reverb and Etsy stores: the owner's monthly sales and purchase sheet.

One sheet per month of the order date, newest month first, each with the columns, formulas, widths and colours of the
owner's own file ("<Store> November 2026 1.xlsx"). One row per item, oldest order first. Shipping and sales tax are the
whole order's, so they are on its first row only. The purchase columns are filled for bought orders; Total sale, Store Fee
(10 %), Earning, Total purchase and Profit are formulas, so a number typed in later counts at once.
"""
from __future__ import annotations

from datetime import date, datetime, timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from .export_xlsx import _customer_name, _workbook_response_bytes
from .models import OrderStatus, PurchaseStatus
from .order_service import build_order_details
from .order_sheet import apply_order_edits

MARKETPLACES = {'reverb': 'Reverb', 'etsy': 'Etsy'}
MONEY = '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'
# (header, column width, number format), A to Z as in the owner's file
COLUMNS = [
    ('S.no', 8.9, None), ('Date', 12, 'm/d/yyyy'), ('Portal', 12.4, None), ('Order', 15.6, None),
    ('Sales Order', 10.1, None), ('Customer', 21, None), ('Payment Method', 14.9, None), ('Sell TID', 15.1, None),
    ('Product', 62.4, None), ('Qty', 9, None), ('Sale Price per unit', 19.1, MONEY), ('Total Shipping', 12, None),
    ('Total Sales Tax', 12.4, None), ('Total sale', 15.6, MONEY), ('Store Fee', 11.4, MONEY),
    ('PayPal / Stripe Fee', 18.4, None), ('Earning', 11.9, MONEY), ('Purchase Price', 18.6, MONEY),
    ('Shipping Purchased', 16.4, None), ('Purchase Tax', 14.1, MONEY), ('Total purchase', 15.9, MONEY),
    ('Profit', 10.9, MONEY), ('Payment Method', 17.4, None), ('Purchase TID', 26.4, None), ('Purchase Store', 17.9, None),
    ('Item #', 19.6, None),
]
_THIN = Side(style='thin')
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_CENTER = Alignment(horizontal='center', vertical='center')
_HEAD_FONT = Font(name='Calibri', size=10, bold=True, color='FFFFFFFF')
_BODY_FONT, _FIXED_FONT = Font(name='Calibri', size=11), Font(name='Calibri', size=10)
_FIXED_COLUMNS = 'AEGHKNOQRTUV'   # numbers, formulas and "Bank": the owner's file has these in size 10
_HEAD_FILL = PatternFill('solid', fgColor='FF7030A0')


def marketplace_code(store) -> str:
    return (getattr(getattr(store, 'marketplace', None), 'code', '') or '').strip().lower()


def is_sale(order) -> bool:
    """Cancelled, refunded and not yet paid orders are no sales; the sheet has no status column that would show it."""
    from .order_file_import import is_waiting_for_payment

    return order.status not in (OrderStatus.CANCELLED, OrderStatus.REFUNDED) and not is_waiting_for_payment(order)


# --------------------------------------------------------------------------- one order

def _cents(value) -> int | None:
    """Cents of a file's money text ('$8.25'); None when it is blank or no number."""
    text = str(value if value is not None else '').replace('$', '').replace(',', '').strip()
    try:
        return int((Decimal(text) * 100).quantize(Decimal('1'))) if text else None
    except (InvalidOperation, ValueError):
        return None


def _amount(cents):
    return None if cents is None else round(cents / 100, 2)


def _raw(order) -> dict:
    return order.raw_response_json if isinstance(order.raw_response_json, dict) else {}


def order_day(order, details) -> date:
    value = (details.get('dates') or {}).get('orderedAt')
    if isinstance(value, datetime):
        return value.date()
    try:
        return datetime.fromisoformat(str(value or '').replace('Z', '+00:00')).date()
    except ValueError:
        pass
    raw = _raw(order)   # Etsy API: seconds since 1970
    try:
        return datetime.fromtimestamp(int(raw.get('created_timestamp') or raw.get('create_timestamp')),
                                      tz=dt_timezone.utc).date()
    except (TypeError, ValueError, OverflowError, OSError):
        return order.created_at.date()


def _qty(item) -> int:
    try:
        return max(1, int(item.get('quantity') or 1))
    except (TypeError, ValueError):
        return 1


def _unit_price(order, item) -> float | None:
    rev = _raw(order).get('_reverb')
    if isinstance(rev, dict) and rev.get('amount_product_subtotal'):
        from .reverb.orders import read_money

        cents = read_money(rev['amount_product_subtotal']).get('amount_cents')   # for all pieces together
        if cents is not None:
            return round(cents / 100 / _qty(item), 2)
    cents = item.get('priceCents') if item.get('priceCents') is not None else item.get('price_cents')
    return _amount(cents)


def _shipping_and_tax(order, details, items) -> tuple[int | None, int | None]:
    """The order's shipping and sales tax in cents; None = not known."""
    from .etsy.orders import _money_to_cents

    raw, totals = _raw(order), details.get('totals') or {}
    shipping, tax = totals.get('shippingCents'), totals.get('taxCents')
    if shipping is None and raw.get('total_shipping_cost'):   # Etsy API
        shipping = _money_to_cents(raw['total_shipping_cost'])
    if tax is None and raw.get('total_tax_cost'):
        tax = _money_to_cents(raw['total_tax_cost'])
    if tax is None:
        tax = _cents(raw.get('taxAmount'))                    # Reverb orders file
    if tax is None and raw.get('fileFormat') == 'etsy':       # Etsy's file has the total with tax only
        paid, without = _cents(raw.get('orderTotalWithTax')), totals.get('totalCents')
        # a cent per piece can be rounding of the unit price
        if paid is not None and without is not None and paid - without > sum(_qty(it) for it in items):
            tax = paid - without
    return shipping, tax


# --------------------------------------------------------------------------- the purchase

def _check(order):
    try:
        return order.purchase_check
    except Exception:   # no purchase check
        return None


def _store_name(line: dict) -> str:
    code = str(line.get('auto_buy_vendor') or line.get('vendor_code') or '').lower()
    for word, name in (('amazon', 'Amazon'), ('ebay', 'eBay')):
        if code.startswith(word):
            return name
    return line.get('vendor_name') or ''


def purchase_cells(check, index: int, item: dict, count: int) -> dict:
    """Purchase columns of one item. ``price`` is per piece. For an order the bot bought, price, shipping and tax add up
    to the vendor's checkout total: what is left of it after the item price and the delivery is the tax."""
    out = {'price': 0, 'shipping': None, 'tax': 0, 'method': '', 'tid': '', 'store': '', 'item': ''}
    if check is None:
        return out
    lines = [ln for ln in check.lines_json or [] if isinstance(ln, dict)]
    if len(lines) == count:
        line = lines[index]
    else:
        sku = str(item.get('sku') or '').strip().upper()
        line = next((ln for ln in lines if sku and str(ln.get('sku') or '').strip().upper() == sku), {})
    out.update(store=_store_name(line), item=line.get('vendor_id') or '')
    if check.purchase_status != PurchaseStatus.PURCHASED:
        return out
    numbers = check.vendor_order_number or ''
    if 'UNREAD' in numbers.upper():   # bought, but the bot could not read the number
        numbers = ''
    own = str(line.get('vendor_order_number') or '')
    if count > 1 and not own and any(ln.get('vendor_order_number') for ln in lines):
        return out   # only the other items of this order were bought
    out['tid'] = own if count > 1 and own and own in numbers else numbers
    out['method'] = str(line.get('paid_with') or '')
    qty, unit = _qty(item), line.get('vendor_price_cents')
    fee = line.get('delivery_fee_cents')
    fee = line.get('shipping_cents') if fee is None else fee
    total = None if check.purchased_manually else line.get('checkout_total_cents')
    out['price'], out['shipping'] = _amount(unit) or 0, _amount(fee)
    if total is not None:
        tax = total - (unit or 0) * qty - (fee or 0)
        if unit is not None and tax >= 0:
            out['tax'] = _amount(tax)
        else:   # cheaper at checkout than on the product page (coupon), or no price from the check
            out['price'] = round((total - (fee or 0)) / 100 / qty, 4)
    return out


# --------------------------------------------------------------------------- the workbook

def _put(ws, row: int, column: int, value):
    cell = ws.cell(row=row, column=column)
    if isinstance(value, str):
        value = ILLEGAL_CHARACTERS_RE.sub(' ', value).strip()
        if value:
            cell.value = value
            cell.data_type = 's'   # a title or name that starts with "=" is text, never a formula
    elif value is not None:
        cell.value = value
    return cell


def _new_sheet(wb, title: str):
    ws = wb.create_sheet(title)
    for i, (head, width, _fmt) in enumerate(COLUMNS, start=1):
        cell = _put(ws, 1, i, head)
        cell.font, cell.fill, cell.alignment, cell.border = _HEAD_FONT, _HEAD_FILL, _CENTER, _BORDER
        ws.column_dimensions[cell.column_letter].width = width
    return ws


def _write_row(ws, r: int, values: dict):
    formulas = {'H': f'=D{r}', 'N': f'=J{r}*K{r}+M{r}+L{r}', 'O': f'=+N{r}*0.1', 'Q': f'=+N{r}-O{r}',
                'U': f'=J{r}*R{r}+S{r}+T{r}', 'V': f'=Q{r}-U{r}'}
    values = {'A': r - 1, 'E': f'S{r - 1:02d}', 'G': 'Bank', **values}
    for i, (_head, _width, fmt) in enumerate(COLUMNS, start=1):
        letter = chr(64 + i)
        cell = _put(ws, r, i, values.get(letter))
        if letter in formulas:
            cell.value = formulas[letter]
        if fmt:
            cell.number_format = fmt
        cell.font = _FIXED_FONT if letter in _FIXED_COLUMNS else _BODY_FONT
        cell.alignment, cell.border = _CENTER, _BORDER


def _month(day: date) -> str:
    return day.strftime('%B %Y')


def build_profit_sheet(orders, store) -> tuple[bytes, str]:
    """(the .xlsx, its file name) for these orders."""
    portal = MARKETPLACES.get(marketplace_code(store), '')
    months = {}
    for order in orders:
        details = apply_order_edits(
            build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                line_items=order.line_items_json, total_cents=order.total_amount_cents),
            order.edits_json)
        day = order_day(order, details)
        months.setdefault((day.year, day.month), []).append((day, order.created_at, order, details))

    wb = Workbook()
    wb.remove(wb.active)
    for key in sorted(months, reverse=True):
        rows = sorted(months[key], key=lambda row: row[:2])
        ws, r = _new_sheet(wb, _month(rows[0][0])), 2
        for day, _created, order, details in rows:
            items = [it for it in details.get('lineItems') or [] if isinstance(it, dict)] or [{}]
            shipping, tax = _shipping_and_tax(order, details, items)
            check, customer = _check(order), _customer_name(details, order.customer_info_json)
            for i, item in enumerate(items):
                bought = purchase_cells(check, i, item, len(items))
                _write_row(ws, r, {
                    'B': day, 'C': portal, 'D': str(order.invoice_number or order.external_order_key or ''),
                    'F': customer, 'I': str(item.get('title') or item.get('name') or ''), 'J': _qty(item),
                    'K': _unit_price(order, item) or 0,
                    'L': None if i else _amount(shipping), 'M': None if i else _amount(tax),
                    'R': bought['price'], 'S': bought['shipping'], 'T': bought['tax'], 'W': bought['method'],
                    'X': bought['tid'], 'Y': bought['store'], 'Z': bought['item'],
                })
                r += 1
    if not months:
        _new_sheet(wb, 'Orders')
    names = [_month(date(y, m, 1)) for y, m in sorted(months)]
    period = names[0] if len(names) == 1 else f'{names[0]} to {names[-1]}' if names else 'Orders'
    safe = ''.join(c if c.isascii() and (c.isalnum() or c in '-_ ') else '_' for c in (store.name or 'store'))[:40].strip()
    return _workbook_response_bytes(wb), f'{safe} {period}.xlsx'
