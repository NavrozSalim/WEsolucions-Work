from django.db.models.signals import post_save
from django.dispatch import receiver

from listings.models import MarketplaceOrder, StoreListing
from catalog.models import ProductMapping


@receiver(post_save, sender=MarketplaceOrder)
def associate_order_vendors(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or (update_fields and not set(update_fields) & {'store', 'line_items_json', 'raw_response_json'}):
        return
    from listings.vendor_orders import ensure_vendor_pos
    ensure_vendor_pos(instance)


@receiver(post_save, sender=ProductMapping)
def associate_existing_orders(sender, instance, raw=False, update_fields=None, **kwargs):
    if raw or (update_fields and not set(update_fields) & {
        'product', 'store', 'marketplace_child_sku', 'marketplace_parent_sku',
    }):
        return
    from django.db.models import Q
    from listings.vendor_orders import catalog_index, associated_lines, ensure_vendor_pos
    from scrapers.file_registry import file_vendor
    if not file_vendor(instance.product.vendor.code):
        return
    skus = {sku for sku in (instance.marketplace_child_sku, instance.marketplace_parent_sku) if sku}
    if not skus:
        return
    query = Q()
    for sku in skus:
        query |= Q(line_items_json__icontains=sku) | Q(raw_response_json__icontains=sku)
    orders = MarketplaceOrder.objects.filter(query, store=instance.store).select_related('store__marketplace').prefetch_related('vendor_pos')
    indexes = None
    for order in orders.iterator(chunk_size=200):
        if indexes is None:
            indexes = catalog_index(instance.store)
        _, grouped = associated_lines(order, indexes)
        ensure_vendor_pos(order, grouped)


@receiver(post_save, sender=StoreListing)
def associate_orders_from_listing(sender, instance, raw=False, update_fields=None, **kwargs):
    """A managed listing added after the order still binds a Vendor PO."""
    if raw or not instance.store_id:
        return
    if update_fields and not set(update_fields) & {
        'sku', 'external_variant_key', 'external_product_key', 'source_vendor_code', 'vendor_id', 'store',
    }:
        return
    from scrapers.file_registry import file_vendor
    if not file_vendor(instance.source_vendor_code):
        return
    skus = {sku for sku in (instance.sku, instance.external_variant_key, instance.external_product_key) if sku}
    if not skus:
        return
    from django.db.models import Q
    from listings.vendor_orders import associated_lines, catalog_index, ensure_vendor_pos

    query = Q()
    for sku in skus:
        query |= Q(line_items_json__icontains=sku) | Q(raw_response_json__icontains=sku)
    orders = MarketplaceOrder.objects.filter(query, store=instance.store).select_related(
        'store__marketplace',
    ).prefetch_related('vendor_pos')
    indexes = None
    for order in orders.iterator(chunk_size=200):
        if indexes is None:
            indexes = catalog_index(instance.store)
        _, grouped = associated_lines(order, indexes)
        ensure_vendor_pos(order, grouped)
