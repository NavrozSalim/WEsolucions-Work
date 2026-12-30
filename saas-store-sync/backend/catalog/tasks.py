"""
Catalog Celery tasks: sync, scrape, update.
"""
import logging
import time
import uuid
from datetime import timedelta

from celery import chord, group, shared_task
from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.utils import timezone
from django.db import transaction
from django.db.models import Q
from decimal import Decimal

from scrapers.stop_signal import ScrapeStopped, scrape_stop_check

logger = logging.getLogger(__name__)

# If no server-scrapable listing leaves ``pending`` (scraped or failed) within this
# window, assume the scraper is stuck and stop early. Ingest-only rows do not
# count — the timer starts on the first non-ingest pending row.
def _stall_no_pending_timedelta() -> timedelta:
    """Wall time without moving a server-scrapable row off ``pending`` before we stop early."""
    try:
        m = int(getattr(settings, 'CATALOG_SCRAPE_STALL_MINUTES', 20) or 20)
    except (TypeError, ValueError):
        m = 20
    m = max(5, min(120, m))
    return timedelta(minutes=m)

from .celery_scrape_state import (
    current_celery_scrape_root_task_id,
    mark_celery_scrape_worker_started,
    should_abort_celery_scrape,
    touch_celery_scrape_heartbeat,
)

# A lane sends its next batch only when the current one ends. Lanes can run
# for days on a large store, so the lane counter must outlive the run.
_SCRAPE_LANE_COUNTER_TTL = 14 * 24 * 3600
# Write the heartbeat at most this often per worker loop.
_SCRAPE_HEARTBEAT_EVERY_SEC = 60
from .models import (
    CatalogUpload,
    CatalogUploadRow,
    CatalogSyncLog,
    ProductMapping,
    StoreCatalogCeleryScrapeState,
)
from .marketplace_catalog import listing_sku_lookup_order, store_is_reverb, store_is_sears, vendor_is_ebay
from .scrape_failure import is_vendor_block, leave_pending_after_block
from .services import _normalize
from products.models import Product
from vendor.models import Vendor


def _costco_au_runs_on_server(*, here: bool = False) -> bool:
    """Return True when the AU worker is configured to scrape Costco AU directly.

    The deciding factor is whether ``COSTCO_AU_PROXY_URLS`` (or one of the
    accepted fallbacks) is set: residential proxies are mandatory to bypass
    Cloudflare, so without them Costco stays ingest-only.

    Routing (main server: Start Scraping, progress strip, watchdog) asks with
    ``here=False`` and follows the flag the proxy worker publishes (see
    ``catalog.costco_mode``). A worker deciding whether to scrape a Costco row
    itself asks with ``here=True``: only its own proxies count. Several
    workers share ``heavy-au``; one without proxies must leave Costco rows
    Pending, not fail them from a blocked IP.
    """
    try:
        from catalog.costco_mode import costco_au_runs_on_server, costco_au_scrapes_in_this_process
        if here:
            return costco_au_scrapes_in_this_process()
        return costco_au_runs_on_server()
    except Exception:  # pragma: no cover - defensive
        logger.exception("Failed to determine Costco AU server-scrape mode; defaulting to ingest-only")
        return False


def _bulk_push_sears_after_scrape_if_needed(store):
    """Sears marketplace push is not run after scrape.

    Pushes happen only on Manual sync or scheduled ``run_store_update``.
    """
    return {'push_ok': 0, 'push_fail': 0, 'skipped': True, 'reason': 'post_scrape_push_disabled'}


def _is_ingest_only_product(product, *, here: bool = False) -> bool:
    """True when the vendor has no live server-side scraper for this deployment.

    HEB is always ingest-only (Windows desktop runner). Vevor AU is always
    ingest-only (feed). Costway AU is always ingest-only (CSV feed on the AU
    worker). Costco AU is ingest-only **only when** residential
    proxies are not configured — set ``COSTCO_AU_PROXY_URLS`` on the AU worker
    and Costco moves into the live server-scrape path.
    """
    vendor = getattr(product, 'vendor', None)
    code = (getattr(vendor, 'code', '') or '').lower()
    if code in ('vevor', 'vevorau'):
        return True
    if code.startswith('vevor_'):
        return True
    if code in ('costway', 'costwayau') or code.startswith('costway'):
        return True
    if code in ('heb', 'hebus') or code.startswith('heb_'):
        return True
    is_costco = (
        code in ('costcoau', 'costco', 'costco_au', 'costco-au')
        or code.startswith('costco_')
    )
    if is_costco:
        return not _costco_au_runs_on_server(here=here)
    return False


def _load_wallkoala_store_feed(store):
    """SKU → {price, inventory} plus Wallkoala inventory-settings vendor pk."""
    feed = None
    vendor_pk = None
    try:
        from stores.wallkoala import get_wallkoala_inventory_settings, load_store_wallkoala_feed
        feed = load_store_wallkoala_feed(store)
        inv = get_wallkoala_inventory_settings(store)
        if inv is not None:
            vendor_pk = inv.vendor_id
    except Exception as err:
        logger.warning(
            'Wallkoala feed unavailable for store %s: %s',
            getattr(store, 'id', None),
            err,
        )
        feed = None
    return feed, vendor_pk


def _apply_v8_stock(
    pm, product, row, *, v8_map, v8_vendor_pk, inv_by_vid, inv_fb, price_by_vid, now, store,
):
    """Set a V8 row's stock and price from the store's V8 file.

    Stock is column B. The vendor cost is the AU Price column. The store price
    is that cost after this store's V8 margins. Another vendor's margins are
    not used. Returns None on success, or the reason it failed (the row is
    then Failed with stock 0 and its last price kept).
    """
    from decimal import Decimal

    from stores.pricing_tiers import resolve_margin_tier_for_raw_cost
    from stores.v8 import resolve_v8_vendor_id, v8_price, v8_stock
    from sync.tasks import (
        _apply_inventory,
        _apply_pricing,
        _get_inventory_for_vendor_from_cache,
        _has_fixed_tier,
        _missing_fixed_inputs,
    )
    from vendor.models import VendorPrice

    vendor_key = resolve_v8_vendor_id(product, row)
    try:
        stock = v8_stock(v8_map, vendor_key)
        raw_price = v8_price(v8_map, vendor_key)
    except ValueError as err:
        code = 'no_v8_file' if v8_map is None else 'v8_sku_missing'
        if v8_map is not None and 'AU Price' in str(err):
            code = 'v8_price_missing'
        _fail_mapping(pm, code, str(err), store=store)
        return str(err)

    pricing = None
    if price_by_vid:
        pricing = price_by_vid.get(product.vendor_id)
        if pricing is None and v8_vendor_pk:
            pricing = price_by_vid.get(v8_vendor_pk)
    if pricing is not None and _has_fixed_tier(pricing):
        tier_now = resolve_margin_tier_for_raw_cost(pricing, raw_price)
        if tier_now is not None and getattr(tier_now, 'margin_type', '') == 'fixed':
            missing_inputs = _missing_fixed_inputs(pm)
            if missing_inputs:
                message = f"Fixed pricing requires {', '.join(missing_inputs)} on the catalog row."
                _fail_mapping(pm, 'missing_fixed_inputs', message, store=store)
                return message

    new_price = _apply_pricing(
        raw_price,
        pricing,
        pack_qty=getattr(pm, 'pack_qty', None),
        prep_fees=getattr(pm, 'prep_fees', None),
        shipping_fees=getattr(pm, 'shipping_fees', None),
    )
    if new_price is None:
        new_price = Decimal(str(raw_price))
    inventory = _get_inventory_for_vendor_from_cache(
        v8_vendor_pk or product.vendor_id, inv_by_vid, inv_fb,
    )
    VendorPrice.objects.create(
        product=product,
        price=Decimal(str(raw_price)),
        stock=int(stock),
    )
    pm.store_price = new_price
    from catalog.temporary_ofs import clamp_mapping_stock
    pm.store_stock = clamp_mapping_stock(pm, int(_apply_inventory(stock, inventory)))
    pm.sync_status = 'scraped'
    pm.failed_sync_count = 0
    pm.last_scrape_time = now
    pm.scrape_error = None
    pm.save(update_fields=[
        'store_price', 'store_stock', 'sync_status', 'failed_sync_count',
        'last_scrape_time', 'scrape_error',
    ])
    return None


def _ingest_only_vendor_ids(*, here: bool = False) -> list:
    """Primary keys for vendors handled by feed/desktop ingest (not browser scrape).

    HEB is always desktop-ingest. Costco AU joins this set only when proxies
    aren't configured (see ``_costco_au_runs_on_server``; ``here`` as there).
    """
    codes = ['vevor', 'vevorau', 'costway', 'costwayau', 'heb', 'hebus']
    prefix_q = (
        Q(code__istartswith='vevor_')
        | Q(code__istartswith='costway')
        | Q(code__istartswith='heb_')
    )
    if not _costco_au_runs_on_server(here=here):
        codes.extend(['costcoau', 'costco', 'costco_au', 'costco-au'])
        prefix_q = prefix_q | Q(code__istartswith='costco_')
    q = Q(code__in=codes) | prefix_q
    return list(Vendor.objects.filter(q).values_list('id', flat=True))


def store_has_scrapeable_pending_mappings(store, vendor_id=None) -> bool:
    """True when the store has pending listings that need live browser scraping."""
    return _count_scrapeable_pending_mappings(store, vendor_id=vendor_id) > 0


def _count_scrapeable_pending_mappings(store, vendor_id=None) -> int:
    ingest_ids = _ingest_only_vendor_ids()
    qs = ProductMapping.objects.filter(store=store, is_active=True, sync_status='pending')
    if vendor_id:
        qs = qs.filter(product__vendor_id=vendor_id)
    if ingest_ids:
        qs = qs.exclude(product__vendor_id__in=ingest_ids)
    return qs.count()


def _refresh_db_connection() -> None:
    """Drop idle DB connections before the next query.

    Costco (and other slow vendors) can sit on one URL for minutes. Postgres
    then closes the worker's connection, and the next query used to abort the
    whole batch with the rest of the chunk left Pending.
    """
    from django.db import close_old_connections

    close_old_connections()


def _scrape_should_continue(*, left_n, user_cancelled, fatal, succeeded, failed) -> bool:
    """True when this pass made progress and Pending live-scrape rows remain.

    A stall is not a reason to stop for good: the tail of that batch stays
    Pending and the next pass picks it up. A real user cancel, or a pass that
    moved nothing, does not chain another run.
    """
    if user_cancelled or fatal or left_n <= 0:
        return False
    return (succeeded or 0) > 0 or (failed or 0) > 0


def _queue_scrape_continuation(
    store,
    *,
    left_n: int,
    user_cancelled: bool,
    fatal,
    succeeded: int,
    failed: int,
    upload=None,
    vendor_id: str | None = None,
) -> bool:
    """Start another pass for listings still Pending. False when this pass should end."""
    if not _scrape_should_continue(
        left_n=left_n,
        user_cancelled=user_cancelled,
        fatal=bool(fatal),
        succeeded=succeeded,
        failed=failed,
    ):
        return False
    from catalog.activity_log import append_catalog_log
    from catalog.celery_scrape_state import (
        clear_celery_scrape_state,
        mark_celery_scrape_worker_started,
        set_celery_scrape_state,
    )

    next_tid = str(uuid.uuid4())
    scope = (
        StoreCatalogCeleryScrapeState.Scope.UPLOAD
        if upload is not None
        else StoreCatalogCeleryScrapeState.Scope.STORE
    )
    with transaction.atomic():
        set_celery_scrape_state(
            store,
            task_id=next_tid,
            scope=scope,
            upload=upload,
            vendor_id=vendor_id,
        )
        mark_celery_scrape_worker_started(str(store.id), next_tid)
    try:
        if upload is not None:
            catalog_scrape_task.apply_async(args=[str(upload.id)], task_id=next_tid)
            meta = {'scope': 'upload', 'upload_id': str(upload.id), 'pending_left': left_n}
        else:
            task_args = [str(store.id)]
            if vendor_id:
                task_args.append(str(vendor_id))
            catalog_scrape_store_task.apply_async(args=task_args, task_id=next_tid)
            meta = {'scope': 'store', 'pending_left': left_n}
    except Exception:
        logger.exception('Could not queue follow-up scrape for store %s', store.id)
        clear_celery_scrape_state(str(store.id), root_task_id=next_tid)
        return False
    append_catalog_log(
        store.id,
        f'Continuing vendor scrape for {left_n} remaining Pending listing(s).',
        action_type='scrape_auto_resume',
        metadata=meta,
    )
    return True


def _blocked_note(blocked_n: int) -> str:
    """Activity-log suffix for eBay listings the bot wall refused this run."""
    return (
        f' {blocked_n} eBay listing(s) were blocked by eBay and left Pending with their price '
        f'and stock unchanged; they are retried on the next pass.'
    )


def _pending_left_scrape_note(store, *, user_cancelled: bool, vendor_id=None) -> tuple[str, int]:
    """Activity-log suffix when live-scrape rows are still Pending after a run."""
    if user_cancelled:
        return '', 0
    left = _count_scrapeable_pending_mappings(store, vendor_id=vendor_id)
    if left <= 0:
        return '', 0
    return (
        f' {left} live-scrape listing(s) still Pending — click Start Scraping to finish them.',
        left,
    )


def _cancelled_upload_chunk_result() -> dict:
    return {
        'error': None,
        'succeeded': 0,
        'failed': 0,
        'stalled_out': False,
        'fatal_error': None,
        'rows_visited': 0,
        'user_cancelled': True,
    }


def _cancelled_store_chunk_result() -> dict:
    return {
        'error': None,
        'rows_processed': 0,
        'rows_succeeded': 0,
        'failed': 0,
        'error_summary': None,
        'stalled': False,
        'fatal_error': None,
        'user_cancelled': True,
    }


def _fail_mapping(pm, code: str, message: str = '', *, store=None) -> None:
    """Scrape failure: zero local stock, keep last price, push 0 to marketplace."""
    from catalog.scrape_failure import fail_product_mapping

    fail_product_mapping(pm, code, message, store=store)


def _apply_no_vendor_price_fallback(
    pm,
    code: str,
    message: str = '',
    *,
    store=None,
    scrape_title: str = '',
    now=None,
    price_by_vid=None,
    price_fb=None,
) -> None:
    from catalog.scrape_failure import apply_no_vendor_price_fallback

    apply_no_vendor_price_fallback(
        pm,
        code,
        message,
        store=store,
        scrape_title=scrape_title,
        now=now,
        price_by_vendor_id=price_by_vid,
        price_fallback=price_fb,
    )


class VendorResolveIndex:
    """O(1) vendor lookup for catalog sync — avoids ``Vendor.objects.all()`` per row."""

    __slots__ = ('by_name_lower', 'by_code_lower')

    def __init__(self, by_name_lower: dict, by_code_lower: dict):
        self.by_name_lower = by_name_lower
        self.by_code_lower = by_code_lower

    @classmethod
    def build(cls) -> 'VendorResolveIndex':
        by_name: dict[str, Vendor] = {}
        by_code: dict[str, Vendor] = {}
        for v in Vendor.objects.all().only('id', 'name', 'code'):
            if v.name:
                key = v.name.strip().lower()
                if key:
                    by_name[key] = v
            if v.code:
                ckey = v.code.strip().lower()
                if ckey:
                    by_code[ckey] = v
        return cls(by_name, by_code)


def _resolve_vendor(vendor_name_raw: str, *, index: VendorResolveIndex | None = None) -> Vendor | None:
    """Resolve vendor by name, code, or canonical alias."""
    from .services import resolve_canonical_vendor_code

    vn = _normalize(vendor_name_raw)
    if not vn:
        return None
    vn_lower = vn.lower()
    if index is not None:
        v = index.by_name_lower.get(vn_lower) or index.by_code_lower.get(vn_lower)
        if v:
            return v
        canon = resolve_canonical_vendor_code(vn)
        if canon:
            return index.by_code_lower.get(canon.strip().lower())
        return None
    for v in Vendor.objects.all():
        if v.name and v.name.lower() == vn_lower:
            return v
        if v.code and v.code.lower() == vn_lower:
            return v
    canon = resolve_canonical_vendor_code(vn)
    if canon:
        return Vendor.objects.filter(code__iexact=canon).first()
    return None


def _is_heb_product(product) -> bool:
    """Return True when ``product`` belongs to the HEB vendor.

    Re-exports ``sync.tasks._is_heb_product`` style check so ``catalog.tasks``
    does not have to import from ``sync.tasks`` at module load time (circular
    import risk). HEB is ingest-only: prices come from the desktop runner via
    ``/api/v1/ingest/heb/``.
    """
    vendor = getattr(product, 'vendor', None)
    code = (getattr(vendor, 'code', '') or '').lower()
    return code in ('heb', 'hebus') or code.startswith('heb_')


def _normalize_action(action_raw: str) -> str:
    """Return add, update, or delete."""
    a = (action_raw or '').strip().lower()
    if a in ('add', 'update', 'delete'):
        return a
    return 'add'


def _to_decimal_or_none(raw_val):
    val = _normalize(raw_val)
    if val is None:
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


