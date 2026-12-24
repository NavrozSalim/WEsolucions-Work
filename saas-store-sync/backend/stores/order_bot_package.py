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
VERSION_SECONDS = 60     # one-click laptops look every minute: GitHub is asked once a minute for all of them
KEEP_SECONDS = 14 * 24 * 3600
MAX_BYTES = 20 * 1024 * 1024
SKIP_FOLDERS = ('tests/', '.github/')
UNAVAILABLE = 'The bot files could not be read from GitHub right now. Try again in a few minutes.'


class PackageError(Exception):
    pass


def _get(url, timeout, **headers):
    res = requests.get(url, headers={'User-Agent': 'order-bot-package', **headers}, timeout=timeout)
    if res.status_code >= 400:
        raise ValueError(f'GitHub answered {res.status_code}: {" ".join(res.text[:200].split())}')
    return res


def _repo() -> tuple[str, str, str]:
    return (getattr(settings, 'ORDER_BOT_GITHUB_REPO', '') or 'NavrozSalim/Order-Bot',
            getattr(settings, 'ORDER_BOT_GITHUB_BRANCH', '') or 'main',
            getattr(settings, 'ORDER_BOT_GITHUB_TOKEN', ''))


def read_version(source=None) -> str:
    """The newest commit of the branch. A public repo is read the way ``git pull`` does: GitHub throttles its API
    for callers without a token (429). A private repo is read through the API with the token.
    ``source`` is (repo, branch, token); the order bot's when left out."""
    repo, branch, token = source or _repo()
    if token:
        version = _get(f'https://api.github.com/repos/{repo}/commits/{branch}', 15,
                       Accept='application/vnd.github.sha', Authorization=f'Bearer {token}').text.strip().lower()
    else:
        refs = _get(f'https://github.com/{repo}.git/info/refs?service=git-upload-pack', 15).text
        found = re.search(rf'([0-9a-f]{{40}}) refs/heads/{re.escape(branch)}$', refs, re.M)
        version = found[1] if found else ''
    if not re.fullmatch(r'[0-9a-f]{40}', version):
        raise ValueError(f'no commit id for the branch {branch}')
    return version


def read_zip(version, source=None) -> bytes:
    repo, _, token = source or _repo()
    if token:
        return _get(f'https://api.github.com/repos/{repo}/zipball/{version}', 60,
                    Accept='application/vnd.github+json', Authorization=f'Bearer {token}').content
    return _get(f'https://codeload.github.com/{repo}/zip/{version}', 60).content


def latest_version() -> str:
    version = cache.get(VERSION_KEY)
    if version:
        return version
    try:
        version = read_version()
    except Exception as exc:
        log.warning('order bot version could not be read from GitHub: %s: %s', type(exc).__name__, exc)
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
        raw = read_zip(version)
        if len(raw) > MAX_BYTES:
            raise ValueError('package too large')
        data = repack(raw, version)
    except PackageError:
        raise
    except Exception as exc:
        log.warning('order bot package could not be read from GitHub: %s: %s', type(exc).__name__, exc)
        last = cache.get(LAST_KEY)
        data = cache.get(ZIP_KEY.format(version=last)) if last else None
        if not data:
            raise PackageError(UNAVAILABLE) from None
        return last, data
    cache.set(ZIP_KEY.format(version=version), data, KEEP_SECONDS)
    cache.set(LAST_KEY, version, KEEP_SECONDS)
    return version, data
