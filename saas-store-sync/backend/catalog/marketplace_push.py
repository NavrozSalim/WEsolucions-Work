"""Push scraped store_price / store_stock (+ Sears RRP) to the marketplace listing."""
from __future__ import annotations

import logging
from decimal import Decimal, ROUND_HALF_UP

from catalog.marketplace_rrp import adapter_push_kwargs
from catalog.marketplace_catalog import store_is_kogan, store_is_sears, store_is_walmart

logger = logging.getLogger(__name__)

_TWOPL = Decimal('0.01')

# Pending rows have not been priced yet. Failed Costway rows already have stock 0
# and must be included so Manual sync sends that 0 to the marketplace.
MANUAL_SYNC_STATUSES = ('synced', 'scraped', 'failed', 'needs_attention')
_KEEP_FAILED_STATUSES = frozenset({'failed', 'needs_attention'})


def mark_mapping_pushed(
    pm,
    *,
    now=None,
    clear_error: bool = False,
    scrape_error: str | None = None,
    stock=None,
    source: str = 'push',
) -> None:
    """Record a successful stock push.

    A failed or needs-attention row stays failed. The push only sent its current
    stock. Scraped and synced rows become synced. ``stock`` is what was sent
    (defaults to the row's stock after Temporary OFS); it goes to the stock push history.
    """
    from django.utils import timezone

    from catalog.stock_push_log import record_stock_push
    from catalog.temporary_ofs import clamp_mapping_stock

    if stock is None:
        stock = clamp_mapping_stock(pm, int(pm.store_stock or 0))
    record_stock_push(pm, stock, source=source, price=pm.store_price)

    if now is None:
        now = timezone.now()
    previous = (getattr(pm, 'sync_status', None) or '')
    pm.last_sync_time = now
    fields = ['last_sync_time']
    if previous not in _KEEP_FAILED_STATUSES:
        pm.sync_status = 'synced'
        fields.append('sync_status')
        if clear_error:
            pm.scrape_error = (scrape_error or '')[:500] or None
            fields.append('scrape_error')
    pm.save(update_fields=fields)


def manual_sync_mappings(store, vendor_id=None, exclude_vendor_ids=None):
    """Rows Manual sync can update.

    Sears and Walmart need a child SKU or a marketplace id. Kogan matches the
    Google Sheet by catalog SKU (parent SKU, child SKU, or a previously stored
    sheet key), so a blank marketplace id does not drop the row. Kogan also
    includes rows with no price and sends stock 0 without changing the price
    cells. Other marketplaces need a marketplace id and a price. Pending rows
    are left out. Failed rows stay in so their stock 0 is sent.
    """
    from django.db.models import Q

    from catalog.models import ProductMapping

    filters = {
        'store': store,
        'is_active': True,
        'sync_status__in': list(MANUAL_SYNC_STATUSES),
    }
    # A Kogan row with no price still needs stock 0 on the sheet. Other
    # marketplaces cannot post inventory without a price.
    if not store_is_kogan(store):
        filters['store_price__isnull'] = False
    qs = ProductMapping.objects.filter(**filters)
    if store_is_sears(store) or store_is_walmart(store):
        missing_child = Q(marketplace_child_sku__isnull=True) | Q(marketplace_child_sku='')
        missing_id = Q(marketplace_id__isnull=True) | Q(marketplace_id='')
        qs = qs.exclude(missing_child & missing_id)
    elif store_is_kogan(store):
        missing_parent = Q(marketplace_parent_sku__isnull=True) | Q(marketplace_parent_sku='')
        missing_child = Q(marketplace_child_sku__isnull=True) | Q(marketplace_child_sku='')
        missing_id = Q(marketplace_id__isnull=True) | Q(marketplace_id='')
        qs = qs.exclude(missing_parent & missing_child & missing_id)
    else:
        qs = qs.exclude(
            Q(marketplace_id__isnull=True) | Q(marketplace_id=''),
        )
    if vendor_id:
        qs = qs.filter(product__vendor_id=vendor_id)
    if exclude_vendor_ids:
        # Vendors with their own Scheduled Update times push in their own run.
        qs = qs.exclude(product__vendor_id__in=list(exclude_vendor_ids))
    return qs


def quantize_posted_price(price) -> Decimal | None:
    if price is None:
        return None
    try:
        return Decimal(str(price)).quantize(_TWOPL, rounding=ROUND_HALF_UP)
    except Exception:
        return None