def _find_product_mapping(
    row: CatalogUploadRow,
    store,
    *,
    active_only: bool = True,
    vendor_index: VendorResolveIndex | None = None,
) -> ProductMapping | None:
    """Find ProductMapping by marketplace_id, marketplace SKUs, or vendor+product key."""
    vendor_early = row.vendor or _resolve_vendor(row.vendor_name_raw, index=vendor_index)
    reverb = store_is_reverb(store)
    sears = store_is_sears(store)
    ebay_v = vendor_is_ebay(vendor_early, row.vendor_name_raw)
    mid = _normalize(row.marketplace_id_raw)
    sku = _normalize(row.marketplace_child_sku_raw)
    mp_row = _normalize(row.marketplace_parent_sku_raw)
    qs = ProductMapping.objects.filter(store=store)
    if active_only:
        qs = qs.filter(is_active=True)
    if mid:
        pm = qs.filter(marketplace_id=mid).first()
        if pm:
            return pm
    if (reverb or ebay_v) and mp_row:
        pm = qs.filter(marketplace_parent_sku=mp_row).first()
        if pm:
            return pm
    if sku:
        pm = qs.filter(marketplace_child_sku=sku).first()
        if pm:
            return pm
    vendor = vendor_early
    if not vendor:
        return _mydeal_mapping_by_sku(row, store, qs)
    vendor_code = (vendor.code or "").strip().lower()
    vid = _normalize(row.variation_id_raw) or ''
    if vendor_code in ("costcoau", "costco_au", "costco-au"):
        vsku = (
            _normalize(row.vendor_id_raw)
            or _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    elif ebay_v:
        vsku = (
            _normalize(row.vendor_sku_raw)
            or _normalize(row.vendor_id_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    elif reverb:
        vsku = (
            _normalize(row.marketplace_parent_sku_raw)
            or _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
        )
    elif sears:
        vsku = (
            _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
            or _normalize(row.vendor_id_raw)
        )
    else:
        vsku = (
            _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.vendor_id_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    if not vsku:
        return _mydeal_mapping_by_sku(row, store, qs)
    product = Product.objects.filter(
        vendor=vendor,
        vendor_sku=vsku,
        variation_id=vid,
        owner_id=store.user_id,
    ).first()
    if product:
        pm_qs = ProductMapping.objects.filter(store=store, product=product)
        if active_only:
            pm_qs = pm_qs.filter(is_active=True)
        return pm_qs.first()
    # Last resort: match by marketplace_parent_sku on ProductMapping
    mp_sku = _normalize(row.marketplace_parent_sku_raw)
    if mp_sku:
        found = qs.filter(marketplace_parent_sku=mp_sku).first()
        if found:
            return found
    return _mydeal_mapping_by_sku(row, store, qs)


def _row_sku_values(row: CatalogUploadRow) -> list[str]:
    """Distinct SKU-like values on a catalog row."""
    out: list[str] = []
    seen: set[str] = set()
    for raw in (
        row.marketplace_parent_sku_raw,
        row.marketplace_child_sku_raw,
        row.vendor_sku_raw,
        row.vendor_id_raw,
        row.marketplace_id_raw,
    ):
        val = _normalize(raw)
        if not val:
            continue
        key = val.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(val)
    return out


def _mydeal_mapping_by_sku(row: CatalogUploadRow, store, qs):
    """Match a MyDeal catalog SKU column against child, parent, or vendor SKU."""
    from catalog.mydeal_templates import store_is_mydeal

    if not store_is_mydeal(store):
        return None
    skus = _row_sku_values(row)
    if not skus:
        return None
    query = Q()
    for sku in skus:
        query |= Q(marketplace_child_sku__iexact=sku)
        query |= Q(marketplace_parent_sku__iexact=sku)
        query |= Q(product__vendor_sku__iexact=sku)
    return qs.filter(query).select_related('product').first()


def _resolve_heb_url_for_row(
    vendor: Vendor,
    row: CatalogUploadRow,
    product=None,
    *,
    vendor_sku: str | None = None,
) -> str | None:
    from catalog.vendor_url_resolve import is_heb_vendor_code, resolve_heb_product_url

    vcode = (vendor.code or '').strip().lower()
    if not is_heb_vendor_code(vcode):
        return None
    if product is None and vendor_sku:
        class _Stub:
            pass

        stub = _Stub()
        stub.vendor = vendor
        stub.vendor_url = None
        stub.vendor_sku = vendor_sku
        product = stub
    return resolve_heb_product_url(
        product,
        vendor_url_raw=row.vendor_url_raw,
        vendor_id_raw=row.vendor_id_raw,
    )


def _shopify_mapping_by_sku(vendor: Vendor, row: CatalogUploadRow, store) -> ProductMapping | None:
    """Catalog row this Shopify SKU already has in the store, or None.

    Earlier uploads saved the product under its Vendor ID (or Vendor SKU), not under the
    listing SKU, so an Add of the same SKU would put it in the catalog twice.
    """
    from listings.shopify.catalog import store_is_shopify

    sku = _normalize(row.marketplace_child_sku_raw)
    if not sku or not store_is_shopify(store):
        return None
    qs = (
        ProductMapping.objects.filter(store=store, product__vendor=vendor)
        .select_related('product')
        .order_by('-is_active', 'pk')
    )
    no_child = Q(marketplace_child_sku__isnull=True) | Q(marketplace_child_sku='')
    return (
        qs.filter(marketplace_child_sku=sku).first()
        or qs.filter(no_child, marketplace_parent_sku=sku).first()
    )


def _can_keep_product(pm: ProductMapping, vendor_id: str) -> bool:
    """False when a new Vendor ID on this product would also change another store's listing."""
    product = pm.product
    known = {(v or '').strip().lower() for v in (product.inventory_vendor_id, product.vendor_sku)}
    if not vendor_id or vendor_id.lower() in known:
        return True
    return not ProductMapping.objects.filter(product=product).exclude(pk=pm.pk).exists()


def _is_short_costway_id(vendor: Vendor, new_id: str, saved_id: str) -> bool:
    """True when a file has PV10568 for a product saved as 25577270-PV10568.

    Only the long ID is in the Costway file, so saving the short one would lose the price and
    stock of every store that shares the product.
    """
    from scrapers.costway_au_ingest import is_costway_vendor_code

    return is_costway_vendor_code(vendor.code) and saved_id.lower().endswith(f'-{new_id.lower()}')


def _get_or_create_product(vendor: Vendor, row: CatalogUploadRow, *, store) -> Product:
    """Get or create Product from row."""
    from catalog.vendor_url_resolve import resolve_vendor_url_for_row, sync_product_vendor_url_from_row

    vendor_code = (vendor.code or "").strip().lower()
    if vendor_code in ("costcoau", "costco_au", "costco-au"):
        vsku = (
            _normalize(row.vendor_id_raw)
            or _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    elif vendor_is_ebay(vendor, row.vendor_name_raw):
        vsku = (
            _normalize(row.vendor_sku_raw)
            or _normalize(row.vendor_id_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    elif store_is_reverb(store):
        vsku = (
            _normalize(row.marketplace_parent_sku_raw)
            or _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.vendor_id_raw)
        )
    elif store_is_sears(store):
        vsku = (
            _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.marketplace_parent_sku_raw)
            or _normalize(row.vendor_id_raw)
        )
    else:
        vsku = (
            _normalize(row.vendor_sku_raw)
            or _normalize(row.marketplace_child_sku_raw)
            or _normalize(row.vendor_id_raw)
            or _normalize(row.marketplace_parent_sku_raw)
        )
    vid = _normalize(row.variation_id_raw) or ''
    url = resolve_vendor_url_for_row(vendor, row, vendor_sku=vsku)
    inv_vendor_id = _normalize(row.vendor_id_raw) or ''
    listed = _shopify_mapping_by_sku(vendor, row, store)
    if listed is not None and _can_keep_product(listed, inv_vendor_id):
        product = listed.product
    else:
        product, _ = Product.objects.get_or_create(
            vendor=vendor,
            vendor_sku=vsku,
            variation_id=vid,
            owner_id=store.user_id,
            defaults={
                'vendor_url': url or None,
                'inventory_vendor_id': inv_vendor_id,
            },
        )
        if listed is not None and not ProductMapping.objects.filter(store=store, product=product).exists():
            listed.product = product
            listed.save(update_fields=['product'])
    sync_product_vendor_url_from_row(product, vendor, row)
    saved_id = product.inventory_vendor_id or ''
    if inv_vendor_id and saved_id != inv_vendor_id and not _is_short_costway_id(vendor, inv_vendor_id, saved_id):
        product.inventory_vendor_id = inv_vendor_id
        product.save(update_fields=['inventory_vendor_id'])
    return product


def _update_product_mapping(pm: ProductMapping, row: CatalogUploadRow) -> None:
    """Update ProductMapping fields from row."""
    from catalog.vendor_url_resolve import sync_product_vendor_url_from_row

    updates = {}
    mp_sku = _normalize(row.marketplace_parent_sku_raw)
    mc_sku = _normalize(row.marketplace_child_sku_raw)
    mid = _normalize(row.marketplace_id_raw)
    if mc_sku is not None:
        updates['marketplace_child_sku'] = mc_sku
    if mp_sku is not None:
        updates['marketplace_parent_sku'] = mp_sku
    if mid is not None:
        updates['marketplace_id'] = mid
    updates['pack_qty'] = _to_decimal_or_none(row.pack_qty_raw)
    updates['prep_fees'] = _to_decimal_or_none(row.prep_fees_raw)
    updates['shipping_fees'] = _to_decimal_or_none(row.shipping_fees_raw)
    fc_id = _normalize(row.fulfillment_center_id_raw)
    if fc_id is not None:
        updates['fulfillment_center_id'] = fc_id
    lt_raw = _normalize(row.fulfillment_lag_time_raw)
    if lt_raw is not None:
        try:
            updates['fulfillment_lag_time'] = int(lt_raw)
        except ValueError:
            pass
    if pm.product and pm.product.vendor:
        sync_product_vendor_url_from_row(pm.product, pm.product.vendor, row)
    if updates:
        for k, v in updates.items():
            setattr(pm, k, v)
        pm.save(update_fields=list(updates.keys()))


def _chunked_reset_store_active_listings_pending_scrape(
    store, *, vendor_ids=None, exclude_vendor_ids=None,
) -> dict:
    """Mark all active listings pending rescrape after catalog sync — chunked UPDATEs only.

    A single store-wide UPDATE would lock/update every row at once and stall the API.
    Same semantics as before: ``sync_status='pending'``, clear scrape errors and counters.

    ``vendor_ids`` limits the reset to those vendors; ``exclude_vendor_ids`` leaves
    those vendors alone (vendors with their own schedule times).
    """
    batch = int(getattr(settings, 'CATALOG_POST_SYNC_PENDING_RESET_BATCH', 2500) or 2500)
    batch = max(200, min(batch, 20000))
    sleep_ms = int(getattr(settings, 'CATALOG_POST_SYNC_PENDING_RESET_SLEEP_MS', 0) or 0)
    sleep_ms = max(0, min(sleep_ms, 5000))

    t0 = time.perf_counter()
    total_updated = 0
    batches = 0
    last_id = None

    while True:
        q = ProductMapping.objects.filter(store=store, is_active=True)
        if vendor_ids:
            q = q.filter(product__vendor_id__in=list(vendor_ids))
        if exclude_vendor_ids:
            q = q.exclude(product__vendor_id__in=list(exclude_vendor_ids))
        q = q.order_by('id').values_list('id', flat=True)
        if last_id is not None:
            q = q.filter(id__gt=last_id)
        ids = list(q[:batch])
        if not ids:
            break
        updated = ProductMapping.objects.filter(id__in=ids).update(
            sync_status='pending',
            failed_sync_count=0,
            scrape_error=None,
        )
        total_updated += updated
        batches += 1
        last_id = ids[-1]
        if sleep_ms:
            time.sleep(sleep_ms / 1000.0)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    logger.info(
        'catalog post-sync pending reset: store_id=%s batches=%s rows_updated=%s '
        'elapsed_ms=%s batch_size=%s sleep_ms=%s',
        store.id,
        batches,
        total_updated,
        elapsed_ms,
        batch,
        sleep_ms,
    )
    return {
        'batches': batches,
        'rows_updated': total_updated,
        'elapsed_ms': elapsed_ms,
        'batch_size': batch,
    }


def run_catalog_sync(upload_id: str, *, replace_store_catalog: bool = False):
    """
    Sync CatalogUpload rows: Add/Update/Delete Product and ProductMapping.
    Creates CatalogSyncLog per row. Call directly or via catalog_sync_task.

    When replace_store_catalog is True, deactivate all active listings on the
    store before applying the file so the store reflects only this upload.

    A successful Add or Update sync marks every remaining active listing
    Pending so the next scrape refreshes vendor prices. A delete-only file
    only deactivates the rows in that file.
    """
    sync_log_batch = int(getattr(settings, 'CATALOG_SYNC_LOG_BATCH', 32) or 32)
    progress_every = int(getattr(settings, 'CATALOG_SYNC_PROGRESS_EVERY', 32) or 32)

    try:
        upload = CatalogUpload.objects.select_related('store', 'store__marketplace').get(id=upload_id)
    except CatalogUpload.DoesNotExist:
        return {'error': 'Upload not found', 'upload_id': upload_id}

    if upload.status == CatalogUpload.Status.INGESTING:
        return {
            'error': 'upload_still_ingesting',
            'message': 'Wait for file ingest to finish before syncing.',
            'upload_id': str(upload_id),
        }

    if (
        upload.user_id
        and upload.store.user_id
        and upload.user_id != upload.store.user_id
    ):
        return {
            'error': 'upload_store_user_mismatch',
            'message': 'Catalog upload must belong to the same user as the store.',
            'upload_id': str(upload_id),
        }

    store = upload.store
    from catalog.mydeal_templates import (
        mapping_sku_keys,
        mark_inventory_discontinued,
        store_is_mydeal,
    )

    mydeal_catalog = store_is_mydeal(store)
    restored_mydeal_skus: list[str] = []
    unmapped_mydeal_skus: list[str] = []
    inventory_keys: set[str] = set()
    if mydeal_catalog:
        from catalog.mydeal_templates import _sku_key, inventory_template_sku_keys

        inventory_keys = inventory_template_sku_keys(store)
    replace_deactivated = 0
    if replace_store_catalog:
        replace_deactivated = ProductMapping.objects.filter(
            store=store,
            is_active=True,
        ).update(is_active=False)
        logger.info(
            'replace_store_catalog store_id=%s deactivated=%s upload_id=%s',
            store.id,
            replace_deactivated,
            upload_id,
        )

    upload.status = CatalogUpload.Status.PROCESSING
    upload.save(update_fields=['status'])
    added, updated, deleted, errors = 0, 0, 0, 0

    vendor_index = VendorResolveIndex.build()
    rows_iter = (
        upload.rows.select_related('vendor')
        .order_by('row_number')
        .iterator(chunk_size=200)
    )

    def _action_for_log(a: str) -> str:
        return a if a in {x.value for x in CatalogSyncLog.Action} else 'add'

    log_buffer: list[CatalogSyncLog] = []

    def _flush_logs() -> None:
        if not log_buffer:
            return
        CatalogSyncLog.objects.bulk_create(log_buffer, batch_size=100)
        log_buffer.clear()

    processed = 0
    has_add_or_update = False
    for row in rows_iter:
        action = _normalize_action(row.action_raw)
        if action != 'delete':
            has_add_or_update = True
        log_status = CatalogSyncLog.Status.SUCCESS
        log_message = None

        try:
            with transaction.atomic():
                if action == 'delete':
                    pm = _find_product_mapping(row, store, active_only=False, vendor_index=vendor_index)
                    if pm:
                        pm.is_active = False
                        update_fields = ['is_active']
                        if mydeal_catalog:
                            # Mapped deletes zero inventory only. Discontinued
                            # stays FALSE; the inventory CSV writes stock 0.
                            pm.store_stock = 0
                            update_fields.append('store_stock')
                        pm.save(update_fields=update_fields)
                        row.sync_status = CatalogUploadRow.SyncStatus.DELETED
                        row.product_mapping = pm
                        deleted += 1
                    elif mydeal_catalog and any(
                        _sku_key(sku) in inventory_keys for sku in _row_sku_values(row)
                    ):
                        # On MyDeal, not in the catalog: discontinue and zero stock.
                        unmapped_mydeal_skus.extend(_row_sku_values(row))
                        row.sync_status = CatalogUploadRow.SyncStatus.DELETED
                        deleted += 1
                    else:
                        row.sync_status = CatalogUploadRow.SyncStatus.ERROR
                        row.sync_error = 'Mapping not found for delete'
                        log_status = CatalogSyncLog.Status.ERROR
                        log_message = row.sync_error
                        errors += 1
                else:
                    vendor = row.vendor or _resolve_vendor(row.vendor_name_raw, index=vendor_index)
                    if not vendor:
                        row.sync_status = CatalogUploadRow.SyncStatus.ERROR
                        row.sync_error = f"Vendor not found: {row.vendor_name_raw}"
                        log_status = CatalogSyncLog.Status.ERROR
                        log_message = row.sync_error
                        errors += 1
                    elif action == 'add':
                        product = _get_or_create_product(vendor, row, store=store)
                        mp_sku = _normalize(row.marketplace_parent_sku_raw)
                        mc_sku = _normalize(row.marketplace_child_sku_raw)
                        mid = _normalize(row.marketplace_id_raw)
                        pm, created = ProductMapping.objects.get_or_create(
                            store=store,
                            product=product,
                            defaults={
                                'marketplace_child_sku': mc_sku,
                                'marketplace_parent_sku': mp_sku,
                                'marketplace_id': mid,
                                'pack_qty': _to_decimal_or_none(row.pack_qty_raw),
                                'prep_fees': _to_decimal_or_none(row.prep_fees_raw),
                                'shipping_fees': _to_decimal_or_none(row.shipping_fees_raw),
                                'fulfillment_center_id': _normalize(row.fulfillment_center_id_raw),
                                'fulfillment_lag_time': (
                                    int(_normalize(row.fulfillment_lag_time_raw))
                                    if _normalize(row.fulfillment_lag_time_raw) is not None
                                    else None
                                ),
                                'is_active': True,
                            },
                        )
                        reactivated = (not created) and (not pm.is_active)
                        if reactivated:
                            pm.is_active = True
                            pm.save(update_fields=['is_active'])
                        row.product = product
                        row.product_mapping = pm
                        row.sync_status = (
                            CatalogUploadRow.SyncStatus.ADDED
                            if created
                            else CatalogUploadRow.SyncStatus.UPDATED
                        )
                        _update_product_mapping(pm, row)
                        if mydeal_catalog and (created or reactivated):
                            restored_mydeal_skus.extend(mapping_sku_keys(pm))
                        if created:
                            added += 1
                        else:
                            updated += 1
                    else:  # update
                        pm = _find_product_mapping(row, store, vendor_index=vendor_index)
                        if pm:
                            _update_product_mapping(pm, row)
                            row.product_mapping = pm
                            row.sync_status = CatalogUploadRow.SyncStatus.UPDATED
                            updated += 1
                        else:
                            row.sync_status = CatalogUploadRow.SyncStatus.ERROR
                            row.sync_error = 'Mapping not found for update'
                            log_status = CatalogSyncLog.Status.ERROR
                            log_message = row.sync_error
                            errors += 1

                row.save(update_fields=['sync_status', 'sync_error', 'product', 'product_mapping'])
            log_buffer.append(
                CatalogSyncLog(
                    id=uuid.uuid4(),
                    catalog_upload=upload,
                    catalog_upload_row=row,
                    action=_action_for_log(action),
                    status=log_status,
                    message=log_message,
                )
            )
            processed += 1
            if len(log_buffer) >= sync_log_batch:
                _flush_logs()
            if progress_every > 0 and processed % progress_every == 0:
                upload.processed_rows = processed
                upload.save(update_fields=['processed_rows'])
        except Exception as e:
            row.sync_status = CatalogUploadRow.SyncStatus.ERROR
            row.sync_error = str(e)
            row.save(update_fields=['sync_status', 'sync_error'])
            log_buffer.append(
                CatalogSyncLog(
                    id=uuid.uuid4(),
                    catalog_upload=upload,
                    catalog_upload_row=row,
                    action=_action_for_log(action),
                    status=CatalogSyncLog.Status.ERROR,
                    message=str(e),
                )
            )
            errors += 1
            processed += 1
            if len(log_buffer) >= sync_log_batch:
                _flush_logs()
            if progress_every > 0 and processed % progress_every == 0:
                upload.processed_rows = processed
                upload.save(update_fields=['processed_rows'])

    _flush_logs()
    upload.processed_rows = processed

    # Final upload status
    if errors and upload.processed_rows < upload.total_rows:
        upload.status = CatalogUpload.Status.PARTIAL
    elif errors:
        upload.status = CatalogUpload.Status.FAILED
    else:
        upload.status = CatalogUpload.Status.SYNCED
    upload.error_summary = f"Added: {added}, Updated: {updated}, Deleted: {deleted}, Errors: {errors}" if errors else None
    upload.save(update_fields=['status', 'error_summary', 'processed_rows'])

    reset_stats = None
    # Add/Update syncs mark every active listing Pending so the next scrape
    # refreshes vendor prices. Failed rows on the file do not block this.
    # A delete-only file must not do that: other scraped/failed listings keep
    # their status, scrape error, and stored selling price.
    if (
        has_add_or_update
        and upload.status in (CatalogUpload.Status.SYNCED, CatalogUpload.Status.PARTIAL)
    ):
        reset_stats = _chunked_reset_store_active_listings_pending_scrape(store)
        logger.info(
            'catalog sync complete upload_id=%s store_id=%s pending_reset_batches=%s',
            upload_id,
            store.id,
            reset_stats.get('batches'),
        )
    elif upload.status in (CatalogUpload.Status.SYNCED, CatalogUpload.Status.PARTIAL):
        logger.info(
            'catalog sync skipped pending reset upload_id=%s store_id=%s reason=delete_only',
            upload_id,
            store.id,
        )

    if mydeal_catalog and upload.status in (
        CatalogUpload.Status.SYNCED,
        CatalogUpload.Status.PARTIAL,
        CatalogUpload.Status.FAILED,
    ):
        # Products left inactive by a full-file replace stay mapped, so the
        # inventory file sends stock 0 and leaves Discontinued FALSE.
        if replace_store_catalog:
            ProductMapping.objects.filter(
                store=store, is_active=False,
            ).exclude(store_stock=0).update(store_stock=0)
        if unmapped_mydeal_skus:
            mark_inventory_discontinued(store, unmapped_mydeal_skus, discontinued=True)
        if restored_mydeal_skus:
            mark_inventory_discontinued(store, restored_mydeal_skus, discontinued=False)

    return {
        'upload_id': str(upload_id),
        'status': upload.status,
        'added': added,
        'updated': updated,
        'deleted': deleted,
        'errors': errors,
        'replace_deactivated': replace_deactivated,
        'pending_reset_batches': reset_stats.get('batches') if reset_stats else None,
        'pending_reset_rows': reset_stats.get('rows_updated') if reset_stats else None,
        'pending_reset_elapsed_ms': reset_stats.get('elapsed_ms') if reset_stats else None,
    }


def _catalog_ingest_lock_key(upload_id) -> str:
    return f'catalog-ingest-lock:{upload_id}'


def requeue_stale_catalog_ingests(uploads) -> None:
    """Enqueue ingest again when a file is still Ingesting and no worker holds the lock.

    The upload request already queued the task. If that message was lost, or the
    worker died before finishing, Upload history would stay on Ingesting with 0 items.
    A running ingest holds the cache lock, so this does not start a second parser.
    """
    from django.core.cache import cache
    from django.utils import timezone

    from catalog.models import CatalogUpload

    now = timezone.now()
    for upload in uploads:
        if upload.status != CatalogUpload.Status.INGESTING or not upload.source_file:
            continue
        if cache.get(_catalog_ingest_lock_key(upload.id)):
            continue
        age = (now - upload.created_at).total_seconds() if upload.created_at else 0
        # processed_rows moves once the first chunk is saved. Zero rows for a
        # short time is normal while the worker opens the file.
        if upload.processed_rows:
            stale = age > 180
        else:
            stale = age > 45
        if not stale:
            continue
        if not cache.add(f'catalog-ingest-requeue:{upload.id}', '1', timeout=120):
            continue
        try:
            catalog_ingest_upload_file_task.delay(str(upload.id))
            logger.info('Re-queued stale catalog ingest upload_id=%s age=%ss', upload.id, int(age))
        except Exception:
            logger.exception('Could not re-queue catalog ingest upload_id=%s', upload.id)


@shared_task(bind=True, name='catalog.ingest_upload_file', max_retries=2, default_retry_delay=90)
def catalog_ingest_upload_file_task(self, upload_id: str):
    """
    Parse stored CSV/XLSX in chunks (bulk_create rows). Replaces request-time ingest.
    """
    from django.core.cache import cache

    from catalog.models import CatalogUpload

    from .services import ingest_stored_catalog_file

    lock_key = _catalog_ingest_lock_key(upload_id)
    try:
        got_lock = cache.add(lock_key, '1', timeout=180)
    except Exception:
        logger.warning('catalog ingest lock unavailable; continuing upload_id=%s', upload_id)
        got_lock = True
    if not got_lock:
        logger.info('catalog ingest already running upload_id=%s', upload_id)
        return {'skipped': 'already_running', 'upload_id': str(upload_id)}
    try:
        return ingest_stored_catalog_file(upload_id)
    except CatalogUpload.DoesNotExist:
        logger.warning('catalog ingest: upload id=%s not found', upload_id)
        return {'error': 'upload_not_found', 'upload_id': str(upload_id)}
    except Exception as exc:
        # Worker crash, bug, or exception outside ingest_stored_catalog_file inner handlers —
        # avoid leaving the upload stuck in INGESTING forever.
        logger.exception('catalog ingest fatal upload_id=%s', upload_id)
        try:
            u = CatalogUpload.objects.get(id=upload_id)
            if u.status == CatalogUpload.Status.INGESTING:
                u.status = CatalogUpload.Status.FAILED
                u.error_summary = (str(exc) or 'Ingest failed unexpectedly.')[:2000]
                u.save(update_fields=['status', 'error_summary'])
        except CatalogUpload.DoesNotExist:
            pass
        return {'error': str(exc), 'upload_id': str(upload_id)}
    finally:
        try:
            cache.delete(lock_key)
        except Exception:
            pass


@shared_task(bind=True, max_retries=3)
def catalog_sync_task(self, upload_id: str, replace_store_catalog: bool = False):
    """Celery wrapper for run_catalog_sync."""
    return run_catalog_sync(upload_id, replace_store_catalog=replace_store_catalog)


def _process_catalog_upload_scrape_rows(rows, *, upload, store, upload_id, session, run, emit_stall_log: bool):
    """Shared loop for upload-scrape. *run* None = parallel chunk (skip ScrapeRun writes)."""
    from catalog.activity_log import append_catalog_log
    from stores.pricing_tiers import resolve_margin_tier_for_raw_cost
    from sync.tasks import (
        _apply_inventory,
        _apply_pricing,
        _apply_successful_oos_without_price,
        _build_store_vendor_pricing_inventory_caches,
        _fail_mapping,
        _get_inventory_for_vendor_from_cache,
        _get_pricing_for_vendor_from_cache,
        _has_fixed_tier,
        _inventory_from_scrape_result,
        _missing_fixed_inputs,
        _scrape_is_oos_without_price,
        resolve_vendor_scrape_url,
    )
    from vendor.models import VendorPrice
    from scrapers import get_price_and_stock

    succeeded = 0
    failed = 0
    stalled_out = False
    user_cancelled = False
    fatal_error = None
    last_progress_at = None
    now = timezone.now()
    rows_visited = 0
    row_counter = 0

    # Upload-scoped scrapes run in the store's every-vendor slot.
    scrape_root_id = current_celery_scrape_root_task_id(str(store.id))
    mark_celery_scrape_worker_started(str(store.id), scrape_root_id or None)

    try:
        price_by_vid, price_fb, inv_by_vid, inv_fb = _build_store_vendor_pricing_inventory_caches(store)
        nora_map = None
        nora_vendor_pk = None
        try:
            from stores.nora import get_nora_inventory_settings, load_store_nora_stock_map
            nora_map = load_store_nora_stock_map(store)
            nora_inv = get_nora_inventory_settings(store)
            if nora_inv is not None:
                nora_vendor_pk = nora_inv.vendor_id
        except Exception as nora_err:
            logger.warning('Nora inventory map unavailable for store %s: %s', store.id, nora_err)
            nora_map = None
        wallkoala_feed, wallkoala_vendor_pk = _load_wallkoala_store_feed(store)
        from stores.v8 import load_store_v8, product_uses_v8
        v8_map, v8_vendor_pk = load_store_v8(store)

        def stop_requested() -> bool:
            return should_abort_celery_scrape(str(store.id), root_task_id=scrape_root_id)

        for row in rows:
            _refresh_db_connection()
            if should_abort_celery_scrape(str(store.id), root_task_id=scrape_root_id):
                user_cancelled = True
                break
            pm = row.product_mapping
            product = pm.product
            if not product:
                continue
            if pm.sync_status != 'pending':
                continue

            rows_visited += 1
            row_counter += 1
            if run is not None:
                run.rows_processed += 1
                if run.rows_processed % 10 == 0:
                    run.rows_succeeded = succeeded
                    run.save(update_fields=['rows_processed', 'rows_succeeded'])

            if _is_ingest_only_product(product, here=True):
                logger.info(
                    "Ingest-only row left untouched — awaiting fresh scrape (sku=%s vendor=%s)",
                    getattr(product, 'vendor_sku', '?'),
                    (product.vendor.code if product.vendor else '?'),
                )
                continue

            now_ts = timezone.now()
            if last_progress_at is None:
                last_progress_at = now_ts
            elif now_ts - last_progress_at > _stall_no_pending_timedelta():
                stalled_out = True
                logger.warning(
                    'Catalog scrape stalled for upload %s store %s: no listing left Pending '
                    'within %s.',
                    upload_id,
                    store.id,
                    _stall_no_pending_timedelta(),
                )
                if emit_stall_log:
                    append_catalog_log(
                        store.id,
                        f'Vendor scrape stopped early: nothing moved off Pending for '
                        f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes '
                        f'(scraper may be hung or blocked). Remaining rows stay Pending.',
                        action_type='scrape_stalled',
                        metadata={'upload_id': str(upload_id), 'scope': 'upload'},
                    )
                break

            if product_uses_v8(product):
                v8_err = _apply_v8_stock(
                    pm, product, row,
                    v8_map=v8_map, v8_vendor_pk=v8_vendor_pk,
                    inv_by_vid=inv_by_vid, inv_fb=inv_fb, price_by_vid=price_by_vid,
                    now=now, store=store,
                )
                if v8_err:
                    failed += 1
                else:
                    succeeded += 1
                last_progress_at = timezone.now()
                continue

            url = resolve_vendor_scrape_url(product, store, row)
            from stores.nora import override_stock_from_nora, product_uses_nora_inventory
            from stores.wallkoala import product_uses_wallkoala, wallkoala_price_stock

            uses_wallkoala = product_uses_wallkoala(product, row)
            uses_nora = (
                (not uses_wallkoala)
                and nora_map is not None
                and product_uses_nora_inventory(product, row)
            )
            vendor_price = None
            vendor_stock = 0
            result = {}
            scrape_title = ''

            if uses_wallkoala:
                if wallkoala_feed is None:
                    _fail_mapping(
                        pm,
                        'no_wallkoala_file',
                        'Upload a Wallkoala Excel file in Store Settings '
                        '(Vendor ID, Vendor Price, Vendor Inventory).',
                        store=store,
                    )
                    failed += 1
                    last_progress_at = timezone.now()
                    continue
                try:
                    vendor_price, vendor_stock = wallkoala_price_stock(
                        wallkoala_feed, product, row,
                    )
                except ValueError as wk_err:
                    _fail_mapping(pm, 'wallkoala_sku_missing', str(wk_err), store=store)
                    failed += 1
                    last_progress_at = timezone.now()
                    continue
            elif not url:
                if uses_nora:
                    # Inventory from Nora; no eBay URL — zero/keep price path below.
                    logger.info(
                        'Nora inventory product %s has no Vendor URL; applying Nora stock only.',
                        product.vendor_sku,
                    )
                else:
                    logger.warning(
                        'Catalog scrape row %s: no Vendor URL / Vendor ID resolvable for product %s '
                        '(listing marketplace does not affect vendor scraper).',
                        row.row_number,
                        product.vendor_sku,
                    )
                    _fail_mapping(pm, 'no_vendor_url', 'Product has no vendor URL or resolvable SKU.', store=store)
                    failed += 1
                    last_progress_at = timezone.now()
                    continue

            if not uses_wallkoala:
                logger.info(
                    "Scraping row %d: sku=%s vendor=%s region=%s url=%s",
                    row_counter,
                    product.vendor_sku,
                    (product.vendor.code if product.vendor else '?'),
                    store.region or 'USA',
                    (url or '')[:120],
                )
                try:
                    if url:
                        with scrape_stop_check(stop_requested):
                            result = get_price_and_stock(
                                url,
                                store.region or '',
                                session,
                                vendor_code=product.vendor.code if product.vendor else None,
                            )
                        vendor_price = result.get('price')
                        inv = _inventory_from_scrape_result(result)
                        vendor_stock = 0 if inv is None or inv < 0 else inv
                        if isinstance(result, dict):
                            scrape_title = (result.get('title') or '').strip()[:500]
                except ScrapeStopped:
                    # Stop came while this listing was retrying: leave it Pending.
                    user_cancelled = True
                    break
                except Exception as scrape_err:
                    _refresh_db_connection()
                    if uses_nora:
                        logger.warning(
                            "Scrape failed for Nora product %s (url=%s): %s — applying Nora stock anyway",
                            product.vendor_sku, url, scrape_err,
                        )
                        vendor_price = None
                        vendor_stock = 0
                    else:
                        logger.exception(
                            "Scrape failed for %s (url=%s): %s",
                            product.vendor_sku, url, scrape_err,
                        )
                        _fail_mapping(pm, 'scrape_exception', str(scrape_err), store=store)
                        failed += 1
                        last_progress_at = timezone.now()
                        continue

                _refresh_db_connection()
                vendor_stock = override_stock_from_nora(nora_map, product, vendor_stock, row)

            if vendor_price is None:
                if uses_nora:
                    try:
                        inventory = (
                            _get_inventory_for_vendor_from_cache(nora_vendor_pk, inv_by_vid, inv_fb)
                            if nora_vendor_pk
                            else _get_inventory_for_vendor_from_cache(product.vendor_id, inv_by_vid, inv_fb)
                        )
                        from catalog.temporary_ofs import clamp_mapping_stock
                        pm.store_stock = clamp_mapping_stock(pm, int(_apply_inventory(vendor_stock, inventory)))
                        pm.sync_status = 'scraped'
                        pm.last_scrape_time = now
                        pm.scrape_error = (
                            'Nora stock applied; eBay price unavailable'
                            + (f' ({url[:80]})' if url else ' (no Vendor URL)')
                        )[:512]
                        pm.save(update_fields=[
                            'store_stock', 'sync_status', 'last_scrape_time', 'scrape_error',
                        ])
                        succeeded += 1
                    except Exception as apply_err:
                        logger.exception('Nora stock-only apply failed for %s: %s', product.vendor_sku, apply_err)
                        _fail_mapping(pm, 'pricing_apply_error', str(apply_err), store=store)
                        failed += 1
                    last_progress_at = timezone.now()
                    continue
                if _scrape_is_oos_without_price(result):
                    _apply_successful_oos_without_price(
                        pm, now=now, scrape_title=scrape_title,
                    )
                    succeeded += 1
                    last_progress_at = timezone.now()
                    continue
                err_code = (
                    result.get('error_code') if isinstance(result, dict) else None
                ) or 'no_price'
                err_msg = (
                    result.get('error_message') if isinstance(result, dict) else ''
                ) or ''
                if is_vendor_block(product, result):
                    scrape_title = ''
                    if leave_pending_after_block(pm, err_code, err_msg):
                        logger.warning(
                            "Catalog scrape blocked sku=%s url=%s code=%s; left Pending",
                            product.vendor_sku, (url or '')[:160], err_code,
                        )
                        last_progress_at = timezone.now()
                        continue
                logger.warning(
                    "Catalog scrape no price sku=%s url=%s code=%s msg=%s",
                    product.vendor_sku,
                    (url or '')[:160],
                    err_code,
                    err_msg[:300],
                )
                _apply_no_vendor_price_fallback(
                    pm,
                    err_code,
                    err_msg,
                    store=store,
                    scrape_title=scrape_title,
                    now=now,
                    price_by_vid=price_by_vid,
                    price_fb=price_fb,
                )
                failed += 1
                last_progress_at = timezone.now()
                continue

            if vendor_stock is None or vendor_stock < 0:
                vendor_stock = 0

            try:
                pricing = _get_pricing_for_vendor_from_cache(product.vendor_id, price_by_vid, price_fb)
                if uses_nora and nora_vendor_pk:
                    inventory = _get_inventory_for_vendor_from_cache(nora_vendor_pk, inv_by_vid, inv_fb)
                elif uses_wallkoala and wallkoala_vendor_pk:
                    inventory = _get_inventory_for_vendor_from_cache(
                        wallkoala_vendor_pk, inv_by_vid, inv_fb,
                    )
                else:
                    inventory = _get_inventory_for_vendor_from_cache(
                        product.vendor_id, inv_by_vid, inv_fb,
                    )

                if _has_fixed_tier(pricing):
                    tier_now = resolve_margin_tier_for_raw_cost(pricing, vendor_price)
                    if tier_now is not None and getattr(tier_now, 'margin_type', '') == 'fixed':
                        missing_inputs = _missing_fixed_inputs(pm)
                        if missing_inputs:
                            _fail_mapping(
                                pm,
                                'missing_fixed_inputs',
                                f"Fixed pricing requires {', '.join(missing_inputs)} on the catalog row.",
                                store=store,
                            )
                            failed += 1
                            last_progress_at = timezone.now()
                            continue

                new_price = (
                    _apply_pricing(
                        vendor_price,
                        pricing,
                        pack_qty=getattr(pm, 'pack_qty', None),
                        prep_fees=getattr(pm, 'prep_fees', None),
                        shipping_fees=getattr(pm, 'shipping_fees', None),
                    )
                    if vendor_price is not None else None
                )
                if new_price is None and vendor_price is not None:
                    new_price = Decimal(str(vendor_price))
                from catalog.temporary_ofs import clamp_mapping_stock
                new_stock = clamp_mapping_stock(pm, _apply_inventory(vendor_stock, inventory))

                VendorPrice.objects.create(
                    product=product,
                    price=Decimal(str(vendor_price)),
                    stock=int(vendor_stock),
                )

                pm.store_price = new_price
                pm.store_stock = new_stock
                pm.sync_status = 'scraped'
                pm.failed_sync_count = 0
                pm.last_scrape_time = now
                pm.scrape_error = None
                save_fields = [
                    'store_price', 'store_stock', 'sync_status',
                    'failed_sync_count', 'last_scrape_time', 'scrape_error',
                ]
                if scrape_title:
                    pm.title = scrape_title
                    save_fields.append('title')
                pm.save(update_fields=save_fields)
                from catalog.marketplace_push import apply_post_scrape_marketplace_push

                apply_post_scrape_marketplace_push(
                    pm,
                    store,
                    price_by_vendor_id=price_by_vid,
                    price_fallback=price_fb,
                )
                succeeded += 1
                last_progress_at = timezone.now()
            except Exception as apply_err:
                logger.exception(
                    'Pricing/inventory apply failed for SKU %s (store=%s): %s',
                    product.vendor_sku, store.id, apply_err,
                )
                _fail_mapping(pm, 'pricing_apply_error', str(apply_err), store=store)
                failed += 1
                last_progress_at = timezone.now()
                continue
    except Exception as loop_err:
        fatal_error = str(loop_err)
        logger.exception('Catalog scrape aborted: %s', loop_err)

    return {
        'succeeded': succeeded,
        'failed': failed,
        'stalled_out': stalled_out,
        'fatal_error': fatal_error,
        'rows_visited': rows_visited,
        'user_cancelled': user_cancelled,
    }


def run_catalog_scrape(upload_id: str, *, parallel: bool = False) -> dict:
    """
    Scrape vendor URLs for rows in upload, apply pricing/inventory rules, update ProductMapping.

    Only ``ProductMapping`` rows with ``sync_status='pending'`` are processed; successfully
    scraped rows become ``scraped``, failures become ``failed`` / ``needs_attention``.
    When nothing is left pending, this run simply finishes (no further passes).

    If no server-scraped listing leaves ``pending`` within
    ``CATALOG_SCRAPE_STALL_MINUTES`` (default 20), the run stops early;
    ingest-only rows do not start that timer until the first live-scrape row.

    When *parallel* is True (Celery entrypoint) and ``CATALOG_SCRAPE_CHUNK_SIZE`` > 0 and
    there are more pending rows than the chunk size, work is split across a chord of tasks
    (each with its own Amazon/eBay session).
    """
    from scrapers import close_amazon_session
    from sync.models import ScrapeRun

    from catalog.activity_log import append_catalog_log

    try:
        upload = CatalogUpload.objects.select_related('store', 'store__marketplace').get(id=upload_id)
    except CatalogUpload.DoesNotExist:
        return {'error': 'Upload not found', 'upload_id': upload_id}

    store = upload.store
    append_catalog_log(
        store.id,
        f'Vendor scrape started for upload “{upload.original_filename}” at '
        f'{timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}.',
        action_type='scrape_start',
        metadata={'upload_id': str(upload_id), 'scope': 'upload'},
    )

    rows_qs = upload.rows.filter(
        product_mapping__isnull=False,
        product_mapping__is_active=True,
        product_mapping__sync_status='pending',
    ).order_by('row_number')
    ingest_ids = _ingest_only_vendor_ids(here=True)
    if ingest_ids:
        rows_qs = rows_qs.exclude(product_mapping__product__vendor_id__in=ingest_ids)

    row_ids = list(rows_qs.values_list('id', flat=True))
    chunk_sz = int(getattr(settings, 'CATALOG_SCRAPE_CHUNK_SIZE', 0) or 0)
    use_parallel = bool(parallel and chunk_sz > 0 and len(row_ids) > chunk_sz)

    if should_abort_celery_scrape(str(store.id)):
        return {
            'upload_id': str(upload_id),
            'user_cancelled': True,
            'status': 'cancelled',
            'rows_processed': 0,
            'rows_succeeded': 0,
            'failed': 0,
        }

    if use_parallel:
        run = ScrapeRun.objects.create(
            catalog_upload=upload,
            store=store,
            status=ScrapeRun.Status.RUNNING,
        )
        chunks = [row_ids[i : i + chunk_sz] for i in range(0, len(row_ids), chunk_sz)]
        chunk_sigs = [
            catalog_scrape_upload_chunk_task.si(str(upload_id), str(run.id), [str(x) for x in ch])
            for ch in chunks
        ]
        chord(group(chunk_sigs))(catalog_scrape_upload_finalize.s(str(upload_id), str(run.id)))
        return {
            'upload_id': str(upload_id),
            'run_id': str(run.id),
            'parallel': True,
            'chunks': len(chunks),
            'status': 'running',
            'message': 'Scrape running in parallel chunks; see activity log when complete.',
        }

    run = ScrapeRun.objects.create(
        catalog_upload=upload,
        store=store,
        status=ScrapeRun.Status.RUNNING,
    )
    session = {}
    if store.user_id:
        session['aliexpress_user_id'] = str(store.user_id)
    succeeded = failed = 0
    fatal_error = None
    stalled_out = False
    user_cancelled = False

    try:
        stats = _process_catalog_upload_scrape_rows(
            rows_qs.select_related(
                'product_mapping', 'product_mapping__product', 'product_mapping__product__vendor',
            ),
            upload=upload,
            store=store,
            upload_id=upload_id,
            session=session,
            run=run,
            emit_stall_log=True,
        )
        succeeded = stats['succeeded']
        failed = stats['failed']
        stalled_out = stats['stalled_out']
        fatal_error = stats['fatal_error']
        user_cancelled = stats.get('user_cancelled')
    finally:
        close_amazon_session(session)

    run.finished_at = timezone.now()
    run.rows_succeeded = succeeded
    if fatal_error:
        run.status = ScrapeRun.Status.FAILED
        run.error_summary = fatal_error[:2000]
    elif user_cancelled:
        run.status = (
            ScrapeRun.Status.PARTIAL
            if (succeeded > 0 or failed > 0)
            else ScrapeRun.Status.SUCCESS
        )
        run.error_summary = 'Stopped by user.'
    elif stalled_out:
        run.status = (
            ScrapeRun.Status.PARTIAL
            if (succeeded > 0 or failed > 0)
            else ScrapeRun.Status.FAILED
        )
        run.error_summary = (
            f'Stalled: no listing left Pending within {int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
        )
    else:
        run.status = ScrapeRun.Status.FAILED if succeeded == 0 and run.rows_processed > 0 else (
            ScrapeRun.Status.PARTIAL if failed else ScrapeRun.Status.SUCCESS
        )
    run.save()

    out = {
        'upload_id': str(upload_id),
        'run_id': str(run.id),
        'status': run.status,
        'rows_processed': run.rows_processed,
        'rows_succeeded': succeeded,
        'failed': failed,
        'stalled': stalled_out,
    }
    if fatal_error:
        out['error'] = fatal_error
    finish_msg = (
        f'Vendor scrape finished at {timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}. '
        f'{succeeded} row(s) updated, {failed} failed, {run.rows_processed} processed.'
    )
    if stalled_out:
        finish_msg += (
            f' Stopped early: no progress moving listings off Pending for '
            f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
        )
    if user_cancelled:
        append_catalog_log(
            store.id,
            'Price checks stopped because you clicked Stop.',
            action_type='scrape_cancelled',
            metadata={'upload_id': str(upload_id), 'scope': 'upload'},
        )
        finish_msg += ' Stopped because you clicked Stop.'
    left_note, left_n = _pending_left_scrape_note(store, user_cancelled=bool(user_cancelled))
    finish_msg += left_note
    append_catalog_log(
        store.id,
        finish_msg,
        action_type='scrape_end',
        metadata={
            'rows_succeeded': succeeded,
            'failed': failed,
            'upload_id': str(upload_id),
            'stalled': stalled_out,
            **({'pending_left': left_n} if left_n else {}),
        },
    )
    sears_push = _bulk_push_sears_after_scrape_if_needed(store)
    if isinstance(sears_push, dict) and sears_push.get('push_ok'):
        append_catalog_log(
            store.id,
            f'Sears bulk marketplace push: {sears_push.get("push_ok")} listing(s) synced, '
            f'{sears_push.get("push_fail", 0)} failed.',
            action_type='marketplace_push',
            metadata=sears_push,
        )
    continued = _queue_scrape_continuation(
        store,
        left_n=left_n,
        user_cancelled=bool(user_cancelled),
        fatal=fatal_error,
        succeeded=succeeded,
        failed=failed,
        upload=upload,
    )
    if continued:
        out['continued'] = True
        out['status'] = 'running'
    return out


@shared_task(bind=True, max_retries=3)
def catalog_scrape_upload_chunk_task(self, upload_id: str, scrape_run_id: str, row_ids: list):
    """Process one chunk of catalog upload rows (parallel scrape)."""
    from scrapers import close_amazon_session

    try:
        upload = CatalogUpload.objects.select_related('store', 'store__marketplace').get(id=upload_id)
    except CatalogUpload.DoesNotExist:
        return {
            'error': 'Upload not found',
            'succeeded': 0,
            'failed': 0,
            'stalled_out': False,
            'rows_visited': 0,
            'user_cancelled': False,
        }

    store = upload.store
    if should_abort_celery_scrape(str(store.id)):
        return _cancelled_upload_chunk_result()
    session = {}
    if store.user_id:
        session['aliexpress_user_id'] = str(store.user_id)
    try:
        rows = (
            CatalogUploadRow.objects.filter(id__in=row_ids)
            .select_related('product_mapping', 'product_mapping__product', 'product_mapping__product__vendor')
            .order_by('row_number')
        )
        stats = _process_catalog_upload_scrape_rows(
            rows,
            upload=upload,
            store=store,
            upload_id=upload_id,
            session=session,
            run=None,
            emit_stall_log=False,
        )
    finally:
        close_amazon_session(session)
    return stats


@shared_task
def catalog_scrape_upload_finalize(results, upload_id: str, scrape_run_id: str):
    """Chord callback: finalize ScrapeRun + activity log after all upload chunks finish."""
    from sync.models import ScrapeRun

    from catalog.activity_log import append_catalog_log
    from catalog.celery_scrape_state import clear_celery_scrape_state

    try:
        upload = CatalogUpload.objects.select_related('store', 'store__marketplace').get(id=upload_id)
    except CatalogUpload.DoesNotExist:
        return {'error': 'Upload not found', 'upload_id': upload_id}

    store = upload.store
    try:
        run = ScrapeRun.objects.get(id=scrape_run_id, catalog_upload=upload)
    except ScrapeRun.DoesNotExist:
        clear_celery_scrape_state(str(store.id), vendor_id='')
        return {'error': 'ScrapeRun not found', 'upload_id': upload_id}

    try:
        succeeded = failed = rows_processed = 0
        stalled_out = False
        user_cancelled = False
        fatal_parts: list[str] = []

        if isinstance(results, dict):
            results = [results]
        elif not isinstance(results, list):
            results = []

        for r in results:
            if isinstance(r, Exception):
                fatal_parts.append(str(r))
                continue
            if not isinstance(r, dict):
                continue
            if r.get('fatal_error'):
                fatal_parts.append(str(r['fatal_error']))
            if r.get('error'):
                fatal_parts.append(str(r['error']))
            succeeded += int(r.get('succeeded', 0))
            failed += int(r.get('failed', 0))
            stalled_out = stalled_out or bool(r.get('stalled_out'))
            rows_processed += int(r.get('rows_visited', 0))
            user_cancelled = user_cancelled or bool(r.get('user_cancelled'))

        fatal_error = '; '.join(fatal_parts) if fatal_parts else None

        run.finished_at = timezone.now()
        run.rows_processed = rows_processed
        run.rows_succeeded = succeeded
        if fatal_error:
            run.status = ScrapeRun.Status.FAILED
            run.error_summary = fatal_error[:2000]
        elif user_cancelled:
            run.status = (
                ScrapeRun.Status.PARTIAL
                if (succeeded > 0 or failed > 0)
                else ScrapeRun.Status.SUCCESS
            )
            run.error_summary = 'Stopped by user.'
        elif stalled_out:
            run.status = (
                ScrapeRun.Status.PARTIAL
                if (succeeded > 0 or failed > 0)
                else ScrapeRun.Status.FAILED
            )
            run.error_summary = (
                f'Stalled: no listing left Pending within {int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
            )
        else:
            run.status = ScrapeRun.Status.FAILED if succeeded == 0 and rows_processed > 0 else (
                ScrapeRun.Status.PARTIAL if failed else ScrapeRun.Status.SUCCESS
            )
        run.save()

        finish_msg = (
            f'Vendor scrape finished at {timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}. '
            f'{succeeded} row(s) updated, {failed} failed, {rows_processed} processed (parallel chunks).'
        )
        if stalled_out:
            finish_msg += (
                f' Stopped early: no progress moving listings off Pending for '
                f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
            )
        if user_cancelled:
            finish_msg += ' Stopped because you clicked Stop.'
            append_catalog_log(
                store.id,
                'Price checks stopped because you clicked Stop.',
                action_type='scrape_cancelled',
                metadata={'upload_id': str(upload_id), 'scope': 'upload', 'parallel': True},
            )
        left_note, left_n = _pending_left_scrape_note(store, user_cancelled=bool(user_cancelled))
        finish_msg += left_note
        append_catalog_log(
            store.id,
            finish_msg,
            action_type='scrape_end',
            metadata={
                'rows_succeeded': succeeded,
                'failed': failed,
                'upload_id': str(upload_id),
                'stalled': stalled_out,
                'parallel': True,
                **({'pending_left': left_n} if left_n else {}),
            },
        )
        sears_push = _bulk_push_sears_after_scrape_if_needed(store)
        if isinstance(sears_push, dict) and sears_push.get('push_ok'):
            append_catalog_log(
                store.id,
                f'Sears bulk marketplace push: {sears_push.get("push_ok")} listing(s) synced, '
                f'{sears_push.get("push_fail", 0)} failed.',
                action_type='marketplace_push',
                metadata=sears_push,
            )
        continued = False
        if (
            _queue_scrape_continuation(
                store,
                left_n=left_n,
                user_cancelled=bool(user_cancelled),
                fatal=fatal_parts,
                succeeded=succeeded,
                failed=failed,
                upload=upload,
            )
        ):
            continued = True
        return {
            'upload_id': str(upload_id),
            'run_id': str(run.id),
            'status': run.status,
            'rows_processed': rows_processed,
            'rows_succeeded': succeeded,
            'failed': failed,
            'stalled': stalled_out,
            'continued': continued,
        }
    finally:
        if not locals().get('continued'):
            # Upload scrapes use the every-vendor slot.
            clear_celery_scrape_state(str(store.id), vendor_id='')


def _process_store_wide_scrape_mappings(
    mappings,
    *,
    store,
    store_id,
    session,
    emit_stall_log: bool,
    root_task_id: str | None = None,
    deadline_mono: float | None = None,
):
    """Inner loop for store-wide scrape (single process or one parallel chunk).

    ``root_task_id`` is the run this batch belongs to. When omitted the loop
    joins whatever run currently owns the store.

    ``deadline_mono`` (``time.monotonic()`` value): stop before the next listing
    once it has passed, leaving the rest Pending for the next batch.
    """
    from decimal import Decimal

    from catalog.activity_log import append_catalog_log
    from stores.pricing_tiers import resolve_margin_tier_for_raw_cost
    from sync.tasks import (
        _apply_inventory,
        _apply_pricing,
        _apply_successful_oos_without_price,
        _build_store_vendor_pricing_inventory_caches,
        _fail_mapping,
        _get_inventory_for_vendor_from_cache,
        _get_pricing_for_vendor_from_cache,
        _has_fixed_tier,
        _inventory_from_scrape_result,
        _missing_fixed_inputs,
        _scrape_is_oos_without_price,
        resolve_vendor_scrape_url,
    )
    from vendor.models import VendorPrice
    from scrapers import get_price_and_stock

    processed = succeeded = failed = blocked = 0
    now = timezone.now()
    error_summary = None
    stalled_out = False
    user_cancelled = False
    last_progress_at = None
    fatal_error = None

    scrape_root_id = root_task_id or current_celery_scrape_root_task_id(str(store.id))
    mark_celery_scrape_worker_started(str(store.id), scrape_root_id or None)
    last_heartbeat_mono = None

    try:
        price_by_vid, price_fb, inv_by_vid, inv_fb = _build_store_vendor_pricing_inventory_caches(store)
        nora_map = None
        nora_vendor_pk = None
        try:
            from stores.nora import get_nora_inventory_settings, load_store_nora_stock_map
            nora_map = load_store_nora_stock_map(store)
            nora_inv = get_nora_inventory_settings(store)
            if nora_inv is not None:
                nora_vendor_pk = nora_inv.vendor_id
        except Exception as nora_err:
            logger.warning('Nora inventory map unavailable for store %s: %s', store.id, nora_err)
            nora_map = None
        wallkoala_feed, wallkoala_vendor_pk = _load_wallkoala_store_feed(store)
        from stores.v8 import load_store_v8, product_uses_v8
        v8_map, v8_vendor_pk = load_store_v8(store)

        def stop_requested() -> bool:
            return should_abort_celery_scrape(str(store.id), root_task_id=scrape_root_id)

        for pm in mappings:
            _refresh_db_connection()
            if should_abort_celery_scrape(str(store.id), root_task_id=scrape_root_id):
                user_cancelled = True
                break
            mono = time.monotonic()
            if deadline_mono is not None and mono >= deadline_mono:
                # Hand off before the task's time limit. A scraper used to catch
                # the time-limit signal as an ordinary error, the batch carried
                # on, and Celery then killed the process: its lane never sent
                # the next batch and the scrape looked stopped.
                logger.warning(
                    'Store scrape batch for store %s reached its time budget; handing off.', store.id,
                )
                stalled_out = True
                error_summary = error_summary or 'batch_time_limit'
                break
            if last_heartbeat_mono is None or mono - last_heartbeat_mono >= _SCRAPE_HEARTBEAT_EVERY_SEC:
                touch_celery_scrape_heartbeat(str(store.id), scrape_root_id)
                last_heartbeat_mono = mono
            product = pm.product
            if not product:
                continue
            if pm.sync_status != 'pending':
                continue
            if _is_ingest_only_product(product, here=True):
                logger.info(
                    "Ingest-only row (store-wide) left untouched — awaiting fresh scrape (sku=%s vendor=%s)",
                    getattr(product, 'vendor_sku', '?'),
                    (product.vendor.code if product.vendor else '?'),
                )
                continue
            processed += 1

            now_ts = timezone.now()
            if last_progress_at is None:
                last_progress_at = now_ts
            elif now_ts - last_progress_at > _stall_no_pending_timedelta():
                stalled_out = True
                stall_msg = (
                    f'no listing left Pending within '
                    f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes'
                )
                logger.warning(
                    'Store-wide scrape stalled for store %s: %s.',
                    store.id,
                    stall_msg,
                )
                if emit_stall_log:
                    append_catalog_log(
                        store.id,
                        f'Store-wide vendor scrape stopped early: {stall_msg} '
                        f'(scraper may be hung or blocked). Remaining server-scrapable rows stay Pending.',
                        action_type='scrape_stalled',
                        metadata={'scope': 'store'},
                    )
                error_summary = stall_msg if not error_summary else error_summary
                break

            if product_uses_v8(product):
                v8_err = _apply_v8_stock(
                    pm, product, None,
                    v8_map=v8_map, v8_vendor_pk=v8_vendor_pk,
                    inv_by_vid=inv_by_vid, inv_fb=inv_fb, price_by_vid=price_by_vid,
                    now=now, store=store,
                )
                if v8_err:
                    failed += 1
                    error_summary = v8_err if not error_summary else error_summary
                else:
                    succeeded += 1
                last_progress_at = timezone.now()
                continue

            pricing = _get_pricing_for_vendor_from_cache(product.vendor_id, price_by_vid, price_fb)
            from stores.nora import override_stock_from_nora, product_uses_nora_inventory
            from stores.wallkoala import product_uses_wallkoala, wallkoala_price_stock
            uses_wallkoala = product_uses_wallkoala(product)
            uses_nora = (
                (not uses_wallkoala)
                and nora_map is not None
                and product_uses_nora_inventory(product)
            )
            if uses_nora and nora_vendor_pk:
                inventory = _get_inventory_for_vendor_from_cache(nora_vendor_pk, inv_by_vid, inv_fb)
            elif uses_wallkoala and wallkoala_vendor_pk:
                inventory = _get_inventory_for_vendor_from_cache(
                    wallkoala_vendor_pk, inv_by_vid, inv_fb,
                )
            else:
                inventory = _get_inventory_for_vendor_from_cache(
                    product.vendor_id, inv_by_vid, inv_fb,
                )

            url = resolve_vendor_scrape_url(product, store, None)
            vendor_price = None
            vendor_stock = 0
            scrape_title = ''
            result = {}
            if uses_wallkoala:
                if wallkoala_feed is None:
                    _fail_mapping(
                        pm,
                        'no_wallkoala_file',
                        'Upload a Wallkoala Excel file in Store Settings '
                        '(Vendor ID, Vendor Price, Vendor Inventory).',
                        store=store,
                    )
                    failed += 1
                    error_summary = 'no_wallkoala_file' if not error_summary else error_summary
                    last_progress_at = timezone.now()
                    continue
                try:
                    vendor_price, vendor_stock = wallkoala_price_stock(wallkoala_feed, product)
                except ValueError as wk_err:
                    _fail_mapping(pm, 'wallkoala_sku_missing', str(wk_err), store=store)
                    failed += 1
                    error_summary = str(wk_err) if not error_summary else error_summary
                    last_progress_at = timezone.now()
                    continue
            else:
                try:
                    if url:
                        with scrape_stop_check(stop_requested):
                            result = get_price_and_stock(
                                url,
                                store.region or '',
                                session,
                                vendor_code=product.vendor.code if product.vendor else None,
                            )
                        vendor_price = result.get('price')
                        vendor_stock = _inventory_from_scrape_result(result)
                        scrape_title = (result.get('title') or '').strip()[:500]
                    elif not uses_nora:
                        raise ValueError('Product has no vendor_url or resolvable SKU')
                except SoftTimeLimitExceeded:
                    raise
                except ScrapeStopped:
                    # Stop came while this listing was retrying: leave it Pending.
                    user_cancelled = True
                    break
                except Exception as e:
                    _refresh_db_connection()
                    if uses_nora:
                        logger.warning(
                            'Store scrape failed for Nora product %s (url=%s): %s — applying Nora stock',
                            product.vendor_sku,
                            (url or '')[:120],
                            e,
                        )
                        vendor_price = None
                        vendor_stock = 0
                    else:
                        logger.exception(
                            'Store scrape failed for %s (url=%s): %s',
                            product.vendor_sku,
                            url[:120] if url else '',
                            e,
                        )
                        _fail_mapping(pm, 'scrape_exception', str(e), store=store)
                        failed += 1
                        error_summary = str(e) if not error_summary else error_summary
                        last_progress_at = timezone.now()
                        continue

                _refresh_db_connection()
                vendor_stock = override_stock_from_nora(nora_map, product, vendor_stock)

            if vendor_price is None:
                if uses_nora:
                    try:
                        from catalog.temporary_ofs import clamp_mapping_stock
                        pm.store_stock = clamp_mapping_stock(
                            pm, int(_apply_inventory(vendor_stock or 0, inventory)),
                        )
                        pm.sync_status = 'scraped'
                        pm.last_scrape_time = now
                        pm.scrape_error = (
                            'Nora stock applied; eBay price unavailable'
                            + (f' ({(url or "")[:80]})' if url else ' (no Vendor URL)')
                        )[:512]
                        pm.save(update_fields=[
                            'store_stock', 'sync_status', 'last_scrape_time', 'scrape_error',
                        ])
                        succeeded += 1
                    except Exception as apply_err:
                        _fail_mapping(pm, 'pricing_apply_error', str(apply_err), store=store)
                        failed += 1
                    last_progress_at = timezone.now()
                    continue
                if _scrape_is_oos_without_price(result):
                    _apply_successful_oos_without_price(
                        pm, now=now, scrape_title=scrape_title,
                    )
                    succeeded += 1
                    last_progress_at = timezone.now()
                    continue
                err_code = (
                    result.get('error_code') if isinstance(result, dict) else None
                ) or 'no_price'
                err_msg = (
                    result.get('error_message') if isinstance(result, dict) else ''
                ) or ''
                if is_vendor_block(product, result):
                    scrape_title = ''
                    if leave_pending_after_block(pm, err_code, err_msg):
                        logger.warning(
                            "Store-wide scrape blocked sku=%s url=%s code=%s; left Pending",
                            product.vendor_sku, (url or "")[:160], err_code,
                        )
                        blocked += 1
                        last_progress_at = timezone.now()
                        continue
                logger.warning(
                    "Store-wide scrape no price sku=%s url=%s code=%s msg=%s",
                    product.vendor_sku,
                    (url or "")[:160],
                    err_code,
                    err_msg[:300],
                )
                _apply_no_vendor_price_fallback(
                    pm,
                    err_code,
                    err_msg,
                    store=store,
                    scrape_title=scrape_title,
                    now=now,
                    price_by_vid=price_by_vid,
                    price_fb=price_fb,
                )
                failed += 1
                last_progress_at = timezone.now()
                continue

            if vendor_stock is None or vendor_stock <= 0:
                vendor_stock = 0

            try:
                if _has_fixed_tier(pricing):
                    tier_now = resolve_margin_tier_for_raw_cost(pricing, vendor_price)
                    if tier_now is not None and getattr(tier_now, 'margin_type', '') == 'fixed':
                        missing_inputs = _missing_fixed_inputs(pm)
                        if missing_inputs:
                            _fail_mapping(
                                pm,
                                'missing_fixed_inputs',
                                f"Fixed pricing requires {', '.join(missing_inputs)} on the catalog row.",
                                store=store,
                            )
                            failed += 1
                            error_summary = 'missing_fixed_inputs' if not error_summary else error_summary
                            last_progress_at = timezone.now()
                            continue

                new_price = (
                    _apply_pricing(
                        vendor_price,
                        pricing,
                        pack_qty=getattr(pm, 'pack_qty', None),
                        prep_fees=getattr(pm, 'prep_fees', None),
                        shipping_fees=getattr(pm, 'shipping_fees', None),
                    )
                    if vendor_price is not None else None
                )
                if new_price is None and vendor_price is not None:
                    new_price = Decimal(str(vendor_price))
                from catalog.temporary_ofs import clamp_mapping_stock
                new_stock = clamp_mapping_stock(pm, _apply_inventory(vendor_stock, inventory))

                VendorPrice.objects.create(
                    product=product,
                    price=Decimal(str(vendor_price)),
                    stock=vendor_stock or 0,
                )

                pm.store_price = new_price
                pm.store_stock = new_stock
                pm.sync_status = 'scraped'
                pm.failed_sync_count = 0
                pm.last_scrape_time = now
                pm.scrape_error = None
                save_fields = [
                    'store_price',
                    'store_stock',
                    'sync_status',
                    'failed_sync_count',
                    'last_scrape_time',
                    'scrape_error',
                ]
                if scrape_title:
                    pm.title = scrape_title
                    save_fields.append('title')
                pm.save(update_fields=save_fields)
                from catalog.marketplace_push import apply_post_scrape_marketplace_push

                apply_post_scrape_marketplace_push(
                    pm,
                    store,
                    price_by_vendor_id=price_by_vid,
                    price_fallback=price_fb,
                )
                succeeded += 1
                last_progress_at = timezone.now()
            except Exception as apply_err:
                logger.exception(
                    'Pricing/inventory apply failed for SKU %s (store=%s): %s',
                    product.vendor_sku,
                    store.id,
                    apply_err,
                )
                _fail_mapping(pm, 'pricing_apply_error', str(apply_err), store=store)
                failed += 1
                last_progress_at = timezone.now()
                continue
    except SoftTimeLimitExceeded:
        raise
    except Exception as loop_err:
        fatal_error = str(loop_err)
        logger.exception('Store-wide scrape aborted: %s', loop_err)

    return {
        'rows_processed': processed,
        'rows_succeeded': succeeded,
        'failed': failed,
        'blocked': blocked,
        'error_summary': error_summary,
        'stalled': stalled_out,
        'fatal_error': fatal_error,
        'user_cancelled': user_cancelled,
    }


def _deal_chunks(chunks: list, lane_count: int) -> list[list]:
    """Hand ``chunks`` out to ``lane_count`` lanes in turn; empty lanes are dropped."""
    lanes: list[list] = [[] for _ in range(max(1, lane_count))]
    for index, chunk in enumerate(chunks):
        lanes[index % len(lanes)].append([str(x) for x in chunk])
    return [lane for lane in lanes if lane]


def _plan_store_scrape_lanes(pairs, chunk_size: int, lane_total: int) -> list[list]:
    """Split a store scrape into lanes, giving each vendor lanes of its own.

    ``pairs`` is ``(mapping_id, vendor_id)`` in scrape order. Every batch holds
    one vendor's listings. With enough lanes each vendor gets at least one, and
    the rest go to the vendors with the most batches per lane.

    A lane works through its listings one at a time. When eBay pages are being
    blocked, one eBay listing retries for minutes while an Amazon listing takes
    seconds, so lanes that mixed both vendors spent nearly all their time on
    eBay and Amazon barely moved in an all-vendors scrape.

    With fewer lanes than vendors, the batches alternate between vendors and are
    dealt out in turn, so no vendor waits for another to finish.
    """
    chunk_size = max(1, int(chunk_size))
    lane_total = max(1, int(lane_total))
    by_vendor: dict = {}
    for mapping_id, vendor_id in pairs:
        by_vendor.setdefault(vendor_id, []).append(str(mapping_id))
    vendor_chunks = {
        vendor_id: [ids[i:i + chunk_size] for i in range(0, len(ids), chunk_size)]
        for vendor_id, ids in by_vendor.items()
    }
    if len(vendor_chunks) <= 1:
        only = next(iter(vendor_chunks.values()), [])
        return _deal_chunks(only, lane_total)

    if lane_total < len(vendor_chunks):
        interleaved = []
        queues = [list(chunks) for chunks in vendor_chunks.values()]
        while any(queues):
            for queue in queues:
                if queue:
                    interleaved.append(queue.pop(0))
        return _deal_chunks(interleaved, lane_total)

    counts = {vendor_id: len(chunks) for vendor_id, chunks in vendor_chunks.items()}
    alloc = {vendor_id: 1 for vendor_id in counts}
    spare = lane_total - len(counts)
    while spare > 0:
        candidates = [v for v in counts if counts[v] > alloc[v]]
        if not candidates:
            break
        busiest = max(candidates, key=lambda v: counts[v] / alloc[v])
        alloc[busiest] += 1
        spare -= 1

    lanes: list[list] = []
    for vendor_id, chunks in vendor_chunks.items():
        lanes.extend(_deal_chunks(chunks, alloc[vendor_id]))
    return lanes


def _schedule_store_scrape_lanes(store_id: str, chunks: list, vendor_id: str, *, lanes: list | None = None) -> None:
    """Start ``CATALOG_SCRAPE_LANES`` lanes. Each lane sends its own next batch when the current one finishes.

    A group of every batch was left unfinished: the two running batches completed
    and the batches waiting in the queue were never started. The next batch is
    now sent by the worker that just finished, so the Pending list is walked
    through to the end.

    ``lanes`` (from ``_plan_store_scrape_lanes``) replaces the plain round-robin
    over ``chunks``.
    """
    from django.core.cache import cache

    root_task_id = current_celery_scrape_root_task_id(str(store_id), vendor_id or None)
    lane_total = max(1, int(getattr(settings, 'CATALOG_SCRAPE_LANES', 2) or 2))
    if lanes is None:
        lanes = _deal_chunks(chunks, lane_total)
    else:
        lanes = [[[str(x) for x in chunk] for chunk in lane] for lane in lanes if lane]
    cache.set(_scrape_lane_counter_key(store_id, root_task_id), 0, timeout=_SCRAPE_LANE_COUNTER_TTL)
    _pop_scrape_run_totals(store_id, root_task_id)
    for lane in lanes:
        first, *rest = lane
        catalog_scrape_store_chunk_task.apply_async(
            args=[str(store_id), first, rest, len(lanes), vendor_id or ''],
            kwargs={'root_task_id': root_task_id},
        )


def _scrape_lane_counter_key(store_id, root_task_id: str | None) -> str:
    if root_task_id:
        return f'catalog:scrape_lanes:{store_id}:{root_task_id}'
    return f'catalog:scrape_lanes:{store_id}'


_SCRAPE_TOTAL_COUNTS = ('rows_processed', 'rows_succeeded', 'failed', 'blocked')
_SCRAPE_TOTAL_FLAGS = ('stalled', 'user_cancelled')
_SCRAPE_TOTAL_TEXTS = ('fatal_error', 'error_summary', 'error')


def _scrape_total_key(store_id, root_task_id: str | None, field: str) -> str:
    return f'{_scrape_lane_counter_key(store_id, root_task_id)}:total:{field}'


def _add_scrape_run_totals(store_id, root_task_id: str | None, stats: dict | None) -> None:
    """Add one batch's counts to the run's totals.

    The finish step used to see only the batch that happened to end last. When
    that batch hit its time limit it reported 0 updated / 0 failed, so the run
    ended with listings still Pending and no follow-up pass.
    """
    from django.core.cache import cache

    stats = stats or {}
    for field in _SCRAPE_TOTAL_COUNTS:
        n = int(stats.get(field) or 0)
        if n <= 0:
            continue
        key = _scrape_total_key(store_id, root_task_id, field)
        cache.add(key, 0, timeout=_SCRAPE_LANE_COUNTER_TTL)
        try:
            cache.incr(key, n)
        except ValueError:
            cache.set(key, n, timeout=_SCRAPE_LANE_COUNTER_TTL)
    for field in _SCRAPE_TOTAL_FLAGS:
        if stats.get(field):
            cache.set(_scrape_total_key(store_id, root_task_id, field), True, timeout=_SCRAPE_LANE_COUNTER_TTL)
    for field in _SCRAPE_TOTAL_TEXTS:
        if stats.get(field):
            # First message wins; later batches usually repeat it.
            cache.add(
                _scrape_total_key(store_id, root_task_id, field),
                str(stats[field])[:500],
                timeout=_SCRAPE_LANE_COUNTER_TTL,
            )


def _pop_scrape_run_totals(store_id, root_task_id: str | None) -> dict:
    """Return the run's totals (every batch, every lane) and clear them."""
    from django.core.cache import cache

    keys = {
        field: _scrape_total_key(store_id, root_task_id, field)
        for field in (*_SCRAPE_TOTAL_COUNTS, *_SCRAPE_TOTAL_FLAGS, *_SCRAPE_TOTAL_TEXTS)
    }
    found = cache.get_many(list(keys.values()))
    cache.delete_many(list(keys.values()))
    out: dict = {}
    for field in _SCRAPE_TOTAL_COUNTS:
        out[field] = int(found.get(keys[field]) or 0)
    for field in _SCRAPE_TOTAL_FLAGS:
        out[field] = bool(found.get(keys[field]))
    for field in _SCRAPE_TOTAL_TEXTS:
        out[field] = found.get(keys[field]) or None
    return out


def _scrape_run_replaced(store_id, root_task_id: str | None) -> bool:
    """True when the run ``root_task_id`` no longer owns a row (finished, cleared or replaced).

    A store runs one scrape per vendor at once, so this looks for the run's own
    row, not "the store's" scrape.
    """
    if not root_task_id:
        return False
    from catalog.celery_scrape_state import scrape_run_exists

    return not scrape_run_exists(str(store_id), root_task_id)


def _advance_store_scrape_lane(store_id, rest, lane_count, vendor_id, stats, root_task_id=None) -> None:
    """Send this lane's next batch, or finish the scrape when every lane is done.

    A batch from a run that was replaced (watchdog restart, new Start
    Scraping) does nothing here: counting it would finalize, and clear, the
    run that replaced it.
    """
    from django.core.cache import cache

    if _scrape_run_replaced(store_id, root_task_id):
        return
    _add_scrape_run_totals(store_id, root_task_id, stats)
    rest = list(rest or [])
    if rest and not (stats or {}).get('user_cancelled'):
        nxt, *more = rest
        catalog_scrape_store_chunk_task.apply_async(
            args=[str(store_id), nxt, more, int(lane_count or 1), vendor_id or ''],
            kwargs={'root_task_id': root_task_id or ''},
        )
        return
    key = _scrape_lane_counter_key(store_id, root_task_id)
    try:
        done = cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=_SCRAPE_LANE_COUNTER_TTL)
        done = 1
    if done < max(1, int(lane_count or 1)):
        return
    cache.delete(key)
    catalog_scrape_store_finalize.apply_async(
        args=[[_pop_scrape_run_totals(store_id, root_task_id)], str(store_id), vendor_id or ''],
        kwargs={'root_task_id': root_task_id or ''},
    )


def run_store_wide_catalog_scrape(store_id: str, *, parallel: bool = False, vendor_id: str | None = None) -> dict:
    """
    Scrape vendor URLs for active listings whose ``sync_status`` is ``pending`` only.

    Parallel mode (Celery + ``CATALOG_SCRAPE_CHUNK_SIZE``) splits pending mappings across
    tasks, each with its own Amazon/eBay session.

    ``vendor_id`` limits the run to one store vendor. Omit it to scrape every
    live-scrape vendor on the store.
    """
    from scrapers import close_amazon_session
    from stores.models import Store

    from catalog.activity_log import append_catalog_log

    vendor_id = (str(vendor_id).strip() if vendor_id else '') or None
    try:
        store = Store.objects.select_related('marketplace').get(id=store_id)
    except Store.DoesNotExist:
        return {'error': 'store_not_found', 'store_id': str(store_id)}

    vendor_label = ''
    if vendor_id:
        from vendor.models import Vendor
        vendor_row = Vendor.objects.filter(pk=vendor_id).only('name').first()
        vendor_label = ((vendor_row.name if vendor_row else '') or '').strip()

    started_at = timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")
    if vendor_label:
        start_msg = (
            f'{vendor_label} scrape started at {started_at} '
            f'for active listings with sync_status=pending.'
        )
    else:
        start_msg = (
            f'Store-wide vendor scrape started at {started_at} '
            f'for active listings with sync_status=pending.'
        )
    append_catalog_log(
        store.id,
        start_msg,
        action_type='scrape_start',
        metadata={'scope': 'vendor' if vendor_id else 'store', 'vendor_id': vendor_id},
    )

    base_qs = ProductMapping.objects.filter(
        store=store, is_active=True, sync_status='pending',
    ).order_by('id')
    if vendor_id:
        base_qs = base_qs.filter(product__vendor_id=vendor_id)
    ingest_ids = _ingest_only_vendor_ids(here=True)
    if ingest_ids:
        base_qs = base_qs.exclude(product__vendor_id__in=ingest_ids)

    id_vendor_pairs = list(base_qs.values_list('id', 'product__vendor_id'))
    mapping_ids = [mapping_id for mapping_id, _vendor in id_vendor_pairs]
    if not mapping_ids:
        append_catalog_log(
            store.id,
            'Store-wide browser scrape skipped: no pending live-scrape listings '
            '(feed/desktop vendors are handled separately).',
            action_type='scrape_end',
            metadata={'scope': 'store', 'skipped': 'ingest_only_only'},
        )
        return {
            'store_id': str(store_id),
            'scope': 'store',
            'rows_processed': 0,
            'rows_succeeded': 0,
            'failed': 0,
            'skipped': True,
            'reason': 'no_scrapeable_pending',
        }
    chunk_sz = int(getattr(settings, 'CATALOG_SCRAPE_CHUNK_SIZE', 0) or 0)
    use_parallel = bool(parallel and chunk_sz > 0 and len(mapping_ids) > chunk_sz)

    if should_abort_celery_scrape(str(store.id), vendor_id=vendor_id):
        return {
            'store_id': str(store_id),
            'scope': 'store',
            'user_cancelled': True,
            'rows_processed': 0,
            'rows_succeeded': 0,
            'failed': 0,
        }

    if use_parallel:
        lane_total = max(1, int(getattr(settings, 'CATALOG_SCRAPE_LANES', 2) or 2))
        lanes = _plan_store_scrape_lanes(id_vendor_pairs, chunk_sz, lane_total)
        chunks = [chunk for lane in lanes for chunk in lane]
        _schedule_store_scrape_lanes(str(store_id), chunks, vendor_id or '', lanes=lanes)
        return {
            'store_id': str(store_id),
            'scope': 'store',
            'parallel': True,
            'chunks': len(chunks),
            'status': 'running',
            'message': 'Store-wide scrape running in parallel chunks; see activity log when complete.',
        }

    session: dict = {}
    if store.user_id:
        session['aliexpress_user_id'] = str(store.user_id)
    try:
        stats = _process_store_wide_scrape_mappings(
            base_qs.select_related('product', 'product__vendor'),
            store=store,
            store_id=store_id,
            session=session,
            emit_stall_log=True,
            root_task_id=current_celery_scrape_root_task_id(str(store.id), vendor_id) or None,
        )
    finally:
        close_amazon_session(session)

    succeeded = stats['rows_succeeded']
    failed = stats['failed']
    processed = stats['rows_processed']
    error_summary = stats['error_summary']
    stalled_out = stats['stalled']
    user_cancelled = stats.get('user_cancelled')

    end_meta = {
        'rows_succeeded': succeeded,
        'failed': failed,
        'rows_processed': processed,
        'stalled': stalled_out,
        'user_cancelled': bool(user_cancelled),
    }
    finished_label = f'{vendor_label} scrape' if vendor_label else 'Store-wide vendor scrape'
    end_msg = (
        f'{finished_label} finished at {timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}. '
        f'{succeeded} listing(s) updated, {failed} failed, {processed} processed.'
    )
    blocked_n = int(stats.get('blocked') or 0)
    if blocked_n:
        end_meta['blocked'] = blocked_n
        end_msg += _blocked_note(blocked_n)
    if stalled_out:
        end_msg += (
            f' Stopped early: no progress moving listings off Pending for '
            f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
        )
    if user_cancelled:
        append_catalog_log(
            store.id,
            'Price checks stopped because you clicked Stop.',
            action_type='scrape_cancelled',
            metadata={'scope': 'store'},
        )
        end_msg += ' Stopped because you clicked Stop.'
    left_note, left_n = _pending_left_scrape_note(
        store, user_cancelled=bool(user_cancelled), vendor_id=vendor_id,
    )
    end_msg += left_note
    if left_n:
        end_meta['pending_left'] = left_n
    append_catalog_log(
        store.id,
        end_msg,
        action_type='scrape_end',
        metadata=end_meta,
    )
    sears_push = _bulk_push_sears_after_scrape_if_needed(store)
    if isinstance(sears_push, dict) and sears_push.get('push_ok'):
        append_catalog_log(
            store.id,
            f'Sears bulk marketplace push: {sears_push.get("push_ok")} listing(s) synced, '
            f'{sears_push.get("push_fail", 0)} failed.',
            action_type='marketplace_push',
            metadata=sears_push,
        )
    continued = _queue_scrape_continuation(
        store,
        left_n=left_n,
        user_cancelled=bool(user_cancelled),
        fatal=stats.get('fatal_error'),
        succeeded=succeeded,
        failed=failed,
        vendor_id=vendor_id,
    )
    out = {
        'store_id': str(store_id),
        'scope': 'store',
        'rows_processed': processed,
        'rows_succeeded': succeeded,
        'failed': failed,
        'error_summary': error_summary,
        'stalled': stalled_out,
        'continued': continued,
    }
    if continued:
        out['status'] = 'running'
    return out


_BATCH_HANDOFF_MARGIN_SEC = 300


def _scrape_chunk_soft_limit() -> int:
    """Seconds one batch may run before it gives up and hands off to the next.

    A browser that hangs inside one listing never reaches the stall check,
    and its lane would never send the next batch.
    """
    try:
        sec = int(getattr(settings, 'CATALOG_SCRAPE_CHUNK_SOFT_LIMIT_SEC', 3600) or 3600)
    except (TypeError, ValueError):
        sec = 3600
    return max(600, sec)


def _batch_rows_off_pending(store_id, mapping_ids) -> tuple[int, int]:
    """(rows no longer Pending, of those Scraped) for a batch that hit its time limit.

    The scrape loop's own counters are lost when the limit interrupts it, but
    every listing it finished was already saved. Reporting 0/0 instead made a
    slow batch look like no progress at all.
    """
    try:
        _refresh_db_connection()
        rows = ProductMapping.objects.filter(id__in=list(mapping_ids or []), store_id=store_id).exclude(
            sync_status='pending',
        )
        done = rows.count()
        return done, rows.filter(sync_status='scraped').count()
    except Exception:
        logger.exception('Could not count finished rows for timed-out batch (store %s)', store_id)
        return 0, 0


@shared_task(
    bind=True,
    max_retries=3,
    soft_time_limit=_scrape_chunk_soft_limit(),
    time_limit=_scrape_chunk_soft_limit() + 300,
)
def catalog_scrape_store_chunk_task(
    self,
    store_id: str,
    mapping_ids: list,
    rest=None,
    lane_count=1,
    vendor_id: str = '',
    root_task_id: str = '',
):
    from celery.exceptions import SoftTimeLimitExceeded

    from scrapers import close_amazon_session
    from stores.models import Store

    rest = list(rest or [])
    lane_count = max(1, int(lane_count or 1))
    vendor_id = vendor_id or ''
    root_task_id = root_task_id or ''
    # Leave room for the slowest single listing (a few Chrome loads with retries).
    deadline_mono = time.monotonic() + max(60, _scrape_chunk_soft_limit() - _BATCH_HANDOFF_MARGIN_SEC)
    stats = {
        'error': 'store_not_found',
        'rows_processed': 0,
        'rows_succeeded': 0,
        'failed': 0,
        'error_summary': None,
        'stalled': False,
        'user_cancelled': False,
    }
    session: dict = {}
    try:
        try:
            store = Store.objects.select_related('marketplace').get(id=store_id)
        except Store.DoesNotExist:
            return stats

        if should_abort_celery_scrape(str(store.id), root_task_id=root_task_id or None):
            stats = _cancelled_store_chunk_result()
            return stats

        if store.user_id:
            session['aliexpress_user_id'] = str(store.user_id)
        mappings = (
            ProductMapping.objects.filter(id__in=mapping_ids, store=store)
            .select_related('product', 'product__vendor')
            .order_by('id')
        )
        stats = _process_store_wide_scrape_mappings(
            mappings,
            store=store,
            store_id=store_id,
            session=session,
            emit_stall_log=False,
            root_task_id=root_task_id or None,
            deadline_mono=deadline_mono,
        )
        return stats
    except SoftTimeLimitExceeded:
        # Treat a hung batch like a stall: the rows it did not reach stay
        # Pending and the lane moves on instead of ending the whole scrape.
        logger.warning(
            'Store scrape batch for store %s ran past %ss; moving to the next batch.',
            store_id,
            _scrape_chunk_soft_limit(),
        )
        done, done_ok = _batch_rows_off_pending(store_id, mapping_ids)
        stats = {
            'rows_processed': done,
            'rows_succeeded': done_ok,
            'failed': done - done_ok,
            'error_summary': 'batch_time_limit',
            'stalled': True,
            'user_cancelled': False,
        }
        return stats
    except Exception as exc:
        logger.exception('Store scrape chunk failed for store %s: %s', store_id, exc)
        stats = {
            'fatal_error': str(exc),
            'rows_processed': 0,
            'rows_succeeded': 0,
            'failed': 0,
            'error_summary': str(exc),
            'stalled': False,
            'user_cancelled': False,
        }
        return stats
    finally:
        try:
            close_amazon_session(session)
        finally:
            _advance_store_scrape_lane(
                store_id, rest, lane_count, vendor_id, stats, root_task_id=root_task_id or None,
            )


@shared_task
def catalog_scrape_store_finalize(
    results,
    store_id: str,
    vendor_id: str | None = None,
    root_task_id: str = '',
):
    from stores.models import Store

    from catalog.activity_log import append_catalog_log
    from catalog.celery_scrape_state import clear_celery_scrape_state

    if _scrape_run_replaced(store_id, root_task_id or None):
        return {'skipped': True, 'reason': 'run_replaced', 'store_id': str(store_id)}

    try:
        store = Store.objects.select_related('marketplace').get(id=store_id)
    except Store.DoesNotExist:
        return {'error': 'store_not_found', 'store_id': str(store_id)}

    vendor_id = (str(vendor_id).strip() if vendor_id else '') or None

    try:
        processed = succeeded = failed = blocked_n = 0
        stalled_out = False
        user_cancelled = False
        error_summary = None
        fatal_parts: list[str] = []

        if isinstance(results, dict):
            results = [results]
        elif not isinstance(results, list):
            results = []

        for r in results:
            if isinstance(r, Exception):
                fatal_parts.append(str(r))
                continue
            if not isinstance(r, dict):
                continue
            if r.get('fatal_error'):
                fatal_parts.append(str(r['fatal_error']))
            if r.get('error'):
                fatal_parts.append(str(r['error']))
            succeeded += int(r.get('rows_succeeded', 0))
            failed += int(r.get('failed', 0))
            processed += int(r.get('rows_processed', 0))
            blocked_n += int(r.get('blocked', 0) or 0)
            stalled_out = stalled_out or bool(r.get('stalled'))
            user_cancelled = user_cancelled or bool(r.get('user_cancelled'))
            es = r.get('error_summary')
            if es and not error_summary:
                error_summary = str(es)

        end_meta = {
            'rows_succeeded': succeeded,
            'failed': failed,
            'rows_processed': processed,
            'stalled': stalled_out,
            'parallel': True,
            'user_cancelled': user_cancelled,
        }
        end_msg = (
            f'Store-wide vendor scrape finished at {timezone.now().strftime("%Y-%m-%d %H:%M:%S %Z")}. '
            f'{succeeded} listing(s) updated, {failed} failed, {processed} processed (parallel chunks).'
        )
        if blocked_n:
            end_meta['blocked'] = blocked_n
            end_msg += _blocked_note(blocked_n)
        if fatal_parts:
            end_msg += ' Errors: ' + '; '.join(fatal_parts[:5])
        if stalled_out:
            end_msg += (
                f' Stopped early: no progress moving listings off Pending for '
                f'{int(_stall_no_pending_timedelta().total_seconds() // 60)} minutes.'
            )
        if user_cancelled:
            end_msg += ' Stopped because you clicked Stop.'
            append_catalog_log(
                store.id,
                'Price checks stopped because you clicked Stop.',
                action_type='scrape_cancelled',
                metadata={'scope': 'store', 'parallel': True},
            )
        left_note, left_n = _pending_left_scrape_note(
            store, user_cancelled=bool(user_cancelled), vendor_id=vendor_id,
        )
        end_msg += left_note
        if left_n:
            end_meta['pending_left'] = left_n
        append_catalog_log(
            store.id,
            end_msg,
            action_type='scrape_end',
            metadata=end_meta,
        )
        sears_push = _bulk_push_sears_after_scrape_if_needed(store)
        if isinstance(sears_push, dict) and sears_push.get('push_ok'):
            append_catalog_log(
                store.id,
                f'Sears bulk marketplace push: {sears_push.get("push_ok")} listing(s) synced, '
                f'{sears_push.get("push_fail", 0)} failed.',
                action_type='marketplace_push',
                metadata=sears_push,
            )
        continued = False
        # The totals cover every batch. One batch that crashed (a dropped DB
        # connection, say) left its rows Pending; if the run as a whole moved
        # listings, the next pass picks them up. A run that moved nothing stops.
        moved_any = (succeeded or 0) > 0 or (failed or 0) > 0
        if (
            _queue_scrape_continuation(
                store,
                left_n=left_n,
                user_cancelled=bool(user_cancelled),
                fatal=None if moved_any else fatal_parts,
                succeeded=succeeded,
                failed=failed,
                vendor_id=vendor_id,
            )
        ):
            continued = True
        return {
            'store_id': str(store_id),
            'scope': 'store',
            'rows_processed': processed,
            'rows_succeeded': succeeded,
            'failed': failed,
            'error_summary': error_summary or ('; '.join(fatal_parts) if fatal_parts else None),
            'stalled': stalled_out,
            'continued': continued,
        }
    finally:
        if not locals().get('continued'):
            # Only this run's row: other vendors' scrapes may still be running.
            clear_celery_scrape_state(
                str(store_id), root_task_id=root_task_id or None, vendor_id=vendor_id or '',
            )


@shared_task(bind=True, max_retries=3)
def catalog_scrape_task(self, upload_id: str):
    """Celery wrapper for run_catalog_scrape."""
    from catalog.celery_scrape_state import clear_celery_scrape_state
    from catalog.models import CatalogUpload

    store_id = None
    try:
        store_id = str(CatalogUpload.objects.values_list('store_id', flat=True).get(id=upload_id))
    except Exception:
        pass
    # Progress UI: flip to "running" as soon as a worker executes this task (before chord/chunks).
    # Upload scrapes use the store's every-vendor slot.
    mark_celery_scrape_worker_started(store_id, getattr(self.request, 'id', None) or None)
    try:
        out = run_catalog_scrape(upload_id, parallel=True)
    except Exception:
        clear_celery_scrape_state(store_id, vendor_id='')
        raise
    if isinstance(out, dict) and out.get('status') == 'running' and (
        out.get('parallel') or out.get('continued')
    ):
        return out
    clear_celery_scrape_state(store_id, vendor_id='')
    return out


@shared_task(bind=True, max_retries=3)
def catalog_scrape_store_task(self, store_id: str, vendor_id: str | None = None):
    """Celery: scrape active listings for a store (no marketplace push).

    ``vendor_id`` limits the run to one vendor. Scheduled updates omit it.
    """
    from catalog.celery_scrape_state import clear_celery_scrape_state

    # Every caller enqueues this task with task_id == the state row's run id.
    # A copy redelivered after the watchdog started a newer run must neither
    # join that run nor clear it.
    own_root = getattr(self.request, 'id', None) or None
    if _scrape_run_replaced(store_id, own_root):
        return {'skipped': True, 'reason': 'run_replaced', 'store_id': str(store_id)}

    def _clear_if_still_ours():
        if not _scrape_run_replaced(store_id, own_root):
            clear_celery_scrape_state(store_id, root_task_id=own_root, vendor_id=vendor_id or '')

    mark_celery_scrape_worker_started(str(store_id), own_root)
    try:
        out = run_store_wide_catalog_scrape(store_id, parallel=True, vendor_id=vendor_id or None)
    except Exception:
        _clear_if_still_ours()
        raise
    if isinstance(out, dict) and out.get('status') == 'running' and (
        out.get('parallel') or out.get('continued')
    ):
        return out
    _clear_if_still_ours()
    return out


def _scrape_watchdog_idle_timedelta() -> timedelta:
    """Quiet time after which a running store scrape counts as dead.

    Always longer than the per-batch stall window so a slow but healthy
    batch is never restarted underneath itself.
    """
    try:
        m = int(getattr(settings, 'CATALOG_SCRAPE_WATCHDOG_MINUTES', 45) or 45)
    except (TypeError, ValueError):
        m = 45
    stall_m = int(_stall_no_pending_timedelta().total_seconds() // 60)
    m = max(m, stall_m + 10, 15)
    return timedelta(minutes=min(m, 24 * 60))


def revive_stalled_store_scrape(state, *, now=None) -> dict:
    """Restart one store-wide scrape whose workers have gone quiet.

    A worker restart (deploy, crash, out of memory) loses the batch it was
    running, and with late acks Redis does not hand that batch out again for
    up to ``CELERY_VISIBILITY_TIMEOUT`` (48 h). Its lane never sends the next
    batch, so the banner kept saying "running" while nothing moved. This
    starts a fresh run for the listings still Pending. Batches of the old run
    see the new run id and exit without touching it.
    """
    from catalog.activity_log import append_catalog_log
    from catalog.celery_scrape_state import clear_celery_scrape_state
    from catalog.scrape_progress import invalidate_scrape_progress_cache

    now = now or timezone.now()
    idle = _scrape_watchdog_idle_timedelta()
    store_id = str(state.store_id)
    old_root = state.root_task_id or ''
    last_alive = max(
        t for t in (state.last_heartbeat_at, state.first_worker_started_at, state.enqueued_at) if t
    )
    if now - last_alive < idle:
        return {'store_id': store_id, 'action': 'alive'}

    store = state.store
    vendor_id = state.scrape_vendor_id or None
    left_n = _count_scrapeable_pending_mappings(store, vendor_id=vendor_id)
    quiet_min = int((now - last_alive).total_seconds() // 60)

    if left_n <= 0:
        deleted, _ = StoreCatalogCeleryScrapeState.objects.filter(
            store_id=store_id, root_task_id=old_root, cancel_requested=False,
        ).delete()
        if not deleted:
            return {'store_id': store_id, 'action': 'changed'}
        invalidate_scrape_progress_cache(store_id)
        append_catalog_log(
            store_id,
            f'Vendor scrape had no activity for {quiet_min} minutes and no Pending '
            f'listings are left, so it was marked finished.',
            action_type='scrape_end',
            metadata={'scope': 'store', 'watchdog': True, 'previous_task_id': old_root},
        )
        return {'store_id': store_id, 'action': 'cleared'}

    new_root = str(uuid.uuid4())
    # Claim the row only if nobody touched it since we read it (Stop, a new
    # Start Scraping, or another watchdog tick).
    claimed = StoreCatalogCeleryScrapeState.objects.filter(
        store_id=store_id, root_task_id=old_root, cancel_requested=False,
    ).update(
        root_task_id=new_root,
        first_worker_started_at=now,
        last_heartbeat_at=None,
    )
    if not claimed:
        return {'store_id': store_id, 'action': 'changed'}
    invalidate_scrape_progress_cache(store_id)
    task_args = [store_id]
    if vendor_id:
        task_args.append(str(vendor_id))
    try:
        catalog_scrape_store_task.apply_async(args=task_args, task_id=new_root)
    except Exception:
        logger.exception('Watchdog could not restart vendor scrape for store %s', store_id)
        clear_celery_scrape_state(store_id, root_task_id=new_root)
        return {'store_id': store_id, 'action': 'enqueue_failed'}
    logger.warning(
        'Scrape watchdog: store %s quiet for %s min; restarted as %s (%s Pending).',
        store_id, quiet_min, new_root, left_n,
    )
    append_catalog_log(
        store_id,
        f'Vendor scrape had no activity for {quiet_min} minutes (a scraper worker was '
        f'restarted or got stuck). Restarted it automatically for {left_n} remaining '
        f'Pending listing(s).',
        action_type='scrape_auto_resume',
        metadata={
            'scope': 'store',
            'watchdog': True,
            'pending_left': left_n,
            'previous_task_id': old_root,
            'vendor_id': vendor_id,
        },
    )
    return {'store_id': store_id, 'action': 'restarted', 'pending_left': left_n}


@shared_task(ignore_result=True)
def catalog_scrape_watchdog():
    """Beat: restart store-wide scrapes whose workers stopped without finishing.

    Also ends stopped scrapes whose workers have gone quiet. The Catalog page does
    that while someone has it open; without this a Stop on a store nobody is
    watching left the scrape listed as running for hours.
    """
    from django.db.models.functions import Coalesce, Greatest

    from .celery_scrape_state import heal_stale_celery_scrape_state

    stopping = StoreCatalogCeleryScrapeState.objects.filter(
        cancel_requested=True,
    ).values_list('store_id', flat=True)
    for stopped_store_id in list(stopping):
        try:
            heal_stale_celery_scrape_state(str(stopped_store_id))
        except Exception:
            logger.exception('Could not end the stopped scrape for store %s', stopped_store_id)

    now = timezone.now()
    cutoff = now - _scrape_watchdog_idle_timedelta()
    states = (
        StoreCatalogCeleryScrapeState.objects
        .filter(
            scope=StoreCatalogCeleryScrapeState.Scope.STORE,
            cancel_requested=False,
        )
        .annotate(
            last_alive=Greatest(
                Coalesce('last_heartbeat_at', 'enqueued_at'),
                Coalesce('first_worker_started_at', 'enqueued_at'),
            ),
        )
        .filter(last_alive__lt=cutoff)
        .select_related('store')
    )
    results = []
    for state in states:
        try:
            results.append(revive_stalled_store_scrape(state, now=now))
        except Exception:
            logger.exception('Scrape watchdog failed for store %s', state.store_id)
    return results


def _finalize_vevor_scrape_job(
    job_id: str | None,
    store_id: str | None,
    *,
    status: str = 'done',
    stats: dict | None = None,
) -> None:
    """Update the tracking ``HebScrapeJob`` row and bust progress cache."""
    if not job_id:
        return
    try:
        from catalog.models import HebScrapeJob
        from catalog.scrape_progress import invalidate_scrape_progress_cache

        job = HebScrapeJob.objects.filter(id=job_id).first()
        if not job:
            return
        terminal = {
            'done': HebScrapeJob.Status.DONE,
            'failed': HebScrapeJob.Status.FAILED,
        }.get(status, HebScrapeJob.Status.DONE)
        if job.status in (terminal, HebScrapeJob.Status.CANCELLED):
            if stats is not None and job.status == HebScrapeJob.Status.CANCELLED:
                job.stats = stats
                job.save(update_fields=['stats'])
                if store_id:
                    invalidate_scrape_progress_cache(str(store_id))
            return
        job.status = terminal
        job.completed_at = timezone.now()
        if stats is not None:
            job.stats = stats
        job.save(update_fields=['status', 'completed_at', 'stats'])
        if store_id:
            invalidate_scrape_progress_cache(str(store_id))
    except Exception:
        logger.exception('Failed to finalize VevorAU job %s', job_id)


_FEED_INGEST_BATCH = 1000


def _feed_job_cancelled(job_id) -> bool:
    if not job_id:
        return False
    from catalog.models import HebScrapeJob

    return HebScrapeJob.objects.filter(
        id=job_id, status=HebScrapeJob.Status.CANCELLED,
    ).exists()


def _set_feed_job_progress(job_id, store_id, **stats) -> None:
    """Store live counts on the running feed job so the vendor strip moves per batch."""
    if not job_id:
        return
    from catalog.models import HebScrapeJob
    from catalog.scrape_progress import invalidate_scrape_progress_cache

    HebScrapeJob.objects.filter(
        id=job_id,
        status__in=[HebScrapeJob.Status.PENDING, HebScrapeJob.Status.CLAIMED],
    ).update(stats=stats)
    invalidate_scrape_progress_cache(str(store_id))


def _feed_identity(pm) -> dict:
    product = pm.product
    return {
        'vendor_id': (getattr(product, 'inventory_vendor_id', None) or '').strip(),
        'sku': (product.vendor_sku or '').strip(),
        'variant_key': (getattr(pm, 'marketplace_child_sku', None) or '').strip(),
        'product_key': (getattr(pm, 'marketplace_parent_sku', None) or '').strip(),
        'vendor_url': (getattr(product, 'vendor_url', None) or '').strip(),
    }


def _vevor_feed_entry(lookups: dict, **identity):
    from scrapers.vevor_au_ingest import lookup_vevor_price_stock

    return lookup_vevor_price_stock(
        lookups.get('lookup') or {},
        lookups.get('lookup_compact') or {},
        lookups.get('lookup_by_url') or {},
        **identity,
    )


def _costway_feed_entry(lookups: dict, **identity):
    from scrapers.costway_au_ingest import lookup_costway_price_stock

    return lookup_costway_price_stock(
        lookups.get('lookup') or {},
        lookups.get('lookup_compact') or {},
        lookups.get('lookup_by_url') or {},
        **identity,
    )


def _run_pending_feed_ingest(
    *,
    kind: str,
    label: str,
    store_id: str,
    job_id: str | None,
    vendor_ids: list,
    load_lookups,
    find_entry,
    miss_message: str,
) -> dict:
    """Apply one vendor file to this store's Pending rows (Inventory management rules).

    Scraped / Synced / Failed rows wait for Reset status. Hits become Scraped,
    misses become Failed with stock 0. Rows are saved in large batches and
    nothing is pushed to the marketplace here: Manual sync and the schedule do that.
    """
    from sync.tasks import (
        _apply_inventory,
        _apply_pricing,
        _build_store_vendor_pricing_inventory_caches,
        _get_inventory_for_vendor_from_cache,
        _get_pricing_for_vendor_from_cache,
    )
    from vendor.models import VendorPrice

    user_triggered = bool(job_id)
    pm_list = list(
        ProductMapping.objects.filter(
            store_id=store_id,
            is_active=True,
            sync_status='pending',
            product__vendor_id__in=vendor_ids,
        ).select_related('product', 'product__vendor', 'store')
    )
    if not pm_list:
        result = {
            'status': 'skipped',
            'reason': f'no_pending_{kind}',
            'updated': 0,
            'store_id': str(store_id),
            'job_id': str(job_id) if job_id else None,
        }
        _finalize_vevor_scrape_job(
            job_id, store_id,
            stats={
                'received': 0, 'matched': 0, 'applied': 0,
                'total': 0, 'processed': 0, 'scraped': 0, 'failed': 0, 'phase': 'done',
            },
        )
        logger.info('%s ingest skipped: %s', label, result)
        return result

    total = len(pm_list)
    _set_feed_job_progress(
        job_id, store_id, phase='downloading', total=total, processed=0, scraped=0, failed=0,
    )
    try:
        lookups = load_lookups() or {}
    except Exception as e:
        from scrapers.feed_format import FeedFormatError

        format_changed = isinstance(e, FeedFormatError)
        if format_changed:
            # Rows stay Pending with their last good price and stock; Pending rows are never pushed.
            logger.error('%s for store %s', e, store_id)
            from catalog.activity_log import append_catalog_log

            append_catalog_log(
                store_id, str(e), action_type='feed_format_error',
                metadata={'vendor': kind, 'pending_rows': total},
            )
        else:
            logger.exception('%s feed download/parse failed: %s', label, e)
        _finalize_vevor_scrape_job(
            job_id, store_id, status='failed',
            stats={
                'error': str(e)[:500], 'total': total,
                'processed': 0, 'scraped': 0, 'failed': 0, 'phase': 'failed',
            },
        )
        return {
            'status': 'format_changed' if format_changed else 'failed',
            'error': str(e), 'updated': 0,
        }

    lookup = lookups.get('lookup') or {}
    pos_rows = int(lookups.get('feed_rows') or 0)
    if not lookup:
        _finalize_vevor_scrape_job(
            job_id, store_id,
            stats={
                'received': pos_rows, 'matched': 0, 'applied': 0,
                'total': total, 'processed': 0, 'scraped': 0, 'failed': 0, 'phase': 'done',
            },
        )
        return {'status': 'empty_feed', 'feed_rows': pos_rows, 'updated': 0}

    store = pm_list[0].store
    price_by_vid, price_fb, inv_by_vid, inv_fb = _build_store_vendor_pricing_inventory_caches(store)

    now = timezone.now()
    matched = missing = updated_rows = 0
    pm_batch: list[ProductMapping] = []
    vp_batch: list[VendorPrice] = []
    pm_fields = (
        'store_price', 'store_stock', 'sync_status',
        'failed_sync_count', 'last_scrape_time', 'scrape_error',
    )

    def _progress(phase: str = 'applying') -> None:
        _set_feed_job_progress(
            job_id, store_id,
            phase=phase,
            received=pos_rows,
            total=total,
            processed=matched + missing,
            scraped=matched,
            failed=missing,
        )

    def _flush() -> None:
        nonlocal updated_rows
        if vp_batch:
            VendorPrice.objects.bulk_create(vp_batch, batch_size=_FEED_INGEST_BATCH)
            vp_batch.clear()
        if pm_batch:
            ProductMapping.objects.bulk_update(pm_batch, pm_fields, batch_size=_FEED_INGEST_BATCH)
            updated_rows += len(pm_batch)
            pm_batch.clear()
        _progress()

    def _miss(pm, code: str, message: str) -> None:
        nonlocal missing
        missing += 1
        pm.store_stock = 0
        pm.failed_sync_count = (pm.failed_sync_count or 0) + 1
        pm.sync_status = 'needs_attention' if pm.failed_sync_count >= 3 else 'failed'
        reason = f'{code}: {str(message)[:240]}' if message else code
        pm.scrape_error = reason[:512]
        pm.last_scrape_time = now
        pm_batch.append(pm)

    _progress()
    cancelled = False
    for pm in pm_list:
        if len(pm_batch) >= _FEED_INGEST_BATCH:
            _flush()
            if _feed_job_cancelled(job_id):
                cancelled = True
                break
        product = pm.product
        if not product:
            continue
        identity = _feed_identity(pm)
        entry = find_entry(lookups, **identity)
        if not entry:
            if not identity['sku'] and not identity['vendor_url'] and not identity['variant_key']:
                _miss(pm, f'{kind}_feed_sku_missing', 'Missing vendor SKU')
            else:
                _miss(pm, f'{kind}_feed_sku_missing', miss_message)
            continue
        try:
            price = Decimal(str(entry['Posted Price'] or 0))
            stock_val = int(entry.get('Posted Inventory') or 0)
        except Exception as parse_err:
            _miss(pm, f'{kind}_feed_row_invalid', str(parse_err)[:240])
            continue
        if kind == 'costway' and price <= 0:
            _miss(pm, f'{kind}_feed_price_missing', 'No price in Costway AU CSV feed')
            continue
        try:
            pricing = _get_pricing_for_vendor_from_cache(product.vendor_id, price_by_vid, price_fb)
            inventory = _get_inventory_for_vendor_from_cache(product.vendor_id, inv_by_vid, inv_fb)
            new_price = _apply_pricing(
                price,
                pricing,
                pack_qty=getattr(pm, 'pack_qty', None),
                prep_fees=getattr(pm, 'prep_fees', None),
                shipping_fees=getattr(pm, 'shipping_fees', None),
            )
            if new_price is None:
                new_price = price
            from catalog.temporary_ofs import clamp_mapping_stock
            new_stock = clamp_mapping_stock(pm, _apply_inventory(stock_val, inventory))
        except Exception as apply_err:
            logger.exception(
                '%s apply failed for SKU %s (store=%s): %s',
                label, product.vendor_sku, pm.store_id, apply_err,
            )
            _miss(pm, f'{kind}_feed_apply_error', str(apply_err)[:240])
            continue
        matched += 1
        vp_batch.append(VendorPrice(product=product, price=price, stock=stock_val))
        pm.store_price = new_price
        pm.store_stock = new_stock
        pm.sync_status = 'scraped'
        pm.failed_sync_count = 0
        pm.last_scrape_time = now
        pm.scrape_error = None
        pm_batch.append(pm)
    _flush()

    _finalize_vevor_scrape_job(
        job_id, store_id,
        stats={
            'received': pos_rows,
            'matched': matched,
            'applied': updated_rows,
            'total': total,
            'processed': matched + missing,
            'scraped': matched,
            'failed': missing,
            'phase': 'cancelled' if cancelled else 'done',
        },
    )
    result = {
        'status': 'ok',
        'feed_rows': pos_rows,
        'feed_unique_skus': len(lookup),
        'matched': matched,
        'missing': missing,
        'updated': updated_rows,
        'cancelled': cancelled,
        'store_id': str(store_id),
        'job_id': str(job_id) if job_id else None,
        'user_triggered': user_triggered,
        'listing_count': total,
    }
    logger.info('%s ingest summary: %s', label, result)
    return result


def run_vevor_au_ingest(store_id: str | None = None, *, job_id: str | None = None) -> dict:
    """Apply the Vevor AU XLSX feed to this store's Pending Vevor rows.

    Same rules as Inventory management Start Scraping: one feed download,
    match by Product link / Vendor ID / SKU, batched saves. ``store_id`` is
    required (multi-tenant). ``job_id`` is the Start Scraping job that carries
    live counts for the vendor strip.
    """
    from scrapers.vevor_au_ingest import load_vevor_feed_lookups

    vendor_ids = list(
        Vendor.objects.filter(code__iregex=r'^vevor(au|_au|-au)?$')
        .values_list('id', flat=True)
    )
    if not vendor_ids:
        return {'status': 'no_vendor', 'message': 'Vevor vendor not seeded.', 'updated': 0}

    if not store_id:
        logger.warning('run_vevor_au_ingest: store_id missing; refusing global apply (multi-tenant).')
        return {'status': 'skipped', 'message': 'store_id is required', 'updated': 0}

    return _run_pending_feed_ingest(
        kind='vevor',
        label='Vevor AU',
        store_id=store_id,
        job_id=job_id,
        vendor_ids=vendor_ids,
        load_lookups=load_vevor_feed_lookups,
        find_entry=_vevor_feed_entry,
        miss_message='SKU not in Vevor AU XLSX feed',
    )

@shared_task(bind=True, max_retries=3, name='catalog.run_vevor_au_ingest')
def vevor_au_ingest_task(self, store_id: str | None = None, job_id: str | None = None):
    """Celery entrypoint for the Vevor AU XLSX feed refresh."""
    return run_vevor_au_ingest(store_id=store_id, job_id=job_id)


def run_costway_au_ingest(store_id: str | None = None, *, job_id: str | None = None) -> dict:
    """Refresh VendorPrice rows for Costway AU from the dropship CSV.

    The CSV is AU-IP only. This function must execute on the AU feed worker
    (``catalog.run_costway_au_ingest`` → ``feed-au``). Do not call it inline
    from the main ``sync`` / ``light`` workers.

    Same rules as Inventory management Start Scraping: only Pending rows run
    (Reset status re-queues the rest). ``store_id`` is required (multi-tenant).

    Matches use the Vendor ID first, including the ID inside a Kogan
    ``COW-{item}-{vendorId}-New`` SKU. The product URL is used only when
    that Vendor ID is not in the feed. Misses are bulk-updated
    with the successes. This pass does not push stock to the marketplace;
    Manual sync and the schedule do that.
    """
    from scrapers.costway_au_ingest import load_costway_feed_lookups

    vendor_ids = list(
        Vendor.objects.filter(code__iregex=r'^costway(au|_au|-au)?$')
        .values_list('id', flat=True)
    )
    if not vendor_ids:
        return {'status': 'no_vendor', 'message': 'Costway vendor not seeded.', 'updated': 0}

    if not store_id:
        logger.warning(
            'run_costway_au_ingest: store_id missing; refusing global apply (multi-tenant).'
        )
        return {'status': 'skipped', 'message': 'store_id is required', 'updated': 0}

    return _run_pending_feed_ingest(
        kind='costway',
        label='Costway AU',
        store_id=store_id,
        job_id=job_id,
        vendor_ids=vendor_ids,
        load_lookups=load_costway_feed_lookups,
        find_entry=_costway_feed_entry,
        miss_message='SKU not in Costway AU CSV feed',
    )

@shared_task(bind=True, max_retries=3, name='catalog.run_costway_au_ingest')
def costway_au_ingest_task(self, store_id: str | None = None, job_id: str | None = None):
    """Celery entrypoint — must run on ``feed-au`` (AU-IP CSV, not the browser queue)."""
    return run_costway_au_ingest(store_id=store_id, job_id=job_id)


def invoke_costway_au_ingest(store_id: str, *, job_id: str | None = None) -> dict:
    """Run Costway CSV ingest on the AU ``feed-au`` worker and wait for Price/QTY to land.

    Scheduled ``run_store_update`` lives on the main ``sync`` worker, which
    cannot download the geo-restricted CSV. Catalog Start Scraping uses
    ``costway_au_ingest_task.delay`` (async). This helper is the wait path.
    """
    from catalog.celery_routing import QUEUE_FEED_AU

    if getattr(settings, 'CELERY_TASK_ALWAYS_EAGER', False):
        return run_costway_au_ingest(store_id=store_id, job_id=job_id)

    timeout = int(getattr(settings, 'COSTWAY_AU_INGEST_WAIT_SEC', 600) or 600)
    timeout = max(30, min(timeout, 1800))
    async_result = costway_au_ingest_task.apply_async(
        kwargs={'store_id': str(store_id), 'job_id': job_id},
        queue=QUEUE_FEED_AU,
    )
    # Callers are Celery tasks (Scheduled Update runs on the sync worker). Inside a
    # worker a plain ``get()`` raises "Never call result.get() within a task!" at once,
    # so the run pushed while every Costway row was still Pending (0 sent) and the
    # feed landed later with no push. Waiting is safe: feed-au is a separate worker.
    return async_result.get(timeout=timeout, disable_sync_subtasks=False)


def run_v8_file_refresh(store_id: str, vendor_id, *, on_row=None) -> dict:
    """Apply the store's V8 file to its Pending V8 rows, without a scrape worker.

    Same rules as the V8 rows of a store-wide scrape (``_apply_v8_stock``). For V8's own
    run times, which do not wait for a browser scrape of the store's other vendors.
    """
    from stores.models import Store
    from stores.v8 import load_store_v8
    from sync.tasks import _build_store_vendor_pricing_inventory_caches

    store = Store.objects.select_related('marketplace').get(id=store_id)
    rows = list(
        ProductMapping.objects.filter(
            store=store, is_active=True, sync_status='pending', product__vendor_id=vendor_id,
        ).select_related('product', 'product__vendor').order_by('id')
    )
    if not rows:
        return {'status': 'skipped', 'reason': 'no_pending_v8', 'updated': 0, 'failed': 0}
    price_by_vid, _price_fb, inv_by_vid, inv_fb = _build_store_vendor_pricing_inventory_caches(store)
    v8_map, v8_vendor_pk = load_store_v8(store)
    now = timezone.now()
    failed = 0
    for pm in rows:
        if on_row is not None:
            on_row()
        if _apply_v8_stock(
            pm, pm.product, None,
            v8_map=v8_map, v8_vendor_pk=v8_vendor_pk,
            inv_by_vid=inv_by_vid, inv_fb=inv_fb, price_by_vid=price_by_vid,
            now=now, store=store,
        ):
            failed += 1
    return {'status': 'ok', 'updated': len(rows) - failed, 'failed': failed}


@shared_task(bind=True, max_retries=3)
def catalog_update_task(self, upload_id: str):
    """
    Push to Reverb API: update price/inventory for active mappings, end listings for Delete rows.
    Uses marketplace_id (listing ID) or SKU lookup; Reverb stores try Marketplace Parent SKU first.
    """
    from .models import ReverbUpdateLog
    from .stock_push_log import record_stock_push
    from store_adapters.reverb_adapter import ReverbAdapter, ReverbAPIError

    try:
        upload = CatalogUpload.objects.select_related('store', 'store__marketplace').get(id=upload_id)
    except CatalogUpload.DoesNotExist:
        return {'error': 'Upload not found', 'upload_id': upload_id}

    store = upload.store
    adapter = ReverbAdapter(store)

    # 1. End listings for Delete rows (soft-deleted mappings)
    for row in upload.rows.filter(
        action_raw__icontains='delete',
        product_mapping__isnull=False,
    ).select_related('product_mapping', 'product_mapping__product'):
        pm = row.product_mapping
        if not pm or pm.is_active:
            continue
        listing_id = pm.marketplace_id
        if not listing_id:
            for sku_candidate in listing_sku_lookup_order(pm, store):
                listing_id = adapter.lookup_listing_by_sku(sku_candidate)
                if listing_id:
                    break
        if not listing_id:
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.FAILED,
                error_message='No Reverb listing ID or SKU for end listing',
            )
            continue
        try:
            adapter.delete_product(listing_id)
            record_stock_push(pm, 0, source='listing_ended')
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.SUCCESS,
                pushed_stock=0,
            )
        except ReverbAPIError as e:
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.FAILED,
                http_status=e.status_code,
                error_message=str(e),
            )

    # 2. Update active mappings with price/stock
    rows_to_update = upload.rows.filter(
        product_mapping__isnull=False,
        product_mapping__is_active=True,
    ).exclude(
        action_raw__icontains='delete',
    ).select_related('product_mapping', 'product_mapping__product')
    succeeded, failed = 0, 0

    for row in rows_to_update:
        pm = row.product_mapping
        if pm.store_price is None or pm.sync_status not in ('scraped', 'synced'):
            continue
        listing_id = pm.marketplace_id
        if not listing_id:
            for sku_candidate in listing_sku_lookup_order(pm, store):
                listing_id = adapter.lookup_listing_by_sku(sku_candidate)
                if listing_id:
                    pm.marketplace_id = listing_id
                    if not pm.marketplace_child_sku:
                        pm.marketplace_child_sku = sku_candidate
                        pm.save(update_fields=['marketplace_id', 'marketplace_child_sku'])
                    else:
                        pm.save(update_fields=['marketplace_id'])
                    break
        if not listing_id:
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.FAILED,
                error_message='No Reverb listing ID or SKU',
            )
            failed += 1
            continue
        try:
            adapter.update_product(
                listing_id,
                price=float(pm.store_price),
                stock=pm.store_stock or 0,
            )
            now_ok = timezone.now()
            pm.sync_status = 'synced'
            pm.last_sync_time = now_ok
            pm.save(update_fields=['sync_status', 'last_sync_time'])
            record_stock_push(pm, pm.store_stock or 0, source='catalog_update', price=pm.store_price)
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.SUCCESS,
                pushed_price=pm.store_price,
                pushed_stock=pm.store_stock,
            )
            succeeded += 1
        except ReverbAPIError as e:
            ReverbUpdateLog.objects.create(
                product_mapping=pm,
                status=ReverbUpdateLog.Status.FAILED,
                http_status=e.status_code,
                error_message=str(e),
                retry_count=0,
            )
            failed += 1

    return {
        'upload_id': str(upload_id),
        'succeeded': succeeded,
        'failed': failed,
    }


@shared_task(ignore_result=True)
def resume_catalog_scrape_after_stop(
    store_id: str,
    scope: str | None = None,
    upload_id: str | None = None,
):
    """Re-queue server-side catalog scrape (Amazon/eBay) after Stop if Pending rows remain.

    Scheduled by ``CatalogScrapeCancelView`` with ``countdown=CATALOG_SCRAPE_RESUME_AFTER_STOP_SECONDS``.
    Does not enqueue desktop-runner jobs (HEB/Costco). Disabled when setting is 0.
    """
    try:
        sec = int(getattr(settings, 'CATALOG_SCRAPE_RESUME_AFTER_STOP_SECONDS', 0) or 0)
    except ValueError:
        sec = 0
    if sec <= 0:
        return {'skipped': True, 'reason': 'disabled'}

    from catalog.activity_log import append_catalog_log
    from catalog.celery_scrape_state import clear_celery_scrape_state, set_celery_scrape_state
    from stores.models import Store

    if StoreCatalogCeleryScrapeState.objects.filter(store_id=store_id).exists():
        return {'skipped': True, 'reason': 'scrape_already_active'}

    try:
        store = Store.objects.get(id=store_id)
    except Store.DoesNotExist:
        return {'skipped': True, 'reason': 'no_store'}

    scope_norm = (scope or StoreCatalogCeleryScrapeState.Scope.STORE).strip().lower()

    if scope_norm == StoreCatalogCeleryScrapeState.Scope.UPLOAD and upload_id:
        upload = CatalogUpload.objects.filter(id=upload_id, store_id=store_id).first()
        if not upload:
            return {'skipped': True, 'reason': 'upload_missing'}
        has_pending = upload.rows.filter(
            product_mapping__isnull=False,
            product_mapping__is_active=True,
            product_mapping__sync_status='pending',
        ).exists()
        if not has_pending:
            return {'skipped': True, 'reason': 'no_pending_rows'}

        celery_task_id = str(uuid.uuid4())
        with transaction.atomic():
            set_celery_scrape_state(
                store,
                task_id=celery_task_id,
                scope=StoreCatalogCeleryScrapeState.Scope.UPLOAD,
                upload=upload,
            )
            mark_celery_scrape_worker_started(str(store_id), celery_task_id)
        try:
            catalog_scrape_task.apply_async(args=[str(upload_id)], task_id=celery_task_id)
        except Exception:
            clear_celery_scrape_state(str(store_id), root_task_id=celery_task_id)
            raise

        append_catalog_log(
            store.id,
            'Vendor scrape re-started automatically after a stop (remaining Pending rows).',
            action_type='scrape_auto_resume',
            metadata={'upload_id': str(upload_id), 'scope': 'upload'},
        )
        return {'queued': True, 'scope': 'upload', 'upload_id': str(upload_id)}

    has_pending = ProductMapping.objects.filter(
        store_id=store_id,
        is_active=True,
        sync_status='pending',
    ).exists()
    if not has_pending:
        return {'skipped': True, 'reason': 'no_pending_rows'}

    celery_task_id = str(uuid.uuid4())
    with transaction.atomic():
        set_celery_scrape_state(
            store,
            task_id=celery_task_id,
            scope=StoreCatalogCeleryScrapeState.Scope.STORE,
            upload=None,
        )
        mark_celery_scrape_worker_started(str(store_id), celery_task_id)
    try:
        catalog_scrape_store_task.apply_async(args=[str(store_id)], task_id=celery_task_id)
    except Exception:
        clear_celery_scrape_state(str(store_id), root_task_id=celery_task_id)
        raise

    append_catalog_log(
        store.id,
        'Vendor scrape re-started automatically after a stop (remaining Pending rows).',
        action_type='scrape_auto_resume',
        metadata={'scope': 'store'},
    )
    return {'queued': True, 'scope': 'store'}
