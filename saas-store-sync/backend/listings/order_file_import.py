"""Read Kogan / BigW / Reverb / Etsy order exports into MarketplaceOrder rows (Auto Purchasing).

Auto-purchase stores get their orders from the marketplace's order file, not an API:
the worker laptop downloads it (Fetch) or the user uploads it. This module reads the
file, groups rows into one order per order ID, and upserts the orders so the Orders
page shows them in the same layout as API orders.

Headers are detected the same way the order bot does (``core/order_files.py``).
Kogan ``ItemPrice`` is read as the price of one unit.
"""
from __future__ import annotations

import csv
import html
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation

DETECT = {
    'kogan': ['OrderID', 'ProductCode', 'DeliveryName', 'DeliverySuburb'],
    'bigw': ['Order No', 'SKU', 'Order Group No', 'Source'],
    # Reverb "Export orders" CSV (same detection columns as the order bot).
    'reverb': ['Order ID', 'SKU', 'Buyer Name', 'Order Source'],
    # Etsy orders CSV with the ship-to address (an export without Street Address cannot be bought).
    'etsy': ['Order ID', 'Ship By Date', 'Street Address', 'ZIP Code'],
}
REQUIRED = {
    'kogan': DETECT['kogan'] + [
        'Quantity', 'Product Description', 'DeliveryAddress1', 'DeliveryAddress2',
        'DeliveryState', 'DeliveryPostCode', 'DeliveryPhone', 'ItemPrice',
    ],
    'bigw': DETECT['bigw'] + [
        'Quantity', 'Product Name', 'Status', 'Name', 'Company Name', 'Address', 'Address 2',
        'Suburb', 'Postcode', 'State', 'Phone', 'Price(Per Unit)', 'Commission Fee',
    ],
    # Buyer Address 2 and Buyer Phone are read when present and left blank when not.
    'reverb': DETECT['reverb'] + [
        'Date', 'Quantity', 'Title', 'Order Status', 'Buyer Address 1', 'Buyer City', 'Buyer State',
        'Buyer Postal Code', 'Buyer Country', 'Product Price',
    ],
    # The Etsy file has no phone and no second address line: both stay blank on the order.
    'etsy': DETECT['etsy'] + [
        'Order Date', 'Status', 'Buyer Name', 'City', 'State', 'Country', 'Item Title', 'SKU', 'Quantity',
        'Item Price',
    ],
}
SALES_SHEET = 'sheet'   # the sheet of Export Excel (Reverb and Etsy stores), see ``sales_sheet_import``
FORMAT_LABEL = {'kogan': 'Kogan', 'bigw': 'BigW', 'reverb': 'Reverb', 'etsy': 'Etsy', SALES_SHEET: 'Reverb / Etsy'}
FORMAT_CURRENCY = {'kogan': 'AUD', 'bigw': 'AUD', 'reverb': 'USD', 'etsy': 'USD'}
# Reverb fee columns added up as the order's commission (tax is not a fee).
REVERB_FEE_COLUMNS = (
    'Payment Processing Fee', 'Cross Border Fee', 'Payout Currency Exchange Fee', 'Selling Fee', 'Bump Fee',
    '0% Financing Fee', 'Shipping Label Fee',
)
# Open lines: Reverb "paid" (waiting to ship), Etsy "Open". Other statuses are skipped.
REVERB_OPEN_STATUS = 'paid'
ETSY_OPEN_STATUS = 'open'
# Reverb: Fetch also adds recent orders that are not open on the marketplace and are not here yet: shipped ones of the last
# 2 days, and of today and yesterday every order whatever its status. They are not checked, and Process all, Process
# selected and scheduled ordering never buy them.
REVERB_SHIPPED_STATUSES = {'shipped', 'picked up', 'received'}
FETCH_SHIPPED_DAYS = 2
FETCH_ANY_STATUS_DAYS = 1
# Etsy: Fetch adds every order of Etsy's New tab (it waits for shipment) that is not here yet, whatever its date. The
# laptop's extension wants a first day, so it gets one before every order.
ETSY_FETCH_SINCE = '2000-01-01'
ETSY_KNOWN_ORDERS = 600     # order numbers sent to the laptop, so that it does not open these orders again
NAMED_ORDERS = 10           # order numbers named in a message at most
US_COUNTRY_NAMES = {'united states', 'united states of america', 'usa', 'us'}
# Order history files: optional columns with what was done for the order (first name found is used).
# BigW exports already carry Tracking Code / Courier.
HISTORY_COLUMNS = {
    'vendor_order': ['Vendor Order ID', 'Vendor Order Number', 'Vendor Order No', 'Amazon Order ID',
                     'Supplier Order ID', 'Purchase TID'],
    'tracking': ['Tracking Number', 'Tracking Code', 'Tracking No', 'Tracking'],
    'carrier': ['Carrier', 'Courier'],
}
# "Upload today's orders": today is the store's own day (store region).
STORE_TIMEZONES = {'AU': 'Australia/Sydney', 'USA': 'America/New_York'}
# Marketplace kinds (stores.credentials.marketplace_kind) each file format belongs to.
# BigW orders come from MyDeal stores (MyDeal lists on BigW and Everyday Market).
FORMAT_MARKETPLACES = {'kogan': ('kogan',), 'bigw': ('mydeal', 'bigw'), 'reverb': ('reverb',), 'etsy': ('etsy',),
                       SALES_SHEET: ('reverb', 'etsy')}
# BigW lines in any other status are not open orders and are skipped.
BIGW_OPEN_STATUS = 'purchased'
MAX_FILE_BYTES = 10 * 1024 * 1024
SOURCE = 'order_file'


class OrderFileError(ValueError):
    """The file cannot be imported; the message is shown to the user."""


