"""Listing CRUD, validation, bulk import, and publish to the store's marketplace.

Lasoo, Reverb, MyDeal, Etsy, Bunnings, and Temu managed stores are supported. Dispatch happens in
``publish()`` / validation helpers by marketplace kind.
"""
import json
import logging
import uuid
from decimal import Decimal, InvalidOperation

from django.core.cache import cache
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from store_adapters import get_adapter
from store_adapters.etsy_adapter import EtsyAPIError
from store_adapters.reverb_adapter import ReverbAPIError
from stores.credentials import marketplace_kind

from . import csv_import
from . import template_routing
from .desktop_ingest import DESKTOP_RUNNER_VENDORS, desktop_runner_vendor, queue_desktop_runner_jobs
from .errors import MarketplaceError
from .etsy import listings as etsy_listings
from .lasoo import mapper, validator
from .lasoo.client import LasooClient
from .lasoo.connect_delete import delete_connect_variants
from .lasoo.connect_search import (
    NOT_IN_CONNECT_MAPPED,
    NOT_IN_CONNECT_PUSH,
    search_variant,
)
from .lasoo.response import interpret_bulk_upsert
from .models import (
    Environment,
    InventorySyncStatus,
    ListingAction,
    ListingStatus,
    ListingUpload,
    StoreListing,
)
from .reverb import listings as reverb_listings

logger = logging.getLogger("listings")


def ensure_db_connection() -> None:
    """Drop a dead Postgres handle so the next query opens a new connection."""
    from django.db import close_old_connections, connections

    close_old_connections()
    for alias in connections:
        conn = connections[alias]
        try:
            conn.close_if_unusable_or_obsolete()
        except Exception:
            try:
                conn.close()
            except Exception:
                pass


def mark_listing_upload_failed(upload_id, message: str) -> bool:
    """Mark a queued listing file Failed even if the worker's DB connection died."""
    ensure_db_connection()
    upload = ListingUpload.objects.filter(pk=upload_id).first()
    if upload is None:
        return False
    if upload.status not in (ListingUpload.Status.PENDING, ListingUpload.Status.PROCESSING):
        return False
    upload.status = ListingUpload.Status.FAILED
    upload.message = (message or "Import failed unexpectedly.")[:2000]
    upload.error_rows = max(int(upload.error_rows or 0), 1)
    upload.save(update_fields=["status", "message", "error_rows"])
    return True

# Listings in these statuses exist on the marketplace and need an API call to remove.
ON_MARKETPLACE_STATUSES = (
    ListingStatus.UPLOADED_STAGING,
    ListingStatus.UPLOADED_PRODUCTION,
)

# Single-action rows that belong on Logs, not Upload history.
SYSTEM_LOG_FILENAMES = frozenset({
    'Publish to marketplace',
    'Push inventory to marketplace',
})

HISTORY_ACTIONS = (
    ListingAction.CREATE,
    ListingAction.MAPPED,
    ListingAction.UPDATE,
    ListingAction.DELETE,
    ListingAction.DELETE_SYSTEM,
)
FILE_ACTIONS = HISTORY_ACTIONS
DELETE_FILE_ACTIONS = (ListingAction.DELETE, ListingAction.DELETE_SYSTEM)


def listing_upload_history_q() -> Q:
    """Upload history: bulk Create/Mapped/Delete files + single Create/Delete."""
    return (
        Q(action__in=HISTORY_ACTIONS)
        & Q(source__in=(ListingUpload.Source.FILE, ListingUpload.Source.SINGLE))
        & ~Q(filename__in=SYSTEM_LOG_FILENAMES)
        & ~Q(filename__startswith='Edit ')
    )


def filter_listing_uploads(qs, scope: str = 'history'):
    """Split ListingUpload rows between Upload history and Logs."""
    scope = (scope or 'history').strip().lower()
    history_q = listing_upload_history_q()
    if scope == 'logs':
        return qs.exclude(history_q)
    if scope == 'all':
        return qs
    return qs.filter(history_q)


def record_activity(
    user,
    store,
    *,
    action: str,
    source: str = ListingUpload.Source.SINGLE,
    filename: str = "",
    total: int = 1,
    success: int = 1,
    errors: int = 0,
    rows=None,
    message: str = "",
) -> ListingUpload:
    """Persist an Upload-history row for a file or single-listing change.

    Any row error marks the upload as Failed (shown as Error in the UI).
    All rows OK → Completed (shown as Created).
    """
    if errors:
        status = ListingUpload.Status.FAILED
    else:
        status = ListingUpload.Status.COMPLETED
    return ListingUpload.objects.create(
        user=user,
        store=store,
        filename=filename,
        source=source,
        action=action,
        status=status,
        total_rows=total,
        processed_rows=total,
        success_rows=success,
        error_rows=errors,
        rows_json=rows,
        message=message,
    )


def _touch_upload_progress(upload: ListingUpload | None, *, processed: int, success: int, errors: int, total: int | None = None):
    if upload is None:
        return
    ensure_db_connection()
    upload.processed_rows = processed
    upload.success_rows = success
    upload.error_rows = errors
    fields = ["processed_rows", "success_rows", "error_rows"]
    if total is not None:
        upload.total_rows = total
        fields.append("total_rows")
    upload.save(update_fields=fields)


def _finish_file_upload(
    upload: ListingUpload | None,
    *,
    user,
    store,
    action: str,
    filename: str,
    total: int,
    success: int,
    errors: int,
    rows,
    message: str,
) -> ListingUpload:
    """Write the final report onto a queued upload, or create a history row."""
    if upload is None:
        return record_activity(
            user, store,
            action=action,
            source=ListingUpload.Source.FILE,
            filename=filename,
            total=total, success=success, errors=errors,
            rows=rows, message=message,
        )
    if errors:
        status = ListingUpload.Status.FAILED
    else:
        status = ListingUpload.Status.COMPLETED
    upload.action = action
    upload.status = status
    upload.total_rows = total
    upload.processed_rows = total
    upload.success_rows = success
    upload.error_rows = errors
    upload.rows_json = rows
    upload.message = message or ""
    upload.save()
    return upload


def _upload_row_skus(upload: ListingUpload) -> list[str]:
    rows = upload.rows_json if isinstance(upload.rows_json, list) else []
    skus: list[str] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        fields = row.get("fields") if isinstance(row.get("fields"), dict) else {}
        sku = str(row.get("sku") or fields.get("sku") or row.get("variant_key") or "").strip()
        key = sku.casefold()
        if sku and key not in seen:
            seen.add(key)
            skus.append(sku)
    return skus


def _bunnings_listing_phase(listing) -> str:
    """system, waiting, live, or error for one product in a Bunnings file."""
    response = listing.marketplace_response_json if isinstance(listing.marketplace_response_json, dict) else {}
    request = listing.marketplace_request_json if isinstance(listing.marketplace_request_json, dict) else {}
    errors = response.get("bunnings_errors") if isinstance(response.get("bunnings_errors"), list) else []
    if listing.status == ListingStatus.FAILED or response.get("catalog_status") == "invalid" or errors:
        if listing.status == ListingStatus.FAILED or response.get("catalog_status") == "invalid":
            return "error"
    if str(listing.status or "").startswith("uploaded"):
        return "live"
    if response.get("waiting_for_product") or request.get("p41_import_id") or request.get("publish_stopped"):
        return "waiting"
    return "system"


def _bunnings_listing_error_text(listing) -> str:
    messages: list[str] = []
    saved = listing.validation_errors_json if isinstance(listing.validation_errors_json, list) else []
    for item in saved:
        text = str(item or "").strip()
        if text and text not in messages:
            messages.append(text)
    response = listing.marketplace_response_json if isinstance(listing.marketplace_response_json, dict) else {}
    for item in response.get("bunnings_errors") or []:
        if not isinstance(item, dict):
            continue
        field = str(item.get("field") or item.get("attribute") or "").strip()
        message = str(item.get("message") or item.get("errors") or "").strip()
        text = f"{field}: {message}" if field and message else (message or field)
        if text and text not in messages:
            messages.append(text)
    return "; ".join(messages) or "Bunnings marked this product as invalid data."


def _mark_upload_rows_for_bunnings_errors(upload: ListingUpload, listings_by_sku: dict) -> int:
    rows = upload.rows_json if isinstance(upload.rows_json, list) else []
    failed = 0
    for row in rows:
        if not isinstance(row, dict):
            continue
        fields = row.get("fields") if isinstance(row.get("fields"), dict) else {}
        sku = str(row.get("sku") or fields.get("sku") or row.get("variant_key") or "").strip()
        listing = listings_by_sku.get(sku.casefold())
        if listing is None or _bunnings_listing_phase(listing) != "error":
            continue
        text = _bunnings_listing_error_text(listing)
        row["valid"] = False
        row["errors"] = [text]
        if isinstance(row.get("fields"), dict):
            row["fields"]["action"] = "Update"
        failed += 1
    upload.rows_json = rows
    return failed


def refresh_bunnings_file_statuses(store) -> int:
    """Move a Bunnings file from Created to fetching, then to the Bunnings result.

    A file that only passed SellerPilot stays Created. Once Bunnings has the
    products, the row says it is fetching. When Bunnings rejects products, the
    row counts them and the error download contains those rows with every column.
    """
    if _store_kind(store) != "bunnings":
        return 0
    uploads = list(
        ListingUpload.objects.filter(
            store=store,
            source=ListingUpload.Source.FILE,
            action__in=(ListingAction.CREATE, ListingAction.UPDATE),
            status__in=(
                ListingUpload.Status.COMPLETED,
                ListingUpload.Status.FETCHING,
                ListingUpload.Status.PARTIAL,
            ),
        ).order_by("-created_at")[:8]
    )
    changed = 0
    should_check_catalog = False
    for upload in uploads:
        skus = _upload_row_skus(upload)
        if not skus:
            continue
        listings = list(StoreListing.objects.filter(store=store, sku__in=skus))
        by_sku = {}
        for listing in listings:
            sku = (listing.sku or "").strip()
            if sku:
                by_sku[sku.casefold()] = listing
        phases = [_bunnings_listing_phase(listing) for listing in by_sku.values()]
        if not phases:
            continue
        waiting = any(phase == "waiting" for phase in phases)
        in_flight = waiting or (
            upload.status == ListingUpload.Status.FETCHING and any(phase == "system" for phase in phases)
        )
        errors = sum(1 for phase in phases if phase == "error")
        if in_flight:
            should_check_catalog = True
            if upload.status != ListingUpload.Status.FETCHING or upload.message != "Fetching status from Bunnings.":
                upload.status = ListingUpload.Status.FETCHING
                upload.error_rows = 0
                upload.message = "Fetching status from Bunnings."
                upload.save(update_fields=["status", "error_rows", "message"])
                changed += 1
            continue
        if errors:
            _mark_upload_rows_for_bunnings_errors(upload, by_sku)
            upload.status = ListingUpload.Status.PARTIAL
            upload.error_rows = errors
            upload.success_rows = max(0, len(phases) - errors)
            upload.message = f"{errors} of {upload.total_rows or len(phases)} are in error on Bunnings."
            upload.save(update_fields=["status", "error_rows", "success_rows", "message", "rows_json"])
            changed += 1
            continue
        if upload.status == ListingUpload.Status.FETCHING and all(phase == "live" for phase in phases):
            upload.status = ListingUpload.Status.COMPLETED
            upload.error_rows = 0
            upload.success_rows = len(phases)
            upload.message = "Created on Bunnings."
            upload.save(update_fields=["status", "error_rows", "success_rows", "message"])
            changed += 1
    if should_check_catalog:
        try:
            from .bunnings.products import enqueue_catalog_invalid_sync

            enqueue_catalog_invalid_sync(store)
        except Exception:  # noqa: BLE001
            logger.exception("Could not queue the Bunnings status check store=%s", store.id)
    return changed


def _queue_bunnings_file_status(user, store, upload: ListingUpload) -> None:
    """After SellerPilot accepts a Bunnings file, send it and watch that batch."""
    if _store_kind(store) != "bunnings":
        return
    if upload.action not in (ListingAction.CREATE, ListingAction.UPDATE):
        return
    if upload.error_rows or not upload.success_rows:
        return
    upload.status = ListingUpload.Status.FETCHING
    upload.message = "Created in the system. Fetching status from Bunnings."
    upload.save(update_fields=["status", "message"])
    skus = _upload_row_skus(upload)
    listing_ids = [
        str(pk)
        for pk in StoreListing.objects.filter(
            store=store,
            sku__in=skus,
            status=ListingStatus.READY,
        ).values_list("id", flat=True)
    ]
    if not listing_ids:
        return
    try:
        start_publish_async(user, store, listing_ids)
    except MarketplaceError as exc:
        upload.message = f"Created in the system. {exc}"
        upload.save(update_fields=["message"])


def _safe_decimal(value) -> Decimal:
    try:
        return Decimal(str(value))
    except Exception:  # noqa: BLE001
        return Decimal("0")


def _vendor_id_from_url(url: str, price_by_vendor_id: dict, inv_by_vendor_id: dict):
    """Best-effort match of a vendor URL to a store-configured vendor.

    Managed listings only store ``vendor_url`` (no vendor FK). Prefer a vendor
    whose code appears in the URL host (e.g. amazon → amazonus); else None so
    callers use the store's first configured settings as fallback.
    """
    if not url:
        return None
    url_l = url.lower()
    vendor_ids = set(price_by_vendor_id) | set(inv_by_vendor_id)
    if not vendor_ids:
        return None
    from vendor.models import Vendor

    vendors = list(Vendor.objects.filter(id__in=vendor_ids).only("id", "code", "name"))
    # Prefer longer codes first so amazonus wins over amazon when both exist.
    vendors.sort(key=lambda v: len((v.code or "")), reverse=True)
    for v in vendors:
        code = (v.code or "").strip().lower()
        name = (v.name or "").strip().lower()
        if code and code in url_l:
            return v.id
        # Host fragments: amazon.com / ebay.com / aliexpress.com
        for token in (code, name):
            if not token:
                continue
            stem = token.replace(" ", "")
            for suffix in ("us", "au", "uk", "ca"):
                if stem.endswith(suffix) and len(stem) > len(suffix):
                    stem = stem[: -len(suffix)]
                    break
            if stem and len(stem) >= 3 and stem in url_l:
                return v.id
    return None


def _vendor_id_from_source_code(code: str, price_by_vendor_id: dict, inv_by_vendor_id: dict):
    """Match a listing source_vendor_code to a store price/inventory vendor."""
    code = (code or "").strip().lower()
    if not code:
        return None
    vendor_ids = set(price_by_vendor_id) | set(inv_by_vendor_id)
    if not vendor_ids:
        return None
    from vendor.models import Vendor

    vendors = list(Vendor.objects.filter(id__in=vendor_ids).only("id", "code", "name"))
    for v in vendors:
        if (v.code or "").strip().lower() == code:
            return v.id
    for v in vendors:
        vc = (v.code or "").strip().lower()
        vn = (v.name or "").strip().lower()
        compact_code = code.replace("-", "").replace("_", "").replace(" ", "")
        compact_vc = vc.replace("-", "").replace("_", "").replace(" ", "")
        if compact_code and compact_vc and (
            compact_code in compact_vc or compact_vc in compact_code
        ):
            return v.id
        if code in vn or vn in code:
            return v.id
    return None


def _is_vevor_listing(listing) -> bool:
    from scrapers.vevor_au_ingest import is_vevor_product_url, is_vevor_vendor_code

    return is_vevor_vendor_code(getattr(listing, "source_vendor_code", None)) or is_vevor_product_url(
        getattr(listing, "vendor_url", None)
    )


def _is_costway_listing(listing) -> bool:
    from scrapers.costway_au_ingest import is_costway_feed_listing

    return is_costway_feed_listing(
        source_vendor_code=getattr(listing, "source_vendor_code", None) or "",
        vendor_url=getattr(listing, "vendor_url", None) or "",
        vendor_id=getattr(listing, "vendor_id", None) or "",
        sku=getattr(listing, "sku", None) or "",
        variant_key=getattr(listing, "external_variant_key", None) or "",
        product_key=getattr(listing, "external_product_key", None) or "",
    )


def _is_wallkoala_listing(listing) -> bool:
    from scrapers.wallkoala_ingest import is_wallkoala_vendor_code

    return is_wallkoala_vendor_code(getattr(listing, "source_vendor_code", None))


def _is_v8_listing(listing) -> bool:
    from scrapers.v8_ingest import is_v8_vendor_code

    return is_v8_vendor_code(getattr(listing, "source_vendor_code", None))


def progress_vendor_label(
    *,
    source_vendor_code: str = "",
    vendor_url: str = "",
    vendor_id: str = "",
    sku: str = "",
    variant_key: str = "",
    product_key: str = "",
) -> str:
    """Short name for the Inventory scrape banner (Costway, Vevor, Amazon, …)."""
    from scrapers.costway_au_ingest import is_costway_feed_listing
    from scrapers.nora_au_ingest import is_nora_vendor_code
    from scrapers.vevor_au_ingest import is_vevor_product_url, is_vevor_vendor_code
    from scrapers.v8_ingest import is_v8_vendor_code
    from scrapers.wallkoala_ingest import is_wallkoala_vendor_code

    from .template_routing import is_nora_like

    src = (source_vendor_code or "").strip()
    url = (vendor_url or "").strip()
    url_l = url.lower()
    src_l = src.lower()
    if is_costway_feed_listing(
        source_vendor_code=src,
        vendor_url=url,
        vendor_id=vendor_id or "",
        sku=sku or "",
        variant_key=variant_key or "",
        product_key=product_key or "",
    ):
        return "Costway"
    if is_vevor_vendor_code(src) or is_vevor_product_url(url):
        return "Vevor"
    if is_wallkoala_vendor_code(src):
        return "Wallkoala"
    if is_v8_vendor_code(src):
        return "V8"
    if is_nora_like(src) or is_nora_vendor_code(src):
        return "Nora"
    if "heb.com" in url_l or src_l.startswith("heb"):
        return "HEB"
    if "costco." in url_l or src_l.startswith("costco"):
        return "Costco"
    if "amazon." in url_l or src_l.startswith("amazon"):
        return "Amazon"
    if "ebay." in url_l or src_l.startswith("ebay"):
        return "eBay"
    return src


def listing_progress_vendor_label(listing) -> str:
    return progress_vendor_label(
        source_vendor_code=getattr(listing, "source_vendor_code", None) or "",
        vendor_url=getattr(listing, "vendor_url", None) or "",
        vendor_id=getattr(listing, "vendor_id", None) or "",
        sku=getattr(listing, "sku", None) or "",
        variant_key=getattr(listing, "external_variant_key", None) or "",
        product_key=getattr(listing, "external_product_key", None) or "",
    )


def join_vendor_labels(labels) -> str:
    ordered = []
    seen = set()
    for label in labels:
        text = (label or "").strip()
        key = text.casefold()
        if not text or key in seen:
            continue
        seen.add(key)
        ordered.append(text)
    if not ordered:
        return ""
    if len(ordered) == 1:
        return ordered[0]
    if len(ordered) <= 3:
        return ", ".join(ordered[:-1]) + " and " + ordered[-1]
    extra = len(ordered) - 3
    return ", ".join(ordered[:3]) + f" +{extra} more"


_LISTING_SCRAPE_SAVE_FIELDS = (
    "updated_at",
    "inventory_sync_status",
    "last_scrape_at",
    "last_scrape_error",
    "vendor_price",
    "sale_price",
    "original_price",
    "sale_price_cents",
    "original_price_cents",
    "inventory",
    "infinite_quantity",
)
_SCRAPE_WRITE_BATCH = 1000


def _batch_needs_nora_inventory(qs) -> bool:
    """True when this scrape must read the Nora Excel.

    A Costway-only batch does not. Loading that spreadsheet from the database
    before 5,000 feed lookups is what kept the bar on row 1.
    """
    from django.db.models import Q

    from scrapers.nora_au_ingest import is_nora_vendor_code

    from .template_routing import is_nora_like

    for code in qs.values_list("source_vendor_code", flat=True).distinct():
        if is_nora_like(code) or is_nora_vendor_code(code):
            return True
    return qs.filter(source_vendor_code="").exclude(vendor_id="").exclude(
        Q(vendor_url__icontains="ebay.")
        | Q(vendor_url__icontains="amazon.")
        | Q(vendor_url__icontains="vevor")
        | Q(vendor_url__icontains="costway.com")
        | Q(vendor_url__icontains="aliexpress.")
        | Q(vendor_url__icontains="costco.")
    ).exclude(
        Q(sku__istartswith="COW-") | Q(external_variant_key__istartswith="COW-")
    ).exists()