def ensure_sears_rrp_configured(store, kwargs: dict) -> None:
    """Sears requires RRP discount % so Standard (RRP) and Sale (posted) can both be sent."""
    if not store_is_sears(store):
        return
    if kwargs.get('rrp') is not None:
        return
    posted = kwargs.get('price')
    raise ValueError(
        'RRP discount (%) is not set for this vendor — configure it in store settings '
        f'so Sears Standard price (RRP) and Sale price (posted {posted}) can be pushed together.'
    )


def _push_held_stock_only(pm, store, *, source: str = 'push') -> tuple[bool, str | None]:
    """Send stock 0 for a Temporary OFS SKU that has no store price yet.

    The usual push needs a price. A held SKU must still go to 0 on the marketplace,
    so only the inventory is sent and the price is left as it is there.
    """
    from store_adapters import get_adapter
    from sync.tasks import _resolve_listing_id_for_pm

    adapter = get_adapter(store)
    listing_id = _resolve_listing_id_for_pm(adapter, pm, store)
    if not listing_id:
        return False, 'no_marketplace_child_sku'
    from catalog.stock_push_log import record_stock_push

    try:
        adapter.update_inventory(listing_id, 0)
        record_stock_push(pm, 0, source=source)
        return True, None
    except Exception as exc:
        logger.warning(
            'Marketplace stock-only push failed pm=%s sku=%s: %s',
            pm.id,
            getattr(pm, 'marketplace_child_sku', None),
            exc,
        )
        record_stock_push(pm, 0, source=source, ok=False, error=str(exc))
        return False, str(exc)[:500]


def push_product_mapping_to_marketplace(
    pm,
    store,
    *,
    price_by_vendor_id=None,
    price_fallback=None,
    source: str = 'push',
) -> tuple[bool, str | None]:
    """
    Push ``pm.store_price`` / ``pm.store_stock`` to the marketplace adapter.

    ``source`` names the caller for the stock push history (``catalog.stock_push_log``).

    Sears: sale price = posted, standard price = computed RRP (when RRP discount % set).
    Returns ``(success, error_or_warning)``.

    On partial Sears success (price OK, inventory blocked), returns
    ``(True, warning_message)``.
    """
    from store_adapters import get_adapter
    from sync.tasks import _resolve_listing_id_for_pm

    from catalog.temporary_ofs import clamp_mapping_stock

    posted = quantize_posted_price(pm.store_price)
    if posted is None:
        if clamp_mapping_stock(pm, 1) == 0:
            return _push_held_stock_only(pm, store, source=source)
        return False, 'no_store_price'

    adapter = get_adapter(store)
    listing_id = _resolve_listing_id_for_pm(adapter, pm, store)
    if not listing_id:
        return False, 'no_marketplace_child_sku'

    kwargs = adapter_push_kwargs(
        store,
        pm,
        posted,
        clamp_mapping_stock(pm, int(pm.store_stock or 0)),
        price_by_vendor_id=price_by_vendor_id,
        price_fallback=price_fallback,
    )

    if store_is_sears(store) and kwargs.get('rrp') is None:
        pct_source = 'RRP discount (%) is not set for this vendor'
        return False, (
            f'{pct_source} — configure it in store settings so Sears Standard price '
            f'(RRP) and Sale price (posted ${posted}) can be pushed together.'
        )

    from catalog.stock_push_log import record_stock_push

    sent_stock = kwargs.get('stock')
    try:
        adapter.update_product(listing_id, **kwargs)
        if sent_stock is not None:
            record_stock_push(pm, sent_stock, source=source, price=posted)
        warning = getattr(adapter, 'last_inventory_warning', None)
        if warning:
            logger.warning(
                'Marketplace push partial success pm=%s sku=%s: %s',
                pm.id,
                getattr(pm, 'marketplace_child_sku', None),
                warning,
            )
        return True, warning
    except Exception as exc:
        logger.warning(
            'Marketplace push failed pm=%s sku=%s: %s',
            pm.id,
            getattr(pm, 'marketplace_child_sku', None),
            exc,
        )
        if sent_stock is not None:
            record_stock_push(pm, sent_stock, source=source, ok=False, error=str(exc), price=posted)
        return False, str(exc)[:500]