@dataclass
class ParsedOrder:
    order_id: str
    marketplace: str
    customer: dict
    lines: list = field(default_factory=list)
    ordered_at: str | None = None
    status_raw: str = ''
    currency: str = 'AUD'
    extra: dict = field(default_factory=dict)
    # Order history files only: vendor order numbers and (tracking, carrier) pairs, in file order.
    vendor_orders: list = field(default_factory=list)
    trackings: list = field(default_factory=list)
    # The sheet of Export Excel only: how each item was bought (lines of the purchase check), and when.
    purchase: list = field(default_factory=list)
    purchased_on: date | None = None

    @property
    def subtotal(self) -> Decimal:
        return sum((ln['unit_price'] * ln['quantity'] for ln in self.lines), Decimal('0'))

    @property
    def shipping(self) -> Decimal:
        return sum((ln.get('shipping') or Decimal('0') for ln in self.lines), Decimal('0'))

    @property
    def total(self) -> Decimal:
        return self.subtotal + self.shipping

    @property
    def commission(self) -> Decimal | None:
        fees = [ln['commission'] for ln in self.lines if ln.get('commission') is not None]
        return sum(fees, Decimal('0')) if fees else None


@dataclass
class ParsedFile:
    file_format: str
    orders: list
    line_count: int
    skipped: list  # (row number, reason)
    closed: list = field(default_factory=list)  # Fetch only: recent orders that are not open on the marketplace
    unreadable: dict = field(default_factory=dict)  # Fetch only: recent orders left out of ``closed`` {order ID: why}
    not_bought: list = field(default_factory=list)  # The sheet of Export Excel only: orders left out, see ``sales_sheet_import``


# --------------------------------------------------------------------------- cells

def _cell(v) -> str:
    if v is None:
        return ''
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime):
        return v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v).strip()


def _money(raw: str, what: str, rownum: int, *, required: bool = True) -> Decimal | None:
    s = (raw or '').replace('$', '').replace(',', '').strip()
    if not s:
        if required:
            raise OrderFileError(f'Row {rownum}: {what} is blank.')
        return None
    try:
        value = Decimal(s)
    except InvalidOperation:
        raise OrderFileError(f'Row {rownum}: {what} "{raw}" is not a number.') from None
    if value < 0:
        raise OrderFileError(f'Row {rownum}: {what} "{raw}" is negative.')
    return value.quantize(Decimal('0.01'))


def _qty(raw: str, rownum: int) -> int:
    try:
        f = float((raw or '').strip())
    except ValueError:
        raise OrderFileError(f'Row {rownum}: Quantity "{raw}" is not a number.') from None
    if f != int(f) or f < 1:
        raise OrderFileError(f'Row {rownum}: Quantity "{raw}" must be a whole number of at least 1.')
    return int(f)


def _day(raw: str, month_first: bool = False) -> str | None:
    """Order dates are day-first in the Kogan, BigW and Etsy exports (30-10-2026, 09/11/2026, 14/12/2026).
    The Reverb export is month-first (12/16/2026 is 16 December): pass month_first=True for it."""
    s = (raw or '').strip()
    if not s:
        return None
    formats = ['%d-%m-%Y', '%d/%m/%Y', '%Y-%m-%d', '%Y-%m-%dT%H:%M:%S', '%d/%m/%Y %H:%M', '%d-%m-%Y %H:%M']
    if month_first:
        formats = ['%m/%d/%Y', '%m-%d-%Y', '%m/%d/%Y %H:%M', '%m-%d-%Y %H:%M', '%Y-%m-%d', '%Y-%m-%dT%H:%M:%S']
    for fmt in formats:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def _marketplace_day(raw: str, month_first: bool = False) -> str | None:
    """The order date of a Reverb or Etsy file: the day that the file says, also when it has a time behind it
    ("12/31/2026 2:05 PM", "2026-12-31 22:05:00 -0600") or the month in words ("Dec 31, 2026"). Never moved to another day."""
    s = re.sub(r'\s+', ' ', raw or '').strip()
    found = re.match(r'\d{4}-\d{1,2}-\d{1,2}(?!\d)|\d{1,2}[/-]\d{1,2}[/-]\d{4}(?!\d)', s)
    if found:
        return _day(found[0], month_first)
    words = re.match(r'(?:(?P<m>[A-Za-z]{3})[a-z]*\.? (?P<d>\d{1,2})|(?P<d2>\d{1,2}) (?P<m2>[A-Za-z]{3})[a-z]*\.?),? (?P<y>\d{4})(?!\d)', s)
    if not words:
        return None
    try:
        return datetime.strptime(f"{words['d'] or words['d2']} {words['m'] or words['m2']} {words['y']}", '%d %b %Y').date().isoformat()
    except ValueError:
        return None


def _split_name(name: str) -> tuple[str, str]:
    parts = ' '.join((name or '').split()).split(' ')
    if len(parts) < 2:
        return (parts[0] if parts and parts[0] else ''), ''
    return ' '.join(parts[:-1]), parts[-1]


# --------------------------------------------------------------------------- reading

def _read_tables(filename: str, data: bytes) -> list[tuple[str, list[list[str]]]]:
    """(name, rows with text cells) of each sheet of the file; a .csv is one sheet."""
    name = (filename or '').lower()
    if name.endswith('.csv'):
        text = None
        for enc in ('utf-8-sig', 'cp1252'):
            try:
                text = data.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise OrderFileError('The CSV file could not be read as text.')
        return [('file', [[_cell(c) for c in r] for r in csv.reader(io.StringIO(text))])]
    if name.endswith('.xlsx'):
        import openpyxl

        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
        except Exception:
            raise OrderFileError('The Excel file could not be opened.') from None
        return [(ws.title, [[_cell(c) for c in r] for r in ws.iter_rows(values_only=True)]) for ws in wb.worksheets]
    raise OrderFileError('Upload the orders file as .xlsx or .csv.')