def _listing_is_scrapeable(listing, nora_map) -> bool:
    """True when a managed listing can be scraped (URL, Nora ID, or feed SKU)."""
    has_url = bool((listing.vendor_url or "").strip())
    if has_url:
        return True
    if _is_v8_listing(listing):
        # Stock and AU Price come from the V8 file. A missing Vendor ID fails with a reason.
        return True
    if nora_map is not None and bool((listing.vendor_id or "").strip()):
        return True
    if _is_vevor_listing(listing) or _is_costway_listing(listing) or _is_wallkoala_listing(listing):
        return bool(
            (listing.vendor_id or "").strip()
            or (listing.sku or "").strip()
            or (listing.external_variant_key or "").strip()
        )
    return False


_SCRAPE_LISTING_ONLY = (
    "id",
    "vendor_url",
    "vendor_id",
    "source_vendor_code",
    "sku",
    "external_variant_key",
)

# Full rows carry images and marketplace JSON. Loading 5,000 of them from the
# AU worker took ~10 minutes before the first price was read.
_SCRAPE_RUN_FIELDS = tuple(
    dict.fromkeys(
        _SCRAPE_LISTING_ONLY + ("external_product_key",) + _LISTING_SCRAPE_SAVE_FIELDS
    )
)


def _store_kind(store) -> str:
    return marketplace_kind(getattr(store, "marketplace", None))


def _search_lasoo_listing(store, listing: StoreListing) -> dict:
    """Variants_Search for this listing's product/variant keys. No BulkUpsert."""
    sku = (listing.sku or listing.external_variant_key or "").strip()
    product_key = (listing.external_product_key or sku).strip()
    variant_key = (listing.external_variant_key or sku).strip()
    environment = listing.environment or None
    client = LasooClient(store, environment)
    return search_variant(
        client,
        product_key=product_key,
        variant_key=variant_key,
        sku=sku,
    )


def _listing_env(store) -> str:
    """Reverb/Etsy/Temu have no staging API — always production. Lasoo/MyDeal/Bunnings use store setting."""
    if _store_kind(store) in ("reverb", "etsy", "temu", "shopify"):
        return Environment.PRODUCTION
    if _store_kind(store) == "mydeal":
        env = (getattr(store, "mydeal_environment", None) or "sandbox").strip().lower()
        return Environment.PRODUCTION if env == "production" else Environment.STAGING
    if _store_kind(store) == "bunnings":
        env = (getattr(store, "bunnings_environment", None) or "production").strip().lower()
        return Environment.PRODUCTION if env == "production" else Environment.STAGING
    return store.lasoo_environment or Environment.STAGING


def _validate_listing(store, data: dict) -> list[str]:
    source_errors = template_routing.validate_source_vendor_for_store(store, data)
    kind = _store_kind(store)
    if kind == "reverb":
        return source_errors + reverb_listings.validate_listing(data)
    if kind == "etsy":
        return source_errors + etsy_listings.validate_listing(data)
    if kind == "bunnings":
        from .bunnings import products as bunnings_products
        return source_errors + bunnings_products.validate_listing(data, store=store)
    if kind == "mydeal":
        from .mydeal import products as mydeal_products
        return source_errors + mydeal_products.validate_listing(data)
    if kind == "temu":
        from .temu import products as temu_products
        return source_errors + temu_products.validate_listing(data)
    if kind == "shopify":
        from .shopify import products as shopify_products
        return source_errors + shopify_products.validate_listing(data)
    return source_errors + validator.validate_listing(data)


def _resolve_keys(store, data: dict) -> tuple[str, str]:
    kind = _store_kind(store)
    if kind == "reverb":
        return reverb_listings.resolve_keys(data)
    if kind == "etsy":
        return etsy_listings.resolve_keys(data)
    return mapper.resolve_keys(data)


def _apply_fields(listing: StoreListing, data: dict):
    store = listing.store
    product_key, variant_key = _resolve_keys(store, data)
    listing.external_product_key = product_key
    listing.external_variant_key = variant_key
    listing.title = (data.get("title") or "").strip()
    listing.description = (data.get("description") or "").strip()
    # Reverb: brand column stores Make
    make = (data.get("make") or data.get("brand") or "").strip()
    listing.brand = make
    category = (data.get("category_uuid") or data.get("category") or "").strip()
    listing.category = category
    listing.sku = (data.get("sku") or "").strip() or variant_key
    listing.barcode = (data.get("barcode") or data.get("upc") or "").strip()
    if _store_kind(store) != "reverb":
        for i in (1, 2, 3, 4):
            setattr(
                listing,
                f"option_{i}_name",
                str(data.get(f"option_{i}_name") or "").strip()[:100],
            )
            setattr(
                listing,
                f"option_{i}_value",
                str(data.get(f"option_{i}_value") or "").strip()[:255],
            )
        listing.variation_image_url = str(data.get("variation_image_url") or "").strip()[:1000]
        listing.options = mapper.format_options_summary(data)[:500]
    listing.vendor_url = (data.get("vendor_url") or "").strip()[:1000]
    listing.vendor_id = (data.get("vendor_id") or "").strip()[:255]
    source_code = (data.get("source_vendor_code") or data.get("vendor_code") or "").strip()
    if not source_code and (data.get("vendor_name") or "").strip():
        source_code = template_routing.resolve_vendor_code(data.get("vendor_name")) or ""
    listing.source_vendor_code = (source_code or "")[:50]
    if _store_kind(store) == "reverb":
        listing.image_urls = "|".join(
            p for p in str(data.get("image_urls") or "").replace(";", "|").replace("\n", "|").replace(",", "|").split("|")
            if p.strip()
        )
        listing.infinite_quantity = False
        listing.external_data_object_json = reverb_listings.build_extras(data)
    elif _store_kind(store) == "etsy":
        listing.image_urls = "|".join(etsy_listings.parse_image_urls(data.get("image_urls") or ""))
        listing.infinite_quantity = False
        listing.external_data_object_json = etsy_listings.build_extras(data)
        # Persist taxonomy id on category for display/export
        tax = str(data.get("taxonomy_id") or data.get("category") or "").strip()
        if tax:
            listing.category = tax
    elif _store_kind(store) == "mydeal":
        from .mydeal import products as mydeal_products

        listing.image_urls = mapper.normalize_image_urls(data.get("image_urls"))
        listing.infinite_quantity = bool(data.get("infinite_quantity"))
        listing.external_data_object_json = mydeal_products.build_extras(data)
    elif _store_kind(store) == "bunnings":
        from .bunnings import products as bunnings_products

        listing.image_urls = mapper.normalize_image_urls(data.get("image_urls"))
        listing.infinite_quantity = bool(data.get("infinite_quantity"))
        listing.external_data_object_json = bunnings_products.build_extras(data)
        if not listing.barcode:
            listing.barcode = str(data.get("gtin") or data.get("barcode") or "").strip()
    elif _store_kind(store) == "temu":
        from .temu import products as temu_products

        listing.image_urls = mapper.normalize_image_urls(data.get("image_urls"))
        listing.infinite_quantity = bool(data.get("infinite_quantity"))
        listing.external_data_object_json = temu_products.build_extras(data)
        # Temu leaf catId lives in the Category column.
        cat = str(data.get("cat_id") or data.get("category") or "").strip()
        if cat:
            listing.category = cat
    elif _store_kind(store) == "shopify":
        from .shopify import products as shopify_products

        listing.image_urls = mapper.normalize_image_urls(data.get("image_urls"))
        listing.infinite_quantity = bool(data.get("infinite_quantity"))
        listing.external_data_object_json = shopify_products.build_extras(data, previous=listing)
    else:
        listing.image_urls = mapper.normalize_image_urls(data.get("image_urls"))
        listing.infinite_quantity = bool(data.get("infinite_quantity"))
    try:
        listing.inventory = 0 if listing.infinite_quantity else int(data.get("inventory") or 0)
    except (TypeError, ValueError):
        listing.inventory = 0
    from catalog.temporary_ofs import listing_is_held
    if listing_is_held(listing):
        listing.inventory = 0
        listing.infinite_quantity = False
    # Reverb/Etsy/Temu use a single Price → store as both original + sale
    if _store_kind(store) in ("reverb", "etsy", "temu"):
        price = data.get("sale_price")
        if price in (None, ""):
            price = data.get("price")
        if price in (None, ""):
            price = data.get("original_price")
        listing.original_price = _safe_decimal(price)
        listing.sale_price = _safe_decimal(price)
    elif _store_kind(store) == "shopify":
        # Sale Price is the Shopify price; Original Price is the compare-at price.
        sale = data.get("sale_price")
        if sale in (None, ""):
            sale = data.get("price")
        original = data.get("original_price")
        if sale in (None, ""):
            sale = original
        listing.sale_price = _safe_decimal(sale)
        listing.original_price = _safe_decimal(original if original not in (None, "") else sale)
    else:
        listing.original_price = _safe_decimal(data.get("original_price"))
        listing.sale_price = _safe_decimal(data.get("sale_price"))


def _uploaded_status(environment: str) -> str:
    return (
        ListingStatus.UPLOADED_PRODUCTION
        if environment == Environment.PRODUCTION
        else ListingStatus.UPLOADED_STAGING
    )


def _was_on_marketplace(listing: StoreListing) -> bool:
    """True when this row was already pushed (or mapped) to the marketplace."""
    return listing.status in ON_MARKETPLACE_STATUSES or bool(listing.last_uploaded_at)


def _finalize_validation(listing: StoreListing, data: dict, *, keep_uploaded: bool = False) -> list[str]:
    store = listing.store
    errors = _validate_listing(store, data)
    if errors:
        listing.validation_errors_json = errors
        listing.status = ListingStatus.VALIDATION_FAILED
        if _store_kind(store) not in ("reverb", "etsy", "mydeal", "bunnings", "temu", "shopify"):
            listing.external_data_object_json = ""
        listing.original_price_cents = 0
        listing.sale_price_cents = 0
    else:
        listing.validation_errors_json = None
        if _store_kind(store) == "reverb":
            price = data.get("sale_price")
            if price in (None, ""):
                price = data.get("price")
            if price in (None, ""):
                price = data.get("original_price")
            cents = int((_safe_decimal(price) * 100))
            listing.original_price_cents = cents
            listing.sale_price_cents = cents
            listing.external_data_object_json = reverb_listings.build_extras(data)
        elif _store_kind(store) == "etsy":
            price = data.get("sale_price")
            if price in (None, ""):
                price = data.get("price")
            if price in (None, ""):
                price = data.get("original_price")
            cents = int((_safe_decimal(price) * 100))
            listing.original_price_cents = cents
            listing.sale_price_cents = cents
            listing.external_data_object_json = etsy_listings.build_extras(data)
        elif _store_kind(store) == "mydeal":
            from .mydeal import products as mydeal_products

            listing.original_price_cents = mapper.dollars_to_cents(data.get("original_price"))
            listing.sale_price_cents = mapper.dollars_to_cents(data.get("sale_price"))
            listing.external_data_object_json = mydeal_products.build_extras(data)
        elif _store_kind(store) == "bunnings":
            from .bunnings import products as bunnings_products

            listing.original_price_cents = mapper.dollars_to_cents(data.get("original_price"))
            listing.sale_price_cents = mapper.dollars_to_cents(data.get("sale_price"))
            listing.external_data_object_json = bunnings_products.build_extras(data)
        elif _store_kind(store) == "temu":
            from .temu import products as temu_products

            price = data.get("sale_price")
            if price in (None, ""):
                price = data.get("price")
            if price in (None, ""):
                price = data.get("original_price")
            cents = int(_safe_decimal(price) * 100)
            listing.original_price_cents = cents
            listing.sale_price_cents = cents
            listing.external_data_object_json = temu_products.build_extras(data)
        elif _store_kind(store) == "shopify":
            from .shopify import products as shopify_products

            listing.sale_price_cents = int(_safe_decimal(listing.sale_price) * 100)
            listing.original_price_cents = int(_safe_decimal(listing.original_price) * 100)
            listing.external_data_object_json = shopify_products.build_extras(data, previous=listing)
        else:
            listing.original_price_cents = mapper.dollars_to_cents(data.get("original_price"))
            listing.sale_price_cents = mapper.dollars_to_cents(data.get("sale_price"))
            listing.external_data_object_json = mapper.build_external_data_object(data)
        if listing.action == ListingAction.MAPPED or keep_uploaded:
            listing.status = _uploaded_status(listing.environment)
        else:
            listing.status = ListingStatus.READY
    return errors


def create(user, store, data: dict, action: str = ListingAction.CREATE) -> StoreListing:
    if action not in (ListingAction.CREATE, ListingAction.MAPPED):
        action = ListingAction.CREATE
    # Same optional routing as bulk: Marketplace Name / Store Name may target
    # another of the user's stores.
    target_store, route_errors = template_routing.resolve_row_store(user, store, data or {})
    if route_errors:
        raise MarketplaceError(" ".join(route_errors))
    store = target_store
    if _store_kind(store) == "mydeal":
        from .mydeal import products as mydeal_products

        data = mydeal_products.prepare_single_row(data, store)
    environment = _listing_env(store)
    listing = StoreListing(user=user, store=store, environment=environment, action=action)
    _apply_fields(listing, data)
    _, variant_key = _resolve_keys(store, data)
    if variant_key and StoreListing.objects.filter(
        store=store, external_variant_key=variant_key, environment=environment,
    ).exists():
        raise MarketplaceError(
            f'A created product with SKU/variant "{variant_key}" already exists for this store.'
            + (
                ' Use Update to correct it, or Mapped if it is already on the marketplace.'
                if action == ListingAction.CREATE else ''
            )
        )
    _finalize_validation(listing, data)
    link_errors = _attach_mapped_listing(listing)
    if link_errors:
        merged = list(listing.validation_errors_json or []) + link_errors
        listing.validation_errors_json = merged
        listing.status = ListingStatus.VALIDATION_FAILED
    listing.save()
    return listing


def _align_sale_original_prices(data: dict) -> None:
    """If scraped sale is above original, raise original so edit can save.

    Inventory sync pushes those prices without re-validating. Pencil save
    used to fail 'Sale Price must be lower than or equal to Original Price'
    and drop the row out of Inventory.
    """
    orig = data.get("original_price")
    sale = data.get("sale_price")
    try:
        orig_d = Decimal(str(orig)) if orig not in (None, "") else None
        sale_d = Decimal(str(sale)) if sale not in (None, "") else None
    except (InvalidOperation, TypeError, ValueError):
        return
    if orig_d is not None and sale_d is not None and sale_d > orig_d:
        data["original_price"] = sale_d


def _humanize_lasoo_error(message: str) -> str:
    text = (message or "").strip()
    low = text.lower()
    if "reading 'map'" in low or "cannot read properties of undefined" in low:
        return (
            "Lasoo could not process this listing (Connect API error). "
            "The listing was not changed on Lasoo."
        )
    return text or "Lasoo request failed."


def update(listing: StoreListing, data: dict) -> StoreListing:
    """Save listing fields locally, then push to Lasoo when it was already uploaded.

    Editing a Create listing used to reset status to ``ready`` (local-only), so
    Lasoo never received title/price/image changes. Uploaded Lasoo rows are
    now kept on-marketplace and re-sent via Variants_BulkUpsert.
    """
    was_on_marketplace = _was_on_marketplace(listing)
    data = dict(data or {})
    if was_on_marketplace and _store_kind(listing.store) == "lasoo":
        _align_sale_original_prices(data)
    if _store_kind(listing.store) == "mydeal":
        from .mydeal import products as mydeal_products

        data = mydeal_products.prepare_single_row(data, listing.store)
    _apply_fields(listing, data)
    if was_on_marketplace:
        errors = _validate_listing(listing.store, data)
        if errors:
            raise MarketplaceError(" ".join(errors))
    _finalize_validation(listing, data, keep_uploaded=was_on_marketplace)
    link_errors = _attach_mapped_listing(listing)
    if link_errors:
        merged = list(listing.validation_errors_json or []) + link_errors
        listing.validation_errors_json = merged
        listing.status = ListingStatus.VALIDATION_FAILED
    if not was_on_marketplace:
        listing.marketplace_response_json = None
    listing.save()
    if link_errors and _store_kind(listing.store) == "lasoo":
        raise MarketplaceError(link_errors[0])
    if (
        was_on_marketplace
        and listing.status != ListingStatus.VALIDATION_FAILED
        and _store_kind(listing.store) == "lasoo"
    ):
        sku = (listing.sku or listing.external_variant_key or "").strip()
        # Mapped rows were already confirmed in _attach_mapped_listing.
        if listing.action != ListingAction.MAPPED:
            searched = _search_lasoo_listing(listing.store, listing)
            if not searched.get("ok"):
                raise MarketplaceError(
                    searched.get("message")
                    or f'Could not verify SKU "{sku}" on Lasoo Connect. Saved here but not pushed.'
                )
            if not searched.get("found"):
                msg = NOT_IN_CONNECT_PUSH.format(sku=sku)
                listing.status = ListingStatus.FAILED
                listing.validation_errors_json = [msg]
                listing.save(update_fields=["status", "validation_errors_json", "updated_at"])
                raise MarketplaceError(msg)
        pub = _publish_lasoo(listing.user, listing.store, [listing])
        listing.refresh_from_db()
        if not pub.get("ok"):
            raise MarketplaceError(
                _humanize_lasoo_error(
                    pub.get("message")
                    or "Lasoo did not accept the listing update. It was saved here but not on the marketplace."
                )
            )
    if (
        was_on_marketplace
        and listing.status != ListingStatus.VALIDATION_FAILED
        and _store_kind(listing.store) == "bunnings"
    ):
        from .bunnings import products as bunnings_products

        pub = bunnings_products.publish_listings(listing.user, listing.store, [listing])
        listing.refresh_from_db()
        if not pub.get("ok"):
            raise MarketplaceError(
                pub.get("message")
                or "Bunnings did not accept the listing update. It was saved here but not on the marketplace."
            )
    return listing


def _looks_like_reverb_listing_id(value: str) -> bool:
    text = (value or "").strip()
    return len(text) >= 32 and "-" in text


def _resolve_reverb_listing_id(adapter, listing: StoreListing) -> str:
    """Prefer stored Reverb listing UUID; otherwise look up by SKU (live + draft)."""
    lid = (listing.external_product_key or "").strip()
    sku = (listing.sku or listing.external_variant_key or "").strip()
    if lid and _looks_like_reverb_listing_id(lid) and lid != sku:
        return lid
    if sku:
        found = adapter.lookup_listing_by_sku(sku)
        if found:
            return str(found).strip()
    if lid and lid != sku:
        return lid
    return ""


def _attach_mapped_listing(listing: StoreListing) -> list[str]:
    """Confirm Mapped rows exist on the marketplace before marking uploaded.

    Reverb / Etsy: look up listing id by SKU.
    Lasoo: Variants_Search must return this product/variant key. HTTP 200 with
    an empty catalog is not a match — those rows stay validation_failed.
    """
    store = listing.store
    kind = _store_kind(store)
    if listing.action != ListingAction.MAPPED:
        return []
    sku = (listing.sku or listing.external_variant_key or "").strip()
    if kind == "lasoo":
        if not sku:
            return ["SKU is required to map a Lasoo listing."]
        searched = _search_lasoo_listing(store, listing)
        if not searched.get("ok"):
            return [
                searched.get("message")
                or f'Could not verify SKU "{sku}" on Lasoo Connect.'
            ]
        if not searched.get("found"):
            return [NOT_IN_CONNECT_MAPPED.format(sku=sku)]
        warnings = searched.get("mapping_errors") or []
        if warnings:
            listing.validation_errors_json = warnings
        return []
    if kind not in ("reverb", "etsy", "bunnings", "temu", "shopify"):
        return []
    if not sku:
        return [f"SKU is required to map a {kind.title()} listing."]
    if kind == "shopify":
        from .shopify import products as shopify_products

        try:
            found = shopify_products.lookup_sku(store, sku)
        except MarketplaceError as exc:
            return [str(exc) or "Could not look up SKU on Shopify."]
        if not found:
            return [
                f'No variant with SKU "{sku}" was found on Shopify. '
                "Mapped is for products already on the marketplace — use Create for new ones."
            ]
        extras = shopify_products.parse_extras(listing) or {"marketplace": "shopify", "publish_status": "draft", "tags": ""}
        extras["product_id"] = found["product_id"]
        extras["variant_id"] = found["variant_id"]
        listing.external_data_object_json = json.dumps(extras)
        return []
    if kind == "temu":
        from .temu import products as temu_products

        try:
            found = temu_products.lookup_sku(store, sku)
        except MarketplaceError as exc:
            return [str(exc) or "Could not look up SKU on Temu."]
        if not found:
            return [
                f'No product with SKU "{sku}" was found on Temu. '
                "Mapped is for products already on the marketplace — use Create for new ones."
            ]
        listing.external_product_key = (
            str(found.get("out_sku_sn") or "").strip()
            or listing.external_product_key
            or sku
        )
        goods_id = str(found.get("goods_id") or "").strip()
        if goods_id:
            extras = temu_products.parse_extras(listing)
            extras["marketplace"] = "temu"
            extras["goods_id"] = goods_id
            listing.external_data_object_json = json.dumps(extras)
        return []
    if kind == "bunnings":
        from .bunnings import products as bunnings_products

        try:
            offer = bunnings_products.lookup_offer(store, sku)
        except MarketplaceError as exc:
            return [str(exc) or "Could not look up SKU on Bunnings."]
        if not offer:
            return [
                f'No offer with SKU "{sku}" was found on Bunnings. '
                "Mapped is for products already on the marketplace — use Create for new ones."
            ]
        listing.external_product_key = str(
            offer.get("product_id") or offer.get("shop_sku") or sku
        ).strip()
        return []
    label = "Reverb" if kind == "reverb" else "Etsy"
    try:
        adapter = get_adapter(store)
        lid = adapter.lookup_listing_by_sku(sku)
    except (ReverbAPIError, EtsyAPIError) as exc:
        return [f"Could not look up SKU on {label}: {exc}"]
    if not lid:
        return [
            f'No listing with SKU "{sku}" was found on {label}. '
            "Mapped is for products already on the marketplace — use Create for new ones."
        ]
    listing.external_product_key = str(lid).strip()
    return []