def _sears_bulk_items_from_queue(
    store,
    bulk_queue: list[tuple],
    *,
    price_by_vendor_id=None,
    price_fallback=None,
) -> tuple[list[dict], list[dict], dict]:
    """
    Build Sears bulk API items from ``(pm, listing_id, price, stock)`` rows.

    Returns ``(items, pre_failed, pm_by_sku)``.
    """
    from sync.tasks import _adapter_push_kwargs

    items: list[dict] = []
    pre_failed: list[dict] = []
    pm_by_sku: dict[str, object] = {}

    for pm, listing_id, price, stock in bulk_queue:
        sku = str(listing_id or '').strip()
        if not sku:
            pre_failed.append({'sku': '', 'error': 'no_marketplace_child_sku', 'pm': pm})
            continue
        try:
            kwargs = _adapter_push_kwargs(
                store,
                pm,
                price,
                int(stock or 0),
                price_by_vendor_id,
                price_fallback,
            )
        except ValueError as exc:
            pre_failed.append({'sku': sku, 'error': str(exc)[:500], 'pm': pm})
            continue
        items.append({
            'sku': sku,
            'price': kwargs.get('price'),
            'rrp': kwargs.get('rrp'),
            'stock': kwargs.get('stock'),
        })
        pm_by_sku[sku] = pm

    return items, pre_failed, pm_by_sku


def _apply_sears_bulk_push_results(
    pm_by_sku: dict[str, object],
    result: dict,
    *,
    pre_failed: list[dict] | None = None,
) -> dict:
    """Mark product mappings synced / failed from Sears bulk push results."""
    from django.utils import timezone

    now_ok = timezone.now()
    push_ok = 0
    push_fail = 0
    errors: list[dict] = []
    warnings_by_sku = result.get('warnings') or {}

    for row in pre_failed or []:
        push_fail += 1
        pm = row.get('pm')
        err = row.get('error') or 'marketplace_push_failed'
        errors.append({'sku': row.get('sku') or '', 'error': err})
        if pm is not None:
            pm.scrape_error = str(err)[:500]
            pm.save(update_fields=['scrape_error'])

    ok_set = set(result.get('ok') or [])
    failed_list = result.get('failed') or []

    for sku, pm in pm_by_sku.items():
        if sku in ok_set:
            push_ok += 1
            mark_mapping_pushed(
                pm,
                now=now_ok,
                clear_error=True,
                scrape_error=warnings_by_sku.get(sku),
            )
        elif not any(f.get('sku') == sku for f in failed_list):
            continue

    for it in failed_list:
        sku = str(it.get('sku') or '')
        push_fail += 1
        err = it.get('error') or 'Bulk push failed'
        errors.append({'sku': sku, 'error': err})
        pm = pm_by_sku.get(sku)
        if pm is not None:
            pm.scrape_error = str(err)[:500]
            pm.save(update_fields=['scrape_error'])

    return {
        'push_ok': push_ok,
        'push_fail': push_fail,
        'errors': errors,
        'warnings': warnings_by_sku,
        'ok_skus': ok_set,
    }


def _empty_sears_push_stats() -> dict:
    return {
        'push_ok': 0,
        'push_fail': 0,
        'errors': [],
        'warnings': {},
        'ok_skus': set(),
        'skipped': False,
    }


def _merge_sears_push_stats(total: dict, part: dict) -> None:
    total['push_ok'] += int(part.get('push_ok') or 0)
    total['push_fail'] += int(part.get('push_fail') or 0)
    total['errors'].extend(part.get('errors') or [])
    total['ok_skus'] = set(total.get('ok_skus') or []) | set(part.get('ok_skus') or [])
    warnings = dict(total.get('warnings') or {})
    warnings.update(part.get('warnings') or {})
    total['warnings'] = warnings