def _read_rows(filename: str, data: bytes, tables: list | None = None) -> tuple[list[str], list[list[str]]]:
    """(headings, rows) of the file's first sheet, without its empty rows."""
    rows = [r for r in (tables or _read_tables(filename, data))[0][1] if any(c for c in r)]
    if not rows:
        raise OrderFileError('The file is empty.')
    return rows[0], rows[1:]


def detect_format(headers) -> str | None:
    have = {h.casefold() for h in headers if h}
    for fmt, cols in DETECT.items():
        if all(c.casefold() in have for c in cols):
            return fmt
    return None


@dataclass
class RecentClosed:
    """Which Reverb orders that are not open Fetch takes: shipped ones placed since ``shipped_since``, any status since
    ``any_since``, and the orders in ``follow`` (here already, waiting for the customer's payment) whatever their date."""
    shipped_since: date
    any_since: date
    follow: set = field(default_factory=set)

    def takes(self, fmt: str, g) -> bool:
        if fmt != 'reverb':
            return False
        status = _plain_status(g('Order Status'))
        if status == REVERB_OPEN_STATUS:
            return False
        if g('Order ID') in self.follow:
            return True
        day = _day(g('Date'), month_first=True)
        since = self.shipped_since if status in REVERB_SHIPPED_STATUSES else self.any_since
        return bool(day) and day >= since.isoformat()


def _plain_status(raw: str) -> str:
    return ' '.join((raw or '').casefold().replace('_', ' ').split())


def _closed_status(order: ParsedOrder) -> str:
    """Our status for an order that is not open on Reverb. New: not paid yet, or a status we do not know."""
    from .models import OrderStatus

    raw = _plain_status(order.status_raw)
    if 'refund' in raw:
        return OrderStatus.REFUNDED
    if 'cancel' in raw:
        return OrderStatus.CANCELLED
    return OrderStatus.SHIPPING_COMPLETE if raw in REVERB_SHIPPED_STATUSES else OrderStatus.NEW


def is_waiting_for_payment(order) -> bool:
    """An order Fetch added before the customer paid: never checked or bought. A later Fetch makes it a normal order."""
    from .models import OrderStatus

    raw = order.raw_response_json
    return order.status == OrderStatus.NEW and isinstance(raw, dict) and raw.get('source') == SOURCE


def waiting_for_payment(store):
    """The store's orders for which ``is_waiting_for_payment`` is true."""
    from .models import MarketplaceOrder, OrderStatus

    return MarketplaceOrder.objects.filter(store=store, status=OrderStatus.NEW, raw_response_json__source=SOURCE)


def parse_order_file(filename: str, data: bytes, *, all_statuses: bool = False,
                     recent: RecentClosed | None = None) -> ParsedFile:
    """``all_statuses``: keep BigW rows in every status (old orders uploaded for the record).
    ``recent``: also return the Reverb orders it takes that are not open, apart from the open ones
    (``ParsedFile.closed``)."""
    if len(data) > MAX_FILE_BYTES:
        raise OrderFileError('The file is larger than 10 MB.')
    from .sales_sheet_import import NO_BUYING, is_sales_sheet, parse_sales_sheet

    tables = _read_tables(filename, data)
    if any(is_sales_sheet(rows) for _name, rows in tables):
        if not all_statuses:
            raise OrderFileError(NO_BUYING)
        return parse_sales_sheet(tables)
    headers, rows = _read_rows(filename, data, tables)
    fmt = detect_format(headers)
    if fmt is None:
        have = {h.casefold() for h in headers if h}
        if {'order id', 'item title', 'sku'} <= have:
            raise OrderFileError(
                'This Etsy orders file has no shipping address. Upload the Etsy export that has the '
                'Street Address, City, State and ZIP Code columns.'
            )
        raise OrderFileError(
            'This is not a Kogan, BigW, Reverb or Etsy orders file and not the sheet of Export Excel (expected the OrderID / ProductCode, '
            'Order No / SKU, Order ID / Order Source or Order ID / Street Address columns).'
        )
    index = {h.casefold(): i for i, h in enumerate(headers) if h}
    missing = [c for c in REQUIRED[fmt] if c.casefold() not in index]
    if missing:
        raise OrderFileError(f'{FORMAT_LABEL[fmt]} orders file is missing columns: {", ".join(missing)}.')
    history_cols = _history_columns(index) if all_statuses else {}

    orders: dict[str, ParsedOrder] = {}
    closed: dict[str, ParsedOrder] = {}
    unreadable: dict[str, str] = {}
    skipped: list = []
    line_count = 0
    for offset, row in enumerate(rows):
        rownum = offset + 2  # 1-based, after the header row

        def g(col, _row=row):
            i = index.get(col.casefold())
            return _row[i].strip() if i is not None and i < len(_row) else ''

        if recent is not None and recent.takes(fmt, g):
            try:
                order_id, base, line = _reverb_row(g, rownum, skipped, all_statuses=True)
            except OrderFileError as exc:  # only for the record: it must not stop the open orders
                skipped.append((rownum, str(exc)))
                unreadable[g('Order ID')] = re.sub(r'^Row \d+: ', '', str(exc)).rstrip('.')
                continue
            _add_line(closed, fmt, order_id, base, line)
            continue
        if fmt == 'kogan':
            parsed = _kogan_row(g, rownum, skipped)
        elif fmt == 'reverb':
            parsed = _reverb_row(g, rownum, skipped, all_statuses=all_statuses)
        elif fmt == 'etsy':
            parsed = _etsy_row(g, rownum, skipped, all_statuses=all_statuses)
        else:
            parsed = _bigw_row(g, rownum, skipped, all_statuses=all_statuses)
        if parsed is None:
            continue
        order = _add_line(orders, fmt, *parsed)
        line_count += 1
        _add_history_values(order, g, history_cols)
    return ParsedFile(
        file_format=fmt, orders=list(orders.values()), line_count=line_count, skipped=skipped,
        # An order goes in whole or not at all, and an order that still has an open line is an open order.
        closed=[o for key, o in closed.items() if key not in unreadable and key not in orders],
        unreadable={key: why for key, why in unreadable.items() if key not in orders},
    )


