"""Shopify store adapter: price and stock push for a Shopify store.

The listing id is the numeric Shopify variant id (``ProductMapping.marketplace_id``).
Credentials are the store's Shopify fields (shop domain, Client ID, Client secret);
``Store.api_token`` is not used. Creating products comes in a later phase.
"""
from __future__ import annotations

from listings.shopify import catalog as shopify_catalog
from listings.shopify.client import ShopifyError

from .base import BaseStoreAdapter


class ShopifyAdapter(BaseStoreAdapter):
    def __init__(self, store):
        self.store = store
        self._token = None
        self.last_inventory_warning = None

    def validate_connection(self):
        return bool(shopify_catalog.check_connection(self.store).get("ok"))

    def test_shopify_connection(self) -> dict:
        return shopify_catalog.check_connection(self.store)

    def lookup_listing_by_sku(self, sku):
        try:
            return shopify_catalog.lookup_variant_id_by_sku(self.store, sku)
        except ShopifyError:
            return None

    def update_products_bulk(self, items, *, on_batch_progress=None, should_abort=None):
        """``items``: ``(listing_id, price, stock, rrp, list_price)`` tuples (rrp/list_price unused)."""
        rows = [(it[0], it[1], it[2]) for it in (items or [])]
        progress = None
        if on_batch_progress:
            def progress(done, total):
                on_batch_progress(done, total, done, total, ())
        res = shopify_catalog.push_price_stock(
            self.store, rows, should_abort=should_abort, on_progress=progress,
        )
        return {"ok": {str(k) for k in res["ok"]}, "failed": res["failed"], "cancelled": res["cancelled"]}

    def update_product(self, external_id, **kwargs):
        res = shopify_catalog.push_price_stock(
            self.store, [(external_id, kwargs.get("price"), kwargs.get("stock"))],
        )
        if res["failed"]:
            raise ShopifyError(res["failed"][0]["error"])
        return True

    def update_inventory(self, external_id, stock):
        return self.update_product(external_id, stock=stock)

    def delete_product(self, external_id):
        """Removing a row from the catalog sets its Shopify stock to 0; the product stays."""
        return self.update_product(external_id, stock=0)

    def create_product(self, sku, title, price, stock, **kwargs):
        raise ShopifyError("Creating Shopify products is not available yet. Create it in Shopify, then Match products.")