def flush_sears_bulk_marketplace_push(
    store,
    bulk_queue: list[tuple],
    *,
    price_by_vendor_id=None,
    price_fallback=None,
    on_batch_progress=None,
    lock_owner: str | None = None,
    on_report_wait=None,
    should_abort=None,
) -> dict:
    """
    Push many Sears listings in batched multi-item XML feeds.

    ``bulk_queue`` entries are ``(pm, listing_id, price, stock)``.

    Each finished batch is saved immediately. A worker restart no longer throws
    away the batches Sears already accepted.
    """
    from store_adapters import get_adapter
    from sync.sears_seller_lock import (
        release_sears_seller_lock,
        try_acquire_sears_seller_lock,
    )

    if not store_is_sears(store):
        return {'push_ok': 0, 'push_fail': 0, 'errors': [], 'skipped': True}
    if not bulk_queue:
        return {'push_ok': 0, 'push_fail': 0, 'errors': [], 'skipped': True}

    items, pre_failed, pm_by_sku = _sears_bulk_items_from_queue(
        store,
        bulk_queue,
        price_by_vendor_id=price_by_vendor_id,
        price_fallback=price_fallback,
    )

    if not items:
        stats = _apply_sears_bulk_push_results(pm_by_sku, {'ok': set(), 'failed': []}, pre_failed=pre_failed)
        stats['skipped'] = False
        return stats

    adapter = get_adapter(store)
    seller_id = getattr(adapter, '_seller_id', '') or ''
    owner = lock_owner or str(getattr(store, 'id', '') or 'sears-push')
    seller_locked = False
    if seller_id and not try_acquire_sears_seller_lock(seller_id, owner):
        logger.warning(
            'Sears bulk push skipped for store %s: seller %s already pushing from another store',
            getattr(store, 'id', None),
            seller_id,
        )
        busy_err = (
            f'Sears seller {seller_id} is already syncing from another store. '
            'Wait for the current sync to finish before starting another.'
        )
        failed = [{'sku': it['sku'], 'error': busy_err} for it in items]
        stats = _apply_sears_bulk_push_results(
            pm_by_sku,
            {'ok': set(), 'failed': failed, 'warnings': {}},
            pre_failed=pre_failed,
        )
        stats['skipped'] = True
        stats['reason'] = 'sears_seller_busy'
        return stats

    seller_locked = bool(seller_id)
    bulk_fn = getattr(adapter, 'update_products_bulk', None)
    if not callable(bulk_fn):
        if seller_locked:
            release_sears_seller_lock(seller_id, owner)
        stats = {'push_ok': 0, 'push_fail': len(bulk_queue), 'errors': [], 'skipped': True}
        return stats

    persisted_skus: set[str] = set()
    accumulated = _empty_sears_push_stats()

    def _persist_sku_result(ok_skus, failed, warnings) -> None:
        ok_set = {str(sku) for sku in (ok_skus or set())}
        failed_rows = list(failed or [])
        warning_map = warnings or {}
        touched = set(ok_set) | {str(row.get('sku') or '') for row in failed_rows}
        touched.discard('')
        pending = {
            sku: pm_by_sku[sku]
            for sku in touched
            if sku in pm_by_sku and sku not in persisted_skus
        }
        if not pending:
            return
        part = _apply_sears_bulk_push_results(
            pending,
            {
                'ok': ok_set & set(pending),
                'failed': [
                    row for row in failed_rows
                    if str(row.get('sku') or '') in pending
                ],
                'warnings': {
                    sku: msg for sku, msg in warning_map.items() if sku in pending
                },
            },
        )
        persisted_skus.update(pending.keys())
        _merge_sears_push_stats(accumulated, part)

    def _on_batch(batch_num, total_batches, batch_ok, batch_failed, batch_size, **kwargs):
        if 'ok_skus' in kwargs or 'failed' in kwargs:
            _persist_sku_result(
                kwargs.get('ok_skus'),
                kwargs.get('failed'),
                kwargs.get('warnings'),
            )
        if callable(on_batch_progress):
            on_batch_progress(batch_num, total_batches, batch_ok, batch_failed, batch_size)

    def _result_for(skus, result) -> dict:
        sku_set = set(skus)
        source = result or {}
        return {
            'ok': {str(sku) for sku in (source.get('ok') or set())} & sku_set,
            'failed': [
                row for row in (source.get('failed') or [])
                if str(row.get('sku') or '') in sku_set
            ],
            'warnings': {
                sku: msg
                for sku, msg in (source.get('warnings') or {}).items()
                if sku in sku_set
            },
        }

    def _finish(result, *, fail_remaining_with: str | None = None, cancelled: bool = False) -> dict:
        if pre_failed:
            _merge_sears_push_stats(
                accumulated,
                _apply_sears_bulk_push_results(
                    {},
                    {'ok': set(), 'failed': []},
                    pre_failed=pre_failed,
                ),
            )
        remaining = {
            sku: pm for sku, pm in pm_by_sku.items() if sku not in persisted_skus
        }
        if remaining:
            if fail_remaining_with is not None:
                leftover_result = {
                    'ok': set(),
                    'failed': [
                        {'sku': sku, 'error': fail_remaining_with}
                        for sku in remaining
                    ],
                    'warnings': {},
                }
            else:
                leftover_result = _result_for(remaining, result)
            leftover = _apply_sears_bulk_push_results(remaining, leftover_result)
            persisted_skus.update(remaining.keys())
            _merge_sears_push_stats(accumulated, leftover)
        accumulated['skipped'] = False
        if cancelled or (result or {}).get('cancelled'):
            accumulated['cancelled'] = True
        return accumulated

    try:
        result = bulk_fn(
            items,
            on_batch_complete=_on_batch,
            on_report_wait=on_report_wait,
            should_abort=should_abort,
        ) or {}
    except Exception as exc:
        from sync.push_listings_cancel import PushListingsCancelled

        if isinstance(exc, PushListingsCancelled):
            return _finish(None, cancelled=True)
        logger.warning('Sears bulk marketplace push failed: %s', exc)
        return _finish(None, fail_remaining_with=str(exc)[:500])
    finally:
        if seller_locked:
            release_sears_seller_lock(seller_id, owner)

    return _finish(result, cancelled=bool(result.get('cancelled')))