def _add_line(orders: dict, fmt: str, order_id: str, base: dict, line: dict) -> ParsedOrder:
    """Add one file row to its order (a new one for the order's first row)."""
    order = orders.get(order_id)
    if order is None:
        order = orders[order_id] = ParsedOrder(order_id=order_id, currency=FORMAT_CURRENCY[fmt], **base)
    elif fmt in ('reverb', 'etsy'):
        # Order-level shipping (and Reverb's fees) repeat on every row of the order: count them once.
        line['shipping'] = None
        if fmt == 'reverb':
            line['commission'] = None
    order.lines.append(line)
    return order


def _history_columns(index: dict) -> dict:
    """The history columns present in the file: {'vendor_order': 'Vendor Order ID', ...}."""
    found = {}
    for key, names in HISTORY_COLUMNS.items():
        for name in names:
            if name.casefold() in index:
                found[key] = name
                break
    return found


def _add_history_values(order: ParsedOrder, g, cols: dict) -> None:
    """Collect the vendor order numbers and tracking numbers of one file row (no duplicates)."""
    if not cols:
        return
    if 'vendor_order' in cols:
        number = ' '.join(g(cols['vendor_order']).split())[:255]
        if number and number not in order.vendor_orders:
            order.vendor_orders.append(number)
    if 'tracking' in cols:
        number = ' '.join(g(cols['tracking']).split())[:255]
        carrier = ' '.join(g(cols['carrier']).split())[:255] if 'carrier' in cols else ''
        if number and number.casefold() not in (t.casefold() for t, _ in order.trackings):
            order.trackings.append((number, carrier))


def _kogan_row(g, rownum, skipped):
    order_id, sku = g('OrderID'), g('ProductCode')
    if not order_id or not sku:
        raise OrderFileError(f'Row {rownum}: OrderID or ProductCode is blank.')
    name = g('DeliveryName')
    first, last = _split_name(name)
    customer = {
        'firstName': first, 'lastName': last, 'name': name,
        'email': g('DeliveryEmailAddress'), 'phone': g('DeliveryPhone'),
        'shippingAddress': {
            'line1': g('DeliveryAddress1'), 'line2': g('DeliveryAddress2'),
            'city': g('DeliverySuburb'), 'state': g('DeliveryState'),
            'postcode': g('DeliveryPostCode'), 'country': g('DestCountry') or 'AU', 'company': '',
        },
    }
    line = {
        'sku': sku,
        'title': g('Product Description'),
        'quantity': _qty(g('Quantity'), rownum),
        'unit_price': _money(g('ItemPrice'), 'ItemPrice', rownum),
        'commission': None,
        'shipping': None,
        'line_ref': g('OrderRow'),
    }
    base = {
        'marketplace': 'Kogan',
        'customer': customer,
        'ordered_at': _day(g('OrderDate')),
        'status_raw': 'Open',
        'extra': {'dispatchEtd': (_day(g('Dispatch ETD')) or g('Dispatch ETD')) or None,
                  'webReference': g('WebReference'), 'originWarehouse': g('OriginWarehouse')},
    }
    return order_id, base, line


def _bigw_row(g, rownum, skipped, *, all_statuses=False):
    order_id, sku = g('Order No'), g('SKU')
    if not order_id or not sku:
        raise OrderFileError(f'Row {rownum}: Order No or SKU is blank.')
    status = g('Status')
    if status.casefold() != BIGW_OPEN_STATUS and not all_statuses:
        skipped.append((rownum, f'Order {order_id} status is "{status or "blank"}", not Purchased'))
        return None
    name = g('Name')
    first, last = _split_name(name)
    company = g('Company Name')
    customer = {
        'firstName': first, 'lastName': last, 'name': name,
        'email': '', 'phone': g('Phone'), 'company': company,
        'shippingAddress': {
            'line1': g('Address'), 'line2': g('Address 2'), 'city': g('Suburb'),
            'state': g('State'), 'postcode': g('Postcode'), 'country': 'AU', 'company': company,
        },
    }
    line = {
        'sku': sku,
        'title': g('Product Name'),
        'quantity': _qty(g('Quantity'), rownum),
        'unit_price': _money(g('Price(Per Unit)'), 'Price(Per Unit)', rownum),
        'commission': _money(g('Commission Fee'), 'Commission Fee', rownum),
        'shipping': _money(g('Total Shipping'), 'Total Shipping', rownum, required=False),
        'line_ref': g('Option'),
    }
    base = {
        'marketplace': g('Source') or 'BigW',
        'customer': customer,
        'ordered_at': _day(g('Purchased Date')),
        'status_raw': status,
        'extra': {'orderGroupNo': g('Order Group No'), 'combinedOrder': g('Combined Order'),
                  'shippingAreaPaid': g('Shipping Area Paid')},
    }
    return order_id, base, line


def _text(raw: str) -> str:
    """Marketplace text with HTML codes turned back into characters (Etsy titles carry &quot; and &#39;)."""
    return ' '.join(html.unescape(raw or '').split())


def _us_phone(raw: str) -> str:
    """Reverb writes some phones as '+1 203-640-0800' with stray quotes: drop the quotes, keep the rest."""
    return (raw or '').strip().strip("'\"").strip()


def _us_zip(raw: str) -> str:
    """Keep the ZIP as text: 06511 keeps its leading zero (Excel may give 6511), 93103-3005 stays whole."""
    s = (raw or '').strip()
    if re.fullmatch(r'\d{1,4}', s):
        return s.zfill(5)
    if re.fullmatch(r'\d{9}', s):
        return f'{s[:5]}-{s[5:]}'
    return s


