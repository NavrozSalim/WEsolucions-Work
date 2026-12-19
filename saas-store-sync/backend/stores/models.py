import uuid
from decimal import Decimal

from django.db import models
from django.conf import settings

from core.fields import EncryptedTextField


class Store(models.Model):
    CONNECTION_STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('connected', 'Connected'),
        ('error', 'Error'),
    ]
    MANAGEMENT_MODE_CHOICES = [
        ('inventory_only', 'Inventory only'),
        ('full_store', 'Managed store'),
    ]
    LASOO_ENVIRONMENT_CHOICES = [
        ('staging', 'Staging'),
        ('production', 'Production'),
    ]
    MYDEAL_ENVIRONMENT_CHOICES = [
        ('sandbox', 'Sandbox'),
        ('production', 'Production (Live)'),
    ]
    BUNNINGS_ENVIRONMENT_CHOICES = [
        ('staging', 'Staging'),
        ('production', 'Production'),
    ]
    TEMU_REGION_CHOICES = [
        ('au', 'Australia / Global'),
        ('us', 'United States'),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stores',
        help_text='Null while orphaned after the owning user was deleted (retention window).',
    )
    # Auto Purchasing: vendors a store can buy its orders from, by Region.
    # Codes match PurchaseAccount.vendor and the order bot.
    AUTO_BUY_VENDOR_CHOICES = [
        ('amazon', 'Amazon US'),
        ('ebay', 'eBay US'),
        ('amazon_au', 'Amazon AU'),
        ('ebay_au', 'eBay AU'),
        ('costco_au', 'Costco AU'),
        ('costway_au', 'Costway AU'),
    ]
    AUTO_BUY_VENDORS_BY_REGION = {
        'USA': ('amazon', 'ebay'),
        'AU': ('amazon_au', 'ebay_au', 'costco_au', 'costway_au'),
    }

    name = models.CharField(max_length=255)
    region = models.CharField(max_length=10, choices=[('USA', 'USA'), ('AU', 'Australia')])
    auto_buy_vendor = models.CharField(
        max_length=30,
        choices=AUTO_BUY_VENDOR_CHOICES,
        blank=True,
        default='',
        help_text=(
            'Auto Purchasing: vendor that marketplace orders are bought from. '
            'Blank means this is not an auto-purchase store.'
        ),
    )
    auto_buy_account = models.ForeignKey(
        'PurchaseAccount',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='auto_buy_stores',
        help_text='Auto Purchasing: purchase account (Chrome profile on the laptop) Process buys with.',
    )
    auto_order_bot_enabled = models.BooleanField(
        default=False,
        help_text='Auto Order Bot page: allow uploads and runs for this store.',
    )
    management_mode = models.CharField(
        max_length=20,
        choices=MANAGEMENT_MODE_CHOICES,
        default='inventory_only',
        db_index=True,
        help_text=(
            'full_store = we manage listings, orders and shipping on the marketplace; '
            'inventory_only = we only sync price/stock for listings created elsewhere.'
        ),
    )
    api_token = EncryptedTextField(help_text="Encrypted at rest; set ENCRYPTION_KEY in production")
    # --- Lasoo (managed stores) ---
    lasoo_environment = models.CharField(
        max_length=20, choices=LASOO_ENVIRONMENT_CHOICES, default='staging', blank=True,
        help_text='Which Lasoo environment listing pushes / order pulls use by default.',
    )
    lasoo_staging_base_url = models.URLField(max_length=500, blank=True, default='')
    lasoo_production_base_url = models.URLField(max_length=500, blank=True, default='')
    lasoo_staging_auth_key = EncryptedTextField(null=True, blank=True)
    lasoo_production_auth_key = EncryptedTextField(null=True, blank=True)
    # --- Reverb (managed stores / order sync) ---
    # Reverb has no staging API — always api.reverb.com. Cursor for incremental
    # order pulls via updated_start_date / updated_end_date.
    reverb_last_order_sync_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Last successful Reverb order sync cutoff (UTC). Used for incremental pulls.',
    )
    # --- Etsy (managed stores / order sync) ---
    etsy_last_order_sync_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Last successful Etsy receipt sync cutoff (UTC). Used for incremental pulls.',
    )
    # --- Kogan via Google Sheets ---
    # Users upload a Google Service Account JSON key; we use it to update a specific spreadsheet tab.
    kogan_service_account_json = EncryptedTextField(null=True, blank=True)
    kogan_sheet_id = models.CharField(max_length=200, null=True, blank=True)
    kogan_tab_name = models.CharField(max_length=200, null=True, blank=True)
    # Column mapping (defaults align with your Kogan template sheet)
    kogan_sku_column = models.CharField(max_length=64, default='PRODUCT_SKU')
    kogan_stock_column = models.CharField(max_length=64, default='STOCK')
    kogan_price_column = models.CharField(max_length=64, default='PRICE')
    kogan_rrp_column = models.CharField(max_length=64, default='rrp')
    kogan_first_price_column = models.CharField(max_length=64, default='kogan_first_price')
    MYDEAL_SETUP_CHOICES = [
        ('upload', 'Upload templates'),
        ('api', 'API connection'),
    ]
    mydeal_setup_method = models.CharField(
        max_length=20,
        choices=MYDEAL_SETUP_CHOICES,
        default='upload',
        blank=True,
        help_text='MyDeal (Woolworths/WMP): upload Price/Inventory CSV templates or Universal API.',
    )
    # --- MyDeal / Woolworths Marketplace Platform (WMP) Universal API ---
    mydeal_environment = models.CharField(
        max_length=20, choices=MYDEAL_ENVIRONMENT_CHOICES, default='sandbox', blank=True,
        help_text='Which MyDeal environment listing pushes / order pulls use by default.',
    )
    mydeal_sandbox_base_url = models.URLField(max_length=500, blank=True, default='')
    mydeal_production_base_url = models.URLField(max_length=500, blank=True, default='')
    mydeal_sandbox_client_id = EncryptedTextField(null=True, blank=True)
    mydeal_sandbox_client_secret = EncryptedTextField(null=True, blank=True)
    mydeal_sandbox_seller_id = EncryptedTextField(null=True, blank=True)
    mydeal_sandbox_seller_token = EncryptedTextField(null=True, blank=True)
    mydeal_production_client_id = EncryptedTextField(null=True, blank=True)
    mydeal_production_client_secret = EncryptedTextField(null=True, blank=True)
    mydeal_production_seller_id = EncryptedTextField(null=True, blank=True)
    mydeal_production_seller_token = EncryptedTextField(null=True, blank=True)
    # --- Bunnings Marketplace (Mirakl Seller API; managed stores) ---
    bunnings_environment = models.CharField(
        max_length=20,
        choices=BUNNINGS_ENVIRONMENT_CHOICES,
        default='production',
        blank=True,
        help_text='Which Bunnings Mirakl environment listing pushes / order pulls use.',
    )
    bunnings_staging_base_url = models.URLField(max_length=500, blank=True, default='')
    bunnings_production_base_url = models.URLField(max_length=500, blank=True, default='')
    bunnings_staging_shop_key = EncryptedTextField(null=True, blank=True)
    bunnings_production_shop_key = EncryptedTextField(null=True, blank=True)
    bunnings_last_order_sync_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Last successful Bunnings order sync cutoff (UTC). Used for incremental OR11 pulls.',
    )
    # --- Temu Partner Open API (AU Global router or US router; managed stores) ---
    temu_region = models.CharField(
        max_length=10,
        choices=TEMU_REGION_CHOICES,
        default='au',
        blank=True,
        help_text='Temu API region, copied from the store Region. AU uses openapi-b-global.temu.com; USA uses openapi-b-us.temu.com.',
    )
    temu_base_url = models.URLField(
        max_length=500,
        blank=True,
        default='',
        help_text='Override the Temu Open API host. Blank uses the host for the store Region.',
    )
    temu_app_key = EncryptedTextField(null=True, blank=True)
    temu_app_secret = EncryptedTextField(null=True, blank=True)
    temu_access_token = EncryptedTextField(null=True, blank=True)
    temu_mall_id = models.CharField(
        max_length=64,
        blank=True,
        default='',
        help_text='Temu mall id returned by bg.open.accesstoken.create.',
    )
    temu_last_order_sync_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='Last successful Temu order sync cutoff (UTC). Used for incremental pulls.',
    )
    # --- Shopify (optional: push new marketplace orders into Shopify Admin) ---
    shopify_enabled = models.BooleanField(
        default=False,
        help_text='When True, newly fetched marketplace orders are also created in Shopify.',
    )
    shopify_shop_domain = models.CharField(
        max_length=255,
        blank=True,
        default='',
        help_text='Store domain, e.g. t4nx6h-ds.myshopify.com',
    )
    shopify_client_id = EncryptedTextField(null=True, blank=True)
    shopify_client_secret = EncryptedTextField(null=True, blank=True)
    shopify_access_token = EncryptedTextField(null=True, blank=True)
    shopify_token_expires_at = models.DateTimeField(null=True, blank=True)
    shopify_location_id = models.CharField(
        max_length=64,
        blank=True,
        default='',
        help_text='Optional Shopify location numeric id or GID.',
    )
    marketplace = models.ForeignKey(
        'marketplace.Marketplace',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stores_legacy',
        db_index=True,
    )
    connection_status = models.CharField(
        max_length=20, choices=CONNECTION_STATUS_CHOICES, default='pending', db_index=True,
    )
    last_validated_at = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, help_text='Whether store is active for syncing')
    orphaned_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='When the owning user was deleted; store is retained until purge after STORE_ORPHAN_RETENTION_DAYS.',
    )
    credential_fingerprint = models.CharField(
        max_length=64,
        blank=True,
        default='',
        db_index=True,
        help_text='SHA-256 of marketplace credentials used to reclaim an orphaned store on reconnect.',
    )
    catalog_pending_reset_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text='When reached, active catalog listings sync_status reset to pending (24h after marketplace sync).',
    )
    catalog_zero_pending_at = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
        help_text=(
            'When server-scrapable listings first had none in Pending; 24h after this, '
            'scraped/synced non-ingest-only rows return to Pending. Cleared if Pending reappears.'
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.name

    @property
    def is_auto_purchase(self) -> bool:
        """True when Auto Purchasing has a vendor chosen (shows on the Orders page)."""
        return bool((self.auto_buy_vendor or '').strip())

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'name', 'marketplace'],
                name='uq_store_user_name_marketplace',
            ),
        ]