def bulk_push_sears_scraped_listings(
    store,
    *,
    mappings=None,
    sync_statuses=('scraped', 'failed', 'needs_attention'),
    price_by_vendor_id=None,
    price_fallback=None,
    require_connected: bool = True,
    recently_scraped_minutes: int = 360,
) -> dict:
    """
    After a scrape batch, push Sears rows to the marketplace in bulk.

    Includes successful ``scraped`` rows and recent ``failed`` / ``needs_attention``
    rows (no-price fallback / zero-stock) that were deferred during parallel scrape
    to avoid Sears pricing 403 rate limits.

    Skips when the store is not Sears, not connected, or has no eligible rows.
    """
    from datetime import timedelta

    from django.utils import timezone

    from store_adapters import get_adapter
    from sync.tasks import _build_store_vendor_pricing_inventory_caches, _resolve_listing_id_for_pm

    if not store_is_sears(store):
        return {'push_ok': 0, 'push_fail': 0, 'skipped': True, 'reason': 'not_sears'}

    if require_connected and getattr(store, 'connection_status', None) != 'connected':
        return {'push_ok': 0, 'push_fail': 0, 'skipped': True, 'reason': 'not_connected'}

    if price_by_vendor_id is None and price_fallback is None:
        price_by_vendor_id, price_fallback, _, _ = _build_store_vendor_pricing_inventory_caches(store)

    if mappings is None:
        from catalog.models import ProductMapping

        qs = ProductMapping.objects.filter(
            store=store,
            is_active=True,
            sync_status__in=list(sync_statuses),
            store_price__isnull=False,
        ).select_related('product', 'product__vendor')
        # Limit failed/needs_attention to this scrape window so old failures are not re-pushed.
        minutes = max(0, int(recently_scraped_minutes or 0))
        if minutes > 0 and any(s != 'scraped' for s in sync_statuses):
            cutoff = timezone.now() - timedelta(minutes=minutes)
            from django.db.models import Q

            qs = qs.filter(Q(sync_status='scraped') | Q(last_scrape_time__gte=cutoff))
        mappings = qs

    adapter = get_adapter(store)
    bulk_queue: list[tuple] = []
    push_skipped = 0

    for pm in mappings:
        if pm.store_price is None or not pm.product:
            continue
        listing_id = _resolve_listing_id_for_pm(adapter, pm, store)
        if not listing_id:
            push_skipped += 1
            continue
        bulk_queue.append((pm, listing_id, pm.store_price, int(pm.store_stock or 0)))

    if not bulk_queue:
        return {'push_ok': 0, 'push_fail': 0, 'push_skipped': push_skipped, 'skipped': True}

    stats = flush_sears_bulk_marketplace_push(
        store,
        bulk_queue,
        price_by_vendor_id=price_by_vendor_id,
        price_fallback=price_fallback,
    )
    stats['push_skipped'] = push_skipped
    if stats.get('push_ok'):
        logger.info(
            'Sears bulk marketplace push store=%s ok=%s fail=%s skipped=%s',
            getattr(store, 'id', None),
            stats.get('push_ok'),
            stats.get('push_fail'),
            push_skipped,
        )
    return stats


def apply_post_scrape_marketplace_push(
    pm,
    store,
    *,
    price_by_vendor_id=None,
    price_fallback=None,
) -> None:
    """
    Intentionally a no-op.

    Marketplace pushes (Walmart, Kogan, Sears, etc.) run only when the user clicks
    Manual sync or when the store's schedule fires ``run_store_update``. Scraping
    updates local ``store_price`` / ``store_stock`` and leaves ``sync_status`` as
    ``scraped`` until an explicit push succeeds.
    """
    return
