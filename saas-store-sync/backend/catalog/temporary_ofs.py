"""Temporary OFS: hold chosen SKUs at inventory 0 until a later file drops them.

The store keeps one workbook. Uploading another replaces that file and rebuilds
the hold list from it. STATUS Add is on the list. STATUS Remove is off the list.
A SKU that was on the previous file and is missing from the new one leaves the
list. Stock is not filled back in here; the next inventory update writes the
vendor quantity.
"""
from __future__ import annotations

import logging
import os
import re
import time
from io import BytesIO

from django.core.files.base import ContentFile
from django.db import transaction
from django.http import FileResponse, HttpResponse
from django.utils import timezone

from catalog.models import ProductMapping, TemporaryOfsSku, TemporaryOfsUpload
from listings.models import StoreListing

logger = logging.getLogger(__name__)

_CACHE: dict[str, tuple[float, frozenset]] = {}
_CACHE_TTL = 15.0
_MAX_ROWS = 50000
_SHOW = 50
_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class TemporaryOfsError(ValueError):
    """Shown to the user. Nothing was saved."""


def sku_key(raw) -> str:
    """Same key the MyDeal inventory file uses to match a SKU."""
    if raw is None:
        return ''
    text = str(raw).strip()
    if text.endswith('.0') and text[:-2].isdigit():
        text = text[:-2]
    return text.lower()


def ofs_keys(store_id) -> frozenset:
    """Normalized SKUs currently held at 0. Cached briefly so a scrape does not query per row."""
    if not store_id:
        return frozenset()
    sid = str(store_id)
    now = time.monotonic()
    hit = _CACHE.get(sid)
    if hit is not None and now - hit[0] < _CACHE_TTL:
        return hit[1]
    try:
        keys = frozenset(
            TemporaryOfsSku.objects.filter(store_id=store_id).values_list('sku_key', flat=True)
        )
    except Exception:
        logger.exception('Temporary OFS list could not be read for store %s', store_id)
        return frozenset()
    _CACHE[sid] = (now, keys)
    return keys


def invalidate_ofs_keys(store_id=None) -> None:
    if store_id is None:
        _CACHE.clear()
    else:
        _CACHE.pop(str(store_id), None)


def held_at_zero(store_id, *raw_skus) -> bool:
    keys = ofs_keys(store_id)
    if not keys:
        return False
    for raw in raw_skus:
        if sku_key(raw) in keys:
            return True
    return False


def clamp_stock(store_id, stock, *raw_skus):
    """Return 0 when any of these SKUs is on the store's Temporary OFS list."""
    if stock is None or not store_id:
        return stock
    try:
        qty = int(stock)
    except (TypeError, ValueError):
        return stock
    try:
        if held_at_zero(store_id, *raw_skus):
            return 0
    except Exception:
        logger.exception('Temporary OFS check failed for store %s', store_id)
    return qty


def clamp_mapping_stock(mapping, stock):
    product = getattr(mapping, 'product', None)
    vendor_sku = getattr(product, 'vendor_sku', None) if product is not None else None
    return clamp_stock(
        getattr(mapping, 'store_id', None),
        stock,
        getattr(mapping, 'marketplace_child_sku', None),
        getattr(mapping, 'marketplace_parent_sku', None),
        vendor_sku,
    )


def clamp_listing_stock(listing, stock):
    return clamp_stock(
        getattr(listing, 'store_id', None),
        stock,
        getattr(listing, 'sku', None),
        getattr(listing, 'external_variant_key', None),
        getattr(listing, 'external_product_key', None),
    )


def listing_is_held(listing) -> bool:
    return held_at_zero(
        getattr(listing, 'store_id', None),
        getattr(listing, 'sku', None),
        getattr(listing, 'external_variant_key', None),
        getattr(listing, 'external_product_key', None),
    )


def status_payload(store) -> dict:
    upload = TemporaryOfsUpload.objects.filter(store=store).first()
    count = TemporaryOfsSku.objects.filter(store=store).count()
    if upload is None or not upload.source_file:
        return {
            'has_file': False,
            'filename': '',
            'uploaded_at': None,
            'sku_count': count,
        }
    return {
        'has_file': True,
        'filename': upload.original_filename or os.path.basename(upload.source_file.name),
        'uploaded_at': upload.uploaded_at,
        'sku_count': count,
    }


