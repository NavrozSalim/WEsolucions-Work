"""V8 file for a store: load it and look up stock and AU Price by Vendor ID."""
from __future__ import annotations

import logging
from decimal import Decimal

from scrapers.v8_ingest import is_v8_vendor_code, load_v8_stock_map, lookup_v8_price, lookup_v8_stock
from stores.inventory_file import read_saved_inventory

logger = logging.getLogger("stores.v8")

NO_FILE_MESSAGE = (
    "Upload the V8 file in Store Settings "
    "(column A SKU, column B Inventory, column H AU Price)."
)


def get_v8_inventory_settings(store):
    from stores.models import StoreVendorInventorySettings

    for inv in StoreVendorInventorySettings.objects.filter(store=store).select_related("vendor"):
        if is_v8_vendor_code(getattr(inv.vendor, "code", "")):
            return inv
    return None


def load_store_v8_stock_map(store) -> dict | None:
    """Vendor ID → stock entry for ``store``, or None when no V8 file is saved."""
    inv = get_v8_inventory_settings(store)
    if inv is None or not (inv.nora_inventory_file or inv.inventory_file_bytes):
        return None
    try:
        blob = read_saved_inventory(inv)
        if not blob:
            name = inv.nora_inventory_file.name if inv.nora_inventory_file else ""
            raise FileNotFoundError(f"V8 file is missing from this server: {name}")
        filename = inv.nora_inventory_original_name or (
            inv.nora_inventory_file.name if inv.nora_inventory_file else ""
        ) or "v8.xlsx"
        return load_v8_stock_map(blob, filename)
    except Exception:
        logger.exception("Failed to read V8 file for store %s", getattr(store, "id", None))
        raise


def load_store_v8(store) -> tuple[dict | None, object]:
    """(stock map or None, V8 inventory-settings vendor pk or None). Never raises."""
    stock_map = None
    vendor_pk = None
    try:
        inv = get_v8_inventory_settings(store)
        if inv is not None:
            vendor_pk = inv.vendor_id
        stock_map = load_store_v8_stock_map(store)
    except Exception as err:
        logger.warning("V8 file unavailable for store %s: %s", getattr(store, "id", None), err)
        stock_map = None
    return stock_map, vendor_pk


def product_uses_v8(product) -> bool:
    vendor = getattr(product, "vendor", None)
    return is_v8_vendor_code(getattr(vendor, "code", None))


def resolve_v8_vendor_id(product, row=None) -> str:
    """The Vendor ID given for a catalog product when it was added or updated."""
    if row is not None:
        raw = (getattr(row, "vendor_id_raw", None) or "").strip()
        if raw:
            return raw
    return (getattr(product, "inventory_vendor_id", None) or "").strip()


def _require_v8_key(stock_map: dict | None, vendor_id: str) -> str:
    if stock_map is None:
        raise ValueError(NO_FILE_MESSAGE)
    key = (vendor_id or "").strip()
    if not key:
        raise ValueError("Vendor ID is required for V8")
    return key


def v8_stock(stock_map: dict | None, vendor_id: str) -> int:
    """Stock for a Vendor ID. Raises ValueError with the reason when it cannot be found."""
    key = _require_v8_key(stock_map, vendor_id)
    stock = lookup_v8_stock(stock_map, key)
    if stock is None:
        raise ValueError(f'Vendor ID "{key}" not in V8 file')
    return stock


def v8_price(stock_map: dict | None, vendor_id: str) -> Decimal:
    """AU Price (vendor cost) for a Vendor ID. Raises ValueError when it cannot be found."""
    key = _require_v8_key(stock_map, vendor_id)
    price = lookup_v8_price(stock_map, key)
    if price is None:
        if lookup_v8_stock(stock_map, key) is None:
            raise ValueError(f'Vendor ID "{key}" not in V8 file')
        raise ValueError(f'Vendor ID "{key}" has no AU Price in the V8 file')
    return price
