"""Orders "Export Excel" of Reverb and Etsy stores: the owner's monthly sales and purchase sheet.

One sheet per month of the order date, newest month first, each with the columns, formulas, widths and colours of the
owner's own file ("<Store> November 2026 1.xlsx"). One row per item, oldest order first. Shipping and sales tax are the
whole order's, so they are on its first row only. The purchase columns are filled for bought orders; Total sale, Store Fee
(10 %), Earning, Total purchase and Profit are formulas, so a number typed in later counts at once.

The last column, Status, says where the order is: in the Orders page's words, with the details behind it. Cancelled,
refunded and not yet paid orders are in the sheet too, with a sale of 0 (their total is in the Status text), so the sums of
the money columns stay right.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date
from decimal import Decimal, InvalidOperation

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from .export_xlsx import _customer_name, _workbook_response_bytes
from .models import OrderStatus, PurchaseCheckStatus, PurchaseStatus, TrackingStatus
from .order_service import _order_dates, build_order_details
from .order_sheet import apply_order_edits
from .us_order_status import LABELS, UPLOAD_FAILED, UPLOADED, has_us_statuses, us_status

MARKETPLACES = {'reverb': 'Reverb', 'etsy': 'Etsy'}
MONEY = '_("$"* #,##0.00_);_("$"* \\(#,##0.00\\);_("$"* "-"??_);_(@_)'
# (header, column width, number format): A to Z as in the owner's file, then the status
COLUMNS = [
    ('S.no', 8.9, None), ('Date', 12, 'm/d/yyyy'), ('Portal', 12.4, None), ('Order', 15.6, None),
    ('Sales Order', 10.1, None), ('Customer', 21, None), ('Payment Method', 14.9, None), ('Sell TID', 15.1, None),
    ('Product', 62.4, None), ('Qty', 9, None), ('Sale Price per unit', 19.1, MONEY), ('Total Shipping', 12, None),
    ('Total Sales Tax', 12.4, None), ('Total sale', 15.6, MONEY), ('Store Fee', 11.4, MONEY),
    ('PayPal / Stripe Fee', 18.4, None), ('Earning', 11.9, MONEY), ('Purchase Price', 18.6, MONEY),
    ('Shipping Purchased', 16.4, None), ('Purchase Tax', 14.1, MONEY), ('Total purchase', 15.9, MONEY),
    ('Profit', 10.9, MONEY), ('Payment Method', 17.4, None), ('Purchase TID', 26.4, None), ('Purchase Store', 17.9, None),
    ('Item #', 19.6, None), ('Status', 70, None),
]
STATUS_COLUMN = 'AA'
_THIN = Side(style='thin')
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_CENTER = Alignment(horizontal='center', vertical='center')
_LEFT = Alignment(horizontal='left', vertical='center')   # a long status is read from its start
_HEAD_FONT = Font(name='Calibri', size=10, bold=True, color='FFFFFFFF')
_BODY_FONT, _FIXED_FONT = Font(name='Calibri', size=11), Font(name='Calibri', size=10)
_FIXED_COLUMNS = 'AEGHKNOQRTUV'   # numbers, formulas and "Bank": the owner's file has these in size 10
_HEAD_FILL = PatternFill('solid', fgColor='FF7030A0')


def marketplace_code(store) -> str:
    return (getattr(getattr(store, 'marketplace', None), 'code', '') or '').strip().lower()


def is_sale(order) -> bool:
    """Cancelled, refunded and not yet paid orders bring no money: they are listed with a sale of 0."""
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


def order_day(order) -> date:
    """The day in the Date column, in the store's own time (US stores: New York). The export's date filter goes by it too."""
    from .auto_purchase_jobs import stamp_day
    from .order_file_import import store_timezone

    raw, tz_name = _raw(order), store_timezone(order.store)
    return (stamp_day(_order_dates(raw).get('orderedAt'), tz_name)
            or stamp_day(raw.get('created_timestamp') or raw.get('create_timestamp'), tz_name)   # Etsy API
            or stamp_day(order.created_at, tz_name))


def without_date(order) -> bool:
    """An order of an orders file that had no order date: its Date stays empty, the day it came into the app is not its date."""
    from .order_file_import import SOURCE

    raw = _raw(order)
    return raw.get('source') == SOURCE and not _order_dates(raw).get('orderedAt')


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


# The bot's own log: "pay with the card ending in 1234", "review page pays with the card ending in 1234", "store X, pays
# with its card ending in 1234".
_JOB_CARD = re.compile(r'\bpays? with (?:the|its) card ending in (\d{4})\b')


def _paid_in_job(check, run) -> str:
    """What the laptop paid this order with, from its saved job: 'Card-1234', '' when the job does not say it for sure.
    For orders bought before the bot sent the card with its result, and orders that were marked Purchased meanwhile."""
    from .auto_purchase_jobs import _may_have_paid, split_order_numbers

    rows = [r for r in (run.done_rows or []) + (run.remaining_rows or []) if r.get('status') == 'purchased']
    if check.purchased_manually:    # the person may have bought it elsewhere: only when it is the laptop's own order
        mine = set(split_order_numbers(check.vendor_order_number))
        rows = [r for r in rows if mine & set(split_order_numbers(r.get('vendor_order_number')))]
        if not rows:
            return ''
    elif not rows and not _may_have_paid(run, []):  # found by Recheck order ID: the job stopped after it had paid
        return ''
    sent = next((str(r['paid_with']).strip()[:40] for r in rows if str(r.get('paid_with') or '').strip()), '')
    cards = set(_JOB_CARD.findall(f'{run.stdout}\n{run.log_text}'))
    return sent or (f'Card-{cards.pop()}' if len(cards) == 1 else '')


def paid_in_jobs(orders) -> dict:
    """{order id: what it was paid with} for the bought orders that do not say it themselves."""
    from stores.models import AutoOrderRun

    checks = {}
    for order in orders:
        check = _check(order)
        if (check is not None and check.purchase_status == PurchaseStatus.PURCHASED and check.purchase_run_id
                and not all(ln.get('paid_with') for ln in check.lines_json or [{}] if isinstance(ln, dict))):
            checks[check.purchase_run_id] = check
    runs = AutoOrderRun.objects.filter(id__in=list(checks), kind=AutoOrderRun.Kind.PURCHASE).only(
        'id', 'stdout', 'log_text', 'done_rows', 'remaining_rows', 'exit_code') if checks else []
    return {checks[run.id].order_id: _paid_in_job(checks[run.id], run) for run in runs}


def purchase_cells(check, index: int, item: dict, count: int, paid: str = '') -> dict:
    """Purchase columns of one item. ``paid``: what the laptop's job says, for a line without it. ``price`` is per piece. For an order the bot bought, price, shipping and tax add up
    to the vendor's checkout total: what is left of it after the item price and the delivery is the tax.
    ``bought``: this item is bought; ``line``: what the check knows about it."""
    out = {'price': 0, 'shipping': None, 'tax': 0, 'method': '', 'tid': '', 'store': '', 'item': '',
           'bought': False, 'line': {}}
    if check is None:
        return out
    lines = [ln for ln in check.lines_json or [] if isinstance(ln, dict)]
    if len(lines) == count:
        line = lines[index]
    else:
        sku = str(item.get('sku') or '').strip().upper()
        line = next((ln for ln in lines if sku and str(ln.get('sku') or '').strip().upper() == sku), {})
    out.update(store=_store_name(line), item=line.get('vendor_id') or '', line=line)
    if check.purchase_status != PurchaseStatus.PURCHASED:
        return out
    numbers = check.vendor_order_number or ''
    if 'UNREAD' in numbers.upper():   # bought, but the bot could not read the number
        numbers = ''
    own = str(line.get('vendor_order_number') or '')
    sheet = line.get('sheet')
    if sheet:   # uploaded with this sheet (``sales_sheet_import``): its own purchase columns
        if sheet['bought']:
            out.update({k: sheet[k] for k in ('bought', 'price', 'shipping', 'tax', 'method')})
            out['tid'] = numbers if count == 1 else own if own in numbers else ''
        return out
    if count > 1 and not own and any(ln.get('vendor_order_number') for ln in lines):
        return out   # only the other items of this order were bought
    out['bought'] = True
    out['tid'] = own if count > 1 and own and own in numbers else numbers
    out['method'] = str(line.get('paid_with') or '') or paid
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


# --------------------------------------------------------------------------- the status

_MARKETPLACE_WORDS = {
    OrderStatus.CANCELLED: 'Cancelled', OrderStatus.REFUNDED: 'Refunded', OrderStatus.SENT: 'Sent',
    OrderStatus.SHIPPING_SUBMITTED: 'Shipping submitted', OrderStatus.SHIPPING_COMPLETE: 'Shipping complete',
}
NOT_THIS_ITEM = 'This item is not bought, only the others of the order'
_NO_TRACKING_WORDS = {
    TrackingStatus.NOT_SHIPPED: 'not shipped by the vendor yet', TrackingStatus.CANCELLED: 'cancelled at the vendor',
    TrackingStatus.FAILED: 'tracking could not be read',
}


def _short(text, limit: int = 250) -> str:
    text = ' '.join(str(text or '').split())
    return text if len(text) <= limit else text[:limit - 3].rstrip() + '...'


def _day_text(value) -> str:
    try:
        day = value if isinstance(value, date) else date.fromisoformat(str(value or '')[:10])
    except ValueError:
        return ''
    return f'{day.day} {day:%b %Y}'


def _arrival(saved) -> str:
    """'arriving 4 Jan 2027', 'arriving 5 Jan 2027 to 8 Jan 2027' or 'delivered 30 Dec 2026': what the vendor's page said."""
    first, last = (_day_text((saved or {}).get(k)) for k in ('first', 'last'))
    if not first:
        return ''
    if saved.get('delivered'):
        return f'delivered {first}'
    return f'arriving {first}' + (f' to {last}' if last and last != first else '')