def _us_country(raw: str) -> str:
    s = (raw or '').strip()
    return 'US' if s.casefold() in US_COUNTRY_NAMES else s


def _reverb_row(g, rownum, skipped, *, all_statuses=False):
    order_id, sku = g('Order ID'), g('SKU')
    status = g('Order Status')
    # The status first: the file has the shop's whole history, and an old order without a SKU must not stop it.
    if status.casefold() != REVERB_OPEN_STATUS and not all_statuses:
        skipped.append((rownum, f'Order {order_id} status is "{status or "blank"}", not paid'))
        return None
    if not order_id or not sku:
        raise OrderFileError(f'Row {rownum}: Order ID or SKU is blank.')
    qty = _qty(g('Quantity'), rownum)
    # What the buyer paid for the item after any discount code; the listing price when it is blank.
    subtotal = _money(g('Order Subtotal'), 'Order Subtotal', rownum, required=False)
    if subtotal is not None:
        unit_price = (subtotal / qty).quantize(Decimal('0.01'))
    else:
        unit_price = _money(g('Product Price'), 'Product Price', rownum)
    fees = [_money(g(c), c, rownum, required=False) for c in REVERB_FEE_COLUMNS]
    fees = [f for f in fees if f is not None]
    name = _text(g('Buyer Name'))
    first, last = _split_name(name)
    customer = {
        'firstName': first, 'lastName': last, 'name': name,
        'email': '', 'phone': _us_phone(g('Buyer Phone')), 'company': '',
        'shippingAddress': {
            'line1': _text(g('Buyer Address 1')), 'line2': _text(g('Buyer Address 2')),
            'city': _text(g('Buyer City')), 'state': g('Buyer State'),
            'postcode': _us_zip(g('Buyer Postal Code')), 'country': _us_country(g('Buyer Country')) or 'US',
            'company': '',
        },
    }
    line = {
        'sku': sku,
        'title': _text(g('Title')),
        'quantity': qty,
        'unit_price': unit_price,
        'commission': sum(fees, Decimal('0')) if fees else None,
        'shipping': _money(g('Shipping Cost'), 'Shipping Cost', rownum, required=False),
        'line_ref': '',
    }
    base = {
        'marketplace': 'Reverb',
        'customer': customer,
        'ordered_at': _marketplace_day(g('Date'), month_first=True),  # Reverb: month first, 12/16/2026
        'status_raw': status,
        'extra': {'discountCode': g('Discount Code'), 'taxAmount': g('Tax Amount') or None,
                  'orderTotalWithTax': g('Order Total') or None, 'payout': g('Order Payout') or None},
    }
    return order_id, base, line


def _etsy_row(g, rownum, skipped, *, all_statuses=False):
    order_id, sku = g('Order ID'), g('SKU')
    if not order_id or not sku:
        raise OrderFileError(f'Row {rownum}: Order ID or SKU is blank.')
    status = g('Status')
    if status.casefold() != ETSY_OPEN_STATUS and not all_statuses:
        skipped.append((rownum, f'Order {order_id} status is "{status or "blank"}", not Open'))
        return None
    name = _text(g('Buyer Name'))
    first, last = _split_name(name)
    # Not in the Etsy file, so left blank (the fields stay on the order and can be typed in the Sheet).
    customer = {
        'firstName': first, 'lastName': last, 'name': name,
        'email': '', 'phone': '', 'company': '',
        'shippingAddress': {
            'line1': _text(g('Street Address')), 'line2': '',
            'city': _text(g('City')), 'state': g('State'),
            'postcode': _us_zip(g('ZIP Code')), 'country': _us_country(g('Country')) or 'US', 'company': '',
        },
    }
    line = {
        'sku': sku,
        'title': _text(g('Item Title')),
        'quantity': _qty(g('Quantity'), rownum),
        'unit_price': _money(g('Item Price'), 'Item Price', rownum),
        'commission': None,
        'shipping': _money(g('Shipping Cost'), 'Shipping Cost', rownum, required=False),
        'line_ref': '',
        'variations': _text(g('Variations')),
        'personalization': _text(g('Personalization')),
    }
    base = {
        'marketplace': 'Etsy',
        'customer': customer,
        'ordered_at': _marketplace_day(g('Order Date')),  # day first: 14/12/2026
        'status_raw': status,
        'extra': {'shipBy': _day(g('Ship By Date')) or g('Ship By Date') or None,
                  'buyerNote': _text(g('Buyer Note')), 'orderTotalWithTax': g('Order Total') or None},
    }
    return order_id, base, line


# --------------------------------------------------------------------------- saving

def _cents(value: Decimal | None) -> int | None:
    return None if value is None else int((value * 100).quantize(Decimal('1')))


def _raw_order(order: ParsedOrder, fmt: str, filename: str) -> dict:
    """Raw blob in the shape ``order_service.build_order_details`` already reads."""
    return {
        'source': SOURCE,
        'fileFormat': fmt,
        'fileName': filename,
        'orderId': order.order_id,
        'marketplace': order.marketplace,
        'status': order.status_raw,
        'orderDate': order.ordered_at,
        'currency': order.currency,
        'customer': order.customer,
        'lineItems': [
            {
                'title': ln['title'],
                'sku': ln['sku'],
                'quantity': ln['quantity'],
                'unitPrice': str(ln['unit_price']),
                'commissionFee': None if ln['commission'] is None else str(ln['commission']),
                'shipping': None if ln['shipping'] is None else str(ln['shipping']),
                'lineRef': ln.get('line_ref') or '',
                **({'variations': ln['variations']} if ln.get('variations') else {}),
                **({'personalization': ln['personalization']} if ln.get('personalization') else {}),
            }
            for ln in order.lines
        ],
        # Cents keys come first in order_service._normalize_totals, so no decimal guessing.
        'subtotalCents': _cents(order.subtotal),
        'shippingCents': _cents(order.shipping),
        'totalCents': _cents(order.total),
        'commissionFeeCents': _cents(order.commission),
        'subtotal': str(order.subtotal),
        'shippingCost': str(order.shipping),
        'total': str(order.total),
        'commissionFee': None if order.commission is None else str(order.commission),
        **order.extra,
    }


