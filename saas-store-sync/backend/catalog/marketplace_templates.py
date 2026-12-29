"""
Marketplace-specific catalog CSV templates (headers, validation, export layout).

Upload files can use the minimal column set per marketplace; legacy wide templates
still work because all canonical columns are resolved from the header row.
"""
from __future__ import annotations

from typing import Any

from stores.models import Store

# Catalog sample CSV kinds (inventory-only upload). Managed listing
# templates (Lasoo/Etsy/Bunnings create) live in listings.csv_import.
KNOWN_CATALOG_TEMPLATE_KINDS = frozenset({
    'reverb',
    'walmart',
    'sears',
    'kogan',
    'mydeal',
    'etsy',
    'shopify',
})
SKU_AS_PARENT_KINDS = frozenset({'reverb', 'kogan', 'mydeal'})
# Same columns as Kogan, but the SKU is also saved as the child SKU: it keeps two SKUs
# with the same Vendor ID apart. eBay rows still need the parent SKU.
SKU_AS_CHILD_KINDS = frozenset({'etsy', 'shopify'})

# Internal field keys matching EXPECTED_COLUMNS in services.py
INTERNAL_FIELDS = [
    'vendor name',
    'vendor id',
    'is variation',
    'variation id',
    'marketplace name',
    'store name',
    'marketplace parent sku',
    'marketplace child sku',
    'marketplace id',
    'vendor sku',
    'vendor url',
    'action',
    'pack qty',
    'prep fees',
    'shipping fees',
    'fulfillment center id',
    'fulfillment lag time',
]


def store_marketplace_kind(store: Store) -> str:
    m = getattr(store, 'marketplace', None)
    if m is None and getattr(store, 'marketplace_id', None):
        from marketplace.models import Marketplace

        m = Marketplace.objects.filter(pk=store.marketplace_id).only('code', 'name').first()

    code = (getattr(m, 'code', '') or '').strip().lower()
    name = (getattr(m, 'name', '') or '').strip().lower()

    if code in KNOWN_CATALOG_TEMPLATE_KINDS:
        return code
    if 'walmart' in name:
        return 'walmart'
    if 'sears' in name:
        return 'sears'
    if 'reverb' in name:
        return 'reverb'
    if 'kogan' in name:
        return 'kogan'
    if 'mydeal' in name or name in ('woolworths', 'wmp'):
        return 'mydeal'
    if 'etsy' in name:
        return 'etsy'
    if 'shopify' in name:
        return 'shopify'
    if name in KNOWN_CATALOG_TEMPLATE_KINDS:
        return name
    return 'other'


def template_kind_from_store_adapter(store: Store) -> str:
    """
    Listing marketplace for CSV templates, aligned with store_adapters (same as sync/push).
    Works when Marketplace.code is lowercase or name variants differ from FK parsing.

    MyDeal has no store_adapters listing adapter (get_adapter raises). Callers
    must fall through to store_marketplace_kind — never let that raise leak
    into the sample-template download.
    """
    from store_adapters import get_adapter

    try:
        cls_name = type(get_adapter(store)).__name__
    except ValueError:
        return 'other'
    return {
        'ReverbAdapter': 'reverb',
        'WalmartAdapter': 'walmart',
        'SearsAdapter': 'sears',
        'KoganAdapter': 'kogan',
        'EtsyAdapter': 'etsy',
        'ShopifyAdapter': 'shopify',
    }.get(cls_name, 'other')


def resolve_sample_template_kind(store: Store | None = None, kind_param: str = '') -> str:
    """Kind used for catalog/delete sample CSVs (query param wins when known)."""
    param = (kind_param or '').strip().lower()
    if param in KNOWN_CATALOG_TEMPLATE_KINDS:
        return param
    if store is not None:
        kind = template_kind_from_store_adapter(store)
        if kind != 'other':
            return kind
        return store_marketplace_kind(store)
    return 'other'


def normalize_sample_template_action(raw: str) -> str:
    action = (raw or 'catalog').strip().lower()
    if action in ('delete', 'del'):
        return 'delete'
    return 'catalog'


