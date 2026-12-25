"""API views for Mydeal template upload and export."""
from __future__ import annotations

from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.mydeal_templates import (
    build_export_response,
    ingest_mydeal_template,
    ingest_mydeal_templates_zip,
    store_is_mydeal,
    template_status,
    vendor_template_summary,
)
from users.drf_permissions import needs_permission
from users.org_scope import get_store_for_user


class MydealTemplateStatusView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog', 'stores')]

    def get(self, request, store_pk):
        store = get_store_for_user(request.user, store_pk, select_related=('marketplace',))
        if not store_is_mydeal(store):
            return Response(
                {'error': 'Not a Mydeal store.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        data = template_status(store)
        if (request.query_params.get('vendors') or '').strip().lower() in ('1', 'true', 'yes'):
            data['vendors'] = vendor_template_summary(store)
        return Response(data)


class MydealTemplateUploadView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog', 'stores')]
    parser_classes = (MultiPartParser, FormParser)

    def post(self, request, store_pk):
        store = get_store_for_user(request.user, store_pk, select_related=('marketplace',))
        if not store_is_mydeal(store):
            return Response(
                {'error': 'Not a Mydeal store.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        kind = (request.data.get('kind') or request.query_params.get('kind') or '').strip().lower()
        file_obj = request.data.get('file')
        if not file_obj:
            return Response(
                {'error': 'No file provided.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            if kind in ('zip', 'both'):
                result = ingest_mydeal_templates_zip(store, file_obj)
            elif kind in ('price', 'inventory'):
                result = ingest_mydeal_template(store, kind, file_obj)
            else:
                return Response(
                    {'error': 'kind must be price, inventory, or zip.'},
                    status=status.HTTP_400_BAD_REQUEST,
                )
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result, status=status.HTTP_201_CREATED)


class MydealTemplateExportView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = get_store_for_user(request.user, store_pk, select_related=('marketplace',))
        if not store_is_mydeal(store):
            return Response(
                {'error': 'Not a Mydeal store.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        export_type = (request.query_params.get('type') or 'both').strip().lower()
        vendor = request.query_params.get('vendor')
        try:
            return build_export_response(store, export_type, vendor)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
