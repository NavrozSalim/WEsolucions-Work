"""Laptop-facing endpoints for the Auto Order Bot (same bearer-token contract as the other ingest runners).

Token scope: "order-bot". A token with an owner only sees that owner's runs.

  GET  /api/v1/ingest/order-bot/next-job/                    claim the oldest pending run
                                                             (?kinds=..., ?regions=us|au|us,au)
  GET  /api/v1/ingest/order-bot/jobs/<id>/                   status probe (cancelled -> stop)
  GET  /api/v1/ingest/order-bot/jobs/<id>/file/<orders|mapping|accounts>/
  POST /api/v1/ingest/order-bot/jobs/<id>/progress/          multipart: done, remaining, log (optional)
  POST /api/v1/ingest/order-bot/jobs/<id>/complete/          multipart: exit_code, stdout, done, remaining, log
  GET  /api/v1/ingest/order-bot/package/version/             newest bot version (one-click laptops)
  GET  /api/v1/ingest/order-bot/package/                     the bot's files as a zip
  GET  /api/v1/ingest/order-bot/buy-setup/                   the name, stores and purchase accounts of a buying laptop
  POST /api/v1/ingest/order-bot/buy-setup/  {"logins": [{"vendor": "amazon", "stores": ["AMH", "AMH-ETSY"]}]}
                                                             these stores buy with one login: the same answer as GET

A token that also has the scope "order-fetch" is a fetch laptop (see ``fetch_laptops``): it only gets the Fetch jobs
of its own stores. One with the scope "order-buy" is a one-click buying laptop (see ``buying_laptop``): the US orders of
its own stores only.
"""
from __future__ import annotations

import logging
from pathlib import Path

from django.db import transaction
from django.db.models import Case, Q, Value, When
from django.db.models.functions import Trim, Upper
from django.http import FileResponse, HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from catalog.ingest_views import IngestRateThrottle, _authenticate
from catalog.models import IngestToken

from . import auto_order_bot as bot
from . import buying_laptop, fetch_laptops, order_bot_package
from .models import AutoOrderRun

logger = logging.getLogger(__name__)
KIND_FILES = {'orders': 'orders.xlsx', 'mapping': 'mapping.xlsx', 'accounts': 'accounts.json'}


class _Base(APIView):
    throttle_classes = [IngestRateThrottle]
    permission_classes = [AllowAny]
    authentication_classes = []
    parser_classes = [MultiPartParser, FormParser]

    def token(self, request) -> IngestToken:
        return _authenticate(request, required_scope=bot.LAPTOP_SCOPE)

    def owned_run(self, run_id, token):
        run = AutoOrderRun.objects.select_related('store').filter(pk=run_id).first()
        if run is None or (token.created_by_id and run.store.user_id != token.created_by_id):
            return None
        if fetch_laptops.is_fetch_laptop(token) and not (
                run.kind in fetch_laptops.JOB_KINDS and fetch_laptops.fetches_for(token, run.store)):
            return None  # a fetch laptop only reaches its own stores' fetches and uploads
        if buying_laptop.is_buying_laptop(token) and run.laptop != token.label:
            return None  # a buying laptop only reaches the jobs it was given
        return run


def _not_found():
    return Response({'error': 'Run not found.'}, status=status.HTTP_404_NOT_FOUND)


def _agent_kinds(request) -> list[str]:
    """Job kinds this laptop agent handles (``?kinds=run,fetch_orders,purchase``).

    An older agent sends nothing and only gets file runs: it cannot download portal
    files, and it would buy without the Max Price guard.
    """
    raw = (request.query_params.get('kinds') or '').strip()
    kinds = [k.strip() for k in raw.split(',') if k.strip()] or [AutoOrderRun.Kind.RUN]
    return [k for k in kinds if k in AutoOrderRun.Kind.values]


def _agent_regions(request) -> list[str]:
    """Store regions this laptop buys for (``?regions=us`` / ``au`` / ``us,au``), as ``Store.region`` values.

    The AU laptop and the US laptop each set ``regions`` in their agent.json, so a laptop is never given
    an order of the other country (it has neither that country's Chrome profiles nor its VPN).
    Nothing sent (an older agent): every region, as before.
    """
    raw = (request.query_params.get('regions') or '').strip().lower()
    by_key = {key: region for region, (_, key) in bot.REGIONS.items()}  # 'us' -> 'USA', 'au' -> 'AU'
    return [by_key[k] for k in (p.strip() for p in raw.split(',')) if k in by_key]


