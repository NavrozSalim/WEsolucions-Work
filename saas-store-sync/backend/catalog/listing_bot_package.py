"""The listing bots for the one-click listing laptops: three GitHub repos in one zip (see order_bot_package).

    runner/   Listing Runner: asks this app for jobs, setup and updates
    reverb/   Reverb listing bot
    etsy/     Etsy listing bot

The version is the first 7 characters of each repo's newest commit, in that order: a push to any of them is an update.
Store settings kept in the repos (stores.json) are left out: a listing laptop gets its own from setup.
"""
from __future__ import annotations

import io
import logging
import zipfile

from django.conf import settings
from django.core.cache import cache

from stores import order_bot_package as github
from stores.order_bot_package import KEEP_SECONDS, UNAVAILABLE, VERSION_SECONDS, PackageError

log = logging.getLogger(__name__)

REPOS = {
    'runner': 'NavrozSalim/Listing-Runner',
    'reverb': 'NavrozSalim/Selimum-Reverb-Listing-Automation',
    'etsy': 'NavrozSalim/Selimum-Etsy-Listing-Automation',
}
BRANCH = 'main'
VERSION_KEY = 'listing-bot-package:version'
LAST_KEY = 'listing-bot-package:last'      # kept long: used when GitHub cannot be reached
ZIP_KEY = 'listing-bot-package:zip:{version}'
MAX_BYTES = 20 * 1024 * 1024
SKIP_FOLDERS = ('tests/', '.github/', 'config/')
SKIP_FILES = ('stores.json', 'ingest.env.example')
NEEDED = ('runner/poller.py', 'runner/setup/listing.ps1', 'reverb/shared/reverb_edit.py', 'etsy/etsy_edit.py')


def _repo(folder: str) -> tuple[str, str, str]:
    return REPOS[folder], BRANCH, getattr(settings, 'ORDER_BOT_GITHUB_TOKEN', '')


def _commits() -> dict[str, str]:
    return {folder: github.read_version(_repo(folder)) for folder in REPOS}


def _short(commits: dict[str, str]) -> str:
    return '-'.join(commits[folder][:7] for folder in REPOS)


def latest() -> tuple[str, dict[str, str]]:
    """(version, {folder: commit})."""
    found = cache.get(VERSION_KEY)
    if found:
        return found
    try:
        commits = _commits()
        found = (_short(commits), commits)
    except Exception as exc:
        log.warning('listing bot version could not be read from GitHub: %s: %s', type(exc).__name__, exc)
        found = cache.get(LAST_KEY)
        if not found:
            raise PackageError(UNAVAILABLE) from None
    cache.set(VERSION_KEY, found, VERSION_SECONDS)
    return found


def build(zips: dict[str, bytes], version: str) -> bytes:
    """One zip of the three repos, each in its own folder, plus version.txt."""
    out = io.BytesIO()
    names = set()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as dst:
        for folder, data in zips.items():
            with zipfile.ZipFile(io.BytesIO(data)) as src:
                for info in src.infolist():
                    name = info.filename.partition('/')[2]
                    if info.is_dir() or not name or name.startswith(SKIP_FOLDERS) or name in SKIP_FILES:
                        continue
                    if '..' in name.split('/') or ':' in name or '\\' in name:
                        raise PackageError('The bot package has an unsafe file name.')
                    dst.writestr(f'{folder}/{name}', src.read(info))
                    names.add(f'{folder}/{name}')
        dst.writestr('version.txt', version)
    if any(name not in names for name in NEEDED):
        raise PackageError('The listing bots on GitHub have no one-click setup yet. Push them first.')
    return out.getvalue()


def package() -> tuple[str, bytes]:
    """(version, zip bytes)."""
    version, commits = latest()
    data = cache.get(ZIP_KEY.format(version=version))
    if data:
        return version, data
    try:
        zips = {folder: github.read_zip(commits[folder], _repo(folder)) for folder in REPOS}
        if sum(len(z) for z in zips.values()) > MAX_BYTES:
            raise ValueError('package too large')
        data = build(zips, version)
    except PackageError:
        raise
    except Exception as exc:
        log.warning('listing bot package could not be read from GitHub: %s: %s', type(exc).__name__, exc)
        last = cache.get(LAST_KEY)
        data = cache.get(ZIP_KEY.format(version=last[0])) if last else None
        if not data:
            raise PackageError(UNAVAILABLE) from None
        return last[0], data
    cache.set(ZIP_KEY.format(version=version), data, KEEP_SECONDS)
    cache.set(LAST_KEY, (version, commits), KEEP_SECONDS)
    return version, data