def template_bytes() -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    sheet = book.active
    sheet.title = 'Temporary OFS'
    sheet.append(['SKU', 'STATUS'])
    sheet['A1'].font = Font(bold=True)
    sheet['B1'].font = Font(bold=True)
    sheet.column_dimensions['A'].width = 28
    sheet.column_dimensions['B'].width = 14
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def template_response() -> HttpResponse:
    response = HttpResponse(template_bytes(), content_type=_XLSX)
    response['Content-Disposition'] = 'attachment; filename="Temporary-OFS-template.xlsx"'
    return response


def last_file_response(store) -> FileResponse:
    upload = TemporaryOfsUpload.objects.filter(store=store).first()
    if upload is None or not upload.source_file:
        raise TemporaryOfsError('No Temporary OFS file has been uploaded for this store.')
    name = upload.original_filename or 'Temporary-OFS.xlsx'
    handle = upload.source_file.open('rb')
    return FileResponse(handle, as_attachment=True, filename=name, content_type=_XLSX)


def apply_workbook(store, user, file_obj) -> dict:
    """Replace this store's Temporary OFS file and rebuild the hold list."""
    raw, original = _read_upload(file_obj)
    parsed = _parse_workbook(raw)
    found = _index_store(store, set(parsed))
    hold: dict[str, str] = {}
    unmatched: list[str] = []
    matched_any = False
    for key, (display, status) in parsed.items():
        info = found.get(key)
        if info is None or not _on_store(info):
            unmatched.append(display)
            continue
        matched_any = True
        info['display'] = display
        if status == 'add':
            hold[key] = display
    if not matched_any:
        raise TemporaryOfsError('Nothing was changed. No SKU in this file is on this store.')

    previous = set(
        TemporaryOfsSku.objects.filter(store=store).values_list('sku_key', flat=True)
    )
    hold_keys = set(hold)
    added = hold_keys - previous
    removed = previous - hold_keys

    with transaction.atomic():
        TemporaryOfsSku.objects.filter(store=store).delete()
        TemporaryOfsSku.objects.bulk_create(
            [
                TemporaryOfsSku(store=store, sku_key=key, sku=(display or key)[:255])
                for key, display in hold.items()
            ],
            batch_size=500,
        )
        upload = TemporaryOfsUpload.objects.select_for_update().filter(store=store).first()
        if upload is None:
            upload = TemporaryOfsUpload(store=store)
        if upload.source_file:
            upload.source_file.delete(save=False)
        upload.user = user if getattr(user, 'is_authenticated', False) else None
        upload.original_filename = (original or 'Temporary-OFS.xlsx')[:255]
        upload.source_file.save(_safe_filename(original), ContentFile(raw), save=False)
        upload.uploaded_at = timezone.now()
        upload.save()
        _zero_local(hold_keys, found)

    invalidate_ofs_keys(store.id)
    marketplace = _push_marketplace(store, user, hold_keys, found)
    message = _summary_message(
        filename=upload.original_filename,
        held=len(hold_keys),
        added=len(added),
        removed=len(removed),
        unmatched=unmatched,
        marketplace=marketplace,
    )
    _log(store, user, message, {
        'filename': upload.original_filename,
        'held': len(hold_keys),
        'added': len(added),
        'removed': len(removed),
        'unmatched': unmatched[:_SHOW],
        'unmatched_count': len(unmatched),
    })
    payload = status_payload(store)
    payload.update({
        'added': len(added),
        'kept': len(hold_keys & previous),
        'removed': len(removed),
        'unmatched': unmatched[:_SHOW],
        'unmatched_count': len(unmatched),
        'marketplace': marketplace,
        'message': message,
    })
    return payload


def _read_upload(file_obj) -> tuple[bytes, str]:
    name = str(getattr(file_obj, 'name', '') or '')
    if name and not name.lower().endswith(('.xlsx', '.xlsm')):
        raise TemporaryOfsError('Upload an Excel file (.xlsx).')
    if hasattr(file_obj, 'seek'):
        file_obj.seek(0)
    raw = file_obj.read()
    if isinstance(raw, str):
        raw = raw.encode('utf-8')
    if not raw:
        raise TemporaryOfsError('Nothing was changed. The file is empty.')
    return raw, os.path.basename(name) or 'Temporary-OFS.xlsx'


def _header_token(value) -> str:
    return re.sub(r'[^a-z0-9]', '', str(value or '').lower())


