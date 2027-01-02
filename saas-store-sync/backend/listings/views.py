"""DRF endpoints for managed-store listings (created products) and orders."""
import csv
import io
import logging
from datetime import date

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from users.drf_permissions import HasOrdersPermission, needs_permission
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.models import Store

from core.throttles import ProgressReadRateThrottle
from store_adapters import get_adapter
from store_adapters.reverb_adapter import ReverbAPIError
from stores.credentials import marketplace_kind

from . import (
    csv_import,
    export_xlsx,
    listing_service,
    marketplace_lookup,
    order_profit_sheet,
    order_service,
    photo_upload,
    shipping_service,
    ticket_service,
    us_order_status,
)
from .errors import MarketplaceError
from .models import (
    InventorySyncStatus,
    ListingAction,
    ListingStatus,
    ListingUpload,
    MarketplaceOrder,
    OrderStatus,
    StoreListing,
    SupportTicket,
)
from .order_file_import import store_timezone
from .pagination import ListingPagination
from .photo_upload import PhotoUploadError
from .reverb import listings as reverb_listings
from .serializers import (
    ListingInputSerializer,
    ListingUploadSerializer,
    MarketplaceOrderSerializer,
    StoreListingSerializer,
    SupportTicketSerializer,
)

logger = logging.getLogger("listings")

INVENTORY_STATUSES = (
    ListingStatus.UPLOADED_STAGING,
    ListingStatus.UPLOADED_PRODUCTION,
)
CREATED_STATUSES = (
    ListingStatus.DRAFT,
    ListingStatus.VALIDATION_FAILED,
    ListingStatus.READY,
    ListingStatus.FAILED,
)


def _get_store(request, store_pk) -> Store:
    from users.org_scope import get_store_for_user

    return get_store_for_user(request.user, store_pk, select_related=('marketplace',))