def _attach_reverb_mapped_listing(listing: StoreListing) -> list[str]:
    """Backward-compatible alias."""
    return _attach_mapped_listing(listing)


def _end_listing_on_marketplace(store, listing: StoreListing) -> bool:
    """End/delete the listing on the marketplace if present. Returns True if removed.

    Always attempts a marketplace lookup by id/SKU so leftover drafts from failed
    publishes are cleaned up. Missing marketplace rows are treated as success.
    """
    kind = marketplace_kind(store.marketplace)
    if kind == "lasoo":
        environment = listing.environment or store.lasoo_environment or Environment.STAGING
        client = LasooClient(store, environment)
        key = (listing.external_variant_key or listing.sku or "").strip()
        product_key = (listing.external_product_key or key).strip()
        sku = (listing.sku or key).strip()
        if not key:
            return False
        removed = delete_connect_variants(
            client,
            [{"product_key": product_key, "variant_key": key, "sku": sku}],
        )
        return removed > 0
    if kind == "reverb":
        adapter = get_adapter(store)
        try:
            lid = _resolve_reverb_listing_id(adapter, listing)
        except ReverbAPIError as exc:
            raise MarketplaceError(str(exc) or "Could not look up Reverb listing.") from exc
        if not lid:
            return False
        try:
            adapter.delete_product(lid)
            return True
        except ReverbAPIError as exc:
            code = getattr(exc, "status_code", None)
            msg = str(exc or "").lower()
            if code == 404 or "not found" in msg or "no longer" in msg:
                return False
            raise MarketplaceError(
                str(exc) or "Could not end the listing on Reverb."
            ) from exc
    if kind == "mydeal":
        return _end_mydeal_listing(store, listing)
    if kind == "bunnings":
        from .bunnings import products as bunnings_products

        return bunnings_products.end_listing(store, listing)
    if kind == "temu":
        from .temu import products as temu_products

        return temu_products.end_listing(store, listing)
    if kind == "shopify":
        from .shopify import products as shopify_products

        return shopify_products.end_listing(store, listing)
    if kind == "etsy":
        adapter = get_adapter(store)
        lid = (listing.external_product_key or "").strip()
        sku = (listing.sku or listing.external_variant_key or "").strip()
        if not lid or lid == sku or not etsy_listings.looks_like_etsy_listing_id(lid):
            try:
                lid = adapter.lookup_listing_by_sku(sku) or lid
            except EtsyAPIError as exc:
                raise MarketplaceError(str(exc) or "Could not look up Etsy listing.") from exc
        if not lid or not etsy_listings.looks_like_etsy_listing_id(str(lid)):
            return False
        try:
            adapter.delete_product(str(lid))
            return True
        except EtsyAPIError as exc:
            code = getattr(exc, "status_code", None)
            msg = str(exc or "").lower()
            if code == 404 or "not found" in msg:
                return False
            raise MarketplaceError(str(exc) or "Could not delete the listing on Etsy.") from exc
    # Unsupported marketplace — local-only delete.
    return False


def _mydeal_delete_item(listing) -> dict | None:
    """Ids for a MyDeal quantity-zero + NotLive call. Parent SKU is the product id."""
    sku = (getattr(listing, "sku", None) or getattr(listing, "external_variant_key", None) or "").strip()
    if not sku:
        return None
    parent = (getattr(listing, "external_product_key", None) or "").strip() or sku
    variant = (getattr(listing, "external_variant_key", None) or sku).strip() or sku
    return {
        "sku": parent,
        "external_product_id": parent,
        "buyable_sku": sku,
        "external_buyable_id": variant,
    }


def _mydeal_result_absent(result) -> bool:
    msg = (getattr(result, "message", None) or "").lower()
    status = getattr(result, "status", 0) or 0
    return status == 404 or "not found" in msg or "does not exist" in msg or "no product" in msg


def _mydeal_unconfigured(exc: BaseException) -> bool:
    msg = str(exc or "").lower()
    return "not configured" in msg or "no sandbox" in msg or "no production" in msg


def _mark_mydeal_template_discontinued(store, items: list[dict]) -> None:
    """Flag Big W / MyDeal inventory-template rows so the next CSV sends stock 0."""
    from catalog.mydeal_templates import mark_inventory_discontinued

    skus = []
    for item in items:
        if not isinstance(item, dict):
            continue
        skus.extend((
            item.get("sku"),
            item.get("buyable_sku"),
            item.get("external_product_id"),
            item.get("external_buyable_id"),
        ))
    mark_inventory_discontinued(store, skus, discontinued=True)


def _end_mydeal_items(store, items: list[dict]) -> int:
    """Zero MyDeal quantity, then set ListingStatus=NotLive.

    Upload-template stores have no product API. Those deletes still mark the
    inventory template discontinued so the downloaded Big W file has stock 0.
    Missing credentials or a missing product do not raise. Any other API error
    raises so the Hub row is kept.
    """
    cleaned = [
        item for item in (items or [])
        if isinstance(item, dict) and str(item.get("sku") or "").strip()
    ]
    if not cleaned:
        return 0
    _mark_mydeal_template_discontinued(store, cleaned)
    method = (getattr(store, "mydeal_setup_method", None) or "upload").strip().lower()
    if method != "api":
        return 0
    try:
        from .mydeal.client import MyDealClient

        client = MyDealClient(store)
        zero = client.zero_quantity(cleaned)
    except MarketplaceError as exc:
        if _mydeal_unconfigured(exc):
            return 0
        raise
    if not getattr(zero, "ok", False) and not _mydeal_result_absent(zero):
        raise MarketplaceError(getattr(zero, "message", None) or "Could not set MyDeal inventory to 0.")
    try:
        result = client.end_listings(cleaned)
    except MarketplaceError as exc:
        if _mydeal_unconfigured(exc):
            return 0
        raise
    if getattr(result, "ok", False):
        return len(cleaned)
    if _mydeal_result_absent(result):
        return 0
    raise MarketplaceError(getattr(result, "message", None) or "Could not end MyDeal listings.")


def _end_mydeal_listing(store, listing: StoreListing) -> bool:
    """Zero inventory and set ListingStatus=NotLive (API-mode stores)."""
    item = _mydeal_delete_item(listing)
    if not item:
        return False
    return _end_mydeal_items(store, [item]) > 0


def delete(user, store, listing: StoreListing) -> dict:
    """Delete a listing from the marketplace (if present) and then from this app.

    Live behavior: one delete removes both sides. If the SKU is not on the
    marketplace, local delete still proceeds. If Lasoo Connect still has the
    SKU after BulkDelete, this raises and the Hub row is kept.
    """
    marketplace_deleted = False
    kind = marketplace_kind(store.marketplace)
    if kind in ("lasoo", "reverb", "mydeal", "bunnings", "temu", "shopify"):
        marketplace_deleted = _end_listing_on_marketplace(store, listing)
    variant_key = listing.external_variant_key
    listing.delete()
    return {
        "ok": True,
        "variant_key": variant_key,
        "marketplace_deleted": marketplace_deleted,
    }


def _keys_from_upload_rows(upload: ListingUpload) -> list[str]:
    """Collect SKU / variant keys referenced by an upload history row."""
    keys: list[str] = []
    seen: set[str] = set()
    rows = upload.rows_json if isinstance(upload.rows_json, list) else []
    for r in rows:
        for field in ("sku", "variant_key"):
            val = (r.get(field) or "").strip() if isinstance(r, dict) else ""
            if val and val not in seen:
                seen.add(val)
                keys.append(val)
    return keys


def _delete_listings_marketplace(store, listings: list) -> int:
    """Remove listings from Lasoo/Reverb/MyDeal/Bunnings/Temu. Returns marketplace removals count."""
    if not listings:
        return 0
    kind = marketplace_kind(store.marketplace)
    if kind == "lasoo":
        items = []
        for listing in listings:
            variant_key = (listing.external_variant_key or listing.sku or "").strip()
            if not variant_key:
                continue
            sku = (listing.sku or variant_key).strip()
            product_key = (listing.external_product_key or variant_key).strip()
            items.append({
                "product_key": product_key,
                "variant_key": variant_key,
                "sku": sku,
            })
        if not items:
            return 0
        environment = (
            listings[0].environment
            or store.lasoo_environment
            or Environment.STAGING
        )
        client = LasooClient(store, environment)
        return delete_connect_variants(client, items)
    if kind == "mydeal":
        items = []
        for listing in listings:
            item = _mydeal_delete_item(listing)
            if item:
                items.append(item)
        return _end_mydeal_items(store, items)
    removed = 0
    for listing in listings:
        if _end_listing_on_marketplace(store, listing):
            removed += 1
    return removed


def delete_upload(
    user,
    store,
    upload: ListingUpload,
    *,
    delete_system: bool = False,
    delete_marketplace: bool = False,
) -> dict:
    """Delete an Upload history entry and its listings from app + marketplace.

    Live behavior: deleting an upload always removes matching listings from this
    app and ends them on the marketplace when present. ``delete_system`` /
    ``delete_marketplace`` are accepted for API compatibility but both mean
    full live delete when either is true; history-only when both are false.
    """
    live_delete = bool(delete_system or delete_marketplace)

    listings_deleted = 0
    marketplace_deleted = 0
    if live_delete:
        keys = _keys_from_upload_rows(upload)
        listings = []
        if keys:
            listings = list(
                StoreListing.objects.filter(store=store).filter(
                    Q(sku__in=keys) | Q(external_variant_key__in=keys)
                )
            )
        if listings:
            marketplace_deleted = _delete_listings_marketplace(store, listings)
        listings_deleted = len(listings)
        for listing in listings:
            listing.delete()

    upload_id = str(upload.id)
    if upload.source_file:
        try:
            upload.source_file.delete(save=False)
        except Exception:  # noqa: BLE001
            logger.warning("Could not delete listing upload file for %s", upload_id)
    upload.delete()
    return {
        "ok": True,
        "upload_id": upload_id,
        "listings_deleted": listings_deleted,
        "marketplace_deleted": marketplace_deleted,
        "delete_system": live_delete,
        "delete_marketplace": live_delete,
    }


def _listing_to_data(listing: StoreListing) -> dict:
    if _store_kind(listing.store) == "shopify":
        from .shopify import products as shopify_products

        extras = shopify_products.parse_extras(listing)
        data = _generic_listing_data(listing)
        data["publish_status"] = extras.get("publish_status") or "draft"
        data["tags"] = extras.get("tags") or ""
        return data
    if _store_kind(listing.store) == "reverb":
        return reverb_listings.listing_to_data(listing)
    if _store_kind(listing.store) == "etsy":
        return etsy_listings.listing_to_data(listing)
    if _store_kind(listing.store) == "mydeal":
        from .mydeal import products as mydeal_products

        extras = mydeal_products.parse_extras(listing)
        return {
            "product_key": listing.external_product_key,
            "variant_key": listing.external_variant_key,
            "title": listing.title,
            "description": listing.description,
            "brand": listing.brand,
            "category": listing.category,
            "sku": listing.sku or listing.external_variant_key,
            "barcode": listing.barcode,
            "options": listing.options,
            "option_1_name": listing.option_1_name,
            "option_1_value": listing.option_1_value,
            "option_2_name": listing.option_2_name,
            "option_2_value": listing.option_2_value,
            "option_3_name": listing.option_3_name,
            "option_3_value": listing.option_3_value,
            "option_4_name": listing.option_4_name,
            "option_4_value": listing.option_4_value,
            "variation_image_url": listing.variation_image_url,
            "vendor_url": listing.vendor_url,
            "vendor_id": listing.vendor_id,
            "source_vendor_code": listing.source_vendor_code,
            "vendor_name": listing.source_vendor_code,
            "image_urls": listing.image_urls,
            "inventory": listing.inventory,
            "infinite_quantity": listing.infinite_quantity,
            "original_price": listing.original_price,
            "sale_price": listing.sale_price,
            **extras,
        }
    if _store_kind(listing.store) == "temu":
        from .temu import products as temu_products

        extras = temu_products.parse_extras(listing)
        return {
            "product_key": listing.external_product_key,
            "variant_key": listing.external_variant_key,
            "title": listing.title,
            "description": listing.description,
            "brand": listing.brand,
            "category": listing.category,
            "cat_id": listing.category,
            "sku": listing.sku or listing.external_variant_key,
            "barcode": listing.barcode,
            "options": listing.options,
            "option_1_name": listing.option_1_name,
            "option_1_value": listing.option_1_value,
            "option_2_name": listing.option_2_name,
            "option_2_value": listing.option_2_value,
            "option_3_name": listing.option_3_name,
            "option_3_value": listing.option_3_value,
            "variation_image_url": listing.variation_image_url,
            "vendor_url": listing.vendor_url,
            "vendor_id": listing.vendor_id,
            "source_vendor_code": listing.source_vendor_code,
            "vendor_name": listing.source_vendor_code,
            "image_urls": listing.image_urls,
            "inventory": listing.inventory,
            "infinite_quantity": listing.infinite_quantity,
            "original_price": listing.original_price,
            "sale_price": listing.sale_price,
            **extras,
        }
    if _store_kind(listing.store) == "bunnings":
        from .bunnings import products as bunnings_products

        extras = bunnings_products.parse_extras(listing)
        return {
            "product_key": listing.external_product_key,
            "variant_key": listing.external_variant_key,
            "title": listing.title,
            "description": listing.description,
            "brand": listing.brand,
            "category": listing.category,
            "sku": listing.sku or listing.external_variant_key,
            "barcode": listing.barcode,
            "gtin": extras.get("gtin") or listing.barcode,
            "options": listing.options,
            "option_1_name": listing.option_1_name,
            "option_1_value": listing.option_1_value,
            "option_2_name": listing.option_2_name,
            "option_2_value": listing.option_2_value,
            "option_3_name": listing.option_3_name,
            "option_3_value": listing.option_3_value,
            "option_4_name": listing.option_4_name,
            "option_4_value": listing.option_4_value,
            "variation_image_url": listing.variation_image_url,
            "vendor_url": listing.vendor_url,
            "vendor_id": listing.vendor_id,
            "source_vendor_code": listing.source_vendor_code,
            "vendor_name": listing.source_vendor_code,
            "image_urls": listing.image_urls,
            "inventory": listing.inventory,
            "infinite_quantity": listing.infinite_quantity,
            "original_price": listing.original_price,
            "sale_price": listing.sale_price,
            **extras,
        }
    return {
        "product_key": listing.external_product_key,
        "variant_key": listing.external_variant_key,
        "title": listing.title,
        "description": listing.description,
        "brand": listing.brand,
        "category": listing.category,
        "sku": listing.sku or listing.external_variant_key,
        "barcode": listing.barcode,
        "options": listing.options,
        "option_1_name": listing.option_1_name,
        "option_1_value": listing.option_1_value,
        "option_2_name": listing.option_2_name,
        "option_2_value": listing.option_2_value,
        "option_3_name": listing.option_3_name,
        "option_3_value": listing.option_3_value,
        "option_4_name": listing.option_4_name,
        "option_4_value": listing.option_4_value,
        "variation_image_url": listing.variation_image_url,
        "vendor_url": listing.vendor_url,
        "vendor_id": listing.vendor_id,
        "source_vendor_code": listing.source_vendor_code,
        "vendor_name": listing.source_vendor_code,
        "image_urls": listing.image_urls,
        "inventory": listing.inventory,
        "infinite_quantity": listing.infinite_quantity,
        "original_price": listing.original_price,
        "sale_price": listing.sale_price,
    }


def _generic_listing_data(listing: StoreListing) -> dict:
    """Plain field dict shared by marketplaces without their own extras shape."""
    return {
        "product_key": listing.external_product_key,
        "variant_key": listing.external_variant_key,
        "title": listing.title,
        "description": listing.description,
        "brand": listing.brand,
        "category": listing.category,
        "sku": listing.sku or listing.external_variant_key,
        "barcode": listing.barcode,
        "options": listing.options,
        **{f"option_{i}_{part}": getattr(listing, f"option_{i}_{part}") for i in (1, 2, 3, 4) for part in ("name", "value")},
        "variation_image_url": listing.variation_image_url,
        "vendor_url": listing.vendor_url,
        "vendor_id": listing.vendor_id,
        "source_vendor_code": listing.source_vendor_code,
        "vendor_name": listing.source_vendor_code,
        "image_urls": listing.image_urls,
        "inventory": listing.inventory,
        "infinite_quantity": listing.infinite_quantity,
        "original_price": listing.original_price,
        "sale_price": listing.sale_price,
    }


def _resolve_file_action(rows: list[dict], requested: str) -> str:
    """A file must use exactly one action: from the Action column or the
    action chosen in the UI. Mixed-action files are rejected."""
    row_actions = {r.get("action") for r in rows if r.get("action")}
    return _coerce_file_action(requested, row_actions)


def _coerce_file_action(requested: str, row_actions) -> str:
    """UI Delete from system vs marketplace wins when the file is also a delete."""
    requested = (requested or "").strip().lower()
    cleaned = {a for a in (row_actions or set()) if a}
    if len(cleaned) > 1:
        raise MarketplaceError(
            "Use one action per file. This file mixes: "
            + ", ".join(sorted(cleaned)) + "."
        )
    from_file = next(iter(cleaned), "")
    if from_file and from_file not in FILE_ACTIONS:
        from_file = ""
    if requested and requested not in FILE_ACTIONS:
        requested = ""
    if requested in DELETE_FILE_ACTIONS and (not from_file or from_file in DELETE_FILE_ACTIONS):
        return requested
    action = from_file or requested or ListingAction.CREATE
    if action not in FILE_ACTIONS:
        action = ListingAction.CREATE
    if requested and from_file and action != requested:
        raise MarketplaceError(
            f'You selected the "{requested}" action but the file\'s Action column says "{from_file}". '
            "Use one action per file."
        )
    return action


def _bulk_delete(
    user,
    store,
    filename: str,
    rows: list[dict],
    upload: ListingUpload | None = None,
    *,
    on_marketplace: bool = True,
) -> dict:
    """Delete listings by SKU. Marketplace delete is one batched call, then Hub rows are removed."""
    preview, deleted = [], 0
    to_delete = []
    action = ListingAction.DELETE if on_marketplace else ListingAction.DELETE_SYSTEM
    for row in rows:
        sku = (row.get("sku") or "").strip()
        row_result = {
            "row_number": row.get("row_number"),
            "sku": sku,
            "variant_key": sku,
            "errors": [],
            "valid": True,
            "imported": False,
        }
        if not sku:
            row_result["errors"] = ["SKU is required to delete a listing."]
            row_result["valid"] = False
            preview.append(row_result)
            continue
        listing = (
            StoreListing.objects.filter(store=store)
            .filter(Q(sku=sku) | Q(external_variant_key=sku))
            .first()
        )
        if not listing:
            message = f'No listing found with SKU "{sku}".'
            if on_marketplace and _store_kind(store) == "mydeal":
                message += ' If it is only on MyDeal, choose "Not mapped (on MyDeal only)".'
            row_result["errors"] = [message]
            row_result["valid"] = False
            preview.append(row_result)
            continue
        to_delete.append((listing, row_result))
        preview.append(row_result)

    listings = [listing for listing, _row in to_delete]
    if on_marketplace and listings:
        try:
            _delete_listings_marketplace(store, listings)
        except MarketplaceError as exc:
            err = str(exc)
            for _listing, row_result in to_delete:
                row_result["errors"] = [err]
                row_result["valid"] = False
            error_rows = sum(1 for r in preview if not r["valid"])
            _finish_file_upload(
                upload,
                user=user, store=store,
                action=action,
                filename=filename,
                total=len(rows), success=0, errors=error_rows,
                rows=preview,
                message=err[:500],
            )
            return {"total_rows": len(rows), "imported": 0, "action": action, "rows": preview}

    for listing, row_result in to_delete:
        listing.delete()
        row_result["imported"] = True
        deleted += 1
        if upload is not None and deleted % 50 == 0:
            _touch_upload_progress(
                upload,
                processed=len(preview),
                success=deleted,
                errors=sum(1 for r in preview if not r["valid"]),
                total=len(rows),
            )

    error_rows = sum(1 for r in preview if not r["valid"])
    if on_marketplace:
        message = f"Deleted {deleted} listing(s) from this app and the marketplace." if deleted else ""
    else:
        message = f"Deleted {deleted} listing(s) from this app." if deleted else ""
    _finish_file_upload(
        upload,
        user=user, store=store,
        action=action,
        filename=filename,
        total=len(rows), success=deleted, errors=error_rows,
        rows=preview,
        message=message,
    )
    return {"total_rows": len(rows), "imported": deleted, "action": action, "rows": preview}


