"""Catalog page, Send to Auto Bot: a store's price and stock as the Excel the Reverb/Etsy bots read.

``prepare`` picks the rows and keeps them for an hour as a snapshot, so the file the user downloads to
check is the file ``send`` queues, even when a scrape changes prices in between.

Rules for the rows:
  - A pending product is never in the file. It is checked again when the job is sent.
  - ``sku`` is the store's own marketplace SKU, never the vendor SKU.
  - A failed product goes with quantity 0 and a blank price (the bots leave a blank price alone), so the
    fallback listing price is never sent.
  - A SKU on the Temporary OFS list goes with quantity 0.
  - The status, stock and search filters only narrow the file. Stock is the quantity the file would send.
"""
from __future__ import annotations

import io
import logging
import uuid
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from openpyxl import Workbook, load_workbook

from stores.models import Store
from users.org_scope import organization_user_ids

from . import listing_laptops as ll
from .excel_ingest_views import STORE_CLAIM_HOLD, busy_stores
from .excel_jobs import JOB_TYPES
from .marketplace_catalog import store_is_etsy, store_is_reverb
from .marketplace_push import MANUAL_SYNC_STATUSES, quantize_posted_price
from .models import HebScrapeJob, ProductMapping
from .product_filters import product_search_q
from .temporary_ofs import clamp_mapping_stock

logger = logging.getLogger(__name__)

HEADER = ['store_name', 'sku', 'price', 'quantity']
SCOPES = ('changed', 'all')
STOCKS = ('', 'in', 'out')
PREVIEW_ROWS = 5
SNAPSHOT_TTL = 60 * 60
SNAPSHOTS_KEPT = 4
LAPTOP_ONLINE = timedelta(minutes=2)
_FAILED = ('failed', 'needs_attention')
_TWO_PLACES = Decimal('0.01')


class AutoBotCatalogError(ValueError):
    """Shown to the user. Nothing was queued."""

    def __init__(self, message: str, code: str = 'invalid'):
        super().__init__(message)
        self.code = code


def job_type_for(store) -> str:
    """The bot's price and stock job for this store's marketplace, or '' when no bot covers it."""
    if store_is_reverb(store):
        return 'reverb-stock'
    if store_is_etsy(store):
        return 'etsy-stock'
    return ''


def clean_store_name(raw) -> str:
    """The bots know AMH-ETSY as AMH."""
    return ll.account_name(str(raw or '').strip()[:64])


def _team_ids(user, store) -> set:
    """Users whose jobs count for this store: the viewer's team and the store owner's team."""
    ids = set(organization_user_ids(user))
    if store.user_id:
        ids |= set(organization_user_ids(store.user)) | {store.user_id}
    return ids


def _team_jobs(user, store, job_type: str, store_name: str):
    return HebScrapeJob.objects.filter(
        job_type=job_type, store_name=store_name, requested_by_id__in=_team_ids(user, store),
    )


# --- rows --------------------------------------------------------------------------------------------

def _row_for(pm) -> tuple[str, str] | None:
    """(price, quantity) as the bot reads them, or None when there is nothing ready to send."""
    if pm.sync_status in _FAILED:
        return '', '0'
    price = quantize_posted_price(pm.store_price)
    if price is not None and price <= 0:
        price = None
    if clamp_mapping_stock(pm, 1) == 0:
        return (str(price) if price is not None else ''), '0'
    if price is None or pm.store_stock is None:
        return None
    return str(price), str(max(0, int(pm.store_stock)))


def _money(value) -> str:
    text = str(value if value is not None else '').strip().replace('$', '').replace(',', '')
    if not text:
        return ''
    try:
        return str(Decimal(text).quantize(_TWO_PLACES))
    except InvalidOperation:
        return ''


def _whole(value) -> str:
    text = str(value if value is not None else '').strip()
    try:
        return str(int(Decimal(text))) if text else ''
    except (InvalidOperation, ValueError, OverflowError):
        return ''


def last_updated(user, store, job_type: str, store_name: str) -> dict[str, list[str]]:
    """SKU -> [price, quantity] the bot last set, read from the finished files of earlier jobs.

    A blank cell in a finished file means the bot left that value alone, so the older one stays.
    """
    seen: dict[str, list[str]] = {}
    jobs = _team_jobs(user, store, job_type, store_name).exclude(done_file='').order_by('requested_at')
    for job in jobs:
        try:
            with job.done_file.open('rb') as fh:
                book = load_workbook(io.BytesIO(fh.read()), read_only=True, data_only=True)
            lines = book.active.iter_rows(values_only=True)
            header = [str(h or '').strip().lower() for h in (next(lines, None) or [])]
            columns = [header.index(name) if name in header else None for name in ('sku', 'price', 'quantity')]
            if columns[0] is None:
                continue
            for line in lines:
                sku, price, quantity = (
                    line[c] if c is not None and c < len(line) else None for c in columns
                )
                sku = str(sku if sku is not None else '').strip()
                if not sku:
                    continue
                entry = seen.setdefault(sku, ['', ''])
                entry[0] = _money(price) or entry[0]
                entry[1] = _whole(quantity) or entry[1]
        except Exception:
            # A missing or damaged old file only means more rows count as changed.
            logger.warning('Could not read the finished file of Auto Bot job %s', job.id, exc_info=True)
    return seen


