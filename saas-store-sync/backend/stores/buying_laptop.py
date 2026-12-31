"""One-click buying laptops: each buys the US orders of its own stores, set up with one file (Orders, Buying laptops).

A laptop is an ``IngestToken`` with the scopes ``order-bot`` and ``order-buy``. Its ``stores`` are the names of the
stores it was given; an order goes only to the laptop of its store. A laptop without a list (the first one, from before
there could be several) buys for every US store that no other laptop was given.

The app tells a laptop which stores and purchase accounts it has; the last 4 digits of each store's card are typed on
the laptop and stay there. It also reads the tracking of the orders it bought, in the same browser, when no order waits
to be bought. Laptops set up by hand (AU, and the US one before this) keep their plain ``order-bot`` token
and work as before, except that they get no order of a store that was given to a buying laptop.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .fetch_laptops import laptop_stores, norm_name
from .models import AutoOrderRun, Store

BUY_SCOPE = 'order-buy'
REGION = 'USA'
LABEL_ENDING = ' buying laptop'
FIRST_NAME = 'US'
SHOP_NAMES = {'amazon': 'Amazon', 'ebay': 'eBay'}     # in the name of a purchase account the setup makes
# The jobs of an order. Fetch jobs have their own rules, and so do the tracking jobs of AU stores (Tracking Bot).
ORDER_KINDS = (AutoOrderRun.Kind.RUN, AutoOrderRun.Kind.PURCHASE, AutoOrderRun.Kind.LOOKUP_ORDER,
               AutoOrderRun.Kind.READ_PRODUCT)
WORKING_MINUTES = 10      # a job the laptop reported on this recently is really in work
OTHERS_SEEN = timedelta(days=2)


def is_buying_laptop(token) -> bool:
    return BUY_SCOPE in (token.scopes or [])


def laptop_name(token) -> str:
    """'AMH' of the 'AMH buying laptop'."""
    return token.label.removesuffix(LABEL_ENDING)


def given_to(token, store) -> bool:
    return is_buying_laptop(token) and store.region == REGION and token.created_by_id == store.user_id \
        and norm_name(store.name) in laptop_stores(token)


def buyers_for(store, found) -> list:
    """The laptops among the tokens ``found`` that get this store's orders: only the one the store was given to, else
    every laptop without a list of stores."""
    return [t for t in found if given_to(t, store)] or \
        [t for t in found if not (is_buying_laptop(t) and laptop_stores(t))]


def given_store_ids(found) -> list:
    """Ids of the US stores that were given to one of these laptops."""
    names = {(t.created_by_id, name) for t in found if is_buying_laptop(t) for name in laptop_stores(t)}
    if not names:
        return []
    rows = Store.objects.filter(region=REGION, user_id__in={owner for owner, _ in names}).values_list('id', 'user_id', 'name')
    return [pk for pk, owner, name in rows if (owner, norm_name(name)) in names]


def own_jobs(runs, token):
    """Out of these jobs, the ones this laptop may take. ``token``: any order bot laptop except a fetch laptop."""
    if not is_buying_laptop(token):     # tracking is read where the purchase account is signed in, not by the AU Tracking Bot
        runs = runs.exclude(kind=AutoOrderRun.Kind.TRACKING, store__region=REGION)
    elif laptop_stores(token):
        return runs.filter(store_id__in=given_store_ids([token]))
    return runs.exclude(kind__in=(*ORDER_KINDS, AutoOrderRun.Kind.TRACKING),
                        store_id__in=given_store_ids(tokens(token.created_by_id)))


def tracking_readers(store, found) -> list:
    """The laptops among ``found`` that read the tracking of this US store: the ones that buy for it."""
    return [t for t in buyers_for(store, found) if is_buying_laptop(t)]


def buying_stores(owner_id) -> list:
    """The owner's US stores with an Auto buying vendor."""
    return [s for s in Store.objects.filter(user_id=owner_id, region=REGION, orphaned_at__isnull=True)
            .select_related('user', 'marketplace').order_by('name') if s.is_auto_purchase]


