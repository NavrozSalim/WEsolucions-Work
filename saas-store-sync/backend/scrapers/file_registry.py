"""File vendor registry shared by scraper progress, Team and inventory uploads.

Register a parser here to expose a new file vendor in Team automatically.
"""
from dataclasses import dataclass

from scrapers.nora_au_ingest import is_nora_vendor_code, load_nora_stock_map_from_file
from scrapers.v8_ingest import is_v8_vendor_code, load_v8_stock_map
from scrapers.wallkoala_ingest import is_wallkoala_vendor_code, load_wallkoala_feed_from_file
from stores.inventory_file import NamedBytes


@dataclass(frozen=True)
class FileVendor:
    kind: str
    label: str
    matches: object
    parse: object
    extensions: tuple
    count: object = len


FILE_VENDORS = (
    FileVendor('v8', 'V8', is_v8_vendor_code, load_v8_stock_map, ('.xlsx', '.xlsm', '.csv')),
    FileVendor('wallkoala', 'Wallkoala', is_wallkoala_vendor_code,
               lambda data, name: load_wallkoala_feed_from_file(NamedBytes(data, name)),
               ('.xlsx', '.xlsm', '.xls', '.csv'), lambda feed: len({id(v) for v in feed.values()})),
    FileVendor('nora', 'Nora Inventory', is_nora_vendor_code,
               lambda data, name: load_nora_stock_map_from_file(NamedBytes(data, name)),
               ('.xlsx', '.xlsm', '.xls')),
)


def file_vendor(code):
    return next((entry for entry in FILE_VENDORS if entry.matches(code)), None)


def available_file_vendors():
    from vendor.models import Vendor
    return [v for v in Vendor.objects.order_by('name') if file_vendor(v.code)]


def parse_inventory(vendor, payload, name):
    entry = file_vendor(vendor.code)
    if not entry or not name.lower().endswith(entry.extensions):
        raise ValueError('Unsupported inventory file type for this vendor.')
    return entry.count(entry.parse(payload, name))