class NextJobView(_Base):
    def get(self, request):
        token = self.token(request)
        kinds = _agent_kinds(request)
        regions = _agent_regions(request)
        fetch_only = fetch_laptops.is_fetch_laptop(token)
        if buying_laptop.is_buying_laptop(token):
            regions = [buying_laptop.REGION]  # whatever the laptop asks for
            bot.record_poll(token, kinds, regions, version=str(request.query_params.get('version') or '')[:80],
                            cards=str(request.query_params.get('cards') or '')[:2000])
        elif fetch_only:
            kinds = [k for k in kinds if k in fetch_laptops.JOB_KINDS]
            extra = {k: str(request.query_params.get(k) or '').strip()[:80] for k in ('version', 'shop', 'profile')}
            bot.record_poll(token, kinds, regions, **extra)
            fetch_laptops.end_lost_fetches(token)
        else:
            bot.record_poll(token, kinds, regions)  # which stores this laptop is online for (Orders page, laptop fallback)
        with transaction.atomic():
            qs = AutoOrderRun.objects.select_for_update(skip_locked=True).filter(
                status=AutoOrderRun.Status.PENDING, kind__in=kinds,
            )
            if token.created_by_id:
                qs = qs.filter(store__user_id=token.created_by_id)
            if regions:
                qs = qs.filter(store__region__in=regions)
            laptop_fetch = Q(kind__in=fetch_laptops.JOB_KINDS,
                             marketplace__in=fetch_laptops.FETCH_LAPTOP_MARKETPLACES)
            if fetch_only:
                qs = qs.annotate(store_name_key=Upper(Trim('store__name'))).filter(
                    laptop_fetch, store__user_id=token.created_by_id,
                    store_name_key__in=fetch_laptops.laptop_stores(token))
            else:
                qs = qs.exclude(laptop_fetch)  # not signed in to these shops: their own laptop does it
                qs = buying_laptop.own_jobs(qs, token)  # an order goes only to the laptop of its store
            order = ['started_at']
            if buying_laptop.is_buying_laptop(token):   # an order that waits to be bought never waits for tracking jobs
                order.insert(0, Case(When(kind=AutoOrderRun.Kind.TRACKING, then=Value(1)), default=Value(0)))
            run = qs.select_related('store').order_by(*order).first()
            if run is not None:
                run.status = AutoOrderRun.Status.RUNNING
                run.claimed_at = run.last_seen_at = timezone.now()
                run.laptop = token.label
                run.save(update_fields=['status', 'claimed_at', 'last_seen_at', 'laptop'])
                if run.kind == AutoOrderRun.Kind.PURCHASE:
                    from listings.auto_purchase_jobs import mark_purchasing

                    mark_purchasing(run)
        if run is None:
            return Response({'job_id': None, 'checked_at': timezone.now().isoformat()})
        logger.info('Laptop %s claimed order-bot %s job %s', token.label, run.kind, run.id)
        base = f'/api/v1/ingest/order-bot/jobs/{run.id}'
        payload = {
            'job_id': str(run.id),
            'kind': run.kind,
            'region': bot.REGIONS[run.store.region][1],     # 'us' or 'au' -> run_us.py / run_au.py
            # A tracking job only reads tracking: no marketplace, so no Tracking Bot version uploads from it.
            'marketplace': '' if run.kind == AutoOrderRun.Kind.TRACKING else run.marketplace,
            'account': run.account_name,
            'place': run.place,
            'store_name': run.store.name,
            'status_url': f'{base}/',
            'progress_url': f'{base}/progress/',
            'complete_url': f'{base}/complete/',
        }
        if run.kind == AutoOrderRun.Kind.FETCH_ORDERS:
            payload['upload_url'] = f'{base}/orders-file/'
            if run.marketplace == 'etsy':   # only the new orders of the last days that are not here yet
                from listings.order_file_import import etsy_fetch_wanted

                payload.update(etsy_fetch_wanted(run.store))
        else:
            payload['files'] = {k: f'{base}/file/{k}/' for k in KIND_FILES if not fetch_only or k == 'orders'}
        if run.marketplace_order_id:
            payload['order_id'] = str(run.marketplace_order_id)
        return Response(payload)


class JobStatusView(_Base):
    def get(self, request, run_id):
        run = self.owned_run(run_id, self.token(request))
        if run is None:
            return _not_found()
        bot.seen(run.id)  # the laptop is still on this job
        return Response({'status': run.status})


