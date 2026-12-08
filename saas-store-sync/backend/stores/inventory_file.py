"""Nora and Wallkoala spreadsheets stored in Postgres.

The AU worker does not share the main server's media disk. The bytes saved
on upload are what that worker reads.
"""
from __future__ import annotations

import io


class NamedBytes(io.BytesIO):
    """File-like wrapper so the Excel parsers accept a database copy."""

    def __init__(self, data: bytes, name: str):
        super().__init__(data)
        self.name = name or 'inventory.xlsx'

    def chunks(self, chunk_size: int = 64 * 1024):
        self.seek(0)
        while True:
            chunk = self.read(chunk_size)
            if not chunk:
                break
            yield chunk


def read_saved_inventory(inv) -> bytes:
    """Return the spreadsheet bytes, from the database first.

    When only the local file exists, copy it into the database so the next
    read on another server does not need that disk.
    """
    blob = getattr(inv, 'inventory_file_bytes', None)
    if blob:
        return bytes(blob)
    field = getattr(inv, 'nora_inventory_file', None)
    if not field:
        return b''
    try:
        field.open('rb')
        data = field.read() or b''
    except Exception:
        return b''
    finally:
        try:
            field.close()
        except Exception:
            pass
    if data:
        inv.inventory_file_bytes = data
        inv.save(update_fields=['inventory_file_bytes'])
    return data


def save_inventory_file(store, vendor, payload, name):
    """The single store upload save path; callers validate before entering it."""
    from decimal import Decimal
    from django.core.files.base import ContentFile
    from django.db import transaction
    from django.utils import timezone
    from stores.models import StoreInventoryRangeMultiplier, StoreVendorInventorySettings
    from catalog.scrape_progress import invalidate_scrape_progress_cache

    inv, created = StoreVendorInventorySettings.objects.get_or_create(
        store=store, vendor=vendor, defaults={'rule_type': 'multiplier'},
    )
    if created:
        StoreInventoryRangeMultiplier.objects.create(
            inventory_settings=inv, from_value=Decimal('0'), to_value=Decimal('999999999'),
            range_type='multiplier', multiplier=Decimal('1'),
        )
    old_name = inv.nora_inventory_file.name
    storage = inv.nora_inventory_file.storage
    inv.nora_inventory_file = ContentFile(payload, name=name)
    inv.inventory_file_bytes = payload
    inv.nora_inventory_original_name = name
    inv.nora_inventory_uploaded_at = timezone.now()
    inv.save(update_fields=['nora_inventory_file', 'inventory_file_bytes', 'nora_inventory_original_name',
                            'nora_inventory_uploaded_at', 'updated_at'])
    if old_name and old_name != inv.nora_inventory_file.name:
        transaction.on_commit(lambda: storage.delete(old_name), robust=True)
    invalidate_scrape_progress_cache(store.id)
    transaction.on_commit(lambda: invalidate_scrape_progress_cache(store.id), robust=True)
    return inv