def _bulk_delete_mydeal_unmapped(
    user,
    store,
    filename: str,
    rows: list[dict],
    upload: ListingUpload | None = None,
) -> dict:
    """Delete MyDeal products that are not mapped in this app."""
    from .mydeal.unmapped_delete import delete_unmapped_rows

    action = ListingAction.DELETE

    def _progress(done, ok, failed):
        _touch_upload_progress(
            upload, processed=done, success=ok, errors=failed, total=len(rows),
        )

    preview, deleted, message = delete_unmapped_rows(store, rows, progress=_progress)
    error_rows = sum(1 for r in preview if not r["valid"])
    _finish_file_upload(
        upload,
        user=user, store=store,
        action=action,
        filename=filename,
        total=len(rows), success=deleted, errors=error_rows,
        rows=preview,
        message=message,
    )
    return {"total_rows": len(rows), "imported": deleted, "action": action, "rows": preview}


def _checked_delete_scope(store, file_action: str, delete_scope: str) -> str:
    from .mydeal.unmapped_delete import DELETE_SCOPE_UNMAPPED, normalize_delete_scope

    scope = normalize_delete_scope(delete_scope)
    if scope != DELETE_SCOPE_UNMAPPED:
        return scope
    if _store_kind(store) != "mydeal":
        raise MarketplaceError('"Not mapped (on MyDeal only)" is only for MyDeal stores.')
    if file_action != ListingAction.DELETE:
        raise MarketplaceError(
            '"Not mapped (on MyDeal only)" works with the "Delete from the marketplace" action.'
        )
    return scope


def bulk_import(
    user, store, filename: str, content: bytes, action: str = "",
    upload: ListingUpload | None = None,
    delete_scope: str = "",
) -> dict:
    """Import listings from a CSV/XLSX template. One action per file:
    Create, Mapped, Delete from marketplace, or Delete from system.
    Invalid Create/Mapped rows are saved with validation_failed status so they
    show under the Error filter on Created products.

    Optional template columns Vendor Name / Marketplace Name / Store Name are
    validated and used for routing (Store Name may target another of the user's
    stores).
    """
    rows = csv_import.parse_upload(filename, content)
    if not rows:
        raise MarketplaceError("No data rows found in the uploaded file.")
    duplicate_child = {}
    if _store_kind(store) == "mydeal":
        from .mydeal import products as mydeal_products

        rows = mydeal_products.prepare_import_rows(rows)
        duplicate_child = mydeal_products.duplicate_child_sku_errors(rows)
    elif _store_kind(store) in ("temu", "shopify"):
        from .temu import products as temu_products

        duplicate_child = temu_products.duplicate_child_sku_errors(rows)

    file_action = _resolve_file_action(rows, action)
    if _checked_delete_scope(store, file_action, delete_scope) == "unmapped":
        return _bulk_delete_mydeal_unmapped(user, store, filename, rows, upload=upload)
    if file_action in DELETE_FILE_ACTIONS:
        return _bulk_delete(
            user, store, filename, rows, upload=upload,
            on_marketplace=(file_action == ListingAction.DELETE),
        )

    preview, imported, error_rows = [], 0, 0
    # Activity is recorded against the UI store; rows may land on other stores.
    activity_store = store
    for index, row in enumerate(rows):
        target_store, route_errors = template_routing.resolve_row_store(user, store, row)
        field_errors = _validate_listing(target_store, row)
        errors = list(route_errors) + list(field_errors)
        dup = duplicate_child.get(index)
        if dup:
            errors.append(dup)
        row_result = {
            "row_number": row.get("row_number"),
            "sku": row.get("sku", ""),
            "variant_key": row.get("variant_key") or row.get("sku", ""),
            "store_name": getattr(target_store, "name", "") or "",
            "errors": errors,
            "valid": not errors,
            "imported": False,
            # Full input row for export (template columns + Status).
            "fields": csv_import.snapshot_row_fields({
                **row,
                "store_name": row.get("store_name") or getattr(target_store, "name", "") or "",
                "marketplace_name": row.get("marketplace_name") or (
                    getattr(getattr(target_store, "marketplace", None), "name", None) or ""
                ),
                "action": file_action,
            }),
        }

        environment = _listing_env(target_store)
        _, variant_key = _resolve_keys(target_store, row)
        if not variant_key:
            # Nothing to upsert by; keep the row purely in the upload report.
            error_rows += 1
            preview.append(row_result)
            continue

        if index in duplicate_child:
            error_rows += 1
            preview.append(row_result)
            continue

        existing = StoreListing.objects.filter(
            store=target_store, external_variant_key=variant_key, environment=environment,
        ).first()
        if file_action == ListingAction.UPDATE:
            if existing is None:
                row_result["valid"] = False
                row_result["errors"] = [
                    f'No created product with SKU "{variant_key}". Use Create for a new product.'
                ]
                error_rows += 1
                preview.append(row_result)
                continue
            if existing.status in ON_MARKETPLACE_STATUSES or existing.last_uploaded_at:
                row_result["valid"] = False
                row_result["errors"] = [
                    f'SKU "{variant_key}" is already on the marketplace. '
                    "Edit it from Inventory management."
                ]
                error_rows += 1
                preview.append(row_result)
                continue
            listing = existing
            listing.action = ListingAction.CREATE
        elif file_action == ListingAction.CREATE and existing and not errors:
            row_result["valid"] = False
            row_result["errors"] = [
                f'A listing with SKU "{variant_key}" already exists. '
                'Use Update to correct it, or Mapped if it is already on the marketplace.'
            ]
            error_rows += 1
            preview.append(row_result)
            continue
        else:
            listing = existing or StoreListing(
                user=user, store=target_store,
                external_variant_key=variant_key,
                external_product_key=variant_key,
                environment=environment,
            )
            listing.action = file_action
        _apply_fields(listing, row)
        _finalize_validation(listing, row)
        if file_action == ListingAction.UPDATE:
            listing.action = ListingAction.CREATE
            listing.marketplace_response_json = None
        link_errors = _attach_mapped_listing(listing)
        if link_errors:
            merged = list(listing.validation_errors_json or []) + link_errors
            listing.validation_errors_json = merged
            listing.status = ListingStatus.VALIDATION_FAILED
            errors = list(errors) + link_errors
            row_result["errors"] = errors
            row_result["valid"] = False
        if route_errors:
            merged = list(route_errors) + list(listing.validation_errors_json or [])
            listing.validation_errors_json = merged
            listing.status = ListingStatus.VALIDATION_FAILED
        listing.save()
        if errors:
            # Persisted with validation_failed status -> Error filter on Created products.
            error_rows += 1
        else:
            imported += 1
            row_result["imported"] = True
        preview.append(row_result)
        if upload is not None and len(preview) % 50 == 0:
            _touch_upload_progress(
                upload,
                processed=len(preview),
                success=imported,
                errors=error_rows,
                total=len(rows),
            )

    finished = _finish_file_upload(
        upload,
        user=user, store=activity_store,
        action=file_action,
        filename=filename,
        total=len(rows), success=imported, errors=error_rows,
        rows=preview,
        message=(
            f"Updated {imported} of {len(rows)} product(s). Publish them to send the corrections."
            if file_action == ListingAction.UPDATE
            else f"Imported {imported} of {len(rows)} row(s)."
        ),
    )
    if upload is not None and error_rows == 0 and imported:
        _queue_bunnings_file_status(user, activity_store, finished)
    return {"total_rows": len(rows), "imported": imported, "action": file_action, "rows": preview}


def queue_bulk_import(
    user, store, filename: str, content: bytes, action: str = "", delete_scope: str = "",
) -> dict:
    """Accept a listing template, show it as Pending, process on the ingest worker."""
    try:
        info = csv_import.inspect_upload(filename, content)
    except ValueError as exc:
        raise MarketplaceError(str(exc)) from exc

    requested = (action or "").strip().lower()
    row_actions = info.get("actions") or set()
    file_action = _coerce_file_action(requested, row_actions)
    scope = _checked_delete_scope(store, file_action, delete_scope)

    upload = ListingUpload.objects.create(
        user=user,
        store=store,
        filename=(filename or "upload.csv")[:500],
        source=ListingUpload.Source.FILE,
        action=file_action,
        status=ListingUpload.Status.PENDING,
        total_rows=int(info.get("data_rows") or 0),
        processed_rows=0,
        message="File received. Processing in the background.",
    )
    safe_name = (filename or "upload.csv").replace("\\", "/").split("/")[-1][:200] or "upload.csv"
    upload.source_file.save(safe_name, ContentFile(content), save=True)

    from .tasks import ingest_listing_bulk_upload

    try:
        if scope:
            ingest_listing_bulk_upload.delay(str(upload.id), file_action, scope)
        else:
            ingest_listing_bulk_upload.delay(str(upload.id), file_action)
    except Exception as exc:  # noqa: BLE001
        logger.exception("Failed to enqueue listing bulk import upload=%s", upload.id)
        upload.status = ListingUpload.Status.FAILED
        upload.message = (
            f"Could not queue file processing ({exc!s}). "
            "Confirm Celery workers listen to the ingest queue and Redis is reachable, then retry."
        )[:2000]
        upload.save(update_fields=["status", "message"])
        raise MarketplaceError(upload.message) from exc

    return {
        "async": True,
        "status": upload.status,
        "upload_id": str(upload.id),
        "total_rows": upload.total_rows,
        "imported": 0,
        "action": file_action,
        "message": (
            "File received. Upload history shows Pending while the file is processed. "
            "If any rows fail, download the Excel error file from that row."
        ),
        "rows": [],
    }


def run_queued_bulk_import(upload_id: str, action: str = "", delete_scope: str = "") -> dict:
    """Worker entry: import a previously queued listing file."""
    ensure_db_connection()
    upload = (
        ListingUpload.objects.select_related("store", "store__marketplace", "user")
        .filter(pk=upload_id)
        .first()
    )
    if upload is None:
        return {"ok": False, "error": "not_found"}
    if upload.status not in (ListingUpload.Status.PENDING, ListingUpload.Status.PROCESSING):
        return {"ok": True, "status": upload.status, "skipped": True}

    upload.status = ListingUpload.Status.PENDING
    upload.message = "Processing…"
    upload.save(update_fields=["status", "message"])

    try:
        if not upload.source_file:
            raise MarketplaceError("Uploaded file is missing. Upload the file again.")
        with upload.source_file.open("rb") as fh:
            content = fh.read()
        user = upload.user
        if user is None:
            raise MarketplaceError("Upload user is missing.")
        result = bulk_import(
            user, upload.store, upload.filename, content,
            action=action or upload.action, upload=upload,
            delete_scope=delete_scope,
        )
        return {"ok": True, **result}
    except MarketplaceError as exc:
        mark_listing_upload_failed(upload_id, str(exc))
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Queued listing bulk import failed upload=%s", upload_id)
        mark_listing_upload_failed(upload_id, str(exc) or "Import failed unexpectedly.")
        return {"ok": False, "error": str(exc)}


def _collect_publishable(store, listings: list) -> list:
    """Re-validate rows so stale payload data can't be pushed."""
    publishable = []
    for listing in listings:
        data = _listing_to_data(listing)
        errors = _validate_listing(store, data)
        if errors:
            listing.validation_errors_json = errors
            listing.status = ListingStatus.VALIDATION_FAILED
            listing.save(update_fields=["validation_errors_json", "status", "updated_at"])
        else:
            publishable.append(listing)
    return publishable


# One Lasoo Variants_BulkUpsert of ~4700 rows kills Gunicorn (HTTP 500).
# 353 in a single call has worked; keep chunks well under that.
LASOO_PUBLISH_CHUNK = 100
LASOO_PUBLISH_ASYNC_MIN = 15
# Inventory Manual sync sends the same BulkUpsert body. Keep batches smaller
# than publish, and run large jobs on the ingest worker — one HTTP request
# that searches every uploaded SKU dies in Gunicorn.
LASOO_INVENTORY_CHUNK = 25
LASOO_PUSH_ASYNC_MIN = 15
LASOO_INVENTORY_PUSH_SCOPE = "inventory_push"
# Stop hammering Connect after this many single-SKU transient failures in a row.
LASOO_INVENTORY_TRANSIENT_STOP = 3


def _iter_chunks(items: list, size: int):
    chunk = max(1, int(size or 1))
    for i in range(0, len(items), chunk):
        yield items[i:i + chunk]


def _apply_lasoo_chunk(listings: list, *, ok: bool, mapping_errors: list, result, payload, environment: str):
    """Persist one BulkUpsert outcome onto its listings. Commits immediately."""
    now = timezone.now()
    request_for_storage = {**payload, "auth": "***"}
    new_status = _uploaded_status(environment) if ok else ListingStatus.FAILED
    response_body = result.data if getattr(result, "ok", False) else (
        result.error if getattr(result, "error", None) is not None else {"error": getattr(result, "message", "") or "Lasoo rejected the upload."}
    )
    fail_errors = list(mapping_errors or [])
    if not ok and not fail_errors:
        msg = (getattr(result, "message", None) or "").strip() or "Lasoo rejected the upload."
        fail_errors = [msg]
    for listing in listings:
        listing.status = new_status
        listing.marketplace_request_json = request_for_storage
        listing.marketplace_response_json = response_body
        extra_fields = ["validation_errors_json"]
        if ok:
            listing.last_uploaded_at = now
            listing.validation_errors_json = None
        else:
            listing.validation_errors_json = fail_errors
        listing.save(
            update_fields=[
                "status",
                "marketplace_request_json",
                "marketplace_response_json",
                "last_uploaded_at",
                "updated_at",
                *extra_fields,
            ]
        )


def _lasoo_auth_failure(result) -> bool:
    status = int(getattr(result, "status", 0) or 0)
    if status in (401, 403):
        return True
    msg = (getattr(result, "message", None) or "").lower()
    return "authkey" in msg or "unauthorized" in msg or "authentication" in msg


def _tick_lasoo_publish(store, *, processed: int, failed: int, queued: int, batch: int, batches: int):
    from . import publish_progress as pub_prog

    live = pub_prog.get_publish_progress(store.id)
    if not live.get("active"):
        return
    pub_prog.tick_publish_progress(
        store.id,
        processed=processed,
        failed=failed,
        queued=queued,
        message=(
            f"Publishing {processed} of {queued} listing(s) to Lasoo "
            f"(batch {batch}/{batches})…"
        ),
    )


def _publish_lasoo(user, store, publishable: list) -> dict:
    environment = store.lasoo_environment or Environment.STAGING
    client = LasooClient(store, environment)
    queued = len(publishable)
    published = 0
    failed = 0
    last_error = ""
    chunks = list(_iter_chunks(publishable, LASOO_PUBLISH_CHUNK))
    batches = len(chunks) or 1

    for batch_i, chunk in enumerate(chunks, start=1):
        variants = [_listing_to_data(l) for l in chunk]
        payload = mapper.build_bulk_upsert_payload(variants, client.auth_key)
        result = client.send("bulk_upsert", payload)
        ok, mapping_message, mapping_errors = interpret_bulk_upsert(result)
        _apply_lasoo_chunk(
            chunk,
            ok=ok,
            mapping_errors=mapping_errors,
            result=result,
            payload=payload,
            environment=environment,
        )
        if ok:
            published += len(chunk)
        else:
            failed += len(chunk)
            last_error = mapping_message or result.message or last_error
            logger.warning(
                "Lasoo publish chunk %s/%s failed store=%s size=%s status=%s msg=%s",
                batch_i, batches, store.id, len(chunk), getattr(result, "status", 0), last_error,
            )
            if _lasoo_auth_failure(result):
                remaining = [row for more in chunks[batch_i:] for row in more]
                if remaining:
                    _apply_lasoo_chunk(
                        remaining,
                        ok=False,
                        mapping_errors=mapping_errors or [last_error or "Lasoo authentication failed."],
                        result=result,
                        payload=payload,
                        environment=environment,
                    )
                    failed += len(remaining)
                break
        _tick_lasoo_publish(
            store,
            processed=published + failed,
            failed=failed,
            queued=queued,
            batch=batch_i,
            batches=batches,
        )

    if published and failed:
        message = (
            f"Published {published} listing(s) to Lasoo {environment}; {failed} failed."
            + (f" {last_error}" if last_error else "")
        )
    elif published:
        message = f"Published {published} listing(s) to Lasoo {environment}."
    else:
        message = last_error or "Lasoo did not publish the listing to the public website."
    return {
        "ok": published > 0 and failed == 0,
        "message": message,
        "published": published,
        "uploaded": published,
        "failed": failed,
        "environment": environment,
    }


def _publish_reverb(user, store, publishable: list) -> dict:
    """Create each listing on Reverb via POST /api/listings (one call per row)."""
    adapter = get_adapter(store)
    environment = Environment.PRODUCTION
    now = timezone.now()
    published = 0
    failures = 0

    for listing in publishable:
        # Already linked to a Reverb listing — never POST create again (duplicate SKU).
        existing_id = (listing.external_product_key or "").strip()
        sku = (listing.sku or listing.external_variant_key or "").strip()
        if existing_id and _looks_like_reverb_listing_id(existing_id) and existing_id != sku:
            listing.status = ListingStatus.UPLOADED_PRODUCTION
            listing.last_uploaded_at = now
            listing.save(update_fields=["status", "last_uploaded_at", "updated_at"])
            published += 1
            continue

        data = _listing_to_data(listing)
        condition_raw = data.get("condition_uuid") or data.get("condition") or ""
        condition_uuid = reverb_listings.resolve_condition_uuid(adapter, condition_raw)
        if not condition_uuid:
            listing.validation_errors_json = [
                f'Could not resolve Reverb condition "{condition_raw}". '
                "Use a condition name like Brand New / Excellent, or pick from the dropdown."
            ]
            listing.status = ListingStatus.VALIDATION_FAILED
            listing.save(update_fields=["validation_errors_json", "status", "updated_at"])
            failures += 1
            continue

        category_raw = data.get("category_uuid") or data.get("category") or ""
        category_uuid = reverb_listings.resolve_category_uuid(adapter, category_raw)
        if not category_uuid:
            listing.validation_errors_json = [
                f'Could not resolve Reverb category "{category_raw}". '
                "Use the exact Reverb category name (e.g. Accessories / Cables) or pick from the dropdown."
            ]
            listing.status = ListingStatus.VALIDATION_FAILED
            listing.save(update_fields=["validation_errors_json", "status", "updated_at"])
            failures += 1
            continue

        payload = reverb_listings.build_create_payload(
            data,
            condition_uuid=condition_uuid,
            category_uuid=category_uuid,
        )
        try:
            response = adapter.create_listing(payload)
            listing_id = ""
            if isinstance(response, dict):
                listing_id = str(
                    response.get("id")
                    or (response.get("listing") or {}).get("id")
                    or ""
                ).strip()
            listing.status = ListingStatus.UPLOADED_PRODUCTION
            listing.marketplace_request_json = payload
            listing.marketplace_response_json = response
            listing.last_uploaded_at = now
            if listing_id:
                # Keep SKU as variant key for local upserts; store Reverb id on product key.
                listing.external_product_key = listing_id
            listing.save(
                update_fields=[
                    "status",
                    "external_product_key",
                    "marketplace_request_json",
                    "marketplace_response_json",
                    "last_uploaded_at",
                    "updated_at",
                ]
            )
            published += 1
        except ReverbAPIError as exc:
            listing.status = ListingStatus.FAILED
            listing.marketplace_request_json = payload
            listing.marketplace_response_json = {"error": str(exc)}
            listing.save(
                update_fields=[
                    "status",
                    "marketplace_request_json",
                    "marketplace_response_json",
                    "updated_at",
                ]
            )
            failures += 1
            logger.warning("Reverb publish failed for SKU %s: %s", listing.sku, exc)

    ok = published > 0 and failures == 0
    if published and failures:
        message = f"Published {published} listing(s); {failures} failed."
    elif published:
        message = f"Published {published} listing(s) to Reverb."
    else:
        message = "Could not publish any listings to Reverb. Check validation errors."
    return {
        "ok": ok,
        "message": message,
        "published": published,
        "environment": environment,
    }


