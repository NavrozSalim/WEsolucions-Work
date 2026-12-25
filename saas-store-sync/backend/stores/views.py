from rest_framework import viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from stores.models import Store
from stores.serializers import StoreSerializer
from rest_framework.permissions import IsAuthenticated
from audit.utils import log_action
from core.throttles import ProgressReadRateThrottle
from users.drf_permissions import HasProductPermission, needs_permission
from users.org_scope import stores_for_user


class StoreViewSet(viewsets.ModelViewSet):
    serializer_class = StoreSerializer
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser, MultiPartParser, FormParser]

    def get_permissions(self):
        # List/retrieve: members of a page that shows stores (the Dashboard filter and Catalog read them too).
        # Mutations: require the stores module permission.
        if getattr(self, 'action', None) in ('list', 'retrieve'):
            return [IsAuthenticated(), needs_permission('stores', 'dashboard', 'catalog', 'orders')()]
        return [IsAuthenticated(), HasProductPermission()]

    required_product_permission = 'stores'

    def get_throttles(self):
        if getattr(self, 'action', None) in ('list', 'retrieve'):
            return [ProgressReadRateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        qs = stores_for_user(self.request.user)
        # List only needs metadata + nested settings; skip loading ciphertext columns.
        if getattr(self, 'action', None) == 'list':
            qs = qs.defer('api_token', 'kogan_service_account_json', 'shopify_access_token')
        return qs

    def create(self, request, *args, **kwargs):
        """Override to catch errors and return JSON instead of 500."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            self.perform_create(serializer)
            headers = self.get_success_headers(serializer.data)
            return Response(serializer.data, status=status.HTTP_201_CREATED, headers=headers)
        except ValidationError as e:
            return Response(e.detail if hasattr(e, 'detail') else {'detail': str(e)}, status=status.HTTP_400_BAD_REQUEST)
        except Exception as e:
            return Response({'detail': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def destroy(self, request, *args, **kwargs):
        """Override to catch errors and return JSON instead of 500."""
        try:
            instance = self.get_object()
        except Exception as e:
            return Response({'detail': str(e)}, status=status.HTTP_404_NOT_FOUND)
        try:
            self.perform_destroy(instance)
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Exception as e:
            from django.db import IntegrityError
            from django.db.models import ProtectedError
            err_msg = str(e)
            if isinstance(e, (ProtectedError, IntegrityError)):
                err_msg = f"Cannot delete store: {err_msg}"
                return Response({'detail': err_msg}, status=status.HTTP_400_BAD_REQUEST)
            return Response({'detail': err_msg}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)

    def perform_create(self, serializer):
        store = serializer.save()
        self._auto_validate_store_connection(store)
        try:
            log_action(self.request.user, 'store_created', 'store', store.id, {'name': store.name}, self.request)
        except Exception:
            pass  # Don't block create if audit fails

    def perform_update(self, serializer):
        token_updated = 'api_token' in serializer.validated_data
        marketplace_updated = 'marketplace' in serializer.validated_data
        kogan_updated = any(
            k in serializer.validated_data
            for k in (
                'kogan_service_account_json',
                'kogan_sheet_id',
                'kogan_tab_name',
                'kogan_sku_column',
                'kogan_stock_column',
                'kogan_price_column',
                'kogan_rrp_column',
                'kogan_first_price_column',
            )
        )
        shopify_updated = any(
            k in self.request.data
            for k in ('shopify_shop_domain', 'shopify_client_id', 'shopify_client_secret', 'shopify_location_id')
        ) and (getattr(getattr(serializer.instance, 'marketplace', None), 'code', '') or '').lower() == 'shopify'
        store = serializer.save()
        if token_updated or marketplace_updated or kogan_updated or shopify_updated:
            self._auto_validate_store_connection(store)
        if token_updated:
            try:
                log_action(self.request.user, 'store_token_updated', 'store', store.id, {'name': store.name}, self.request)
            except Exception:
                pass

    @staticmethod
    def _auto_validate_store_connection(store):
        """
        Best-effort connection validation after create/token update so users do not
        need a separate manual "Connect" click for supported marketplaces.
        """
        from django.utils import timezone as tz
        from stores.credentials import verify_store_connection, works_without_api

        if works_without_api(store.marketplace, store.management_mode, store.api_token):
            return  # no API details on purpose: 'pending', not an error
        valid, _msg = verify_store_connection(store)
        store.connection_status = 'connected' if valid else 'error'
        store.last_validated_at = tz.now()
        store.save(update_fields=['connection_status', 'last_validated_at'])

    def perform_destroy(self, instance):
        from django.db import transaction
        oid, name = str(instance.id), instance.name
        from listings.order_retention import detach_store_orders

        with transaction.atomic():
            detach_store_orders(instance)
            instance.delete()
        try:
            log_action(self.request.user, 'store_deleted', 'store', oid, {'name': name}, self.request)
        except Exception:
            pass  # Don't block delete if audit fails

    def _upload_file_inventory(self, request, code):
        from django.db import transaction
        from scrapers.file_registry import available_file_vendors, parse_inventory, file_vendor
        from stores.inventory_file import save_inventory_file

        store = self.get_object()
        upload = request.FILES.get('file')
        if not upload:
            return Response({'detail': 'Attach an inventory file as "file".'}, status=400)
        vendor = next((v for v in available_file_vendors() if file_vendor(v.code).kind == code), None)
        if vendor is None:
            return Response({'detail': 'Vendor is not set up. Run migrations.'}, status=400)
        payload = upload.read()
        try:
            count = parse_inventory(vendor, payload, upload.name)
        except Exception as exc:
            return Response({'detail': str(exc)}, status=400)
        with transaction.atomic():
            inv = save_inventory_file(store, vendor, payload, upload.name)
        return Response({'ok': True, 'message': f'{vendor.name} file uploaded ({count} rows).',
                         'skus': count, 'vendor_ids': count, 'file_name': inv.nora_inventory_original_name,
                         'uploaded_at': inv.nora_inventory_uploaded_at})

    @action(detail=True, methods=['post'], url_path='nora-inventory')
    def upload_nora_inventory(self, request, pk=None):
        return self._upload_file_inventory(request, 'nora')

    @action(detail=True, methods=['post'], url_path='wallkoala-inventory')
    def upload_wallkoala_inventory(self, request, pk=None):
        return self._upload_file_inventory(request, 'wallkoala')

    @action(detail=True, methods=['post'], url_path='v8-inventory')
    def upload_v8_inventory(self, request, pk=None):
        return self._upload_file_inventory(request, 'v8')

    @action(detail=False, methods=['post'], url_path='v8-inventory-check')
    def check_v8_inventory(self, request):
        from scrapers.v8_ingest import load_v8_stock_map
        upload = request.FILES.get('file')
        if not upload:
            return Response({'detail': 'Attach the V8 file as "file".'}, status=400)
        try:
            stock_map = load_v8_stock_map(upload.read(), upload.name)
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        return Response({'ok': True, 'skus': len(stock_map),
                         'message': f'V8 file OK ({len(stock_map)} SKU(s)). It uploads after you save the store.'})

    @action(detail=True, methods=['post'], url_path='duplicate-vendor-settings')
    def duplicate_vendor_settings(self, request, pk=None):
        """Clone an existing per-vendor pricing+inventory setup to another vendor.

        Body: ``{"from_vendor_id": "<uuid>", "to_vendor_id": "<uuid>"}``.
        Copies ``StoreVendorPriceSettings`` (with every ``StorePriceRangeMargin``)
        and ``StoreVendorInventorySettings`` onto ``to_vendor_id`` without touching
        ``from_vendor_id``. Overwrites any existing settings for the target vendor
        so the user can re-clone after tweaking.
        """
        from django.db import transaction
        from stores.models import (
            StorePriceRangeMargin,
            StoreVendorInventorySettings,
            StoreVendorPriceSettings,
        )
        from vendor.models import Vendor

        store = self.get_object()
        from_vendor_id = request.data.get('from_vendor_id')
        to_vendor_id = request.data.get('to_vendor_id')
        if not from_vendor_id or not to_vendor_id:
            return Response(
                {'detail': 'from_vendor_id and to_vendor_id are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if str(from_vendor_id) == str(to_vendor_id):
            return Response(
                {'detail': 'Source and target vendor must differ.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            from_vendor = Vendor.objects.get(id=from_vendor_id)
            to_vendor = Vendor.objects.get(id=to_vendor_id)
        except Vendor.DoesNotExist:
            return Response({'detail': 'Vendor not found.'}, status=status.HTTP_404_NOT_FOUND)

        src = StoreVendorPriceSettings.objects.filter(store=store, vendor=from_vendor).first()
        if not src:
            return Response(
                {'detail': f'No price settings configured for vendor "{from_vendor.name}".'},
                status=status.HTTP_404_NOT_FOUND,
            )

        with transaction.atomic():
            StoreVendorPriceSettings.objects.filter(store=store, vendor=to_vendor).delete()
            target = StoreVendorPriceSettings.objects.create(
                store=store,
                vendor=to_vendor,
                purchase_tax_percentage=src.purchase_tax_percentage,
                marketplace_fees_percentage=src.marketplace_fees_percentage,
                multiplier=src.multiplier,
                optional_fee=src.optional_fee,
                rounding_option=src.rounding_option,
                continuous_update=src.continuous_update,
            )
            for m in src.range_margins.all():
                StorePriceRangeMargin.objects.create(
                    price_settings=target,
                    price_range=m.price_range,
                    margin_type=m.margin_type,
                    margin_percentage=m.margin_percentage,
                    minimum_margin_cents=m.minimum_margin_cents,
                    dont_pay_discount_percentage=m.dont_pay_discount_percentage,
                )

            src_inv = StoreVendorInventorySettings.objects.filter(
                store=store, vendor=from_vendor,
            ).first()
            if src_inv:
                StoreVendorInventorySettings.objects.filter(
                    store=store, vendor=to_vendor,
                ).delete()
                new_inv = StoreVendorInventorySettings.objects.create(
                    store=store,
                    vendor=to_vendor,
                    rule_type=src_inv.rule_type,
                    default_multiplier=src_inv.default_multiplier,
                    default_value=src_inv.default_value,
                    zero_if_low=src_inv.zero_if_low,
                )
                for rm in src_inv.range_multipliers.all():
                    new_inv.range_multipliers.create(
                        from_value=rm.from_value,
                        to_value=rm.to_value,
                        range_type=rm.range_type,
                        multiplier=rm.multiplier,
                        fixed_value=rm.fixed_value,
                    )

        try:
            log_action(
                request.user,
                'vendor_settings_duplicated',
                'store', store.id,
                {
                    'store': store.name,
                    'from_vendor': from_vendor.code,
                    'to_vendor': to_vendor.code,
                },
                request,
            )
        except Exception:
            pass

        return Response(
            {
                'store_id': str(store.id),
                'from_vendor_id': str(from_vendor.id),
                'to_vendor_id': str(to_vendor.id),
                'tiers_copied': src.range_margins.count(),
                'inventory_copied': bool(src_inv),
            },
            status=status.HTTP_201_CREATED,
        )

    def _run_connection_test(self, store):
        from django.utils import timezone as tz
        from stores.credentials import marketplace_kind, verify_store_connection, works_without_api

        if works_without_api(store.marketplace, store.management_mode, store.api_token):
            return Response(
                {'valid': False, 'connection_status': store.connection_status,
                 'message': 'This store has no Etsy API details, so there is no connection to test. Fetch and orders '
                            'files work without them.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        valid, err_msg = verify_store_connection(store)
        store.last_validated_at = tz.now()
        if valid:
            store.connection_status = 'connected'
            store.save(update_fields=['connection_status', 'last_validated_at'])
            message = err_msg or 'Connection successful'
            kind = marketplace_kind(store.marketplace)
            if kind == 'walmart' and not err_msg:
                from store_adapters.walmart_adapter import MSG_WALMART_CONNECTED
                message = MSG_WALMART_CONNECTED
            elif kind == 'sears' and err_msg:
                message = err_msg
            return Response({
                'valid': True,
                'message': message,
                'connection_status': 'connected',
            })
        store.connection_status = 'error'
        store.save(update_fields=['connection_status', 'last_validated_at'])
        message = err_msg or 'Invalid or missing credentials'
        return Response(
            {'valid': False, 'message': message, 'connection_status': 'error'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=True, methods=['post'])
    def validate(self, request, pk=None):
        """Validate store API token / connection. Persists connection_status."""
        store = self.get_object()
        return self._run_connection_test(store)

    @action(detail=True, methods=['post'], url_path='test-connection')
    def test_connection(self, request, pk=None):
        """Alias for validate — Test Connection in the UI."""
        store = self.get_object()
        return self._run_connection_test(store)

    @action(detail=False, methods=['post'], url_path='test-walmart-connection')
    def test_walmart_connection(self, request):
        """
        Test Walmart credentials from JSON before saving a store (create flow).
        Body: { "api_token": "{...}", "region": "USA" }.
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from stores.credentials import (
            validate_api_token_shape,
            verify_walmart_credentials_from_token,
        )

        api_token = (request.data.get('api_token') or '').strip()
        if not api_token:
            return Response(
                {'valid': False, 'message': 'API credentials are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            mkt = type('M', (), {'code': 'walmart', 'name': 'Walmart'})()
            normalized = validate_api_token_shape(mkt, api_token)
        except DRFValidationError as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                msg = detail.get('api_token')
                if isinstance(msg, list):
                    msg = msg[0] if msg else str(detail)
            else:
                msg = str(detail)
            return Response({'valid': False, 'message': str(msg)}, status=status.HTTP_400_BAD_REQUEST)

        region = (request.data.get('region') or 'USA').strip() or 'USA'
        valid, err_msg = verify_walmart_credentials_from_token(
            normalized,
            region=region,
            use_sandbox=bool(request.data.get('use_sandbox')),
        )
        if valid:
            from store_adapters.walmart_adapter import MSG_WALMART_CONNECTED
            return Response({'valid': True, 'message': MSG_WALMART_CONNECTED})
        return Response(
            {'valid': False, 'message': err_msg or 'Invalid Walmart API credentials.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=False, methods=['post'], url_path='test-sears-connection')
    def test_sears_connection(self, request):
        """
        Test Sears credentials from JSON before saving a store (create flow).
        Body: { "api_token": "{...}" }.
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from stores.credentials import (
            validate_api_token_shape,
            verify_sears_credentials_from_token,
        )

        api_token = (request.data.get('api_token') or '').strip()
        if not api_token:
            return Response(
                {'valid': False, 'message': 'API credentials are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            mkt = type('M', (), {'code': 'sears', 'name': 'Sears'})()
            normalized = validate_api_token_shape(mkt, api_token)
        except DRFValidationError as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                msg = detail.get('api_token')
                if isinstance(msg, list):
                    msg = msg[0] if msg else str(detail)
            else:
                msg = str(detail)
            return Response({'valid': False, 'message': str(msg)}, status=status.HTTP_400_BAD_REQUEST)

        ok, msg = verify_sears_credentials_from_token(normalized)
        if ok:
            return Response({'valid': True, 'message': msg})
        return Response(
            {'valid': False, 'message': msg or 'Invalid Sears API credentials.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=False, methods=['post'], url_path='test-etsy-connection')
    def test_etsy_connection(self, request):
        """
        Test Etsy credentials from JSON before saving a store (create flow).
        Body: { "api_token": "{...}" }.
        """
        from rest_framework.exceptions import ValidationError as DRFValidationError
        from stores.credentials import (
            validate_api_token_shape,
            verify_etsy_credentials_from_token,
        )

        api_token = (request.data.get('api_token') or '').strip()
        if not api_token:
            return Response(
                {'valid': False, 'message': 'API credentials are required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            mkt = type('M', (), {'code': 'etsy', 'name': 'Etsy'})()
            normalized = validate_api_token_shape(mkt, api_token)
        except DRFValidationError as exc:
            detail = exc.detail
            if isinstance(detail, dict):
                msg = detail.get('api_token')
                if isinstance(msg, list):
                    msg = msg[0] if msg else str(detail)
            else:
                msg = str(detail)
            return Response({'valid': False, 'message': str(msg)}, status=status.HTTP_400_BAD_REQUEST)

        ok, err_msg = verify_etsy_credentials_from_token(normalized)
        if ok:
            from store_adapters.etsy_adapter import MSG_ETSY_CONNECTED
            return Response({'valid': True, 'message': MSG_ETSY_CONNECTED})
        return Response(
            {'valid': False, 'message': err_msg or 'Invalid Etsy API credentials.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    @action(detail=False, methods=['post'], url_path='temu-authorize-url')
    def temu_authorize_url(self, request):
        """Build the Seller Center URL the seller opens to authorize this app.

        Body: { "temu_app_key": "...", "redirect_uri": "...", "state": "...", "region": "USA"|"AU" }.
        """
        from listings.temu.client import authorize_url, normalize_region, seller_center_for

        app_key = (request.data.get('temu_app_key') or '').strip()
        redirect_uri = (request.data.get('redirect_uri') or '').strip()
        region = normalize_region(request.data.get('region') or request.data.get('temu_region') or 'au')
        if not app_key:
            return Response(
                {'valid': False, 'message': 'Temu App Key is required.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if not redirect_uri:
            return Response(
                {'valid': False, 'message': 'Redirect URI is required. It must match the app redirect_url.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        seller_host = seller_center_for(region).replace('https://', '')
        return Response({
            'valid': True,
            'url': authorize_url(
                app_key,
                redirect_uri,
                (request.data.get('state') or '').strip(),
                region=region,
            ),
            'message': (
                f'Open this URL while signed in to {seller_host}, approve the permissions, '
                'then paste the returned code.'
            ),
        })

    @action(detail=False, methods=['post'], url_path='temu-exchange-code')
    def temu_exchange_code(self, request):
        """Swap a Temu authorization code for a per-mall access token.

        Body: { "temu_app_key": "...", "temu_app_secret": "...", "code": "..." }.
        The token is returned so the create form can save it with the store; it
        is never stored on its own.
        """
        from stores.credentials import exchange_temu_code

        app_key = (request.data.get('temu_app_key') or '').strip()
        app_secret = (request.data.get('temu_app_secret') or '').strip()
        code = (request.data.get('code') or request.data.get('temu_auth_code') or '').strip()
        if not (app_key and app_secret and code):
            return Response(
                {
                    'valid': False,
                    'message': 'Temu App Key, App Secret, and the authorization code are required.',
                },
                status=status.HTTP_400_BAD_REQUEST,
            )
        ok, msg, tokens = exchange_temu_code(
            app_key,
            app_secret,
            code,
            region=(request.data.get('region') or request.data.get('temu_region') or 'au'),
            base_url=(request.data.get('temu_base_url') or ''),
        )
        if not ok:
            return Response(
                {'valid': False, 'message': msg},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({
            'valid': True,
            'message': msg,
            'temu_access_token': tokens.get('access_token') or '',
            'temu_mall_id': tokens.get('mall_id') or '',
        })

    @action(detail=False, methods=['post'], url_path='test-shopify-connection')
    def test_shopify_connection(self, request):
        """Test Shopify credentials before saving a Shopify store (create flow).

        Body: { "shopify_shop_domain", "shopify_client_id", "shopify_client_secret",
        "shopify_location_id" (optional) }. Returns the shop name, active locations
        (for the location picker) and any missing app permissions.
        """
        from stores.credentials import verify_shopify_credentials

        domain = (request.data.get('shopify_shop_domain') or '').strip()
        client_id = (request.data.get('shopify_client_id') or '').strip()
        secret = (request.data.get('shopify_client_secret') or '').strip()
        missing = [
            label
            for value, label in ((domain, 'shop domain'), (client_id, 'Client ID'), (secret, 'Client secret'))
            if not value
        ]
        if missing:
            return Response(
                {'valid': False, 'message': f"Shopify {', '.join(missing)} is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        result = verify_shopify_credentials(
            domain, client_id, secret, request.data.get('shopify_location_id') or '',
            management_mode=request.data.get('management_mode') or '',
        )
        body = {
            'valid': bool(result.get('ok')),
            'message': result.get('message') or '',
            'shop': result.get('shop') or {},
            'locations': result.get('locations') or [],
            'missing_scopes': result.get('missing_scopes') or [],
        }
        return Response(body, status=status.HTTP_200_OK if body['valid'] else status.HTTP_400_BAD_REQUEST)

    def _shopify_store_or_400(self):
        from listings.shopify.catalog import store_is_shopify

        store = self.get_object()
        if not store_is_shopify(store):
            raise ValidationError({'detail': 'This action is only for Shopify stores.'})
        return store

    @action(detail=True, methods=['post'], url_path='shopify-check')
    def shopify_check(self, request, pk=None):
        """Saved Shopify store: shop, locations and permissions (no secrets needed in the form)."""
        from django.utils import timezone as tz
        from listings.shopify.catalog import check_connection

        store = self._shopify_store_or_400()
        result = check_connection(store)
        store.connection_status = 'connected' if result.get('ok') else 'error'
        store.last_validated_at = tz.now()
        store.save(update_fields=['connection_status', 'last_validated_at'])
        return Response({
            'valid': bool(result.get('ok')),
            'message': result.get('message') or '',
            'shop': result.get('shop') or {},
            'locations': result.get('locations') or [],
            'location_id': store.shopify_location_id or '',
            'missing_scopes': result.get('missing_scopes') or [],
            'connection_status': store.connection_status,
        })

    @action(detail=True, methods=['post'], url_path='shopify-match')
    def shopify_match(self, request, pk=None):
        """Link catalog rows to Shopify variants by SKU and preview the next push.

        Body: { "save": true } (default). Nothing is written to Shopify.
        """
        from listings.shopify.catalog import match_store_catalog
        from listings.shopify.client import ShopifyError

        store = self._shopify_store_or_400()
        save_raw = request.data.get('save', True)
        save = save_raw if isinstance(save_raw, bool) else str(save_raw).strip().lower() not in ('0', 'false', 'no')
        try:
            result = match_store_catalog(store, save=save)
        except ShopifyError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        try:
            from catalog.activity_log import append_catalog_log

            append_catalog_log(
                store.id,
                (
                    f"Shopify match: {result['matched']:,} catalog rows linked to Shopify "
                    f"({result['newly_linked']:,} new); {result['catalog_not_in_shopify']:,} not found in Shopify; "
                    f"{result['shopify_not_in_catalog']:,} Shopify variants not in the catalog. "
                    f"Next sync would change {result['price_changes']:,} prices and {result['stock_changes']:,} stock levels."
                ),
                action_type='info',
            )
        except Exception:  # noqa: BLE001
            pass
        return Response(result)

    @action(detail=True, methods=['get'], url_path='shopify-export')
    def shopify_export(self, request, pk=None):
        """CSV of Shopify variants in the catalog upload layout.

        ``?all=1`` lists every variant; default lists only variants not in the catalog.
        Fill Vendor Name and Vendor URL, then upload it in Catalog.
        """
        import csv
        import io

        from django.http import HttpResponse
        from listings.shopify.catalog import EXPORT_HEADERS, export_rows
        from listings.shopify.client import ShopifyError

        store = self._shopify_store_or_400()
        only_missing = str(request.query_params.get('all') or '').strip().lower() not in ('1', 'true', 'yes')
        try:
            rows, complete = export_rows(store, only_missing=only_missing)
        except ShopifyError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(EXPORT_HEADERS)
        writer.writerows(rows)
        safe_name = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in (store.name or 'shopify'))[:60]
        suffix = 'all' if not only_missing else 'not_in_catalog'
        resp = HttpResponse(buf.getvalue(), content_type='text/csv; charset=utf-8')
        resp['Content-Disposition'] = f'attachment; filename="shopify_{safe_name}_{suffix}.csv"'
        resp['X-Export-Complete'] = '1' if complete else '0'
        resp['X-Export-Rows'] = str(len(rows))
        resp['Access-Control-Expose-Headers'] = 'X-Export-Complete, X-Export-Rows, Content-Disposition'
        return resp

    @action(detail=False, methods=['post'], url_path='test-temu-connection')
    def test_temu_connection(self, request):
        """Test Temu credentials before saving a store (create flow).

        Body: { "temu_app_key": "...", "temu_app_secret": "...", "temu_access_token": "..." }.
        """
        from stores.credentials import verify_temu_credentials_from_token

        app_key = (request.data.get('temu_app_key') or '').strip()
        app_secret = (request.data.get('temu_app_secret') or '').strip()
        access_token = (request.data.get('temu_access_token') or '').strip()
        missing = [
            label
            for value, label in (
                (app_key, 'App Key'),
                (app_secret, 'App Secret'),
                (access_token, 'Access Token'),
            )
            if not value
        ]
        if missing:
            return Response(
                {'valid': False, 'message': f"Temu {', '.join(missing)} is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        ok, msg = verify_temu_credentials_from_token(
            app_key,
            app_secret,
            access_token,
            region=(request.data.get('region') or request.data.get('temu_region') or 'au'),
            base_url=(request.data.get('temu_base_url') or ''),
        )
        if ok:
            return Response({'valid': True, 'message': msg or 'Temu connection successful.'})
        return Response(
            {'valid': False, 'message': msg or 'Invalid Temu API credentials.'},
            status=status.HTTP_400_BAD_REQUEST,
        )
