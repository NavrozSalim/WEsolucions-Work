"""The one file to double-click on a laptop (fetch laptop, buying laptop, listing laptop).

It only gets the bot from the app and starts its setup window; everything else is in the bot's own ``setup`` folder.
Values are checked before they are put in: no quotes, percent signs or line breaks.
"""
from __future__ import annotations

import re

from django.conf import settings

SETUP_BAT = r'''@echo off
setlocal
title {title}
set "SPH_SERVER={server}"
set "SPH_TOKEN={token}"
{more}set "SPH_ROOT=%USERPROFILE%\{folder}"
echo.
echo  {does}
echo  This takes a few minutes. Keep this window open.
echo.
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue'; [Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12; $root=$env:SPH_ROOT; {before}New-Item -ItemType Directory -Force -Path $root | Out-Null; $zip=Join-Path $root 'bot.zip'; try {{ Invoke-WebRequest -UseBasicParsing -Headers @{{Authorization='Bearer '+$env:SPH_TOKEN}} -Uri ($env:SPH_SERVER+'/api/v1/ingest/{package}/package/') -OutFile $zip }} catch {{ $code=0; if ($_.Exception.Response) {{ $code=[int]$_.Exception.Response.StatusCode }}; if ($code -eq 401 -or $code -eq 403) {{ Write-Host ' This setup file is no longer valid. Download a new one in the app: {where}.' }} else {{ Write-Host (' The bot could not be downloaded: '+$_.Exception.Message) }}; exit 1 }}; Expand-Archive -Force -Path $zip -DestinationPath (Join-Path $root 'app'); Remove-Item $zip"
if errorlevel 1 goto failed
{check}powershell -NoProfile -ExecutionPolicy Bypass -STA -File "%SPH_ROOT%\app\{script}"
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
# Buying laptop: its files are not replaced while its bot runs, it could be buying an order.
BOT_RUNS = (r"if (@(Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -eq (Join-Path $root 'python\python.exe') }}).Count) "
            r"{{ Write-Host ' The order bot is running on this laptop. Wait until it has no order in work and close its window (US order bot). Then double-click this file again.'; exit 1 }}; ")
# Listing laptop: the same, a listing could be half done.
LISTING_RUNS = (r"if (@(Get-CimInstance Win32_Process | Where-Object {{ $_.ExecutablePath -eq (Join-Path $root 'python\python.exe') }}).Count) "
                r"{{ Write-Host ' The listing bot is running on this laptop. Wait until it has no job in work and close its window (Listing bot). Then double-click this file again.'; exit 1 }}; ")
NO_BUYER = r'''if not exist "%SPH_ROOT%\app\setup\buyer.ps1" (
echo  The bot on GitHub has no buying laptop setup yet. Push the Order bot first.
goto failed
)
'''


def _check(server, token, account='x'):
    for value, pattern in ((server, r'https?://[A-Za-z0-9.:-]+'), (account, r'[A-Za-z0-9 ._-]{1,60}'),
                           (token, r'[A-Za-z0-9_-]{20,}')):
        if not re.fullmatch(pattern, value):
            raise ValueError('This account name cannot be used in a setup file: use letters, numbers, spaces and "-".')


def fetch_setup_file(server: str, account: str, token: str, shops=()) -> str:
    """``shops``: the marketplaces of the account's stores in the app ("reverb", "etsy"). Setup asks for no other one."""
    _check(server, token, account)
    more = f'set "SPH_ACCOUNT={account}"\nset "SPH_SHOPS={",".join(s for s in ("reverb", "etsy") if s in shops)}"\n'
    return SETUP_BAT.format(
        title=f'{account} fetch laptop setup', server=server, token=token, more=more,
        folder='SellerPilotFetchBot', does=f'Setting up this laptop to fetch {account} orders.', before='',
        package='order-bot', where='Orders, Fetch laptops', check='', script=r'setup\setup.ps1').replace('\n', '\r\n')


def buying_setup_file(server: str, name: str, token: str) -> str:
    _check(server, token, name)
    return SETUP_BAT.format(
        title=f'{name} buying laptop setup', server=server, token=token, more='', folder='SellerPilotOrderBot',
        does=f'Setting up the {name} buying laptop. It buys US orders.', before=BOT_RUNS.format(),
        package='order-bot', where='Orders, Buying laptops', check=NO_BUYER, script=r'setup\buyer.ps1').replace('\n', '\r\n')


def listing_setup_file(server: str, account: str, token: str) -> str:
    _check(server, token, account)
    return SETUP_BAT.format(
        title=f'{account} listing laptop setup', server=server, token=token, more=f'set "SPH_ACCOUNT={account}"\n',
        folder='SellerPilotListingBot', does=f'Setting up this laptop to run the {account} listing jobs.',
        before=LISTING_RUNS.format(account=account), package='listing-bot', where='Auto Bot, Laptops', check='',
        script=r'runner\setup\listing.ps1').replace('\n', '\r\n')


def app_address(request) -> str:
    """The address of this app that the laptop calls."""
    url = (getattr(settings, 'FRONTEND_URL', '') or '').strip().rstrip('/')
    if not url or 'localhost' in url or '127.0.0.1' in url:
        url = request.build_absolute_uri('/').rstrip('/')
    return url