def stores_of(token) -> list:
    """The stores this laptop buys for."""
    found = tokens(token.created_by_id)
    return [s for s in buying_stores(token.created_by_id) if any(t.pk == token.pk for t in buyers_for(s, found))]


def purchase_accounts(stores) -> tuple[list[dict], list[dict]]:
    """(accounts these stores buy with, [{store, vendor, choose}] without an account). The account is chosen the same
    way as when an order is bought. ``choose``: there are several, and the store does not say which one."""
    from listings.auto_purchase_jobs import owner_accounts, purchase_account_for

    from .auto_buy import auto_buy_vendor_codes

    labels = dict(Store.AUTO_BUY_VENDOR_CHOICES)
    accounts, missing = {}, []
    for store in stores:
        for vendor in auto_buy_vendor_codes(store):
            if vendor not in Store.AUTO_BUY_VENDORS_BY_REGION[REGION]:
                continue
            account = purchase_account_for(store, vendor)
            if account is None:
                missing.append({'store': store.name, 'vendor': labels.get(vendor, vendor),
                                'choose': owner_accounts(store, vendor).exists()})
                continue
            row = accounts.setdefault(account.id, {
                'name': account.name, 'vendor': account.vendor, 'email': account.email, 'stores': []})
            row['stores'].append(store.name)
    return list(accounts.values()), missing


def _us_vendors(store) -> list[str]:
    from .auto_buy import auto_buy_vendor_codes

    return [v for v in auto_buy_vendor_codes(store) if v in Store.AUTO_BUY_VENDORS_BY_REGION[REGION]]


def setup_info(token) -> dict:
    """What the setup of this laptop asks for. ``also_on``: the other laptop that buys with the same account.
    ``needs``: every store with every shop it buys from, and the account it has for it now ('' for none)."""
    from listings.auto_purchase_jobs import purchase_account_for

    others = {}
    for t in tokens(token.created_by_id):
        if t.pk != token.pk:
            for account in purchase_accounts(stores_of(t))[0]:
                others.setdefault((account['vendor'], account['name']), laptop_name(t))
    stores = stores_of(token)
    accounts, _ = purchase_accounts(stores)
    needs = []
    for store in stores:
        for vendor in _us_vendors(store):
            account = purchase_account_for(store, vendor)
            needs.append({'store': store.name, 'vendor': vendor, 'account': account.name if account else ''})
    return {'name': laptop_name(token), 'stores': [s.name for s in stores], 'needs': needs,
            'accounts': [{**a, 'also_on': others.get((a['vendor'], a['name']), '')} for a in accounts]}