def _publish_etsy(user, store, publishable: list) -> dict:
    """Create draft listings on Etsy, upload images, set inventory, optionally activate."""
    adapter = get_adapter(store)
    environment = Environment.PRODUCTION
    now = timezone.now()
    published = 0
    failures = 0

    shipping_profile_id = None
    readiness_state_id = None
    try:
        shipping_profile_id = adapter.ensure_default_shipping_profile_id()
        readiness_state_id = adapter.ensure_default_readiness_state_id()
    except EtsyAPIError as exc:
        logger.warning("Etsy profile lookup failed: %s", exc)

    for listing in publishable:
        existing_id = (listing.external_product_key or "").strip()
        sku = (listing.sku or listing.external_variant_key or "").strip()
        if (
            existing_id
            and etsy_listings.looks_like_etsy_listing_id(existing_id)
            and existing_id != sku
        ):
            listing.status = ListingStatus.UPLOADED_PRODUCTION
            listing.last_uploaded_at = now
            listing.save(update_fields=["status", "last_uploaded_at", "updated_at"])
            published += 1
            continue

        data = _listing_to_data(listing)
        form = etsy_listings.build_create_form(
            data,
            shipping_profile_id=data.get("shipping_profile_id") or shipping_profile_id,
            readiness_state_id=data.get("readiness_state_id") or readiness_state_id,
        )
        if not form.get("shipping_profile_id"):
            listing.validation_errors_json = [
                "No Etsy shipping profile found. Create one in Etsy Shop Manager "
                "or set shipping_profile_id on the listing."
            ]
            listing.status = ListingStatus.VALIDATION_FAILED
            listing.save(update_fields=["validation_errors_json", "status", "updated_at"])
            failures += 1
            continue
        if not form.get("readiness_state_id"):
            listing.validation_errors_json = [
                "No Etsy processing/readiness profile found. Create one in Etsy Shop Manager "
                "or set readiness_state_id on the listing."
            ]
            listing.status = ListingStatus.VALIDATION_FAILED
            listing.save(update_fields=["validation_errors_json", "status", "updated_at"])
            failures += 1
            continue

        try:
            response = adapter.create_draft_listing(form)
            listing_id = ""
            if isinstance(response, dict):
                listing_id = str(response.get("listing_id") or "").strip()
            if not listing_id:
                raise EtsyAPIError("Etsy create returned no listing_id")

            for image_url in etsy_listings.parse_image_urls(listing.image_urls):
                try:
                    adapter.upload_listing_image_from_url(listing_id, image_url)
                except EtsyAPIError as img_exc:
                    logger.warning(
                        "Etsy image upload failed listing=%s url=%s: %s",
                        listing_id,
                        image_url,
                        img_exc,
                    )

            price = listing.sale_price if listing.sale_price not in (None, Decimal("0")) else listing.original_price
            try:
                adapter.update_product(
                    listing_id,
                    price=price,
                    stock=listing.inventory,
                    sku=sku,
                )
            except EtsyAPIError as inv_exc:
                logger.warning("Etsy inventory attach failed listing=%s: %s", listing_id, inv_exc)

            if etsy_listings.should_publish(data):
                adapter.publish_listing(listing_id)

            listing.status = ListingStatus.UPLOADED_PRODUCTION
            listing.marketplace_request_json = form
            listing.marketplace_response_json = response
            listing.last_uploaded_at = now
            listing.external_product_key = listing_id
            listing.save(
                update_fields=[
                    "status",
                    "external_product_key",
                    "marketplace_request_json",
                    "marketplace_response_json",
                    "last_uploaded_at",
                    "updated_at",
                ]
            )
            published += 1
        except EtsyAPIError as exc:
            listing.status = ListingStatus.FAILED
            listing.marketplace_request_json = form
            listing.marketplace_response_json = {"error": str(exc)}
            listing.save(
                update_fields=[
                    "status",
                    "marketplace_request_json",
                    "marketplace_response_json",
                    "updated_at",
                ]
            )
            failures += 1
            logger.warning("Etsy publish failed for SKU %s: %s", listing.sku, exc)

    ok = published > 0 and failures == 0
    if published and failures:
        message = f"Published {published} listing(s); {failures} failed."
    elif published:
        message = f"Published {published} listing(s) to Etsy."
    else:
        message = "Could not publish any listings to Etsy. Check validation errors."
    return {
        "ok": ok,
        "message": message,
        "published": published,
        "environment": environment,
    }


# These create listings one by one inside the web request. MyDeal, Lasoo and Bunnings have the publish progress instead.
_PUBLISH_IN_REQUEST_KINDS = ("reverb", "etsy", "temu", "shopify")
_PUBLISH_LOCK_SECONDS = 15 * 60


def publish(user, store, listing_ids=None) -> dict:
    """Push READY / FAILED created products to the store's marketplace, whoever in the team added them.

    Already-uploaded inventory rows are excluded — re-sync those via
    ``push_inventory`` so publish never re-creates duplicates on the store.
    One publish per store at a time: two people clicking together would create the same listing twice.
    """
    if marketplace_kind(store.marketplace) not in _PUBLISH_IN_REQUEST_KINDS:
        return _publish(user, store, listing_ids)
    key, owner = f"listings:publish_lock:{store.id}", uuid.uuid4().hex
    if not cache.add(key, owner, _PUBLISH_LOCK_SECONDS):
        raise MarketplaceError("A publish is already running for this store. Wait for it to finish, then try again.")
    try:
        return _publish(user, store, listing_ids)
    finally:
        if cache.get(key) == owner:
            cache.delete(key)


def _publish(user, store, listing_ids=None) -> dict:
    kind = marketplace_kind(store.marketplace)
    if kind not in ("lasoo", "reverb", "mydeal", "etsy", "bunnings", "temu", "shopify"):
        raise MarketplaceError(
            f'Publishing created products is not supported yet for "{kind or "this marketplace"}". '
            "Currently Lasoo, Reverb, MyDeal, Etsy, Bunnings, Temu, and Shopify stores can publish."
        )

    confirmed_existing = 0
    if kind == "mydeal":
        from .mydeal import products as mydeal_products

        try:
            confirmed_existing = mydeal_products.confirm_false_failed_uploads(store)
        except Exception:
            logger.exception("MyDeal confirm-before-publish failed store=%s", store.id)
        mydeal_products.requeue_unconfirmed_uploads(store)

    statuses = [ListingStatus.READY, ListingStatus.FAILED]
    if kind == "bunnings" and listing_ids:
        statuses.extend([ListingStatus.UPLOADED_STAGING, ListingStatus.UPLOADED_PRODUCTION])
    qs = StoreListing.objects.filter(store=store, status__in=statuses)
    if listing_ids:
        qs = qs.filter(id__in=listing_ids)
    listings = list(qs)
    if not listings:
        if confirmed_existing:
            return {
                "ok": True,
                "uploaded": confirmed_existing,
                "published": confirmed_existing,
                "failed": 0,
                "message": f"Confirmed {confirmed_existing} listing(s) already on MyDeal.",
            }
        raise MarketplaceError("No valid listings to publish. Fix validation errors first.")

    publishable = _collect_publishable(store, listings)
    if not publishable:
        raise MarketplaceError("All selected listings failed validation. Fix the errors and retry.")

    if kind == "reverb":
        return _publish_reverb(user, store, publishable)
    if kind == "etsy":
        return _publish_etsy(user, store, publishable)
    if kind == "mydeal":
        from .mydeal import products as mydeal_products

        return mydeal_products.publish_listings(user, store, publishable)
    if kind == "bunnings":
        from .bunnings import products as bunnings_products

        return bunnings_products.publish_listings(user, store, publishable)
    if kind == "temu":
        from .temu import products as temu_products

        return temu_products.publish_listings(user, store, publishable)
    if kind == "shopify":
        from .shopify import products as shopify_products

        return shopify_products.publish_listings(user, store, publishable)
    return _publish_lasoo(user, store, publishable)


MYDEAL_PUBLISH_ASYNC_MIN = 15


def start_publish_async(user, store, listing_ids=None) -> dict:
    """Queue MyDeal, Lasoo, or Bunnings publish on the ingest worker.

    A Bunnings publish of many new products used to run inside the web request
    and was cut off before Bunnings returned an error. Lasoo batches under
    ``LASOO_PUBLISH_ASYNC_MIN`` still run in-request (chunked).
    """
    from . import publish_progress as pub_prog
    from .tasks import publish_store_listings

    kind = marketplace_kind(store.marketplace)
    if kind not in ("mydeal", "lasoo", "bunnings"):
        raise MarketplaceError("Background publish is only used for MyDeal, Lasoo, and Bunnings.")

    live = pub_prog.enrich_publish_progress(store.id)
    if live.get("active"):
        raise MarketplaceError(
            "A publish is already running for this store. Wait for it to finish — "
            "the Created products banner stays visible if you leave and come back."
        )

    confirmed_existing = 0
    if kind == "mydeal":
        from .mydeal import products as mydeal_products

        try:
            confirmed_existing = mydeal_products.confirm_false_failed_uploads(store)
        except Exception:
            logger.exception("MyDeal confirm-before-publish failed store=%s", store.id)
        mydeal_products.requeue_unconfirmed_uploads(store)

    statuses = [ListingStatus.READY, ListingStatus.FAILED]
    if kind == "bunnings" and listing_ids:
        statuses.extend([ListingStatus.UPLOADED_STAGING, ListingStatus.UPLOADED_PRODUCTION])
    qs = StoreListing.objects.filter(store=store, status__in=statuses)
    if listing_ids:
        qs = qs.filter(id__in=listing_ids)
    listings = list(qs)
    if not listings:
        if confirmed_existing:
            return {
                "ok": True,
                "async": False,
                "job_id": "",
                "queued": 0,
                "uploaded": confirmed_existing,
                "published": confirmed_existing,
                "message": f"Confirmed {confirmed_existing} listing(s) already on MyDeal.",
            }
        raise MarketplaceError("No valid listings to publish. Fix validation errors first.")
    publishable = _collect_publishable(store, listings)
    if not publishable:
        raise MarketplaceError("All selected listings failed validation. Fix the errors and retry.")

    if kind == "lasoo" and len(publishable) < LASOO_PUBLISH_ASYNC_MIN:
        result = _publish_lasoo(user, store, publishable)
        result["async"] = False
        result["job_id"] = ""
        result["queued"] = 0
        return result

    id_strs = [str(item.id) for item in publishable]
    marketplace_label = {"mydeal": "MyDeal", "lasoo": "Lasoo", "bunnings": "Bunnings"}.get(
        kind, "the marketplace"
    )
    try:
        async_res = publish_store_listings.apply_async(
            args=[user.id, str(store.id), id_strs],
            queue="ingest",
        )
    except Exception as exc:
        logger.exception("Failed to enqueue %s publish store=%s", marketplace_label, store.id)
        raise MarketplaceError(
            "Could not start the publish worker. Try again in a moment."
        ) from exc

    job_id = str(getattr(async_res, "id", "") or "")
    queued = len(id_strs)
    message = (
        f"Creating {queued} listing(s) on {marketplace_label}. This can take several minutes. "
        "You can leave this page — progress stays on Created products."
    )
    pub_prog.begin_publish_progress(
        store.id,
        job_id=job_id,
        queued=queued,
        message=message,
    )
    return {
        "ok": True,
        "async": True,
        "job_id": job_id,
        "queued": queued,
        "message": message,
    }


def _filter_qs_by_source_vendor(qs, vendor_code):
    """Limit managed listings to one store vendor. Blank code leaves the queryset unchanged."""
    code = (vendor_code or "").strip()
    if not code:
        return qs
    return qs.filter(source_vendor_code__iexact=code)


def _exclude_source_vendors(qs, vendor_codes):
    """Leave out managed listings of these store vendors (vendors with their own scheduled times)."""
    from django.db.models import Q

    codes = [c.strip() for c in (vendor_codes or []) if (c or "").strip()]
    if not codes:
        return qs
    q = Q()
    for code in codes:
        q |= Q(source_vendor_code__iexact=code)
    return qs.exclude(q)


def _scrapeable_listings_qs(store, listing_ids=None):
    """Base queryset for managed inventory scrapes."""
    qs = StoreListing.objects.filter(store=store)
    if listing_ids:
        qs = qs.filter(id__in=listing_ids)
    else:
        qs = qs.filter(
            status__in=[
                ListingStatus.UPLOADED_STAGING,
                ListingStatus.UPLOADED_PRODUCTION,
                ListingStatus.READY,
                ListingStatus.FAILED,
            ]
        )
    return qs


def _estimate_scrape_total(user, store, listing_ids=None) -> int:
    """Count rows that will be scraped (Vendor URL, Nora Vendor ID, or feed SKU).

    Used so the progress bar shows X/Y as soon as scrape is queued.
    """
    from stores.nora import load_store_nora_stock_map

    qs = _scrapeable_listings_qs(store, listing_ids)
    nora_map = None
    if _batch_needs_nora_inventory(qs):
        try:
            nora_map = load_store_nora_stock_map(store)
        except Exception:  # noqa: BLE001
            nora_map = None

    total = 0
    for listing in qs.only(*_SCRAPE_LISTING_ONLY):
        if _listing_is_scrapeable(listing, nora_map):
            total += 1
    return total


def start_scrape_async(user, store, listing_ids=None, vendor_code=None, exclude_vendor_codes=None) -> dict:
    """Start a managed-listing scrape on the regional Celery worker.

    Store-wide Start (no ``listing_ids``) scrapes only rows that are already
    Pending. Scraped / Synced / Failed are left alone until Reset status.

    AU stores enqueue ``heavy-au`` (eBay AU / Amazon AU VPS). USA stores use
    ``heavy-us``. A per-row scrape (explicit ``listing_ids``) does not kill a
    store-wide job.
    """
    from catalog.celery_routing import heavy_queue_for_region

    from . import scrape_progress as scrape_prog
    from .tasks import scrape_store_listings

    ids = list(listing_ids) if listing_ids else None
    store_wide = not ids

    live = scrape_prog.enrich_progress_from_listings(store.id)
    if live.get("active") and not store_wide:
        return {
            "started": False,
            "already_running": True,
            "ok": True,
            "message": "Scrape already running. Progress continues on the server.",
            **{k: live.get(k) for k in ("total", "processed", "scraped", "failed", "pct", "phase", "message")},
        }

    from stores.nora import load_store_nora_stock_map

    qs = _scrapeable_listings_qs(store, ids)
    if store_wide:
        qs = qs.filter(inventory_sync_status=InventorySyncStatus.PENDING)
    if vendor_code:
        qs = _filter_qs_by_source_vendor(qs, vendor_code)
    qs = _exclude_source_vendors(qs, exclude_vendor_codes)
    nora_map = None
    if _batch_needs_nora_inventory(qs):
        try:
            nora_map = load_store_nora_stock_map(store)
        except Exception:  # noqa: BLE001
            nora_map = None

    batch = []
    vendor_labels = []
    for listing in qs.only(*_SCRAPE_LISTING_ONLY):
        if _listing_is_scrapeable(listing, nora_map):
            batch.append(listing)
            vendor_labels.append(progress_vendor_label(
                source_vendor_code=listing.source_vendor_code,
                vendor_url=listing.vendor_url,
                vendor_id=listing.vendor_id,
                sku=listing.sku,
                variant_key=listing.external_variant_key,
            ))
    vendor_label = join_vendor_labels(vendor_labels)

    if not batch:
        if store_wide and (vendor_code or "").strip():
            raise MarketplaceError(
                "No Pending listings for this vendor to scrape. "
                "Use Reset status to move Scraped or Failed rows back to Pending first."
            )
        if store_wide:
            raise MarketplaceError(
                "No Pending listings with a Vendor URL, Nora Vendor ID, Vevor SKU, Costway SKU, Wallkoala or V8 Vendor ID to scrape. "
                "Use Reset status to move Scraped or Failed rows back to Pending first."
            )
        raise MarketplaceError(
            "No listings with a Vendor URL, Nora Vendor ID, Vevor SKU, Costway SKU, Wallkoala or V8 Vendor ID to scrape. "
            "Add a vendor link / Vendor ID on each listing first."
        )

    batch_ids = [l.id for l in batch]
    total = len(batch_ids)
    if store_wide:
        StoreListing.objects.filter(id__in=batch_ids).update(last_scrape_error="")
    else:
        StoreListing.objects.filter(id__in=batch_ids).update(
            inventory_sync_status=InventorySyncStatus.PENDING,
            last_scrape_error="",
        )
    begun = scrape_prog.begin_scrape_progress(
        store.id,
        total=total,
        listing_ids=batch_ids,
        phase="queued",
        vendor_label=vendor_label,
        message=(
            f"Scraping {vendor_label} · 0 of {total}…"
            if vendor_label
            else f"Scraping 0 of {total}…"
        ),
    )
    job_generation = begun.get("generation")

    user_id = user.id
    store_id = str(store.id)
    id_strs = [str(x) for x in batch_ids]
    queue = heavy_queue_for_region(getattr(store, "region", None))

    try:
        async_res = scrape_store_listings.apply_async(
            args=[user_id, store_id, id_strs, job_generation],
            queue=queue,
        )
    except Exception as exc:
        logger.exception("Failed to enqueue managed listing scrape store=%s", store_id)
        scrape_prog.finish_scrape_progress(
            store_id,
            message=(f"Could not start scrape worker: {exc}")[:200],
            job_generation=job_generation,
        )
        raise MarketplaceError(
            "Could not start the regional scrape worker. Try again in a moment."
        ) from exc

    scrape_prog.set_scrape_progress(
        store.id,
        job_generation=job_generation,
        task_id=str(getattr(async_res, "id", "") or ""),
        phase="queued",
        message=f"Queued on {queue}…",
    )

    return {
        "started": True,
        "async": True,
        "via": "celery",
        "queue": queue,
        "ok": True,
        "total": total,
        "processed": 0,
        "message": (
            f"Scrape started for {total} {vendor_label} listing(s). Progress updates as each listing finishes."
            if vendor_label
            else f"Scrape started for {total} listing(s). Progress updates as each listing finishes."
        ),
        "vendor_label": vendor_label,
    }


def cancel_scrape(user, store) -> dict:
    """Stop an in-flight managed listing scrape and close the inventory banner."""
    from . import scrape_progress as scrape_prog

    live = scrape_prog.enrich_progress_from_listings(store.id)
    if not live.get("active"):
        return {
            "ok": True,
            "cancelled": False,
            "server_scrape_stopped": False,
            "active": False,
            "message": "Nothing was running, so there was nothing to stop.",
            "total": live.get("total") or 0,
            "processed": live.get("processed") or 0,
            "scraped": live.get("scraped") or 0,
            "failed": live.get("failed") or 0,
            "pct": live.get("pct") or 0,
            "phase": live.get("phase") or "done",
        }
    scrape_prog.request_scrape_cancel(store.id)
    task_id = (live.get("task_id") or "").strip()
    if task_id:
        try:
            from core.celery import app

            app.control.revoke(task_id, terminate=True, signal="SIGTERM")
        except Exception:
            logger.warning("Revoke managed scrape task %s failed", task_id, exc_info=True)
    scraped = int(live.get("scraped") or 0)
    failed = int(live.get("failed") or 0)
    total = int(live.get("total") or 0)
    remaining = max(0, total - int(live.get("processed") or 0))
    msg = (
        f"Scrape stopped. {scraped} listing(s) done"
        + (f"; {failed} failed" if failed else "")
        + (f"; {remaining} left Pending" if remaining else "")
        + ". Start Scraping will continue with remaining Pending listings."
    )
    live = scrape_prog.finish_scrape_progress(
        store.id,
        scraped=scraped,
        failed=failed,
        message=msg,
        cancelled=True,
    )
    return {
        "ok": True,
        "cancelled": True,
        "server_scrape_stopped": True,
        "active": False,
        "message": msg,
        "total": live.get("total") or total,
        "processed": live.get("processed") or 0,
        "scraped": live.get("scraped") or scraped,
        "failed": live.get("failed") or failed,
        "pct": live.get("pct") or 0,
        "phase": live.get("phase") or "cancelled",
        "cancel_requested": True,
    }


def _note_feed_format_error(store, kind: str, err) -> bool:
    """True when ``err`` is a changed feed format; logs it on the store's activity log."""
    from scrapers.feed_format import FeedFormatError

    if not isinstance(err, FeedFormatError):
        return False
    logger.error("%s (store=%s)", err, getattr(store, "id", ""))
    try:
        from catalog.activity_log import append_catalog_log

        append_catalog_log(
            store.id, str(err), action_type="feed_format_error", metadata={"vendor": kind},
        )
    except Exception:  # noqa: BLE001
        logger.debug("Could not log the %s feed format error", kind)
    return True


