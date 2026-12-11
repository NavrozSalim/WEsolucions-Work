"""Ingest API for off-server scrapers (e.g. desktop HEB runner).

Authentication: ``Authorization: Bearer <token>`` (see ``catalog.IngestToken``).

POST /api/v1/ingest/heb/   body = {"items": [ {url, price, stock, title, scraped_at?, error_code?, error_message?}, ... ]}

The endpoint mirrors what ``run_catalog_scrape`` does per product: creates a
``VendorPrice`` history row, applies per-store pricing / inventory rules, then
updates ``ProductMapping.store_price`` / ``store_stock`` / ``last_scrape_time``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.models import HebScrapeJob, IngestToken, ProductMapping
from core.throttles import IngestRateThrottle
from listings.desktop_ingest import apply_runner_result_to_listings
from products.models import Product
from vendor.models import Vendor, VendorPrice


logger = logging.getLogger(__name__)


MAX_BATCH_ITEMS = 500


# --------------------------------------------------------------------------- #
# Vendor registry                                                              #
# --------------------------------------------------------------------------- #
# Every desktop-runner vendor is declared here. The generic ingest views read
# from this map so adding a new vendor (e.g. walmart-desktop) is just a new
# entry + one bearer-token scope + one desktop folder.
#
# Fields:
#   scope            : IngestToken.scopes value required for this vendor
#   vendor_db_codes  : Vendor.code values that count as "this vendor" in the DB
#                      (supports prefix variants like 'heb_west' via startswith)
#   url_host_contains: URLs must contain this substring to be accepted (prevents
#                      uploading HEB data to the Costco endpoint by accident)
#   label            : human-readable name, used in log messages/UI
#
# Existing HebScrapeJob rows have vendor_code='heb' via migration default.
SUPPORTED_VENDORS: dict[str, dict[str, Any]] = {
    'heb': {
        'scope': 'heb',
        'vendor_db_codes': ['heb', 'hebus'],
        'vendor_db_code_prefix': 'heb_',
        'url_host_contains': 'heb.com',
        'label': 'HEB',
        'runner': 'desktop',
    },
    'costco': {
        'scope': 'costco',
        'vendor_db_codes': ['costcoau', 'costco'],
        'vendor_db_code_prefix': 'costco_',
        'url_host_contains': 'costco.',
        'label': 'CostcoAU',
        'runner': 'desktop',
    },
    'vevor': {
        # Vevor AU is refreshed by a server-side Celery task from a public S3
        # XLSX feed (see ``catalog.tasks.run_vevor_au_ingest``). There is no
        # desktop runner and no inbound ingest endpoint for it — the scope /
        # url_host_contains values are kept only so shared helpers still work.
        'scope': 'vevor',
        'vendor_db_codes': ['vevorau', 'vevor'],
        'vendor_db_code_prefix': 'vevor_',
        'url_host_contains': 'vevor.com.au',
        'label': 'VevorAU',
        'runner': 'server',
    },
    'costway': {
        # Costway AU dropship CSV is AU-IP only. Celery task
        # ``catalog.run_costway_au_ingest`` is routed to ``feed-au``.
        'scope': 'costway',
        'vendor_db_codes': ['costwayau', 'costway'],
        'vendor_db_code_prefix': 'costway',
        'url_host_contains': 'costway.com',
        'label': 'CostwayAU',
        'runner': 'server',
    },
}


def _vendor_cfg(vendor: str) -> dict[str, Any]:
    """Return the registry entry for ``vendor`` or raise a 404-style error.

    Raised errors bubble up as HTTP 404 via the views' ``AllowAny`` setup —
    safer than 500 for an unknown path slug.
    """
    cfg = SUPPORTED_VENDORS.get((vendor or '').strip().lower())
    if not cfg:
        raise Http404(f'Unknown ingest vendor "{vendor}".')
    return cfg


def _vendor_db_ids(vendor: str) -> list:
    """Resolve ``vendor`` to a list of ``Vendor.id`` values usable in queries."""
    cfg = _vendor_cfg(vendor)
    codes = list(cfg.get('vendor_db_codes') or [])
    prefix = cfg.get('vendor_db_code_prefix')
    q = Q(code__in=codes) if codes else Q()
    if prefix:
        q = q | Q(code__istartswith=prefix)
    return list(Vendor.objects.filter(q).values_list('id', flat=True))


def _hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def _client_ip(request) -> str | None:
    xff = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if xff:
        return xff.split(',')[0].strip() or None
    return request.META.get('REMOTE_ADDR') or None


def _authenticate(request, required_scope: str) -> IngestToken:
    header = request.META.get('HTTP_AUTHORIZATION', '') or ''
    if not header.lower().startswith('bearer '):
        raise AuthenticationFailed('Missing Bearer token.')
    raw = header.split(' ', 1)[1].strip()
    if not raw:
        raise AuthenticationFailed('Empty bearer token.')

    token_hash = _hash_token(raw)
    try:
        tok = IngestToken.objects.get(token_hash=token_hash)
    except IngestToken.DoesNotExist:
        raise AuthenticationFailed('Invalid token.')

    if not tok.is_active:
        raise AuthenticationFailed('Token disabled.')

    scopes = tok.scopes or []
    if required_scope not in scopes:
        raise PermissionDenied(f'Token does not have scope "{required_scope}".')

    try:
        tok.last_used_at = timezone.now()
        tok.last_used_ip = _client_ip(request)
        tok.last_used_count = (tok.last_used_count or 0) + 1
        tok.save(update_fields=['last_used_at', 'last_used_ip', 'last_used_count'])
    except Exception:
        logger.debug('Failed to update IngestToken usage stats', exc_info=True)

    return tok


_PRICE_NUM_RE = re.compile(r'(\d+(?:\.\d+)?)')


def _coerce_price(value: Any) -> Decimal | None:
    """Tolerant price parser.

    Accepts numbers (``11.99``), clean strings (``"11.99"``) and dirty
    strings produced by the desktop scraper such as ``"$11.99 each"``,
    ``"$4 generics"`` or ``"$2.50 / each"``. Returns ``None`` when no
    numeric portion is present.
    """
    if value is None or value == '':
        return None
    if isinstance(value, (int, float, Decimal)):
        try:
            d = Decimal(str(value))
        except Exception:
            return None
    else:
        s = str(value).replace(',', '').strip()
        if not s or s.upper() in ('N/A', 'NONE', 'NULL', 'NAN'):
            return None
        try:
            d = Decimal(s)
        except Exception:
            m = _PRICE_NUM_RE.search(s)
            if not m:
                return None
            try:
                d = Decimal(m.group(1))
            except Exception:
                return None
    if d < 0:
        return None
    return d


def _coerce_stock(value: Any) -> int | None:
    if value in (None, ''):
        return None
    try:
        s = int(float(value))
    except Exception:
        return None
    if s < 0:
        return 0
    return s


def _apply_to_mappings(
    product: Product,
    vendor_price: Decimal,
    vendor_stock: int,
    title: str | None,
    *,
    restrict_to_user_id: int | None = None,
):
    """Mirror per-row logic from ``catalog.tasks.run_catalog_scrape`` for a single product.

    ``restrict_to_user_id`` (ingest token owner): only update ``ProductMapping`` rows for
    stores owned by that user, so a shared ``Product`` row never writes into another tenant.
    When ``None``, legacy behavior updates all active mappings for the product (avoid for new tokens).
    """
    from sync.tasks import (
        _apply_pricing,
        _apply_inventory,
        _get_pricing_for_vendor,
        _get_inventory_for_vendor,
        _has_fixed_tier,
        _missing_fixed_inputs,
    )
    from stores.pricing_tiers import resolve_margin_tier_for_raw_cost

    qs = (
        ProductMapping.objects.select_related('store', 'store__marketplace')
        .filter(product=product, is_active=True)
    )
    if restrict_to_user_id is not None:
        qs = qs.filter(store__user_id=restrict_to_user_id)
    mappings = list(qs)
    if not mappings:
        return 0

    now = timezone.now()
    applied = 0
    for pm in mappings:
        store = pm.store
        try:
            pricing = _get_pricing_for_vendor(store, product.vendor_id)
            inventory = _get_inventory_for_vendor(store, product.vendor_id)

            if vendor_price is not None and _has_fixed_tier(pricing):
                tier_now = resolve_margin_tier_for_raw_cost(pricing, vendor_price)
                if tier_now is not None and getattr(tier_now, 'margin_type', '') == 'fixed':
                    missing_inputs = _missing_fixed_inputs(pm)
                    if missing_inputs:
                        from catalog.scrape_failure import fail_product_mapping

                        fail_product_mapping(
                            pm,
                            'missing_fixed_inputs',
                            f'Fixed pricing requires {", ".join(missing_inputs)} on the catalog row.',
                            store=store,
                        )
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

            pm.store_price = new_price
            pm.store_stock = new_stock
            pm.sync_status = 'scraped'
            pm.failed_sync_count = 0
            pm.last_scrape_time = now
            save_fields = [
                'store_price', 'store_stock', 'sync_status',
                'failed_sync_count', 'last_scrape_time',
            ]
            if title:
                pm.title = title[:500]
                save_fields.append('title')
            pm.save(update_fields=save_fields)
            applied += 1
        except Exception as exc:
            logger.exception(
                'Ingest apply failed for product %s store %s',
                product.vendor_sku, store.id,
            )
            from catalog.scrape_failure import fail_product_mapping

            fail_product_mapping(pm, 'ingest_apply_error', str(exc), store=store)
    return applied


class VendorIngestView(APIView):
    """Accept a batch of scrape results from a desktop runner for any vendor.

    Route: ``POST /api/v1/ingest/<vendor>/``  where ``<vendor>`` is a key in
    ``SUPPORTED_VENDORS`` (e.g. ``heb``, ``costco``).

    The logic is identical across vendors — only the token scope, the DB
    vendor filter, and the URL host check differ.
    """

    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, vendor=None, *args, **kwargs):
        cfg = _vendor_cfg(vendor)
        tok = _authenticate(request, required_scope=cfg['scope'])

        payload = request.data if isinstance(request.data, dict) else {}
        items = payload.get('items')
        if not isinstance(items, list) or not items:
            return Response(
                {'error': 'Body must be {"items": [...]} with at least one row.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(items) > MAX_BATCH_ITEMS:
            return Response(
                {'error': f'Batch too large (max {MAX_BATCH_ITEMS}).'},
                status=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            )

        vendor_ids = _vendor_db_ids(vendor)
        if not vendor_ids:
            return Response(
                {'error': f"No {cfg['label']} vendor seeded in this environment."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        url_must_contain = cfg['url_host_contains'].lower()

        results = []
        stats = {'received': len(items), 'matched': 0, 'applied': 0, 'skipped': 0, 'errors': 0}

        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                results.append({'index': idx, 'status': 'error', 'reason': 'not an object'})
                stats['errors'] += 1
                continue

            url = (item.get('url') or '').strip()
            if not url:
                results.append({'index': idx, 'status': 'error', 'reason': 'missing url'})
                stats['errors'] += 1
                continue
            if url_must_contain not in url.lower():
                results.append({
                    'index': idx,
                    'status': 'error',
                    'reason': f"not a {cfg['label']} url",
                })
                stats['errors'] += 1
                continue

            price = _coerce_price(item.get('price'))
            stock = _coerce_stock(item.get('stock'))
            if stock is None:
                stock = _coerce_stock(item.get('inventory'))
            title = (item.get('title') or '').strip() or None
            error_code = (item.get('error_code') or '').strip() or None

            if price is None and error_code is None:
                results.append({'index': idx, 'status': 'skipped', 'url': url, 'reason': 'no price and no error_code'})
                stats['skipped'] += 1
                continue

            product_filter = {'vendor_id__in': vendor_ids, 'vendor_url': url}
            if tok.created_by_id:
                product_filter['owner_id'] = tok.created_by_id
            products = list(Product.objects.filter(**product_filter))
            if not products:
                iexact_filter = {**product_filter, 'vendor_url__iexact': url}
                del iexact_filter['vendor_url']
                products = list(Product.objects.filter(**iexact_filter))

            listings_updated = 0
            try:
                listings_updated = apply_runner_result_to_listings(
                    url,
                    price,
                    stock,
                    error_code,
                    url_host_contains=url_must_contain,
                    restrict_to_user_id=tok.created_by_id,
                )
            except Exception:
                logger.exception('%s ingest: managed listing update failed for %s', cfg['label'], url)

            if not products:
                if listings_updated:
                    stats['matched'] += 1
                    stats['applied'] += listings_updated
                    results.append({
                        'index': idx,
                        'status': 'ok',
                        'url': url,
                        'product_ids': [],
                        'mappings_updated': 0,
                        'listings_updated': listings_updated,
                    })
                else:
                    results.append({'index': idx, 'status': 'unmatched', 'url': url})
                    stats['skipped'] += 1
                continue

            stats['matched'] += 1
            stats['applied'] += listings_updated

            try:
                applied_total = 0
                product_ids = []
                with transaction.atomic():
                    for product in products:
                        VendorPrice.objects.create(
                            product=product,
                            price=price if price is not None else None,
                            stock=stock if (stock is not None and stock >= 0) else None,
                            error_code=error_code[:50] if error_code else None,
                        )
                        if price is not None:
                            applied_total += _apply_to_mappings(
                                product,
                                price,
                                0 if stock is None else stock,
                                title,
                                restrict_to_user_id=tok.created_by_id,
                            )
                        product_ids.append(str(product.id))
                stats['applied'] += applied_total
                results.append({
                    'index': idx,
                    'status': 'ok',
                    'url': url,
                    'product_ids': product_ids,
                    'mappings_updated': applied_total,
                    'listings_updated': listings_updated,
                })
            except Exception as exc:
                logger.exception('%s ingest failure for %s', cfg['label'], url)
                stats['errors'] += 1
                results.append({
                    'index': idx,
                    'status': 'error',
                    'url': url,
                    'reason': str(exc)[:300],
                })

        return Response({'stats': stats, 'results': results}, status=status.HTTP_200_OK)


class HebIngestView(VendorIngestView):
    """Backward-compat wrapper for ``POST /api/v1/ingest/heb/``.

    Retained because existing desktop tokens + poller installations hit this
    exact path. New integrations should use ``POST /api/v1/ingest/<vendor>/``.
    """

    def post(self, request, *args, **kwargs):
        return super().post(request, vendor='heb', *args, **kwargs)


class VendorIngestUrlsView(APIView):
    """Return the canonical list of product URLs the catalog wants scraped for
    a given desktop-runner vendor.

    Route: ``GET /api/v1/ingest/<vendor>/urls/``

    The desktop runner calls this at the start of each pass instead of
    relying on a stale local ``links.txt``. URLs come from active
    ProductMappings whose product belongs to any DB vendor that maps to the
    requested ``<vendor>`` (see ``SUPPORTED_VENDORS``).

    Auth: ``Authorization: Bearer <token>`` with the matching scope.

    Query params:
        ?store_id=<uuid>  - optional, restrict to a single store
        ?limit=<int>      - optional cap (default no cap)
    """

    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, vendor=None, *args, **kwargs):
        from stores.models import Store

        cfg = _vendor_cfg(vendor)
        tok = _authenticate(request, required_scope=cfg['scope'])

        vendor_ids = _vendor_db_ids(vendor)
        if not vendor_ids:
            return Response({'count': 0, 'urls': [], 'fetched_at': timezone.now().isoformat()})

        store_id = (request.query_params.get('store_id') or '').strip()
        if store_id:
            st = Store.objects.filter(id=store_id).only('user_id').first()
            if not st:
                return Response({'count': 0, 'urls': [], 'fetched_at': timezone.now().isoformat()})
            if tok.created_by_id and st.user_id != tok.created_by_id:
                raise PermissionDenied('store_id does not belong to this ingest token owner.')
        elif not tok.created_by_id:
            return Response({
                'count': 0,
                'urls': [],
                'hint': (
                    'Ingest token has no Created by user. In Django admin set Created by '
                    'to the store owner, or recreate the token with '
                    'create_ingest_token --owner-email YOUR_EMAIL.'
                ),
                'fetched_at': timezone.now().isoformat(),
            })

        urls = _collect_vendor_urls(
            store_id or None,
            vendor=vendor,
            restrict_to_user_id=tok.created_by_id,
        )

        try:
            limit = int(request.query_params.get('limit') or 0)
        except (TypeError, ValueError):
            limit = 0
        if limit > 0:
            urls = urls[:limit]
        return Response({
            'count': len(urls),
            'fetched_at': timezone.now().isoformat(),
            'urls': urls,
        })


class HebIngestUrlsView(VendorIngestUrlsView):
    """Backward-compat wrapper for ``GET /api/v1/ingest/heb/urls/``."""

    def get(self, request, *args, **kwargs):
        return super().get(request, vendor='heb', *args, **kwargs)


def _ingest_mapping_qs(
    vendor: str,
    store_id: str | None,
    restrict_to_user_id: int | None,
):
    """Active ``ProductMapping`` rows for a desktop-runner vendor (ingest scope)."""
    vendor_ids = _vendor_db_ids(vendor)
    if not vendor_ids:
        return ProductMapping.objects.none()
    if not store_id and restrict_to_user_id is None:
        return ProductMapping.objects.none()
    qs = ProductMapping.objects.filter(is_active=True, product__vendor_id__in=vendor_ids)
    if store_id:
        qs = qs.filter(store_id=store_id)
        if restrict_to_user_id is not None:
            qs = qs.filter(store__user_id=restrict_to_user_id)
    else:
        qs = qs.filter(store__user_id=restrict_to_user_id)
    return qs


def _collect_vendor_urls(
    store_id: str | None,
    vendor: str = 'heb',
    *,
    restrict_to_user_id: int | None = None,
    backfill_missing: bool = True,
    pending_only: bool = False,
) -> list[str]:
    """Return distinct vendor_url values for ``vendor``.

    Requires either ``store_id`` or ``restrict_to_user_id`` so we never list every tenant's URLs.

    For HEB, resolves URLs from ``Product.vendor_url``, catalog Vendor URL / Vendor ID,
    or composite SKU (e.g. ``AHJH-150275-...``) and optionally backfills ``Product.vendor_url``.

    When ``pending_only`` is True (desktop ``next-job``), only mappings still
    waiting for scrape data (``sync_status='pending'``) are included — so the
    poller does not re-scrape already populated products.
    """
    from listings.desktop_ingest import listing_urls_for_runner

    listing_urls = listing_urls_for_runner(
        _vendor_cfg(vendor)['url_host_contains'],
        store_id,
        restrict_to_user_id=restrict_to_user_id,
        pending_only=pending_only,
    )
    mapping_urls = _collect_mapping_vendor_urls(
        store_id,
        vendor,
        restrict_to_user_id=restrict_to_user_id,
        backfill_missing=backfill_missing,
        pending_only=pending_only,
    )
    if not listing_urls:
        return mapping_urls
    return sorted(set(mapping_urls) | set(listing_urls))


def _collect_mapping_vendor_urls(
    store_id: str | None,
    vendor: str,
    *,
    restrict_to_user_id: int | None,
    backfill_missing: bool,
    pending_only: bool,
) -> list[str]:
    """Vendor URLs from catalog ``ProductMapping`` rows (inventory-only stores)."""
    qs = _ingest_mapping_qs(vendor, store_id, restrict_to_user_id)
    if pending_only:
        qs = qs.filter(sync_status='pending')
    if not qs.exists():
        return []

    if vendor != 'heb':
        qs = qs.exclude(product__vendor_url__isnull=True).exclude(product__vendor_url='')
        return list(
            qs.order_by('product__vendor_url')
            .values_list('product__vendor_url', flat=True)
            .distinct()
        )

    from catalog.vendor_url_resolve import resolve_heb_product_url
    from products.models import Product

    urls: set[str] = set()
    to_update: list[Product] = []
    for pm in qs.select_related('product', 'product__vendor', 'store'):
        product = pm.product
        if not product:
            continue
        url = resolve_heb_product_url(product, store=pm.store)
        if not url:
            continue
        urls.add(url)
        if backfill_missing and (product.vendor_url or '').strip() != url:
            product.vendor_url = url
            to_update.append(product)

    if to_update:
        Product.objects.bulk_update(to_update, ['vendor_url'], batch_size=500)
        logger.info(
            'Backfilled vendor_url on %s HEB product(s) (store=%s user=%s)',
            len(to_update),
            store_id or '*',
            restrict_to_user_id,
        )

    return sorted(urls)


def _pick_pending_desktop_job(vendor: str, token: IngestToken) -> HebScrapeJob | None:
    """Claimable pending job for ``vendor``, scoped to the ingest token owner.

    PostgreSQL rejects ``SELECT FOR UPDATE`` on queries that OR-together a join to
    ``store`` with a nullable FK (outer join). Use two separate locked queries instead.
    """
    base = HebScrapeJob.objects.select_for_update(skip_locked=True).filter(
        status=HebScrapeJob.Status.PENDING,
        vendor_code=vendor,
    )
    if not token.created_by_id:
        return base.order_by('requested_at').first()

    uid = token.created_by_id
    job = base.filter(store__user_id=uid).order_by('requested_at').first()
    if job is not None:
        return job
    return base.filter(store__isnull=True, requested_by_id=uid).order_by('requested_at').first()


class VendorIngestNextJobView(APIView):
    """Long-running desktop runner calls this every N seconds.

    Route: ``GET /api/v1/ingest/<vendor>/next-job/``

    - If a ``HebScrapeJob`` row with matching ``vendor_code`` is pending,
      atomically claims it (flips to ``claimed``), embeds the current URL
      list so the runner doesn't need a second call, and returns it.
    - If nothing is pending for that vendor, returns ``{"job_id": null}``.
    """

    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, vendor=None, *args, **kwargs):
        cfg = _vendor_cfg(vendor)
        token = _authenticate(request, required_scope=cfg['scope'])

        job = None
        urls: list[str] = []
        with transaction.atomic():
            job = _pick_pending_desktop_job(vendor, token)
            if job is not None:
                urls = _collect_vendor_urls(
                    str(job.store_id) if job.store_id else None,
                    vendor=vendor,
                    restrict_to_user_id=token.created_by_id,
                    pending_only=True,
                )
                job.status = HebScrapeJob.Status.CLAIMED
                job.claimed_at = timezone.now()
                job.claimed_by_token = token
                job.claimed_by_ip = _client_ip(request)
                job.url_count = len(urls)
                job.save(
                    update_fields=[
                        'status',
                        'claimed_at',
                        'claimed_by_token',
                        'claimed_by_ip',
                        'url_count',
                    ]
                )
                if not urls:
                    logger.warning(
                        'Desktop runner claimed %s job %s with 0 URLs (store=%s token_user=%s)',
                        vendor,
                        job.id,
                        job.store_id,
                        token.created_by_id,
                    )

        if job is None:
            return Response({'job_id': None, 'checked_at': timezone.now().isoformat()})

        return Response({
            'job_id': str(job.id),
            'store_id': str(job.store_id) if job.store_id else None,
            'vendor': vendor,
            'requested_at': job.requested_at.isoformat(),
            'url_count': len(urls),
            'urls': urls,
        })


class HebIngestNextJobView(VendorIngestNextJobView):
    """Backward-compat wrapper for ``GET /api/v1/ingest/heb/next-job/``."""

    def get(self, request, *args, **kwargs):
        return super().get(request, vendor='heb', *args, **kwargs)


class VendorIngestJobStatusView(APIView):
    """Runner-facing job status probe for cancellation detection.

    Route: ``GET /api/v1/ingest/<vendor>/jobs/<job_id>/``
    """

    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, job_id, vendor=None, *args, **kwargs):
        cfg = _vendor_cfg(vendor)
        _authenticate(request, required_scope=cfg['scope'])
        try:
            job = HebScrapeJob.objects.get(id=job_id, vendor_code=vendor)
        except HebScrapeJob.DoesNotExist:
            return Response({'error': 'Job not found.'}, status=status.HTTP_404_NOT_FOUND)

        return Response({
            'job_id': str(job.id),
            'vendor': job.vendor_code,
            'status': job.status,
            'requested_at': job.requested_at.isoformat(),
            'claimed_at': job.claimed_at.isoformat() if job.claimed_at else None,
            'completed_at': job.completed_at.isoformat() if job.completed_at else None,
            'cancelled': job.status == HebScrapeJob.Status.CANCELLED,
        })


class HebIngestJobStatusView(VendorIngestJobStatusView):
    """Backward-compat wrapper for ``GET /api/v1/ingest/heb/jobs/<id>/``."""

    def get(self, request, job_id, *args, **kwargs):
        return super().get(request, job_id=job_id, vendor='heb', *args, **kwargs)


class VendorIngestCompleteJobView(APIView):
    """Runner reports a claimed job as done (or failed).

    Body (all fields optional):
        {
          "status": "done" | "failed",
          "stats":  {"received": N, "matched": N, "applied": N, ...},
          "note":   "free-form"
        }

    Route: ``POST /api/v1/ingest/<vendor>/jobs/<job_id>/complete/``
    """

    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request, job_id, vendor=None, *args, **kwargs):
        cfg = _vendor_cfg(vendor)
        _authenticate(request, required_scope=cfg['scope'])

        try:
            job = HebScrapeJob.objects.get(id=job_id, vendor_code=vendor)
        except HebScrapeJob.DoesNotExist:
            return Response({'error': 'Job not found.'}, status=status.HTTP_404_NOT_FOUND)

        if job.status not in (HebScrapeJob.Status.CLAIMED, HebScrapeJob.Status.PENDING):
            return Response(
                {'error': f'Job is already {job.status}.'},
                status=status.HTTP_409_CONFLICT,
            )

        payload = request.data if isinstance(request.data, dict) else {}
        wanted_status = (payload.get('status') or 'done').strip().lower()
        if wanted_status not in ('done', 'failed'):
            wanted_status = 'done'

        stats_obj = payload.get('stats') if isinstance(payload.get('stats'), dict) else None
        note = str(payload.get('note') or '')[:2000]

        job.status = (
            HebScrapeJob.Status.DONE if wanted_status == 'done' else HebScrapeJob.Status.FAILED
        )
        job.completed_at = timezone.now()
        if stats_obj:
            job.stats = stats_obj
        if note:
            job.note = note
        job.save(update_fields=['status', 'completed_at', 'stats', 'note'])

        return Response({
            'job_id': str(job.id),
            'vendor': job.vendor_code,
            'status': job.status,
            'completed_at': job.completed_at.isoformat() if job.completed_at else None,
        })


class HebIngestCompleteJobView(VendorIngestCompleteJobView):
    """Backward-compat wrapper for ``POST /api/v1/ingest/heb/jobs/<id>/complete/``."""

    def post(self, request, job_id, *args, **kwargs):
        return super().post(request, job_id=job_id, vendor='heb', *args, **kwargs)
