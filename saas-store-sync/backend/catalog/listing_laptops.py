"""Listing laptops: the laptop of an account (AMH, WMS, ...) that runs the Reverb and Etsy listing bots for it.

Set up with one file (Auto Bot page, Download setup). It is an ``IngestToken`` with the scopes ``reverb``, ``etsy``
and ``listing-laptop``; its ``stores`` holds the one account. AMH and AMH-ETSY are the same account.

* It runs the jobs of its owner's team, for its own account only.
* One laptop can be set up for several accounts. It then has one token for each, does one job at a time and the accounts
  take turns. With every poll it tells which accounts it has (``same_laptop``), only so the page can say so.
* Once it has asked for work, the account's jobs go to it and no longer to a laptop set up by hand.
* A laptop can be signed in to one marketplace only. It then gets no jobs of the other one.
* Laptops set up by hand (no ``listing-laptop`` scope) keep working for every other store.
"""
from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from stores.fetch_laptops import ETSY_ENDING, account_name
from users.org_scope import organization_user_ids

from .excel_jobs import EXCEL_JOB_VENDORS
from .models import HebScrapeJob, IngestToken

LISTING_SCOPE = 'listing-laptop'
# The accounts in the Store list. A file with another store name still runs through "All stores in the file".
LISTING_ACCOUNTS = ('MMS', 'AMH', 'TSS', 'ZAK', 'WMS', 'INHA', 'SSL', 'IQ', 'ZYCOM')
ONLINE = timedelta(minutes=2)
WORKING = timedelta(minutes=10)     # a laptop with a job that was heard from this recently really works on it
POLL_KEPT = timedelta(minutes=1)    # last_poll is not written on every poll

RESTARTED = ('The laptop restarted during this job. Check in the shop which rows are done before you send the file '
             'again.')


def store_label(vendor: str, store: str) -> str:
    """The name people use: AMH on Reverb, AMH-ETSY on Etsy."""
    return f'{store}{ETSY_ENDING}' if store and vendor == 'etsy' else store


def is_listing_laptop(token) -> bool:
    return LISTING_SCOPE in (token.scopes or [])


def account_of(token) -> str:
    return account_name((token.stores or [''])[0])


def team_ids(user) -> list:
    return organization_user_ids(user) if user is not None else []


def tokens(owner_ids=None) -> list[IngestToken]:
    found = IngestToken.objects.filter(is_active=True, created_by__isnull=False).select_related('created_by')
    if owner_ids is not None:
        found = found.filter(created_by_id__in=list(owner_ids))
    return [t for t in found.order_by('label') if is_listing_laptop(t)]


# --- which laptop gets which job ---------------------------------------------------------------------

def last_poll(token) -> dict:
    poll = (token.last_poll or {}).get('listing') if isinstance(token.last_poll, dict) else None
    return poll if isinstance(poll, dict) else {}


def note_poll(token, version: str, shops: str = '', accounts: str = '') -> None:
    """Remember that this laptop asks for work, with which bot version, which marketplaces it is signed in to, and all
    accounts it runs when it has several."""
    if not is_listing_laptop(token):
        return
    now, poll = timezone.now(), last_poll(token)
    new = {'version': version[:60], 'shops': [v for v in EXCEL_JOB_VENDORS if v in shops.lower().split(',')],
           'accounts': [name for name in LISTING_ACCOUNTS if name in accounts.upper().split(',')]}
    if {key: poll.get(key) for key in new} == new and poll.get('at', '') > (now - POLL_KEPT).isoformat():
        return
    token.last_poll = {**(token.last_poll or {}), 'listing': {'at': now.isoformat(), **new}}
    token.save(update_fields=['last_poll'])


def is_started(token) -> bool:
    """Setup is finished: the bot has asked for work at least once."""
    return bool(last_poll(token))


def missing_shops(token) -> list[str]:
    """Marketplaces nobody signed in to on this laptop yet. Empty when the bot did not tell."""
    shops = last_poll(token).get('shops')
    return [v for v in EXCEL_JOB_VENDORS if v not in shops] if shops else []


def takes(token, vendor: str) -> bool:
    """This listing laptop runs, and it is signed in to this marketplace."""
    return is_started(token) and vendor in (token.scopes or []) and vendor not in missing_shops(token)