def scrape_listings(user, store, listing_ids=None, job_generation=None) -> dict:
    """Refresh vendor price/stock on managed listings.

    Nora Inventory is the only hybrid vendor: price from Vendor URL (e.g. eBay),
    inventory from the Nora Excel map. Other vendors follow catalog-store rules
    (eBay/Amazon URL scrape; Vevor AU XLSX feed and Costway AU CSV feed by SKU).
    """
    from scrapers import close_amazon_session, get_price_and_stock
    from scrapers.nora_au_ingest import is_nora_vendor_code
    from scrapers.costway_au_ingest import (
        costway_effective_vendor_id,
        is_costway_product_url,
        is_costway_vendor_code,
        load_costway_feed_lookups,
        lookup_costway_price_stock,
    )
    from scrapers.vevor_au_ingest import (
        is_vevor_product_url,
        is_vevor_vendor_code,
        load_vevor_feed_lookups,
        lookup_vevor_price_stock,
    )
    from scrapers.wallkoala_ingest import is_wallkoala_vendor_code, lookup_wallkoala_entry
    from stores.nora import (
        get_nora_inventory_settings,
        load_store_nora_stock_map,
        lookup_nora_stock,
    )
    from stores.wallkoala import get_wallkoala_inventory_settings, load_store_wallkoala_feed
    from sync.tasks import (
        _apply_inventory,
        _apply_pricing,
        _build_store_vendor_pricing_inventory_caches,
        _get_inventory_for_vendor_from_cache,
        _get_pricing_for_vendor_from_cache,
    )
    from catalog.temporary_ofs import clamp_listing_stock
    from .template_routing import is_nora_like

    qs = _scrapeable_listings_qs(store, listing_ids)
    if not listing_ids:
        qs = qs.filter(inventory_sync_status=InventorySyncStatus.PENDING)

    nora_map = None
    nora_vendor_pk = None
    if _batch_needs_nora_inventory(qs):
        try:
            nora_map = load_store_nora_stock_map(store)
            nora_inv = get_nora_inventory_settings(store)
            if nora_inv is not None:
                nora_vendor_pk = nora_inv.vendor_id
        except Exception as nora_err:
            logger.warning("Nora map unavailable for managed scrape store=%s: %s", store.id, nora_err)
            nora_map = None

    from . import scrape_progress as scrape_prog

    queued = scrape_prog.get_scrape_progress(store.id)
    queued_vendor = (queued.get("vendor_label") or "").strip()
    scrape_prog.set_scrape_progress(
        store.id,
        job_generation=job_generation,
        current_sku="",
        message=(
            f"Loading {queued_vendor} listings…"
            if queued_vendor
            else "Loading listings…"
        ),
    )
    logger.info("Managed scrape loading listings store=%s", store.id)
    listings = [
        listing
        for listing in qs.only(*_SCRAPE_RUN_FIELDS).iterator(chunk_size=2000)
        if _listing_is_scrapeable(listing, nora_map)
    ]
    logger.info("Managed scrape loaded %s listing(s) store=%s", len(listings), store.id)
    run_vendor_label = join_vendor_labels(
        listing_progress_vendor_label(listing) for listing in listings
    )

    wallkoala_feed = None
    wallkoala_vendor_pk = None
    if any(_is_wallkoala_listing(listing) for listing in listings):
        try:
            wallkoala_feed = load_store_wallkoala_feed(store)
            wk_inv = get_wallkoala_inventory_settings(store)
            if wk_inv is not None:
                wallkoala_vendor_pk = wk_inv.vendor_id
        except Exception as wk_err:
            logger.warning(
                "Wallkoala feed unavailable for managed scrape store=%s: %s",
                store.id,
                wk_err,
            )
            wallkoala_feed = None

    v8_map = None
    v8_vendor_pk = None
    if any(_is_v8_listing(listing) for listing in listings):
        from stores.v8 import load_store_v8

        v8_map, v8_vendor_pk = load_store_v8(store)

    if not listings:
        raise MarketplaceError(
            "No listings with a Vendor URL, Nora Vendor ID, Vevor SKU, Costway SKU, Wallkoala or V8 Vendor ID to scrape. "
            "Add a vendor link / Vendor ID on each listing first."
        )

    if job_generation:
        early_state = scrape_prog.scrape_job_state(store.id, job_generation)
        if early_state == "superseded":
            return {
                "ok": True,
                "cancelled": True,
                "superseded": True,
                "message": "A newer scrape started; this worker stopped.",
                "scraped": 0,
                "failed": 0,
                "pushed": 0,
                "rows": [],
            }
        if early_state == "cancel":
            return {
                "ok": True,
                "cancelled": True,
                "message": "Scrape stopped. Remaining listings stay Pending. Start Scraping will continue with remaining Pending listings.",
                "scraped": 0,
                "failed": 0,
                "pushed": 0,
                "rows": [],
            }

    total = len(listings)
    listing_ids_batch = [l.id for l in listings]
    # Mark batch pending so the inventory table / progress bar move with each row.
    StoreListing.objects.filter(id__in=listing_ids_batch).update(
        inventory_sync_status=InventorySyncStatus.PENDING,
        last_scrape_error="",
    )
    existing_prog = scrape_prog.get_scrape_progress(store.id)
    if existing_prog.get("active") and existing_prog.get("listing_ids"):
        # start_scrape_async already opened the banner; keep cancel_requested.
        scrape_prog.set_scrape_progress(
            store.id,
            job_generation=job_generation,
            total=total,
            listing_ids=[str(x) for x in listing_ids_batch],
            phase="running",
            current_sku="",
            vendor_label=run_vendor_label or queued_vendor,
        )
    else:
        begun = scrape_prog.begin_scrape_progress(
            store.id,
            total=total,
            listing_ids=listing_ids_batch,
            phase="running",
            vendor_label=run_vendor_label,
            message=(
                f"Scraping {run_vendor_label} · 0 of {total}…"
                if run_vendor_label
                else f"Scraping 0 of {total}…"
            ),
        )
        job_generation = job_generation or begun.get("generation")

    my_gen = job_generation or scrape_prog.get_scrape_progress(store.id).get("generation")

    def _set_progress(**fields):
        return scrape_prog.set_scrape_progress(store.id, job_generation=my_gen, **fields)

    def _finish_progress(**kwargs):
        return scrape_prog.finish_scrape_progress(store.id, job_generation=my_gen, **kwargs)

    def _cancel_result(scraped_n, failed_n, rows_n):
        remaining = max(0, total - scraped_n - failed_n)
        msg = (
            f"Scrape stopped. {scraped_n} listing(s) done"
            + (f"; {failed_n} failed" if failed_n else "")
            + (f"; {remaining} left Pending" if remaining else "")
            + ". Start Scraping will continue with remaining Pending listings."
        )
        _finish_progress(
            scraped=scraped_n,
            failed=failed_n,
            message=msg,
            cancelled=True,
        )
        return {
            "ok": True,
            "cancelled": True,
            "message": msg,
            "scraped": scraped_n,
            "failed": failed_n,
            "pushed": 0,
            "rows": rows_n,
        }

    region = (getattr(store, "region", None) or "USA").strip() or "USA"
    price_by_vid, price_fb, inv_by_vid, inv_fb = _build_store_vendor_pricing_inventory_caches(store)
    session = {}
    scraped = 0
    failed = 0
    rows = []
    now = timezone.now()
    vevor_lookups = None
    vevor_feed_error = ""
    costway_lookups = None
    costway_feed_error = ""
    # Feed whose format changed: its listings are left as they are (last good price and stock, still
    # Pending, so not pushed) instead of being failed with stock 0.
    feed_format_errors = {"vevor": False, "costway": False}
    desktop_queued: dict = {}
    try:
        pending_writes = []
        pending_are_feed = True
        last_sku = ""

        def _flush_writes():
            return

        try:
            if any(_is_vevor_listing(listing) for listing in listings):
                early = scrape_prog.scrape_job_state(store.id, my_gen)
                if early == "superseded":
                    return {
                        "ok": True,
                        "cancelled": True,
                        "superseded": True,
                        "message": "A newer scrape started; this worker stopped.",
                        "scraped": 0,
                        "failed": 0,
                        "pushed": 0,
                        "rows": [],
                    }
                if early == "cancel":
                    return _cancel_result(0, 0, [])
                _set_progress(
                    total=total,
                    processed=0,
                    scraped=0,
                    failed=0,
                    phase="running",
                    current_sku="",
                    feed_batch=True,
                    vendor_label="Vevor",
                    message="Downloading Vevor AU feed…",
                )
                logger.info(
                    "Downloading Vevor AU feed for managed scrape store=%s listings=%s",
                    store.id,
                    total,
                )
                try:
                    vevor_lookups = load_vevor_feed_lookups()
                    logger.info("Vevor AU feed ready for managed scrape store=%s", store.id)
                except Exception as feed_err:  # noqa: BLE001
                    vevor_feed_error = (
                        str(feed_err) or "Vevor AU feed download failed."
                    )[:500]
                    if _note_feed_format_error(store, "vevor", feed_err):
                        feed_format_errors["vevor"] = True
                    else:
                        logger.exception(
                            "Vevor AU feed unavailable for managed scrape store=%s", store.id,
                        )
            if any(_is_costway_listing(listing) for listing in listings):
                early = scrape_prog.scrape_job_state(store.id, my_gen)
                if early == "superseded":
                    return {
                        "ok": True,
                        "cancelled": True,
                        "superseded": True,
                        "message": "A newer scrape started; this worker stopped.",
                        "scraped": 0,
                        "failed": 0,
                        "pushed": 0,
                        "rows": [],
                    }
                if early == "cancel":
                    return _cancel_result(0, 0, [])
                _set_progress(
                    total=total,
                    processed=0,
                    scraped=0,
                    failed=0,
                    phase="running",
                    current_sku="",
                    feed_batch=True,
                    vendor_label="Costway",
                    message="Downloading Costway AU feed…",
                )
                logger.info(
                    "Downloading Costway AU feed for managed scrape store=%s listings=%s",
                    store.id,
                    total,
                )
                try:
                    costway_lookups = load_costway_feed_lookups()
                    logger.info("Costway AU feed ready for managed scrape store=%s", store.id)
                except Exception as feed_err:  # noqa: BLE001
                    costway_feed_error = (
                        str(feed_err) or "Costway AU feed download failed."
                    )[:500]
                    if _note_feed_format_error(store, "costway", feed_err):
                        feed_format_errors["costway"] = True
                    else:
                        logger.exception(
                            "Costway AU feed unavailable for managed scrape store=%s", store.id,
                        )
            def _flush_writes(feed=None):
                nonlocal pending_are_feed
                if feed is None:
                    feed = pending_are_feed
                if not pending_writes:
                    pending_are_feed = True
                    return
                stamp = timezone.now()
                for item in pending_writes:
                    item.updated_at = stamp
                StoreListing.objects.bulk_update(pending_writes, list(_LISTING_SCRAPE_SAVE_FIELDS))
                pending_writes.clear()
                pending_are_feed = True
                done = scraped + failed
                if feed:
                    message = f"Applying feed prices… {done} of {total}"
                    sku = ""
                else:
                    message = (
                        f"Scraped {scraped} of {total}"
                        + (f" ({failed} failed)" if failed else "")
                        + "…"
                    )
                    sku = last_sku
                _set_progress(
                    processed=done,
                    scraped=scraped,
                    failed=failed,
                    current_sku=sku,
                    feed_batch=bool(feed),
                    message=message,
                )

            def _queue_write(listing, *, immediate=False):
                nonlocal last_sku
                if immediate:
                    last_sku = (listing.sku or listing.external_variant_key or "")[:80]
                pending_writes.append(listing)
                if immediate or len(pending_writes) >= _SCRAPE_WRITE_BATCH:
                    _flush_writes(feed=not immediate)

            def _feed_kind(listing) -> str:
                src = (listing.source_vendor_code or "").strip()
                url = (listing.vendor_url or "").strip()
                if is_nora_like(src) or is_nora_vendor_code(src):
                    return ""
                if is_vevor_vendor_code(src) or is_vevor_product_url(url):
                    return "vevor"
                if _is_costway_listing(listing):
                    return "costway"
                if is_wallkoala_vendor_code(src):
                    return "wallkoala"
                if _is_v8_listing(listing):
                    return "v8"
                return ""

            page_listings = []
            feed_groups = {"costway": [], "vevor": [], "wallkoala": [], "v8": []}
            desktop_groups = {code: [] for code in DESKTOP_RUNNER_VENDORS}
            for listing in listings:
                kind = _feed_kind(listing)
                if kind:
                    feed_groups[kind].append(listing)
                    continue
                runner = desktop_runner_vendor(listing)
                if runner:
                    desktop_groups[runner].append(listing)
                else:
                    page_listings.append(listing)
            desktop_queued = queue_desktop_runner_jobs(user, store, desktop_groups)

            rules_vendor_ids = {}

            def _rules_vendor_id(listing):
                src = (listing.source_vendor_code or "").strip()
                url = (listing.vendor_url or "").strip()
                key = src.lower() or url.lower()
                if key in rules_vendor_ids:
                    return rules_vendor_ids[key]
                vid = (
                    _vendor_id_from_source_code(src, price_by_vid, inv_by_vid)
                    or _vendor_id_from_url(url, price_by_vid, inv_by_vid)
                )
                rules_vendor_ids[key] = vid
                return vid

            def _quote_feed(kind, listing):
                url = (listing.vendor_url or "").strip()
                if kind == "vevor":
                    if vevor_feed_error:
                        return None, None, vevor_feed_error
                    entry = lookup_vevor_price_stock(
                        (vevor_lookups or {}).get("lookup") or {},
                        (vevor_lookups or {}).get("lookup_compact") or {},
                        (vevor_lookups or {}).get("lookup_by_url") or {},
                        vendor_id=listing.vendor_id or "",
                        sku=listing.sku or "",
                        variant_key=listing.external_variant_key or "",
                        product_key=listing.external_product_key or "",
                        vendor_url=url,
                    )
                    if not entry:
                        return None, None, "SKU not in Vevor AU XLSX feed"
                    try:
                        price = float(entry.get("Posted Price") or 0)
                    except (TypeError, ValueError):
                        price = None
                    try:
                        stock = int(entry.get("Posted Inventory") or 0)
                    except (TypeError, ValueError):
                        stock = 0
                    return price, stock, ""
                if kind == "costway":
                    if costway_feed_error:
                        return None, None, costway_feed_error
                    effective = costway_effective_vendor_id(
                        vendor_id=listing.vendor_id or "",
                        sku=listing.sku or "",
                        variant_key=listing.external_variant_key or "",
                        product_key=listing.external_product_key or "",
                    )
                    if effective and effective != (listing.vendor_id or "").strip():
                        listing.vendor_id = effective[:255]
                    entry = lookup_costway_price_stock(
                        (costway_lookups or {}).get("lookup") or {},
                        (costway_lookups or {}).get("lookup_compact") or {},
                        (costway_lookups or {}).get("lookup_by_url") or {},
                        vendor_id=listing.vendor_id or "",
                        sku=listing.sku or "",
                        variant_key=listing.external_variant_key or "",
                        product_key=listing.external_product_key or "",
                        vendor_url=url,
                    )
                    if not entry:
                        return None, None, "SKU not in Costway AU CSV feed"
                    try:
                        price = float(entry.get("Posted Price") or 0)
                    except (TypeError, ValueError):
                        price = None
                    if price is None or price <= 0:
                        return None, None, "No price in Costway AU CSV feed"
                    try:
                        stock = int(entry.get("Posted Inventory") or 0)
                    except (TypeError, ValueError):
                        stock = 0
                    return price, stock, ""
                if kind == "v8":
                    from stores.v8 import v8_price, v8_stock

                    try:
                        vid = listing.vendor_id or ""
                        return v8_price(v8_map, vid), v8_stock(v8_map, vid), ""
                    except ValueError as v8_err:
                        return None, None, str(v8_err)
                if wallkoala_feed is None:
                    return None, None, (
                        "Upload a Wallkoala Excel file in Store Settings "
                        "(Vendor ID, Vendor Price, Vendor Inventory)."
                    )
                vendor_key = (listing.vendor_id or "").strip()
                if not vendor_key:
                    return None, None, "Vendor ID is required for Wallkoala"
                entry = lookup_wallkoala_entry(wallkoala_feed, vendor_key)
                if not entry:
                    return None, None, "Vendor ID not in Wallkoala Excel"
                price = entry.get("price")
                if price is None:
                    return None, None, "No Vendor Price in Wallkoala Excel for this Vendor ID"
                try:
                    price = float(price)
                except (TypeError, ValueError):
                    return None, None, "No Vendor Price in Wallkoala Excel for this Vendor ID"
                try:
                    stock = int(entry.get("inventory") or 0)
                except (TypeError, ValueError):
                    stock = 0
                return price, stock, ""

            def _apply_vendor_feeds():
                """Match a whole vendor file, then save price and stock in large batches."""
                nonlocal scraped, failed
                labels = {"costway": "Costway", "vevor": "Vevor", "wallkoala": "Wallkoala", "v8": "V8"}
                fail_logs = 0
                for kind in ("costway", "vevor", "wallkoala", "v8"):
                    group = feed_groups[kind]
                    if not group:
                        continue
                    state = scrape_prog.scrape_job_state(store.id, my_gen)
                    if state == "superseded":
                        return {
                            "ok": True,
                            "cancelled": True,
                            "superseded": True,
                            "message": "A newer scrape started; this worker stopped.",
                            "scraped": scraped,
                            "failed": failed,
                            "pushed": 0,
                            "rows": rows,
                        }
                    if state == "cancel":
                        return _cancel_result(scraped, failed, rows)
                    label = labels[kind]
                    what = "prices"
                    _set_progress(
                        processed=scraped + failed,
                        scraped=scraped,
                        failed=failed,
                        current_sku="",
                        feed_batch=True,
                        vendor_label=label,
                        message=f"Applying {label} {what}… {scraped + failed} of {total}",
                    )
                    batch = []

                    def _flush_feed():
                        if not batch:
                            return
                        stamp = timezone.now()
                        for item in batch:
                            item.updated_at = stamp
                        fields = list(_LISTING_SCRAPE_SAVE_FIELDS)
                        if kind == "costway":
                            fields.append("vendor_id")
                        StoreListing.objects.bulk_update(batch, fields)
                        batch.clear()
                        done = scraped + failed
                        _set_progress(
                            processed=done,
                            scraped=scraped,
                            failed=failed,
                            current_sku="",
                            feed_batch=True,
                            vendor_label=label,
                            message=f"Applying {label} {what}… {done} of {total}",
                        )

                    for listing in group:
                        if len(batch) >= _SCRAPE_WRITE_BATCH:
                            _flush_feed()
                            state = scrape_prog.scrape_job_state(store.id, my_gen)
                            if state == "superseded":
                                return {
                                    "ok": True,
                                    "cancelled": True,
                                    "superseded": True,
                                    "message": "A newer scrape started; this worker stopped.",
                                    "scraped": scraped,
                                    "failed": failed,
                                    "pushed": 0,
                                    "rows": rows,
                                }
                            if state == "cancel":
                                return _cancel_result(scraped, failed, rows)
                        url = (listing.vendor_url or "").strip()
                        price, stock, err = _quote_feed(kind, listing)
                        row = {
                            "id": str(listing.id),
                            "sku": listing.sku or listing.external_variant_key,
                            "vendor_url": url,
                            "vendor_id": (listing.vendor_id or "").strip(),
                            "ok": False,
                            "vendor_price": None,
                            "price": None,
                            "inventory": None,
                            "error": "",
                        }
                        if feed_format_errors.get(kind):
                            # Not saved: the listing keeps its last good price and stock.
                            row["error"] = (err or "")[:500]
                            failed += 1
                            rows.append(row)
                            continue
                        if err or (price is None and stock is None):
                            listing.inventory_sync_status = InventorySyncStatus.FAILED
                            listing.last_scrape_at = now
                            listing.last_scrape_error = (err or "No price or stock returned.")[:500]
                            if kind == "costway" or (kind == "v8" and v8_map is not None):
                                # Not in the vendor file: sell none until it is back.
                                listing.inventory = 0
                                listing.infinite_quantity = False
                                row["inventory"] = 0
                            row["error"] = listing.last_scrape_error
                            failed += 1
                            rows.append(row)
                            batch.append(listing)
                            if fail_logs < 8:
                                fail_logs += 1
                                logger.warning(
                                    "Listing scrape failed SKU %s: %s",
                                    listing.sku,
                                    listing.last_scrape_error,
                                )
                            continue
                        vendor_id = _rules_vendor_id(listing)
                        inventory_vendor = (
                            wallkoala_vendor_pk
                            if kind == "wallkoala" and wallkoala_vendor_pk
                            else v8_vendor_pk
                            if kind == "v8" and v8_vendor_pk
                            else vendor_id
                        )
                        listing.last_scrape_at = now
                        listing.last_scrape_error = ""
                        listing.inventory_sync_status = InventorySyncStatus.SCRAPED
                        if price is not None:
                            vp = _safe_decimal(price)
                            listing.vendor_price = vp
                            if kind == "v8":
                                # Only this store's V8 margins. Another vendor's
                                # settings must not change the V8 selling price.
                                pricing = price_by_vid.get(v8_vendor_pk) if v8_vendor_pk else None
                            else:
                                pricing = _get_pricing_for_vendor_from_cache(
                                    vendor_id, price_by_vid, price_fb,
                                )
                            priced = _apply_pricing(vp, pricing)
                            if priced is None:
                                priced = vp
                            listing.sale_price = priced
                            listing.original_price = priced
                            cents = int(priced * 100)
                            listing.sale_price_cents = cents
                            listing.original_price_cents = cents
                            row["vendor_price"] = float(vp)
                            row["price"] = float(priced)
                        if stock is not None:
                            try:
                                raw_stock = max(0, int(stock))
                            except (TypeError, ValueError):
                                raw_stock = 0
                            inventory_settings = _get_inventory_for_vendor_from_cache(
                                inventory_vendor, inv_by_vid, inv_fb,
                            )
                            listing.inventory = clamp_listing_stock(
                                listing, int(_apply_inventory(raw_stock, inventory_settings)),
                            )
                            listing.infinite_quantity = False
                            row["inventory"] = listing.inventory
                        row["ok"] = True
                        scraped += 1
                        rows.append(row)
                        batch.append(listing)
                    _flush_feed()
                return None

            stopped = _apply_vendor_feeds()
            if stopped:
                return stopped

            feed_since_check = 0
            for idx, listing in enumerate(page_listings):
                url = (listing.vendor_url or "").strip()
                nora_key = (listing.vendor_id or "").strip()
                src_code = (listing.source_vendor_code or "").strip()
                explicit_nora = is_nora_like(src_code) or is_nora_vendor_code(src_code)
                url_l = url.lower()
                looks_like_other_vendor = (
                    is_vevor_product_url(url)
                    or is_costway_product_url(url)
                    or "ebay." in url_l
                    or "amazon." in url_l
                    or "aliexpress." in url_l
                    or "costco." in url_l
                )
                uses_nora = nora_map is not None and bool(nora_key) and (
                    explicit_nora or (not src_code and not looks_like_other_vendor)
                )
                uses_vevor = (not explicit_nora) and (
                    is_vevor_vendor_code(src_code) or is_vevor_product_url(url)
                )
                uses_costway = (not explicit_nora) and (not uses_vevor) and _is_costway_listing(listing)
                uses_wallkoala = (not explicit_nora) and (not uses_vevor) and (not uses_costway) and (
                    is_wallkoala_vendor_code(src_code)
                )
                feed_only = uses_vevor or uses_costway or uses_wallkoala
                # Feed rows are a CSV lookup. Checking Redis on every SKU is what
                # made Costway look like one product page at a time.
                if not feed_only or feed_since_check >= _SCRAPE_WRITE_BATCH:
                    feed_since_check = 0
                    loop_state = scrape_prog.scrape_job_state(store.id, my_gen)
                    if loop_state == "superseded":
                        _flush_writes(feed=feed_only)
                        return {
                            "ok": True,
                            "cancelled": True,
                            "superseded": True,
                            "message": "A newer scrape started; this worker stopped.",
                            "scraped": scraped,
                            "failed": failed,
                            "pushed": 0,
                            "rows": rows,
                        }
                    if loop_state == "cancel":
                        _flush_writes(feed=feed_only)
                        return _cancel_result(scraped, failed, rows)
                if feed_only:
                    feed_since_check += 1
                row = {
                    "id": str(listing.id),
                    "sku": listing.sku or listing.external_variant_key,
                    "vendor_url": url,
                    "vendor_id": nora_key,
                    "ok": False,
                    "vendor_price": None,
                    "price": None,
                    "inventory": None,
                    "error": "",
                }

                def _fail_row(message: str, *, immediate: bool = False) -> None:
                    nonlocal failed
                    listing.inventory_sync_status = InventorySyncStatus.FAILED
                    listing.last_scrape_at = now
                    listing.last_scrape_error = (message or "Scrape failed.")[:500]
                    if uses_costway:
                        listing.inventory = 0
                        listing.infinite_quantity = False
                        row["inventory"] = 0
                    row["error"] = listing.last_scrape_error
                    failed += 1
                    rows.append(row)
                    logger.warning("Listing scrape failed SKU %s: %s", listing.sku, message)
                    _queue_write(listing, immediate=immediate)

                def _keep_row(message: str) -> None:
                    """Feed format changed: report the row but leave the listing unchanged."""
                    nonlocal failed
                    row["error"] = (message or "")[:500]
                    failed += 1
                    rows.append(row)

                result = {}
                price = None
                stock = None
                if uses_vevor:
                    if vevor_feed_error:
                        if feed_format_errors["vevor"]:
                            _keep_row(vevor_feed_error)
                        else:
                            _fail_row(vevor_feed_error)
                        continue
                    lookups = vevor_lookups or {}
                    entry = lookup_vevor_price_stock(
                        lookups.get("lookup") or {},
                        lookups.get("lookup_compact") or {},
                        lookups.get("lookup_by_url") or {},
                        vendor_id=listing.vendor_id or "",
                        sku=listing.sku or "",
                        variant_key=listing.external_variant_key or "",
                        product_key=listing.external_product_key or "",
                        vendor_url=url,
                    )
                    if not entry:
                        _fail_row("SKU not in Vevor AU XLSX feed")
                        continue
                    try:
                        price = float(entry.get("Posted Price") or 0)
                    except (TypeError, ValueError):
                        price = None
                    try:
                        stock = int(entry.get("Posted Inventory") or 0)
                    except (TypeError, ValueError):
                        stock = 0
                    result = {"price": price, "inventory": stock}
                elif uses_costway:
                    if costway_feed_error:
                        if feed_format_errors["costway"]:
                            _keep_row(costway_feed_error)
                        else:
                            _fail_row(costway_feed_error)
                        continue
                    lookups = costway_lookups or {}
                    entry = lookup_costway_price_stock(
                        lookups.get("lookup") or {},
                        lookups.get("lookup_compact") or {},
                        lookups.get("lookup_by_url") or {},
                        vendor_id=listing.vendor_id or "",
                        sku=listing.sku or "",
                        variant_key=listing.external_variant_key or "",
                        product_key=listing.external_product_key or "",
                        vendor_url=url,
                    )
                    if not entry:
                        _fail_row("SKU not in Costway AU CSV feed")
                        continue
                    try:
                        price = float(entry.get("Posted Price") or 0)
                    except (TypeError, ValueError):
                        price = None
                    if price is None or price <= 0:
                        _fail_row("No price in Costway AU CSV feed")
                        continue
                    try:
                        stock = int(entry.get("Posted Inventory") or 0)
                    except (TypeError, ValueError):
                        stock = 0
                    result = {"price": price, "inventory": stock}
                elif uses_wallkoala:
                    if wallkoala_feed is None:
                        _fail_row(
                            "Upload a Wallkoala Excel file in Store Settings "
                            "(Vendor ID, Vendor Price, Vendor Inventory)."
                        )
                        continue
                    vendor_key = (listing.vendor_id or "").strip()
                    if not vendor_key:
                        _fail_row("Vendor ID is required for Wallkoala")
                        continue
                    entry = lookup_wallkoala_entry(wallkoala_feed, vendor_key)
                    if not entry:
                        _fail_row("Vendor ID not in Wallkoala Excel")
                        continue
                    price = entry.get("price")
                    if price is None:
                        _fail_row("No Vendor Price in Wallkoala Excel for this Vendor ID")
                        continue
                    try:
                        price = float(price)
                    except (TypeError, ValueError):
                        _fail_row("No Vendor Price in Wallkoala Excel for this Vendor ID")
                        continue
                    try:
                        stock = int(entry.get("inventory") or 0)
                    except (TypeError, ValueError):
                        stock = 0
                    result = {"price": price, "inventory": stock}
                elif url:
                    _flush_writes()
                    fetch_url = url
                    if "costco." in url_l:
                        try:
                            from catalog.vendor_url_resolve import canonicalize_costco_pdp_url
                            fetch_url = canonicalize_costco_pdp_url(
                                url,
                                nora_key,
                                listing.sku or "",
                                listing.external_variant_key or "",
                                listing.external_product_key or "",
                            ) or url
                        except Exception:
                            fetch_url = url
                    try:
                        result = get_price_and_stock(
                            fetch_url, region, session, vendor_code=src_code or None,
                        ) or {}
                    except Exception as exc:  # noqa: BLE001
                        if not uses_nora:
                            _fail_row(str(exc) or "Scrape failed.", immediate=True)
                            continue
                        logger.warning(
                            "Listing scrape failed SKU %s (Nora stock still applied): %s",
                            listing.sku,
                            exc,
                        )
                        result = {}

                    if result.get("ingest_only") and not uses_nora:
                        _fail_row(
                            "This vendor is ingest-only and cannot be scraped server-side.",
                            immediate=True,
                        )
                        continue

                    price = result.get("price")
                    stock = result.get("stock")
                    if result.get("inventory") is not None and stock is None:
                        stock = result.get("inventory")

                if uses_nora:
                    stock = lookup_nora_stock(nora_map, nora_key) or 0

                err = result.get("error_message") or result.get("error") or ""
                if price is None and stock is None and not uses_nora:
                    _fail_row(str(err) or "No price or stock returned.")
                    continue

                vendor_id = (
                    _vendor_id_from_source_code(src_code, price_by_vid, inv_by_vid)
                    or _vendor_id_from_url(url, price_by_vid, inv_by_vid)
                )
                pricing = _get_pricing_for_vendor_from_cache(vendor_id, price_by_vid, price_fb)
                if uses_nora and nora_vendor_pk:
                    inventory_settings = _get_inventory_for_vendor_from_cache(
                        nora_vendor_pk, inv_by_vid, inv_fb,
                    )
                elif uses_wallkoala and wallkoala_vendor_pk:
                    inventory_settings = _get_inventory_for_vendor_from_cache(
                        wallkoala_vendor_pk, inv_by_vid, inv_fb,
                    )
                else:
                    inventory_settings = _get_inventory_for_vendor_from_cache(
                        vendor_id, inv_by_vid, inv_fb,
                    )

                update_fields = [
                    "updated_at",
                    "inventory_sync_status",
                    "last_scrape_at",
                    "last_scrape_error",
                ]
                listing.last_scrape_at = now
                listing.last_scrape_error = ""
                listing.inventory_sync_status = InventorySyncStatus.SCRAPED

                if price is not None:
                    vp = _safe_decimal(price)
                    listing.vendor_price = vp
                    priced = _apply_pricing(vp, pricing)
                    if priced is None:
                        priced = vp
                    listing.sale_price = priced
                    listing.original_price = priced
                    cents = int(priced * 100)
                    listing.sale_price_cents = cents
                    listing.original_price_cents = cents
                    update_fields.extend(
                        [
                            "vendor_price",
                            "sale_price",
                            "original_price",
                            "sale_price_cents",
                            "original_price_cents",
                        ]
                    )
                    row["vendor_price"] = float(vp)
                    row["price"] = float(priced)
                elif uses_nora and price is None:
                    listing.last_scrape_error = (
                        "Nora stock applied; eBay price unavailable"
                        + (f" ({url[:80]})" if url else " (no Vendor URL)")
                    )[:500]

                if stock is not None:
                    try:
                        raw_stock = max(0, int(stock))
                    except (TypeError, ValueError):
                        raw_stock = 0
                    listing.inventory = clamp_listing_stock(
                        listing, int(_apply_inventory(raw_stock, inventory_settings)),
                    )
                    listing.infinite_quantity = False
                    update_fields.extend(["inventory", "infinite_quantity"])
                    row["inventory"] = listing.inventory

                row["ok"] = True
                scraped += 1
                rows.append(row)
                feed_only = uses_vevor or uses_costway or uses_wallkoala
                _queue_write(listing, immediate=not feed_only)
            _flush_writes()
        except Exception as scrape_exc:  # noqa: BLE001
            try:
                _flush_writes()
            except Exception:
                logger.exception("Could not save the last listing batch for store %s", store.id)
            _finish_progress(
                scraped=scraped,
                failed=failed + max(0, total - scraped - failed),
                message=(str(scrape_exc) or "Scrape failed.")[:200],
            )
            raise
    finally:
        try:
            close_amazon_session(session)
        except Exception:  # noqa: BLE001
            pass

    # Scrape only — leave status Scraped. Manual sync / schedule pushes to marketplace
    # (same flow as Reverb managed inventory).
    waiting = "".join(
        f"; {n} {code.upper()} listing(s) stay Pending until the desktop runner reports"
        for code, n in desktop_queued.items()
    )
    msg = (
        f"Scraped {scraped} listing(s)"
        + (f"; {failed} failed" if failed else "")
        + waiting
        + ". Use Manual sync or your schedule to push price/stock to the marketplace."
    )
    _finish_progress(
        scraped=scraped,
        failed=failed,
        message=msg,
    )
    return {
        "ok": scraped > 0 or bool(desktop_queued),
        "message": msg,
        "scraped": scraped,
        "failed": failed,
        "pushed": 0,
        "desktop_queued": desktop_queued,
        "rows": rows,
    }