def resolve_catalog_marketplace_kind(store: Store) -> str:
    """Best-effort marketplace kind for catalog ingest/templates (adapter wins over FK code)."""
    kind = template_kind_from_store_adapter(store)
    if kind != 'other':
        return kind
    return store_marketplace_kind(store)


def _norm_header_cell(h: Any) -> str:
    return (str(h) or '').strip().lower().replace('_', ' ')


def col_index(header: list, col_name: str) -> int | None:
    """
    Resolve column index. Exact match first, then header contains full column phrase.
    Short names like "sku" only match exact header "SKU", never a substring of longer headers.
    """
    col_lower = col_name.lower().replace('_', ' ').strip()
    if col_lower == 'sku':
        for i, h in enumerate(header):
            if _norm_header_cell(h) == 'sku':
                return i
        return None
    for i, h in enumerate(header):
        if _norm_header_cell(h) == col_lower:
            return i
    for i, h in enumerate(header):
        h_clean = _norm_header_cell(h)
        if col_lower in h_clean:
            return i
    return None


def _apply_header_alias(idx: dict[str, int | None], header: list, field_key: str, aliases: tuple[str, ...]) -> None:
    if idx.get(field_key) is not None:
        return
    for alias in aliases:
        i = col_index(header, alias)
        if i is not None:
            idx[field_key] = i
            return


def _apply_sears_header_aliases(idx: dict[str, int | None], header: list) -> None:
    """Map common Sears export column names; Vendor SKU is never used for Sears listing identity."""
    _apply_header_alias(
        idx,
        header,
        'marketplace child sku',
        ('child sku', 'sears child sku', 'item id', 'item-id', 'child item id', 'child item sku'),
    )
    _apply_header_alias(
        idx,
        header,
        'marketplace parent sku',
        ('parent sku', 'sears parent sku', 'parent item id'),
    )
    _apply_header_alias(idx, header, 'marketplace id', ('listing id', 'sears listing id'))
    _apply_header_alias(idx, header, 'marketplace name', ('marketplace',))


def build_field_indices(header: list, store: Store) -> dict[str, int | None]:
    """Map internal field keys to column indices (with marketplace-aware SKU alias)."""
    idx: dict[str, int | None] = {k: col_index(header, k) for k in INTERNAL_FIELDS}

    sku_i = col_index(header, 'sku')
    if sku_i is None:
        # "Listing SKU" etc.
        for alt in ('listing sku', 'marketplace sku'):
            sku_i = col_index(header, alt)
            if sku_i is not None:
                break

    kind = resolve_catalog_marketplace_kind(store)
    if sku_i is not None:
        if kind in SKU_AS_PARENT_KINDS:
            if idx['marketplace parent sku'] is None:
                idx['marketplace parent sku'] = sku_i
        elif kind == 'walmart' or kind in SKU_AS_CHILD_KINDS:
            if idx['marketplace child sku'] is None:
                idx['marketplace child sku'] = sku_i
            if idx['marketplace parent sku'] is None:
                idx['marketplace parent sku'] = sku_i
        elif kind == 'sears':
            if idx['marketplace child sku'] is None:
                idx['marketplace child sku'] = sku_i
            if idx['marketplace parent sku'] is None:
                idx['marketplace parent sku'] = sku_i
        else:
            if idx['marketplace parent sku'] is None:
                idx['marketplace parent sku'] = sku_i
            elif idx['marketplace child sku'] is None:
                idx['marketplace child sku'] = sku_i
            elif idx['vendor sku'] is None:
                idx['vendor sku'] = sku_i

    fc_i = col_index(header, 'fulfillment center id')
    if fc_i is None:
        for alt in ('ship node', 'fc id', 'fulfillment center'):
            fc_i = col_index(header, alt)
            if fc_i is not None:
                break
    if fc_i is not None and idx.get('fulfillment center id') is None:
        idx['fulfillment center id'] = fc_i

    lt_i = col_index(header, 'fulfillment lag time')
    if lt_i is None:
        for alt in ('lag time', 'fulfillmentlagtime', 'lag days'):
            lt_i = col_index(header, alt)
            if lt_i is not None:
                break
    if lt_i is not None and idx.get('fulfillment lag time') is None:
        idx['fulfillment lag time'] = lt_i

    if kind == 'sears':
        _apply_sears_header_aliases(idx, header)

    return idx


