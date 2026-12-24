"""Auto Bot Excel jobs: the Reverb and Etsy bots that run on a laptop.

A job is a ``HebScrapeJob`` row with ``vendor_code`` 'reverb' or 'etsy' and a
``job_type``. The user uploads the Excel on the Auto Bot page, a laptop claims
it through ``/api/v1/ingest/<vendor>/next-job/``, runs the matching bot and
posts back the finished and remaining Excel files.

Kept apart from ``ingest_views.SUPPORTED_VENDORS`` on purpose: the catalog
scrape, scheduled update and progress code loop over that registry and would
otherwise queue URL-scrape jobs for these vendors.
"""
from __future__ import annotations

import io

from openpyxl import Workbook, load_workbook

from stores.fetch_laptops import ETSY_ENDING, account_name

EXCEL_JOB_VENDORS: dict[str, dict] = {
    'reverb': {'scope': 'reverb', 'label': 'Reverb'},
    'etsy': {'scope': 'etsy', 'label': 'Etsy'},
}

_STOCK_COLUMNS = {'required': ['store_name', 'sku'], 'one_of': ['price', 'quantity']}
_SKU_COLUMNS = {'required': ['store_name', 'sku', 'new_sku'], 'one_of': []}
_CREATE_COLUMNS = {'required': ['store_name'], 'one_of': []}

JOB_TYPES: dict[str, dict] = {
    'reverb-create': {'vendor': 'reverb', 'label': 'Reverb - create listings', **_CREATE_COLUMNS},
    'reverb-stock': {'vendor': 'reverb', 'label': 'Reverb - price and stock', **_STOCK_COLUMNS},
    'reverb-sku': {'vendor': 'reverb', 'label': 'Reverb - change SKU', **_SKU_COLUMNS},
    'etsy-create': {'vendor': 'etsy', 'label': 'Etsy - create listings', **_CREATE_COLUMNS},
    'etsy-stock': {'vendor': 'etsy', 'label': 'Etsy - price and stock', **_STOCK_COLUMNS},
    'etsy-sku': {'vendor': 'etsy', 'label': 'Etsy - change SKU', **_SKU_COLUMNS},
}

MAX_EXCEL_BYTES = 20 * 1024 * 1024

# Sample sheets users can download from the Auto Bot page. The headers are the ones the
# bots read; the example row shows the format of each value (replace it with real rows).
_STOCK_TEMPLATE = (
    ['store_name', 'sku', 'price', 'quantity'],
    ['IQ', 'IQ-EXAMPLE-001', '24.99', '5'],
)
_SKU_TEMPLATE = (
    ['store_name', 'sku', 'new_sku', 'upc'],
    ['IQ', 'IQ-EXAMPLE-001', 'IQ-EXAMPLE-001-1', ''],
)


def _for_etsy(template):
    header, example = template
    return header, [example[0] + ETSY_ENDING, *example[1:]]


_REVERB_CREATE_TEMPLATE = (
    ['store_name', 'title', 'description', 'remove_branding', 'price', 'quantity', 'Category',
     'Subcategory', 'sku', 'photos', 'status', 'upc', 'free_shipping'],
    ['IQ', 'Example 38in Beginner Acoustic Guitar Kit', 'Short description of the item.', 'BRANDNAME',
     '137.98', '2', 'Acoustic Guitar Kits', '', 'IQ-EXAMPLE-001', 'https://example.com/photo-1.jpg',
     'draft', '', 'True'],
)
_ETSY_CREATE_TEMPLATE = (
    ['store_name', 'title', 'description', 'photos', 'price', 'quantity', 'sku', 'allow_offers',
     'category', 'tags', 'shipping_profile', 'item_weight', 'package_length', 'package_width',
     'package_height', 'return_policy', 'who_made_it', 'what_is_it', 'when_made', 'shop_section',
     'featured', 'renewal', 'status'],
    ['AMH', 'Example Burgundy Velvet Ribbon 25mm', 'Short description of the item.',
     'https://example.com/photo-1.jpg', '18.50', '50', 'AMH-EXAMPLE-001', 'no', 'Ribbons', '',
     'Standard Ground', '0.6', '8', '6', '3', '30 days', 'Another company', 'A supply or tool',
     '2020–2026', 'Holiday Ribbons', 'yes', 'Automatic', 'Pending'],
)
SAMPLE_TEMPLATES: dict[str, tuple[list[str], list[str]]] = {
    'reverb-create': _REVERB_CREATE_TEMPLATE,
    'reverb-stock': _STOCK_TEMPLATE,
    'reverb-sku': _SKU_TEMPLATE,
    'etsy-create': _for_etsy(_ETSY_CREATE_TEMPLATE),
    'etsy-stock': _for_etsy(_STOCK_TEMPLATE),
    'etsy-sku': _for_etsy(_SKU_TEMPLATE),
}