def _line_items(order: ParsedOrder) -> list:
    return [
        {
            'title': ln['title'],
            'sku': ln['sku'],
            'externalVariantKey': ln['sku'],
            'externalProductKey': '',
            'quantity': ln['quantity'],
            'priceCents': _cents(ln['unit_price']),
            'commissionCents': _cents(ln['commission']),
            'shippingCents': _cents(ln['shipping']),
            'lineItemId': ln.get('line_ref') or None,
            'imageUrl': None,
            **({'variations': ln['variations']} if ln.get('variations') else {}),
            **({'personalization': ln['personalization']} if ln.get('personalization') else {}),
        }
        for ln in order.lines
    ]


def order_ids_in_file(filename: str, data: bytes) -> tuple[str, set[str]]:
    """(file format, every order ID in the file whatever its status)."""
    headers, rows = _read_rows(filename, data)
    fmt = detect_format(headers)
    column = {'kogan': 'orderid', 'bigw': 'order no'}.get(fmt, 'order id')
    index = next((i for i, h in enumerate(headers) if h.casefold() == column), None)
    if fmt is None or index is None:
        return '', set()
    return fmt, {r[index].strip() for r in rows if index < len(r) and r[index].strip()}


def check_file_is_this_shop(store, filename: str, data: bytes) -> None:
    """A fetched Reverb / Etsy file lists the shop's whole order history. When its orders are mostly saved on another
    store of the same owner, the laptop's Chrome was signed in to that other shop: import nothing."""
    from .models import Environment, MarketplaceOrder

    fmt, ids = order_ids_in_file(filename, data)
    if fmt not in ('reverb', 'etsy') or not ids:
        return
    counts = Counter(
        MarketplaceOrder.objects.filter(
            store__user_id=store.user_id, store__marketplace_id=store.marketplace_id,
            environment=Environment.PRODUCTION, external_order_key__in=ids,
        ).values_list('store_id', 'store__name')
    )
    here = sum(n for (store_id, _), n in counts.items() if store_id == store.id)
    others = [(n, name) for (store_id, name), n in counts.items() if store_id != store.id]
    if others and max(others)[0] > here:
        n, name = max(others)
        raise OrderFileError(
            f'This looks like the {name} shop, not {store.name}: {n} of its {len(ids)} orders are already saved on '
            f'{name}. Nothing was added. Check which shop the laptop is signed in to.'
        )


def check_file_fits_store(fmt: str, store) -> None:
    from stores.credentials import marketplace_kind

    kind = marketplace_kind(store.marketplace)
    if kind not in FORMAT_MARKETPLACES[fmt]:
        label = store.marketplace.name if store.marketplace else 'no marketplace'
        raise OrderFileError(
            f'This is a {FORMAT_LABEL[fmt]} orders file, but {store.name} is a {label} store.'
        )


def store_timezone(store) -> str:
    """The store's own time zone (AU: Sydney, USA: New York)."""
    return STORE_TIMEZONES.get((store.region or '').strip().upper(), STORE_TIMEZONES['AU'])


def store_today(store, now=None) -> date:
    """Today's date in the store's own time."""
    from zoneinfo import ZoneInfo

    from django.utils import timezone

    return (now or timezone.now()).astimezone(ZoneInfo(store_timezone(store))).date()


def etsy_fetch_wanted(store) -> dict:
    """What the laptop has to know for an Etsy Fetch: the first day, and the newest orders that are here already."""
    from .models import Environment, MarketplaceOrder

    known = (
        MarketplaceOrder.objects.filter(store=store, environment=Environment.PRODUCTION)
        .exclude(id__in=waiting_for_payment(store).values('id'))
        .order_by('-created_at').values_list('external_order_key', flat=True)[:ETSY_KNOWN_ORDERS]
    )
    return {'since': ETSY_FETCH_SINCE, 'known': list(known)}


def _named(keys: list) -> str:
    return f'{len(keys)} ({", ".join(keys[:NAMED_ORDERS])}{" ..." if len(keys) > NAMED_ORDERS else ""})'


def _history_status(order: ParsedOrder) -> str:
    """Old orders are complete; a cancelled or refunded one (BigW status) keeps that status."""
    from .models import OrderStatus

    raw = (order.status_raw or '').casefold()
    if 'refund' in raw:
        return OrderStatus.REFUNDED
    if 'cancel' in raw:
        return OrderStatus.CANCELLED
    return OrderStatus.SHIPPING_COMPLETE


