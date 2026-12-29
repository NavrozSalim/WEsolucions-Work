"""Buying laptops window (Orders page of a US store): their state, the one-click setup file, their stores, removing one.
``store`` is the store that is open; the window is about all US stores of its owner.

  GET    /api/v1/buying-laptop/?store=<id>                                         the laptops, stores and accounts
  POST   /api/v1/buying-laptop/  {"store": id, "name": "AMH", "stores": ["AMH"]}   one more laptop: its setup file (.bat)
  POST   /api/v1/buying-laptop/  {"store": id, "laptop": id}                       a new setup file for this laptop
  PATCH  /api/v1/buying-laptop/  {"store": id, "laptop": id, "stores": [...]}      the stores this laptop buys for
  DELETE /api/v1/buying-laptop/?store=<id>&laptop=<id>                             the laptop stops buying
"""
from __future__ import annotations

import re

from django.core.exceptions import ValidationError
from django.http import Http404, HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.drf_permissions import HasProductPermission, needs_permission
from users.org_scope import get_store_for_user

from . import buying_laptop as bl
from .laptop_setup_file import app_address, buying_setup_file

BUSY = 'The {laptop} is working on an order of {store} right now. Wait until it is done, then try again.'


class BuyingLaptopView(APIView):
    required_product_permission = 'stores'

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [IsAuthenticated(), needs_permission('stores', 'orders')()]
        return [IsAuthenticated(), HasProductPermission()]

    def owner(self, request):
        """The owner of the store that is open on the Orders page."""
        try:
            store = get_store_for_user(request.user, request.data.get('store') or request.query_params.get('store'))
        except (ValidationError, ValueError, TypeError):
            raise Http404 from None
        if store.region != bl.REGION or not store.is_auto_purchase:
            return None
        return store.user_id

    def laptop(self, request, owner):
        """The laptop the request is about."""
        wanted = str(request.data.get('laptop') or request.query_params.get('laptop') or '')
        token = next((t for t in bl.tokens(owner) if str(t.id) == wanted), None)
        if token is None:
            raise Http404
        return token

    @staticmethod
    def busy(token):
        run = bl.working_on(token)
        return run and Response({'detail': BUSY.format(laptop=token.label, store=run.store.name)},
                                status=status.HTTP_409_CONFLICT)

    @staticmethod
    def refused(text):
        return Response({'detail': str(text)}, status=status.HTTP_400_BAD_REQUEST)

    def not_for_this_store(self):
        return self.refused("Buying laptops are for US stores with an Auto buying vendor. Choose one on the store's "
                            'Auto Purchasing step.')

    def get(self, request):
        owner = self.owner(request)
        return self.not_for_this_store() if owner is None else Response(bl.status(owner))

    def post(self, request):
        owner = self.owner(request)
        if owner is None:
            return self.not_for_this_store()
        address = app_address(request)
        try:
            if request.data.get('laptop'):
                token = self.laptop(request, owner)
                busy = self.busy(token)
                if busy:
                    return busy
                name = bl.laptop_name(token)
                buying_setup_file(address, name, 'x' * 20)  # check the address before the old laptop stops working
                raw = bl.new_setup(token)
            else:
                if not isinstance(request.data.get('stores'), list):  # a page from before there could be several laptops
                    return self.refused('Reload this page, then try again.')
                name = bl.clean_name(request.data.get('name'))
                raw = bl.add_laptop(owner, name, request.data['stores'])
        except bl.LaptopError as exc:
            return self.refused(exc)
        res = HttpResponse(buying_setup_file(address, name, raw), content_type='application/octet-stream')
        file_name = re.sub(r'[^A-Za-z0-9-]+', '-', name).strip('-') or 'US'
        res['Content-Disposition'] = f'attachment; filename="{file_name}-buying-laptop-setup.bat"'
        res['Cache-Control'] = 'no-store'
        return res

    def patch(self, request):
        owner = self.owner(request)
        if owner is None:
            return self.not_for_this_store()
        token, names = self.laptop(request, owner), request.data.get('stores')
        try:
            bl.set_stores(token, names if isinstance(names, list) else [])
        except bl.LaptopError as exc:
            return self.refused(exc)
        return Response(bl.status(owner))

    def delete(self, request):
        owner = self.owner(request)
        if owner is None:
            return self.not_for_this_store()
        token = self.laptop(request, owner)
        busy = self.busy(token)
        if busy:
            return busy
        bl.remove(token)
        return Response(status=status.HTTP_204_NO_CONTENT)