def validate_marketplace_headers(indices: dict[str, int | None], store: Store) -> str | None:
    """Return an error message if required columns for this marketplace are missing."""

    def _req(key: str) -> bool:
        return indices.get(key) is not None

    if not _req('vendor name') or not _req('store name') or not _req('action'):
        return 'Required columns missing: Vendor Name, Store Name, and Action are required.'

    kind = resolve_catalog_marketplace_kind(store)

    if kind in SKU_AS_PARENT_KINDS:
        label = {'kogan': 'Kogan', 'mydeal': 'MyDeal'}.get(kind, 'Reverb')
        has_listing_sku = _req('marketplace parent sku')
        has_vendor_ref = _req('vendor url') or _req('vendor id')
        if not has_listing_sku:
            return (
                f'{label} uploads require a listing SKU column: use "SKU" or "Marketplace Parent SKU".'
            )
        if not has_vendor_ref:
            return f'{label} uploads require "Vendor URL" and/or "Vendor ID" (for vendor lookup and scraping).'

    elif kind == 'walmart':
        for col, label in (
            ('pack qty', 'Pack QTY'),
            ('prep fees', 'Prep Fees'),
            ('shipping fees', 'Shipping Fees'),
            ('fulfillment center id', 'Fulfillment Center ID'),
            ('fulfillment lag time', 'Lag Time'),
        ):
            if not _req(col):
                return f'Walmart uploads require column: {label}'
        has_sku = (
            _req('marketplace child sku')
            or _req('marketplace parent sku')
            or _req('vendor sku')
        )
        if not has_sku:
            return (
                'Walmart uploads require a SKU column: use "SKU", "Marketplace Child SKU", '
                '"Marketplace Parent SKU", or "Vendor SKU".'
            )
        if not _req('vendor url') and not _req('vendor id'):
            return 'Walmart uploads require "Vendor URL" and/or "Vendor ID".'

    elif kind in SKU_AS_CHILD_KINDS:
        label = {'shopify': 'Shopify'}.get(kind, 'Etsy')
        if not (_req('marketplace child sku') or _req('marketplace parent sku') or _req('vendor sku')):
            return f'{label} uploads require a listing SKU column: use "SKU".'
        if not _req('vendor url') and not _req('vendor id'):
            return f'{label} uploads require "Vendor URL" and/or "Vendor ID" (for vendor lookup and scraping).'

    elif kind == 'sears':
        if not _req('marketplace child sku'):
            return (
                'Sears uploads require Marketplace Child SKU (or Child SKU / SKU column). '
                'Vendor SKU is not used for Sears — use Marketplace Child SKU.'
            )
        if not _req('vendor url') and not _req('vendor id'):
            return 'Sears uploads require Vendor URL and/or Vendor ID.'

    return None


def sample_template_filename(store: Store, action: str = 'catalog') -> str:
    return sample_template_filename_for_kind(
        resolve_catalog_marketplace_kind(store),
        action=action,
    )


def sample_template_filename_for_kind(kind: str, action: str = 'catalog') -> str:
    action = normalize_sample_template_action(action)
    kind = (kind or 'other').strip().lower() or 'other'
    if action == 'delete':
        if kind == 'other':
            return 'catalog_delete_template.csv'
        return f'catalog_delete_template_{kind}.csv'
    if kind == 'other':
        return 'catalog_upload_template.csv'
    return f'catalog_upload_template_{kind}.csv'


def sample_template_rows(store: Store, action: str = 'catalog') -> tuple[list[str], list[list[str]]]:
    """CSV header row + example data rows for the store's marketplace."""
    return sample_template_rows_for_kind(
        resolve_catalog_marketplace_kind(store),
        action=action,
    )


