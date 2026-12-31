"""Auto Order Bot: build the command for the external order bot, run it in the background, read its workbooks.

The bot lives outside this repo (settings.AUTO_ORDER_BOT_DIR) and is only ever called as a program.
"""
from __future__ import annotations

import json
import shutil
import logging
import os
import subprocess
import sys
import threading
from datetime import timedelta
from pathlib import Path

import openpyxl
from django.conf import settings
from django.db import connection
from django.utils import timezone

from .models import AutoOrderRun, PurchaseAccount

log = logging.getLogger(__name__)

DEFAULT_BOT_DIR = r'G:\All Tools Created\Order bot'
MAX_ROWS = 5000
MAX_TEXT = 200_000
LOG_TAIL_LINES = 200

# Store.region -> bot script / bot region key
REGIONS = {'USA': ('run_us.py', 'us'), 'AU': ('run_au.py', 'au')}
# Bot marketplaces per store region
REGION_MARKETPLACES = {'USA': ('sears', 'reverb'), 'AU': ('kogan', 'bigw')}
# App marketplace code -> marketplace argument for the bot (MyDeal stores use the BigW export)
MARKETPLACE_TO_BOT = {'reverb': 'reverb', 'sears': 'sears', 'kogan': 'kogan', 'mydeal': 'bigw'}
SUPPORTED_TEXT = 'Auto Order Bot supports Reverb, Sears, Kogan, and BigW only.'


def bot_dir() -> Path:
    return Path(getattr(settings, 'AUTO_ORDER_BOT_DIR', '') or DEFAULT_BOT_DIR)


def bot_python() -> str:
    return getattr(settings, 'AUTO_ORDER_BOT_PYTHON', '') or sys.executable


def bot_marketplace(store) -> str | None:
    """Marketplace argument for this store, or None when the store is not supported."""
    code = str(getattr(store.marketplace, 'code', '') or '').strip().lower()
    mp = MARKETPLACE_TO_BOT.get(code)
    if mp and mp in REGION_MARKETPLACES.get(store.region, ()):
        return mp
    return None


def region_vendors(region: str) -> tuple:
    return PurchaseAccount.REGION_VENDORS.get(region, ())


def build_command(store, marketplace, account_name, orders, mapping, accounts_file, output_dir, place) -> list[str]:
    script, _ = REGIONS[store.region]
    cmd = [bot_python(), script, '--marketplace', marketplace, '--orders', str(orders), '--mapping', str(mapping),
           '--account', account_name]
    if place:
        cmd.append('--place')
    cmd += ['--accounts-file', str(accounts_file), '--output-dir', str(output_dir)]
    return cmd


def write_accounts_file(user, path: Path) -> None:
    """accounts.json for this run: only this user's accounts, same shape as the bot's accounts.example.json."""
    data = {key: {v: [] for v in region_vendors(region)} for region, (_, key) in REGIONS.items()}
    for i, acct in enumerate(PurchaseAccount.objects.filter(user=user).order_by('created_at', 'id')):
        key = REGIONS[acct.region][1]
        entry = {'name': acct.name, 'chrome_profile': acct.chrome_profile, 'email': acct.email,
                 'user_data_dir': acct.user_data_dir, 'debug_port': acct.debug_port or 9222 + i,
                 'chrome_path': acct.chrome_path}
        data[key].setdefault(acct.vendor, []).append(entry)
    path.write_text(json.dumps(data, indent=2), encoding='utf-8')