def _vendor_code_on_store(store, raw_code):
    """Return a canonical vendor code when it is on the store, else an error Response.

    Blank means store-wide (``('', None)``).
    """
    code = str(raw_code or '').strip()
    if not code or code.lower() in ('all', 'none'):
        return '', None
    from stores.models import StoreVendorPriceSettings

    row = (
        StoreVendorPriceSettings.objects
        .filter(store=store, vendor__code__iexact=code)
        .select_related('vendor')
        .first()
    )
    if row is None:
        return '', Response(
            {'detail': 'That vendor is not on this store.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
    return (row.vendor.code or code), None


def _get_listing(request, store, pk) -> StoreListing:
    # Listings are scoped by store (org-shared); do not require listing.user == request.user.
    return get_object_or_404(StoreListing, pk=pk, store=store)


def _filter_listings(qs, request):
    view = (request.query_params.get('view') or '').strip().lower()
    if view == 'inventory':
        qs = qs.filter(status__in=INVENTORY_STATUSES)
    elif view == 'created':
        qs = qs.filter(status__in=CREATED_STATUSES)

    status_filter = request.query_params.get('status')
    if status_filter:
        qs = qs.filter(status=status_filter)

    sync_status = (request.query_params.get('sync_status') or '').strip().lower()
    if sync_status in ('pending', 'scraped', 'synced', 'failed'):
        qs = qs.filter(inventory_sync_status=sync_status)

    if request.query_params.get('errors') in ('1', 'true', 'yes'):
        qs = qs.filter(status=ListingStatus.VALIDATION_FAILED)

    search = (request.query_params.get('search') or '').strip()
    if search:
        from django.db.models import Q
        qs = qs.filter(
            Q(sku__icontains=search)
            | Q(title__icontains=search)
            | Q(external_variant_key__icontains=search)
            | Q(vendor_url__icontains=search)
        )
    return qs


class StoreListingListCreateView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get_throttles(self):
        if self.request.method == 'GET':
            return [ProgressReadRateThrottle()]
        return super().get_throttles()

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) == "mydeal":
            from .mydeal import products as mydeal_products

            try:
                mydeal_products.confirm_false_failed_uploads(store)
            except Exception:
                logger.exception("MyDeal confirm-on-load failed store=%s", store.id)
            mydeal_products.requeue_unconfirmed_uploads(store)
        if (
            (request.query_params.get('view') or '').strip().lower() == 'created'
            and marketplace_kind(store.marketplace) == 'bunnings'
        ):
            try:
                from .bunnings.products import enqueue_catalog_invalid_sync

                enqueue_catalog_invalid_sync(store)
            except Exception:
                logger.exception("Bunnings invalid-data check failed store=%s", store.id)
        qs = (
            StoreListing.objects.filter(store=store)
            .select_related('store')
            .prefetch_related(
                'store__vendor_price_settings__range_margins__price_range',
            )
        )
        qs = _filter_listings(qs, request).order_by('-updated_at', '-id')

        # Pagination is opt-in via page / page_size so Inventory and Created
        # products can page; legacy clients still receive a plain array.
        wants_page = (
            request.query_params.get('page') is not None
            or request.query_params.get('page_size') is not None
        )
        if not wants_page:
            return Response(StoreListingSerializer(qs, many=True).data)

        view = (request.query_params.get('view') or '').strip().lower()
        publishable_count = None
        if view == 'created':
            publishable_count = qs.filter(
                status__in=(ListingStatus.READY, ListingStatus.FAILED),
            ).count()

        paginator = ListingPagination()
        page = paginator.paginate_queryset(qs, request)
        payload = StoreListingSerializer(page, many=True).data
        response = paginator.get_paginated_response(payload)
        if publishable_count is not None:
            response.data['publishable_count'] = publishable_count
            from . import publish_progress as pub_prog
            response.data['publish_job'] = pub_prog.enrich_publish_progress(store.id)

        if view == 'inventory':
            # Pending scrapeable count (not limited to current page/search)
            # so Start Scraping (N) matches what the scrape job will process.
            inv_qs = StoreListing.objects.filter(
                store=store,
                status__in=INVENTORY_STATUSES,
                inventory_sync_status=InventorySyncStatus.PENDING,
            )
            empty_url = Q(vendor_url__isnull=True) | Q(vendor_url='')
            empty_vid = Q(vendor_id__isnull=True) | Q(vendor_id='')
            feed_with_sku = (
                (
                    Q(source_vendor_code__icontains='vevor')
                    | Q(source_vendor_code__icontains='costway')
                    | Q(source_vendor_code__icontains='wallkoala')
                )
                & ~Q(sku='')
            )
            # V8 always runs: a listing without a Vendor ID fails with the reason.
            scrapeable_count = inv_qs.exclude(
                empty_url & empty_vid & ~feed_with_sku & ~Q(source_vendor_code__iexact='v8')
            ).count()
            response.data['scrapeable_count'] = scrapeable_count
        return response


    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        ser = ListingInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        action = data.pop('action', ListingAction.CREATE)
        try:
            listing = listing_service.create(request.user, store, data, action=action)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        has_errors = listing.status == ListingStatus.VALIDATION_FAILED
        listing_service.record_activity(
            request.user, store,
            action=action,
            source=ListingUpload.Source.SINGLE,
            filename='Single listing',
            total=1,
            success=0 if has_errors else 1,
            errors=1 if has_errors else 0,
            rows=[{
                'sku': listing.sku,
                'variant_key': listing.external_variant_key,
                'valid': not has_errors,
                'errors': listing.validation_errors_json or [],
            }],
            message=f'Created listing {listing.external_variant_key}.',
        )
        return Response(StoreListingSerializer(listing).data, status=status.HTTP_201_CREATED)


class StoreListingPhotoUploadView(APIView):
    """Upload listing image files; returns public URLs for the photos field."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        uploads = request.FILES.getlist('photos') or request.FILES.getlist('files')
        if not uploads and request.FILES.get('photo'):
            uploads = [request.FILES['photo']]
        try:
            results = photo_upload.save_listing_photos(request, store, uploads)
        except PhotoUploadError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({
            'photos': results,
            'urls': [r['url'] for r in results],
        }, status=status.HTTP_201_CREATED)


class StoreReverbCategoriesView(APIView):
    """Reverb category catalog for dropdown / name→UUID mapping."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'reverb':
            return Response(
                {'detail': 'Categories catalog is only available for Reverb stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        q = (request.query_params.get('q') or '').strip()
        try:
            adapter = get_adapter(store)
            raw = adapter.list_categories_flat()
        except (ReverbAPIError, Exception) as exc:  # noqa: BLE001
            logger.warning('Reverb categories fetch failed: %s', exc)
            return Response(
                {'detail': str(exc) or 'Could not load Reverb categories.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        categories = reverb_listings.normalize_categories_for_ui(raw, q=q)
        # Cap large unfiltered responses for the UI
        if not q and len(categories) > 500:
            categories = categories[:500]
        return Response({'categories': categories})


class StoreReverbConditionsView(APIView):
    """Reverb condition catalog for dropdown."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'reverb':
            return Response(
                {'detail': 'Conditions catalog is only available for Reverb stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            adapter = get_adapter(store)
            raw = adapter.list_listing_conditions()
        except (ReverbAPIError, Exception) as exc:  # noqa: BLE001
            logger.warning('Reverb conditions fetch failed: %s', exc)
            return Response(
                {'detail': str(exc) or 'Could not load Reverb conditions.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        return Response({'conditions': reverb_listings.normalize_conditions_for_ui(raw)})


class StoreBunningsCategoriesView(APIView):
    """Bunnings Mirakl H11 category tree for the listing form."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        from listings.bunnings.client import BunningsClient
        from listings.bunnings import products as bunnings_products
        from listings.errors import MarketplaceError

        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'bunnings':
            return Response(
                {'detail': 'Categories catalog is only available for Bunnings stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        q = (request.query_params.get('q') or '').strip()
        try:
            client = BunningsClient(store)
            result = client.list_hierarchies()
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if not result.ok:
            return Response(
                {'detail': result.message or 'Could not load Bunnings categories.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        categories = bunnings_products.flatten_hierarchies(result.data, q=q, limit=0)
        return Response({'categories': categories})


class StoreBunningsLogisticsView(APIView):
    """Bunnings logistic classes for offer shipping."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        from listings.bunnings.client import BunningsClient
        from listings.bunnings import products as bunnings_products
        from listings.errors import MarketplaceError

        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'bunnings':
            return Response(
                {'detail': 'Logistic classes are only available for Bunnings stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            client = BunningsClient(store)
            result = client.list_logistic_classes()
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if not result.ok:
            return Response({'classes': [], 'detail': result.message or ''})
        return Response({'classes': bunnings_products.flatten_logistic_classes(result.data)})


class StoreBunningsCarriersView(APIView):
    """Bunnings OR23 carrier codes for the shipping modal."""
    permission_classes = [IsAuthenticated, needs_permission('catalog', 'orders')]

    def get(self, request, store_pk):
        from listings.bunnings.client import BunningsClient
        from listings.bunnings import orders as bunnings_orders
        from listings.errors import MarketplaceError

        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'bunnings':
            return Response(
                {'detail': 'Carriers are only available for Bunnings stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            client = BunningsClient(store)
            result = client.list_carriers()
        except MarketplaceError as exc:
            return Response(
                {
                    'carriers': bunnings_orders.carrier_choices(),
                    'detail': str(exc),
                }
            )
        if not result.ok:
            return Response(
                {
                    'carriers': bunnings_orders.carrier_choices(),
                    'detail': result.message or '',
                }
            )
        return Response({'carriers': bunnings_orders.carrier_choices(result.data)})


class StoreReverbShippingProvidersView(APIView):
    """Reverb shipping provider names for the Ship form (GET /api/shipping/providers)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog', 'orders')]

    def get(self, request, store_pk):
        from listings.reverb import orders as reverb_orders

        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'reverb':
            return Response(
                {'detail': 'Shipping providers are only available for Reverb stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response(reverb_orders.shipping_providers(store))


class StoreBunningsAttributesView(APIView):
    """Bunnings PM11 required/recommended attributes for a hierarchy."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        from listings.bunnings.client import BunningsClient
        from listings.bunnings import products as bunnings_products
        from listings.errors import MarketplaceError

        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'bunnings':
            return Response(
                {'detail': 'Product attributes are only available for Bunnings stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        hierarchy = (request.query_params.get('hierarchy') or request.query_params.get('category') or '').strip()
        if not hierarchy:
            return Response({'attributes': []})
        try:
            client = BunningsClient(store)
            result = client.list_product_attributes(hierarchy)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if not result.ok:
            return Response(
                {'detail': result.message or 'Could not load Bunnings category attributes.'},
                status=status.HTTP_502_BAD_GATEWAY,
            )
        attributes = bunnings_products.flatten_product_attributes(result.data)
        bunnings_products.attach_list_values(store, attributes)
        return Response({
            'hierarchy': hierarchy,
            'attributes': attributes,
        })


class StoreBunningsErrorReportView(APIView):
    """Excel of Bunnings/Mirakl errors for products that were not created."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        if marketplace_kind(store.marketplace) != 'bunnings':
            return Response(
                {'detail': 'Error reports are only available for Bunnings stores.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        listing_id = (request.query_params.get('listing') or '').strip()
        qs = StoreListing.objects.filter(store=store, status=ListingStatus.FAILED)
        if listing_id:
            qs = qs.filter(id=listing_id)
        listings = list(qs.order_by('sku', 'id'))
        if not listings:
            return Response(
                {'detail': 'No Bunnings products failed to be created.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        from listings.bunnings import products as bunnings_products

        blob = bunnings_products.error_report_xlsx(listings)
        sku = ''
        if len(listings) == 1:
            sku = (listings[0].sku or listings[0].external_variant_key or '').strip()
        filename = f'bunnings-not-created-{sku}.xlsx' if sku else 'bunnings-not-created.xlsx'
        filename = ''.join(ch if ch.isalnum() or ch in '-_.' else '_' for ch in filename)
        response = HttpResponse(
            blob,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class StoreListingDetailView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        listing = _get_listing(request, store, pk)
        return Response(StoreListingSerializer(listing).data)

    def put(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        listing = _get_listing(request, store, pk)
        ser = ListingInputSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        data.pop('action', None)
        try:
            listing = listing_service.update(listing, data)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        has_errors = listing.status == ListingStatus.VALIDATION_FAILED
        pushed = listing.status in (
            ListingStatus.UPLOADED_STAGING,
            ListingStatus.UPLOADED_PRODUCTION,
        )
        listing_service.record_activity(
            request.user, store,
            action=listing.action,
            source=ListingUpload.Source.SINGLE,
            filename=f'Edit {listing.external_variant_key}',
            total=1,
            success=0 if has_errors else 1,
            errors=1 if has_errors else 0,
            message=(
                f'Updated listing {listing.external_variant_key} and pushed to Lasoo.'
                if pushed and marketplace_kind(store.marketplace) == 'lasoo'
                else f'Updated listing {listing.external_variant_key}.'
            ),
        )
        return Response(StoreListingSerializer(listing).data)

    def delete(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        listing = _get_listing(request, store, pk)
        variant_key = listing.external_variant_key
        try:
            listing_service.delete(request.user, store, listing)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        listing_service.record_activity(
            request.user, store,
            action=ListingAction.DELETE,
            source=ListingUpload.Source.SINGLE,
            filename=f'Delete {variant_key}',
            total=1, success=1, errors=0,
            message=f'Deleted listing {variant_key}.',
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


def _template_hierarchies(raw) -> list[str]:
    if isinstance(raw, (list, tuple)):
        parts = raw
    else:
        parts = str(raw or '').replace(';', ',').split(',')
    return [str(part).strip() for part in parts if str(part).strip()]


def _mydeal_unmapped_delete_template(store):
    from listings.mydeal.unmapped_delete import unmapped_skus, uses_api

    try:
        skus = unmapped_skus(store)
    except MarketplaceError as exc:
        return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
    if not skus:
        detail = (
            'Every product on MyDeal is already mapped in this app.'
            if uses_api(store)
            else 'No unmapped SKUs on the MyDeal inventory template. '
                 'Upload the latest inventory template first.'
        )
        return Response({'detail': detail}, status=status.HTTP_404_NOT_FOUND)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator='\n')
    writer.writerow(csv_import.DELETE_TEMPLATE_HEADERS)
    for sku in skus:
        writer.writerow(['Delete', sku])
    resp = HttpResponse(out.getvalue(), content_type='text/csv')
    resp['Content-Disposition'] = 'attachment; filename="listing_template_delete_mydeal_unmapped.csv"'
    return resp


def _template_response(store, action: str, hierarchies: list[str], delete_scope: str = ''):
    action = (action or 'create').strip().lower()
    if (
        marketplace_kind(store.marketplace) == 'mydeal'
        and action == 'delete'
        and (delete_scope or '').strip().lower() == 'unmapped'
    ):
        return _mydeal_unmapped_delete_template(store)
    if marketplace_kind(store.marketplace) == 'bunnings' and action == 'update':
        from listings.bunnings.template_xlsx import build_correction_xlsx

        listings = list(
            StoreListing.objects.filter(
                store=store,
                status__in=(
                    ListingStatus.DRAFT,
                    ListingStatus.VALIDATION_FAILED,
                    ListingStatus.READY,
                    ListingStatus.FAILED,
                ),
            ).order_by('sku', 'id')
        )
        if not listings:
            return Response(
                {'detail': 'No created products to update. Use Create for a new product, or the pencil icon to fix one product.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        content = build_correction_xlsx(store, listings)
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = 'attachment; filename="bunnings-products-to-update.xlsx"'
        return resp
    if marketplace_kind(store.marketplace) == 'bunnings' and action in ('create', 'mapped'):
        from listings.bunnings.template_xlsx import build_template_xlsx

        content = build_template_xlsx(action, store=store, hierarchies=hierarchies or None)
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        name = f'listing_template_{action}.xlsx'
    else:
        resp = HttpResponse(
            csv_import.build_template_csv(action, store=store, hierarchies=hierarchies or None),
            content_type='text/csv',
        )
        name = f'listing_template_{action}.csv'
    resp['Content-Disposition'] = f'attachment; filename="{name}"'
    return resp


class StoreListingTemplateView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        action = (request.query_params.get('action') or 'create').strip().lower()
        raw_hierarchies = (
            request.query_params.get('hierarchies')
            or request.query_params.get('hierarchy')
            or ''
        )
        return _template_response(
            store, action, _template_hierarchies(raw_hierarchies),
            request.query_params.get('scope') or '',
        )

    def post(self, request, store_pk):
        """Same file as GET, with the category list in the body so Select all is not URL-limited."""
        store = _get_store(request, store_pk)
        action = (request.data.get('action') or 'create').strip().lower()
        raw_hierarchies = request.data.get('hierarchies')
        if raw_hierarchies in (None, ''):
            raw_hierarchies = request.data.get('hierarchy') or ''
        return _template_response(store, action, _template_hierarchies(raw_hierarchies))


class StoreListingBulkUploadView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        upload = request.FILES.get('file')
        if not upload:
            return Response({'detail': 'Attach a CSV or XLSX file as "file".'},
                            status=status.HTTP_400_BAD_REQUEST)
        action = (request.data.get('action') or request.POST.get('action') or '').strip().lower()
        delete_scope = (request.data.get('delete_scope') or '').strip().lower()
        try:
            result = listing_service.queue_bulk_import(
                request.user, store, upload.name, upload.read(), action=action,
                delete_scope=delete_scope,
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_202_ACCEPTED)


class StoreListingUploadHistoryView(APIView):
    """List managed listing activity.

    Query ``?scope=history`` (default): bulk Create/Mapped/Delete files and
    single Create/Delete. ``?scope=logs``: Edit / Publish / Push inventory and
    other non-history rows. ``?scope=all``: everything.
    """
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        scope = request.query_params.get('scope', 'history')
        if marketplace_kind(store.marketplace) == 'bunnings' and scope != 'logs':
            try:
                listing_service.refresh_bunnings_file_statuses(store)
            except Exception:
                logger.exception("Bunnings file status refresh failed store=%s", store.id)
        qs = listing_service.filter_listing_uploads(
            ListingUpload.objects.filter(store=store).select_related('user').defer('rows_json'),
            scope=scope,
        )
        return Response(ListingUploadSerializer(qs, many=True).data)


def _listing_upload_safe_name(upload: ListingUpload) -> str:
    name = (upload.filename or 'upload').rsplit('.', 1)[0]
    return ''.join(c if c.isalnum() or c in '-_' else '_' for c in name)[:80] or 'upload'


def _listing_upload_row_error_text(row: dict) -> str:
    errs = row.get('errors') or []
    if isinstance(errs, list):
        return '; '.join(str(e).replace('\n', ' ') for e in errs if e)
    return str(errs).replace('\n', ' ') if errs else ''


def _listing_upload_status_text(
    listing,
    *,
    row_ok: bool,
    imported: bool,
    err_text: str = '',
    upload_action: str = '',
) -> str:
    """Status cell for template-style export: Created / Mapped / Deleted / Error."""
    if not row_ok:
        reason = (err_text or 'Import failed.').strip()
        return f'Error: {reason}' if not reason.lower().startswith('error') else reason
    if listing is not None:
        if listing.status == ListingStatus.VALIDATION_FAILED:
            errs = listing.validation_errors_json or []
            if isinstance(errs, list):
                reason = '; '.join(str(e) for e in errs if e)
            else:
                reason = str(errs or 'Validation failed.')
            return f'Error: {reason}' if reason else 'Error: Validation failed.'
        if listing.status == ListingStatus.FAILED:
            return 'Error: Marketplace upload failed.'
    action = (upload_action or getattr(listing, 'action', '') or '').lower()
    if action == ListingAction.MAPPED:
        return 'Mapped'
    if action == ListingAction.DELETE_SYSTEM:
        return 'Deleted from system'
    if action == ListingAction.DELETE:
        return 'Deleted'
    if imported or row_ok:
        return 'Created'
    return 'Skipped'


def _listing_upload_has_template_fields(rows: list) -> bool:
    return any(isinstance(r.get('fields'), dict) and r.get('fields') for r in rows)


def _listing_upload_write_rows(upload: ListingUpload, writer, *, errors_only: bool) -> None:
    """Write upload rows to a csv-like writer (writerow)."""
    rows = upload.rows_json if isinstance(upload.rows_json, list) else []
    if errors_only:
        rows = [r for r in rows if not r.get('valid', True) or r.get('errors')]

    if not rows:
        msg = (upload.message or '').replace('\n', ' ')
        writer.writerow(['Row', 'SKU', 'Status', 'Error Logs'])
        if errors_only and (upload.error_rows or upload.status == ListingUpload.Status.FAILED):
            writer.writerow(['', '', f'Error: {msg or "Upload failed"}', msg or 'Upload failed'])
        elif not errors_only:
            label = (
                f'Error: {msg}' if (upload.error_rows or upload.status == ListingUpload.Status.FAILED)
                else 'Created'
            )
            writer.writerow(['', upload.filename or '', label, msg])
        return

    keys = set()
    for r in rows:
        for field in ('sku', 'variant_key'):
            val = (r.get(field) or '').strip()
            if val:
                keys.add(val)
        fields = r.get('fields') if isinstance(r.get('fields'), dict) else {}
        for field in ('sku', 'variant_key'):
            val = str(fields.get(field) or '').strip()
            if val:
                keys.add(val)
    listings_by_key = {}
    if keys:
        qs = StoreListing.objects.filter(store_id=upload.store_id).filter(
            Q(sku__in=keys) | Q(external_variant_key__in=keys)
        ).only('sku', 'external_variant_key', 'status', 'action', 'validation_errors_json')
        for listing in qs:
            for key in (listing.sku, listing.external_variant_key):
                k = (key or '').strip()
                if k:
                    listings_by_key[k] = listing

    use_template = _listing_upload_has_template_fields(rows)
    store = getattr(upload, 'store', None)
    if store is None and upload.store_id:
        store = Store.objects.filter(pk=upload.store_id).select_related('marketplace').first()
    field_specs = csv_import.export_field_specs(store) if use_template else []

    if use_template:
        writer.writerow([header for _, header in field_specs] + ['Status'])
    else:
        writer.writerow(['Row', 'SKU', 'Status', 'Error Logs'])

    for r in rows:
        fields = r.get('fields') if isinstance(r.get('fields'), dict) else {}
        sku = (r.get('sku') or fields.get('sku') or r.get('variant_key') or '').strip()
        variant = (r.get('variant_key') or fields.get('variant_key') or sku).strip()
        err_text = _listing_upload_row_error_text(r)
        row_ok = r.get('valid', True) and not err_text
        listing = listings_by_key.get(sku) or listings_by_key.get(variant)

        if listing and listing.status == ListingStatus.VALIDATION_FAILED and not err_text:
            errs = listing.validation_errors_json or []
            if isinstance(errs, list):
                err_text = '; '.join(str(e).replace('\n', ' ') for e in errs if e)
            row_ok = False
        if listing and listing.status == ListingStatus.FAILED and not err_text:
            err_text = 'Marketplace upload failed.'
            row_ok = False

        status_text = _listing_upload_status_text(
            listing,
            row_ok=row_ok,
            imported=bool(r.get('imported')),
            err_text=err_text,
            upload_action=upload.action or '',
        )

        if use_template:
            cells = []
            for key, _header in field_specs:
                val = fields.get(key, '')
                if key == 'action' and not val:
                    val = (upload.action or '').capitalize()
                if key == 'store_name' and not val and store is not None:
                    val = store.name or ''
                if key == 'marketplace_name' and not val and store is not None:
                    mp = getattr(store, 'marketplace', None)
                    val = getattr(mp, 'name', None) or ''
                if isinstance(val, bool):
                    val = 'true' if val else 'false'
                cells.append('' if val is None else str(val))
            cells.append(status_text)
            writer.writerow(cells)
        else:
            short = status_text
            if short.startswith('Error: '):
                short_status, short_err = 'Error', short[7:]
            else:
                short_status, short_err = short, err_text
            writer.writerow([
                r.get('row_number') or '',
                sku or variant,
                short_status,
                short_err or err_text,
            ])


def _listing_upload_csv_response(upload: ListingUpload, *, errors_only: bool) -> HttpResponse:
    """Export upload rows as CSV (tests + fallback)."""
    response = HttpResponse(content_type='text/csv')
    suffix = '_errors' if errors_only else '_export'
    safe = _listing_upload_safe_name(upload)
    response['Content-Disposition'] = f'attachment; filename="{safe}{suffix}.csv"'
    writer = csv.writer(response)
    _listing_upload_write_rows(upload, writer, errors_only=errors_only)
    return response


def _listing_upload_xlsx_response(upload: ListingUpload, *, errors_only: bool) -> HttpResponse:
    """Excel download: original template columns plus Status / error description."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    class _ListWriter:
        def __init__(self):
            self.rows = []

        def writerow(self, row):
            self.rows.append(['' if c is None else str(c) for c in row])

    table = _ListWriter()
    _listing_upload_write_rows(upload, table, errors_only=errors_only)
    wb = Workbook()
    ws = wb.active
    ws.title = 'Errors' if errors_only else 'Export'
    bold = Font(bold=True)
    for r_i, row in enumerate(table.rows, start=1):
        for c_i, val in enumerate(row, start=1):
            cell = ws.cell(r_i, c_i, val)
            if r_i == 1:
                cell.font = bold
    buf = io.BytesIO()
    wb.save(buf)
    response = HttpResponse(
        buf.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    suffix = '_errors.xlsx' if errors_only else '_export.xlsx'
    safe = _listing_upload_safe_name(upload)
    response['Content-Disposition'] = f'attachment; filename="{safe}{suffix}"'
    return response


def _listing_upload_file_or_pending(upload: ListingUpload, *, errors_only: bool):
    if upload.status in (ListingUpload.Status.PENDING, ListingUpload.Status.PROCESSING) and not upload.rows_json:
        return Response(
            {'detail': 'This file is still being processed. Try again when status is no longer Pending.'},
            status=status.HTTP_409_CONFLICT,
        )
    return _listing_upload_xlsx_response(upload, errors_only=errors_only)


class StoreListingUploadErrorFileView(APIView):
    """Download failed rows from a managed Upload history entry as Excel."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk, upload_id):
        store = _get_store(request, store_pk)
        upload = get_object_or_404(ListingUpload, id=upload_id, store=store)
        return _listing_upload_file_or_pending(upload, errors_only=True)


class StoreListingUploadExportView(APIView):
    """Export all rows from a managed Upload history entry as Excel."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk, upload_id):
        store = _get_store(request, store_pk)
        upload = get_object_or_404(ListingUpload, id=upload_id, store=store)
        return _listing_upload_file_or_pending(upload, errors_only=False)


class StoreListingUploadDeleteView(APIView):
    """Delete an Upload history entry; optionally remove listings from system / marketplace."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def delete(self, request, store_pk, upload_id):
        store = _get_store(request, store_pk)
        upload = get_object_or_404(ListingUpload, id=upload_id, store=store)
        # Accept JSON body or query params.
        data = request.data if isinstance(request.data, dict) else {}
        def _flag(name: str) -> bool:
            raw = data.get(name, request.query_params.get(name, False))
            if isinstance(raw, bool):
                return raw
            return str(raw).strip().lower() in ('1', 'true', 'yes', 'on')

        delete_system = _flag('delete_system')
        delete_marketplace = _flag('delete_marketplace')
        try:
            result = listing_service.delete_upload(
                request.user,
                store,
                upload,
                delete_system=delete_system,
                delete_marketplace=delete_marketplace,
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK)


class StoreListingMarketplaceLookupView(APIView):
    """Live SKU check on the store marketplace (Lasoo / Reverb / Bunnings / MyDeal).

    GET  ?sku=… → single lookup JSON
    POST JSON {skus:[…]} / {text:"…"} / multipart file → start background bulk job
    POST …?parse_only=1 → parse SKUs only
    POST …?sync=1 → legacy synchronous bulk (small batches only)
    """
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        sku = (request.query_params.get('sku') or '').strip()
        try:
            result = marketplace_lookup.lookup_sku(store, sku)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        data = request.data if isinstance(request.data, dict) else {}
        source = str(
            data.get('source') or request.query_params.get('source') or ''
        ).strip().lower()
        all_listings = (
            source in ('store', 'listings', 'all')
            or data.get('all_listings') in (True, '1', 'true', 'yes', 1)
            or str(request.query_params.get('all_listings') or '').lower() in (
                '1', 'true', 'yes',
            )
        )
        skus = []
        upload = request.FILES.get('file') or request.FILES.get('skus')
        if all_listings:
            skus = marketplace_lookup.store_listing_skus(store)
            if not skus:
                return Response(
                    {'detail': 'This store has no listings to check.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        elif upload is not None:
            try:
                skus = marketplace_lookup.parse_skus_from_file(
                    upload.read(),
                    filename=getattr(upload, 'name', '') or '',
                )
            except Exception as exc:  # noqa: BLE001
                return Response(
                    {'detail': f'Could not read SKU file: {exc}'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        else:
            data = request.data if isinstance(request.data, dict) else {}
            if data.get('skus') is not None:
                skus = marketplace_lookup.parse_sku_list(data.get('skus'))
            else:
                skus = marketplace_lookup.parse_sku_list(
                    data.get('text') or data.get('sku') or ''
                )

        parse_only = str(request.query_params.get('parse_only') or '').lower() in (
            '1', 'true', 'yes',
        )
        if parse_only:
            cleaned = marketplace_lookup.parse_sku_list(skus)
            if not cleaned:
                return Response(
                    {'detail': 'Provide at least one SKU.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if len(cleaned) > marketplace_lookup.BULK_TOTAL_MAX_SKUS:
                return Response(
                    {
                        'detail': (
                            f'Too many SKUs ({len(cleaned)}). '
                            f'Maximum is {marketplace_lookup.BULK_TOTAL_MAX_SKUS} per run.'
                        ),
                    },
                    status=status.HTTP_400_BAD_REQUEST,
                )
            return Response({
                'ok': True,
                'total': len(cleaned),
                'skus': cleaned,
                'batch_size': marketplace_lookup.BULK_MAX_SKUS,
                'max_skus': marketplace_lookup.BULK_TOTAL_MAX_SKUS,
            })

        sync = str(request.query_params.get('sync') or '').lower() in (
            '1', 'true', 'yes',
        )
        if sync:
            try:
                result = marketplace_lookup.lookup_skus_bulk(store, skus)
            except MarketplaceError as exc:
                return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
            download = str(request.query_params.get('download') or '').lower() in (
                '1', 'true', 'yes', 'csv',
            )
            if download:
                content = marketplace_lookup.build_lookup_csv(result)
                response = HttpResponse(content, content_type='text/csv')
                response['Content-Disposition'] = (
                    'attachment; filename="marketplace_sku_check.csv"'
                )
                return response
            return Response(result)

        try:
            result = marketplace_lookup.start_marketplace_lookup_async(store, skus)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class StoreListingMarketplaceLookupProgressView(APIView):
    """Poll background marketplace SKU check status (survives page leave)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import marketplace_lookup_progress as prog
        return Response(prog.public_lookup_progress(store.id))


class StoreListingMarketplaceLookupCancelView(APIView):
    """Request cancel of an in-flight marketplace SKU check."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import marketplace_lookup_progress as prog
        cur = prog.get_lookup_progress(store.id)
        if not cur.get('active'):
            return Response({
                'ok': True,
                'cancelled': False,
                'message': 'No marketplace check is running.',
                **prog.public_lookup_progress(store.id),
            })
        prog.request_lookup_cancel(store.id)
        return Response({
            'ok': True,
            'cancelled': True,
            'message': 'Cancel requested. Partial results will be available shortly.',
            **prog.public_lookup_progress(store.id),
        })


class StoreListingMarketplaceLookupDownloadView(APIView):
    """Download CSV for the latest marketplace SKU check results (including cancelled partial)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import marketplace_lookup_progress as prog
        cur = prog.get_lookup_progress(store.id)
        rows = cur.get('rows') or []
        if not rows:
            return Response(
                {'detail': 'No marketplace check results to download yet.'},
                status=status.HTTP_404_NOT_FOUND,
            )
        content = marketplace_lookup.build_lookup_csv({
            'rows': rows,
            'found': cur.get('found'),
            'not_found': cur.get('not_found'),
            'errors': cur.get('errors'),
        })
        response = HttpResponse(content, content_type='text/csv')
        response['Content-Disposition'] = (
            'attachment; filename="marketplace_sku_check.csv"'
        )
        return response


class StoreListingPublishView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        listing_ids = request.data.get('listing_ids') or None
        if listing_ids is not None and not isinstance(listing_ids, list):
            listing_ids = None
        kind = marketplace_kind(store.marketplace)
        use_async = kind in ("mydeal", "lasoo", "bunnings")
        try:
            if use_async:
                result = listing_service.start_publish_async(request.user, store, listing_ids)
                if result.get("async"):
                    return Response(result, status=status.HTTP_202_ACCEPTED)
            else:
                result = listing_service.publish(request.user, store, listing_ids)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        published = result.get('published') or result.get('uploaded') or 0
        failed = result.get('failed') or 0
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        if published or failed:
            listing_service.record_activity(
                request.user, store,
                action=ListingAction.CREATE,
                source=ListingUpload.Source.SINGLE,
                filename='Publish to marketplace',
                total=published + failed,
                success=published,
                errors=failed,
                message=result.get('message') or '',
            )
        return Response(result, status=code)


class StoreListingPublishJobView(APIView):
    """Poll Celery MyDeal publish status."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk, job_id):
        from celery.result import AsyncResult

        store = _get_store(request, store_pk)
        result = AsyncResult(job_id)
        data = {
            'job_id': job_id,
            'status': result.status.lower() if result.status else 'unknown',
            'ready': result.ready(),
            'successful': result.successful() if result.ready() else None,
        }
        if result.ready():
            if result.successful():
                data['result'] = result.result
            else:
                data['error'] = str(result.result) if result.result else 'Publish failed'
            from . import publish_progress as pub_prog
            live = pub_prog.get_publish_progress(store.id)
            if live.get('active') and live.get('job_id') == str(job_id):
                payload = data.get('result') if isinstance(data.get('result'), dict) else None
                pub_prog.finish_publish_progress(
                    store.id,
                    job_id=str(job_id),
                    message=(payload or {}).get('message') or data.get('error') or '',
                    error=data.get('error') or '',
                    result=payload,
                )
        return Response(data)


class StoreListingPublishProgressView(APIView):
    """Live Created-products publish banner (survives reload and leaving the page)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import publish_progress as pub_prog
        data = pub_prog.enrich_publish_progress(store.id)
        data['store_id'] = str(store.id)
        return Response(data)


class StoreListingScrapeView(APIView):
    """Start managed listing scrape in the background (progress survives reload)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        listing_ids = request.data.get('listing_ids') or None
        vendor_code, vendor_err = _vendor_code_on_store(store, request.data.get('vendor_code'))
        if vendor_err is not None:
            return vendor_err
        try:
            result = listing_service.start_scrape_async(
                request.user, store, listing_ids, vendor_code=vendor_code or None,
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_200_OK)


class StoreListingScrapeCancelView(APIView):
    """Stop an in-flight managed listing scrape (Lasoo / Reverb / Etsy inventory)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog', 'stores')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        result = listing_service.cancel_scrape(request.user, store)
        return Response(result, status=status.HTTP_200_OK)


class StoreListingScrapeProgressView(APIView):
    """Live scrape progress for managed Inventory management (processed/total).

    Counts come from listing statuses when a scrape is active (catalog-style).
    """
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import scrape_progress as scrape_prog
        data = scrape_prog.enrich_progress_from_listings(store.id)
        data['store_id'] = str(store.id)
        return Response(data)


class StoreListingPushInventoryView(APIView):
    """Push local price/stock to marketplace for already-uploaded listings."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        listing_ids = request.data.get('listing_ids') or None
        vendor_code, vendor_err = _vendor_code_on_store(store, request.data.get('vendor_code'))
        if vendor_err is not None:
            return vendor_err
        try:
            result = listing_service.push_inventory(
                request.user, store, listing_ids, vendor_code=vendor_code or None,
                allow_async=True,
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if result.get('async'):
            return Response(result, status=status.HTTP_202_ACCEPTED)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        if result.get('pushed'):
            listing_service.record_activity(
                request.user, store,
                action=ListingAction.CREATE,
                source=ListingUpload.Source.SINGLE,
                filename='Push inventory to marketplace',
                total=result.get('pushed', 0),
                success=result.get('pushed', 0),
                errors=result.get('failed', 0),
                message=result.get('message') or '',
            )
        return Response(result, status=code)


class StoreListingPushInventoryProgressView(APIView):
    """Live Inventory Manual sync banner (survives reload and leaving the page)."""
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    throttle_classes = [ProgressReadRateThrottle]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        from . import publish_progress as pub_prog
        data = pub_prog.enrich_publish_progress(
            store.id, scope=listing_service.LASOO_INVENTORY_PUSH_SCOPE,
        )
        data['store_id'] = str(store.id)
        return Response(data)


class StoreListingResetInventoryView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        scope = (request.data.get('scope') or 'failed').strip().lower()
        try:
            result = listing_service.reset_inventory_status(request.user, store, scope=scope)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class StoreListingCriticalInventoryView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        action = (request.data.get('action') or 'zero_inventory').strip().lower()
        if action not in ('zero_inventory', 'failed_zero'):
            return Response(
                {'detail': 'Supported actions: zero_inventory, failed_zero'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = listing_service.critical_zero_inventory(
                request.user, store, failed_only=(action == 'failed_zero'),
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreListingInventoryExportView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        sync_status = (request.query_params.get('sync_status') or '').strip()
        content = listing_service.export_inventory_xlsx(
            request.user, store, sync_status=sync_status,
        )
        resp = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        resp['Content-Disposition'] = 'attachment; filename="managed_inventory.xlsx"'
        return resp


class StoreOrderFileImportView(APIView):
    """Auto Purchasing: import a Kogan / BigW orders file (``file``) into this store's orders.

    ``history=1`` (Upload order history, also the store wizard's "Upload old orders"): complete
    orders kept for the record only. They are not checked, bought or tracked, BigW rows in every
    status are kept, and Vendor Order ID / Tracking Number / Carrier columns are saved. Reverb and Etsy
    stores can upload the sheet of Export Excel here too (``sales_sheet_import``).

    ``today=1`` (Upload today's orders): the whole marketplace file is uploaded and only the orders
    dated today in the store's time are added and checked; orders already on the store are skipped.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk):
        from .order_file_import import OrderFileError, import_order_file

        store = _get_store(request, store_pk)
        if not store.is_auto_purchase:
            return Response(
                {'detail': 'Choose an Auto buying vendor on the store\'s Auto Purchasing step first.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        upload = request.FILES.get('file')
        if not upload:
            return Response({'detail': 'Choose the orders file to upload.'}, status=status.HTTP_400_BAD_REQUEST)
        def flag(name):
            return str(request.data.get(name) or request.query_params.get(name) or '').lower() in ('1', 'true', 'yes')

        history = flag('history')
        today_only = flag('today')
        try:
            result = import_order_file(
                store, request.user, upload.name, upload.read(), history=history, today_only=today_only,
            )
        except OrderFileError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if history:
            result['message'] += ' Old orders are kept for the record and are not bought.'
        else:
            from .auto_purchase_check import queue_purchase_checks

            queued = queue_purchase_checks(store, result.get('order_ids') or [])
            if queued.get('queued'):
                result['message'] += f" Checking stock and profit for {queued['queued']} order(s)."
        logger.info(
            'Order file import store=%s file=%s: %s',
            store.id, upload.name, result.get('message'),
        )
        return Response(result, status=status.HTTP_200_OK)


class StoreOrderFetchView(APIView):
    """Auto Purchasing Fetch: the worker laptop downloads the Kogan / BigW orders file.

    GET  -> latest fetch job and whether a laptop is online.
    POST -> queue a fetch (returns the running one if a fetch is already waiting).
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        from .auto_purchase_jobs import latest_fetch, run_payload

        store = _get_store(request, store_pk)
        return Response({'fetch': run_payload(latest_fetch(store)), **_bots_payload(store)})

    def post(self, request, store_pk):
        from stores.auto_order_bot import order_bot_online
        from stores.fetch_laptops import status_for

        from .auto_purchase_jobs import AutoPurchaseError, run_payload, start_fetch

        store = _get_store(request, store_pk)
        try:
            run, created = start_fetch(store, request.user)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        laptop = status_for(store)
        online = laptop['online'] if laptop else order_bot_online(store)
        name = laptop['label'] if laptop else 'worker laptop'
        msg = f'Fetch sent to the {name}.' if created else f'A fetch is already waiting for the {name}.'
        if not online:
            msg += (f' The {name} is off right now; the fetch starts when its bot is running.' if laptop else
                    ' No laptop is online right now; it starts when the laptop agent is running.')
        return Response({'fetch': run_payload(run), **_bots_payload(store), 'message': msg},
                        status=status.HTTP_202_ACCEPTED if created else status.HTTP_200_OK)


def _bots_payload(store) -> dict:
    """Orders page status line: which of this store's bots are online and the store's last tracking job."""
    from stores.auto_order_bot import bots_status
    from stores.fetch_laptops import status_for

    from .order_tracking import last_tracking_run

    bots = bots_status(store)
    # laptop_online: the order bot (kept for older pages).
    return {'laptop_online': bots['order']['online'], 'bots': bots, 'tracking_run': last_tracking_run(store),
            'fetch_laptop': status_for(store)}


class StoreOrderProcessView(APIView):
    """Auto Purchasing Process: buy this order through the store's Auto buying vendor (user click only)."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from stores.auto_order_bot import order_bot_online

        from .auto_purchase_check import check_payload, forced_late
        from .auto_purchase_jobs import AutoPurchaseError, run_payload, start_purchase

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        force = str(request.data.get('force') or '').lower() in ('1', 'true', 'yes')
        try:
            run = start_purchase(order, request.user, force=force)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        order.refresh_from_db()
        check = order.purchase_check
        forced = [text for on, text in ((check.forced_loss_cents is not None, 'forced at a loss'),
                                        (forced_late(check), 'late delivery accepted')) if on]
        msg = f'Order {order.invoice_number} sent to the laptop to buy' + (f" ({', '.join(forced)})." if forced else '.')
        if not order_bot_online(store):
            msg += ' No laptop is online right now; it is bought when the laptop agent is running.'
        return Response({
            'message': msg,
            'run': run_payload(run),
            'purchase_check': check_payload(order.purchase_check),
        }, status=status.HTTP_202_ACCEPTED)


class StoreOrderVendorNumberView(APIView):
    """Save the vendor's order number typed by the user on a purchased order (e.g. when the bot read UNREAD)."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from .auto_purchase_check import check_payload
        from .auto_purchase_jobs import AutoPurchaseError, set_vendor_order_number

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            check = set_vendor_order_number(order, request.data.get('vendor_order_number'))
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        return Response({'message': f'Vendor order {check.vendor_order_number} saved for {order.invoice_number}.',
                         'purchase_check': check_payload(check)})


class StoreOrderRecheckOrderIdView(APIView):
    """Recheck order ID: the laptop finds this processed order's vendor order number. Nothing is bought."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from stores.auto_order_bot import order_bot_online

        from .auto_purchase_check import check_payload
        from .auto_purchase_jobs import AutoPurchaseError, start_order_lookup

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            start_order_lookup(order, request.user)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        order.refresh_from_db()
        msg = f'Looking up the vendor order number of {order.invoice_number} on the laptop.'
        if not order_bot_online(store):
            msg += ' No laptop is online right now; it runs when the laptop agent is running.'
        return Response({'message': msg, 'purchase_check': check_payload(order.purchase_check)},
                        status=status.HTTP_202_ACCEPTED)


def _selected_ids(request):
    """``order_ids`` sent by the page for an action on the selected orders (None = whole store)."""
    import uuid

    raw = request.data.get('order_ids') if hasattr(request, 'data') else None
    if raw is None:
        return None
    if isinstance(raw, str):
        raw = [x for x in raw.split(',') if x.strip()]
    ids = []
    for x in raw or []:
        try:
            ids.append(str(uuid.UUID(str(x).strip())))
        except ValueError:
            continue
    return ids


def _tracking_response(order, message, code=status.HTTP_200_OK):
    from .order_tracking import tracking_payload

    order = MarketplaceOrder.objects.select_related('purchase_check').prefetch_related('trackings').get(pk=order.pk)
    try:
        check = order.purchase_check
    except Exception:
        check = None
    return Response({'message': message, 'tracking': tracking_payload(order, check)}, status=code)


def _tracking_laptop(store) -> str:
    return "the store's buying laptop" if store.region == 'USA' else 'the laptop (Tracking Bot)'


def _tracking_offline(store) -> str:
    if store.region == 'USA':
        return ' That laptop is not online right now; it starts when the Order bot window is open there.'
    return ' The Tracking Bot is not online right now; it runs when the Tracking Bot agent is running.'


class StoreOrdersGetTrackingView(APIView):
    """Get tracking (whole store): the Tracking Bot reads tracking for every purchased order not yet tracked."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk):
        from stores.auto_order_bot import tracking_bot_online

        from .order_tracking import TRACKING_FROM, due_checks, selected_tracking_checks, start_tracking

        store = _get_store(request, store_pk)
        selected = _selected_ids(request)
        if selected is not None:
            due = selected_tracking_checks(store, selected)
            if not due:
                return Response({'message': 'None of the selected orders can get tracking (orders bought from '
                                            f'{TRACKING_FROM.get(store.region, "")} with an order number, not already '
                                            'being read).', 'queued': 0})
        else:
            due = due_checks(store)
        if not due:
            return Response({'message': 'No purchased orders are waiting for tracking (orders bought in the last 30 days '
                                        f'from {TRACKING_FROM.get(store.region, "")} with an order number).', 'queued': 0})
        runs = start_tracking(store, request.user, due)
        if not runs:
            return Response({'detail': "No purchase account for these orders' vendor on the store's Auto "
                                       'Purchasing step.'}, status=status.HTTP_400_BAD_REQUEST)
        msg = f'Getting tracking for {len(due)} order(s) on {_tracking_laptop(store)}.'
        if not tracking_bot_online(store):
            msg += _tracking_offline(store)
        return Response({'message': msg, 'queued': len(due)}, status=status.HTTP_202_ACCEPTED)


class StoreOrderGetTrackingView(APIView):
    """Get tracking on one purchased order."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from stores.auto_order_bot import tracking_bot_online

        from .auto_purchase_jobs import AutoPurchaseError
        from .order_tracking import start_order_tracking

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            start_order_tracking(order, request.user)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        msg = f'Getting the tracking of {order.invoice_number} on {_tracking_laptop(store)}.'
        if not tracking_bot_online(store):
            msg += _tracking_offline(store)
        return _tracking_response(order, msg, status.HTTP_202_ACCEPTED)


class StoreOrderMarkUploadedView(APIView):
    """"Uploaded on marketplace" tickbox for one tracking number (``tracking_id``).

    POST ticks it (the user pasted the number on the marketplace themselves); DELETE unticks it.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def _set(self, request, store_pk, pk, uploaded):
        from .auto_purchase_jobs import AutoPurchaseError
        from .order_tracking import mark_uploaded

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        tracking_id = str(request.data.get('tracking_id') or request.query_params.get('tracking_id') or '').strip()
        from django.core.exceptions import ValidationError

        try:
            t = mark_uploaded(order, request.user, tracking_id or None, uploaded)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        except ValidationError:
            return Response({'detail': 'That tracking number was not found. Reload the page.'},
                            status=status.HTTP_404_NOT_FOUND)
        msg = (f'{t.tracking_number} marked as uploaded on the marketplace.' if uploaded
               else f'{t.tracking_number} marked as not uploaded.')
        return _tracking_response(order, msg)

    def post(self, request, store_pk, pk):
        return self._set(request, store_pk, pk, True)

    def delete(self, request, store_pk, pk):
        return self._set(request, store_pk, pk, False)


class StoreOrderMarkPurchasedView(APIView):
    """Mark as purchased: the user bought the order by hand and types the vendor's order number."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from .auto_purchase_check import check_payload
        from .auto_purchase_jobs import AutoPurchaseError, mark_purchased

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            check = mark_purchased(order, request.user, request.data.get('vendor_order_number'))
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        return Response({'message': f'{order.invoice_number} marked as purchased (vendor order '
                                    f'{check.vendor_order_number}).',
                         'purchase_check': check_payload(check)})


class StoreOrderItemLinksView(APIView):
    """Add item ID: the Amazon ASIN or eBay item number of the order's items that are not mapped."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from .auto_purchase_check import check_payload
        from .auto_purchase_jobs import AutoPurchaseError
        from .models import OrderPurchaseCheck
        from .order_item_links import save_item_links

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).select_related('store').first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            message = save_item_links(order, request.user, request.data.get('items'))
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        check = OrderPurchaseCheck.objects.filter(order=order).first()
        return Response({'message': message, 'purchase_check': check_payload(check)})


class StoreOrderUploadTrackingView(APIView):
    """Upload button: the laptop uploads one tracking number (``tracking_id``) to the marketplace order and opens the
    order again to check it. Kogan / Big W: the Tracking Bot. Reverb / Etsy: the store's fetch laptop."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from .auto_purchase_jobs import AutoPurchaseError
        from .order_tracking import UPLOAD_MARKETPLACES, start_upload, upload_worker

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        from django.core.exceptions import ValidationError

        try:
            run = start_upload(order, request.user, (str(request.data.get('tracking_id') or '').strip()) or None)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        except ValidationError:
            return Response({'detail': 'That tracking number was not found. Reload the page.'},
                            status=status.HTTP_404_NOT_FOUND)
        worker, online = upload_worker(store)
        msg = (f'Uploading the tracking of {order.invoice_number} to '
               f'{UPLOAD_MARKETPLACES.get(run.marketplace, run.marketplace)} on the laptop ({worker}).')
        if not online:
            msg += f' The {worker} is not online right now; it runs when the {worker} agent is running.'
        return _tracking_response(order, msg, status.HTTP_202_ACCEPTED)


class StoreOrdersUploadTrackingView(APIView):
    """Upload tracking (top of the Orders page).

    GET: what is ready to upload to the marketplace and what is not (TBA, courier not saved, other name), with why.
    POST ``tracking_ids`` (the ready ones the user saw): one laptop job uploads them all and checks each.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        from .order_tracking import upload_plan

        return Response(upload_plan(_get_store(request, store_pk)))

    def post(self, request, store_pk):
        from .auto_purchase_jobs import AutoPurchaseError
        from .order_tracking import UPLOAD_MARKETPLACES, start_store_upload, upload_worker

        store = _get_store(request, store_pk)
        ids = request.data.get('tracking_ids')
        ids = [str(i) for i in ids] if isinstance(ids, list) else None
        try:
            run, count = start_store_upload(store, request.user, ids)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        worker, online = upload_worker(store)
        msg = (f'Uploading {count} tracking number(s) to {UPLOAD_MARKETPLACES.get(run.marketplace, run.marketplace)} '
               f'on the laptop ({worker}). Each one is checked on the marketplace after it is saved.')
        if not online:
            msg += f' The {worker} is not online right now; it runs when the {worker} agent is running.'
        return Response({'message': msg, 'queued': count}, status=status.HTTP_202_ACCEPTED)


class StoreTrackingCouriersView(APIView):
    """Couriers for Upload tracking: the marketplace's courier to pick for each carrier Amazon shows.

    GET: every known carrier (and any seen on this store's orders) with the saved courier and a suggestion.
    POST ``rows`` [{carrier, courier}]: save them; a blank courier removes the carrier.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def _setup(self, request, store_pk):
        from .order_tracking import UPLOAD_MARKETPLACES, upload_marketplace

        store = _get_store(request, store_pk)
        mp = upload_marketplace(store)
        return store, mp, UPLOAD_MARKETPLACES.get(mp, '')

    def get(self, request, store_pk):
        from .models import OrderTracking
        from .order_tracking import NO_UPLOAD
        from .tracking_couriers import carrier_on, courier_table

        store, mp, label = self._setup(request, store_pk)
        if not mp:
            return Response({'detail': NO_UPLOAD},
                            status=status.HTTP_409_CONFLICT)
        seen = {carrier_on(mp, c, n) for c, n in OrderTracking.objects.filter(
            order__store=store, replaced_at__isnull=True).values_list('carrier', 'tracking_number')}
        return Response({'marketplace': mp, 'label': label,
                         'rows': courier_table(store.user or request.user, mp, sorted(s for s in seen if s))})

    def post(self, request, store_pk):
        from .order_tracking import NO_UPLOAD
        from .tracking_couriers import courier_table, save_couriers

        store, mp, label = self._setup(request, store_pk)
        if not mp:
            return Response({'detail': NO_UPLOAD},
                            status=status.HTTP_409_CONFLICT)
        rows = request.data.get('rows')
        if not isinstance(rows, list):
            return Response({'detail': 'rows is required.'}, status=status.HTTP_400_BAD_REQUEST)
        owner = store.user or request.user
        count = save_couriers(owner, mp, rows)
        return Response({'message': f'{count} {label} courier(s) saved.', 'marketplace': mp, 'label': label,
                         'rows': courier_table(owner, mp)})


class StoreOrderTrackingView(APIView):
    """Replace a tracking number (or add one): ``tracking_id`` of the number to replace, ``tracking_number``,
    optional ``carrier``. The old number is kept as history; the bot no longer changes this order.
    ``uploaded`` true: the user put this number on the marketplace already, as "Mark uploaded"."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from django.core.exceptions import ValidationError

        from .auto_purchase_jobs import AutoPurchaseError
        from .order_tracking import replace_tracking

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        tracking_id = (str(request.data.get('tracking_id') or '').strip()) or None
        try:
            new = replace_tracking(order, request.user, request.data.get('tracking_number'),
                                   request.data.get('carrier'), tracking_id,
                                   uploaded=request.data.get('uploaded') is True)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        except ValidationError:
            return Response({'detail': 'That tracking number was not found. Reload the page.'},
                            status=status.HTTP_404_NOT_FOUND)
        what = ('replaced' if new.replaces_id else 'saved') + (' and marked as uploaded' if new.upload_status else '')
        return _tracking_response(order, f'Tracking {new.tracking_number} {what} for {order.invoice_number}.')


class StoreOrderStopView(APIView):
    """Auto Purchasing Stop: cancel the laptop run that is buying this order (the laptop kills the bot)."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        from .auto_purchase_check import check_payload
        from .auto_purchase_jobs import AutoPurchaseError, stop_purchase

        store = _get_store(request, store_pk)
        order = MarketplaceOrder.objects.filter(store=store, id=pk).first()
        if order is None:
            return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
        try:
            check = stop_purchase(order, request.user)
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        return Response({'message': f'Stopping order {order.invoice_number}.', 'purchase_check': check_payload(check)})


class StoreOrderProcessAllView(APIView):
    """Process all orders: buy every order that is in profit with no errors (one confirm on the page)."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk):
        from stores.auto_order_bot import order_bot_online

        from .auto_purchase_jobs import AutoPurchaseError, process_all

        store = _get_store(request, store_pk)
        try:
            result = process_all(store, request.user, vendor=str(request.data.get('vendor') or ''),
                                 order_ids=_selected_ids(request))
        except AutoPurchaseError as exc:
            return Response({'detail': str(exc)}, status=exc.status_code)
        if result['queued'] and not order_bot_online(store):
            result['message'] += ' No laptop is online right now; they are bought when the laptop agent is running.'
        return Response(result, status=status.HTTP_200_OK)


class StoreDetachedOrdersView(APIView):
    """Orders of the user's deleted stores (kept 7 days).

    GET  -> deleted stores whose orders can still be linked.
    POST {store_name, marketplace} -> link those orders to this store.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        from .order_retention import detached_groups, retention_days

        _get_store(request, store_pk)
        return Response({'groups': detached_groups(request.user), 'retention_days': retention_days()})

    def post(self, request, store_pk):
        from .order_retention import link_detached_orders

        store = _get_store(request, store_pk)
        name = str(request.data.get('store_name') or '').strip()
        if not name:
            return Response({'detail': 'Choose the deleted store whose orders to link.'},
                            status=status.HTTP_400_BAD_REQUEST)
        result = link_detached_orders(request.user, store, name, str(request.data.get('marketplace') or ''))
        return Response(result, status=status.HTTP_200_OK)


class StoreOrderPurchaseCheckView(APIView):
    """Auto Purchasing: Recheck one order (``pk``) or every open order of the store.

    Re-reads the catalog mapping for each line, so a product mapped after the first
    check is found now, then scrapes the vendor price and stock again.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk=None):
        from .auto_purchase_check import queue_purchase_checks

        store = _get_store(request, store_pk)
        if not store.is_auto_purchase:
            return Response(
                {'detail': 'Choose an Auto buying vendor on the store\'s Auto Purchasing step first.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        orders = MarketplaceOrder.objects.filter(store=store)
        if pk is not None:
            from .order_file_import import is_waiting_for_payment

            orders = orders.filter(id=pk)
            order = orders.first()
            if order is None:
                return Response({'detail': 'Order not found.'}, status=status.HTTP_404_NOT_FOUND)
            if is_waiting_for_payment(order):
                return Response({'detail': 'The customer has not paid this order yet. It is checked with the first Fetch '
                                           'after the payment.'}, status=status.HTTP_409_CONFLICT)
        else:
            orders = orders.exclude(status__in=['cancelled', 'refunded', 'shipping_complete']).filter(is_history=False)
            selected = _selected_ids(request)
            if selected is not None:  # Recheck selected
                orders = orders.filter(id__in=selected)
        queued = queue_purchase_checks(store, list(orders.values_list('id', flat=True)))
        return Response({
            'queued': queued.get('queued', 0),
            'message': f"Checking stock and profit for {queued.get('queued', 0)} order(s).",
        })


class StoreOrdersView(APIView):
    """List orders for a store. ``?refresh=1`` pulls fresh orders from the marketplace first."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        refresh_result = None
        if request.query_params.get('refresh') in ('1', 'true', 'yes'):
            try:
                refresh_result = order_service.fetch(request.user, store)
            except MarketplaceError as exc:
                refresh_result = {'ok': False, 'message': str(exc), 'fetched': 0}
        orders = list(
            MarketplaceOrder.objects.filter(store=store)
            .select_related('purchase_check', 'store__marketplace')
            .prefetch_related('shipments', 'trackings', 'vendor_pos')
        )
        tickets_by_order_key: dict[str, list] = {}
        for ticket in SupportTicket.objects.filter(store=store).exclude(
            related_order_key='',
        ).only(
            'id', 'subject', 'status', 'unread_count', 'customer_name', 'related_order_key',
        ):
            key = (ticket.related_order_key or '').strip().lower()
            if not key:
                continue
            tickets_by_order_key.setdefault(key, []).append({
                'id': str(ticket.id),
                'subject': ticket.subject or 'Customer message',
                'status': ticket.status,
                'unread_count': ticket.unread_count or 0,
                'customer_name': ticket.customer_name or '',
            })
        return Response({
            'refresh': refresh_result,
            'orders': MarketplaceOrderSerializer(
                orders,
                many=True,
                context={'tickets_by_order_key': tickets_by_order_key, 'slim_raw': True},
            ).data,
        })


class StoreOrdersSheetView(APIView):
    """Orders Sheet: save typed, pasted, cleared or undone cells.

    Body ``{"changes": [{"order_id", "field", "value"}]}``; ``value: null`` puts a customer or address
    cell back to what the marketplace sent. Returns the changed orders' details, edits, tracking and
    purchase check, and an error per cell that did not save.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk):
        from .order_sheet import SheetError, apply_sheet_changes

        store = _get_store(request, store_pk)
        try:
            result = apply_sheet_changes(store, request.user, request.data.get('changes'))
        except SheetError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        orders = list(
            MarketplaceOrder.objects.filter(store=store, id__in=result['touched'])
            .select_related('purchase_check', 'store__marketplace')
            .prefetch_related('shipments', 'trackings', 'vendor_pos')
        )
        data = MarketplaceOrderSerializer(orders, many=True, context={'slim_raw': True}).data
        keep = ('id', 'details', 'edits', 'tracking', 'purchase_check', 'updated_at')
        return Response({
            'saved': result['saved'],
            'errors': result['errors'],
            'orders': [{k: row[k] for k in keep} for row in data],
        })


def _query_days(request) -> tuple:
    """(first day, last day) of ``?date_from=2026-12-01&date_to=2026-12-15``, both included; None = no limit on that side.
    ValueError with the text for the user when they are no days: never a file with other days than the chosen ones."""
    days = []
    for name in ('date_from', 'date_to'):
        text = (request.query_params.get(name) or '').strip()
        try:
            days.append(date.fromisoformat(text) if text else None)
        except ValueError:
            raise ValueError(f'"{text[:20]}" is not a date.')
    first, last = days
    if first and last and first > last:
        raise ValueError('The first day is after the last day.')
    return first, last


class StoreOrdersExportView(APIView):
    """Download store orders as an Excel (.xlsx) file.

    Optional: ``?status=paid`` (any local OrderStatus value, or ``open`` = new and paid; US stores that buy by themselves:
    ready, purchased, completed or attention, see ``us_order_status``) and ``?date_from`` / ``?date_to``, the days of the
    file's Date column, both included.
    Reverb and Etsy stores get the monthly sales and purchase sheet (``order_profit_sheet``). ``?template=1`` gives the same
    sheet with one example row, to fill in and upload with Upload order history (``sales_sheet_import``).
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        sales_sheet = order_profit_sheet.marketplace_code(store) in order_profit_sheet.MARKETPLACES
        if request.query_params.get('template'):
            if not sales_sheet:
                return Response({'detail': 'There is a template for Reverb and Etsy stores only.'},
                                status=status.HTTP_400_BAD_REQUEST)
            return self._file(*order_profit_sheet.build_template(store))
        try:
            first, last = _query_days(request)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        qs = (
            MarketplaceOrder.objects.filter(store=store)
            .select_related('store__marketplace', 'purchase_check')
            .prefetch_related('shipments', 'vendor_pos', 'trackings')
            .order_by('-created_at')
        )
        status_filter = (request.query_params.get('status') or '').strip().lower()
        filtered = bool(status_filter) and status_filter not in ('all', '*')
        four = filtered and status_filter in us_order_status.LABELS and us_order_status.has_us_statuses(store)
        if filtered and not four:
            qs = qs.filter(status__in=[OrderStatus.NEW, OrderStatus.PAID] if status_filter == 'open' else [status_filter])
        orders = list(qs)
        if four:
            orders = [o for o in orders if us_order_status.us_status(o, getattr(o, 'purchase_check', None)) == status_filter]

        period = order_profit_sheet.days_text(first, last)
        if period:
            tz_name = store_timezone(store)
            # The same day as in the file's Date column.
            days = {o.id: order_profit_sheet.order_day(o) if sales_sheet else export_xlsx.order_day(o, tz_name) for o in orders}
            orders = [o for o in orders if (first or date.min) <= days[o.id] <= (last or date.max)]
            if not orders:
                chosen = ' with this status' if filtered else ''
                return Response({'detail': f'There are no orders{chosen} for these days: {period}.'},
                                status=status.HTTP_400_BAD_REQUEST)

        if sales_sheet:
            content, filename = order_profit_sheet.build_profit_sheet(orders, store, first, last)
        else:
            content = export_xlsx.build_orders_xlsx(orders, store)
            safe_name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in (store.name or 'store'))[:40]
            parts = [safe_name, status_filter if filtered else '', period.replace(' ', '_')]
            filename = f"orders_{'_'.join(p for p in parts if p)}.xlsx"
        return self._file(content, filename)

    @staticmethod
    def _file(content: bytes, filename: str):
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class StoreOrderTestView(APIView):
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        try:
            result = order_service.create_test_order(request.user, store)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreOrderShippingView(APIView):
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        order = get_object_or_404(MarketplaceOrder, pk=pk, store=store)
        tracking_number = (request.data.get('tracking_number') or '').strip()
        carrier = (request.data.get('carrier') or '').strip()
        if not tracking_number or not carrier:
            return Response(
                {'detail': 'tracking_number and carrier are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            result = shipping_service.submit(
                order,
                tracking_number=tracking_number,
                carrier=carrier,
                tracking_url=(request.data.get('tracking_url') or '').strip(),
                shipped_date=(request.data.get('shipped_date') or '').strip(),
                status=(request.data.get('status') or '').strip(),
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreOrderShippingCompleteView(APIView):
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        order = get_object_or_404(MarketplaceOrder, pk=pk, store=store)
        try:
            result = shipping_service.complete(order)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreOrderCancelView(APIView):
    """Cancel an order (Lasoo refund / Reverb seller refund) and mark cancelled locally."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        order = get_object_or_404(MarketplaceOrder, pk=pk, store=store)
        reason = (request.data.get('reason') or '').strip()
        try:
            result = order_service.cancel(order, reason=reason)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreOrderPartialRefundView(APIView):
    """Refund a percent of the order total on Lasoo, Reverb, or MyDeal.

    The order stays open. Etsy, Bunnings, and Temu have no refund route.
    """
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def post(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        order = get_object_or_404(MarketplaceOrder, pk=pk, store=store)
        reason = (request.data.get('reason') or '').strip()
        note = (request.data.get('note') or '').strip()
        try:
            result = order_service.partial_refund(
                order,
                percent=request.data.get('percent'),
                reason=reason,
                note=note,
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)


class StoreOrderCancelReasonsView(APIView):
    """Marketplace-provided cancel/refund reason options for the Orders UI."""
    permission_classes = [IsAuthenticated, HasOrdersPermission]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        try:
            result = order_service.cancel_reasons(store)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class StoreTicketsView(APIView):
    """List support tickets. ``?refresh=1`` pulls from the marketplace first."""
    permission_classes = [IsAuthenticated, needs_permission('tickets')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        refresh_result = None
        if request.query_params.get('refresh') in ('1', 'true', 'yes'):
            try:
                refresh_result = ticket_service.fetch(request.user, store)
            except MarketplaceError as exc:
                refresh_result = {'ok': False, 'message': str(exc), 'fetched': 0}
        tickets = (
            SupportTicket.objects.filter(store=store)
            .prefetch_related('messages')
        )
        return Response({
            'refresh': refresh_result,
            'tickets': SupportTicketSerializer(tickets, many=True).data,
        })


class StoreTicketsExportView(APIView):
    """Download store tickets as an Excel (.xlsx) file."""
    permission_classes = [IsAuthenticated, needs_permission('tickets')]

    def get(self, request, store_pk):
        store = _get_store(request, store_pk)
        tickets = list(
            SupportTicket.objects.filter(store=store)
            .order_by('-last_message_at', '-created_at')
        )
        content = export_xlsx.build_tickets_xlsx(
            tickets,
            order_id_label='Order ID' if (getattr(getattr(store, 'marketplace', None), 'code', '') or '').lower() == 'reverb' else 'Invoice',
        )
        safe_name = ''.join(c if c.isalnum() or c in '-_' else '_' for c in (store.name or 'store'))[:40]
        filename = f'tickets_{safe_name}.xlsx'
        response = HttpResponse(
            content,
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        response['Content-Disposition'] = f'attachment; filename="{filename}"'
        return response


class StoreTicketTestView(APIView):
    """Create a local sample ticket for UI testing (staging)."""
    permission_classes = [IsAuthenticated, needs_permission('tickets')]

    def post(self, request, store_pk):
        store = _get_store(request, store_pk)
        try:
            result = ticket_service.create_test_ticket(request.user, store)
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class StoreTicketReplyView(APIView):
    """Reply to a ticket; attempts marketplace delivery to the customer."""
    permission_classes = [IsAuthenticated, needs_permission('tickets')]

    def post(self, request, store_pk, pk):
        store = _get_store(request, store_pk)
        ticket = get_object_or_404(SupportTicket, pk=pk, store=store)
        body = (request.data.get('body') or request.data.get('message') or '').strip()
        if not body:
            return Response({'detail': 'body is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = ticket_service.reply(
                ticket,
                body=body,
                sender_name=(
                    f"{getattr(request.user, 'first_name', '')} {getattr(request.user, 'last_name', '')}".strip()
                    or getattr(request.user, 'email', '')
                    or 'Seller'
                ),
            )
        except MarketplaceError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        code = status.HTTP_200_OK if result.get('ok') else status.HTTP_502_BAD_GATEWAY
        return Response(result, status=code)
