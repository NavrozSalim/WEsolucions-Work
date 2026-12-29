"""Fetch laptops window (Orders page): list the laptops, download the one-click setup file, remove a laptop.

  GET    /api/v1/fetch-laptops/             accounts (WMS, ZAK, ...) with their stores and laptop
  POST   /api/v1/fetch-laptops/             {"account": "WMS"} -> the setup file (.bat) with this laptop's own token
  DELETE /api/v1/fetch-laptops/<id>/        the laptop stops working
"""
from __future__ import annotations

import re

from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.drf_permissions import HasProductPermission, needs_permission
from users.org_scope import stores_for_user

from . import fetch_laptops as fl
from .laptop_setup_file import app_address, fetch_setup_file
from .models import AutoOrderRun


def _accounts(user) -> dict:
    """{(owner id, 'WMS'): [stores]}: US Reverb and Etsy stores that buy automatically, grouped by account."""
    out: dict = {}
    for store in stores_for_user(user).select_related('marketplace').filter(region='USA').order_by('name'):
        if fl.marketplace_code(store) in fl.ACCOUNT_MARKETPLACES and store.is_auto_purchase:
            out.setdefault((store.user_id, fl.account_name(store.name)), []).append(store)
    return out


def _laptop(token) -> dict | None:
    if token is None:
        return None
    poll, seen = fl.last_poll(token), fl.last_seen(token)
    running = AutoOrderRun.objects.filter(
        kind=AutoOrderRun.Kind.FETCH_ORDERS, status=AutoOrderRun.Status.RUNNING, laptop=token.label,
        store__user_id=token.created_by_id).select_related('store').first()
    return {
        'id': str(token.id), 'label': token.label, 'online': fl.is_online(token),
        'seen_at': seen.isoformat() if seen else None, 'created_at': token.created_at.isoformat(),
        'version': (poll.get('version') or '')[:7], 'shop': poll.get('shop') or '', 'profile': poll.get('profile') or '',
        'busy_store': running.store.name if running else '',
    }


class FetchLaptopsView(APIView):
    required_product_permission = 'stores'

    def get_permissions(self):
        if self.request.method in ('GET', 'HEAD', 'OPTIONS'):
            return [IsAuthenticated(), needs_permission('stores', 'orders')()]
        return [IsAuthenticated(), HasProductPermission()]

    def get(self, request):
        accounts = _accounts(request.user)
        tokens = fl.fetch_tokens({owner for owner, _ in accounts})
        out = []
        for (owner, account), stores in sorted(accounts.items(), key=lambda kv: kv[0][1]):
            token = next((t for t in tokens if t.created_by_id == owner and account in fl.laptop_stores(t)), None)
            out.append({
                'account': account,
                'stores': [{'name': s.name, 'marketplace': fl.marketplace_code(s),
                            'can_fetch': fl.marketplace_code(s) in fl.FETCH_LAPTOP_MARKETPLACES} for s in stores],
                'laptop': _laptop(token),
            })
        return Response({'accounts': out})

    def post(self, request):
        account = fl.account_name(request.data.get('account'))
        accounts = _accounts(request.user)
        owners = [owner for owner, name in accounts if name == account]
        if not owners:
            return Response({'detail': 'Choose one of your US Reverb or Etsy accounts. Its store needs an Auto buying '
                                       'vendor on the Auto Purchasing step.'}, status=status.HTTP_400_BAD_REQUEST)
        owner = request.user.id if request.user.id in owners else owners[0]
        shops = {fl.marketplace_code(s) for s in accounts[(owner, account)]}
        try:
            fetch_setup_file(app_address(request), account, 'x' * 20, shops)  # check the values before the old laptop stops working
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        _, raw = fl.create_token(owner, account)
        res = HttpResponse(fetch_setup_file(app_address(request), account, raw, shops), content_type='application/octet-stream')
        name = re.sub(r'[^A-Za-z0-9-]+', '-', account).strip('-') or 'store'
        res['Content-Disposition'] = f'attachment; filename="{name}-fetch-laptop-setup.bat"'
        res['Cache-Control'] = 'no-store'
        return res


class FetchLaptopDetailView(APIView):
    permission_classes = [IsAuthenticated, HasProductPermission]
    required_product_permission = 'stores'

    def delete(self, request, token_id):
        owners = {owner for owner, _ in _accounts(request.user)}
        token = next((t for t in fl.fetch_tokens(owners) if t.id == token_id), None)
        if token is None:
            return Response({'detail': 'Laptop not found.'}, status=status.HTTP_404_NOT_FOUND)
        token.is_active = False
        token.save(update_fields=['is_active'])
        return Response(status=status.HTTP_204_NO_CONTENT)