def read_workbook(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        rows = wb.worksheets[0].iter_rows(values_only=True)
        header = [str(c or '') for c in next(rows, ())]
        out = []
        for row in rows:
            out.append({h: ('' if v is None else v if isinstance(v, (int, float)) else str(v))
                        for h, v in zip(header, row)})
            if len(out) >= MAX_ROWS:
                break
        wb.close()
        return out
    except Exception:
        log.exception('could not read %s', path)
        return []


def output_paths(run: AutoOrderRun) -> dict:
    out = Path(run.run_dir) / 'output'
    return {'done': out / f'{run.marketplace}-done.xlsx', 'remaining': out / f'{run.marketplace}-remaining.xlsx',
            'log': out / f'{run.marketplace}-log.txt'}


def read_log(run: AutoOrderRun) -> str:
    p = output_paths(run)['log']
    try:
        return p.read_text(encoding='utf-8', errors='replace')[-MAX_TEXT:] if p.exists() else ''
    except OSError:
        return ''


def log_tail(text: str, lines: int = LOG_TAIL_LINES) -> str:
    return '\n'.join((text or '').splitlines()[-lines:])


def finish_run(run: AutoOrderRun, exit_code: int | None, stdout: str) -> None:
    run.exit_code = exit_code
    run.stdout = (stdout or '')[-MAX_TEXT:]
    run.status = (AutoOrderRun.Status.FINISHED if exit_code == 0 else
                  AutoOrderRun.Status.REJECTED if exit_code == 2 else AutoOrderRun.Status.FAILED)
    paths = output_paths(run)
    run.done_rows = read_workbook(paths['done'])
    run.remaining_rows = read_workbook(paths['remaining'])
    run.log_text = read_log(run)
    run.finished_at = timezone.now()
    run.attention = ''
    run.save()
    if run.kind == AutoOrderRun.Kind.PURCHASE:
        from listings.auto_purchase_jobs import apply_purchase_result

        apply_purchase_result(run)
    elif run.kind == AutoOrderRun.Kind.LOOKUP_ORDER:
        from listings.auto_purchase_jobs import apply_lookup_result

        apply_lookup_result(run)
    elif run.kind == AutoOrderRun.Kind.READ_PRODUCT:
        from listings.auto_purchase_jobs import apply_read_result

        apply_read_result(run)
    elif run.kind == AutoOrderRun.Kind.TRACKING:
        from listings.order_tracking import apply_tracking_result

        apply_tracking_result(run)
    elif run.kind == AutoOrderRun.Kind.UPLOAD_TRACKING:
        from listings.order_tracking import apply_upload_result

        apply_upload_result(run)


def execute_run(run_id) -> None:
    """Blocking: spawn the bot, wait for it, store what it wrote. Runs in a background thread."""
    try:
        run = AutoOrderRun.objects.get(pk=run_id)
        cmd = json.loads(run.command)
        env = {**os.environ, 'PYTHONIOENCODING': 'utf-8'}
        try:
            proc = subprocess.Popen(cmd, cwd=str(bot_dir()), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding='utf-8', errors='replace', env=env)
            out, _ = proc.communicate()
            finish_run(run, proc.returncode, out)
        except Exception as e:  # could not start the bot at all
            log.exception('auto order bot could not start')
            finish_run(run, None, f'Could not start the order bot: {e}')
    finally:
        if not getattr(settings, 'AUTO_ORDER_BOT_INLINE', False):
            connection.close()


def runner_mode() -> str:
    """'laptop' (default): runs wait for a laptop agent. 'local': Django spawns the bot itself."""
    return getattr(settings, 'AUTO_ORDER_BOT_RUNNER', 'laptop')


ACTIVE = (AutoOrderRun.Status.PENDING, AutoOrderRun.Status.RUNNING)
LAPTOP_SCOPE = 'order-bot'
ONLINE_SECONDS = 120


# ---- which bots are online for a store (Orders page status line) ---------------------------------------
# A light belongs to the store: it is on only when a laptop that can work for this store is running. Each job
# request (next-job) is remembered on the laptop's token, per agent (the order bot and the Tracking Bot may use the
# same token) and per set of countries (the AU and the US laptop may too). See record_poll.
INVENTORY_SCOPE = 'inventory-bot'
EVERY_REGION = '*'


def poll_agent(kinds) -> str:
    return 'tracking' if kinds and set(kinds) <= set(TRACKING_BOT_KINDS) else 'order'


def _polls(token, agent) -> dict:
    """{'AU' | 'AU,USA' | '*' (every country): when a laptop with these countries last asked for a job}"""
    from datetime import datetime

    poll = token.last_poll.get(agent) if isinstance(token.last_poll, dict) else None
    if not isinstance(poll, dict):
        return {}
    seen = poll.get('seen')
    if not isinstance(seen, dict):  # written before the times were kept per set of countries
        seen = {_regions_key(poll.get('regions') or []): poll.get('at')}
    out = {}
    for key, at in seen.items():
        try:
            out[key] = datetime.fromisoformat(at or '')
        except (TypeError, ValueError):
            continue
    return out


def _regions_key(regions) -> str:
    return ','.join(sorted(regions)) or EVERY_REGION


def _covers(key, region) -> bool:
    return region is None or key == EVERY_REGION or region in key.split(',')


def agent_seen(token, agent, region=None):
    """When this laptop's bot was last heard from (None: never), as a laptop that works for ``region``.

    A bot asks for no new job while it works on one, which can take many minutes. It reports on that job instead
    (``last_seen_at``), so a busy bot is not shown as offline.
    """
    polls = {key: at for key, at in _polls(token, agent).items() if _covers(key, region)}
    if not polls:
        return None
    from .buying_laptop import is_buying_laptop
    from .fetch_laptops import is_fetch_laptop

    times = list(polls.values())
    runs = AutoOrderRun.objects.filter(status=AutoOrderRun.Status.RUNNING, laptop=token.label,
                                       last_seen_at__isnull=False, claimed_at__isnull=False)
    if token.created_by_id:
        runs = runs.filter(store__user_id=token.created_by_id)
    if agent == 'tracking':
        runs = runs.filter(kind__in=TRACKING_BOT_KINDS)
    elif not (is_buying_laptop(token) or is_fetch_laptop(token)):   # these read or upload tracking themselves
        runs = runs.exclude(kind__in=TRACKING_BOT_KINDS)
    for run in runs.select_related('store'):
        # The job request that got this job came just before it was claimed.
        if any(_covers(key, run.store.region) and abs(run.claimed_at - at) <= timedelta(seconds=60)
               for key, at in polls.items()):
            times.append(run.last_seen_at)
    return max(times)


def _status(seen_at, laptop) -> dict:
    online = bool(seen_at and timezone.now() - seen_at <= timedelta(seconds=ONLINE_SECONDS))
    return {'online': online, 'laptop': laptop or '', 'seen_at': seen_at.isoformat() if seen_at else None}


def _store_tokens(store, scope) -> list:
    """Active laptop tokens that get this store owner's jobs."""
    from catalog.models import IngestToken

    return [t for t in IngestToken.objects.filter(is_active=True)
            if scope in (t.scopes or []) and t.created_by_id in (None, store.user_id)]


def _buyers(store) -> list:
    """The laptops that get this store's orders. Fetch laptops never buy."""
    from .buying_laptop import buyers_for
    from .fetch_laptops import is_fetch_laptop

    return buyers_for(store, [t for t in _store_tokens(store, LAPTOP_SCOPE) if not is_fetch_laptop(t)])


def _newest(found) -> dict:
    return _status(*max(((at, label) for at, label in found if at), key=lambda x: x[0], default=(None, '')))


def order_bot_status(store) -> dict:
    """The laptop that buys for this store: the one it was given to, else one of the store's country."""
    return _newest((agent_seen(t, 'order', store.region), t.label) for t in _buyers(store))


def order_bot_online(store) -> bool:
    return order_bot_status(store)['online']


def tracking_bot_status(store) -> dict:
    """AU: the Tracking Bot. US: the store's buying laptop, once its bot is new enough to read tracking."""
    from .buying_laptop import REGION, tracking_readers

    if store.region == REGION:
        return _newest((agent_seen(t, 'order', store.region), t.label)
                       for t in tracking_readers(store, _store_tokens(store, LAPTOP_SCOPE))
                       if AutoOrderRun.Kind.TRACKING in ((t.last_poll or {}).get('order') or {}).get('kinds', []))
    return _newest((agent_seen(t, 'tracking', store.region), t.label) for t in _store_tokens(store, LAPTOP_SCOPE))


def tracking_bot_online(store) -> bool:
    return tracking_bot_status(store)['online']


def bots_status(store) -> dict:
    """The bots that work for this store, for the Orders page status line. A bot with nothing to do for the store
    is left out: {'order' | 'fetch' | 'tracking' | 'inventory': {online, laptop, seen_at}}.

    order: buys for the store's country. fetch: the store's own fetch laptop. tracking: the store buys from a vendor
    whose tracking can be read (US: by its buying laptop), or its marketplace takes uploads. inventory: MyDeal stores,
    on a laptop that runs them.
    """
    from catalog.excel_ingest_views import token_stores
    from catalog.mydeal_templates import store_is_mydeal
    from listings.order_tracking import TRACKING_VENDORS, upload_marketplace

    from .fetch_laptops import status_for

    out = {'order': order_bot_status(store)}
    fetch = status_for(store)
    if fetch and fetch['set_up']:
        out['fetch'] = {'online': fetch['online'], 'laptop': fetch['label'], 'seen_at': fetch['seen_at']}
    if set(store.AUTO_BUY_VENDORS_BY_REGION.get(store.region, ())) & set(TRACKING_VENDORS) or upload_marketplace(store):
        out['tracking'] = tracking_bot_status(store)
    if store_is_mydeal(store):
        name = (store.name or '').strip().upper()
        out['inventory'] = _newest((t.last_used_at, t.label) for t in _store_tokens(store, INVENTORY_SCOPE)
                                   if not token_stores(t) or name in token_stores(t))
    return out


# ---- Tracking Bot jobs that stopped halfway ------------------------------------------------------------
# The Tracking Bot reports on its job every few seconds (status check every 5 s, progress every 20 s). A job it
# has not reported on for this long is ended, so the Orders page stops showing "Getting tracking" and the orders
# are checked again (the 3-hour schedule queues nothing for a store while it has a job that looks active).
STUCK_MINUTES = 15
TRACKING_BOT_KINDS = (AutoOrderRun.Kind.TRACKING, AutoOrderRun.Kind.UPLOAD_TRACKING)


def seen(run_id) -> None:
    """The laptop reported on this job (claim, status check, progress)."""
    AutoOrderRun.objects.filter(pk=run_id).update(last_seen_at=timezone.now())


def clear_stuck_tracking_jobs(now=None) -> int:
    """End Tracking Bot jobs that are 'running' but silent for STUCK_MINUTES. Returns how many were ended."""
    now = now or timezone.now()
    cutoff = now - timedelta(minutes=STUCK_MINUTES)
    ended = 0
    for run in AutoOrderRun.objects.filter(status=AutoOrderRun.Status.RUNNING, kind__in=TRACKING_BOT_KINDS):
        last = run.last_seen_at or run.claimed_at or run.started_at
        if last is None or last >= cutoff:
            continue
        run.status = AutoOrderRun.Status.FAILED
        run.finished_at = now
        by_fetch_laptop = run.kind == AutoOrderRun.Kind.UPLOAD_TRACKING and run.marketplace in ('reverb', 'etsy')
        run.stdout = ((run.stdout or '') + f"\nThe {'fetch laptop' if by_fetch_laptop else 'Tracking Bot'} stopped reporting on this job "
                      f"(last seen {timezone.localtime(last):%d/%m %H:%M}); it was ended so "
                      f"{'Upload can be clicked again' if by_fetch_laptop else 'the orders are checked again'}.")
        run.save(update_fields=['status', 'finished_at', 'stdout'])
        if run.kind == AutoOrderRun.Kind.TRACKING:
            from listings.order_tracking import mark_stale_tracking

            mark_stale_tracking(run)
        else:
            from listings.order_tracking import mark_stale_upload

            mark_stale_upload(run)
        log.warning('Tracking Bot job %s (%s) silent since %s: ended', run.id, run.kind, last)
        ended += 1
    return ended


def record_poll(token, kinds, regions, **extra) -> None:
    """Remember on the token what this laptop asked for just now (job kinds, store regions; [] = every region).

    Kept per agent, as the order bot and the Tracking Bot may share one token. Stored in the database, as the
    scraper workers that decide on a laptop fallback run on other servers than the web app.
    """
    from catalog.models import IngestToken

    agent = poll_agent(kinds)
    poll = dict(token.last_poll or {}) if isinstance(token.last_poll, dict) else {}
    now = timezone.now()
    seen = {key: at.isoformat() for key, at in _polls(token, agent).items() if now - at <= timedelta(days=30)}
    seen[_regions_key(regions)] = now.isoformat()
    poll[agent] = {'at': now.isoformat(), 'kinds': list(kinds), 'regions': list(regions), 'seen': seen,
                   **{k: v for k, v in extra.items() if v}}
    token.last_poll = poll
    try:
        IngestToken.objects.filter(pk=token.pk).update(last_poll=poll)
    except Exception:
        log.exception('could not record the %s agent poll on token %s', agent, token.pk)


def laptop_online_for(store, kind) -> bool:
    """True when an order bot laptop that takes ``kind`` jobs of this store asked for a job in the last two minutes
    (its token is the store owner's, or has no owner)."""
    since = timezone.now() - timedelta(seconds=ONLINE_SECONDS)
    for t in _buyers(store):
        if t.last_used_at is None or t.last_used_at < since:
            continue
        poll = (t.last_poll or {}).get('order') if isinstance(t.last_poll, dict) else None
        if not isinstance(poll, dict):
            continue
        polled = [at for key, at in _polls(t, 'order').items() if _covers(key, store.region)]
        if kind in (poll.get('kinds') or []) and polled and max(polled) >= since:
            return True
    return False


def laptop_online(user) -> bool:
    """True when an active order-bot token usable by this user called in during the last two minutes.
    Fetch laptops do not count: they never buy."""
    from catalog.models import IngestToken

    from .fetch_laptops import is_fetch_laptop

    since = timezone.now() - timedelta(seconds=ONLINE_SECONDS)
    qs = IngestToken.objects.filter(is_active=True, last_used_at__gte=since)
    return any(LAPTOP_SCOPE in (t.scopes or []) and not is_fetch_laptop(t) and t.created_by_id in (None, user.id)
               for t in qs)


def save_laptop_files(run: AutoOrderRun, files: dict) -> None:
    """Store done / remaining / log uploaded by the laptop where the page's readers expect them."""
    paths = output_paths(run)
    paths['done'].parent.mkdir(parents=True, exist_ok=True)
    for kind, upload in files.items():
        if kind in paths and upload:
            with open(paths[kind], 'wb') as fh:
                for chunk in upload.chunks():
                    fh.write(chunk)


def launch(run: AutoOrderRun) -> None:
    if runner_mode() != 'local':
        return  # a laptop agent claims it through /ingest/order-bot/next-job/
    if getattr(settings, 'AUTO_ORDER_BOT_INLINE', False):
        execute_run(run.pk)
    else:
        threading.Thread(target=execute_run, args=(run.pk,), daemon=True, name=f'order-bot-{run.pk}').start()


def expire_stale(runs) -> None:
    """A server restart kills the watcher thread; do not leave such runs 'running' forever."""
    hours = getattr(settings, 'AUTO_ORDER_BOT_STALE_HOURS', 12)
    cutoff = timezone.now() - timedelta(hours=hours)
    for r in runs.filter(status__in=ACTIVE, started_at__lt=cutoff):
        r.status = AutoOrderRun.Status.FAILED
        r.stdout = (r.stdout or '') + '\nRun was still marked running after the stale limit; assumed interrupted.'
        r.finished_at = timezone.now()
        r.save()
        if r.kind == AutoOrderRun.Kind.PURCHASE:
            from listings.auto_purchase_jobs import mark_stale_purchase

            mark_stale_purchase(r)
        elif r.kind == AutoOrderRun.Kind.READ_PRODUCT:
            from listings.auto_purchase_jobs import mark_stale_read

            mark_stale_read(r)
        elif r.kind == AutoOrderRun.Kind.TRACKING:
            from listings.order_tracking import mark_stale_tracking

            mark_stale_tracking(r)
        elif r.kind == AutoOrderRun.Kind.UPLOAD_TRACKING:
            from listings.order_tracking import mark_stale_upload

            mark_stale_upload(r)


# ---- saved files: mapping is kept until replaced, the order export is kept for one day -----------------
KINDS = ('orders', 'mapping')


def store_dir(store) -> Path:
    return Path(settings.MEDIA_ROOT) / 'auto_order_bot' / str(store.id)


def current_dir(store) -> Path:
    return store_dir(store) / 'current'


def current_path(store, kind: str) -> Path:
    return current_dir(store) / f'{kind}.xlsx'


def _meta_path(store) -> Path:
    return current_dir(store) / 'meta.json'


def _read_meta(store) -> dict:
    try:
        return json.loads(_meta_path(store).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def save_upload(store, kind: str, upload) -> None:
    """Store (or replace) the store's mapping / today's order export."""
    d = current_dir(store)
    d.mkdir(parents=True, exist_ok=True)
    with open(current_path(store, kind), 'wb') as fh:
        for chunk in upload.chunks():
            fh.write(chunk)
    meta = _read_meta(store)
    meta[kind] = {'name': upload.name, 'uploaded_at': timezone.now().isoformat(),
                  'date': timezone.localdate().isoformat()}
    _meta_path(store).write_text(json.dumps(meta), encoding='utf-8')


def delete_saved(store, kind: str) -> None:
    current_path(store, kind).unlink(missing_ok=True)
    meta = _read_meta(store)
    if meta.pop(kind, None) is not None:
        _meta_path(store).write_text(json.dumps(meta), encoding='utf-8')


def saved_files(store) -> dict:
    """{'orders': {...}|None, 'mapping': {...}|None} after dropping an order file from a previous day."""
    purge_expired(store)
    meta = _read_meta(store)
    return {k: (meta[k] if k in meta and current_path(store, k).exists() else None) for k in KINDS}


def purge_expired(store) -> bool:
    """Delete the order export once its day is over (never while a run for the store is going)."""
    if AutoOrderRun.objects.filter(store=store, status__in=ACTIVE).exists():
        return False
    meta = _read_meta(store)
    entry = meta.get('orders')
    stale = current_path(store, 'orders').exists() and (
        not entry or entry.get('date') != timezone.localdate().isoformat())
    if stale:
        delete_saved(store, 'orders')
    # Old runs: drop the generated accounts file and screenshots (they can show customer addresses).
    today = timezone.localdate()
    for run in AutoOrderRun.objects.filter(store=store).exclude(status__in=ACTIVE):
        if timezone.localtime(run.started_at).date() < today and run.run_dir:
            rd = Path(run.run_dir)
            (rd / 'accounts.json').unlink(missing_ok=True)
            shutil.rmtree(rd / 'output' / 'screenshots', ignore_errors=True)
    return stale