def _to_delete_sample_rows(headers: list[str], rows: list[list[str]]) -> list[list[str]]:
    """Same columns as the catalog file; one example row with Action=Delete."""
    action_i = next(
        (i for i, h in enumerate(headers) if str(h).strip().lower() == 'action'),
        None,
    )
    src = rows[:1] if rows else [[''] * len(headers)]
    out: list[list[str]] = []
    for row in src:
        cells = list(row) + [''] * max(0, len(headers) - len(row))
        cells = cells[: len(headers)]
        if action_i is not None:
            cells[action_i] = 'Delete'
        out.append(cells)
    return out


def sample_template_rows_for_kind(
    kind: str,
    action: str = 'catalog',
) -> tuple[list[str], list[list[str]]]:
    """CSV header + example rows for this marketplace.

    action=delete keeps the same columns (so ingest still accepts the file)
    and sets the sample Action to Delete — only those SKUs are removed.
    """
    headers, rows = _catalog_template_rows_for_kind(kind)
    if normalize_sample_template_action(action) == 'delete':
        return headers, _to_delete_sample_rows(headers, rows)
    return headers, rows


def _catalog_template_rows_for_kind(kind: str) -> tuple[list[str], list[list[str]]]:
    kind = (kind or 'other').strip().lower() or 'other'
    if kind == 'walmart':
        headers = [
            'Vendor Name',
            'Vendor ID',
            'Marketplace Name',
            'Store Name',
            'SKU',
            'Vendor URL',
            'Action',
            'Pack QTY',
            'Prep Fees',
            'Shipping Fees',
            'Fulfillment Center ID',
            'Lag Time',
        ]
        rows = [
            [
                'Amazon',
                '',
                'Walmart',
                'My Store',
                'WM-ITEM-001',
                'https://www.amazon.com/dp/B0TEST123',
                'Add',
                '1',
                '2.50',
                '5.00',
                '861260459919982593',
                '1',
            ],
            [
                'Amazon',
                '',
                'Walmart',
                'My Store',
                'WM-ITEM-002',
                '',
                'Update',
                '2',
                '1.00',
                '3.75',
                '861260459919982593',
                '1',
            ],
        ]
        return headers, rows

    if kind == 'sears':
        headers = [
            'Vendor Name',
            'Vendor ID',
            'Store Name',
            'Marketplace Parent SKU',
            'Marketplace Child SKU',
            'Vendor URL',
            'Action',
        ]
        rows = [
            [
                'AmazonUS',
                'B0TEST123',
                'My Store',
                'PARENT-1',
                'CHILD-1',
                'https://www.amazon.com/dp/B0TEST123',
                'Add',
            ],
        ]
        return headers, rows

    if kind == 'other':
        headers = [
            'Vendor Name',
            'Vendor ID',
            'Is Variation',
            'Variation ID',
            'Marketplace Name',
            'Store Name',
            'Marketplace Parent SKU',
            'Marketplace Child SKU',
            'Marketplace ID',
            'Vendor SKU',
            'Vendor URL',
            'Action',
            'Pack QTY',
            'Prep Fees',
            'Shipping Fees',
        ]
        rows = [
            [
                'Amazon',
                '',
                'No',
                '',
                'Marketplace',
                'My Store',
                'LISTING-SKU-001',
                '',
                '',
                '',
                'https://www.amazon.com/dp/B0TEST123',
                'Add',
                '',
                '',
                '',
            ],
        ]
        return headers, rows

    # reverb / kogan / mydeal / etsy / shopify: same SKU-based catalog columns, different label
    marketplace_label = {
        'kogan': 'Kogan',
        'mydeal': 'MyDeal',
        'etsy': 'Etsy',
        'shopify': 'Shopify',
    }.get(kind, 'Reverb')
    headers = [
        'Vendor Name',
        'Vendor ID',
        'Marketplace Name',
        'Store Name',
        'SKU',
        'Vendor URL',
        'Action',
    ]
    rows = [
        [
            'AmazonUS',
            '',
            marketplace_label,
            'My Store',
            'LISTING-SKU-001',
            'https://www.amazon.com/dp/B0TEST123',
            'Add',
        ],
        [
            'EbayUS',
            '123456789',
            marketplace_label,
            'My Store',
            'LISTING-SKU-002',
            '',
            'Add',
        ],
    ]
    return headers, rows


