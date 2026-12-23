"""Fetch laptops window (Orders page): list the laptops, download the one-click setup file, remove a laptop.

  GET    /api/v1/fetch-laptops/             accounts (WMS, ZAK, ...) with their stores and laptop
  POST   /api/v1/fetch-laptops/             {"account": "WMS"} -> the setup file (.bat) with this laptop's own token
  DELETE /api/v1/fetch-laptops/<id>/        the laptop stops working
"""
from __future__ import annotations

import re

from django.conf import settings
from django.http import HttpResponse
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from users.drf_permissions import HasProductPermission
from users.org_scope import stores_for_user

from . import fetch_laptops as fl
from .models import AutoOrderRun

# One file to double-click. It only gets the bot from the app and starts its setup window; everything else is in the
# bot's own setup/setup.ps1. Values are checked before they are put in: no quotes, percent signs or line breaks.
SETUP_BAT = r'''@echo off
setlocal
title {account} fetch laptop setup
set "SPH_SERVER={server}"
set "SPH_TOKEN={token}"
set "SPH_ACCOUNT={account}"
set "SPH_ROOT=%USERPROFILE%\SellerPilotFetchBot"
echo.
echo  Setting up this laptop to fetch {account} orders.
echo  This takes a few minutes. Keep this window open.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $root=$env:SPH_ROOT; New-Item -ItemType Directory -Force -Path $root | Out-Null; $zip=Join-Path $root 'bot.zip'; try {{ Invoke-WebRequest -UseBasicParsing -Headers @{{Authorization='Bearer '+$env:SPH_TOKEN}} -Uri ($env:SPH_SERVER+'/api/v1/ingest/order-bot/package/') -OutFile $zip }} catch {{ $code=0; if ($_.Exception.Response) {{ $code=[int]$_.Exception.Response.StatusCode }}; if ($code -eq 401 -or $code -eq 403) {{ Write-Host ' This setup file is no longer valid. Download a new one in the app: Orders, Fetch laptops.' }} else {{ Write-Host (' The bot could not be downloaded: '+$_.Exception.Message) }}; exit 1 }}; Expand-Archive -Force -Path $zip -DestinationPath (Join-Path $root 'app'); Remove-Item $zip"
if errorlevel 1 goto failed
powershell -NoProfile -ExecutionPolicy Bypass -STA -File "%SPH_ROOT%\app\setup\setup.ps1"
if errorlevel 1 goto failed
exit /b 0
:failed
echo.
echo  Setup did not finish. The reason is shown above.
echo  You can double-click this file again; it carries on where it stopped.
echo.
pause
exit /b 1
'''


def setup_file(server: str, account: str, token: str) -> str:
    for value, pattern in ((server, r'https?://[A-Za-z0-9.:-]+'), (account, r'[A-Za-z0-9 ._-]{1,60}'),
                           (token, r'[A-Za-z0-9_-]{20,}')):
        if not re.fullmatch(pattern, value):
            raise ValueError('This account name cannot be used in a setup file: use letters, numbers, spaces and "-".')
    return SETUP_BAT.format(server=server, account=account, token=token).replace('\n', '\r\n')


def _server(request) -> str:
    """The address of this app that the laptop calls."""
    url = (getattr(settings, 'FRONTEND_URL', '') or '').strip().rstrip('/')
    if not url or 'localhost' in url or '127.0.0.1' in url:
        url = request.build_absolute_uri('/').rstrip('/')
    return url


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
            return [IsAuthenticated()]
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
        owners = [owner for owner, name in _accounts(request.user) if name == account]
        if not owners:
            return Response({'detail': 'Choose one of your US Reverb or Etsy accounts. Its store needs an Auto buying '
                                       'vendor on the Auto Purchasing step.'}, status=status.HTTP_400_BAD_REQUEST)
        owner = request.user.id if request.user.id in owners else owners[0]
        try:
            setup_file(_server(request), account, 'x' * 20)  # check the values before the old laptop stops working
        except ValueError as exc:
            return Response({'detail': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        _, raw = fl.create_token(owner, account)
        res = HttpResponse(setup_file(_server(request), account, raw), content_type='application/octet-stream')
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