def give_accounts(token, logins) -> None:
    """The setup of this laptop says which of its stores buy with one login: [{'vendor', 'stores': [names]}].

    Each login gets a purchase account that no other store uses: the one its stores have when only they have it, else a
    new one named after the first store ('AMH Amazon'). A store that had no account chosen because there was only one
    keeps that one: with a second account in the app nothing would be bought for it any more.
    """
    from listings.auto_purchase_jobs import purchase_account_for

    from .auto_buy import auto_buy_entries, set_auto_buy_entries
    from .models import PurchaseAccount

    owner = token.created_by_id
    mine = {norm_name(s.name): s for s in stores_of(token)}
    groups, seen = [], set()
    for login in logins if isinstance(logins, list) else []:
        vendor = login.get('vendor') if isinstance(login, dict) else None
        names = login.get('stores') if isinstance(login, dict) else None
        stores = [mine.get(norm_name(str(n))) for n in names] if isinstance(names, list) else []
        if not stores or any(s is None or vendor not in _us_vendors(s) or (s.pk, vendor) in seen for s in stores):
            raise LaptopError('The stores of this laptop have changed in the app. Start the setup again.')
        seen |= {(s.pk, vendor) for s in stores}
        groups.append((vendor, stores))

    everyone = list(Store.objects.filter(user_id=owner, region=REGION).select_related('user').order_by('name'))
    now = {(s.pk, v): purchase_account_for(s, v) for s in everyone for v in _us_vendors(s)}
    new, taken, made = {}, set(), set()
    with transaction.atomic():
        for vendor, stores in groups:
            ids = {s.pk for s in stores}

            def only_theirs(account, moving=frozenset()):   # moving: stores that get another account below
                return account.pk not in taken and all(
                    pk in ids or (pk, v) in moving for (pk, v), a in now.items() if a and a.pk == account.pk)
            account = next((a for a in (now[s.pk, vendor] for s in stores) if a and only_theirs(a)), None)
            if account is None:
                wanted = f"{re.sub(r'-ETSY$', '', stores[0].name, flags=re.IGNORECASE)} {SHOP_NAMES[vendor]}"[:90]
                name, n = wanted, 1
                while True:
                    found = PurchaseAccount.objects.filter(user_id=owner, name__iexact=name).first()
                    if found is None:
                        account = PurchaseAccount.objects.create(user_id=owner, vendor=vendor, region=REGION, name=name,
                                                                 chrome_profile=name)
                        made.add(vendor)
                    elif found.vendor == vendor and found.region == REGION and only_theirs(found, seen):
                        account = found
                    if account is not None:
                        break
                    n += 1
                    name = f'{wanted} {n}'
            taken.add(account.pk)
            for s in stores:
                new[s.pk, vendor] = account
        for s in everyone:
            entries = auto_buy_entries(s)
            chosen = [(v, new.get((s.pk, v)) or a or (now.get((s.pk, v)) if v in made else None)) for v, a in entries]
            if [a and a.pk for _, a in chosen] != [a and a.pk for _, a in entries]:
                set_auto_buy_entries(s, chosen)


def tokens(owner_id=None) -> list:
    """The active buying laptops of this owner (None: of everybody), the one without a list of stores first."""
    from catalog.models import IngestToken

    found = IngestToken.objects.filter(is_active=True).order_by('label', '-created_at')
    if owner_id:
        found = found.filter(created_by_id=owner_id)
    return sorted((t for t in found if is_buying_laptop(t)), key=lambda t: bool(laptop_stores(t)))


def working_on(token) -> AutoOrderRun | None:
    """The job this laptop works on right now. Its result would be lost if the token stopped working now."""
    since = timezone.now() - timedelta(minutes=WORKING_MINUTES)
    return AutoOrderRun.objects.filter(
        status=AutoOrderRun.Status.RUNNING, laptop=token.label, last_seen_at__gte=since,
        store__user_id=token.created_by_id, store__region=REGION,
    ).exclude(kind__in=(AutoOrderRun.Kind.FETCH_ORDERS, AutoOrderRun.Kind.TRACKING, AutoOrderRun.Kind.UPLOAD_TRACKING),
              ).select_related('store').first()


class LaptopError(ValueError):
    """What the person has to change, in plain words."""


def _give(owner_id, names, laptop=None) -> tuple[list, list]:
    """(the names as the stores have them, the other laptops that lose one of them, not saved yet)."""
    wanted = {norm_name(n) for n in names or []}
    stores = [s.name for s in buying_stores(owner_id) if norm_name(s.name) in wanted]
    if not stores or len(stores) != len(wanted):
        raise LaptopError('Choose the stores this laptop buys for.')
    others = []
    for other in tokens(owner_id):
        if (laptop is not None and other.pk == laptop.pk) or not wanted & set(laptop_stores(other)):
            continue
        other.stores = [n for n in other.stores if norm_name(n) not in wanted]
        if not other.stores:  # an empty list would mean: every store that is left
            raise LaptopError(f'The {other.label} would have no store left. Remove that laptop first, or give it '
                              'another store.')
        others.append(other)
    return stores, others


