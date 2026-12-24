"""Listing laptops (Auto Bot page): download the one-click setup file, remove a laptop, hand out the bots.

  POST   /api/v1/auto-bot/laptops/setup/      {"account": "AMH"} -> the setup file (.bat) with this laptop's own token
  DELETE /api/v1/auto-bot/laptops/<id>/       the laptop stops working
  GET    /api/v1/ingest/listing-bot/package/version/     (listing laptop token)
  GET    /api/v1/ingest/listing-bot/package/             (listing laptop token) the bots as a zip
"""
from __future__ import annotations

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from stores.laptop_setup_file import app_address, listing_setup_file
from users.drf_permissions import HasProductPermission

from . import listing_bot_package as bots
from . import listing_laptops as ll
from .ingest_views import IngestRateThrottle, _authenticate


def _busy(token) -> Response | None:
    job = ll.working_on(token)
    if job is None:
        return None
    label = ll.store_label(job.vendor_code, job.store_name)
    return Response({'error': f'The {ll.account_of(token)} laptop is working on a {label} job right now. Wait until it '
                              'is done, or cancel the job first.'}, status=status.HTTP_409_CONFLICT)


class _PageView(APIView):
    permission_classes = [IsAuthenticated, HasProductPermission]
    required_product_permission = 'catalog'

    def laptops(self, request) -> list:
        return ll.tokens({request.user.id, *ll.team_ids(request.user)})


class SetupFileView(_PageView):
    def post(self, request):
        account = ll.account_name(request.data.get('account'))
        if account not in ll.LISTING_ACCOUNTS:
            return Response({'error': 'Choose an account from the list.'}, status=status.HTTP_400_BAD_REQUEST)
        for old in self.laptops(request):
            busy = _busy(old) if ll.account_of(old) == account else None
            if busy is not None:
                return busy
        try:
            listing_setup_file(app_address(request), account, 'x' * 20)  # check before the old laptop stops working
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        _, raw = ll.create_token(request.user, account)
        res = HttpResponse(listing_setup_file(app_address(request), account, raw),
                           content_type='application/octet-stream')
        res['Content-Disposition'] = f'attachment; filename="{account}-listing-laptop-setup.bat"'
        res['Cache-Control'] = 'no-store'
        return res


class LaptopView(_PageView):
    def delete(self, request, token_id):
        token = next((t for t in self.laptops(request) if t.id == token_id), None)
        if token is None:
            return Response({'error': 'Laptop not found.'}, status=status.HTTP_404_NOT_FOUND)
        busy = _busy(token)
        if busy is not None:
            return busy
        ll.stop(token)
        return Response(status=status.HTTP_204_NO_CONTENT)


class _BotView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [IngestRateThrottle]

    @staticmethod
    def unavailable(exc) -> Response:
        return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


class PackageVersionView(_BotView):
    """The newest version of the listing bots, so a laptop knows when to update itself."""

    def get(self, request):
        _authenticate(request, required_scope=ll.LISTING_SCOPE)
        try:
            return Response({'version': bots.latest()[0]})
        except bots.PackageError as exc:
            return self.unavailable(exc)


class PackageView(_BotView):
    """The listing bots as a zip: one-click setup and the laptop's own updates."""

    def get(self, request):
        _authenticate(request, required_scope=ll.LISTING_SCOPE)
        try:
            version, data = bots.package()
        except bots.PackageError as exc:
            return self.unavailable(exc)
        res = HttpResponse(data, content_type='application/zip')
        res['Content-Disposition'] = 'attachment; filename="listing-bots.zip"'
        res['X-Bot-Version'] = version
        return res
