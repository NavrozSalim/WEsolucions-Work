"""Read-only proof, per SKU: did THIS app send stock 0 to the marketplace, or did something else?

Changes nothing. Reads the database and, for Reverb stores, reads each listing from the Reverb API
(GET only). Run on the main server from the repo folder:

    docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T -e STORE=MMS backend python manage.py shell < scripts/verify_store_ofs_source.py

Without SKUS it checks every listing that is Failed now (their scrape-failure evidence is still saved).
Add -e SKUS=SKU1,SKU2 to check products you saw go OFS.

How the proof works (from the code in catalog/scrape_failure.py):
- A failed scrape sends stock 0 to the marketplace at once when the store is connected, the row has a
  price, and no Scheduled run is holding pushes. The store being turned off is not checked.
- When that push is refused, the app appends "zero_push: <error>" or "fallback_push: <error>" to the
  row's error. No such text means the push went through.
- New pushes (after the stock push history deploy) are saved row by row in StockPushLog.
"""
import os

from django.db.models import Q

from catalog.models import HebScrapeJob, ProductMapping, StockPushLog
from catalog.marketplace_catalog import store_is_reverb
from listings.models import MarketplaceOrder
from stores.models import Store
from sync.models import ScheduledRun

STORE = (os.environ.get('STORE') or 'MMS').strip()
SKUS = [s.strip() for s in (os.environ.get('SKUS') or '').split(',') if s.strip()]
LIMIT = int(os.environ.get('LIMIT') or 200)


def reverb_now(adapter, sku):
    if adapter is None or not sku:
        return None
    try:
        rows = adapter.find_listings_by_sku(sku)
    except Exception as exc:  # noqa: BLE001
        return f'Reverb read failed: {str(exc)[:80]}'
    if not rows:
        return 'not found on Reverb'
    r = rows[0]
    state = r.get('state')
    state = state.get('slug') if isinstance(state, dict) else state
    return f'Reverb now: inventory={r.get("inventory")} state={state}'


def held_at(store, when):
    if when is None:
        return False
    return ScheduledRun.objects.filter(store=store, started_at__lte=when).filter(
        Q(finished_at__isnull=True) | Q(finished_at__gte=when)
    ).exists()


for store in Store.objects.select_related('marketplace').filter(name__iexact=STORE) or \
        Store.objects.select_related('marketplace').filter(name__icontains=STORE):
    print('=' * 90)
    print(f'STORE {store.name}  active={store.is_active}  connection={store.connection_status}')
    adapter = None
    if store_is_reverb(store) and store.connection_status == 'connected':
        from store_adapters.reverb_adapter import ReverbAdapter
        adapter = ReverbAdapter(store)

    rows = ProductMapping.objects.filter(store=store).select_related('product')
    if SKUS:
        q = Q()
        for s in SKUS:
            q |= Q(marketplace_child_sku__iexact=s) | Q(marketplace_parent_sku__iexact=s) | Q(product__vendor_sku__iexact=s)
        rows = rows.filter(q)
    else:
        rows = rows.filter(is_active=True, sync_status__in=['failed', 'needs_attention'])
    rows = list(rows.order_by('-last_scrape_time')[:LIMIT])
    print(f'Checking {len(rows)} listing(s)\n')

    totals = {}
    for pm in rows:
        sku = pm.marketplace_child_sku or pm.marketplace_parent_sku or ''
        err = pm.scrape_error or ''
        when = pm.last_scrape_time
        failed = pm.sync_status in ('failed', 'needs_attention')
        lines = []
        if failed:
            refused = 'zero_push:' in err or 'fallback_push:' in err
            if store.connection_status != 'connected':
                verdict = 'APP DID NOT SEND (store not connected)'
            elif pm.store_price is None:
                verdict = 'APP DID NOT SEND (no price on the row)'
            elif held_at(store, when):
                verdict = 'APP HELD IT (a Scheduled run was going; sent at the end of that run)'
            elif refused:
                verdict = 'APP TRIED, REVERB REFUSED -> 0 did not come from this app'
            else:
                verdict = 'APP SENT 0'
            lines.append(f'scrape failed {when:%Y-%m-%d %H:%M} UTC  reason: {err[:90]}' if when else
                         f'scrape failed (time not saved)  reason: {err[:90]}')
        else:
            verdict = f'app holds stock {pm.store_stock} (status {pm.sync_status})'
            if not pm.store_stock:
                verdict = f'app holds 0 (status {pm.sync_status}): not a failed scrape'
        for h in StockPushLog.objects.filter(product_mapping=pm)[:5]:
            lines.append(f'history {h.created_at:%Y-%m-%d %H:%M} {h.previous_stock} -> {h.stock} {h.source}'
                         f' {"SENT" if h.ok else "REFUSED"}  {h.reason[:60]}')
        orders = MarketplaceOrder.objects.filter(store=store, line_items_json__icontains=sku).order_by('-created_at') if sku else []
        for o in list(orders[:3]):
            lines.append(f'order {o.external_order_key} saved {o.created_at:%Y-%m-%d %H:%M} (a sale can take the last unit)')
        live = reverb_now(adapter, sku)
        if live:
            lines.append(live)
        totals[verdict.split(' (')[0]] = totals.get(verdict.split(' (')[0], 0) + 1
        print(f'{sku[:40]:40}  {verdict}')
        for ln in lines:
            print(f'      {ln}')

    bot_jobs = HebScrapeJob.objects.filter(
        Q(store=store) | Q(store_name__iexact=store.name), job_type__icontains='reverb'
    ).order_by('-requested_at')[:10]
    print('\nReverb listing bot jobs for this store (they can also set stock):')
    if not bot_jobs:
        print('    none')
    for j in bot_jobs:
        print(f'    {j.requested_at:%Y-%m-%d %H:%M} {j.job_type} {j.status} file={j.input_name}')

    print('\nSummary:')
    for k, v in sorted(totals.items(), key=lambda kv: -kv[1]):
        print(f'    {v:5}  {k}')
