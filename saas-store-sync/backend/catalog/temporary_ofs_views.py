"""Temporary OFS upload, template download, and last-file download."""
from __future__ import annotations

from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.mydeal_templates import store_is_mydeal
from catalog.temporary_ofs import (
    TemporaryOfsError,
    apply_workbook,
    last_file_response,
    status_payload,
    template_response,
)
from users.org_scope import get_store_for_user


def _mydeal_store(request, store_pk):
    store = get_store_for_user(request.user, store_pk, select_related=('marketplace',))
    if not store_is_mydeal(store):
        return None, Response({'error': 'Not a Mydeal store.'}, status=status.HTTP_400_BAD_REQUEST)
    return store, None


class TemporaryOfsView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = (MultiPartParser, FormParser)

    def get(self, request, store_pk):
        store, error = _mydeal_store(request, store_pk)
        if error is not None:
            return error
        return Response(status_payload(store))

    def post(self, request, store_pk):
        store, error = _mydeal_store(request, store_pk)
        if error is not None:
            return error
        file_obj = request.data.get('file')
        if not file_obj:
            return Response({'error': 'No file provided.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = apply_workbook(store, request.user, file_obj)
        except TemporaryOfsError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)


class TemporaryOfsTemplateView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, store_pk):
        _store, error = _mydeal_store(request, store_pk)
        if error is not None:
            return error
        return template_response()


class TemporaryOfsFileView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, store_pk):
        store, error = _mydeal_store(request, store_pk)
        if error is not None:
            return error
        try:
            return last_file_response(store)
        except TemporaryOfsError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_404_NOT_FOUND)