def build_rows(
    user, store, store_name: str, *, vendor_id=None, scope: str = 'changed',
    status: str = '', stock: str = '', search: str = '',
) -> tuple[list, dict]:
    """Rows as ``[mapping id, sku, price, quantity]`` and how many matching products were left out, by reason."""
    base = ProductMapping.objects.filter(store=store, is_active=True)
    if vendor_id:
        base = base.filter(product__vendor_id=vendor_id)
    ready = base.filter(sync_status__in=MANUAL_SYNC_STATUSES)
    wanted = base.filter(product_search_q(search)) if search else base
    skipped = {
        # With a status chosen, pending products are simply not part of the choice.
        'pending': 0 if status else wanted.exclude(sync_status__in=MANUAL_SYNC_STATUSES).count(),
        'not_ready': 0, 'no_sku': 0, 'duplicate': 0, 'unchanged': 0,
    }
    # None means every ready product. The filters are applied after the duplicate check below, so they
    # cannot hide one of two products that disagree about the same listing.
    matching = None
    if status or search:
        chosen = wanted.filter(sync_status__in=[status] if status else MANUAL_SYNC_STATUSES)
        matching = set(chosen.values_list('id', flat=True))

    by_sku: dict[str, list] = {}
    for pm in ready.select_related('product').order_by('product__vendor_sku', 'id').iterator(chunk_size=2000):
        sku = (pm.marketplace_child_sku or '').strip() or (pm.marketplace_parent_sku or '').strip()
        matches = matching is None or pm.id in matching
        if not sku:
            skipped['no_sku'] += matches
            continue
        values = _row_for(pm)
        if values is None:
            skipped['not_ready'] += matches
            continue
        if stock and (int(values[1]) > 0) != (stock == 'in'):
            matches = False
        by_sku.setdefault(sku, []).append(([str(pm.id), sku, *values], matches))

    before = last_updated(user, store, job_type_for(store), store_name) if scope == 'changed' else {}
    rows = []
    for sku, products in by_sku.items():
        found = [row for row, matches in products if matches]
        if not found:
            continue
        if len({(row[2], row[3]) for row, _ in products}) > 1:
            # Two products disagree about one listing: sending either could be wrong.
            skipped['duplicate'] += len(found)
            continue
        skipped['duplicate'] += len(found) - 1
        _, _, price, quantity = found[0]
        old = before.get(sku)
        if old and quantity == old[1] and (not price or price == old[0]):
            skipped['unchanged'] += 1
            continue
        rows.append(found[0])
    return rows, skipped


def workbook_bytes(store_name: str, rows: list) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = 'input'
    sheet.append(HEADER)
    for number, (_, sku, price, quantity) in enumerate(rows, start=2):
        sheet.append([store_name, None, float(price) if price else None, int(quantity)])
        cell = sheet.cell(row=number, column=2, value=sku)
        cell.data_type = 's'  # a SKU starting with "=" stays text
        cell.number_format = '@'
        sheet.cell(row=number, column=3).number_format = '0.00'
    for letter, width in (('A', 14), ('B', 36), ('C', 12), ('D', 12)):
        sheet.column_dimensions[letter].width = width
    sheet.freeze_panes = 'A2'
    buf = io.BytesIO()
    book.save(buf)
    return buf.getvalue()


# --- snapshot ----------------------------------------------------------------------------------------

def _snapshot_key(user, store, snapshot_id='recent') -> str:
    return f'autobot:catalog:{user.id}:{store.id}:{snapshot_id}'


def save_snapshot(user, store, data: dict) -> None:
    """Keep the last few, not just one: with quick filter changes an older preview can finish last."""
    cache.set(_snapshot_key(user, store, data['id']), data, SNAPSHOT_TTL)
    recent = [data['id'], *(cache.get(_snapshot_key(user, store)) or [])]
    for old in recent[SNAPSHOTS_KEPT:]:
        cache.delete(_snapshot_key(user, store, old))
    cache.set(_snapshot_key(user, store), recent[:SNAPSHOTS_KEPT], SNAPSHOT_TTL)


def load_snapshot(user, store, snapshot_id) -> dict:
    try:
        data = cache.get(_snapshot_key(user, store, uuid.UUID(str(snapshot_id)).hex))
    except ValueError:
        data = None
    if not data:
        raise AutoBotCatalogError('This file is out of date. Refresh it and check it again.', 'expired')
    return data


def active_job(user, store, job_type: str, store_name: str) -> HebScrapeJob | None:
    """A price and stock job for this bot store that is still waiting or running."""
    status = HebScrapeJob.Status
    return _team_jobs(user, store, job_type, store_name).filter(
        Q(status=status.PENDING)
        | Q(status=status.CLAIMED, claimed_at__gte=timezone.now() - STORE_CLAIM_HOLD)
    ).first()


