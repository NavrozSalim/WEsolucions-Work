"""Celery tasks for managed-store listings (orders + tickets sync + inventory scrape)."""
import logging

from celery import shared_task
from django.contrib.auth import get_user_model

from stores.models import Store

from . import order_service, ticket_service
from .errors import MarketplaceError

logger = logging.getLogger("listings")

# Store.region values used for US / AU order-ticket worker queues.
REGION_USA = "USA"
REGION_AU = "AU"
ORDER_TICKET_REGIONS = (REGION_USA, REGION_AU)


def _managed_stores_qs(*, region: str | None = None, marketplace_codes=None):
    """Active full_store queryset, optionally filtered by region and marketplace codes."""
    qs = Store.objects.filter(
        is_active=True,
        management_mode="full_store",
    ).select_related("marketplace", "user")
    if region:
        qs = qs.filter(region=region)
    if marketplace_codes is not None:
        qs = qs.filter(marketplace__code__in=list(marketplace_codes))
    return qs


def sync_store_tickets(*, region: str | None = None) -> dict:
    """Pull tickets for Lasoo + Reverb + Bunnings managed stores (optional region filter)."""
    stores = _managed_stores_qs(region=region, marketplace_codes=["lasoo", "reverb", "mydeal", "bunnings"])
    total_fetched = 0
    store_count = 0
    for store in stores:
        user = store.user
        if user is None:
            continue
        store_count += 1
        try:
            result = ticket_service.fetch(user, store, page=1, take=100)
            fetched = int(result.get("fetched") or 0)
            total_fetched += fetched
            logger.info(
                "Ticket sync region=%s store=%s marketplace=%s ok=%s supported=%s fetched=%s msg=%s",
                region or "all",
                store.id,
                getattr(store.marketplace, "code", None),
                result.get("ok"),
                result.get("marketplace_supported"),
                fetched,
                (result.get("message") or "")[:160],
            )
        except Exception:  # noqa: BLE001
            logger.exception("Ticket sync failed store=%s region=%s", store.id, region)
    return {"region": region or "all", "stores": store_count, "fetched": total_fetched}


def sync_store_orders(*, region: str | None = None, marketplace_codes=None) -> dict:
    """Pull orders for managed stores (default Lasoo + Reverb; optional region)."""
    codes = (
        marketplace_codes
        if marketplace_codes is not None
        else ["lasoo", "reverb", "mydeal", "etsy", "bunnings", "temu", "shopify"]
    )
    stores = _managed_stores_qs(region=region, marketplace_codes=codes)
    total_fetched = 0
    store_count = 0
    for store in stores:
        user = store.user
        if user is None:
            continue
        store_count += 1
        try:
            result = order_service.fetch(user, store)
            fetched = int(result.get("fetched") or 0)
            total_fetched += fetched
            logger.info(
                "Order sync region=%s store=%s marketplace=%s ok=%s fetched=%s msg=%s",
                region or "all",
                store.id,
                getattr(store.marketplace, "code", None),
                result.get("ok"),
                fetched,
                (result.get("message") or "")[:160],
            )
        except Exception:  # noqa: BLE001
            logger.exception("Order sync failed store=%s region=%s", store.id, region)
    return {"region": region or "all", "stores": store_count, "fetched": total_fetched}