def sample_template(job_type: str) -> bytes | None:
    """An .xlsx with the header row and one example row for ``job_type`` (None for an unknown type)."""
    sample = SAMPLE_TEMPLATES.get(job_type)
    if sample is None:
        return None
    header, example = sample
    book = Workbook()
    sheet = book.active
    sheet.title = 'input'
    sheet.append(header)
    sheet.append(example)
    for column in sheet.columns:
        width = max(len(str(cell.value or '')) for cell in column)
        sheet.column_dimensions[column[0].column_letter].width = min(max(width + 2, 12), 40)
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()

# Same header spellings the bots accept for the store column.
_STORE_ALIASES = {'store_name', 'store name', 'storename', 'store'}


class ExcelJobError(ValueError):
    """The uploaded file is not a usable Excel for this job type."""


def _normalize(header) -> str:
    text = str(header or '').strip().lower()
    return 'store_name' if text in _STORE_ALIASES else text


def _open(file):
    if getattr(file, 'size', 0) and file.size > MAX_EXCEL_BYTES:
        raise ExcelJobError('The Excel file is larger than 20 MB.')
    name = (getattr(file, 'name', '') or '').lower()
    if not name.endswith('.xlsx'):
        raise ExcelJobError('Upload an .xlsx file.')
    try:
        file.seek(0)
        return load_workbook(file, read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelJobError(f'Could not read the Excel file: {exc}') from exc


def read_sheet(file) -> tuple[list[str], int]:
    """Header names (normalized) and the number of non-blank data rows."""
    wb = _open(file)
    try:
        lines = wb.active.iter_rows(values_only=True)
        header = [_normalize(h) for h in (next(lines, None) or [])]
        rows = sum(
            1 for values in lines
            if values and any(v is not None and str(v).strip() for v in values)
        )
    finally:
        wb.close()
        file.seek(0)
    return header, rows


def validate_upload(job_type: str, file) -> int:
    """Checks the Excel has the columns the bot needs. Returns its data row count."""
    spec = JOB_TYPES.get(job_type)
    if spec is None:
        raise ExcelJobError(f'Unknown job type: {job_type}')
    header, rows = read_sheet(file)
    missing = [c for c in spec['required'] if c not in header]
    if missing:
        raise ExcelJobError(f'The Excel is missing columns: {", ".join(missing)}')
    if spec['one_of'] and not any(c in header for c in spec['one_of']):
        raise ExcelJobError(f'The Excel needs a {" or ".join(spec["one_of"])} column')
    if rows == 0:
        raise ExcelJobError('The Excel has no rows.')
    return rows


def _row_store(raw, vendor: str, only_store: str, number: int) -> str:
    """The account a row belongs to. On an Etsy sheet AMH and AMH-ETSY are the same shop; the bots know it as AMH."""
    store = str(raw if raw is not None else '').strip().upper()
    if store.endswith('.0'):
        store = store[:-2]
    if not store:
        if only_store:
            return only_store
        raise ExcelJobError(f'Row {number} has no store_name.')
    if vendor == 'etsy':
        return account_name(store)
    if store.endswith(ETSY_ENDING) and vendor == 'reverb' and not only_store:
        raise ExcelJobError(f'Row {number} is for {store}, an Etsy store. Choose an Etsy job, or remove that row.')
    return store


def split_by_store(file, only_store: str = '', vendor: str = '') -> dict[str, bytes]:
    """One .xlsx per store_name, each with the uploaded header and that store's rows.

    Each laptop is assigned to a store, so a file with IQ and AMH rows becomes
    two jobs that run on two laptops. ``only_store`` keeps just that store; a row
    without a store_name then belongs to it.
    """
    wb = _open(file)
    try:
        lines = wb.active.iter_rows(values_only=True)
        header = list(next(lines, None) or [])
        while header and (header[-1] is None or not str(header[-1]).strip()):
            header.pop()
        normalized = [_normalize(h) for h in header]
        if 'store_name' not in normalized:
            raise ExcelJobError('The Excel is missing columns: store_name')
        store_col = normalized.index('store_name')
        groups: dict[str, list[list]] = {}
        for number, values in enumerate(lines, start=2):
            values = list(values or [])[: len(header)]
            if not any(v is not None and str(v).strip() for v in values):
                continue
            values += [None] * (store_col + 1 - len(values))
            store = _row_store(values[store_col], vendor, only_store, number)
            values[store_col] = store
            groups.setdefault(store, []).append(values)
    finally:
        wb.close()
        file.seek(0)

    if only_store:
        if only_store not in groups:
            label = only_store + (ETSY_ENDING if vendor == 'etsy' else '')
            raise ExcelJobError(f'The Excel has no rows for store {label}.')
        groups = {only_store: groups[only_store]}

    out: dict[str, bytes] = {}
    for store, rows in groups.items():
        book = Workbook()
        sheet = book.active
        sheet.title = 'input'
        sheet.append(header)
        for row in rows:
            sheet.append(row)
        buf = io.BytesIO()
        book.save(buf)
        out[store] = buf.getvalue()
    return out


def delete_job_files(job) -> None:
    for field in (job.input_file, job.done_file, job.remaining_file):
        if field:
            field.delete(save=False)
