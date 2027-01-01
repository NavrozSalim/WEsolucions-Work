"""
Listings app: products created inside the system for managed (full_store) stores,
plus marketplace orders and shipments pulled back from those marketplaces.

Catalog uploads (inventory-only sync) stay in the catalog app; this app covers
the "we create the listing on the marketplace" flow, starting with Lasoo.
"""
import uuid

from django.conf import settings
from django.db import models

from stores.models import Store


class Environment(models.TextChoices):
    STAGING = 'staging', 'Staging'
    PRODUCTION = 'production', 'Production'


class ListingStatus(models.TextChoices):
    DRAFT = 'draft', 'Draft'
    VALIDATION_FAILED = 'validation_failed', 'Validation Failed'
    READY = 'ready', 'Ready'
    UPLOADED_STAGING = 'uploaded_staging', 'Uploaded (Staging)'
    UPLOADED_PRODUCTION = 'uploaded_production', 'Uploaded (Production)'
    FAILED = 'failed', 'Upload Failed'


class InventorySyncStatus(models.TextChoices):
    """Vendor scrape / marketplace inventory sync for managed listings."""
    PENDING = 'pending', 'Pending'
    SCRAPED = 'scraped', 'Scraped'
    SYNCED = 'synced', 'Synced'
    FAILED = 'failed', 'Failed'


class ListingAction(models.TextChoices):
    """How a listing entered the system: newly created here, mapped to an
    existing marketplace listing, or (for uploads) a delete request."""
    CREATE = 'create', 'Create'
    MAPPED = 'mapped', 'Mapped'
    UPDATE = 'update', 'Update'
    DELETE = 'delete', 'Delete from marketplace'
    DELETE_SYSTEM = 'delete_system', 'Delete from system'


class OrderStatus(models.TextChoices):
    NEW = 'new', 'New'
    PAID = 'paid', 'Paid'
    CANCELLED = 'cancelled', 'Cancelled'
    REFUNDED = 'refunded', 'Refunded'
    SENT = 'sent', 'Sent'
    SHIPPING_SUBMITTED = 'shipping_submitted', 'Shipping Submitted'
    SHIPPING_COMPLETE = 'shipping_complete', 'Shipping Complete'