def _status_token(value) -> str:
    return re.sub(r'[^a-z]', '', str(value or '').lower())


def _cell(row, index):
    if index >= len(row):
        return None
    return row[index]


def _parse_workbook(raw: bytes) -> dict[str, tuple[str, str]]:
    """sku_key -> (display sku, 'add' or 'remove'). The last row for a SKU wins."""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        book = load_workbook(BytesIO(raw), read_only=True, data_only=True)
    except (InvalidFileException, OSError, ValueError, KeyError) as exc:
        raise TemporaryOfsError('This file could not be read. Upload an Excel file (.xlsx).') from exc
    try:
        sheets = [sheet for sheet in book.worksheets if (sheet.sheet_state or 'visible') == 'visible']
        if not sheets:
            raise TemporaryOfsError('Nothing was changed. The workbook has no sheet.')
        if len(sheets) > 1:
            raise TemporaryOfsError(
                'Nothing was changed. The workbook has more than one sheet. Keep a single sheet.'
            )
        rows = list(sheets[0].iter_rows(values_only=True))
    finally:
        book.close()

    header_at = sku_at = status_at = None
    for index, row in enumerate(rows[:15]):
        tokens = [_header_token(cell) for cell in row]
        if 'sku' in tokens and 'status' in tokens:
            header_at = index
            sku_at = tokens.index('sku')
            status_at = tokens.index('status')
            break
    if header_at is None:
        raise TemporaryOfsError('Nothing was changed. The sheet needs columns named SKU and STATUS.')

    parsed: dict[str, tuple[str, str]] = {}
    bad_rows: list[int] = []
    data_rows = 0
    for offset, row in enumerate(rows[header_at + 1:], start=header_at + 2):
        sku_raw = _cell(row, sku_at)
        status_raw = _cell(row, status_at)
        sku_text = '' if sku_raw is None else str(sku_raw).strip()
        status_text = '' if status_raw is None else str(status_raw).strip()
        if not sku_text and not status_text:
            continue
        data_rows += 1
        if data_rows > _MAX_ROWS:
            raise TemporaryOfsError(f'Nothing was changed. The sheet has more than {_MAX_ROWS} rows.')
        key = sku_key(sku_text)
        status = _status_token(status_text)
        if not key or status not in ('add', 'remove'):
            bad_rows.append(offset)
            continue
        display = sku_text[:-2] if sku_text.endswith('.0') and sku_text[:-2].isdigit() else sku_text
        parsed[key] = (display, status)
    if bad_rows:
        shown = ', '.join(f'row {n}' for n in bad_rows[:8])
        extra = len(bad_rows) - min(len(bad_rows), 8)
        more = f', and {extra} more' if extra else ''
        raise TemporaryOfsError(
            f'Nothing was changed. STATUS must be Add or Remove ({shown}{more}).'
        )
    if not parsed:
        raise TemporaryOfsError('Nothing was changed. The sheet has no SKU rows.')
    return parsed


def _on_store(info: dict) -> bool:
    return bool(info['mappings'] or info['listings'] or info['on_template'])


def _index_store(store, keys: set[str]) -> dict[str, dict]:
    """Rows on this store whose SKU is in ``keys``."""
    if not keys:
        return {}
    found: dict[str, dict] = {}

    def bucket(key: str) -> dict:
        row = found.get(key)
        if row is None:
            row = {'mappings': [], 'listings': [], 'on_template': False, 'vendor_id': None, 'display': ''}
            found[key] = row
        return row

    mappings = (
        ProductMapping.objects.filter(store=store, is_active=True)
        .select_related('product', 'product__vendor')
    )
    for pm in mappings.iterator(chunk_size=500):
        product = pm.product if pm.product_id else None
        vendor = getattr(product, 'vendor', None) if product is not None else None
        vendor_id = str(vendor.id) if vendor is not None and getattr(vendor, 'id', None) else None
        raws = [
            pm.marketplace_child_sku,
            pm.marketplace_parent_sku,
            getattr(product, 'vendor_sku', None) if product is not None else None,
        ]
        for raw in raws:
            key = sku_key(raw)
            if key not in keys:
                continue
            row = bucket(key)
            if pm not in row['mappings']:
                row['mappings'].append(pm)
            if vendor_id and not row['vendor_id']:
                row['vendor_id'] = vendor_id

    listings = StoreListing.objects.filter(store=store).only(
        'id', 'sku', 'external_variant_key', 'external_product_key',
    )
    for listing in listings.iterator(chunk_size=500):
        for raw in (listing.sku, listing.external_variant_key, listing.external_product_key):
            key = sku_key(raw)
            if key not in keys:
                continue
            row = bucket(key)
            if listing not in row['listings']:
                row['listings'].append(listing)

    from catalog.mydeal_templates import inventory_template_sku_keys

    on_template = inventory_template_sku_keys(store) & keys
    for key in on_template:
        bucket(key)['on_template'] = True
    return found


