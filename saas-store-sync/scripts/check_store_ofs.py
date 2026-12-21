"""Read-only report: why does a store's listing sit at stock 0 in SellerPilot Hub?

Changes nothing. Run on the main server from the repo folder:

    docker compose -f docker-compose.prod.yml --env-file .env.prod exec -T -e STORE=MMS backend python manage.py shell < scripts/check_store_ofs.py

Optional: -e SKUS=SKU1,SKU2 to show the full row for some marketplace or vendor SKUs.
Optional: -e DAYS=7 for how far back the stock push history goes (default 7).
"""
import os
from collections import Counter
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from catalog.models import CatalogActivityLog, ProductMapping, ReverbUpdateLog, TemporaryOfsSku
from catalog.temporary_ofs import sku_key
from listings.models import StoreListing
from stores.models import Store
from sync.models import StoreSyncRun, SyncSchedule

STORE = (os.environ.get('STORE') or 'MMS').strip()
SKUS = [s.strip() for s in (os.environ.get('SKUS') or '').split(',') if s.strip()]
DAYS = int(os.environ.get('DAYS') or 7)
now = timezone.now()


def ago(dt):
    if not dt:
        return 'never'
    mins = int((now - dt).total_seconds() // 60)
    if mins < 120:
        return f'{mins} min ago'
    if mins < 2880:
        return f'{mins // 60} h ago'
    return f'{mins // 1440} days ago'


def why_zero(pm, ofs):
    keys = {sku_key(pm.marketplace_child_sku), sku_key(pm.marketplace_parent_sku), sku_key(pm.product.vendor_sku)}
    if keys & ofs:
        return 'Temporary OFS list (held at 0 on purpose)'
    if pm.sync_status in ('failed', 'needs_attention'):
        return 'scrape FAILED -> app pushed 0 (' + (pm.scrape_error or 'no reason saved')[:60] + ')'
    if pm.store_stock is None:
        return 'no stock saved yet'
    if pm.sync_status in ('scraped', 'synced'):
        return 'vendor said out of stock, or stock rule turned low stock into 0'
    return f'status {pm.sync_status}'


stores = list(Store.objects.select_related('marketplace').filter(name__icontains=STORE))
if not stores:
    print(f'No store name contains {STORE!r}.')

for store in stores:
    mk = getattr(store.marketplace, 'code', '') or getattr(store.marketplace, 'name', '')
    print('=' * 80)
    print(f'STORE {store.name}  marketplace={mk}  active={store.is_active}  connection={store.connection_status}')
    if store.connection_status != 'connected':
        print('  -> API not connected: this app cannot push stock to this store through the API.')
    sched = SyncSchedule.objects.filter(store=store).first()
    if sched:
        print(f'  Scheduled Update: on={sched.is_active} times={sched.run_times} last run {ago(sched.last_run)}')
    for run in StoreSyncRun.objects.filter(store=store)[:5]:
        print(f'  sync run {run.started_at:%Y-%m-%d %H:%M} {run.status} updated={run.listings_updated}/{run.listings_processed}')

    ofs = set(TemporaryOfsSku.objects.filter(store=store).values_list('sku_key', flat=True))
    active = ProductMapping.objects.filter(store=store, is_active=True).select_related('product', 'product__vendor')
    zero = active.filter(Q(store_stock__lte=0) | Q(store_stock__isnull=True))
    print(f'\n  Active listings: {active.count()}   at stock 0 in the app: {zero.count()}   Temporary OFS SKUs: {len(ofs)}')

    reasons = Counter()
    pushed_24h = Counter()
    examples = {}
    for pm in zero.iterator(chunk_size=500):
        r = why_zero(pm, ofs)
        group = r.split(' (')[0]
        reasons[group] += 1
        if pm.last_sync_time and now - pm.last_sync_time < timedelta(hours=24):
            pushed_24h[group] += 1
        examples.setdefault(group, [])
        if len(examples[group]) < 5:
            examples[group].append(pm)
    print('  Why they are 0 (count, of which pushed to the store in the last 24 h):')
    for group, n in reasons.most_common():
        print(f'    {n:6}  ({pushed_24h[group]} in 24h)  {group}')
        for pm in examples[group]:
            print(f'            e.g. {pm.marketplace_child_sku or pm.marketplace_parent_sku}  vendor {pm.product.vendor_sku}'
                  f'  last push {ago(pm.last_sync_time)}  last scrape {ago(pm.last_scrape_time)}')

    errs = Counter((err or '').split(':')[0].strip() or '(none)'
                   for err in zero.filter(sync_status__in=['failed', 'needs_attention'])
                   .values_list('scrape_error', flat=True))
    if errs:
        print('  Failed-scrape reasons behind those 0s:')
        for code, n in errs.most_common(10):
            print(f'    {n:6}  {code}')

    managed = StoreListing.objects.filter(store=store, status__in=['uploaded_staging', 'uploaded_production'])
    if managed.exists():
        mzero = managed.filter(inventory__lte=0, infinite_quantity=False)
        print(f'\n  Managed store listings: {managed.count()}   at stock 0 in the app: {mzero.count()}')
        print(f'    {mzero.filter(inventory_sync_status="failed").count():6}  scrape FAILED -> app pushes 0')
        print(f'    {mzero.exclude(inventory_sync_status="failed").count():6}  vendor out of stock, stock rule or Temporary OFS')
        for code, n in Counter((e or '').split(':')[0].strip()[:60] or '(none)' for e in
                               mzero.filter(inventory_sync_status='failed')
                               .values_list('last_scrape_error', flat=True)).most_common(8):
            print(f'           {n:6}  {code}')

    rlogs = ReverbUpdateLog.objects.filter(product_mapping__store=store, pushed_stock=0).order_by('-created_at')[:10]
    if rlogs:
        print('  Reverb API pushes of stock 0 (upload Update button only):')
        for lg in rlogs:
            print(f'    {lg.created_at:%Y-%m-%d %H:%M} {lg.status} {lg.product_mapping.marketplace_child_sku}')

    try:
        from catalog.models import StockPushLog
        hist = StockPushLog.objects.filter(store=store, created_at__gte=now - timedelta(days=DAYS))
        hist.exists()
    except Exception:
        hist = None
        print('\n  Stock push history: not deployed yet (run migrate catalog and listings).')
    if hist is not None:
        print(f'\n  Stock push history, last {DAYS} days: pushes from this app that set 0 or brought back from 0')
        print(f'    to 0: {hist.filter(stock=0, ok=True).count()}   back in stock: {hist.filter(stock__gt=0).count()}'
              f'   failed 0 pushes: {hist.filter(ok=False).count()}')
        by_reason = Counter(hist.filter(stock=0).values_list('reason', flat=True))
        for reason, n in by_reason.most_common(10):
            print(f'    {n:6}  {reason[:110]}')
        print('    newest 30:')
        for h in hist[:30]:
            arrow = f'{h.previous_stock if h.previous_stock is not None else "?"} -> {h.stock}'
            state = 'sent' if h.ok else f'FAILED ({h.error[:60]})'
            print(f'    {h.created_at:%m-%d %H:%M} {h.sku[:30]:30} {arrow:9} {h.source:17} {state}  {h.reason[:70]}')

    print('\n  Catalog activity, last 24 h (newest first, max 30):')
    for lg in CatalogActivityLog.objects.filter(store=store)[:30]:
        print(f'    {lg.created_at:%m-%d %H:%M} [{lg.action_type}] {lg.message[:150]}')

    if SKUS:
        print('\n  Rows for the SKUs asked for:')
        for raw in SKUS:
            hits = ProductMapping.objects.filter(store=store).filter(
                Q(marketplace_child_sku__iexact=raw) | Q(marketplace_parent_sku__iexact=raw)
                | Q(product__vendor_sku__iexact=raw) | Q(marketplace_id=raw)
            ).select_related('product', 'product__vendor')
            listings = StoreListing.objects.filter(store=store).filter(
                Q(sku__iexact=raw) | Q(external_variant_key=raw) | Q(external_product_key=raw)
            )
            for sl in listings:
                print(f'    {raw}: managed listing status={sl.status} stock={sl.inventory} vendor_price={sl.vendor_price}'
                      f' sync={sl.inventory_sync_status} last push {ago(sl.last_uploaded_at)}'
                      f' last scrape {ago(sl.last_scrape_at)} error={sl.last_scrape_error or "-"}')
                if hist is not None:
                    for h in hist.filter(store_listing_id=sl.id)[:10]:
                        print(f'        history {h.created_at:%m-%d %H:%M} {h.previous_stock} -> {h.stock}'
                              f' {h.source} {"sent" if h.ok else "FAILED"}  {h.reason[:80]}')
            if not hits and not listings:
                print(f'    {raw}: not in this store')
            for pm in hits:
                print(f'    {raw}: active={pm.is_active} stock={pm.store_stock} price={pm.store_price} status={pm.sync_status}'
                      f' vendor={pm.product.vendor.code}:{pm.product.vendor_sku}')
                print(f'        last push {ago(pm.last_sync_time)}  last scrape {ago(pm.last_scrape_time)}'
                      f'  fails={pm.failed_sync_count}  error={pm.scrape_error or "-"}')
                if hist is not None:
                    for h in hist.filter(product_mapping=pm)[:10]:
                        print(f'        history {h.created_at:%m-%d %H:%M} {h.previous_stock} -> {h.stock}'
                              f' {h.source} {"sent" if h.ok else "FAILED"}  {h.reason[:80]}')
                if pm.store_stock and pm.store_stock > 0:
                    print('        -> the app holds stock > 0 for this row, so its pushes send stock > 0.'
                          ' If the store shows it sold out now, that 0 did not come from this app'
                          ' (unless the row went 0 -> >0 after the last push time above).')
                else:
                    print(f'        -> the app holds 0: {why_zero(pm, ofs)}')