def _trackings(order, bought: dict) -> list[str]:
    """'tracking 9400 1 (USPS), arriving 4 Jan 2027, on Reverb' for each number of this item: the vendor's, then the ones
    only sent."""
    portal = MARKETPLACES.get(marketplace_code(order.store), 'the marketplace')
    sent = {s.tracking_number.casefold(): s for s in order.shipments.all() if s.tracking_number and s.status != 'failed'}
    out = []
    for t in order.trackings.all():
        if t.replaced_at is not None:
            continue
        shipment = sent.pop(t.tracking_number.casefold(), None)
        if bought['tid'] and t.vendor_order_number and t.vendor_order_number not in bought['tid']:
            continue   # the package of another item
        done = shipment is not None or t.upload_status in UPLOADED
        where = f', on {portal}' if done else f', upload to {portal} failed' if t.upload_status in UPLOAD_FAILED else ''
        out.append((t.tracking_number, t.carrier, _arrival(t.arrival), where))
    out += [(s.tracking_number, s.carrier, '', f', on {portal}') for s in sent.values()]
    return [f'tracking {number}' + (f' ({carrier})' if carrier else '') + (f', {arrives}' if arrives else '') + where
            for number, carrier, arrives, where in out]


def _buying(order, check, bought: dict, is_open: bool, newer_day: bool = False) -> list[str]:
    """What the bot, or the user, did to buy this item. ``newer_day``: the vendor's page gave the arrival day since then,
    so the day of the checkout is left out."""
    from .auto_purchase_check import DELIVERY_PREFERRED_DAYS
    from .auto_purchase_jobs import may_be_paid
    from .order_file_import import store_today
    from .remove_orders import is_bought_before

    if check is None:
        return []
    state, line = check.purchase_status, bought['line']
    if state == PurchaseStatus.PURCHASED:
        note = [f'note: {_short(check.purchase_error)}'] if check.purchase_error else []
        if not bought['bought']:
            return [NOT_THIS_ITEM, *note]
        when = _day_text(store_today(order.store, check.purchased_at)) if check.purchased_at else ''
        out = ['Purchased' + (' by you' if check.purchased_manually else '') + (f' on {when}' if when else '')]
        arrives = '' if check.purchased_manually or newer_day else _day_text(line.get('delivery_date'))
        if arrives:
            days = line.get('delivery_days')
            late = isinstance(days, int) and days > DELIVERY_PREFERRED_DAYS
            out.append(f'expected delivery {arrives}' + (f' (later than {DELIVERY_PREFERRED_DAYS} days)' if late else ''))
        return out + note
    if state in (PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING):
        return ['Waiting to buy' if state == PurchaseStatus.QUEUED else 'Buying now']
    if is_bought_before(check):
        return [_short(check.purchase_error)]
    if state == PurchaseStatus.FAILED and (is_open or may_be_paid(check)):
        return ['Purchase failed' + (f': {_short(check.purchase_error)}' if check.purchase_error else '')]
    if not is_open:
        return []
    if check.status == PurchaseCheckStatus.CHECKING:
        return ['Checking']
    if check.status == PurchaseCheckStatus.BUYABLE:
        return ['Ready to buy, not bought yet']
    return ['Cannot be bought: ' + (_short('; '.join(str(r) for r in check.reasons or [])) or 'blocked')]