class StoreListing(models.Model):
    """A product created in the system and pushed to the store's marketplace."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='store_listings',
    )
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='managed_listings', db_index=True)

    external_product_key = models.CharField(max_length=255)
    external_variant_key = models.CharField(max_length=255)
    title = models.CharField(max_length=500, blank=True, default='')
    description = models.TextField(blank=True, default='')
    brand = models.CharField(max_length=255, blank=True, default='')
    category = models.CharField(max_length=500, blank=True, default='')
    sku = models.CharField(max_length=255, blank=True, default='', db_index=True)
    barcode = models.CharField(max_length=255, blank=True, default='')
    # Legacy combined options string (also auto-filled from option_N name/value pairs).
    options = models.CharField(
        max_length=500,
        blank=True,
        default='',
        help_text='Combined Options summary (e.g. Size=XL; Color=Blue). Prefer option_1..4 fields.',
    )
    option_1_name = models.CharField(max_length=100, blank=True, default='')
    option_1_value = models.CharField(max_length=255, blank=True, default='')
    option_2_name = models.CharField(max_length=100, blank=True, default='')
    option_2_value = models.CharField(max_length=255, blank=True, default='')
    option_3_name = models.CharField(max_length=100, blank=True, default='')
    option_3_value = models.CharField(max_length=255, blank=True, default='')
    option_4_name = models.CharField(max_length=100, blank=True, default='')
    option_4_value = models.CharField(max_length=255, blank=True, default='')
    # Variant-specific image (required when Product Key differs from Variant Key).
    variation_image_url = models.CharField(max_length=1000, blank=True, default='')
    # Source URL (vendor / supplier product page) for price scrape / fulfillment.
    vendor_url = models.CharField(max_length=1000, blank=True, default='')
    # Nora / supplier barcode matched to inventory Excel after cleaning.
    vendor_id = models.CharField(
        max_length=255,
        blank=True,
        default='',
        db_index=True,
        help_text='Supplier Vendor ID (Nora BarCode after -G1/-V* normalization).',
    )
    # Template "Vendor Name" resolved to a vendor code (e.g. noraau, amazonus, amazonau).
    source_vendor_code = models.CharField(
        max_length=50,
        blank=True,
        default='',
        db_index=True,
        help_text='Canonical source vendor code from the Vendor Name template column.',
    )
    image_urls = models.TextField(blank=True, default='')  # pipe-joined: a|b|c
    inventory = models.IntegerField(default=0)
    infinite_quantity = models.BooleanField(default=False)
    original_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    sale_price = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    original_price_cents = models.IntegerField(default=0)
    sale_price_cents = models.IntegerField(default=0)
    external_data_object_json = models.TextField(blank=True, default='')

    environment = models.CharField(max_length=20, choices=Environment.choices, default=Environment.STAGING)
    action = models.CharField(max_length=20, choices=ListingAction.choices, default=ListingAction.CREATE)
    status = models.CharField(max_length=30, choices=ListingStatus.choices, default=ListingStatus.DRAFT, db_index=True)
    validation_errors_json = models.JSONField(null=True, blank=True)
    marketplace_request_json = models.JSONField(null=True, blank=True)
    marketplace_response_json = models.JSONField(null=True, blank=True)
    last_uploaded_at = models.DateTimeField(null=True, blank=True)

    # Vendor scrape → listing price/stock (same scrapers as catalog inventory)
    vendor_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    inventory_sync_status = models.CharField(
        max_length=20,
        choices=InventorySyncStatus.choices,
        default=InventorySyncStatus.PENDING,
        db_index=True,
    )
    last_scrape_at = models.DateTimeField(null=True, blank=True)
    last_scrape_error = models.CharField(max_length=500, blank=True, default='')
    last_pushed_stock = models.IntegerField(
        null=True,
        blank=True,
        help_text='Stock the last successful marketplace push sent (for the stock push history).',
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'listings_storelisting'
        ordering = ['-created_at']
        indexes = [models.Index(fields=['store', 'status'], name='listing_store_status')]
        constraints = [
            models.UniqueConstraint(
                fields=['store', 'external_variant_key', 'environment'],
                name='uq_listing_store_variant_env',
            ),
        ]

    def __str__(self):
        return f"{self.external_variant_key} - {self.title}"


class ListingUpload(models.Model):
    """History record for managed-store listing changes: bulk template files
    and single-listing actions (create/edit/delete). Powers Upload history."""

    class Source(models.TextChoices):
        FILE = 'file', 'File'
        SINGLE = 'single', 'Single'

    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        PROCESSING = 'processing', 'Processing'
        FETCHING = 'fetching', 'Fetching'
        COMPLETED = 'completed', 'Completed'
        PARTIAL = 'partial', 'Partial'
        FAILED = 'failed', 'Failed'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='listing_uploads',
    )
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='listing_uploads', db_index=True)

    filename = models.CharField(max_length=500, blank=True, default='')
    source = models.CharField(max_length=20, choices=Source.choices, default=Source.FILE)
    action = models.CharField(max_length=20, choices=ListingAction.choices, default=ListingAction.CREATE)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.COMPLETED)
    source_file = models.FileField(
        upload_to='listing_uploads/%Y/%m/',
        max_length=500,
        null=True,
        blank=True,
    )
    total_rows = models.IntegerField(default=0)
    processed_rows = models.IntegerField(default=0)
    success_rows = models.IntegerField(default=0)
    error_rows = models.IntegerField(default=0)
    rows_json = models.JSONField(null=True, blank=True)  # per-row results incl. errors
    message = models.TextField(blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'listings_listingupload'
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.action} {self.filename or self.source} ({self.store_id})"


class MarketplaceOrder(models.Model):
    """Order/invoice pulled from the marketplace for a managed store."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='marketplace_orders',
    )
    # Null only after the store was deleted: the orders are kept for ORDER_DETACHED_RETENTION_DAYS so
    # they can be linked to another store (see ``detached_*``), then purged.
    store = models.ForeignKey(
        Store, on_delete=models.SET_NULL, null=True, blank=True, related_name='marketplace_orders', db_index=True,
    )
    detached_at = models.DateTimeField(null=True, blank=True, db_index=True,
                                       help_text='When the store this order belonged to was deleted.')
    detached_store_name = models.CharField(max_length=255, blank=True, default='')
    detached_store_marketplace = models.CharField(max_length=100, blank=True, default='')
    # Orders Sheet edits (customer, address, notes) laid over the marketplace data; Fetch never writes it.
    edits_json = models.JSONField(blank=True, default=dict)
    # Old orders uploaded on the store wizard: shown for the record, never checked or bought.
    is_history = models.BooleanField(default=False, db_index=True)

    external_order_key = models.CharField(max_length=255, blank=True, default='', db_index=True)
    invoice_number = models.CharField(max_length=255, blank=True, default='')
    customer_info_json = models.JSONField(null=True, blank=True)
    line_items_json = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=30, choices=OrderStatus.choices, default=OrderStatus.NEW, db_index=True)
    shipping_status = models.CharField(max_length=30, default='pending')
    total_amount_cents = models.IntegerField(null=True, blank=True)
    # Cumulative seller partial refunds. Kept off the marketplace payload so a
    # later order fetch cannot wipe it. A partial refund does not change status.
    refunded_amount_cents = models.IntegerField(default=0)
    partial_refunds_json = models.JSONField(blank=True, default=list)
    raw_response_json = models.JSONField(null=True, blank=True)
    environment = models.CharField(max_length=20, choices=Environment.choices, default=Environment.STAGING)
    shopify_order_id = models.CharField(max_length=64, blank=True, default='', db_index=True)
    shopify_order_gid = models.CharField(max_length=128, blank=True, default='')
    shopify_order_name = models.CharField(max_length=64, blank=True, default='')
    shopify_synced_at = models.DateTimeField(null=True, blank=True)
    shopify_sync_error = models.CharField(max_length=500, blank=True, default='')

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'listings_marketplaceorder'
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['store', 'external_order_key', 'environment'],
                name='uq_order_store_key_env',
            ),
        ]

    def __str__(self):
        return self.invoice_number or self.external_order_key or str(self.pk)