def set_stores(token, names) -> None:
    """Give the laptop these stores. The laptop that had one of them loses it."""
    token.stores, others = _give(token.created_by_id, names, token)
    with transaction.atomic():
        for t in (*others, token):
            t.save(update_fields=['stores'])


def _new_token(owner_id, label, stores):
    from catalog.models import IngestToken

    raw = secrets.token_urlsafe(48)
    IngestToken.objects.create(
        label=label, token_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest(), token_prefix=raw[:8],
        scopes=['order-bot', BUY_SCOPE], created_by_id=owner_id, stores=stores)
    return raw


def clean_name(name) -> str:
    """'AMH' for ' AMH buying laptop '."""
    name = ' '.join(str(name or '').split())
    return re.sub(r'\s*buying laptop$', '', name, flags=re.IGNORECASE)


def add_laptop(owner_id, name, stores) -> str:
    """One more buying laptop. Returns its token in plain text; every other laptop keeps working."""
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9 _-]{0,39}', name):
        raise LaptopError('Give the laptop a name of at most 40 letters, numbers and spaces, for example AMH.')
    # A job is remembered with the label of its laptop, so no two laptops may have the same one.
    if any(laptop_name(t).lower() == name.lower() for t in tokens(owner_id)):
        raise LaptopError(f'There is already a laptop with the name {name}. Choose another name.')
    stores, others = _give(owner_id, stores)
    with transaction.atomic():
        for other in others:
            other.save(update_fields=['stores'])
        return _new_token(owner_id, name + LABEL_ENDING, stores)


def new_setup(token) -> str:
    """A new token for the same laptop (or the one that takes its place); the earlier one stops working."""
    with transaction.atomic():
        remove(token)
        return _new_token(token.created_by_id, token.label, token.stores)


def remove(token) -> None:
    token.is_active = False
    token.save(update_fields=['is_active'])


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


def _laptop(token, stores, accounts) -> dict:
    from .auto_order_bot import ONLINE_SECONDS, agent_seen
    from .fetch_laptops import last_poll

    seen, poll, run = agent_seen(token, 'order'), last_poll(token), working_on(token)
    # None until the laptop has told which of its stores have a card.
    cards = {norm_name(n) for n in str(poll.get('cards') or '').split(',') if n.strip()} if seen and poll else None
    return {
        'id': str(token.id), 'name': laptop_name(token), 'label': token.label,
        'seen_at': seen.isoformat() if seen else None,
        'online': bool(seen and timezone.now() - seen <= timedelta(seconds=ONLINE_SECONDS)),
        'version': str(poll.get('version') or '')[:7], 'busy_store': run.store.name if run else '',
        'takes_the_rest': not laptop_stores(token), 'accounts': accounts,
        'stores': [{'name': s.name, 'has_card': None if cards is None else norm_name(s.name) in cards} for s in stores],
    }


def status(owner_id) -> dict:
    """Everything the Buying laptops window shows."""
    found, stores = tokens(owner_id), buying_stores(owner_id)
    of_laptop = {t.pk: [] for t in found}
    left = []
    for store in stores:
        token = next(iter(buyers_for(store, found)), None)
        (left if token is None else of_laptop[token.pk]).append(store)
    laptops, on = [], {}
    for token in found:
        accounts, _ = purchase_accounts(of_laptop[token.pk])
        laptops.append(_laptop(token, of_laptop[token.pk], accounts))
        for account in accounts:
            on.setdefault(account['name'], []).append(laptop_name(token))
    return {
        'laptops': laptops, 'stores': [s.name for s in stores], 'no_laptop': [s.name for s in left],
        'missing_accounts': purchase_accounts(stores)[1], 'others': other_buyers(owner_id),
        # The shop would see one account at two places at the same time.
        'shared_accounts': [{'name': name, 'laptops': names} for name, names in on.items() if len(names) > 1],
    }