def order_status(order, check, bought: dict, total_cents: int | None) -> str:
    """The Status column of one item, most important first: 'Purchased on 12 Dec 2026 · expected delivery 18 Dec 2026 · ...'.
    In a US store that buys by itself it starts with the order's status on the Orders page ('Completed · Purchased on ...')."""
    from .order_file_import import is_waiting_for_payment

    word = 'Not paid yet' if is_waiting_for_payment(order) else _MARKETPLACE_WORDS.get(order.status, '')
    parts = [word] if word else []
    if total_cents and not is_sale(order):
        parts.append(f'order total ${total_cents / 100:,.2f}')
    if order.refunded_amount_cents and order.status != OrderStatus.REFUNDED:
        parts.append(f'partly refunded ${order.refunded_amount_cents / 100:,.2f}')
    trackings = _trackings(order, bought)
    waits = (check.tracking_arrival or {}) if bought['bought'] else {}      # not shipped yet
    if bought['bought'] and bought['tid'] and waits.get('vendor_order_number', '') not in bought['tid']:
        waits = {}      # the package of another item
    arrives = _arrival(waits)
    newer_day = bool(arrives) or any(', arriving ' in t or ', delivered ' in t for t in trackings)
    buying = _buying(order, check, bought, is_open=not word, newer_day=newer_day)
    if not word:   # an open order: what is done to buy it comes first
        parts = (buying or ['Paid, not checked yet' if order.status == OrderStatus.PAID else 'New, not checked yet']) + parts
    else:
        parts += buying
    parts += trackings
    if bought['bought']:
        if check.tracking_status == TrackingStatus.PARTLY:
            parts.append('more packages to ship' + (f', {arrives}' if arrives else ''))
        elif not trackings and (not word or check.tracking_status == TrackingStatus.CANCELLED):
            parts.append(_NO_TRACKING_WORDS.get(check.tracking_status, 'no tracking yet') + (f', {arrives}' if arrives else ''))
    first = LABELS.get(us_status(order, check), '') if has_us_statuses(order.store) else ''
    if first and not parts[0].startswith((first, NOT_THIS_ITEM)):
        parts.insert(0, first)
    return ' · '.join(parts)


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
        cell.font, cell.fill, cell.border = _HEAD_FONT, _HEAD_FILL, _BORDER
        cell.alignment = _LEFT if cell.column_letter == STATUS_COLUMN else _CENTER
        ws.column_dimensions[cell.column_letter].width = width
    return ws