class OrderShipment(models.Model):
    """Tracking info submitted to the marketplace for an order."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(MarketplaceOrder, on_delete=models.CASCADE, related_name='shipments')
    tracking_number = models.CharField(max_length=255, blank=True, default='')
    carrier = models.CharField(max_length=255, blank=True, default='')
    tracking_url = models.URLField(max_length=1000, blank=True, default='')
    shipped_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=30, default='pending')
    marketplace_request_json = models.JSONField(null=True, blank=True)
    marketplace_response_json = models.JSONField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'listings_ordershipment'
        ordering = ['-created_at']

    def __str__(self):
        return f"Shipment {self.tracking_number} for order {self.order_id}"


class PurchaseCheckStatus(models.TextChoices):
    CHECKING = 'checking', 'Checking'
    BUYABLE = 'buyable', 'Ready to buy'
    BLOCKED = 'blocked', 'Blocked'


class PurchaseStatus(models.TextChoices):
    QUEUED = 'queued', 'Waiting for the laptop'
    PURCHASING = 'purchasing', 'Buying'
    PURCHASED = 'purchased', 'Purchased'
    FAILED = 'failed', 'Purchase failed'


class TrackingStatus(models.TextChoices):
    QUEUED = 'queued', 'Waiting for the Tracking Bot'
    NOT_SHIPPED = 'not_shipped', 'Not shipped yet'
    PARTLY = 'partly', 'Some packages shipped'
    FOUND = 'found', 'Tracking found'
    CANCELLED = 'cancelled', 'Cancelled at the vendor'
    FAILED = 'failed', 'Tracking not read'


# A purchase in these states must not be started again or re-checked.
PURCHASE_LOCKED = (PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING, PurchaseStatus.PURCHASED)


class OrderPurchaseCheck(models.Model):
    """Auto Purchasing: can this order be bought from the store's Auto buying vendor?

    Each line's SKU is matched to the catalog (ProductMapping) to get the Vendor ID and
    vendor URL, the vendor page is scraped for price and stock, and the order's profit is
    worked out. ``buyable`` only when every line has stock for its quantity and the
    order's earning is above zero; otherwise ``blocked`` with the reasons.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.OneToOneField(MarketplaceOrder, on_delete=models.CASCADE, related_name='purchase_check')
    store = models.ForeignKey(
        Store, on_delete=models.SET_NULL, null=True, blank=True, related_name='order_purchase_checks', db_index=True,
    )
    status = models.CharField(
        max_length=20, choices=PurchaseCheckStatus.choices, default=PurchaseCheckStatus.CHECKING, db_index=True,
    )
    reasons = models.JSONField(blank=True, default=list, help_text='Why the order cannot be bought (empty when buyable).')
    lines_json = models.JSONField(blank=True, default=list, help_text='Per-line match, vendor price/stock and result.')
    total_sale_cents = models.IntegerField(null=True, blank=True)
    fee_cents = models.IntegerField(null=True, blank=True)
    after_fees_cents = models.IntegerField(null=True, blank=True)
    cost_cents = models.IntegerField(null=True, blank=True)
    shipping_cents = models.IntegerField(null=True, blank=True, help_text='Vendor shipping to the customer postcode.')
    earning_cents = models.IntegerField(null=True, blank=True)
    requested_at = models.DateTimeField(null=True, blank=True)
    checked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    # Buying (only after the user clicks Process).
    purchase_status = models.CharField(
        max_length=20, choices=PurchaseStatus.choices, blank=True, default='', db_index=True,
    )
    purchase_run_id = models.UUIDField(null=True, blank=True, help_text='stores.AutoOrderRun that buys this order.')
    purchase_requested_at = models.DateTimeField(null=True, blank=True)
    purchased_at = models.DateTimeField(null=True, blank=True)
    vendor_order_number = models.CharField(max_length=255, blank=True, default='')
    purchase_error = models.TextField(blank=True, default='')
    purchase_requested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    # Mark as purchased: the user bought the order by hand (the order bot was not used) and typed the number.
    purchased_manually = models.BooleanField(default=False)
    # Force process: bought although the check showed a loss (recorded with the loss at that time).
    forced_at = models.DateTimeField(null=True, blank=True)
    forced_loss_cents = models.IntegerField(null=True, blank=True)

    # Tracking Bot: the laptop reads the vendor's tracking number of a purchased order.
    tracking_status = models.CharField(
        max_length=20, choices=TrackingStatus.choices, blank=True, default='', db_index=True,
    )
    tracking_run_id = models.UUIDField(null=True, blank=True, help_text='stores.AutoOrderRun that reads the tracking.')
    tracking_checked_at = models.DateTimeField(null=True, blank=True)
    tracking_note = models.TextField(blank=True, default='')
    # The day the vendor gives while the order, or the rest of it, has no tracking number yet (tracking_arrival.py).
    tracking_arrival = models.JSONField(null=True, blank=True)

    class Meta:
        db_table = 'listings_orderpurchasecheck'

    def __str__(self):
        return f"Purchase check {self.status} for order {self.order_id}"