def _zero_local(hold_keys: set[str], found: dict[str, dict]) -> None:
    mapping_ids = set()
    listing_ids = set()
    for key in hold_keys:
        info = found.get(key) or {}
        for pm in info.get('mappings') or []:
            mapping_ids.add(pm.id)
        for listing in info.get('listings') or []:
            listing_ids.add(listing.id)
    if mapping_ids:
        ProductMapping.objects.filter(id__in=mapping_ids).update(store_stock=0)
    if listing_ids:
        StoreListing.objects.filter(id__in=listing_ids).update(inventory=0, infinite_quantity=False)


def _push_marketplace(store, user, hold_keys: set[str], found: dict[str, dict]) -> str:
    if not hold_keys:
        return 'No SKUs are held, so nothing was sent to the marketplace.'
    try:
        from catalog.mydeal_templates import store_is_mydeal

        if store_is_mydeal(store):
            from listings.mydeal.unmapped_delete import uses_api

            if uses_api(store):
                return _push_api(store, hold_keys)
            return _queue_upload(store, user, hold_keys, found)
        return _push_store_stock(store, user, hold_keys, found)
    except Exception as exc:
        logger.exception('Temporary OFS marketplace update failed for store %s', store.id)
        return f'Marketplace: stock was not sent ({exc}). Local stock is 0.'


def _push_api(store, hold_keys: set[str]) -> str:
    from listings.errors import MarketplaceError
    from listings.mydeal.client import MyDealClient
    from listings.mydeal.unmapped_delete import (
        _QUANTITY_BATCH,
        _catalog_entries,
        _quantity_groups,
    )

    try:
        entries = _catalog_entries(store)
    except MarketplaceError as exc:
        return f'MyDeal: could not read the catalog ({exc}). Local stock is 0.'

    live: dict[str, dict] = {}
    for entry in entries:
        for raw in (entry.get('buyable_sku'), entry.get('external_buyable_id')):
            key = sku_key(raw)
            if key:
                live.setdefault(key, entry)
    push_keys: set[str] = set()
    not_live = 0
    for key in hold_keys:
        entry = live.get(key)
        if entry is None:
            not_live += 1
            continue
        already = int(entry.get('quantity') or 0) == 0 and not entry.get('unlimited')
        if not already:
            push_keys.add(key)
    if not push_keys:
        if not_live:
            return (
                f'MyDeal: {not_live} held SKU(s) are not on the live catalog. Local stock is 0.'
                if not_live == len(hold_keys)
                else f'MyDeal: held SKUs that are on the live catalog are already 0. {not_live} are not on it. Local stock is 0.'
            )
        return 'MyDeal: held SKUs are already 0 on the live catalog. Local stock is 0.'

    groups = _quantity_groups(entries, push_keys)
    client = MyDealClient(store)
    ok_groups = 0
    errors: list[str] = []
    for start in range(0, len(groups), _QUANTITY_BATCH):
        batch = groups[start:start + _QUANTITY_BATCH]
        result = client.update_quantity_price(batch)
        if getattr(result, 'ok', False):
            ok_groups += len(batch)
        else:
            errors.append(getattr(result, 'message', None) or 'MyDeal push failed.')
    note = f'MyDeal: {ok_groups} product group(s) sent with stock 0 for {len(push_keys)} SKU(s).'
    if not_live:
        note += f' {not_live} held SKU(s) are not on the live catalog.'
    if errors:
        note += ' Errors: ' + ' | '.join(errors[:5])
    return note