class JobFileView(_Base):
    def get(self, request, run_id, kind):
        token = self.token(request)
        run = self.owned_run(run_id, token)
        if run is None or kind not in KIND_FILES:
            return _not_found()
        if kind != 'orders' and fetch_laptops.is_fetch_laptop(token):
            return _not_found()  # it never sees the purchase accounts or the mapping
        name = KIND_FILES[kind]
        if run.kind == AutoOrderRun.Kind.READ_PRODUCT and run.run_dir:
            from listings.auto_purchase_jobs import ensure_read_files

            try:
                ensure_read_files(run)  # made by a scraper worker: its files are written here on first request
            except Exception:
                logger.exception('could not write the read-product files for run %s', run.id)
                return _not_found()
        # Purchase jobs carry their own one-order files; file runs use the store's saved uploads.
        own = Path(run.run_dir) / name if run.run_dir else None
        path = own if kind == 'accounts' or (own is not None and own.exists()) else bot.current_path(run.store, kind)
        if path is None or not path.exists():
            return _not_found()
        return FileResponse(open(path, 'rb'), as_attachment=True, filename=name)


class JobOrdersFileView(_Base):
    """Fetch job: the laptop uploads the orders file it downloaded from the seller portal."""

    def post(self, request, run_id):
        from listings.auto_purchase_jobs import import_fetched_file
        from listings.order_file_import import OrderFileError

        run = self.owned_run(run_id, self.token(request))
        if run is None or run.kind != AutoOrderRun.Kind.FETCH_ORDERS:
            return _not_found()
        if run.status != AutoOrderRun.Status.RUNNING:
            return Response({'error': 'Run is not active.'}, status=status.HTTP_409_CONFLICT)
        upload = request.FILES.get('file')
        if not upload:
            return Response({'error': 'file is required.'}, status=status.HTTP_400_BAD_REQUEST)
        try:
            result = import_fetched_file(run, upload.name, upload.read(), note=str(request.data.get('note') or ''))
        except OrderFileError as exc:
            run.message = f'The downloaded file could not be imported: {exc}'
            run.save(update_fields=['message'])
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({k: v for k, v in result.items() if k != 'order_ids'})


class BuySetupView(_Base):
    """Setup of a one-click buying laptop: which stores it buys for and with which purchase accounts."""
    parser_classes = [JSONParser]

    def get(self, request):
        token = self.token(request)
        if not buying_laptop.is_buying_laptop(token):
            return Response({'error': 'This is not a buying laptop.'}, status=status.HTTP_403_FORBIDDEN)
        return Response(buying_laptop.setup_info(token))

    def post(self, request):
        token = self.token(request)
        if not buying_laptop.is_buying_laptop(token):
            return Response({'error': 'This is not a buying laptop.'}, status=status.HTTP_403_FORBIDDEN)
        try:
            buying_laptop.give_accounts(token, request.data.get('logins'))
        except buying_laptop.LaptopError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(buying_laptop.setup_info(token))


class PackageVersionView(_Base):
    """The newest order bot version, so a laptop knows when to update itself."""

    def get(self, request):
        self.token(request)
        try:
            return Response({'version': order_bot_package.latest_version()})
        except order_bot_package.PackageError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)


class PackageView(_Base):
    """The order bot's files as a zip: one-click setup and the laptop's own updates."""

    def get(self, request):
        self.token(request)
        try:
            version, data = order_bot_package.package()
        except order_bot_package.PackageError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
        res = HttpResponse(data, content_type='application/zip')
        res['Content-Disposition'] = 'attachment; filename="order-bot.zip"'
        res['X-Bot-Version'] = version
        return res


def _files(request) -> dict:
    return {k: request.FILES.get(k) for k in ('done', 'remaining', 'log')}


class JobProgressView(_Base):
    def post(self, request, run_id):
        run = self.owned_run(run_id, self.token(request))
        if run is None:
            return _not_found()
        if run.status in (AutoOrderRun.Status.RUNNING, AutoOrderRun.Status.CANCELLED):
            bot.seen(run.id)
            bot.save_laptop_files(run, _files(request))
            if 'attention' in request.data:  # the bot is waiting for the person at the laptop ('' = done)
                run.attention = str(request.data.get('attention') or '').strip()[:300]
                run.save(update_fields=['attention'])
        return Response({'status': run.status})


class JobCompleteView(_Base):
    def post(self, request, run_id):
        run = self.owned_run(run_id, self.token(request))
        if run is None:
            return _not_found()
        if run.status not in (AutoOrderRun.Status.RUNNING, AutoOrderRun.Status.CANCELLED):
            return Response({'error': 'Run is not active.'}, status=status.HTTP_409_CONFLICT)
        try:
            code = int(request.data.get('exit_code'))
        except (TypeError, ValueError):
            return Response({'error': 'exit_code is required.'}, status=status.HTTP_400_BAD_REQUEST)
        bot.save_laptop_files(run, _files(request))
        was_cancelled = run.status == AutoOrderRun.Status.CANCELLED
        bot.finish_run(run, code, str(request.data.get('stdout', '')))
        if was_cancelled:  # keep what finished, but the run stays cancelled
            run.status = AutoOrderRun.Status.CANCELLED
            run.save(update_fields=['status'])
        return Response({'status': run.status})