def laptop_state(tokens, vendor: str, store_name: str) -> dict:
    """``free``, ``busy``, ``offline`` or ``none`` (no laptop is set up for this store), and a laptop name."""
    usable = ll.laptops_for(tokens, vendor, store_name)
    if not usable:
        return {'state': 'none', 'laptop': ''}
    now = timezone.now()
    # A laptop with several accounts has a token for each, and does one job at a time.
    whole = {t.id: [t, *ll.same_laptop(t, tokens)] for t in usable}
    online = [t for t in usable if any(one.last_used_at and now - one.last_used_at < LAPTOP_ONLINE for one in whole[t.id])]
    if not online:
        return {'state': 'offline', 'laptop': ''}
    working = set(
        HebScrapeJob.objects.filter(
            status=HebScrapeJob.Status.CLAIMED, job_type__gt='', claimed_by_token__in=[one for t in online for one in whole[t.id]],
            claimed_at__gte=now - STORE_CLAIM_HOLD,
        ).values_list('claimed_by_token_id', flat=True)
    )
    free = [t for t in online if not any(one.id in working for one in whole[t.id])]
    if free and store_name not in busy_stores():
        return {'state': 'free', 'laptop': free[0].label}
    return {'state': 'busy', 'laptop': online[0].label}


def prepare(
    user, store, *, store_name: str, vendor_id=None, scope: str = 'changed',
    status: str = '', stock: str = '', search: str = '',
) -> dict:
    job_type = job_type_for(store)
    if not job_type:
        raise AutoBotCatalogError('The Auto Bot only works with Reverb and Etsy stores.')
    if not store_name:
        raise AutoBotCatalogError('Choose the store.')
    if scope not in SCOPES:
        raise AutoBotCatalogError('Choose changed products or all products.')
    if status == 'pending':
        raise AutoBotCatalogError('Pending products are never sent to the bot. Choose another status.')
    if (status and status not in MANUAL_SYNC_STATUSES) or stock not in STOCKS:
        raise AutoBotCatalogError('Choose a status and stock filter from the list.')
    rows, skipped = build_rows(
        user, store, store_name, vendor_id=vendor_id, scope=scope, status=status, stock=stock, search=search,
    )
    stamp = timezone.localtime().strftime('%Y-%m-%d %H%M')
    label = ll.store_label(JOB_TYPES[job_type]['vendor'], store_name)
    snapshot = {
        'id': uuid.uuid4().hex,
        'store_name': store_name,
        'job_type': job_type,
        'file_name': f'{label} price and stock {stamp}.xlsx'.replace('/', '-').replace('\\', '-'),
        'rows': rows,
    }
    save_snapshot(user, store, snapshot)
    return {
        'snapshot': snapshot['id'],
        'store_name': store_name,
        'store_label': label,
        'job_label': JOB_TYPES[job_type]['label'],
        'file_name': snapshot['file_name'],
        'count': len(rows),
        'skipped': skipped,
        'preview': [
            {'store_name': store_name, 'sku': sku, 'price': price, 'quantity': quantity}
            for _, sku, price, quantity in rows[:PREVIEW_ROWS]
        ],
        'active_job': active_job(user, store, job_type, store_name) is not None,
    }


def send(user, store, snapshot_id) -> tuple[HebScrapeJob, int]:
    """Queue the snapshot for the laptops. Returns the job and how many rows were taken out since."""
    snapshot = load_snapshot(user, store, snapshot_id)
    job_type, store_name = snapshot['job_type'], snapshot['store_name']
    with transaction.atomic():
        # Two clicks at once: the second waits here, then sees the first one's job.
        Store.objects.select_for_update().get(pk=store.pk)
        if active_job(user, store, job_type, store_name) is not None:
            raise AutoBotCatalogError(
                f'{store_name} already has a price and stock job waiting or running. '
                'Let it finish or cancel it on the Auto Bot page.', 'active_job',
            )
        still_ready = {
            str(pk) for pk in ProductMapping.objects.filter(
                store=store, is_active=True, sync_status__in=MANUAL_SYNC_STATUSES,
            ).values_list('id', flat=True)
        }
        rows = [row for row in snapshot['rows'] if row[0] in still_ready]
        if not rows:
            raise AutoBotCatalogError('There are no products to send.', 'empty')
        job = HebScrapeJob(
            requested_by=user,
            vendor_code=JOB_TYPES[job_type]['vendor'],
            job_type=job_type,
            store_name=store_name,
            input_name=snapshot['file_name'][:255],
        )
        job.input_file.save(
            f'{job.id}_catalog.xlsx', ContentFile(workbook_bytes(store_name, rows)), save=False,
        )
        job.save()
    cache.delete(_snapshot_key(user, store, snapshot['id']))
    return job, len(snapshot['rows']) - len(rows)
