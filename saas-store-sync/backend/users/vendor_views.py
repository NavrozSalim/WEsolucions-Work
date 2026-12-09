import logging

from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework.views import APIView

from users.models import Organization, VendorInventoryUpload
from users.org_scope import stores_for_user


class IsVendor(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return bool(user.is_authenticated and user.is_active and user.account_type == 'vendor'
                    and user.organization_id and user.vendor_id)


def upload_payload(row):
    return {key: getattr(row, key) for key in
            ('id', 'file_name', 'created_at', 'uploader_name', 'row_count', 'store_count', 'status', 'error')}


class VendorInventoryView(APIView):
    permission_classes = [IsVendor]

    def get(self, request):
        rows = VendorInventoryUpload.objects.filter(
            organization=request.user.organization, vendor=request.user.vendor,
        ).defer('original_file')
        from rest_framework.pagination import PageNumberPagination
        paginator = PageNumberPagination()
        paginator.page_size = 50
        page = paginator.paginate_queryset(rows, request)
        return paginator.get_paginated_response([upload_payload(row) for row in page])

    def post(self, request):
        from scrapers.file_registry import parse_inventory
        from stores.inventory_file import save_inventory_file

        upload = request.FILES.get('file')
        if upload is None:
            return Response({'detail': 'Choose an inventory file.'}, status=400)
        data = upload.read()
        row = VendorInventoryUpload.objects.create(
            organization=request.user.organization, vendor=request.user.vendor,
            uploaded_by=request.user, uploader_name=request.user.login_id,
            file_name=upload.name, original_file=data,
        )
        try:
            row.row_count = parse_inventory(request.user.vendor, data, upload.name)
        except Exception as exc:
            row.status, row.error = 'failed', str(exc)
            row.save(update_fields=['status', 'error'])
            return Response({'detail': row.error, 'upload': upload_payload(row)}, status=400)
        try:
            with transaction.atomic():
                # Serialize uploads for the organization, so every store receives the same latest file.
                Organization.objects.select_for_update().get(pk=request.user.organization_id)
                for store in stores_for_user(request.user).order_by('pk'):
                    save_inventory_file(store, request.user.vendor, data, upload.name)
                    row.store_count += 1
                row.status = 'completed'
                row.save(update_fields=['status', 'row_count', 'store_count'])
        except Exception:
            logging.getLogger(__name__).exception('Vendor upload could not be applied: %s', row.pk)
            row.status, row.store_count = 'failed', 0
            row.error = 'Could not apply this file. No store changes were committed. Please retry.'
            row.save(update_fields=['status', 'error', 'row_count', 'store_count'])
            return Response({'detail': row.error, 'upload': upload_payload(row)}, status=500)
        return Response(upload_payload(row), status=201)


class VendorInventoryExportView(APIView):
    permission_classes = [IsVendor]

    def get(self, request, upload_id):
        row = get_object_or_404(VendorInventoryUpload, pk=upload_id,
                                organization=request.user.organization, vendor=request.user.vendor)
        response = HttpResponse(bytes(row.original_file), content_type='application/octet-stream')
        response['Content-Disposition'] = content_disposition_header(True, row.file_name)
        response['X-Content-Type-Options'] = 'nosniff'
        return response


class VendorOrdersView(APIView):
    permission_classes = [IsVendor]

    def get(self, request):
        from listings.models import OrderVendorPO
        from listings.vendor_orders import (
            associated_lines, catalog_index, filter_vendor_pos, scan_vendor_pos,
            vendor_filter_choices, vendor_order_payload,
        )
        from rest_framework.pagination import PageNumberPagination

        stores = stores_for_user(request.user)
        # POs are saved when an order is first tied to a file vendor (order, catalog and listing
        # signals). This pass only looks at orders changed since the last one, so the list can be
        # paged in the database instead of matching every order on every request.
        scan_vendor_pos(request.user.organization_id, stores)
        pos = OrderVendorPO.objects.filter(vendor=request.user.vendor, order__store__in=stores).select_related(
            'order__store__marketplace', 'order__purchase_check', 'vendor',
        ).prefetch_related('order__vendor_pos', 'order__trackings', 'order__shipments').order_by(
            '-order__created_at', '-order__pk',
        )
        choices = vendor_filter_choices(pos)
        pos = filter_vendor_pos(pos, request.query_params)
        paginator = PageNumberPagination()
        paginator.page_size = 50
        page = paginator.paginate_queryset(pos, request)
        indexes = {}
        rows = []
        for po in page:
            order = po.order
            if order.store_id not in indexes:
                indexes[order.store_id] = catalog_index(order.store)
            details, grouped = associated_lines(order, indexes[order.store_id])
            if request.user.vendor_id in grouped:
                rows.append(vendor_order_payload(order, request.user.vendor, details, grouped, po))
        response = paginator.get_paginated_response(rows)
        response.data['filter_choices'] = choices
        return response


class VendorOrderDetailView(APIView):
    permission_classes = [IsVendor]

    def patch(self, request, order_id):
        from listings.models import MarketplaceOrder
        from listings.vendor_orders import (
            associated_lines, ensure_vendor_pos, save_vendor_ids, vendor_order_payload,
        )

        order = get_object_or_404(
            MarketplaceOrder.objects.filter(store__in=stores_for_user(request.user)).select_related(
                'store__marketplace', 'purchase_check',
            ).prefetch_related('vendor_pos', 'trackings', 'shipments'),
            pk=order_id,
        )
        details, grouped = associated_lines(order)
        if request.user.vendor_id not in grouped:
            return Response({'detail': 'This order is not assigned to your vendor.'}, status=404)
        po = ensure_vendor_pos(order, grouped).get(request.user.vendor_id)
        if po is None:
            return Response({'detail': 'This order is not assigned to your vendor.'}, status=404)
        try:
            save_vendor_ids(
                order, request.user.vendor, po, grouped,
                vendor_order_number=request.data.get('vendor_order_number'),
                tracking_number=request.data.get('tracking_number'),
                carrier=request.data.get('carrier'),
            )
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=400)
        order.refresh_from_db()
        details, grouped = associated_lines(order)
        po = ensure_vendor_pos(order, grouped).get(request.user.vendor_id)
        return Response(vendor_order_payload(order, request.user.vendor, details, grouped, po))
