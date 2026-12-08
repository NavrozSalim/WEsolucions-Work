"""V8 stock and price file.

The user uploads the V8 product file on the store. Column A is the SKU and
column B must be headed "Inventory". A listing's Vendor ID is looked up
against column A. Stock is the Inventory value. The vendor cost is the
"AU Price" column (column H on the current V8 sheet). NZ Price is ignored.

The store's own margins are applied later. This module only reads the file.

The file is rejected when column B is not "Inventory", when "AU Price" is
missing, when a price cell is blank or not a number, or when a SKU appears
more than once. SKUs match without regard to case or surrounding spaces.
"""
from __future__ import annotations

import csv
import io
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

SKU_COL = 0
INVENTORY_COL = 1
INVENTORY_HEADER = "inventory"
AU_PRICE_HEADER = "auprice"
_ALLOWED_SUFFIXES = (".xlsx", ".xlsm", ".csv")
_LIST_LIMIT = 10
_CENTS = Decimal("0.01")


class V8FileError(ValueError):
    """The V8 file breaks a rule; the message says which and is shown to the user."""


def is_v8_vendor_code(code: str | None) -> bool:
    compact = (code or "").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    return compact == "v8"


def v8_key(value) -> str:
    """Matching key for a SKU or Vendor ID: text, trimmed, lower case."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip().lower()


def _cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_stock(value, row_number: int) -> int:
    if value is None:
        return 0
    if isinstance(value, bool):
        raise V8FileError(f'Row {row_number}: Inventory "{value}" is not a number.')
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip().replace(",", "")
    if not text:
        return 0
    try:
        return max(0, int(float(text)))
    except ValueError:
        raise V8FileError(f'Row {row_number}: Inventory "{str(value).strip()[:40]}" is not a number.')


def _more(items: list, limit: int = _LIST_LIMIT) -> str:
    shown = ", ".join(items[:limit])
    extra = len(items) - limit
    return f"{shown} and {extra} more" if extra > 0 else shown


def _header_key(value) -> str:
    return "".join(ch for ch in _cell_text(value).lower() if ch.isalnum())


def _au_price_column(header) -> int:
    """Index of the column headed AU Price. On the V8 sheet that is column H."""
    for idx, cell in enumerate(header):
        if _header_key(cell) == AU_PRICE_HEADER:
            return idx
    raise V8FileError(
        'The V8 file must have an "AU Price" column (column H). The file was not saved.'
    )


def _to_price(value, row_number: int) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise V8FileError(f"Row {row_number}: AU Price is empty.")
    if isinstance(value, str) and not value.strip():
        raise V8FileError(f"Row {row_number}: AU Price is empty.")
    try:
        if isinstance(value, (int, float)):
            dec = Decimal(str(value))
        else:
            text = str(value).strip().replace("$", "").replace(",", "")
            if not text:
                raise V8FileError(f"Row {row_number}: AU Price is empty.")
            dec = Decimal(text)
    except (InvalidOperation, ValueError):
        shown = str(value).strip()[:40]
        raise V8FileError(f'Row {row_number}: AU Price "{shown}" is not a number.')
    if dec < 0:
        raise V8FileError(f'Row {row_number}: AU Price "{dec}" cannot be negative.')
    return dec.quantize(_CENTS, rounding=ROUND_HALF_UP)


def build_v8_stock_map_from_rows(rows) -> dict[str, dict]:
    """Return ``key → {"sku", "inventory", "price", "row"}``.

    ``price`` is the AU Price (vendor cost), before the store's margins.
    Raises V8FileError if the file breaks a rule.
    """
    rows = list(rows or [])
    if not rows:
        raise V8FileError("The V8 file is empty.")
    header = tuple(rows[0] or ())
    heading = _cell_text(header[INVENTORY_COL]) if len(header) > INVENTORY_COL else ""
    if heading.lower() != INVENTORY_HEADER:
        shown = f'"{heading}"' if heading else "empty"
        raise V8FileError(
            f'Column B must be headed "Inventory" (it is {shown}). The file was not saved.'
        )
    price_col = _au_price_column(header)

    stock_map: dict[str, dict] = {}
    first_row: dict[str, int] = {}
    duplicates: dict[str, list[int]] = {}
    for offset, raw in enumerate(rows[1:], start=2):
        row = tuple(raw or ())
        sku = _cell_text(row[SKU_COL]) if len(row) > SKU_COL else ""
        if not sku:
            continue
        key = v8_key(sku)
        if key in first_row:
            duplicates.setdefault(key, [first_row[key]]).append(offset)
            continue
        first_row[key] = offset
        value = row[INVENTORY_COL] if len(row) > INVENTORY_COL else None
        price_cell = row[price_col] if len(row) > price_col else None
        stock_map[key] = {
            "sku": sku,
            "inventory": _to_stock(value, offset),
            "price": _to_price(price_cell, offset),
            "row": offset,
        }

    if duplicates:
        parts = [
            f'{stock_map[key]["sku"]} (rows {", ".join(str(n) for n in rows_)})'
            for key, rows_ in duplicates.items()
        ]
        noun = "SKU appears" if len(parts) == 1 else "SKUs appear"
        raise V8FileError(
            f"{len(parts)} {noun} more than once: {_more(parts)}. "
            "Each SKU must be on one row only. The file was not saved."
        )
    if not stock_map:
        raise V8FileError("The V8 file has no SKUs in column A.")
    return stock_map


def _rows_from_bytes(data: bytes, filename: str) -> list:
    name = (filename or "").strip().lower()
    if not name.endswith(_ALLOWED_SUFFIXES):
        raise V8FileError("The V8 file must be an Excel (.xlsx) or CSV file.")
    if name.endswith(".csv"):
        text = data.decode("utf-8-sig", errors="replace")
        return list(csv.reader(io.StringIO(text)))

    from openpyxl import load_workbook

    try:
        wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise V8FileError(f"Could not open the V8 Excel file: {exc}") from exc
    try:
        ws = wb.worksheets[0]
        return list(ws.iter_rows(values_only=True))
    finally:
        wb.close()


def load_v8_stock_map(data: bytes, filename: str) -> dict[str, dict]:
    """Parse and check a V8 file from its bytes."""
    return build_v8_stock_map_from_rows(_rows_from_bytes(data or b"", filename))


def _lookup_entry(stock_map: dict | None, vendor_id: str | None) -> dict | None:
    if not stock_map:
        return None
    key = v8_key(vendor_id)
    if not key:
        return None
    entry = stock_map.get(key)
    return entry if isinstance(entry, dict) else None


def lookup_v8_stock(stock_map: dict | None, vendor_id: str | None) -> int | None:
    """Stock for ``vendor_id``, or None when it is blank or not in the file."""
    entry = _lookup_entry(stock_map, vendor_id)
    if entry is None:
        return None
    return int(entry.get("inventory") or 0)


def lookup_v8_price(stock_map: dict | None, vendor_id: str | None) -> Decimal | None:
    """AU Price for ``vendor_id``, or None when it is blank or not in the file."""
    entry = _lookup_entry(stock_map, vendor_id)
    if entry is None:
        return None
    price = entry.get("price")
    if price is None:
        return None
    return Decimal(str(price))
