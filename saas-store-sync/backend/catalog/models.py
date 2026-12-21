"""
Catalog app: ProductMapping, CatalogUpload, CatalogUploadRow, CatalogSyncLog, ReverbUpdateLog.
"""
import uuid
from django.conf import settings
from django.db import models
from stores.models import Store


class ProductMapping(models.Model):
    """Store listing: store + product, marketplace SKUs, synced price/stock."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='products')
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.CASCADE,
        related_name='listings',
        db_index=True,
    )
    title = models.CharField(max_length=500, null=True, blank=True)
    marketplace_child_sku = models.CharField(max_length=255, null=True, blank=True, db_index=True)
    marketplace_parent_sku = models.CharField(max_length=255, null=True, blank=True)
    marketplace_id = models.CharField(
        max_length=255, null=True, blank=True, db_index=True,
        help_text='Reverb listing ID for API updates',
    )
    is_active = models.BooleanField(
        default=True,
        help_text='False = soft-deleted; will end listing on Reverb during Update',
    )

    store_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    store_stock = models.IntegerField(null=True, blank=True)
    last_pushed_stock = models.IntegerField(
        null=True,
        blank=True,
        help_text='Stock the last successful marketplace push sent. Lets the stock push history '
                  'record only changes to and from 0.',
    )
    pack_qty = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    prep_fees = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    shipping_fees = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    fulfillment_center_id = models.CharField(
        max_length=64,
        null=True,
        blank=True,
        help_text='Walmart ship node / fulfillment center ID for inventory push',
    )
    fulfillment_lag_time = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text='Walmart fulfillmentLagTime (days to ship); pushed via lagtime feed',
    )

    sync_status = models.CharField(max_length=50, default='pending', db_index=True)
    failed_sync_count = models.IntegerField(default=0)
    last_sync_time = models.DateTimeField(null=True, blank=True)
    last_scrape_time = models.DateTimeField(
        null=True,
        blank=True,
        help_text='Last successful scrape that applied vendor price/stock locally.',
    )
    scrape_error = models.TextField(
        null=True,
        blank=True,
        help_text=(
            'Short reason the most recent scrape failed (e.g. "amazon_captcha", '
            '"ebay_blocked", "no_vendor_url"). Cleared on the next success.'
        ),
    )

    class Meta:
        db_table = 'catalog_productmapping'
        ordering = ['product__vendor_sku']
        constraints = [
            models.UniqueConstraint(
                fields=['store', 'product'],
                name='uq_productmapping_store_product',
            ),
        ]
        indexes = [
            # Must match migration 0023 so ``makemigrations --check`` stays clean.
            models.Index(
                fields=['store', 'is_active', 'sync_status'],
                name='catalog_pm_store_act_sync',
            ),
            models.Index(
                fields=['store', 'is_active', 'marketplace_child_sku'],
                name='cat_pm_st_act_mcsku',
            ),
            models.Index(
                fields=['store', 'is_active', 'marketplace_parent_sku'],
                name='cat_pm_st_act_mpsku',
            ),
            models.Index(
                fields=['store', 'is_active', 'marketplace_id'],
                name='cat_pm_st_act_mid',
            ),
        ]

    def __str__(self):
        return f"{self.product.vendor_sku} - {self.store.name}"


class CatalogUpload(models.Model):
    """Bulk catalog upload session. Rows stored in CatalogUploadRow."""
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        INGESTING = 'ingesting', 'Ingesting'
        VALIDATED = 'validated', 'Validated'
        PROCESSING = 'processing', 'Processing'
        SYNCED = 'synced', 'Synced'
        PARTIAL = 'partial', 'Partial'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catalog_uploads',
        db_index=True,
    )
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='catalog_uploads',
        db_index=True,
    )
    original_filename = models.CharField(max_length=255)
    # Stored file parsed asynchronously (chunked bulk_create of CatalogUploadRow).
    source_file = models.FileField(
        upload_to='catalog_uploads/%Y/%m/',
        max_length=500,
        null=True,
        blank=True,
    )
    total_rows = models.PositiveIntegerField(default=0)
    processed_rows = models.PositiveIntegerField(default=0)
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    error_summary = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'catalog_catalogupload'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['store', '-created_at'], name='catalog_upl_store_created'),
        ]

    def __str__(self):
        return f"{self.original_filename} ({self.status})"


class CatalogActivityLog(models.Model):
    """User-facing catalog timeline (scrape, sync, actions). List API returns last 24 hours."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='catalog_activity_logs',
        db_index=True,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catalog_activity_logs',
    )
    action_type = models.CharField(max_length=64, db_index=True)
    message = models.TextField()
    metadata = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'catalog_catalogactivitylog'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.action_type} @ {self.created_at}"


