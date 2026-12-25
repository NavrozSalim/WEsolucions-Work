"""Temporary OFS upload, template download, and last-file download."""
from __future__ import annotations

from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.temporary_ofs import (
    TemporaryOfsError,
    apply_workbook,
    last_file_response,
    status_payload,
    template_response,
)
from users.drf_permissions import needs_permission
from users.org_scope import get_store_for_user


def _store(request, store_pk):
    return get_store_for_user(request.user, store_pk, select_related=('marketplace',))


class TemporaryOfsView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]
    parser_classes = (MultiPartParser, FormParser)

    def get(self, request, store_pk):
        return Response(status_payload(_store(request, store_pk)))

    def post(self, request, store_pk):
        store = _store(request, store_pk)
        file_obj = request.data.get('file')
        if not file_obj:
            return Response({'error': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = apply_workbook(store, request.user, file_obj)
        except TemporaryOfsError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class TemporaryOfsTemplateView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        _store(request, store_pk)
        return template_response()


class TemporaryOfsFileView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('catalog')]

    def get(self, request, store_pk):
        store = _store(request, store_pk)
        try:
            return last_file_response(store)
        except TemporaryOfsError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