@shared_task(name="listings.scrape_store_listings", bind=True, ignore_result=True)
def scrape_store_listings(self, user_id, store_id, listing_ids=None, job_generation=None):
    """Background vendor scrape for managed Inventory management.

    Runs on ``heavy-au`` / ``heavy-us`` (same regional workers as catalog Amazon/eBay).
    """
    from . import listing_service
    from . import scrape_progress as scrape_prog

    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        store = Store.objects.select_related("marketplace", "user").get(pk=store_id)
    except (User.DoesNotExist, Store.DoesNotExist):
        scrape_prog.finish_scrape_progress(
            store_id,
            message="Scrape cancelled: store or user not found.",
            job_generation=job_generation,
        )
        return {"ok": False, "error": "not_found"}

    scrape_prog.set_scrape_progress(
        store.id,
        job_generation=job_generation,
        active=True,
        phase="running",
        task_id=getattr(self.request, "id", None) or "",
        current_sku="",
        message="Worker started…",
    )
    try:
        return listing_service.scrape_listings(
            user, store, listing_ids, job_generation=job_generation,
        )
    except MarketplaceError as exc:
        scrape_prog.finish_scrape_progress(
            store.id,
            message=str(exc)[:200],
            job_generation=job_generation,
        )
        return {"ok": False, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Managed scrape task failed store=%s", store_id)
        scrape_prog.finish_scrape_progress(
            store.id,
            message=(str(exc) or "Scrape failed.")[:200],
            job_generation=job_generation,
        )
        return {"ok": False, "error": str(exc)}
    finally:
        scrape_prog.enrich_progress_from_listings(
            store_id,
            job_generation=job_generation,
        )


@shared_task(name="listings.ingest_bulk_upload", bind=True, ignore_result=True, max_retries=0)
def ingest_listing_bulk_upload(self, upload_id, action="", delete_scope=""):
    """Background Create / Mapped / Delete file import (ingest queue)."""
    from . import listing_service

    listing_service.ensure_db_connection()
    try:
        return listing_service.run_queued_bulk_import(upload_id, action or "", delete_scope or "")
    except Exception as exc:  # noqa: BLE001
        logger.exception("Listing bulk ingest task failed upload=%s", upload_id)
        listing_service.mark_listing_upload_failed(
            upload_id,
            str(exc) or "Import failed unexpectedly.",
        )
        return {"ok": False, "error": str(exc)}
    finally:
        listing_service.ensure_db_connection()


@shared_task(name="listings.lookup_marketplace_skus", bind=True, ignore_result=True)
def lookup_marketplace_skus(self, store_id, skus):
    """Background bulk marketplace SKU check (survives leaving the Catalog page)."""
    from . import marketplace_lookup
    from . import marketplace_lookup_progress as prog

    prog.set_lookup_progress(
        store_id,
        active=True,
        status="running",
        task_id=getattr(self.request, "id", None) or "",
        message="Worker started…",
    )
    try:
        return marketplace_lookup.run_marketplace_lookup_job(store_id, skus or [])
    except Exception as exc:  # noqa: BLE001
        logger.exception("Marketplace lookup task failed store=%s", store_id)
        return prog.finish_lookup_progress(
            store_id,
            status="error",
            message=(str(exc) or "Marketplace check failed.")[:200],
        )


@shared_task(name="listings.fetch_us_store_tickets", ignore_result=True)
def fetch_us_store_tickets():
    """Hourly on US orders VPS (queue orders-us): USA-region Lasoo + Reverb tickets."""
    return sync_store_tickets(region=REGION_USA)


@shared_task(name="listings.fetch_au_store_tickets", ignore_result=True)
def fetch_au_store_tickets():
    """Hourly on AU orders VPS (queue orders-au): AU-region Lasoo + Reverb tickets."""
    return sync_store_tickets(region=REGION_AU)


@shared_task(name="listings.fetch_us_store_orders", ignore_result=True)
def fetch_us_store_orders():
    """Hourly on US orders VPS (queue orders-us): USA-region Lasoo + Reverb orders."""
    return sync_store_orders(region=REGION_USA)


@shared_task(name="listings.fetch_au_store_orders", ignore_result=True)
def fetch_au_store_orders():
    """Hourly on AU orders VPS (queue orders-au): AU-region Lasoo + Reverb orders."""
    return sync_store_orders(region=REGION_AU)


@shared_task(name="listings.fetch_all_store_tickets", ignore_result=True)
def fetch_all_store_tickets():
    """Legacy/all-regions ticket sync (local/dev). Prefer fetch_us/au_store_tickets in prod."""
    return sync_store_tickets(region=None)


@shared_task(name="listings.fetch_all_reverb_orders", ignore_result=True)
def fetch_all_reverb_orders():
    """Legacy Reverb-only all-regions order sync. Prefer fetch_us/au_store_orders in prod."""
    return sync_store_orders(region=None, marketplace_codes=["reverb"])


@shared_task(
    name="listings.publish_store_listings",
    bind=True,
    ignore_result=False,
    soft_time_limit=7200,
    time_limit=7500,
)
def publish_store_listings(self, user_id, store_id, listing_ids=None):
    """Background MyDeal, Lasoo, or Bunnings listing publish on the ingest queue."""
    from . import listing_service
    from . import publish_progress as pub_prog
    from .models import ListingAction, ListingUpload

    my_id = str(getattr(getattr(self, "request", None), "id", "") or "")
    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        store = Store.objects.select_related("marketplace", "user").get(pk=store_id)
    except (User.DoesNotExist, Store.DoesNotExist):
        pub_prog.finish_publish_progress(
            store_id,
            job_id=my_id,
            error="not_found",
            message="Store or user not found.",
        )
        return {"ok": False, "error": "not_found", "message": "Store or user not found."}

    try:
        try:
            result = listing_service.publish(user, store, listing_ids)
        except MarketplaceError as exc:
            pub_prog.finish_publish_progress(
                store_id, job_id=my_id, error=str(exc), message=str(exc),
            )
            return {"ok": False, "error": str(exc), "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Listing publish task failed store=%s", store_id)
            msg = str(exc) or "Publish failed."
            pub_prog.finish_publish_progress(
                store_id, job_id=my_id, error=msg, message=msg,
            )
            return {"ok": False, "error": str(exc), "message": msg}

        uploaded = int(result.get("uploaded") or result.get("published") or 0)
        failed = int(result.get("failed") or 0)
        listing_service.record_activity(
            user,
            store,
            action=ListingAction.CREATE,
            source=ListingUpload.Source.SINGLE,
            filename="Publish to marketplace",
            total=uploaded + failed,
            success=uploaded,
            errors=failed,
            message=result.get("message") or "",
        )
        pub_prog.finish_publish_progress(
            store_id,
            job_id=my_id,
            message=result.get("message") or "",
            result={
                "ok": result.get("ok"),
                "published": uploaded,
                "uploaded": uploaded,
                "failed": failed,
                "message": result.get("message") or "",
            },
        )
        return result
    finally:
        try:
            listing_service.refresh_bunnings_file_statuses(store)
        except Exception:
            logger.exception("Bunnings file status refresh failed store=%s", store_id)
        live = pub_prog.get_publish_progress(store_id)
        if live.get("active") and (not my_id or live.get("job_id") == my_id):
            pub_prog.finish_publish_progress(store_id, job_id=my_id)


@shared_task(
    name="listings.push_store_inventory",
    bind=True,
    ignore_result=False,
    # 5 hours, with 15 minutes to shut down. Redis redelivers a task that is
    # still running at the 6-hour visibility timeout, so this stays under that.
    soft_time_limit=18000,
    time_limit=18900,
)
def push_store_inventory(self, user_id, store_id, listing_ids=None, vendor_code=None):
    """Background inventory push (Lasoo, large Reverb pushes) on the ingest queue."""
    from . import listing_service
    from . import publish_progress as pub_prog
    from .models import ListingAction, ListingUpload

    scope = listing_service.LASOO_INVENTORY_PUSH_SCOPE
    my_id = str(getattr(getattr(self, "request", None), "id", "") or "")
    User = get_user_model()
    try:
        user = User.objects.get(pk=user_id)
        store = Store.objects.select_related("marketplace", "user").get(pk=store_id)
    except (User.DoesNotExist, Store.DoesNotExist):
        pub_prog.finish_publish_progress(
            store_id,
            scope=scope,
            job_id=my_id,
            error="not_found",
            message="Store or user not found.",
        )
        return {"ok": False, "error": "not_found", "message": "Store or user not found."}

    try:
        try:
            result = listing_service.push_inventory(
                user,
                store,
                listing_ids,
                vendor_code=vendor_code or None,
                allow_async=False,
            )
        except MarketplaceError as exc:
            pub_prog.finish_publish_progress(
                store_id, scope=scope, job_id=my_id, error=str(exc), message=str(exc),
            )
            return {"ok": False, "error": str(exc), "message": str(exc)}
        except Exception as exc:  # noqa: BLE001
            logger.exception("Inventory push task failed store=%s", store_id)
            msg = str(exc) or "Inventory push failed."
            pub_prog.finish_publish_progress(
                store_id, scope=scope, job_id=my_id, error=msg, message=msg,
            )
            return {"ok": False, "error": str(exc), "message": msg}

        pushed = int(result.get("pushed") or 0)
        failed = int(result.get("failed") or 0)
        listing_service.record_activity(
            user,
            store,
            action=ListingAction.CREATE,
            source=ListingUpload.Source.SINGLE,
            filename="Push inventory to marketplace",
            total=pushed + failed,
            success=pushed,
            errors=failed,
            message=result.get("message") or "",
        )
        pub_prog.finish_publish_progress(
            store_id,
            scope=scope,
            job_id=my_id,
            message=result.get("message") or "",
            result={
                "ok": result.get("ok"),
                "pushed": pushed,
                "failed": failed,
                "skipped": result.get("skipped") or 0,
                "message": result.get("message") or "",
            },
        )
        return result
    finally:
        live = pub_prog.get_publish_progress(store_id, scope=scope)
        if live.get("active") and (not my_id or live.get("job_id") == my_id):
            pub_prog.finish_publish_progress(store_id, scope=scope, job_id=my_id)


@shared_task(name="listings.sync_bunnings_catalog_errors", ignore_result=True, soft_time_limit=600, time_limit=660)
def sync_bunnings_catalog_errors(store_id):
    """Read Bunnings Invalid data onto products that are still waiting on Create."""
    from django.core.cache import cache

    from .bunnings import products as bunnings_products

    try:
        store = Store.objects.select_related("marketplace").get(pk=store_id)
        bunnings_products.sync_invalid_catalog(store)
        from . import listing_service

        listing_service.refresh_bunnings_file_statuses(store)
    except Exception:
        logger.exception("Bunnings invalid-data sync failed store=%s", store_id)
    finally:
        cache.delete(bunnings_products.catalog_invalid_lock_key(store_id))


@shared_task(name="listings.check_auto_purchase_orders", ignore_result=True, soft_time_limit=3 * 3600)
def check_auto_purchase_orders(store_id: str, order_ids: list, retry_round: int = 0):
    """Auto Purchasing: match, scrape and price each order (heavy-au / heavy-us by store region).

    ``retry_round``: later rounds for orders whose vendor page was refused.
    """
    from .auto_purchase_check import run_purchase_checks

    counts = run_purchase_checks(store_id, order_ids, retry_round=retry_round)
    logger.info("Auto purchase check store=%s: %s", store_id, counts)
    return counts


@shared_task(name="listings.clear_stuck_tracking_jobs", ignore_result=True)
def clear_stuck_tracking_jobs():
    """Every 5 minutes: end jobs the laptop stopped reporting on (tracking: the orders are checked again;
    a purchase: the order asks to check the vendor account and is never bought again by itself)."""
    from stores.auto_order_bot import clear_stuck_tracking_jobs as clear

    from .auto_purchase_jobs import clear_stuck_order_jobs, clear_stuck_read_jobs

    clear_stuck_read_jobs()  # product-page reads no laptop took: their orders are decided without them
    try:
        clear_stuck_order_jobs()
    except Exception:
        logger.exception("Could not end the silent Order bot jobs")
    return clear()


@shared_task(name="listings.queue_order_tracking", ignore_result=True)
def queue_order_tracking():
    """Every few hours: a Tracking Bot job for each auto-purchase store with purchased orders not yet tracked."""
    from stores.auto_order_bot import clear_stuck_tracking_jobs as clear

    from .order_tracking import start_tracking

    clear()

    queued = 0
    for store in Store.objects.filter(is_active=True, user__isnull=False).exclude(auto_buy_vendor=""):
        try:
            queued += len(start_tracking(store, auto=True))
        except Exception:
            logger.exception("Tracking Bot schedule failed store=%s", store.id)
    logger.info("Tracking Bot schedule: %d job(s) queued", queued)
    return queued


@shared_task(name="listings.run_auto_order_schedules", ignore_result=True, soft_time_limit=600, time_limit=660)
def run_auto_order_schedules():
    """Every minute: scheduled ordering per Auto Purchasing vendor (fetch, check, then send that vendor's orders)."""
    from .auto_order_schedule import tick

    return tick()
