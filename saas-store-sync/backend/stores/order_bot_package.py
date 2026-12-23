"""The order bot's files for the one-click laptops: read from its GitHub repo, handed out as a zip by this app.

Laptops talk to this app only, so they need no Git and no GitHub account. The repo can be private: put a read-only
token in ORDER_BOT_GITHUB_TOKEN. The last good copy is kept in the cache, so a short GitHub outage changes nothing.
"""
from __future__ import annotations

import io
import logging
import re
import zipfile

import requests
from django.conf import settings
from django.core.cache import cache

log = logging.getLogger(__name__)

VERSION_KEY = 'order-bot-package:version'
LAST_KEY = 'order-bot-package:last'      # kept long: used when GitHub cannot be reached
ZIP_KEY = 'order-bot-package:zip:{version}'
VERSION_SECONDS = 5 * 60
KEEP_SECONDS = 14 * 24 * 3600
MAX_BYTES = 20 * 1024 * 1024
SKIP_FOLDERS = ('tests/', '.github/')
UNAVAILABLE = 'The bot files could not be read from GitHub right now. Try again in a few minutes.'


class PackageError(Exception):
    pass


def _get(path, accept, timeout):
    repo = getattr(settings, 'ORDER_BOT_GITHUB_REPO', '') or 'NavrozSalim/Order-Bot'
    headers = {'Accept': accept, 'User-Agent': 'order-bot-package'}
    token = getattr(settings, 'ORDER_BOT_GITHUB_TOKEN', '')
    if token:
        headers['Authorization'] = f'Bearer {token}'
    res = requests.get(f'https://api.github.com/repos/{repo}/{path}', headers=headers, timeout=timeout)
    res.raise_for_status()
    return res


def latest_version() -> str:
    version = cache.get(VERSION_KEY)
    if version:
        return version
    branch = getattr(settings, 'ORDER_BOT_GITHUB_BRANCH', '') or 'main'
    try:
        version = _get(f'commits/{branch}', 'application/vnd.github.sha', 15).text.strip().lower()
        if not re.fullmatch(r'[0-9a-f]{40}', version):
            raise ValueError('not a commit id')
    except Exception as exc:
        log.warning('order bot version could not be read from GitHub: %s', type(exc).__name__)
        version = cache.get(LAST_KEY)
        if not version:
            raise PackageError(UNAVAILABLE) from None
    cache.set(VERSION_KEY, version, VERSION_SECONDS)
    return version


def repack(data: bytes, version: str) -> bytes:
    """GitHub's zip without its top folder and without the tests, plus version.txt."""
    out = io.BytesIO()
    names = set()
    with zipfile.ZipFile(io.BytesIO(data)) as src, zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            name = info.filename.partition('/')[2]
            if info.is_dir() or not name or name.startswith(SKIP_FOLDERS):
                continue
            if '..' in name.split('/') or ':' in name or '\\' in name:
                raise PackageError('The bot package has an unsafe file name.')
            dst.writestr(name, src.read(info))
            names.add(name)
        dst.writestr('version.txt', version)
    if 'agent.py' not in names or 'setup/setup.ps1' not in names:
        raise PackageError('The bot on GitHub has no one-click setup yet. Push the Order bot first.')
    return out.getvalue()


def package() -> tuple[str, bytes]:
    """(version, zip bytes)."""
    version = latest_version()
    data = cache.get(ZIP_KEY.format(version=version))
    if data:
        return version, data
    try:
        raw = _get(f'zipball/{version}', 'application/vnd.github+json', 60).content
        if len(raw) > MAX_BYTES:
            raise ValueError('package too large')
        data = repack(raw, version)
    except PackageError:
        raise
    except Exception as exc:
        log.warning('order bot package could not be read from GitHub: %s', type(exc).__name__)
        last = cache.get(LAST_KEY)
        data = cache.get(ZIP_KEY.format(version=last)) if last else None
        if not data:
            raise PackageError(UNAVAILABLE) from None
        return last, data
    cache.set(ZIP_KEY.format(version=version), data, KEEP_SECONDS)
    cache.set(LAST_KEY, version, KEEP_SECONDS)
    return version, data
