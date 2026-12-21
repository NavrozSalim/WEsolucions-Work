"""Stock push history: which push from this app took a listing to 0 (or back), and why.

Only changes to and from 0 are stored, so a store with thousands of listings pushed
several times a day adds a few rows, not thousands. ``last_pushed_stock`` on the
listing holds the stock the last successful push sent.

Recording never breaks a push: every error is logged and swallowed.
"""
from __future__ import annotations

import logging
import time
from datetime import timedelta

from django.conf import settings
from django.utils import timezone

logger = logging.getLogger(__name__)

# Where the push came from. Stored in ``StockPushLog.source``.
SOURCE_LABELS = {
    'scheduled_update': 'Scheduled Update',
    'push_listings': 'Push to marketplace',
    'manual_push': 'Manual push (Listings page)',
    'scrape_failed': 'Scrape failed, pushed at once',
    'no_price_fallback': 'No vendor price, pushed at fallback price',
    'temporary_ofs': 'Temporary OFS upload',
    'critical_zero': 'Critical zero button',
    'failed_zero': 'Zero failed listings button',
    'catalog_update': 'Catalog upload Update',
    'listing_ended': 'Listing ended (Delete row)',
    'push': 'Push',
}

_PRUNE_EVERY_SEC = 3600
_last_prune = 0.0


def _is_mapping(obj) -> bool:
    return hasattr(obj, 'marketplace_child_sku')


def _sku(obj) -> str:
    if _is_mapping(obj):
        product = getattr(obj, 'product', None)
        return (obj.marketplace_child_sku or obj.marketplace_parent_sku
                or getattr(product, 'vendor_sku', '') or '')
    return getattr(obj, 'sku', '') or getattr(obj, 'external_variant_key', '') or ''


def _vendor_stock(pm):
    from vendor.models import VendorPrice

    try:
        row = VendorPrice.objects.filter(product_id=pm.product_id).order_by('-scraped_at').first()
    except Exception:
        return None
    return None if row is None else row.stock


def zero_reason(obj, source: str = '') -> str:
    """Plain-words reason the app sent stock 0 for this listing."""
    from catalog.temporary_ofs import held_at_zero

    if source in ('critical_zero', 'failed_zero', 'listing_ended'):
        return SOURCE_LABELS[source]
    if _is_mapping(obj):
        product = getattr(obj, 'product', None)
        if held_at_zero(obj.store_id, obj.marketplace_child_sku, obj.marketplace_parent_sku,
                        getattr(product, 'vendor_sku', None)):
            return 'Temporary OFS list'
        if obj.sync_status in ('failed', 'needs_attention'):
            return f'Scrape failed: {obj.scrape_error or "no reason saved"}'
        if source == 'no_price_fallback':
            return f'No vendor price: {obj.scrape_error or ""}'.strip(': ')
        vendor_stock = _vendor_stock(obj)
        if vendor_stock:
            return f'Stock rule turned vendor stock {vendor_stock} into 0'
        return 'Vendor out of stock'
    from catalog.temporary_ofs import listing_is_held

    if listing_is_held(obj):
        return 'Temporary OFS list'
    if (getattr(obj, 'inventory_sync_status', '') or '') == 'failed':
        return f'Scrape failed: {obj.last_scrape_error or "no reason saved"}'
    return 'Vendor out of stock or stock rule turned low stock into 0'


def _maybe_prune() -> None:
    global _last_prune
    now = time.monotonic()
    if now - _last_prune < _PRUNE_EVERY_SEC:
        return
    _last_prune = now
    from catalog.models import StockPushLog

    days = int(getattr(settings, 'STOCK_PUSH_LOG_DAYS', 30) or 30)
    StockPushLog.objects.filter(created_at__lt=timezone.now() - timedelta(days=days)).delete()


def record_stock_push(obj, stock, *, source: str, ok: bool = True, error: str = '', price=None) -> None:
    """Note one push of ``stock`` for a ProductMapping or StoreListing.

    Saves a history row when the push takes the listing to 0 (or tried to), or brings it
    back from 0. A successful push also updates ``last_pushed_stock``.
    """
    try:
        _record(obj, stock, source=source, ok=ok, error=error, price=price)
    except Exception as exc:
        logger.warning('Stock push history not saved for %s: %s', getattr(obj, 'pk', None), exc)


def _record(obj, stock, *, source, ok, error, price) -> None:
    from catalog.models import StockPushLog

    try:
        stock = max(0, int(stock or 0))
    except (TypeError, ValueError):
        stock = 0
    prev = getattr(obj, 'last_pushed_stock', None)
    going_zero = stock == 0 and prev != 0
    back_from_zero = ok and prev == 0 and stock > 0
    if going_zero or back_from_zero:
        is_mapping = _is_mapping(obj)
        if going_zero:
            reason = zero_reason(obj, source)
        else:
            reason = 'Back in stock'
        StockPushLog.objects.create(
            store_id=obj.store_id,
            product_mapping_id=obj.pk if is_mapping else None,
            store_listing_id=None if is_mapping else obj.pk,
            sku=_sku(obj)[:255],
            stock=stock,
            previous_stock=prev,
            price=price,
            source=(source or 'push')[:40],
            reason=reason[:500],
            ok=bool(ok),
            error=(str(error or ''))[:500],
        )
        _maybe_prune()
    if ok and prev != stock:
        type(obj).objects.filter(pk=obj.pk).update(last_pushed_stock=stock)
        obj.last_pushed_stock = stock