class OrderItemLink(models.Model):
    """Orders "Add item ID" and "Add alternative": the Amazon or eBay items of a SKU, typed by the user.

    A SKU that is not in the catalog has its own first item here. For a SKU with a catalog product the list is all in
    ``alternatives``, where {'catalog': True} is the place of that product (without it, the product goes first).
    Used only to check and buy this store's orders (``order_item_links``); the price and stock sync does not see it.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='order_item_links')
    sku = models.CharField(max_length=255, help_text='Marketplace SKU of the order line, in capitals.')
    vendor = models.CharField(max_length=20, help_text='Auto buying vendor code: amazon / ebay.')
    item_id = models.CharField(max_length=50, help_text='ASIN or eBay item number.')
    url = models.URLField(max_length=500)
    alternatives = models.JSONField(
        default=list, blank=True,
        help_text='Other items of this SKU, in order: used when the ones before cannot be bought. [{vendor, item_id, url}]',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'listings_orderitemlink'
        constraints = [models.UniqueConstraint(fields=['store', 'sku'], name='uq_order_item_link_store_sku')]

    def items(self, mapped: bool = False) -> list:
        """The items, first choice first. ``mapped``: the SKU has a catalog product, {'catalog': True} in the list."""
        others = list(self.alternatives or [])
        if mapped:
            return others if any(it.get('catalog') for it in others) else [{'catalog': True}, *others]
        own = [{'vendor': self.vendor, 'item_id': self.item_id, 'url': self.url}] if self.url else []
        return own + [it for it in others if not it.get('catalog') and it['url'] != self.url]

    def __str__(self):
        return f"{self.sku} -> {self.vendor} {self.item_id}"


class RemovedBoughtOrder(models.Model):
    """The number of an order that was bought, or may be paid, before it was removed from the app (``remove_orders``).

    The marketplace can still show it as open: it then comes in as a new order with a warning, and only its own Process
    button buys it again. That click deletes the number.
    """
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='removed_bought_orders')
    order_key = models.CharField(max_length=255)
    removed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'listings_removedboughtorder'
        constraints = [models.UniqueConstraint(fields=['store', 'order_key'], name='uq_removed_bought_order')]

    def __str__(self):
        return self.order_key


class TrackingCourier(models.Model):
    """Upload tracking: the courier to pick on a marketplace (Kogan / Big W) for a carrier Amazon shows.

    Saved by the user on the Orders page (Upload tracking > Couriers). Only carriers saved here are uploaded;
    the built-in names are suggestions until the user saves them.
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='tracking_couriers')
    marketplace = models.CharField(max_length=20, help_text='Tracking Bot marketplace code: kogan / bigw.')
    carrier = models.CharField(max_length=100, help_text='Carrier name, e.g. Australia Post.')
    courier = models.CharField(max_length=255, help_text="What to pick in the marketplace's courier list.")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'listings_trackingcourier'
        ordering = ['marketplace', 'carrier']
        constraints = [
            models.UniqueConstraint(fields=['user', 'marketplace', 'carrier'], name='uq_tracking_courier'),
        ]

    def __str__(self):
        return f"{self.marketplace}: {self.carrier} -> {self.courier}"