# Publish stores the whole BulkUpsert body on every row. Loading thousands of
# those JSON blobs into the ingest worker is what SIGKILL (signal 9) was.
_LASOO_PUSH_DEFER = (
    "marketplace_request_json",
    "marketplace_response_json",
    "validation_errors_json",
)


def _lasoo_uploaded_qs(store, listing_ids=None, vendor_code=None):
    qs = StoreListing.objects.filter(
        store=store,
        status__in=[
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
        ],
    )
    if listing_ids:
        qs = qs.filter(id__in=listing_ids)
    return _filter_qs_by_source_vendor(qs, vendor_code)


def _lasoo_transient_failure(result) -> bool:
    """Connect/gateway blip. Splitting the batch can still update the SKUs."""
    if _lasoo_auth_failure(result):
        return False
    status = int(getattr(result, "status", 0) or 0)
    if status in (0, 429, 500, 502, 503, 504):
        return True
    msg = (getattr(result, "message", None) or "").lower()
    needles = (
        "prisma",
        "can't reach database",
        "cannot reach database",
        "timed out",
        "timeout",
        "bad gateway",
        "gateway timeout",
    )
    return any(needle in msg for needle in needles)


def _mark_lasoo_inventory_push(listings: list, *, ok: bool, message: str):
    """Record a price/stock push without taking the row out of Inventory.

    Publish uses ``_apply_lasoo_chunk``, which sets status to failed. That is
    correct for Created products. Inventory rows are already on Connect; a
    rejected batch must stay uploaded and show Failed on the sync badge.
    """
    now = timezone.now()
    err = (message or "").strip() or "Lasoo rejected the inventory update."
    note = f"Lasoo push: {err}"[:500]
    for listing in listings:
        fields = ["inventory_sync_status", "last_scrape_error", "updated_at"]
        if ok:
            listing.inventory_sync_status = InventorySyncStatus.SYNCED
            listing.last_uploaded_at = now
            fields.append("last_uploaded_at")
            if (listing.last_scrape_error or "").startswith("Lasoo push:"):
                listing.last_scrape_error = ""
        else:
            listing.inventory_sync_status = InventorySyncStatus.FAILED
            listing.last_scrape_error = note
        listing.save(update_fields=fields)


def _tick_lasoo_inventory_push(store, *, processed: int, failed: int, queued: int, batch: int, batches: int):
    from . import publish_progress as pub_prog

    live = pub_prog.get_publish_progress(store.id, scope=LASOO_INVENTORY_PUSH_SCOPE)
    if not live.get("active"):
        return
    pub_prog.tick_publish_progress(
        store.id,
        scope=LASOO_INVENTORY_PUSH_SCOPE,
        processed=processed,
        failed=failed,
        queued=queued,
        message=(
            f"Pushing {processed} of {queued} listing(s) to Lasoo "
            f"(batch {batch}/{batches})…"
        ),
    )


def _tick_reverb_inventory_push(store, *, processed: int, failed: int, queued: int):
    """Progress for a background Reverb push (no-op when the push runs in the request)."""
    from store_adapters import reverb_pacer

    from . import publish_progress as pub_prog

    live = pub_prog.get_publish_progress(store.id, scope=LASOO_INVENTORY_PUSH_SCOPE)
    if not live.get("active"):
        return
    pub_prog.tick_publish_progress(
        store.id,
        scope=LASOO_INVENTORY_PUSH_SCOPE,
        processed=processed,
        failed=failed,
        queued=queued,
        message=(
            f"Pushing {processed} of {queued} listing(s) to Reverb "
            f"({reverb_pacer.batch_size()} at a time, then a pause)…"
        ),
    )