def _write_row(ws, r: int, values: dict):
    formulas = {'H': f'=D{r}', 'N': f'=J{r}*K{r}+M{r}+L{r}', 'O': f'=+N{r}*0.1', 'Q': f'=+N{r}-O{r}',
                'U': f'=J{r}*R{r}+S{r}+T{r}', 'V': f'=Q{r}-U{r}'}
    values = {'A': r - 1, 'E': f'S{r - 1:02d}', 'G': 'Bank', **values}
    for i, (_head, _width, fmt) in enumerate(COLUMNS, start=1):
        letter = get_column_letter(i)
        cell = _put(ws, r, i, values.get(letter))
        if letter in formulas:
            cell.value = formulas[letter]
        if fmt:
            cell.number_format = fmt
        cell.font = _FIXED_FONT if letter in _FIXED_COLUMNS else _BODY_FONT
        cell.alignment, cell.border = _LEFT if letter == STATUS_COLUMN else _CENTER, _BORDER


def _month(day: date) -> str:
    return day.strftime('%B %Y')


def days_text(first: date | None, last: date | None) -> str:
    """The chosen days in words: '1 Dec 2026 to 15 Dec 2026', '12 Dec 2026', 'from 1 Dec 2026'; '' = every day."""
    if first and last:
        return _day_text(first) if first == last else f'{_day_text(first)} to {_day_text(last)}'
    return f'from {_day_text(first)}' if first else f'until {_day_text(last)}' if last else ''


