"""Fetch laptops: one laptop per account (WMS, ZAK, ...) that only downloads that account's orders file.

A fetch laptop is an ``IngestToken`` with the scopes ``order-bot`` and ``order-fetch``. Its ``stores`` lists the
store names it fetches for: the account's Reverb store (WMS) and its Etsy store (WMS-ETSY). Names, not ids, so a
store added later under the agreed name works without setting the laptop up again.

* A fetch laptop only gets Fetch jobs of its own stores. It never buys and never sees a purchase file.
* The other order bot laptops never get a Fetch of these marketplaces: they are not signed in to those shops.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta

from django.utils import timezone

FETCH_SCOPE = 'order-fetch'
# Fetched by the account's own laptop. Etsy joins when the bot can read its orders page.
FETCH_LAPTOP_MARKETPLACES = ('reverb',)
# Stores that belong to one account: the Reverb store and the Etsy store with this ending.
ACCOUNT_MARKETPLACES = ('reverb', 'etsy')
ETSY_ENDING = '-ETSY'


def norm_name(name) -> str:
    return ' '.join(str(name or '').split()).upper()


def account_name(store_name) -> str:
    """'WMS-ETSY' and 'WMS' are both the account WMS."""
    name = norm_name(store_name)
    return re.sub(r'[\s_-]*ETSY$', '', name).strip() or name


def account_stores(account) -> list[str]:
    name = account_name(account)
    return [name, name + ETSY_ENDING]


def marketplace_code(store) -> str:
    return str(getattr(store.marketplace, 'code', '') or '').strip().lower()


def is_fetch_laptop(token) -> bool:
    return FETCH_SCOPE in (token.scopes or [])


def laptop_stores(token) -> list[str]:
    return [norm_name(s) for s in (token.stores or []) if norm_name(s)]


def fetches_for(token, store) -> bool:
    """True when this fetch laptop belongs to the store's owner and lists the store."""
    return bool(token.created_by_id) and token.created_by_id == store.user_id \
        and norm_name(store.name) in laptop_stores(token)


def fetch_tokens(owner_ids):
    from catalog.models import IngestToken

    tokens = IngestToken.objects.filter(is_active=True, created_by_id__in=list(owner_ids)).order_by('label')
    return [t for t in tokens if is_fetch_laptop(t)]


def laptop_for(store):
    """The active fetch laptop of this store, or None."""
    return next((t for t in fetch_tokens([store.user_id]) if fetches_for(t, store)), None)


def last_poll(token) -> dict:
    poll = (token.last_poll or {}).get('order') if isinstance(token.last_poll, dict) else None
    return poll if isinstance(poll, dict) else {}


def last_seen(token):
    """When the bot on this laptop was last heard from, also during a fetch (None: setup was not finished yet)."""
    from .auto_order_bot import agent_seen

    return agent_seen(token, 'order')


def is_online(token) -> bool:
    from .auto_order_bot import ONLINE_SECONDS

    seen = last_seen(token)
    return bool(seen and timezone.now() - seen <= timedelta(seconds=ONLINE_SECONDS))


def status_for(store) -> dict | None:
    """Orders page: the store's fetch laptop. None for a store that is not fetched by one."""
    if marketplace_code(store) not in FETCH_LAPTOP_MARKETPLACES:
        return None
    token = laptop_for(store)
    if token is None:
        return {'set_up': False, 'online': False, 'label': '', 'seen_at': None}
    seen = last_seen(token)
    return {'set_up': True, 'online': is_online(token), 'label': token.label,
            'seen_at': seen.isoformat() if seen else None}


def create_token(owner_id, account):
    """A new token for the account's fetch laptop; an earlier one stops working. Returns (token, plaintext)."""
    from catalog.models import IngestToken

    stores = account_stores(account)
    for old in fetch_tokens([owner_id]):
        if set(laptop_stores(old)) & set(stores):
            old.is_active = False
            old.save(update_fields=['is_active'])
    raw = secrets.token_urlsafe(48)
    token = IngestToken.objects.create(
        label=f'{account_name(account)} fetch laptop', token_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest(),
        token_prefix=raw[:8], scopes=['order-bot', FETCH_SCOPE], created_by_id=owner_id, stores=stores,
    )
    return token, raw


def end_lost_fetches(token) -> int:
    """The bot does one job at a time, so when this laptop asks for a new job, a fetch it still has 'running' was
    cut off (laptop restarted, window closed). End it, so Fetch can be clicked again."""
    from .models import AutoOrderRun

    lost = [
        run for run in AutoOrderRun.objects.select_related('store').filter(
            kind=AutoOrderRun.Kind.FETCH_ORDERS, status=AutoOrderRun.Status.RUNNING, laptop=token.label,
            store__user_id=token.created_by_id)
        if fetches_for(token, run.store)
    ]
    for run in lost:
        run.status = AutoOrderRun.Status.FAILED
        run.finished_at = timezone.now()
        run.attention = ''
        run.stdout = (run.stdout or '') + '\nThe laptop restarted during this fetch. Click Fetch again.'
        run.save(update_fields=['status', 'finished_at', 'attention', 'stdout'])
    return len(lost)