class StorePriceRange(models.Model):
    """Reusable price range (from_value, to_value). Use MAX value for open-ended."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    from_value = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal('0'))
    to_value = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)  # NULL = MAX
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'stores_storepricerange'
        ordering = ['from_value']

    def __str__(self):
        to = self.to_value if self.to_value is not None else 'MAX'
        return f"${self.from_value} - ${to}"


class StoreVendorPriceSettings(models.Model):
    """Per-store, per-vendor pricing. Tax, fees, tiered margins, plus simple multiplier/rounding fallback."""
    ROUNDING_CHOICES = [
        ('none', 'No Rounding'),
        ('nearest_99', 'Nearest .99'),
        ('nearest_int', 'Nearest Integer'),
        ('ceil', 'Ceiling'),
        ('floor', 'Floor'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='vendor_price_settings', db_index=True)
    vendor = models.ForeignKey('vendor.Vendor', on_delete=models.CASCADE, related_name='store_vendor_price_settings', db_index=True)
    purchase_tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'), null=True, blank=True)
    marketplace_fees_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0'), null=True, blank=True)
    multiplier = models.FloatField(default=1.0, help_text="Fallback when no tier matches")
    optional_fee = models.FloatField(default=0.0)
    rounding_option = models.CharField(max_length=20, choices=ROUNDING_CHOICES, default='none')
    continuous_update = models.BooleanField(
        default=False,
        help_text='If True, only push listing updates to the marketplace when vendor price/stock changed since last scrape.',
    )
    mydeal_rrp_margin_percentage = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Mydeal, Sears, Kogan: RRP discount % off RRP. RRP = posted price / ((100 - this) / 100).',
    )
    kogan_price_margin_percentage = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        null=True,
        blank=True,
        help_text='Kogan only: PRICE column margin % off list price. PRICE = kogan_first_price / ((100 - this) / 100).',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'stores_storevendorpricesettings'
        unique_together = [('store', 'vendor')]
        verbose_name_plural = 'Store vendor price settings'

    def __str__(self):
        return f"{self.store.name} / {self.vendor.code}"


class StorePriceRangeMargin(models.Model):
    """Tiered margin per price range for a store+vendor."""
    MARGIN_TYPE_CHOICES = [
        ('percentage', 'Percentage markup'),
        ('fixed', 'Fixed dollar add-on'),
        ('direct', 'Direct multiplier'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    price_settings = models.ForeignKey(
        StoreVendorPriceSettings,
        on_delete=models.CASCADE,
        related_name='range_margins',
        db_index=True,
    )
    price_range = models.ForeignKey(
        StorePriceRange,
        on_delete=models.CASCADE,
        related_name='margins',
        db_index=True,
    )
    margin_type = models.CharField(
        max_length=20, choices=MARGIN_TYPE_CHOICES, default='percentage',
        help_text='percentage: price = cost_after_tax × (1 + value/100). fixed: price = cost_after_tax + value.',
    )
    margin_percentage = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal('0'),
        help_text='Meaning depends on margin_type: percentage points (e.g. 25 = +25%%) or fixed USD amount.',
    )
    minimum_margin_cents = models.IntegerField(default=0, null=True, blank=True)
    dont_pay_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'stores_storepricerangemargin'
        unique_together = [('price_settings', 'price_range')]
        verbose_name_plural = 'Store price range margins'


class StoreVendorInventorySettings(models.Model):
    """Per-store, per-vendor inventory. Range multipliers or simple rule_type fallback."""
    RULE_TYPES = [
        ('multiplier', 'Multiplier'),
        ('fixed', 'Fixed Quantity'),
        ('cap', 'Cap (Maximum)'),
        ('floor', 'Floor (Minimum)'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='vendor_inventory_settings', db_index=True)
    vendor = models.ForeignKey('vendor.Vendor', on_delete=models.CASCADE, related_name='store_vendor_inventory_settings', db_index=True)
    rule_type = models.CharField(max_length=20, choices=RULE_TYPES, default='multiplier')
    default_multiplier = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal('1'), null=True, blank=True)
    default_value = models.IntegerField(default=1, help_text="For fixed/cap/floor rules")
    zero_if_low = models.BooleanField(default=True, help_text="Treat '1 left' as 0")
    nora_inventory_file = models.FileField(
        upload_to='nora_inventory/%Y/%m/',
        null=True,
        blank=True,
        help_text='Nora Inventory Excel (Export inventory sheet). Overwritten on re-upload.',
    )
    nora_inventory_uploaded_at = models.DateTimeField(null=True, blank=True)
    nora_inventory_original_name = models.CharField(max_length=255, blank=True, default='')
    inventory_file_bytes = models.BinaryField(
        null=True,
        blank=True,
        help_text='Spreadsheet bytes. The AU worker reads this because it does not share the main media disk.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'stores_storevendorinventorysettings'
        unique_together = [('store', 'vendor')]
        verbose_name_plural = 'Store vendor inventory settings'

    def __str__(self):
        return f"{self.store.name} / {self.vendor.code}"


class StoreInventoryRangeMultiplier(models.Model):
    """Inventory rule per quantity range: multiplier (stock × factor) or fixed value."""
    RANGE_TYPE_CHOICES = [
        ('multiplier', 'Multiplier'),
        ('fixed', 'Fixed Value'),
    ]
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    inventory_settings = models.ForeignKey(
        StoreVendorInventorySettings,
        on_delete=models.CASCADE,
        related_name='range_multipliers',
        db_index=True,
    )
    from_value = models.DecimalField(max_digits=14, decimal_places=4, default=Decimal('0'))
    to_value = models.DecimalField(max_digits=14, decimal_places=4, null=True, blank=True)  # NULL = MAX
    range_type = models.CharField(max_length=20, choices=RANGE_TYPE_CHOICES, default='multiplier')
    multiplier = models.DecimalField(max_digits=8, decimal_places=4, default=Decimal('1'), help_text='Used when range_type=multiplier')
    fixed_value = models.IntegerField(null=True, blank=True, help_text='Store stock when range_type=fixed')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'stores_storeinventoryrangemultiplier'
        verbose_name_plural = 'Store inventory range multipliers'




class PurchaseAccount(models.Model):
    """A vendor purchase account the order bot buys with. Belongs to the user, not the store.

    No passwords or card numbers: the Chrome profile is already logged in and the card is saved on the vendor site.
    """
    REGION_VENDORS = {
        'USA': ('amazon', 'ebay'),
        'AU': ('amazon_au', 'ebay_au', 'costco_au', 'costway_au', 'vevor_au'),
    }
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='purchase_accounts')
    name = models.CharField(max_length=100)
    vendor = models.CharField(max_length=30)
    region = models.CharField(max_length=10, choices=[('USA', 'USA'), ('AU', 'Australia')])
    email = models.CharField(max_length=255, blank=True, default='')
    chrome_profile = models.CharField(max_length=255, blank=True, default='')
    user_data_dir = models.CharField(max_length=500, blank=True, default='')
    debug_port = models.PositiveIntegerField(null=True, blank=True)
    chrome_path = models.CharField(max_length=500, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']
        constraints = [models.UniqueConstraint(fields=['user', 'name'], name='uq_purchase_account_user_name')]

    def __str__(self):
        return f'{self.name} ({self.vendor})'


class StoreAutoBuyVendor(models.Model):
    """Auto Purchasing: one vendor a store buys its orders from, with the purchase account it buys with.

    A store can have several (e.g. Amazon AU and Costco AU). ``Store.auto_buy_vendor`` / ``auto_buy_account``
    mirror the first one for older code paths.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='auto_buy_entries')
    vendor = models.CharField(max_length=30, choices=Store.AUTO_BUY_VENDOR_CHOICES)
    account = models.ForeignKey(
        PurchaseAccount, on_delete=models.SET_NULL, null=True, blank=True, related_name='auto_buy_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    # Scheduled ordering: at each time the laptop fetches the orders, they are checked, then this
    # vendor's ready-to-buy orders are sent to the laptop (as Process all for this vendor).
    auto_process = models.BooleanField(default=False)
    process_times = models.JSONField(default=list, blank=True, help_text='["HH:MM", ...] in process_timezone.')
    process_timezone = models.CharField(max_length=64, blank=True, default='')
    process_last_triggered_at = models.DateTimeField(null=True, blank=True)
    # Set while a scheduled run waits for its fetch and checks; cleared once the orders are sent.
    process_pending_since = models.DateTimeField(null=True, blank=True)
    process_fetch_run_id = models.UUIDField(null=True, blank=True)
    process_last_run_at = models.DateTimeField(null=True, blank=True)
    process_last_message = models.TextField(blank=True, default='')

    class Meta:
        ordering = ['created_at', 'id']
        constraints = [models.UniqueConstraint(fields=['store', 'vendor'], name='uq_store_auto_buy_vendor')]

    def __str__(self):
        return f'{self.store_id} buys from {self.vendor}'


class AutoOrderRun(models.Model):
    """One launch of the external order bot for a store."""
    class Status(models.TextChoices):
        PENDING = 'pending', 'Waiting for the laptop'
        RUNNING = 'running', 'Running'
        CANCELLED = 'cancelled', 'Cancelled'
        FINISHED = 'finished', 'Finished'
        REJECTED = 'rejected', 'Rejected'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='auto_order_runs')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')
    account_name = models.CharField(max_length=100)
    vendor = models.CharField(max_length=30)
    marketplace = models.CharField(max_length=20, help_text='Marketplace code passed to the bot (bigw for MyDeal).')
    place = models.BooleanField(default=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING, db_index=True)
    exit_code = models.IntegerField(null=True, blank=True)
    command = models.TextField(blank=True, default='')
    run_dir = models.CharField(max_length=500, blank=True, default='')
    stdout = models.TextField(blank=True, default='')
    log_text = models.TextField(blank=True, default='')
    done_rows = models.JSONField(default=list, blank=True)
    remaining_rows = models.JSONField(default=list, blank=True)
    laptop = models.CharField(max_length=128, blank=True, default='', help_text='Label of the ingest token (laptop) that ran it.')
    claimed_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Kind(models.TextChoices):
        RUN = 'run', 'Order file run'
        FETCH_ORDERS = 'fetch_orders', 'Fetch orders file'
        PURCHASE = 'purchase', 'Buy one order'
        LOOKUP_ORDER = 'lookup_order', 'Find vendor order number'
        TRACKING = 'tracking', 'Get tracking numbers'
        UPLOAD_TRACKING = 'upload_tracking', 'Upload tracking to the marketplace'
        READ_PRODUCT = 'read_product', 'Read product pages (scraper fallback)'

    kind = models.CharField(
        max_length=20, choices=Kind.choices, default=Kind.RUN, db_index=True,
        help_text='Auto Purchasing: fetch_orders downloads the marketplace orders file; purchase buys one order.',
    )
    marketplace_order_id = models.UUIDField(
        null=True, blank=True, db_index=True, help_text='The order a purchase job buys (listings.MarketplaceOrder).',
    )
    message = models.TextField(blank=True, default='', help_text='Result shown to the user (e.g. import summary).')
    last_seen_at = models.DateTimeField(
        null=True, blank=True,
        help_text='Last time the laptop reported on this job (claim, status check, progress). A Tracking Bot job '
                  'silent for 15 minutes is ended so its orders are checked again.',
    )
    attention = models.CharField(
        max_length=300, blank=True, default='',
        help_text='Set while the bot waits for the person at the laptop (sign-in, captcha, 2-step code).',
    )

    class Meta:
        ordering = ['-started_at']