def jobs_of(token):
    """The jobs this listing laptop may see: its account's, from its owner's team."""
    return Q(store_name=account_of(token), requested_by_id__in=team_ids(token.created_by))


def reserved_jobs(vendor: str) -> Q | None:
    """Jobs that belong to a running listing laptop, so a laptop set up by hand leaves them alone."""
    wanted = None
    for token in tokens():
        if takes(token, vendor):
            wanted = jobs_of(token) if wanted is None else wanted | jobs_of(token)
    return wanted


def laptops_for(found, vendor: str, store: str) -> list:
    """The laptops of ``found`` that would get this store's job: its listing laptop when there is one."""
    from .excel_ingest_views import reported_stores, token_stores

    usable = []
    for tok in found:
        stores, can_run = token_stores(tok), reported_stores(tok)
        if vendor not in (tok.scopes or []) or (stores and store not in stores):
            continue
        # A laptop that said which stores it has profiles for only counts for those.
        if can_run is not None and store not in can_run:
            continue
        usable.append(tok)
    own = [t for t in usable if is_listing_laptop(t) and takes(t, vendor)]
    return own or [t for t in usable if not is_listing_laptop(t)]


# --- the laptop itself -------------------------------------------------------------------------------

def same_laptop(token, found) -> list:
    """The tokens of ``found`` for other accounts on this same laptop. Both must say so: an account that was moved to
    another laptop no longer counts."""
    mine, names = account_of(token), last_poll(token).get('accounts') or []
    return [t for t in found if t.id != token.id and is_listing_laptop(t) and account_of(t) in names
            and mine in (last_poll(t).get('accounts') or [])]


def is_online(token, same=()) -> bool:
    """``same``: the laptop's other accounts. It asks for no work for this one while it does a job of another one."""
    seen = [t.last_used_at for t in (token, *same) if t.last_used_at]
    return is_started(token) and bool(seen) and timezone.now() - max(seen) <= ONLINE


def claimed(token):
    return HebScrapeJob.objects.filter(status=HebScrapeJob.Status.CLAIMED, claimed_by_token=token, job_type__gt='')


def working_on(token) -> HebScrapeJob | None:
    """The job this laptop works on right now. Its result would be lost if the token stopped working now."""
    if not token.last_used_at or timezone.now() - token.last_used_at > WORKING:
        return None
    return claimed(token).first()


def end_claims(token, note: str) -> None:
    claimed(token).update(status=HebScrapeJob.Status.FAILED, completed_at=timezone.now(), note=note)


def create_token(owner, account: str) -> tuple[IngestToken, str]:
    """A new token for the account's laptop; the team's earlier one stops working. Returns (token, plaintext)."""
    account = account_name(account)
    for old in tokens(team_ids(owner)):
        if account_of(old) == account:
            stop(old)
    raw = secrets.token_urlsafe(48)
    token = IngestToken.objects.create(
        label=f'{account} listing laptop', token_hash=hashlib.sha256(raw.encode('utf-8')).hexdigest(),
        token_prefix=raw[:8], scopes=['reverb', 'etsy', LISTING_SCOPE], created_by=owner, stores=[account])
    return token, raw


def stop(token) -> None:
    token.is_active = False
    token.save(update_fields=['is_active'])
    end_claims(token, RESTARTED)


# --- Etsy said "access restricted" -------------------------------------------------------------------

def held_jobs(user_ids=None):
    """Etsy jobs that ended on Etsy's restriction page and were not continued by a person yet."""
    found = HebScrapeJob.objects.filter(vendor_code='etsy', job_type__gt='', stats__restricted=True)
    return found if user_ids is None else found.filter(requested_by_id__in=list(user_ids))


def held_filter() -> Q | None:
    """Waiting Etsy jobs that must not start: their team's shop is restricted."""
    wanted = None
    for job in held_jobs().select_related('requested_by'):
        q = Q(store_name=job.store_name, requested_by_id__in=team_ids(job.requested_by) or [job.requested_by_id])
        wanted = q if wanted is None else wanted | q
    return wanted


def continue_store(user, store: str) -> int:
    """A person looked at the shop: its jobs may run again."""
    count = 0
    for job in held_jobs(team_ids(user)).filter(store_name=store):
        job.stats = {**job.stats, 'restricted': False}
        job.save(update_fields=['stats'])
        count += 1
    return count