def _save_history_done(row, order: ParsedOrder, user) -> tuple[bool, int]:
    """Order history file: save the vendor order number and tracking numbers it carries.

    Returns (vendor number saved, tracking numbers added). The order shows as purchased with its
    tracking, and the tracking as already on the marketplace, so no bot ever works on it.
    """
    from zoneinfo import ZoneInfo

    from django.utils import timezone

    from .models import OrderPurchaseCheck, OrderTracking, PurchaseCheckStatus, PurchaseStatus, TrackingStatus

    saved_number = False
    added = 0
    check = None
    if order.vendor_orders or order.purchase:
        check, _ = OrderPurchaseCheck.objects.get_or_create(
            order=row, defaults={'store': row.store, 'status': PurchaseCheckStatus.BUYABLE},
        )
        number = ', '.join(order.vendor_orders)[:255]
        new_lines = bool(order.purchase) and check.lines_json != order.purchase
        if check.purchase_status != PurchaseStatus.PURCHASED or check.vendor_order_number != number or new_lines:
            saved_number = bool(number) and not (new_lines and check.vendor_order_number == number)
            check.purchase_status = PurchaseStatus.PURCHASED
            check.purchased_manually = True
            check.vendor_order_number = number
            check.purchase_error = ''
            if order.purchase:
                check.lines_json = order.purchase
            if order.purchased_on:
                check.purchased_at = datetime.combine(
                    order.purchased_on, time(12), tzinfo=ZoneInfo(store_timezone(row.store)))
            if check.status == PurchaseCheckStatus.CHECKING:
                check.status = PurchaseCheckStatus.BUYABLE
            check.save()
    if order.trackings:
        now = timezone.now()
        have = {
            t.casefold() for t in OrderTracking.objects.filter(order=row, replaced_at__isnull=True)
            .values_list('tracking_number', flat=True)
        }
        for number, carrier in order.trackings:
            if number.casefold() in have:
                continue
            OrderTracking.objects.create(
                order=row, tracking_number=number, carrier=carrier,
                vendor_order_number=order.vendor_orders[0] if order.vendor_orders else '',
                source=OrderTracking.Source.USER, created_by=user,
                upload_status='manual', upload_note='From the order history file.', upload_checked_at=now,
            )
            have.add(number.casefold())
            added += 1
        if added and check is not None and check.tracking_status != TrackingStatus.FOUND:
            check.tracking_status = TrackingStatus.FOUND
            check.tracking_note = 'From the order history file.'
            check.save(update_fields=['tracking_status', 'tracking_note', 'updated_at'])
    return saved_number, added


def _order_fields(order: ParsedOrder, fmt: str, filename: str) -> dict:
    return {
        'invoice_number': order.order_id,
        'customer_info_json': order.customer,
        'line_items_json': _line_items(order),
        'total_amount_cents': _cents(order.total),
        'raw_response_json': _raw_order(order, fmt, filename),
    }


