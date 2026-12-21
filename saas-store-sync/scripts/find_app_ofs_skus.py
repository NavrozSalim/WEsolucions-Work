"""Read-only: list every SKU this app set out of stock on a Reverb store, with the proof for each.

Changes nothing. Reads the database and reads the store's listings from the Reverb API (GET only).
Run on the main server from the repo folder, writing the list to a CSV file:

    docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T -e STORE=MMS backend python manage.py shell < scripts/find_app_ofs_skus.py > mms_app_ofs.csv

Lines starting with # are the summary; the rest is CSV.

Evidence used:
- fallback_price: when a scrape finds no price, the app sets the price to the fallback (489.99) and
  sends it to the marketplace with stock 0. A Pending reset keeps that price, so it survives.
  Nothing else sets 489.99, so a Reverb listing at 489.99 was set by this app.
- failed_scrape: the row is Failed now and its push was not refused (see verify_store_ofs_source.py).
- history: a stock 0 push saved in the stock push history (from 2026-12-21).
"""
import csv
import os
import sys
import time

from catalog.models import ProductMapping, StockPushLog
from catalog.scrape_failure import FALLBACK_LISTING_PRICE
from stores.models import Store

STORE = (os.environ.get('STORE') or 'MMS').strip()
READ_REVERB = (os.environ.get('REVERB') or '1') != '0'
MAX_PAGES = int(os.environ.get('MAX_PAGES') or 1000)
FALLBACK = str(FALLBACK_LISTING_PRICE)


def note(msg):
    print(f'# {msg}')
    sys.stdout.flush()


def reverb_listings(store):
    """sku -> (price, inventory, state) for every listing of the store on Reverb (GET only)."""
    from store_adapters.reverb_adapter import ReverbAdapter

    adapter = ReverbAdapter(store)
    out = {}
    url = '/api/my/listings?state=all&per_page=100'
    pages = 0
    while url and pages < MAX_PAGES:
        data = adapter._request('GET', url) or {}
        pages += 1
        rows = data.get('listings') or (data.get('_embedded') or {}).get('listings') or []
        for r in rows:
            sku = (r.get('sku') or '').strip()
            if not sku:
                continue
            price = r.get('price') or {}
            state = r.get('state')
            out[sku.lower()] = (
                str(price.get('amount') if isinstance(price, dict) else price or ''),
                r.get('inventory'),
                state.get('slug') if isinstance(state, dict) else (state or ''),
            )
        nxt = ((data.get('_links') or {}).get('next') or {}).get('href')
        url = nxt or None
        if pages % 20 == 0:
            note(f'read {pages} Reverb pages, {len(out)} listings so far')
        time.sleep(0.2)
    note(f'Reverb: read {pages} page(s), {len(out)} listing(s) with a SKU')
    return out


store = Store.objects.select_related('marketplace').filter(name__iexact=STORE).first()
if store is None:
    note(f'No store named {STORE!r}')
else:
    note(f'STORE {store.name} active={store.is_active} connection={store.connection_status}')
    evidence = {}  # sku -> set of evidence

    def add(sku, why):
        if sku:
            evidence.setdefault(sku, set()).add(why)

    base = ProductMapping.objects.filter(store=store)
    for sku in base.filter(store_price=FALLBACK_LISTING_PRICE).values_list('marketplace_child_sku', flat=True):
        add(sku, 'fallback_price')
    failed = base.filter(
        is_active=True, sync_status__in=['failed', 'needs_attention'], store_price__isnull=False,
    ).exclude(scrape_error__contains='zero_push:').exclude(scrape_error__contains='fallback_push:')
    for sku in failed.values_list('marketplace_child_sku', flat=True):
        add(sku, 'failed_scrape')
    for sku in StockPushLog.objects.filter(store=store, stock=0, ok=True).values_list('sku', flat=True):
        add(sku, 'history')
    note(f'App records point to {len(evidence)} SKU(s)')

    live = {}
    if READ_REVERB and store.connection_status == 'connected':
        try:
            live = reverb_listings(store)
        except Exception as exc:  # noqa: BLE001
            note(f'Reverb read stopped: {str(exc)[:150]}')

    # Reverb listings at the fallback price that the app's records missed.
    for sku_l, (price, _inv, _state) in live.items():
        if price == FALLBACK and not any(s.lower() == sku_l for s in evidence):
            add(sku_l, 'reverb_fallback_price_only')

    buckets = {}
    w = csv.writer(sys.stdout)
    w.writerow(['sku', 'verdict', 'app_evidence', 'reverb_price', 'reverb_inventory', 'reverb_state'])
    for sku in sorted(evidence):
        r = live.get(sku.lower())
        if not live:
            verdict = 'app sent 0 (Reverb not read)'
        elif r is None:
            verdict = 'app sent 0, not on Reverb now'
        elif r[0] == FALLBACK:
            verdict = 'PROVEN: Reverb shows the app fallback price'
        elif not r[1]:
            verdict = 'app sent 0, Reverb shows 0'
        else:
            verdict = 'app sent 0, back in stock on Reverb now'
        buckets[verdict] = buckets.get(verdict, 0) + 1
        w.writerow([sku, verdict, '+'.join(sorted(evidence[sku])),
                    r[0] if r else '', r[1] if r else '', r[2] if r else ''])
    note('Summary:')
    for k, v in sorted(buckets.items(), key=lambda kv: -kv[1]):
        note(f'  {v:6}  {k}')