class CatalogUploadRow(models.Model):
    """Single row from catalog upload. Raw values preserved; resolved FKs after sync."""
    class SyncStatus(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ADDED = 'added', 'Added'
        UPDATED = 'updated', 'Updated'
        DELETED = 'deleted', 'Deleted'
        SKIPPED = 'skipped', 'Skipped'
        ERROR = 'error', 'Error'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    catalog_upload = models.ForeignKey(
        CatalogUpload,
        on_delete=models.CASCADE,
        related_name='rows',
        db_index=True,
    )
    row_number = models.PositiveIntegerField()

    # Raw columns - preserve exact input including "N/A"
    vendor_name_raw = models.CharField(max_length=255)
    vendor_id_raw = models.CharField(max_length=255, default='', blank=True)
    is_variation_raw = models.CharField(max_length=50, default='', blank=True)
    variation_id_raw = models.CharField(max_length=255, default='', blank=True)
    marketplace_name_raw = models.CharField(max_length=255, default='', blank=True)
    store_name_raw = models.CharField(max_length=255)
    marketplace_parent_sku_raw = models.CharField(max_length=255, default='', blank=True)
    marketplace_child_sku_raw = models.CharField(max_length=255, default='', blank=True)
    marketplace_id_raw = models.CharField(max_length=255, default='', blank=True)
    vendor_sku_raw = models.CharField(max_length=255, default='', blank=True)
    vendor_url_raw = models.CharField(max_length=1000, default='', blank=True)
    action_raw = models.CharField(max_length=20, default='Add')
    pack_qty_raw = models.CharField(max_length=255, default='', blank=True)
    prep_fees_raw = models.CharField(max_length=255, default='', blank=True)
    shipping_fees_raw = models.CharField(max_length=255, default='', blank=True)
    fulfillment_center_id_raw = models.CharField(max_length=255, default='', blank=True)
    fulfillment_lag_time_raw = models.CharField(max_length=32, default='', blank=True)

    # Resolved after validation
    vendor = models.ForeignKey(
        'vendor.Vendor',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catalog_upload_rows',
    )
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='catalog_upload_rows',
    )
    sync_status = models.CharField(
        max_length=20,
        choices=SyncStatus.choices,
        default=SyncStatus.PENDING,
        db_index=True,
    )
    sync_error = models.TextField(null=True, blank=True)
    product = models.ForeignKey(
        'products.Product',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catalog_upload_rows',
    )
    product_mapping = models.ForeignKey(
        ProductMapping,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='catalog_upload_rows',
    )

    class Meta:
        db_table = 'catalog_cataloguploadrow'
        ordering = ['catalog_upload', 'row_number']
        constraints = [
            models.UniqueConstraint(
                fields=['catalog_upload', 'row_number'],
                name='uq_cataloguploadrow_upload_row',
            ),
        ]

    def __str__(self):
        return f"Row {self.row_number} ({self.sync_status})"


class CatalogSyncLog(models.Model):
    """Per-row sync result (Add/Update/Delete)."""
    class Action(models.TextChoices):
        ADD = 'add', 'Add'
        UPDATE = 'update', 'Update'
        DELETE = 'delete', 'Delete'

    class Status(models.TextChoices):
        SUCCESS = 'success', 'Success'
        SKIPPED = 'skipped', 'Skipped'
        ERROR = 'error', 'Error'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    catalog_upload = models.ForeignKey(
        CatalogUpload,
        on_delete=models.CASCADE,
        related_name='sync_logs',
        db_index=True,
    )
    catalog_upload_row = models.OneToOneField(
        CatalogUploadRow,
        on_delete=models.CASCADE,
        related_name='sync_log',
    )
    action = models.CharField(max_length=20, choices=Action.choices)
    status = models.CharField(max_length=20, choices=Status.choices)
    message = models.TextField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'catalog_catalogsynclog'
        ordering = ['-created_at']


