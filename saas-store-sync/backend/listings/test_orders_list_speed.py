"""The orders list reads the store's listings once per response, not once per order."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase

from marketplace.models import Marketplace
from stores.models import Store

from . import order_service
from .models import MarketplaceOrder, OrderStatus, StoreListing
from .serializers import MarketplaceOrderSerializer


class OrdersListListingLookupTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            username="speed", email="speed@example.com", password="pw",
        )
        lasoo, _ = Marketplace.objects.get_or_create(code="lasoo", defaults={"name": "Lasoo"})
        self.store = Store.objects.create(
            user=user, name="Speed", region="AU", api_token="", marketplace=lasoo,
            management_mode="full_store", lasoo_environment="staging",
        )
        StoreListing.objects.create(
            user=user, store=self.store, external_product_key="TEE-1",
            external_variant_key="TEE-1", title="Black Tee", sku="MKT-TEE-1",
            vendor_url="https://vendor.example.com/tee-1", environment="staging",
        )
        for n in range(5):
            MarketplaceOrder.objects.create(
                user=user, store=self.store, external_order_key=f"90{n}",
                invoice_number=f"90{n}", status=OrderStatus.PAID, environment="staging",
                line_items_json=[{"title": "Black Tee", "externalVariantKey": "TEE-1", "quantity": 1}],
            )

    def _orders(self):
        # The same query as the orders list view (StoreOrdersView).
        return list(
            MarketplaceOrder.objects.filter(store=self.store)
            .select_related("purchase_check", "store__marketplace")
            .prefetch_related("shipments", "trackings", "vendor_pos")
        )

    def test_list_reads_only_matching_listings_and_matches_like_before(self):
        user = self.store.user
        # Listings no order uses, plus one matched only by a title with extra spaces.
        for n in range(30):
            StoreListing.objects.create(
                user=user, store=self.store, external_product_key=f"OTHER-{n}",
                external_variant_key=f"OTHER-{n}", title=f"Other {n}", sku=f"MKT-OTHER-{n}",
                vendor_url=f"https://vendor.example.com/other-{n}", environment="staging",
            )
        StoreListing.objects.create(
            user=user, store=self.store, external_product_key="MUG-9", external_variant_key="MUG-9",
            title="Big   Blue  Mug", sku="MKT-MUG-9", vendor_url="https://vendor.example.com/mug", environment="staging",
        )
        MarketplaceOrder.objects.create(
            user=user, store=self.store, external_order_key="950", invoice_number="950",
            status=OrderStatus.PAID, environment="staging",
            line_items_json=[{"title": "big blue mug", "quantity": 1}],
        )
        orders = self._orders()
        # Whole-store result, one order at a time (no list scope).
        expected = {o.invoice_number: MarketplaceOrderSerializer(o).data["details"] for o in orders}
        real = order_service._listing_lookup_indexes
        seen = []

        def spy(store, keys=None, titles=None):
            out = real(store, keys=keys, titles=titles)
            seen.append(len({id(v) for index in out for v in index.values()}))
            return out

        with patch.object(order_service, "_listing_lookup_indexes", side_effect=spy):
            data = MarketplaceOrderSerializer(orders, many=True, context={}).data
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], 2)  # only the tee and the mug were read, not the 30 others
        for row in data:
            got = row["details"]
            want = expected[row["invoice_number"]]
            self.assertEqual(got["sourceLinks"], want["sourceLinks"])
            self.assertEqual([i["marketplaceSku"] for i in got["lineItems"]],
                             [i["marketplaceSku"] for i in want["lineItems"]])
        mug = next(r for r in data if r["invoice_number"] == "950")
        self.assertEqual(mug["details"]["sourceLinks"], ["https://vendor.example.com/mug"])

    def test_query_count_does_not_grow_with_orders(self):
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def count():
            with CaptureQueriesContext(connection) as ctx:
                MarketplaceOrderSerializer(self._orders(), many=True, context={}).data
            return len(ctx.captured_queries)

        few = count()
        for n in range(10):
            MarketplaceOrder.objects.create(
                user=self.store.user, store=self.store, external_order_key=f"80{n}",
                invoice_number=f"80{n}", status=OrderStatus.PAID, environment="staging",
                line_items_json=[{"title": "Black Tee", "externalVariantKey": "TEE-1", "quantity": 1}],
            )
        more = count()
        if more != few:
            with CaptureQueriesContext(connection) as ctx:
                MarketplaceOrderSerializer(self._orders(), many=True, context={}).data
            import collections, re
            c = collections.Counter(re.sub(r"'[^']*'|\d+", "?", q["sql"])[:160] for q in ctx.captured_queries)
            print("\n".join(f"{n} {q}" for q, n in c.most_common(6)))
        self.assertEqual(more, few)

    def test_slim_raw_keeps_only_the_source(self):
        order = MarketplaceOrder.objects.filter(store=self.store).first()
        order.raw_response_json = {"source": "order_file", "big": "x" * 5000}
        order.save(update_fields=["raw_response_json"])
        data = MarketplaceOrderSerializer(self._orders(), many=True, context={"slim_raw": True}).data
        raws = {r["invoice_number"]: r["raw_response_json"] for r in data}
        self.assertEqual(raws[order.invoice_number], {"source": "order_file"})
        self.assertTrue(all(len(str(r)) < 40 for r in raws.values()))

    def test_listing_indexes_built_once_for_many_orders(self):
        orders = list(MarketplaceOrder.objects.filter(store=self.store).select_related("store"))
        real = order_service._listing_lookup_indexes
        with patch.object(order_service, "_listing_lookup_indexes", side_effect=real) as spy:
            data = MarketplaceOrderSerializer(orders, many=True, context={}).data
        self.assertEqual(spy.call_count, 1)
        self.assertEqual(len(data), 5)
        for row in data:
            item = row["details"]["lineItems"][0]
            self.assertEqual(item["marketplaceSku"], "MKT-TEE-1")
            self.assertEqual(row["details"]["sourceLinks"], ["https://vendor.example.com/tee-1"])
