"""Buying laptop window (Orders page of a US store): its state, the one-click setup file, and removing it.

  GET    /api/v1/buying-laptop/?store=<id>       the laptop, the stores and purchase accounts of the store's owner
  POST   /api/v1/buying-laptop/  {"store": id}   the setup file (.bat) with the laptop's own token
  DELETE /api/v1/buying-laptop/?store=<id>       the laptop stops buying
"""
from __future__ import annotations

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

BUSY = 'The buying laptop is working on an order of {store} right now. Wait until it is done, then try again.'


class BuyingLaptopView(APIView):
    required_product_permission = 'stores'

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [IsAuthenticated(), needs_permission('stores', 'orders')()]
        return [IsAuthenticated(), HasProductPermission()]

    def owner(self, request):
        """The owner of the store that is open on the Orders page: the laptop buys for all of this owner's US stores."""
        try:
            store = get_store_for_user(request.user, request.data.get('store') or request.query_params.get('store'))
        except (ValidationError, ValueError, TypeError):
            raise Http404 from None
        if store.region != bl.REGION or not store.is_auto_purchase:
            return None
        return store.user_id

    def busy(self, owner):
        run = next(filter(None, (bl.working_on(t) for t in bl.tokens(owner))), None)
        return run and Response({'detail': BUSY.format(store=run.store.name)}, status=status.HTTP_409_CONFLICT)

    @staticmethod
    def not_for_this_store():
        return Response({'detail': 'The buying laptop is for US stores with an Auto buying vendor. Choose one on the '
                                   "store's Auto Purchasing step."}, status=status.HTTP_400_BAD_REQUEST)

    def get(self, request):
        owner = self.owner(request)
        return self.not_for_this_store() if owner is None else Response(bl.status(owner))

    def post(self, request):
        owner = self.owner(request)
        if owner is None:
            return self.not_for_this_store()
        busy = self.busy(owner)
        if busy:
            return busy
        address = app_address(request)
        buying_setup_file(address, 'x' * 20)  # check the address before the old laptop stops working
        _, raw = bl.create_token(owner)
        res = HttpResponse(buying_setup_file(address, raw), content_type='application/octet-stream')
        res['Content-Disposition'] = 'attachment; filename="US-buying-laptop-setup.bat"'
        res['Cache-Control'] = 'no-store'
        return res

    def delete(self, request):
        owner = self.owner(request)
        if owner is None:
            return self.not_for_this_store()
        busy = self.busy(owner)
        if busy:
            return busy
        for token in bl.tokens(owner):
            token.is_active = False
            token.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)