class OrderTracking(models.Model):
    """A vendor tracking number of a purchased order: read by the Tracking Bot or typed by the user (Replace).

    A replaced number is kept (``replaced_at`` set) so the order shows what it was before.
    """
    class Source(models.TextChoices):
        BOT = 'bot', 'Tracking Bot'
        USER = 'user', 'Entered by user'

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey(MarketplaceOrder, on_delete=models.CASCADE, related_name='trackings')
    vendor_order_number = models.CharField(max_length=255, blank=True, default='')
    tracking_number = models.CharField(max_length=255)
    carrier = models.CharField(max_length=255, blank=True, default='')
    ship_name = models.CharField(max_length=255, blank=True, default='', help_text="Name on the vendor's tracking page.")
    arrival = models.JSONField(null=True, blank=True, help_text='When it arrives or was delivered, see tracking_arrival.py.')
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.BOT)
    replaces = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    replaced_at = models.DateTimeField(null=True, blank=True)
    replaced_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    # Upload to the marketplace (Kogan / Big W) by the Tracking Bot: after it reads the number, or with the
    # Upload button. queued / verified / already / not_verified / skipped / failed / dry_run.
    upload_status = models.CharField(max_length=20, blank=True, default='')
    upload_note = models.TextField(blank=True, default='')
    upload_checked_at = models.DateTimeField(null=True, blank=True)
    upload_run_id = models.UUIDField(null=True, blank=True, help_text='stores.AutoOrderRun that uploads it.')
    # "Uploaded on marketplace" tickbox (upload_status 'manual'): who ticked it.
    upload_marked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'listings_ordertracking'
        ordering = ['created_at']

    def __str__(self):
        return f"Tracking {self.tracking_number} for order {self.order_id}"