def _upsert_lasoo_inventory_group(client, listings: list, state: dict) -> tuple[int, int, str, bool]:
    """BulkUpsert one group. Transient failures split down to a single SKU.

    Returns ``(pushed, failed, last_error, stop_remaining)``.
    ``stop_remaining`` is set on auth failure or after repeated single-SKU
    Connect outages so the rest of the catalog is not hammered.
    """
    if not listings:
        return 0, 0, "", False
    variants = [_listing_to_data(listing) for listing in listings]
    payload = mapper.build_bulk_upsert_payload(variants, client.auth_key)
    result = client.send("bulk_upsert", payload)
    ok, mapping_message, _mapping_errors = interpret_bulk_upsert(result)
    if ok:
        state["single_transient"] = 0
        _mark_lasoo_inventory_push(listings, ok=True, message="")
        return len(listings), 0, "", False

    last_error = mapping_message or getattr(result, "message", None) or "Lasoo rejected the inventory update."
    if _lasoo_auth_failure(result):
        _mark_lasoo_inventory_push(listings, ok=False, message=last_error)
        return 0, len(listings), last_error, True

    transient = _lasoo_transient_failure(result)
    if transient and len(listings) > 1 and state["single_transient"] < LASOO_INVENTORY_TRANSIENT_STOP:
        mid = max(1, len(listings) // 2)
        pushed_a, failed_a, err_a, stop_a = _upsert_lasoo_inventory_group(
            client, listings[:mid], state,
        )
        if stop_a:
            rest = listings[mid:]
            if rest:
                _mark_lasoo_inventory_push(rest, ok=False, message=err_a or last_error)
            return pushed_a, failed_a + len(rest), err_a or last_error, True
        pushed_b, failed_b, err_b, stop_b = _upsert_lasoo_inventory_group(
            client, listings[mid:], state,
        )
        return pushed_a + pushed_b, failed_a + failed_b, err_b or err_a or last_error, stop_b

    if transient and len(listings) == 1:
        state["single_transient"] += 1
    else:
        state["single_transient"] = 0
    _mark_lasoo_inventory_push(listings, ok=False, message=last_error)
    stop = state["single_transient"] >= LASOO_INVENTORY_TRANSIENT_STOP
    return 0, len(listings), last_error, stop


def _mark_lasoo_inventory_ids(ids, *, ok: bool, message: str):
    """Update sync badges for rows that were never loaded into memory."""
    if not ids:
        return
    now = timezone.now()
    if ok:
        StoreListing.objects.filter(id__in=list(ids)).update(
            inventory_sync_status=InventorySyncStatus.SYNCED,
            last_uploaded_at=now,
            updated_at=now,
        )
        return
    note = f"Lasoo push: {(message or '').strip() or 'Lasoo rejected the inventory update.'}"[:500]
    StoreListing.objects.filter(id__in=list(ids)).update(
        inventory_sync_status=InventorySyncStatus.FAILED,
        last_scrape_error=note,
        updated_at=now,
    )


def _load_lasoo_push_page(page_ids) -> list:
    """One inventory batch, without the stored Lasoo request/response JSON."""
    if not page_ids:
        return []
    return list(
        StoreListing.objects.filter(id__in=list(page_ids))
        .select_related("store", "store__marketplace")
        .defer(*_LASOO_PUSH_DEFER)
        .order_by("id")
    )


def _push_lasoo_inventory(user, store, listings) -> dict:
    """Search then upsert uploaded Lasoo rows one small page at a time.

    Search failures are not treated as "SKU missing". Missing SKUs are skipped
    and are not created. Listing status stays uploaded either way.

    ``listings`` may be a queryset. Only primary keys are read up front; each
    page is loaded, pushed, and dropped so an 8,000-row catalog does not sit
    in the ingest worker at once.
    """
    environment = store.lasoo_environment or Environment.STAGING
    client = LasooClient(store, environment)
    if isinstance(listings, list):
        ids = [row.id for row in listings]
    else:
        ids = list(listings.order_by("id").values_list("id", flat=True))
    if not ids:
        raise MarketplaceError(
            "No marketplace listings to push. Publish from Created products first."
        )
    queued = len(ids)
    pushed = 0
    failed = 0
    skipped: list[str] = []
    last_error = ""
    page_size = LASOO_INVENTORY_CHUNK
    batches = max(1, (queued + page_size - 1) // page_size)
    state = {"single_transient": 0}
    stop_remaining = False

    for batch_i, start in enumerate(range(0, queued, page_size), start=1):
        if stop_remaining:
            break
        ensure_db_connection()
        page_ids = ids[start:start + page_size]
        chunk = _load_lasoo_push_page(page_ids) if not isinstance(listings, list) else [
            row for row in listings if row.id in set(page_ids)
        ]
        confirmed = []
        for listing in chunk:
            sku = (listing.sku or listing.external_variant_key or "").strip() or str(listing.id)
            searched = _search_lasoo_listing(store, listing)
            if searched.get("found"):
                confirmed.append(listing)
            elif searched.get("ok"):
                skipped.append(sku)
            else:
                reason = (searched.get("message") or "Could not verify this SKU on Lasoo.").strip()
                _mark_lasoo_inventory_push([listing], ok=False, message=reason)
                failed += 1
                last_error = reason
        if confirmed and not stop_remaining:
            group_pushed, group_failed, group_error, stop_remaining = _upsert_lasoo_inventory_group(
                client, confirmed, state,
            )
            pushed += group_pushed
            failed += group_failed
            if group_error:
                last_error = group_error
            if stop_remaining:
                logger.warning(
                    "Lasoo inventory push stopped early store=%s batch=%s/%s msg=%s",
                    store.id, batch_i, batches, last_error,
                )
        if stop_remaining:
            rest_ids = ids[start + page_size:]
            if rest_ids:
                _mark_lasoo_inventory_ids(
                    rest_ids,
                    ok=False,
                    message=last_error or "Lasoo inventory push stopped.",
                )
                failed += len(rest_ids)
        del chunk
        _tick_lasoo_inventory_push(
            store,
            processed=pushed + failed + len(skipped),
            failed=failed,
            queued=queued,
            batch=batch_i,
            batches=batches,
        )

    if not pushed and not failed:
        sample = ", ".join(skipped[:8])
        raise MarketplaceError(
            "None of these listings exist in Lasoo Connect seller inventory. "
            "Inventory sync will not create new SKUs. Use Create + Publish for new "
            "products, or fix Hub SKUs to match Connect."
            + (f" Skipped: {sample}." if sample else "")
        )

    extra = ""
    if skipped:
        extra = (
            f" Skipped {len(skipped)} SKU(s) not in Connect"
            f" ({', '.join(skipped[:8])}"
            f"{'…' if len(skipped) > 8 else ''})."
        )
    if pushed and failed:
        message = (
            f"Pushed {pushed} listing(s) to Lasoo {environment}; {failed} failed."
            + (f" {last_error}" if last_error else "")
            + extra
        )
    elif pushed:
        message = f"Pushed {pushed} listing(s) to Lasoo {environment}.{extra}"
    else:
        message = (last_error or "Lasoo did not update inventory.") + extra
    return {
        "ok": pushed > 0 and failed == 0,
        "message": message,
        "pushed": pushed,
        "published": pushed,
        "uploaded": pushed,
        "failed": failed,
        "skipped": len(skipped),
        "rows": [],
        "environment": environment,
    }


def _enqueue_lasoo_inventory_push(
    user, store, listing_ids, *, vendor_code: str = "", queued: int, marketplace_label: str = "Lasoo",
) -> dict:
    from . import publish_progress as pub_prog
    from .tasks import push_store_inventory

    live = pub_prog.enrich_publish_progress(store.id, scope=LASOO_INVENTORY_PUSH_SCOPE)
    if live.get("active"):
        raise MarketplaceError(
            "An inventory push is already running for this store. Wait for it to finish — "
            "the Inventory progress bar stays visible if you leave and come back."
        )
    try:
        async_res = push_store_inventory.apply_async(
            args=[user.id, str(store.id), listing_ids, vendor_code or ""],
            queue="ingest",
        )
    except Exception as exc:
        logger.exception("Failed to enqueue %s inventory push store=%s", marketplace_label, store.id)
        raise MarketplaceError(
            "Could not start the inventory push worker. Try again in a moment."
        ) from exc

    job_id = str(getattr(async_res, "id", "") or "")
    message = (
        f"Updating {queued} listing(s) on {marketplace_label}. This can take a while. "
        "You can leave this page — progress stays on Inventory management."
    )
    pub_prog.begin_publish_progress(
        store.id,
        scope=LASOO_INVENTORY_PUSH_SCOPE,
        job_id=job_id,
        queued=queued,
        message=message,
    )
    return {
        "ok": True,
        "async": True,
        "job_id": job_id,
        "queued": queued,
        "pushed": 0,
        "failed": 0,
        "skipped": 0,
        "message": message,
        "rows": [],
    }


def push_inventory(
    user, store, listing_ids=None, vendor_code=None, *, allow_async=False, source: str = "manual_push",
) -> dict:
    """Push local price/stock to the marketplace (Manual sync for managed stores).

    ``source`` names the caller in the stock push history (Etsy and Reverb).
    """
    from catalog.stock_push_log import record_stock_push

    kind = marketplace_kind(store.marketplace)
    empty_push = (
        "No marketplace listings for this vendor to push."
        if (vendor_code or "").strip()
        else "No marketplace listings to push. Publish from Created products first."
    )
    if kind == "lasoo":
        qs = _lasoo_uploaded_qs(store, listing_ids, vendor_code)
        if allow_async:
            count = qs.count()
            if not count:
                raise MarketplaceError(empty_push)
            if count >= LASOO_PUSH_ASYNC_MIN:
                # Do not put thousands of SKUs in the broker message. The worker
                # re-reads the same uploaded rows one page at a time.
                return _enqueue_lasoo_inventory_push(
                    user,
                    store,
                    [str(pk) for pk in listing_ids] if listing_ids else None,
                    vendor_code=vendor_code or "",
                    queued=count,
                )
        elif not qs.exists():
            raise MarketplaceError(empty_push)
        return _push_lasoo_inventory(user, store, qs)
    if kind == "mydeal":
        from .mydeal import products as mydeal_products

        qs = StoreListing.objects.filter(
            store=store,
            status__in=[
                ListingStatus.UPLOADED_STAGING,
                ListingStatus.UPLOADED_PRODUCTION,
            ],
        )
        if listing_ids:
            qs = qs.filter(id__in=listing_ids)
        qs = _filter_qs_by_source_vendor(qs, vendor_code)
        listings = list(qs)
        if not listings:
            raise MarketplaceError(
                empty_push
            )
        result = mydeal_products.push_inventory(listings, store)
        if result.get("ok"):
            StoreListing.objects.filter(id__in=[l.id for l in listings]).update(
                inventory_sync_status=InventorySyncStatus.SYNCED,
            )
        return {
            "ok": bool(result.get("ok")),
            "message": result.get("message") or "",
            "pushed": result.get("updated") or 0,
            "failed": 0 if result.get("ok") else len(listings),
            "rows": [],
        }
    if kind in ("temu", "shopify"):
        if kind == "shopify":
            from .shopify import products as market_products
        else:
            from .temu import products as market_products

        qs = StoreListing.objects.filter(
            store=store,
            status__in=[
                ListingStatus.UPLOADED_STAGING,
                ListingStatus.UPLOADED_PRODUCTION,
            ],
        )
        if listing_ids:
            qs = qs.filter(id__in=listing_ids)
        qs = _filter_qs_by_source_vendor(qs, vendor_code)
        listings = list(qs)
        if not listings:
            raise MarketplaceError(
                empty_push
            )
        result = market_products.push_inventory(listings, store)
        if kind == "shopify":
            synced_ids = result.get("synced_ids") or []
        else:
            synced_ids = [l.id for l in listings] if result.get("ok") else []
        if synced_ids:
            StoreListing.objects.filter(id__in=synced_ids).update(
                inventory_sync_status=InventorySyncStatus.SYNCED,
            )
        return {
            "ok": bool(result.get("ok")),
            "message": result.get("message") or "",
            "pushed": result.get("updated") or 0,
            "failed": 0 if result.get("ok") else max(
                0, len(listings) - (result.get("updated") or 0) - (result.get("skipped") or 0)
            ),
            "skipped": result.get("skipped") or 0,
            "rows": [],
        }
    if kind == "bunnings":
        from .bunnings import products as bunnings_products

        qs = StoreListing.objects.filter(
            store=store,
            status__in=[
                ListingStatus.UPLOADED_STAGING,
                ListingStatus.UPLOADED_PRODUCTION,
            ],
        )
        if listing_ids:
            qs = qs.filter(id__in=listing_ids)
        qs = _filter_qs_by_source_vendor(qs, vendor_code)
        listings = list(qs)
        if not listings:
            raise MarketplaceError(
                empty_push
            )
        result = bunnings_products.push_inventory(listings, store)
        if result.get("ok"):
            StoreListing.objects.filter(id__in=[l.id for l in listings]).update(
                inventory_sync_status=InventorySyncStatus.SYNCED,
            )
        return {
            "ok": bool(result.get("ok")),
            "message": result.get("message") or "",
            "pushed": result.get("updated") or 0,
            "failed": 0 if result.get("ok") else len(listings),
            "rows": [],
        }
    if kind == "etsy":
        qs = StoreListing.objects.filter(
            store=store,
            status__in=[
                ListingStatus.UPLOADED_STAGING,
                ListingStatus.UPLOADED_PRODUCTION,
            ],
        )
        if listing_ids:
            qs = qs.filter(id__in=listing_ids)
        qs = _filter_qs_by_source_vendor(qs, vendor_code)
        listings = list(qs)
        if not listings:
            raise MarketplaceError(
                empty_push
            )
        adapter = get_adapter(store)
        pushed = 0
        failed = 0
        rows = []
        now = timezone.now()
        for listing in listings:
            row = {
                "id": str(listing.id),
                "sku": listing.sku or listing.external_variant_key,
                "ok": False,
                "error": "",
            }
            listing_id = (listing.external_product_key or "").strip()
            sku = (listing.sku or listing.external_variant_key or "").strip()
            if not listing_id or listing_id == sku or not etsy_listings.looks_like_etsy_listing_id(listing_id):
                try:
                    listing_id = adapter.lookup_listing_by_sku(sku) or listing_id
                except EtsyAPIError as exc:
                    row["error"] = str(exc) or "Could not look up Etsy listing."
                    failed += 1
                    rows.append(row)
                    continue
            if not listing_id or not etsy_listings.looks_like_etsy_listing_id(str(listing_id)):
                row["error"] = "No Etsy listing id. Publish the listing first."
                failed += 1
                rows.append(row)
                continue
            price = listing.sale_price if listing.sale_price not in (None, Decimal("0")) else listing.original_price
            try:
                adapter.update_product(
                    str(listing_id),
                    price=price,
                    stock=listing.inventory,
                    sku=sku,
                )
                record_stock_push(listing, listing.inventory, source=source, price=price)
                listing.external_product_key = str(listing_id)
                listing.last_uploaded_at = now
                listing.inventory_sync_status = InventorySyncStatus.SYNCED
                listing.save(
                    update_fields=[
                        "external_product_key",
                        "last_uploaded_at",
                        "inventory_sync_status",
                        "updated_at",
                    ]
                )
                row["ok"] = True
                pushed += 1
            except EtsyAPIError as exc:
                row["error"] = str(exc)
                record_stock_push(listing, listing.inventory, source=source, ok=False, error=str(exc), price=price)
                failed += 1
                listing.inventory_sync_status = InventorySyncStatus.FAILED
                listing.save(update_fields=["inventory_sync_status", "updated_at"])
            rows.append(row)
        return {
            "ok": pushed > 0 and failed == 0,
            "message": f"Pushed {pushed} listing(s) to Etsy." + (f" {failed} failed." if failed else ""),
            "pushed": pushed,
            "failed": failed,
            "rows": rows,
        }
    if kind != "reverb":
        raise MarketplaceError(
            "Inventory push is currently supported for Reverb, Lasoo, MyDeal, Etsy, "
            "Bunnings, and Temu managed stores."
        )

    qs = StoreListing.objects.filter(
        store=store,
        status__in=[
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
        ],
    )
    if listing_ids:
        qs = qs.filter(id__in=listing_ids)
    qs = _filter_qs_by_source_vendor(qs, vendor_code)
    listings = list(qs)
    if not listings:
        raise MarketplaceError(
            empty_push
        )
    from store_adapters import reverb_pacer

    if allow_async and reverb_pacer.enabled() and len(listings) > reverb_pacer.batch_size():
        # Updates are paced (60, then a pause), so a large push outlasts the web
        # request. Run it on the worker like Lasoo; progress shows on Inventory.
        return _enqueue_lasoo_inventory_push(
            user,
            store,
            [str(pk) for pk in listing_ids] if listing_ids else None,
            vendor_code=vendor_code or "",
            queued=len(listings),
            marketplace_label="Reverb",
        )

    adapter = get_adapter(store)
    pushed = 0
    failed = 0
    rows = []
    now = timezone.now()
    for index, listing in enumerate(listings):
        if index and index % 10 == 0:
            _tick_reverb_inventory_push(store, processed=index, failed=failed, queued=len(listings))
        row = {
            "id": str(listing.id),
            "sku": listing.sku or listing.external_variant_key,
            "ok": False,
            "error": "",
        }
        listing_id = (listing.external_product_key or "").strip()
        if not listing_id or listing_id == listing.sku:
            try:
                listing_id = (
                    adapter.lookup_listing_by_sku(listing.sku or listing.external_variant_key)
                    or listing_id
                )
            except ReverbAPIError as exc:
                row["error"] = str(exc) or "Could not look up Reverb listing."
                failed += 1
                rows.append(row)
                continue
        if not listing_id:
            row["error"] = "No Reverb listing id. Publish the listing first."
            failed += 1
            rows.append(row)
            continue

        extras = reverb_listings.parse_extras(listing)
        currency = extras.get("currency") or "USD"
        price = listing.sale_price if listing.sale_price not in (None, Decimal("0")) else listing.original_price
        try:
            adapter.update_product(
                listing_id,
                price=price,
                stock=listing.inventory,
                currency=currency,
            )
            record_stock_push(listing, listing.inventory, source=source, price=price)
            listing.external_product_key = listing_id
            listing.last_uploaded_at = now
            listing.inventory_sync_status = InventorySyncStatus.SYNCED
            listing.save(
                update_fields=[
                    "external_product_key",
                    "last_uploaded_at",
                    "inventory_sync_status",
                    "updated_at",
                ]
            )
            row["ok"] = True
            pushed += 1
        except ReverbAPIError as exc:
            row["error"] = str(exc) or "Reverb update failed."
            record_stock_push(listing, listing.inventory, source=source, ok=False, error=row["error"], price=price)
            listing.inventory_sync_status = InventorySyncStatus.FAILED
            listing.last_scrape_error = row["error"][:500]
            listing.save(update_fields=["inventory_sync_status", "last_scrape_error", "updated_at"])
            failed += 1
            logger.warning("Reverb inventory push failed SKU %s: %s", listing.sku, exc)
        rows.append(row)

    return {
        "ok": pushed > 0 and failed == 0,
        "message": (
            f"Pushed price/stock for {pushed} listing(s)"
            + (f"; {failed} failed." if failed else " to Reverb.")
        ),
        "pushed": pushed,
        "failed": failed,
        "rows": rows,
    }


def reset_inventory_status(user, store, scope: str = "failed", *, vendor_code=None,
                           exclude_vendor_codes=None) -> dict:
    """Reset inventory_sync_status to pending so Start Scraping can run again.

    ``vendor_code`` limits it to one store vendor; ``exclude_vendor_codes`` leaves vendors out
    (Auto Scheduling vendor times)."""
    scope = (scope or "failed").strip().lower()
    qs = StoreListing.objects.filter(
        store=store,
        status__in=[
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
            ListingStatus.READY,
            ListingStatus.FAILED,
        ],
    )
    if scope == "failed":
        qs = qs.filter(inventory_sync_status=InventorySyncStatus.FAILED)
    elif scope == "scraped":
        qs = qs.filter(inventory_sync_status=InventorySyncStatus.SCRAPED)
    elif scope == "all":
        pass
    else:
        raise MarketplaceError('Scope must be "failed", "scraped", or "all".')
    qs = _exclude_source_vendors(_filter_qs_by_source_vendor(qs, vendor_code), exclude_vendor_codes)

    updated = qs.update(
        inventory_sync_status=InventorySyncStatus.PENDING,
        last_scrape_error="",
    )
    return {
        "ok": True,
        "message": f"Reset {updated} listing(s) to Pending.",
        "updated": updated,
        "scope": scope,
    }


def _deactivate_store_and_schedule(store) -> None:
    """Stop a complete-store connection and its schedule after a full critical zero."""
    from stores.models import Store
    from sync.models import SyncSchedule

    Store.objects.filter(pk=store.pk).update(is_active=False)
    SyncSchedule.objects.filter(store=store).update(is_active=False)
    store.is_active = False


def critical_zero_inventory(user, store, *, failed_only: bool = False) -> dict:
    """Set stock to 0 and push it.

    ``failed_only`` zeros Failed listings and leaves the store active.
    The full action zeros every marketplace listing, then deactivates the store
    and its schedule — the same emergency stop as inventory-only Critical option.
    """
    qs = StoreListing.objects.filter(
        store=store,
        status__in=[
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
        ],
    )
    if failed_only:
        qs = qs.filter(inventory_sync_status=InventorySyncStatus.FAILED)
    listings = list(qs)
    if not listings:
        if failed_only:
            return {
                "ok": True,
                "message": "No failed listings to zero. The store stays active.",
                "zeroed": 0,
                "pushed": 0,
                "failed": 0,
                "rows": [],
                "store_deactivated": False,
                "schedule_deactivated": False,
            }
        raise MarketplaceError("No marketplace listings to zero.")

    for listing in listings:
        listing.inventory = 0
        listing.infinite_quantity = False
        listing.save(update_fields=["inventory", "infinite_quantity", "updated_at"])

    push_result = push_inventory(
        user, store, listing_ids=[str(l.id) for l in listings], allow_async=True,
        source="failed_zero" if failed_only else "critical_zero",
    )
    deactivated = False
    if not failed_only:
        _deactivate_store_and_schedule(store)
        deactivated = True
    deact_note = " Store and schedule are deactivated." if deactivated else " The store stays active."

    if push_result.get("async"):
        return {
            "ok": True,
            "async": True,
            "job_id": push_result.get("job_id") or "",
            "message": (
                f"Set stock to 0 on {len(listings)} listing(s). "
                + (push_result.get("message") or "")
                + deact_note
            ),
            "zeroed": len(listings),
            "local_zeroed": len(listings),
            "marketplace_push_ok": 0,
            "pushed": 0,
            "queued": push_result.get("queued") or len(listings),
            "failed": 0,
            "rows": [],
            "store_deactivated": deactivated,
            "schedule_deactivated": deactivated,
        }
    pushed = push_result.get("pushed", 0)
    return {
        "ok": push_result.get("ok"),
        "message": (
            f"Set stock to 0 on {len(listings)} listing(s). "
            + (push_result.get("message") or "")
            + deact_note
        ),
        "zeroed": len(listings),
        "local_zeroed": len(listings),
        "marketplace_push_ok": pushed,
        "pushed": pushed,
        "failed": push_result.get("failed", 0),
        "rows": push_result.get("rows") or [],
        "store_deactivated": deactivated,
        "schedule_deactivated": deactivated,
    }


def export_inventory_xlsx(user, store, sync_status: str = "") -> bytes:
    """Excel export of managed inventory listings."""
    from openpyxl import Workbook

    qs = StoreListing.objects.filter(
        store=store,
        status__in=[
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
        ],
    ).order_by("sku")
    sync_status = (sync_status or "").strip().lower()
    if sync_status in ("pending", "scraped", "synced", "failed"):
        qs = qs.filter(inventory_sync_status=sync_status)

    # Full rows plus an in-memory workbook ran past the 120s Gunicorn limit on
    # ~5,000-listing stores. Read only the sheet columns and stream the rows.
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("Inventory")
    headers = [
        "SKU",
        "Title",
        "Vendor URL",
        "Vendor Price",
        "Price",
        "Stock",
        "Inventory Sync",
        "Marketplace Status",
        "Last Scrape",
        "Last Push",
        "Scrape Error",
    ]
    ws.append(headers)
    rows = qs.values_list(
        "sku",
        "external_variant_key",
        "title",
        "vendor_url",
        "vendor_price",
        "sale_price",
        "inventory",
        "inventory_sync_status",
        "status",
        "last_scrape_at",
        "last_uploaded_at",
        "last_scrape_error",
    ).iterator(chunk_size=2000)
    for (
        sku, variant_key, title, vendor_url, vendor_price, sale_price, inventory,
        sync, listing_status, last_scrape_at, last_uploaded_at, scrape_error,
    ) in rows:
        ws.append([
            sku or variant_key,
            title,
            vendor_url,
            float(vendor_price) if vendor_price is not None else "",
            float(sale_price) if sale_price is not None else "",
            inventory,
            sync,
            listing_status,
            last_scrape_at.isoformat() if last_scrape_at else "",
            last_uploaded_at.isoformat() if last_uploaded_at else "",
            scrape_error or "",
        ])
    from .export_xlsx import _workbook_response_bytes
    return _workbook_response_bytes(wb)