def import_order_file(store, user, filename: str, data: bytes, *, history: bool = False,
                      today_only: bool = False, fetched: bool = False) -> dict:
    """Parse the file and upsert one MarketplaceOrder per order ID. Returns counts for the UI.

    ``history`` (Upload order history): already complete orders kept for the record. New rows are
    marked history and complete (never checked, bought, tracked or uploaded); a Vendor Order ID /
    Tracking Number / Carrier column is saved on them. Orders already on the store keep how they came in.
    The sheet of Export Excel (Reverb and Etsy stores) is read too. It has no address and no SKU, so it only changes orders
    that came in with such a sheet; on another history order it saves how it was bought, and every other order that is here
    stays as it is.

    ``today_only`` (Upload today's orders): the user uploads the whole marketplace file; only orders
    dated today in the store's time are added. Orders already on the store are left as they are.

    ``fetched`` (Fetch of a Reverb / Etsy store). Reverb: recent orders that are not open on the marketplace and are not on
    the store are added too, see ``FETCH_SHIPPED_DAYS`` and ``FETCH_ANY_STATUS_DAYS``. They are not in ``order_ids``, so
    they are not checked. Etsy: every open order that is not on the store yet is added, whatever its date; the
    others stay as they are and are not checked again. On both, an order that waited for the customer's payment follows
    the marketplace, and becomes a normal order once it is paid.

    Nothing is deleted.
    """
    from django.db import transaction

    from .models import Environment, MarketplaceOrder, OrderStatus
    from .remove_orders import removed_bought_keys, warn_bought_before

    if history and today_only:
        raise OrderFileError("Choose either order history or today's orders, not both.")
    recent = None
    if fetched:
        day = store_today(store)
        recent = RecentClosed(
            shipped_since=day - timedelta(days=FETCH_SHIPPED_DAYS), any_since=day - timedelta(days=FETCH_ANY_STATUS_DAYS),
            follow=set(waiting_for_payment(store).values_list('external_order_key', flat=True)),
        )
    parsed = parse_order_file(filename, data, all_statuses=history, recent=recent)
    check_file_fits_store(parsed.file_format, store)
    sheet = parsed.file_format == SALES_SHEET
    if sheet:
        from .sales_sheet_import import orders_of_store

        orders_of_store(store, parsed)

    # Bought before the store's orders were removed. An open one comes in as a new order with a warning (the owner's
    # fresh start, 2027-01-01); only its own Process button buys it.
    bought_before: list[str] = []
    removed = set() if history else set(removed_bought_keys(store))
    parsed.closed = [o for o in parsed.closed if o.order_id not in removed]
    in_file = len(parsed.orders)
    orders = parsed.orders
    today = None
    undated = 0
    new_only = fetched and parsed.file_format == 'etsy'
    if today_only:
        today = store_today(store)
        orders = [o for o in parsed.orders if o.ordered_at == today.isoformat()]
        undated = sum(1 for o in parsed.orders if not o.ordered_at)

    created = updated = already = numbers_saved = trackings_added = 0
    closed_added: Counter = Counter()  # our status -> orders added that are not open on the marketplace
    not_coming = 0  # waited for payment, now cancelled or closed on the marketplace
    order_ids: list[str] = []
    with transaction.atomic():
        existing = {
            o.external_order_key: o
            for o in MarketplaceOrder.objects.select_for_update().filter(
                store=store,
                environment=Environment.PRODUCTION,
                external_order_key__in=[o.order_id for o in orders],
            )
        }
        for order in orders:
            row = existing.get(order.order_id)
            now_paid = row is not None and is_waiting_for_payment(row)
            if row is not None and (today_only or new_only) and not now_paid:
                already += 1
                continue
            if sheet and row is not None and not row.is_history:
                already += 1
                continue
            fields = _order_fields(order, parsed.file_format, filename)
            if row is None:
                row = MarketplaceOrder.objects.create(
                    store=store,
                    user=user,
                    external_order_key=order.order_id,
                    environment=Environment.PRODUCTION,
                    # Live orders: the customer has paid and the order waits to be bought and shipped.
                    status=_history_status(order) if history else OrderStatus.PAID,
                    is_history=history,
                    **fields,
                )
                created += 1
                if order.order_id in removed:
                    warn_bought_before(row)
                    bought_before.append(order.order_id)
            else:
                # Re-import refreshes order details but never moves the order's status, except for an order that
                # waited for the customer's payment.
                if now_paid:
                    fields['status'] = OrderStatus.PAID
                if sheet:
                    from_sheet = (row.raw_response_json or {}).get('fileFormat') == SALES_SHEET
                    fields = {**fields, 'status': _history_status(order)} if from_sheet else {}
                for k, v in fields.items():
                    setattr(row, k, v)
                row.save(update_fields=[*fields.keys(), 'updated_at'])
                updated += 1
            if history and row.is_history:
                saved, added = _save_history_done(row, order, user)
                numbers_saved += int(saved)
                trackings_added += added
            order_ids.append(str(row.id))
        here = {
            o.external_order_key: o
            for o in MarketplaceOrder.objects.select_for_update().filter(
                store=store, environment=Environment.PRODUCTION,
                external_order_key__in=[o.order_id for o in parsed.closed],
            )
        } if parsed.closed else {}
        for order in parsed.closed:
            status = _closed_status(order)
            fields = _order_fields(order, parsed.file_format, filename)
            fields['status'] = status
            if status == OrderStatus.SHIPPING_COMPLETE:
                fields['shipping_status'] = 'shipped'
            row = here.get(order.order_id)
            if row is None:
                MarketplaceOrder.objects.create(
                    store=store, user=user, external_order_key=order.order_id, environment=Environment.PRODUCTION, **fields,
                )
                closed_added[status] += 1
            elif is_waiting_for_payment(row) and status != OrderStatus.NEW:
                for k, v in fields.items():
                    setattr(row, k, v)
                row.save(update_fields=[*fields.keys(), 'updated_at'])
                not_coming += 1

    label = FORMAT_LABEL[parsed.file_format]
    if today_only:
        msg = (
            f'{label} orders file: {in_file} order(s) in the file, {len(orders)} from today '
            f'({today.strftime("%d/%m/%Y")}). {created} new, {already} already here. '
            f'{in_file - len(orders)} from other days skipped.'
        )
        if undated:
            msg += f' ({undated} had no order date.)'
    elif new_only:
        msg = f'{label} orders file: {in_file} open order(s). {created} new, {already} already here.'
        if updated:
            msg += f' {updated} order(s) that waited for payment are paid now.'
    elif sheet:
        msg = f'Sales sheet: {len(orders)} order(s). {created} new, {updated} updated.'
        if already:
            msg += f' {already} are on the Orders page already and stay as they are.'
        if parsed.not_bought:
            msg += f' Left out because the sheet does not say that they are bought: {_named(parsed.not_bought)}.'
        if parsed.skipped:
            msg += f' Not read: {"; ".join(f"row {r} of {why}" if r else why for r, why in parsed.skipped[:5])}.'
    else:
        msg = (
            f'{label} orders file: {len(parsed.orders)} order(s), {parsed.line_count} line(s). '
            f'{created} new, {updated} updated.'
        )
    no_date = [o.order_id for o in orders if not o.ordered_at] if parsed.file_format in ('reverb', 'etsy', SALES_SHEET) else []
    if no_date and not today_only:
        msg += f' Without an order date in the file: {_named(no_date)}.'
    if bought_before:
        msg += (f' Bought before the orders were removed: {_named(bought_before)}. They are not bought by themselves: '
                'check the vendor account before you click Process on one.')
    if closed_added:
        words = {OrderStatus.SHIPPING_COMPLETE: 'shipped', OrderStatus.CANCELLED: 'cancelled',
                 OrderStatus.REFUNDED: 'refunded', OrderStatus.NEW: 'not paid yet'}
        what = ', '.join(f'{closed_added[s]} {word}' for s, word in words.items() if closed_added[s])
        msg += (f' {sum(closed_added.values())} missing order(s) of the last days added that are not open on {label}: '
                f'{what}. They are not bought by themselves.')
    if not_coming:
        msg += f' {not_coming} order(s) that waited for payment are closed on {label} now.'
    if parsed.unreadable:
        left = [f'{key} ({why})' for key, why in parsed.unreadable.items()]
        msg += (f' {len(left)} recent order(s) that are not open could not be added: {", ".join(left[:5])}'
                f'{" ..." if len(left) > 5 else ""}.')
    if parsed.skipped and not sheet:
        msg += f' {len(parsed.skipped)} row(s) skipped (not open orders).'
    if parsed.file_format == 'etsy' and orders:
        msg += ' The Etsy file has no phone numbers: add one in the Sheet if a vendor asks for it.'
    if history and (numbers_saved or trackings_added):
        msg += f' Saved {numbers_saved} vendor order ID(s) and {trackings_added} tracking number(s).'
    return {
        'ok': True,
        'format': parsed.file_format,
        'orders': len(orders),
        'in_file': in_file,
        'lines': parsed.line_count,
        'created': created,
        'updated': updated,
        'already': already,
        'closed_added': sum(closed_added.values()),
        'other_days': in_file - len(orders) if today_only else 0,
        'today': today.isoformat() if today else None,
        'vendor_numbers_saved': numbers_saved,
        'trackings_added': trackings_added,
        'skipped': [{'row': r, 'reason': why} for r, why in parsed.skipped],
        'order_ids': order_ids,
        'message': msg,
    }
