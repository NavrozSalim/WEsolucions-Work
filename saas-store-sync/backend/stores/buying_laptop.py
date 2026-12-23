"""The one-click buying laptop: buys the US orders of one owner's stores, set up with one file (Orders, Buying laptop).

It is an ``IngestToken`` with the scopes ``order-bot`` and ``order-buy``. The app tells it which stores and purchase
accounts there are; the last 4 digits of each store's card are typed on the laptop and stay there. Laptops set up by
hand (AU, and the US one before this) keep their plain ``order-bot`` token and work as before.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from .models import AutoOrderRun, Store

BUY_SCOPE = 'order-buy'
REGION = 'USA'
LABEL = 'US buying laptop'
WORKING_MINUTES = 10      # a job the laptop reported on this recently is really in work
OTHERS_SEEN = timedelta(days=2)


def is_buying_laptop(token) -> bool:
    return BUY_SCOPE in (token.scopes or [])


def buying_stores(owner_id) -> list:
    """The owner's US stores with an Auto buying vendor."""
    return [s for s in Store.objects.filter(user_id=owner_id, region=REGION, orphaned_at__isnull=True)
            .select_related('user', 'marketplace').order_by('name') if s.is_auto_purchase]


def purchase_accounts(stores) -> tuple[list[dict], list[dict]]:
    """(accounts these stores buy with, [{store, vendor}] without an account). The account is chosen the same way as
    when an order is bought."""
    from listings.auto_purchase_jobs import purchase_account_for

    from .auto_buy import auto_buy_vendor_codes

    labels = dict(Store.AUTO_BUY_VENDOR_CHOICES)
    accounts, missing = {}, []
    for store in stores:
        for vendor in auto_buy_vendor_codes(store):
            if vendor not in Store.AUTO_BUY_VENDORS_BY_REGION[REGION]:
                continue
            account = purchase_account_for(store, vendor)
            if account is None:
                missing.append({'store': store.name, 'vendor': labels.get(vendor, vendor)})
                continue
            row = accounts.setdefault(account.id, {
                'name': account.name, 'vendor': account.vendor, 'email': account.email, 'stores': []})
            row['stores'].append(store.name)
    return list(accounts.values()), missing


def tokens(owner_id) -> list:
    from catalog.models import IngestToken

    return [t for t in IngestToken.objects.filter(is_active=True, created_by_id=owner_id).order_by('-created_at')
            if is_buying_laptop(t)]


def working_on(token) -> AutoOrderRun | None:
    """The job this laptop works on right now. Its result would be lost if the token stopped working now."""
    since = timezone.now() - timedelta(minutes=WORKING_MINUTES)
    return AutoOrderRun.objects.filter(
        status=AutoOrderRun.Status.RUNNING, laptop=token.label, last_seen_at__gte=since,
        store__user_id=token.created_by_id, store__region=REGION,
    ).exclude(kind__in=(AutoOrderRun.Kind.FETCH_ORDERS, AutoOrderRun.Kind.TRACKING, AutoOrderRun.Kind.UPLOAD_TRACKING),
              ).select_related('store').first()


def create_token(owner_id):
    """A new token for the owner's buying laptop; the earlier one stops working. Returns (token, plaintext)."""
    from catalog.models import IngestToken

    for old in tokens(owner_id):
        old.is_active = False
        old.save(update_fields=['is_active'])
    raw = secrets.token_urlsafe(48)
    token = IngestToken.objects.create(
        label=LABEL, token_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest(), token_prefix=raw[:8],
        scopes=['order-bot', BUY_SCOPE], created_by_id=owner_id)
    return token, raw


def other_buyers(owner_id) -> list[dict]:
    """Laptops set up by hand that also took US orders lately: two bots would share the orders."""
    from catalog.models import IngestToken

    from .auto_order_bot import LAPTOP_SCOPE, ONLINE_SECONDS, agent_seen
    from .fetch_laptops import is_fetch_laptop

    now, out = timezone.now(), []
    for t in IngestToken.objects.filter(is_active=True).order_by('label'):
        if LAPTOP_SCOPE not in (t.scopes or []) or is_fetch_laptop(t) or is_buying_laptop(t) \
                or t.created_by_id not in (None, owner_id):
            continue
        seen = agent_seen(t, 'order', REGION)
        if seen and now - seen <= OTHERS_SEEN:
            out.append({'label': t.label, 'online': now - seen <= timedelta(seconds=ONLINE_SECONDS),
                        'seen_at': seen.isoformat()})
    return out


def status(owner_id) -> dict:
    """Everything the Buying laptop window shows."""
    from .auto_order_bot import ONLINE_SECONDS, agent_seen

    stores = buying_stores(owner_id)
    accounts, missing = purchase_accounts(stores)
    token = next(iter(tokens(owner_id)), None)
    laptop, cards = None, None
    if token is not None:
        seen = agent_seen(token, 'order')
        poll = token.last_poll.get('order') if isinstance(token.last_poll, dict) else None
        if seen and isinstance(poll, dict):
            cards = {_key(n) for n in str(poll.get('cards') or '').split(',') if n.strip()}
        run = working_on(token)
        laptop = {
            'id': str(token.id), 'label': token.label, 'seen_at': seen.isoformat() if seen else None,
            'online': bool(seen and timezone.now() - seen <= timedelta(seconds=ONLINE_SECONDS)),
            'version': str((poll or {}).get('version') or '')[:7], 'busy_store': run.store.name if run else '',
        }
    return {
        'laptop': laptop, 'accounts': accounts, 'missing_accounts': missing, 'others': other_buyers(owner_id),
        # has_card: null until the laptop has told which stores have one.
        'stores': [{'name': s.name, 'has_card': None if cards is None else _key(s.name) in cards} for s in stores],
    }


def _key(name) -> str:
    return ' '.join(str(name or '').split()).lower()
