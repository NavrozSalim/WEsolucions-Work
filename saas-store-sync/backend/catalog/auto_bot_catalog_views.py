"""Catalog page, Send to Auto Bot (rules in ``auto_bot_catalog``).

  POST /api/v1/stores/<store>/catalog/auto-bot/prepare/   {store_name, vendor_id, scope, status, stock, search}
  GET  /api/v1/stores/<store>/catalog/auto-bot/file/?snapshot=<id>
  POST /api/v1/stores/<store>/catalog/auto-bot/send/      {snapshot}
"""
from __future__ import annotations

import io

from django.http import FileResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.drf_permissions import HasProductPermission
from users.org_scope import get_store_for_user

from . import auto_bot_catalog as bot_file
from .activity_log import append_catalog_log
from .auto_bot_views import _laptop_tokens
from .excel_jobs import JOB_TYPES
from .views import _selected_store_vendor

_STATUS = {
    'expired': status.HTTP_410_GONE,
    'active_job': status.HTTP_409_CONFLICT,
}


def _error(exc: bot_file.AutoBotCatalogError) -> Response:
    return Response(
        {'error': str(exc), 'code': exc.code},
        status=_STATUS.get(exc.code, status.HTTP_400_BAD_REQUEST),
    )


class _Base(APIView):
    permission_classes = [IsAuthenticated, HasProductPermission]
    required_product_permission = 'catalog'

    def _store(self, request, store_pk):
        return get_store_for_user(request.user, store_pk, select_related=('marketplace', 'user'))


class CatalogAutoBotPrepareView(_Base):
    def post(self, request, store_pk):
        store = self._store(request, store_pk)
        vendor, vendor_err = _selected_store_vendor(store, request.data.get('vendor_id'))
        if vendor_err is not None:
            return vendor_err
        name = bot_file.clean_store_name(request.data.get('store_name') or store.name)
        try:
            data = bot_file.prepare(
                request.user, store, store_name=name,
                vendor_id=vendor.id if vendor else None,
                scope=str(request.data.get('scope') or 'changed'),
                status=str(request.data.get('status') or '').strip(),
                stock=str(request.data.get('stock') or '').strip(),
                search=str(request.data.get('search') or '').strip()[:200],
            )
        except bot_file.AutoBotCatalogError as exc:
            return _error(exc)
        bot = JOB_TYPES[bot_file.job_type_for(store)]['vendor']
        data['laptop'] = bot_file.laptop_state(_laptop_tokens(request.user), bot, name)
        return Response(data)


class CatalogAutoBotFileView(_Base):
    def get(self, request, store_pk):
        store = self._store(request, store_pk)
        try:
            snapshot = bot_file.load_snapshot(request.user, store, request.query_params.get('snapshot'))
        except bot_file.AutoBotCatalogError as exc:
            return _error(exc)
        return FileResponse(
            io.BytesIO(bot_file.workbook_bytes(snapshot['store_name'], snapshot['rows'])),
            as_attachment=True, filename=snapshot['file_name'],
            content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )


class CatalogAutoBotSendView(_Base):
    def post(self, request, store_pk):
        store = self._store(request, store_pk)
        try:
            job, removed = bot_file.send(request.user, store, request.data.get('snapshot'))
        except bot_file.AutoBotCatalogError as exc:
            return _error(exc)
        append_catalog_log(
            store.id,
            f'You sent {job.input_name} to the Auto Bot for {job.store_name}.',
            action_type='user_action',
            user_id=request.user.id,
            metadata={'auto_bot_job_id': str(job.id)},
        )
        return Response(
            {'job_id': str(job.id), 'store_name': job.store_name, 'removed': removed},
            status=status.HTTP_201_CREATED,
        )
