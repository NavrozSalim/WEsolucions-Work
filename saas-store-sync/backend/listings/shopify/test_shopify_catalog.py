"""Shopify as its own store: connection check, product match, price and stock push."""
from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from catalog.models import ProductMapping
from listings.shopify import catalog as shop
from listings.shopify.client import ShopifyError
from marketplace.models import Marketplace
from products.models import Product
from stores.models import Store
from vendor.models import Vendor

User = get_user_model()
GQL = "listings.shopify.catalog._gql"


def _variant(vid, *, sku="SKU", price="10.00", product="1", item=None, tracked=True, available=5):
    level = None if available is None else {"quantities": [{"name": "available", "quantity": available}]}
    return {
        "id": f"gid://shopify/ProductVariant/{vid}",
        "sku": sku,
        "title": "Default Title",
        "price": price,
        "product": {"id": f"gid://shopify/Product/{product}", "title": f"Product {product}", "handle": "h", "status": "ACTIVE"},
        "inventoryItem": {
            "id": f"gid://shopify/InventoryItem/{item or vid}",
            "tracked": tracked,
            "inventoryLevel": level,
        },
    }


class FakeShop:
    """Answers the adapter's GraphQL calls and records every write."""

    def __init__(self, variants, *, set_errors=None, scopes=None, locations=None):
        self.variants = {v["id"]: v for v in variants}
        self.calls = []
        self.set_errors = set_errors  # callable(batch_quantities) -> list of userErrors
        self.scopes = scopes if scopes is not None else ["write_products", "write_inventory", "read_locations"]
        self.locations = locations if locations is not None else [
            {"id": "gid://shopify/Location/77", "name": "Warehouse", "isActive": True},
        ]

    def __call__(self, store, query, variables=None):
        variables = variables or {}
        self.calls.append((query, variables))
        if "VariantsForPush" in query:
            return {"nodes": [self.variants.get(i) for i in variables["ids"]]}
        if "VariantsPage" in query:
            return {"productVariants": {"nodes": list(self.variants.values()),
                                        "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if "ShopifyConnection" in query:
            return {"shop": {"name": "Test Shop", "myshopifyDomain": "t.myshopify.com", "currencyCode": "AUD"},
                    "currentAppInstallation": {"accessScopes": [{"handle": s} for s in self.scopes]}}
        if "ShopifyLocations" in query:
            return {"locations": {"nodes": self.locations}}
        if "VariantBySku" in query:
            wanted = variables["query"].split('"')[1].lower()
            return {"productVariants": {"nodes": [
                {"id": v["id"], "sku": v["sku"]} for v in self.variants.values() if v["sku"].lower() == wanted
            ]}}
        if "PushVariantPrices" in query:
            return {"productVariantsBulkUpdate": {"productVariants": [], "userErrors": []}}
        if "PushStock" in query:
            errs = self.set_errors(variables["input"]["quantities"]) if self.set_errors else []
            return {"inventorySetQuantities": {"inventoryAdjustmentGroup": None if errs else {"id": "g"},
                                               "userErrors": errs}}
        if "StockAtLocation" in query:
            return {"inventoryActivate": {"inventoryLevel": {"id": "l"}, "userErrors": []}}
        raise AssertionError(f"unexpected query: {query[:60]}")

    def writes(self, name):
        return [v for q, v in self.calls if name in q]


def _store(location="77"):
    return MagicMock(pk=None, shopify_location_id=location, name="Shop")


class PushPriceStockTests(SimpleTestCase):
    def test_only_changed_values_are_sent(self):
        fake = FakeShop([
            _variant(1, sku="A", price="10.00", product="p1", available=5),   # unchanged
            _variant(2, sku="B", price="10.00", product="p1", available=5),   # price only
            _variant(3, sku="C", price="20.00", product="p2", available=1),   # stock only
        ])
        with patch(GQL, side_effect=fake):
            res = shop.push_price_stock(_store(), [("1", Decimal("10"), 5), ("2", Decimal("12.5"), 5), ("3", Decimal("20"), 9)])
        self.assertEqual(res["ok"], {"1", "2", "3"})
        self.assertEqual(res["failed"], [])
        self.assertEqual(res["unchanged"], 1)
        prices = fake.writes("PushVariantPrices")
        self.assertEqual(len(prices), 1)
        self.assertEqual(prices[0]["productId"], "gid://shopify/Product/p1")
        self.assertEqual(prices[0]["variants"], [{"id": "gid://shopify/ProductVariant/2", "price": "12.50"}])
        stock = fake.writes("PushStock")
        self.assertEqual(len(stock), 1)
        qty = stock[0]["input"]["quantities"]
        self.assertEqual(qty, [{
            "inventoryItemId": "gid://shopify/InventoryItem/3",
            "locationId": "gid://shopify/Location/77",
            "quantity": 9,
            "changeFromQuantity": None,
        }])
        self.assertEqual(stock[0]["input"]["name"], "available")
        self.assertTrue(stock[0]["idempotencyKey"])

    def test_untracked_item_gets_tracking_and_not_stocked_item_is_activated(self):
        fake = FakeShop([
            _variant(1, sku="A", price="10.00", tracked=False, available=0),
            _variant(2, sku="B", price="10.00", available=None),
        ])
        with patch(GQL, side_effect=fake):
            res = shop.push_price_stock(_store(), [("1", Decimal("10"), 4), ("2", Decimal("10"), 3)])
        self.assertEqual(res["ok"], {"1", "2"})
        prices = fake.writes("PushVariantPrices")
        self.assertEqual(prices[0]["variants"], [{"id": "gid://shopify/ProductVariant/1", "inventoryItem": {"tracked": True}}])
        activate = fake.writes("StockAtLocation")
        self.assertEqual(len(activate), 1)
        self.assertEqual(activate[0]["available"], 3)
        self.assertEqual(activate[0]["inventoryItemId"], "gid://shopify/InventoryItem/2")

    def test_missing_variant_fails_and_dry_run_writes_nothing(self):
        fake = FakeShop([_variant(1, sku="A", price="10.00", available=5)])
        with patch(GQL, side_effect=fake):
            res = shop.push_price_stock(_store(), [("1", Decimal("11"), 5), ("999", Decimal("5"), 1)], dry_run=True)
        self.assertEqual(res["ok"], {"1"})
        self.assertEqual([f["sku"] for f in res["failed"]], ["999"])
        self.assertEqual(res["changes"][0]["price_to"], "11.00")
        self.assertFalse(fake.writes("PushVariantPrices"))
        self.assertFalse(fake.writes("PushStock"))

    def test_bad_row_in_stock_batch_is_retried_alone(self):
        def errors(quantities):
            if len(quantities) > 1 or quantities[0]["inventoryItemId"].endswith("/2"):
                return [{"code": "INVALID", "field": ["input", "quantities", "0"], "message": "nope"}]
            return []
        fake = FakeShop([_variant(1, sku="A", available=1), _variant(2, sku="B", available=1)], set_errors=errors)
        with patch(GQL, side_effect=fake):
            res = shop.push_price_stock(_store(), [("1", Decimal("10"), 3), ("2", Decimal("10"), 4)])
        self.assertEqual(res["ok"], {"1"})
        self.assertEqual(res["failed"][0]["sku"], "2")
        self.assertIn("nope", res["failed"][0]["error"])

    def test_stop_before_writes_reports_nothing_as_pushed(self):
        fake = FakeShop([_variant(1, sku="A", price="10.00", available=1)])
        calls = {"n": 0}

        def abort():
            calls["n"] += 1
            return calls["n"] > 1  # let the read through, stop before the writes

        with patch(GQL, side_effect=fake):
            res = shop.push_price_stock(_store(), [("1", Decimal("12"), 3)], should_abort=abort)
        self.assertTrue(res["cancelled"])
        self.assertEqual(res["ok"], set())


class ConnectionCheckTests(SimpleTestCase):
    def test_missing_permissions_are_named(self):
        fake = FakeShop([], scopes=["read_products"])
        with patch(GQL, side_effect=fake):
            res = shop.check_connection(_store(location=""))
        self.assertFalse(res["ok"])
        self.assertEqual(res["missing_scopes"], ["write_products", "write_inventory", "read_locations"])

    def test_several_locations_need_a_choice(self):
        fake = FakeShop([], locations=[
            {"id": "gid://shopify/Location/1", "name": "A", "isActive": True},
            {"id": "gid://shopify/Location/2", "name": "B", "isActive": True},
        ])
        with patch(GQL, side_effect=fake):
            res = shop.check_connection(_store(location=""))
            self.assertFalse(res["ok"])
            self.assertIn("Choose", res["message"])
            self.assertEqual([loc["id"] for loc in res["locations"]], ["1", "2"])
            res = shop.check_connection(_store(location="2"))
            self.assertTrue(res["ok"])

    def test_single_location_is_picked(self):
        fake = FakeShop([])
        store = _store(location="")
        with patch(GQL, side_effect=fake):
            self.assertEqual(shop.resolve_location_id(store), "77")
        self.assertEqual(store.shopify_location_id, "77")


class ThrottleRetryTests(SimpleTestCase):
    def test_throttled_call_is_retried(self):
        from listings.shopify import client

        throttled = MagicMock(status_code=200)
        throttled.json.return_value = {
            "errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
            "extensions": {"cost": {"requestedQueryCost": 10,
                                    "throttleStatus": {"currentlyAvailable": 0, "restoreRate": 100}}},
        }
        ok = MagicMock(status_code=200)
        ok.json.return_value = {"data": {"shop": {"name": "x"}}}
        store = MagicMock(shopify_shop_domain="t.myshopify.com")
        with patch.object(client, "get_access_token", return_value="tok"), \
                patch.object(client.requests, "post", side_effect=[throttled, ok]) as post, \
                patch.object(client.time, "sleep") as sleep:
            data = client.graphql(store, "query { shop { name } }", api_version="2026-04")
        self.assertEqual(data, {"shop": {"name": "x"}})
        self.assertEqual(post.call_count, 2)
        self.assertIn("/admin/api/2026-04/graphql.json", post.call_args[0][0])
        sleep.assert_called_once()


@override_settings(ENCRYPTION_KEY=Fernet.generate_key().decode())
class ShopifyStoreTests(TestCase):
    def setUp(self):
        self.mp, _ = Marketplace.objects.get_or_create(code="shopify", defaults={"name": "Shopify"})
        self.vendor = Vendor.objects.get(code="amazonau")
        self.user = User.objects.create_user(username="sh", email="sh@example.com", password="pw12345")
        self.store = Store.objects.create(
            user=self.user, name="My Shopify", region="AU", api_token="", marketplace=self.mp,
            shopify_shop_domain="t.myshopify.com", shopify_client_id="cid", shopify_client_secret="sec",
            shopify_location_id="77", connection_status="connected",
        )

    def _pm(self, vendor_sku, child, *, price="15.00", stock=4, marketplace_id=None):
        product = Product.objects.create(owner=self.user, vendor=self.vendor, vendor_sku=vendor_sku)
        return ProductMapping.objects.create(
            store=self.store, product=product, marketplace_child_sku=child, marketplace_id=marketplace_id,
            store_price=Decimal(price), store_stock=stock, sync_status="scraped",
        )

    def test_kind_and_adapter(self):
        from stores.credentials import marketplace_kind
        from store_adapters import get_adapter
        from store_adapters.shopify_adapter import ShopifyAdapter

        self.assertEqual(marketplace_kind(self.mp), "shopify")
        self.assertIsInstance(get_adapter(self.store), ShopifyAdapter)
        self.assertTrue(shop.store_is_shopify(self.store))

    def test_match_links_by_sku_skips_duplicates_and_previews(self):
        a = self._pm("V1", "SKU-A", price="15.00", stock=4)
        b = self._pm("V2", "SKU-B")
        c = self._pm("V3", "SKU-DUP")
        d = self._pm("V4", "NOT-THERE")
        fake = FakeShop([
            _variant(11, sku="sku-a", price="15.00", available=1),
            _variant(12, sku="SKU-B", price="15.00", available=4),
            _variant(13, sku="SKU-DUP"),
            _variant(14, sku="SKU-DUP"),
            _variant(15, sku="ONLY-IN-SHOPIFY"),
        ])
        with patch(GQL, side_effect=fake):
            res = shop.match_store_catalog(self.store)
        a.refresh_from_db(); b.refresh_from_db(); c.refresh_from_db(); d.refresh_from_db()
        self.assertEqual((a.marketplace_id, b.marketplace_id), ("11", "12"))
        self.assertIsNone(c.marketplace_id)
        self.assertEqual(res["matched"], 2)
        self.assertEqual(res["duplicate_sku_count"], 1)
        self.assertEqual(res["catalog_not_in_shopify"], 2)
        self.assertEqual(res["stock_changes"], 1)  # SKU-A: 1 -> 4
        self.assertEqual(res["price_changes"], 0)
        self.assertIn("ONLY-IN-SHOPIFY", res["shopify_not_in_catalog_sample"])
        self.assertFalse(fake.writes("PushStock"))

    def test_bulk_adapter_push_uses_variant_ids(self):
        from store_adapters.shopify_adapter import ShopifyAdapter

        fake = FakeShop([_variant(11, sku="SKU-A", price="10.00", available=1)])
        with patch(GQL, side_effect=fake):
            res = ShopifyAdapter(self.store).update_products_bulk([("11", Decimal("15"), 4, None, None)])
        self.assertEqual(res["ok"], {"11"})
        self.assertEqual(len(fake.writes("PushVariantPrices")), 1)
        self.assertEqual(len(fake.writes("PushStock")), 1)

    def test_export_lists_only_products_not_in_catalog(self):
        self._pm("V1", "SKU-A", marketplace_id="11")
        fake = FakeShop([_variant(11, sku="SKU-A"), _variant(12, sku="NEW-1", price="9.50", available=2)])
        with patch(GQL, side_effect=fake):
            rows, complete = shop.export_rows(self.store)
        self.assertTrue(complete)
        self.assertEqual(len(rows), 1)
        row = dict(zip(shop.EXPORT_HEADERS, rows[0]))
        self.assertEqual(row["Marketplace Child SKU"], "NEW-1")
        self.assertEqual(row["Marketplace ID"], "12")
        self.assertEqual(row["Store Name"], "My Shopify")
        self.assertEqual(row["Shopify Price"], "9.50")
        self.assertEqual(row["Vendor Name"], "")

    def test_create_store_through_api_checks_the_connection(self):
        client = APIClient()
        client.force_authenticate(self.user)
        body = {
            "name": "Second Shop",
            "region": "AU",
            "management_mode": "inventory_only",
            "marketplace_id": str(self.mp.id),
            "shopify_shop_domain": "https://admin.shopify.com/store/second-shop",
            "shopify_client_id": "cid2",
            "shopify_client_secret": "sec2",
            "shopify_location_id": "",
            "sync_schedule": {"enabled": True, "run_times": ["10:00"], "timezone": "Australia/Sydney"},
        }
        with patch("stores.credentials.verify_shopify_connection", return_value=(True, "ok")) as verify:
            resp = client.post("/api/v1/stores/", body, format="json")
        self.assertEqual(resp.status_code, 201, resp.content)
        store = Store.objects.get(name="Second Shop")
        self.assertEqual(store.shopify_shop_domain, "second-shop.myshopify.com")
        self.assertEqual(store.shopify_client_secret, "sec2")
        self.assertFalse(store.shopify_enabled)  # no order copy into the same shop
        self.assertTrue(verify.called)

        with patch("stores.credentials.verify_shopify_connection", return_value=(False, "bad secret")):
            body["name"] = "Third Shop"
            resp = client.post("/api/v1/stores/", body, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("bad secret", str(resp.content))
        self.assertFalse(Store.objects.filter(name="Third Shop").exists())

    def test_create_requires_myshopify_domain(self):
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post("/api/v1/stores/", {
            "name": "Bad", "region": "AU", "marketplace_id": str(self.mp.id),
            "shopify_shop_domain": "www.example.com", "shopify_client_id": "c", "shopify_client_secret": "s",
            "sync_schedule": {"enabled": True, "run_times": ["10:00"], "timezone": "Australia/Sydney"},
        }, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertIn("myshopify.com", str(resp.content))

    def test_settings_save_without_shopify_fields_does_not_retest(self):
        client = APIClient()
        client.force_authenticate(self.user)
        with patch("stores.credentials.verify_shopify_connection") as verify:
            resp = client.patch(f"/api/v1/stores/{self.store.id}/", {"name": "Renamed Shop"}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        verify.assert_not_called()
        self.store.refresh_from_db()
        self.assertEqual(self.store.shopify_client_secret, "sec")

    def test_match_endpoint(self):
        client = APIClient()
        client.force_authenticate(self.user)
        self._pm("V1", "SKU-A")
        fake = FakeShop([_variant(11, sku="SKU-A", price="15.00", available=4)])
        with patch(GQL, side_effect=fake):
            resp = client.post(f"/api/v1/stores/{self.store.id}/shopify-match/", {}, format="json")
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["matched"], 1)

    def test_shopify_actions_refuse_other_stores(self):
        reverb, _ = Marketplace.objects.get_or_create(code="reverb", defaults={"name": "Reverb"})
        other = Store.objects.create(user=self.user, name="R", region="USA", api_token="t", marketplace=reverb)
        client = APIClient()
        client.force_authenticate(self.user)
        resp = client.post(f"/api/v1/stores/{other.id}/shopify-match/", {}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_manual_sync_pushes_matched_rows(self):
        from sync.tasks import _execute_store_push_listings_only

        pm = self._pm("V1", "SKU-A", price="15.00", stock=4, marketplace_id="11")
        unmatched = self._pm("V2", "SKU-B")
        fake = FakeShop([_variant(11, sku="SKU-A", price="10.00", available=1)])
        with patch(GQL, side_effect=fake):
            _execute_store_push_listings_only(str(self.store.id))
        pm.refresh_from_db()
        unmatched.refresh_from_db()
        self.assertEqual(pm.sync_status, "synced")
        self.assertEqual(unmatched.sync_status, "scraped")  # no variant id yet: left for Match products
        self.assertEqual(fake.writes("PushVariantPrices")[0]["variants"][0]["price"], "15.00")
        self.assertEqual(fake.writes("PushStock")[0]["input"]["quantities"][0]["quantity"], 4)