def _whole_months(first: date | None, last: date | None) -> bool:
    return bool(first and last and first.day == 1 and last.day == monthrange(last.year, last.month)[1])


def build_template(store) -> tuple[bytes, str]:
    """Upload orders, Download template: the sheet of Export Excel with one example row, which an upload does not read."""
    from .order_file_import import store_today
    from .sales_sheet_import import EXAMPLE

    day, wb = store_today(store), Workbook()
    wb.remove(wb.active)
    ws = _new_sheet(wb, _month(day))
    _write_row(ws, 2, {
        'B': day, 'C': MARKETPLACES.get(marketplace_code(store), ''), 'D': f'{EXAMPLE}-1', 'F': 'Example Customer',
        'I': 'Example product (this row is not uploaded)', 'J': 1, 'K': 49.99, 'L': 0, 'M': 3.5, 'R': 30, 'S': 0, 'T': 2.1,
        'W': 'Card-1234', 'X': '111-1234567-1234567', 'Y': 'Amazon', 'Z': 'B0EXAMPLE1',
        STATUS_COLUMN: f'Completed · Purchased on {_day_text(day)} · tracking 9400100000000000000000 (USPS)',
    })
    return _workbook_response_bytes(wb), f'{_file_name(store)} orders template.xlsx'


def _file_name(store) -> str:
    return ''.join(c if c.isascii() and (c.isalnum() or c in '-_ ') else '_' for c in (store.name or 'store'))[:40].strip()


def build_profit_sheet(orders, store, first: date | None = None, last: date | None = None) -> tuple[bytes, str]:
    """(the .xlsx, its file name) for these orders. ``first`` and ``last``: the days they were chosen by, for the name."""
    portal = MARKETPLACES.get(marketplace_code(store), '')
    paid, months = paid_in_jobs(orders), {}
    for order in orders:
        details = apply_order_edits(
            build_order_details(order.raw_response_json, customer_info=order.customer_info_json,
                                line_items=order.line_items_json, total_cents=order.total_amount_cents),
            order.edits_json)
        day = order_day(order)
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
            sale, prices = is_sale(order), [_unit_price(order, it) or 0 for it in items]
            total = round(sum(p * _qty(it) for p, it in zip(prices, items)) * 100) + (shipping or 0) + (tax or 0)
            if not sale:
                shipping = tax = None
            for i, item in enumerate(items):
                bought = purchase_cells(check, i, item, len(items), paid.get(order.id, ''))
                _write_row(ws, r, {
                    'B': None if without_date(order) else day, 'C': portal, 'D': str(order.invoice_number or order.external_order_key or ''),
                    'F': customer, 'I': str(item.get('title') or item.get('name') or ''), 'J': _qty(item),
                    'K': prices[i] if sale else 0,
                    'L': None if i else _amount(shipping), 'M': None if i else _amount(tax),
                    'R': bought['price'], 'S': bought['shipping'], 'T': bought['tax'], 'W': bought['method'],
                    'X': bought['tid'], 'Y': bought['store'], 'Z': bought['item'],
                    STATUS_COLUMN: order_status(order, check, bought, total),
                })
                r += 1
    if not months:
        _new_sheet(wb, 'Orders')
    names = [_month(date(y, m, 1)) for y, m in sorted(months)]
    period = names[0] if len(names) == 1 else f'{names[0]} to {names[-1]}' if names else 'Orders'
    if (first or last) and not _whole_months(first, last):
        period = days_text(first, last)
    return _workbook_response_bytes(wb), f'{_file_name(store)} {period}.xlsx'
