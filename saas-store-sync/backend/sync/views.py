from django.http import Http404
from core.job_registry import register_job, job_belongs_to_store
from rest_framework import viewsets, status
from rest_framework.views import APIView
from rest_framework.response import Response
from sync.models import SyncSchedule, StoreSyncRun
from sync.serializers import SyncScheduleSerializer, StoreSyncRunSerializer
from stores.models import Store
from rest_framework.permissions import IsAuthenticated
from core.throttles import SyncTriggerRateThrottle
from users.drf_permissions import needs_permission
from users.org_scope import get_store_for_user, stores_for_user


class StoreSyncRunViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = StoreSyncRunSerializer
    permission_classes = [IsAuthenticated, needs_permission('stores', 'catalog')]

    def get_queryset(self):
        runs = StoreSyncRun.objects.filter(store__in=stores_for_user(self.request.user))
        store_id = self.kwargs.get('store_pk')
        if store_id:
            runs = runs.filter(store_id=store_id)
        return runs.order_by('-started_at')


class SyncScheduleView(APIView):
    """GET/PUT/PATCH for per-store sync schedule (OneToOne with Store)."""
    permission_classes = [IsAuthenticated, needs_permission('stores')]

    def get_store(self, store_pk):
        return stores_for_user(self.request.user).get(id=store_pk)

    def get(self, request, store_pk):
        try:
            store = self.get_store(store_pk)
        except Store.DoesNotExist:
            return Response({"error": "Store not found"}, status=status.HTTP_404_NOT_FOUND)
        try:
            schedule = store.sync_schedule
        except SyncSchedule.DoesNotExist:
            return Response({"schedule": None, "message": "No schedule configured"}, status=status.HTTP_200_OK)
        return Response(SyncScheduleSerializer(schedule).data)

    def put(self, request, store_pk):
        return self._create_or_update(request, store_pk, partial=False)

    def patch(self, request, store_pk):
        return self._create_or_update(request, store_pk, partial=True)

    def _create_or_update(self, request, store_pk, partial=False):
        try:
            store = self.get_store(store_pk)
        except Store.DoesNotExist:
            return Response({"error": "Store not found"}, status=status.HTTP_404_NOT_FOUND)
        try:
            schedule = store.sync_schedule
        except SyncSchedule.DoesNotExist:
            schedule = None
        serializer = SyncScheduleSerializer(schedule, data=request.data, partial=partial)
        if not serializer.is_valid():
            return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)
        serializer.save(store=store)
        return Response(serializer.data)


class TriggerManualSyncView(APIView):
    permission_classes = [IsAuthenticated, needs_permission('stores')]
    throttle_classes = [SyncTriggerRateThrottle]

    def post(self, request, store_pk, *args, **kwargs):
        try:
            store = stores_for_user(request.user).get(id=store_pk)
        except Store.DoesNotExist:
            return Response({"error": "Store not found"}, status=status.HTTP_404_NOT_FOUND)

        try:
            from sync.tasks import run_store_sync
            run_store_sync.delay(str(store.pk))
        except Exception as e:
            detail = str(e)
            if "redis" in detail.lower() or "connection" in detail.lower():
                detail = "Redis unavailable. Ensure Redis is running (e.g. docker compose up redis)."
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        return Response({"message": "Manual sync triggered successfully"}, status=status.HTTP_200_OK)


class TriggerManualUpdateView(APIView):
    """Scrape + push to marketplace in one shot."""
    permission_classes = [IsAuthenticated, needs_permission('stores')]
    throttle_classes = [SyncTriggerRateThrottle]

    def post(self, request, store_pk, *args, **kwargs):
        try:
            store = stores_for_user(request.user).get(id=store_pk)
        except Store.DoesNotExist:
            return Response({"error": "Store not found"}, status=status.HTTP_404_NOT_FOUND)

        from sync.run_schedules import run_hold_active

        if run_hold_active(store.pk):
            return Response(
                {"detail": "An Auto Scraping or Scheduled Update run is going on this store. "
                           "Try again when it finishes."},
                status=status.HTTP_409_CONFLICT,
            )

        run_inline = (
            request.data.get('run_inline')
            or request.query_params.get('inline') == '1'
        )

        if run_inline:
            from sync.tasks import run_store_update
            result = run_store_update(str(store.pk), 'manual')
            return Response(result, status=status.HTTP_200_OK)

        try:
            from sync.tasks import run_store_update
            async_result = run_store_update.delay(str(store.pk), 'manual')
        except Exception as e:
            detail = str(e)
            if "redis" in detail.lower() or "connection" in detail.lower():
                detail = (
                    "Redis/Celery unavailable — running update inline instead. "
                    "Start Redis + worker for background jobs."
                )
                from sync.tasks import run_store_update
                result = run_store_update(str(store.pk), 'manual')
                return Response(result, status=status.HTTP_200_OK)
            return Response({"detail": detail}, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        msg = (
            "Update queued — scrape and push to marketplace."
            if store.connection_status == 'connected'
            else "Update queued — reset to Pending and scrape; marketplace push when connected."
        )
        return Response(
            {
                "message": msg,
                "job_id": register_job(async_result.id, store.pk),
                "status": "queued",
            },
            status=status.HTTP_202_ACCEPTED,
        )


class SyncJobStatusView(APIView):
    """Poll Celery task status for manual store update (run_store_update)."""

    permission_classes = [IsAuthenticated, needs_permission('stores', 'catalog')]

    def get(self, request, store_pk, job_id):
        from celery.result import AsyncResult

        get_store_for_user(request.user, store_pk)
        if not job_belongs_to_store(job_id, store_pk):
            raise Http404
        result = AsyncResult(job_id)
        data = {
            "job_id": job_id,
            "status": result.status.lower() if result.status else "unknown",
            "ready": result.ready(),
            "successful": result.successful() if result.ready() else None,
        }
        if result.ready():
            if result.successful():
                data["result"] = result.result
            else:
                err = result.result
                data["error"] = str(err) if err is not None else "Task failed"
        return Response(data)