def export_headers_for_store(store: Store, *, include_posted: bool = False) -> list[str]:
    """Column headers for download / error CSV matching this store's template."""
    headers, _ = sample_template_rows(store)
    kind = store_marketplace_kind(store)
    if kind == 'other':
        headers = [
            'Vendor Name',
            'Vendor ID',
            'Is Variation',
            'Variation ID',
            'Marketplace Name',
            'Store Name',
            'Marketplace Parent SKU',
            'Marketplace Child SKU',
            'Marketplace ID',
            'Vendor SKU',
            'Vendor URL',
            'Action',
            'Pack QTY',
            'Prep Fees',
            'Shipping Fees',
        ]
    if include_posted:
        return [*headers, 'Posted Price', 'Posted Inventory']
    return headers


def upload_row_to_cells(
    r,
    store: Store,
    *,
    include_posted: bool = False,
    posted_price: str = '',
    posted_inventory: str = '',
) -> list[str]:
    """Flatten a CatalogUploadRow (+ optional mapping) to CSV cells for export."""
    kind = store_marketplace_kind(store)

    def sku_reverb() -> str:
        return (
            (r.marketplace_parent_sku_raw or '').strip()
            or (r.marketplace_child_sku_raw or '').strip()
            or (r.vendor_sku_raw or '').strip()
        )

    def sku_walmart() -> str:
        return (
            (r.marketplace_child_sku_raw or '').strip()
            or (r.marketplace_parent_sku_raw or '').strip()
            or (r.vendor_sku_raw or '').strip()
        )

    if kind == 'walmart':
        cells = [
            r.vendor_name_raw or '',
            r.vendor_id_raw or '',
            r.marketplace_name_raw or '',
            r.store_name_raw or '',
            sku_walmart(),
            r.vendor_url_raw or '',
            r.action_raw or 'Add',
            r.pack_qty_raw or '',
            r.prep_fees_raw or '',
            r.shipping_fees_raw or '',
            r.fulfillment_center_id_raw or '',
            r.fulfillment_lag_time_raw or '',
        ]
    elif kind == 'sears':
        cells = [
            r.vendor_name_raw or '',
            r.vendor_id_raw or '',
            r.is_variation_raw or '',
            r.variation_id_raw or '',
            r.marketplace_name_raw or '',
            r.store_name_raw or '',
            r.marketplace_parent_sku_raw or '',
            r.marketplace_child_sku_raw or '',
            r.marketplace_id_raw or '',
            r.vendor_url_raw or '',
            r.action_raw or 'Add',
        ]
    elif kind in SKU_AS_PARENT_KINDS or kind in SKU_AS_CHILD_KINDS:
        cells = [
            r.vendor_name_raw or '',
            r.vendor_id_raw or '',
            r.marketplace_name_raw or '',
            r.store_name_raw or '',
            sku_walmart() if kind in SKU_AS_CHILD_KINDS else sku_reverb(),
            r.vendor_url_raw or '',
            r.action_raw or 'Add',
        ]
    else:
        cells = [
            r.vendor_name_raw or '',
            r.vendor_id_raw or '',
            r.is_variation_raw or '',
            r.variation_id_raw or '',
            r.marketplace_name_raw or '',
            r.store_name_raw or '',
            r.marketplace_parent_sku_raw or '',
            r.marketplace_child_sku_raw or '',
            r.marketplace_id_raw or '',
            r.vendor_sku_raw or '',
            r.vendor_url_raw or '',
            r.action_raw or 'Add',
            r.pack_qty_raw or '',
            r.prep_fees_raw or '',
            r.shipping_fees_raw or '',
        ]

    if include_posted:
        cells.extend([posted_price, posted_inventory])
    return cells