class TicketStatus(models.TextChoices):
    OPEN = 'open', 'Open'
    PENDING = 'pending', 'Pending'
    ANSWERED = 'answered', 'Answered'
    CLOSED = 'closed', 'Closed'


class TicketMessageDirection(models.TextChoices):
    INBOUND = 'inbound', 'Inbound (customer)'
    OUTBOUND = 'outbound', 'Outbound (seller)'
    SYSTEM = 'system', 'System'


class SupportTicket(models.Model):
    """Customer support ticket / message thread for a managed marketplace store."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='support_tickets',
    )
    store = models.ForeignKey(Store, on_delete=models.CASCADE, related_name='support_tickets', db_index=True)

    external_ticket_key = models.CharField(max_length=255, blank=True, default='', db_index=True)
    subject = models.CharField(max_length=500, blank=True, default='')
    customer_name = models.CharField(max_length=255, blank=True, default='')
    customer_email = models.CharField(max_length=255, blank=True, default='')
    related_order_key = models.CharField(max_length=255, blank=True, default='')
    status = models.CharField(max_length=30, choices=TicketStatus.choices, default=TicketStatus.OPEN, db_index=True)
    unread_count = models.IntegerField(default=0)
    last_message_at = models.DateTimeField(null=True, blank=True, db_index=True)
    last_customer_message_at = models.DateTimeField(null=True, blank=True)
    environment = models.CharField(max_length=20, choices=Environment.choices, default=Environment.STAGING)
    raw_response_json = models.JSONField(null=True, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = 'listings_supportticket'
        ordering = ['-last_message_at', '-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['store', 'external_ticket_key', 'environment'],
                name='uq_ticket_store_key_env',
            ),
        ]
        indexes = [
            models.Index(fields=['store', 'status'], name='ticket_store_status'),
        ]

    def __str__(self):
        return self.subject or self.external_ticket_key or str(self.pk)


class TicketMessage(models.Model):
    """A single message inside a support ticket thread."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ticket = models.ForeignKey(SupportTicket, on_delete=models.CASCADE, related_name='messages')

    external_message_key = models.CharField(max_length=255, blank=True, default='', db_index=True)
    direction = models.CharField(max_length=20, choices=TicketMessageDirection.choices, default=TicketMessageDirection.INBOUND)
    body = models.TextField(blank=True, default='')
    sender_name = models.CharField(max_length=255, blank=True, default='')
    sender_type = models.CharField(max_length=50, blank=True, default='')  # customer | seller | operator | system
    delivered_to_marketplace = models.BooleanField(default=False)
    marketplace_request_json = models.JSONField(null=True, blank=True)
    marketplace_response_json = models.JSONField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = 'listings_ticketmessage'
        ordering = ['sent_at', 'created_at']

    def __str__(self):
        return f"{self.direction} msg for ticket {self.ticket_id}"


def vendor_po_number():
    return 'VPO-' + uuid.uuid4().hex.upper()


class OrderVendorPO(models.Model):
    """Permanent PO for each order/vendor pair, retained across syncs and account removal."""
    order = models.ForeignKey(MarketplaceOrder, on_delete=models.CASCADE, related_name='vendor_pos')
    vendor = models.ForeignKey('vendor.Vendor', on_delete=models.PROTECT)
    number = models.CharField(max_length=36, default=vendor_po_number, unique=True, editable=False)
    vendor_reference = models.CharField(max_length=255, blank=True, default='')
    tracking_number = models.CharField(max_length=255, blank=True, default='')
    carrier = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['order', 'vendor'], name='unique_order_vendor_po')]