def _queue_upload(store, user, hold_keys: set[str], found: dict[str, dict]) -> str:
    from catalog.mydeal_templates import _SkuLookup
    from catalog.mydeal_upload_runs import UploadRunError, start_run

    lookup = None
    vendor_ids: list[str] = []
    for key in hold_keys:
        info = found.get(key) or {}
        vendor_id = info.get('vendor_id')
        if not vendor_id and info.get('on_template'):
            if lookup is None:
                lookup = _SkuLookup(store)
            vendor_id = (lookup.vendor(info.get('display') or key).get('id') or '')
        vendor_id = str(vendor_id or '').strip()
        if vendor_id and vendor_id not in vendor_ids:
            vendor_ids.append(vendor_id)
    if not vendor_ids:
        return (
            'MyDeal: these SKUs are not on an inventory template, so no marketplace upload was queued. '
            'Local stock is 0.'
        )
    try:
        run = start_run(store, user, vendor_ids, ['inventory'])
    except UploadRunError as exc:
        return (
            f'MyDeal: upload not queued ({exc}). Local stock is 0. '
            'Use Upload the file on the Marketplace for Stock/Status when the current upload ends.'
        )
    names = ', '.join(v.get('name') or v.get('id') or '' for v in (run.vendors or []))
    return (
        f'MyDeal: inventory upload queued for {names} (run {run.id}). '
        'The file sends stock 0 for held SKUs.'
    )


def _held_rows(hold_keys: set[str], found: dict[str, dict]) -> tuple[list, list]:
    mappings = []
    listings = []
    seen_m: set = set()
    seen_l: set = set()
    for key in hold_keys:
        info = found.get(key) or {}
        for pm in info.get('mappings') or []:
            if pm.id not in seen_m:
                seen_m.add(pm.id)
                pm.store_stock = 0
                mappings.append(pm)
        for listing in info.get('listings') or []:
            if listing.id not in seen_l:
                seen_l.add(listing.id)
                listings.append(listing)
    return mappings, listings


def _push_store_stock(store, user, hold_keys: set[str], found: dict[str, dict]) -> str:
    """Send stock 0 through this store's normal inventory push."""
    from catalog.marketplace_push import push_product_mapping_to_marketplace
    from listings.errors import MarketplaceError
    from listings.listing_service import push_inventory

    mappings, listings = _held_rows(hold_keys, found)
    sent = 0
    failed: list[str] = []
    for pm in mappings:
        ok, err = push_product_mapping_to_marketplace(pm, store, source='temporary_ofs')
        if ok:
            sent += 1
        elif err:
            failed.append(str(err))
    if listings:
        owner = getattr(store, 'user', None) or user
        try:
            result = push_inventory(
                owner, store, [row.id for row in listings], allow_async=False, source='temporary_ofs',
            )
        except MarketplaceError as exc:
            failed.append(str(exc))
        else:
            sent += int(result.get('pushed') or 0)
            if not result.get('ok') and result.get('message'):
                failed.append(str(result.get('message')))
    if not mappings and not listings:
        return 'Local stock is 0. These SKUs have no marketplace listing to update.'
    note = f'Marketplace: stock 0 sent for {sent} product(s).'
    if failed:
        note += ' Not sent: ' + ' | '.join(failed[:5]) + '.'
    note += ' Local stock is 0.'
    return note


def _sample(items: list[str]) -> str:
    shown = items[:_SHOW]
    text = ', '.join(shown)
    extra = len(items) - len(shown)
    if extra > 0:
        text += f', and {extra} more'
    return text


def _summary_message(*, filename: str, held: int, added: int, removed: int, unmatched: list[str], marketplace: str) -> str:
    parts = [
        f'Temporary OFS: {filename} replaced the previous file.',
        f'{held} SKU(s) are held at inventory 0 ({added} new).',
        f'{removed} SKU(s) left the list. Their stock comes back on the next inventory update.',
    ]
    if unmatched:
        parts.append(f'{len(unmatched)} SKU(s) are not on this store: {_sample(unmatched)}.')
    if marketplace:
        parts.append(marketplace)
    return ' '.join(parts)


def _log(store, user, message: str, metadata: dict) -> None:
    from catalog.activity_log import append_catalog_log

    append_catalog_log(
        store.id,
        message,
        action_type='temporary_ofs',
        user_id=getattr(user, 'id', None),
        metadata=metadata,
    )


def _safe_filename(name: str) -> str:
    base = os.path.basename(name or 'Temporary-OFS.xlsx')
    base = re.sub(r'[^A-Za-z0-9._ -]+', '-', base).strip(' .') or 'Temporary-OFS.xlsx'
    if not base.lower().endswith(('.xlsx', '.xlsm')):
        base += '.xlsx'
    return base[:180]