class IngestToken(models.Model):
    """Bearer token used by external runners (e.g. desktop HEB scraper) to push scraped results.

    Stores a SHA-256 hash of the token; the plaintext is printed once by
    `manage.py create_ingest_token`. Match is by ``token_hash``.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    label = models.CharField(max_length=128, help_text='Human-friendly label, e.g. "heb-pc-navroz".')
    token_hash = models.CharField(max_length=64, unique=True, db_index=True)
    token_prefix = models.CharField(
        max_length=12,
        blank=True,
        default='',
        help_text='First few characters of the plaintext token for identification (non-secret).',
    )
    scopes = models.JSONField(
        default=list,
        blank=True,
        help_text='Allowed scopes, e.g. ["heb"]. Empty list = deny all.',
    )
    is_active = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='ingest_tokens',
    )
    last_used_at = models.DateTimeField(null=True, blank=True)
    last_used_ip = models.GenericIPAddressField(null=True, blank=True)
    last_used_count = models.PositiveIntegerField(default=0)
    stores = models.JSONField(
        default=list,
        blank=True,
        help_text='Auto Bot laptops only: store codes this laptop runs, e.g. ["IQ", "IQR"]. Empty = any store.',
    )
    last_poll = models.JSONField(
        default=dict,
        blank=True,
        help_text='Order / Tracking Bot laptops: their last job request per agent, '
                  '{"order": {"at", "kinds", "regions"}}. Tells the server which countries a laptop is online for.',
    )

    class Meta:
        db_table = 'catalog_ingesttoken'
        ordering = ['-created_at']

    def __str__(self):
        active = 'active' if self.is_active else 'disabled'
        return f'{self.label} [{self.token_prefix}…] ({active})'


class HebScrapeJob(models.Model):
    """A request for the desktop HEB runner to start a scrape pass.

    Created by ``CatalogScrapeTriggerView`` whenever a store with HEB products
    asks for a catalog scrape. The desktop runner (``poller.py``) polls
    ``GET /api/v1/ingest/heb/next-job/`` every 30s; when it sees a pending job
    it claims it, scrapes, uploads results through ``POST /ingest/heb/``, and
    finally marks the job done via ``POST /ingest/heb/jobs/<id>/complete/``.

    The job row is how the Catalog UI shows "queued", "running on PC",
    "completed" progress states for the Scrape button.
    """

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        CLAIMED = 'claimed', 'Claimed'
        DONE = 'done', 'Done'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='heb_scrape_jobs',
        help_text='Optional: scope to a single store. Null = all vendor stores.',
    )
    requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='heb_scrape_jobs',
    )
    vendor_code = models.CharField(
        max_length=32,
        default='heb',
        db_index=True,
        help_text=(
            "Which desktop-runner vendor this job belongs to. One of "
            "'heb', 'costco', etc. Desktop pollers filter on this so each "
            "runner only picks up jobs for its vendor."
        ),
    )
    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )

    requested_at = models.DateTimeField(auto_now_add=True, db_index=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    claimed_by_token = models.ForeignKey(
        IngestToken,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='claimed_heb_jobs',
    )
    claimed_by_ip = models.GenericIPAddressField(null=True, blank=True)

    url_count = models.PositiveIntegerField(default=0, help_text='# URLs handed to runner.')
    stats = models.JSONField(
        default=dict,
        blank=True,
        help_text='Runner-reported result: {"received": N, "matched": N, "applied": N, ...}',
    )
    note = models.TextField(blank=True, default='')

    # Auto Bot Excel jobs (vendor_code 'reverb' / 'etsy'). Blank for URL-scrape jobs.
    job_type = models.CharField(
        max_length=32,
        blank=True,
        default='',
        db_index=True,
        help_text="Excel job type, e.g. 'etsy-stock'. Blank for URL-scrape jobs.",
    )
    store_name = models.CharField(
        max_length=64,
        blank=True,
        default='',
        help_text='Laptop store code passed to the bot as --store. Blank = every store in the file.',
    )
    input_file = models.FileField(upload_to='desktop_jobs/input/%Y/%m/', blank=True)
    input_name = models.CharField(max_length=255, blank=True, default='')
    done_file = models.FileField(upload_to='desktop_jobs/results/%Y/%m/', blank=True)
    remaining_file = models.FileField(upload_to='desktop_jobs/results/%Y/%m/', blank=True)
    done_count = models.PositiveIntegerField(null=True, blank=True)
    remaining_count = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        db_table = 'catalog_hebscrapejob'
        ordering = ['-requested_at']
        indexes = [
            models.Index(
                fields=['status', 'requested_at'],
                name='catalog_heb_status_eb1d07_idx',
            ),
            models.Index(
                fields=['vendor_code', 'status', 'requested_at'],
                name='catalog_heb_vendor_status_idx',
            ),
        ]

    def __str__(self):
        who = self.store.name if self.store_id else 'ALL'
        return f'HebScrapeJob[{self.status}] {who} @ {self.requested_at:%Y-%m-%d %H:%M}'


class StoreCatalogCeleryScrapeState(models.Model):
    """One running server-side catalog scrape (Amazon/eBay/...) of a store.

    A store can run one scrape per vendor at the same time. ``scrape_vendor_id``
    empty means every vendor (or an upload-scoped scrape); that run excludes any
    other run on the store. ``root_task_id`` identifies the run: its batches,
    lanes and finalize step carry it.

    Rows are created when the scrape is queued and removed when it finishes.
    """

    class Scope(models.TextChoices):
        STORE = 'store', 'Store-wide'
        UPLOAD = 'upload', 'Upload-scoped'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='catalog_celery_scrape_states',
    )
    scope = models.CharField(max_length=16, choices=Scope.choices, default=Scope.STORE)
    upload = models.ForeignKey(
        'CatalogUpload',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='celery_scrape_states',
    )
    root_task_id = models.CharField(
        max_length=255,
        blank=True,
        help_text='Celery task id of the enqueued top-level task (for debugging).',
    )
    cancel_requested = models.BooleanField(
        default=False,
        help_text='User clicked Stop Scraping; worker loops should exit cooperatively.',
    )
    cancel_requested_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text='When Stop was clicked; used to expire a stuck stopping state.',
    )
    first_worker_started_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            'Set when a worker first begins scraping rows; until then the job is only queued.'
        ),
    )
    enqueued_at = models.DateTimeField(auto_now_add=True)
    scrape_vendor_id = models.CharField(
        max_length=64,
        default='',
        blank=True,
        help_text='Vendor the scrape is limited to; empty means every live-scrape vendor.',
    )
    last_heartbeat_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text=(
            'Last time a worker reached the next listing. The watchdog restarts '
            'a scrape that has gone quiet (worker restarted or stuck).'
        ),
    )

    class Meta:
        db_table = 'catalog_scraperun'
        constraints = [
            models.UniqueConstraint(fields=['store', 'scrape_vendor_id'], name='catalog_scraperun_one_per_vendor'),
        ]
        indexes = [models.Index(fields=['store', 'root_task_id'], name='catalog_scraperun_root')]

    def __str__(self) -> str:
        return f'CeleryScrape[{self.scope}] {self.store_id} vendor={self.scrape_vendor_id or "all"}'


class ReverbUpdateLog(models.Model):
    """Per-listing push to Reverb API."""
    class Status(models.TextChoices):
        SUCCESS = 'success', 'Success'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    product_mapping = models.ForeignKey(
        ProductMapping,
        on_delete=models.CASCADE,
        related_name='reverb_update_logs',
        db_index=True,
    )
    status = models.CharField(max_length=20, choices=Status.choices)
    http_status = models.IntegerField(null=True, blank=True)
    error_message = models.TextField(null=True, blank=True)
    retry_count = models.PositiveIntegerField(default=0)
    pushed_price = models.DecimalField(
        max_digits=12, decimal_places=4, null=True, blank=True,
    )
    pushed_stock = models.IntegerField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'catalog_reverbupdatelog'
        ordering = ['-created_at']


class MydealTemplateRow(models.Model):
    """Frozen Mydeal bulk-upload template row (price or inventory) for a store."""

    class Kind(models.TextChoices):
        PRICE = 'price', 'Price'
        INVENTORY = 'inventory', 'Inventory'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='mydeal_template_rows',
        db_index=True,
    )
    kind = models.CharField(max_length=16, choices=Kind.choices, db_index=True)
    row_number = models.PositiveIntegerField()
    deal_id = models.CharField(max_length=64, blank=True, default='')
    variant_id = models.CharField(max_length=64, blank=True, default='')
    external_id = models.CharField(max_length=255, blank=True, default='')
    sku = models.CharField(max_length=255, db_index=True)
    options = models.TextField(blank=True, default='')
    deal_title = models.TextField(blank=True, default='')
    discontinued = models.CharField(max_length=16, blank=True, default='')
    mydeal_approved = models.CharField(max_length=32, blank=True, default='')
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'catalog_mydealtemplaterow'
        ordering = ['row_number']
        constraints = [
            models.UniqueConstraint(
                fields=['store', 'kind', 'row_number'],
                name='uq_mydeal_template_store_kind_row',
            ),
        ]
        indexes = [
            models.Index(fields=['store', 'kind', 'sku'], name='cat_mydeal_st_kind_sku'),
        ]


class MydealUploadRun(models.Model):
    """One "Upload the file on the Marketplace" request: the inventory bot laptop uploads
    the chosen vendors' MyDeal Stock/Status and/or Price files to the seller portal."""

    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting for the laptop'
        RUNNING = 'running', 'Running'
        FINISHED = 'finished', 'Finished'
        FAILED = 'failed', 'Failed'
        CANCELLED = 'cancelled', 'Cancelled'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='mydeal_upload_runs')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
                             related_name='+')
    vendors = models.JSONField(default=list, blank=True, help_text='[{"id", "name"}] chosen; id may be "unmapped".')
    kinds = models.JSONField(default=list, blank=True, help_text='"inventory" and/or "price".')
    dry_run = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING, db_index=True)
    laptop = models.CharField(max_length=128, blank=True, default='', help_text='Ingest token label that ran it.')
    exit_code = models.IntegerField(null=True, blank=True)
    log_text = models.TextField(blank=True, default='')
    results = models.JSONField(default=list, blank=True, help_text='One entry per uploaded file.')
    message = models.TextField(blank=True, default='')
    attention = models.CharField(max_length=300, blank=True, default='',
                                 help_text='Set while the bot waits for the person at the laptop.')
    started_at = models.DateTimeField(auto_now_add=True)
    claimed_at = models.DateTimeField(null=True, blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = 'catalog_mydealuploadrun'
        ordering = ['-started_at']
        indexes = [models.Index(fields=['store', 'status'], name='cat_mdupload_store_status')]

    def __str__(self):
        return f'MyDeal upload {self.id} ({self.status})'


class TemporaryOfsUpload(models.Model):
    """The one Temporary OFS workbook stored for a store. A new upload replaces it."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.OneToOneField(
        Store,
        on_delete=models.CASCADE,
        related_name='temporary_ofs_upload',
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
    )
    original_filename = models.CharField(max_length=255, blank=True, default='')
    source_file = models.FileField(upload_to='temporary_ofs/%Y/%m/', max_length=500)
    uploaded_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'catalog_temporaryofsupload'

    def __str__(self):
        return self.original_filename or f'Temporary OFS {self.store_id}'


class TemporaryOfsSku(models.Model):
    """A marketplace SKU held at inventory 0 until a later Temporary OFS file drops it."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(
        Store,
        on_delete=models.CASCADE,
        related_name='temporary_ofs_skus',
    )
    sku_key = models.CharField(max_length=255)
    sku = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'catalog_temporaryofssku'
        constraints = [
            models.UniqueConstraint(fields=['store', 'sku_key'], name='uq_ofs_store_sku'),
        ]
        indexes = [
            models.Index(fields=['store', 'sku_key'], name='cat_ofs_store_sku'),
        ]

    def __str__(self):
        return self.sku


class StockPushLog(models.Model):
    """One stock push this app sent to a marketplace that took a listing to 0 or back from 0.

    Kept for ``STOCK_PUSH_LOG_DAYS`` (default 30). Answers "did our app set this listing
    out of stock, when, and why?".
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='stock_push_logs')
    product_mapping = models.ForeignKey(
        ProductMapping,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stock_push_logs',
    )
    # Managed (full_store) listings live in listings.StoreListing; kept as a plain id.
    store_listing_id = models.UUIDField(null=True, blank=True, db_index=True)
    sku = models.CharField(max_length=255, blank=True, default='', db_index=True)
    stock = models.IntegerField()
    previous_stock = models.IntegerField(null=True, blank=True)
    price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    source = models.CharField(max_length=40, db_index=True)
    reason = models.CharField(max_length=500, blank=True, default='')
    ok = models.BooleanField(default=True)
    error = models.CharField(max_length=500, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        db_table = 'catalog_stockpushlog'
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['store', '-created_at'], name='cat_spl_store_created'),
        ]

    def __str__(self):
        return f'{self.sku} -> {self.stock} ({self.source})'
