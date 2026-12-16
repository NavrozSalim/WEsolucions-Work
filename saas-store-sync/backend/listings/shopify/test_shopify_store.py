"""Managed Shopify store: create listings, link existing ones, pull orders, send tracking."""
from __future__ import annotations

import json
from decimal import Decimal
from unittest.mock import patch

from cryptography.fernet import Fernet
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

from listings import listing_service, order_service, shipping_service
from listings.errors import MarketplaceError
from listings.models import ListingStatus, MarketplaceOrder, OrderStatus, StoreListing
from listings.shopify import products as shopify_products
from listings.shopify import store_orders
from marketplace.models import Marketplace
from stores.models import Store

User = get_user_model()
GQL = "listings.shopify.catalog._gql"
ORDERS_GQL = "listings.shopify.orders.graphql"


class FakeShopify:
    """Answers the GraphQL calls of the managed-store code and records them."""

    def __init__(self, *, existing=None, orders=None, fulfillment_open=True):
        self.existing = existing or {}  # sku -> (variant id, product id)
        self.orders = orders or []
        self.fulfillment_open = fulfillment_open
        self.calls = []
        self.variants = {}  # variant gid -> variant row for the price/stock push

    def __call__(self, store, query, variables=None, **_kw):
        variables = variables or {}
        self.calls.append((query, variables))
        if "ListingBySku" in query:
            sku = variables["query"].split('"')[1]
            hit = self.existing.get(sku)
            if not hit:
                return {"productVariants": {"nodes": []}}
            vid, pid = hit
            return {"productVariants": {"nodes": [{
                "id": f"gid://shopify/ProductVariant/{vid}", "sku": sku,
                "product": {"id": f"gid://shopify/Product/{pid}", "title": "T", "status": "ACTIVE", "handle": "h"},
            }]}}
        if "CreateProduct" in query:
            variants = variables["input"]["variants"]
            return {"productSet": {"product": {
                "id": "gid://shopify/Product/900", "handle": "new", "status": variables["input"]["status"],
                "variants": {"nodes": [
                    {"id": f"gid://shopify/ProductVariant/{901 + i}", "sku": v["sku"]} for i, v in enumerate(variants)
                ]},
            }, "userErrors": []}}
        if "Publications" in query:
            return {"publications": {"nodes": [{"id": "gid://shopify/Publication/1", "name": "Online Store"}]}}
        if "publishablePublish" in query:
            return {"publishablePublish": {"userErrors": []}}
        if "VariantsForPush" in query:
            return {"nodes": [self.variants.get(i) for i in variables["ids"]]}
        if "PushVariantPrices" in query:
            return {"productVariantsBulkUpdate": {"productVariants": [], "userErrors": []}}
        if "PushStock" in query:
            return {"inventorySetQuantities": {"inventoryAdjustmentGroup": {"id": "g"}, "userErrors": []}}
        if "ProductStatus" in query:
            return {"productUpdate": {"product": {"id": "p", "status": "DRAFT"}, "userErrors": []}}
        if "ShopOrders" in query:
            return {"orders": {"nodes": self.orders, "pageInfo": {"hasNextPage": False, "endCursor": None}}}
        if "OrderFulfillmentOrders" in query:
            nodes = []
            if self.fulfillment_open:
                nodes = [{"id": "gid://shopify/FulfillmentOrder/5", "status": "OPEN", "lineItems": {"nodes": [
                    {"id": "gid://shopify/FulfillmentOrderLineItem/6", "remainingQuantity": 2},
                ]}}]
            return {"order": {"id": variables["id"], "fulfillmentOrders": {"nodes": nodes}}}
        if "FulfillmentCreate" in query:
            return {"fulfillmentCreate": {"fulfillment": {"id": "f", "status": "SUCCESS"}, "userErrors": []}}
        raise AssertionError(f"unexpected query: {query[:80]}")

    def named(self, name):
        return [v for q, v in self.calls if name in q]

    def add_variant(self, vid, *, sku, price="10.00", compare=None, available=1, product="900"):
        self.variants[f"gid://shopify/ProductVariant/{vid}"] = {
            "id": f"gid://shopify/ProductVariant/{vid}", "sku": sku, "title": "Default Title",
            "price": price, "compareAtPrice": compare,
            "product": {"id": f"gid://shopify/Product/{product}", "title": "P", "handle": "h", "status": "ACTIVE"},
            "inventoryItem": {"id": f"gid://shopify/InventoryItem/{vid}", "tracked": True,
                              "inventoryLevel": {"quantities": [{"name": "available", "quantity": available}]}},
        }


def _order_node(num, *, source="web", attrs=None, financial="PAID", fulfillment="UNFULFILLED", cancelled=None):
    return {
        "id": f"gid://shopify/Order/{num}", "name": f"#{num}", "createdAt": "2026-12-15T01:00:00Z",
        "updatedAt": "2026-12-15T02:00:00Z", "cancelledAt": cancelled, "sourceName": source, "tags": [],
        "displayFinancialStatus": financial, "displayFulfillmentStatus": fulfillment, "currencyCode": "AUD",
        "customAttributes": attrs or [],
        "totalPriceSet": {"shopMoney": {"amount": "59.90", "currencyCode": "AUD"}},
        "subtotalPriceSet": {"shopMoney": {"amount": "49.90"}},
        "totalShippingPriceSet": {"shopMoney": {"amount": "10.00"}},
        "totalTaxSet": {"shopMoney": {"amount": "5.45"}},
        "shippingLines": {"nodes": [{"title": "Standard"}]},
        "email": "buyer@example.com", "phone": "",
        "customer": {"firstName": "Sam", "lastName": "Lee", "email": "buyer@example.com", "phone": ""},
        "shippingAddress": {"name": "Sam Lee", "address1": "1 Main St", "address2": "", "city": "Sydney",
                            "provinceCode": "NSW", "zip": "2000", "countryCodeV2": "AU", "phone": "0400000000"},
        "lineItems": {"nodes": [{
            "id": "gid://shopify/LineItem/11", "name": "Tee - M", "title": "Tee", "quantity": 2, "sku": "TEE-M",
            "variantTitle": "M", "variant": {"id": "gid://shopify/ProductVariant/901", "product": {"id": "gid://shopify/Product/900"}},
            "image": None,
            "originalUnitPriceSet": {"shopMoney": {"amount": "24.95"}},
            "discountedTotalSet": {"shopMoney": {"amount": "49.90"}},
        }]},
    }


@override_settings(ENCRYPTION_KEY=Fernet.generate_key().decode())
class ManagedShopifyTests(TestCase):
    def setUp(self):
        self.mp, _ = Marketplace.objects.get_or_create(code="shopify", defaults={"name": "Shopify"})
        self.user = User.objects.create_user(username="ms", email="ms@example.com", password="pw12345")
        self.store = Store.objects.create(
            user=self.user, name="Managed Shopify", region="AU", api_token="", marketplace=self.mp,
            management_mode="full_store", shopify_shop_domain="m.myshopify.com", shopify_client_id="cid",
            shopify_client_secret="sec", shopify_location_id="77", connection_status="connected",
        )

    def _create(self, sku, *, parent=None, size=None, **extra):
        data = {
            "sku": sku, "product_key": parent or sku, "title": f"Tee {sku}", "description": "Soft tee.\n\nCotton.",
            "brand": "MyBrand", "category": "T-Shirts", "image_urls": "https://img.example.com/a.jpg",
            "inventory": 4, "sale_price": "24.95", "original_price": "29.95", "tags": "summer; cotton",
        }
        if size:
            data.update({"option_1_name": "Size", "option_1_value": size})
        data.update(extra)
        return listing_service.create(self.user, self.store, data)

    # ------------------------------------------------------------------ listings

    def test_validation_rules(self):
        errs = shopify_products.validate_listing({"sku": "A", "title": "", "sale_price": "0", "option_4_name": "X", "option_4_value": "Y"})
        text = " ".join(errs)
        self.assertIn("Title is required", text)
        self.assertIn("more than 0", text)
        self.assertIn("at most 3 options", text)
        errs = shopify_products.validate_listing({"sku": "A-M", "product_key": "A", "title": "T", "sale_price": "5"})
        self.assertTrue(any("Option 1 Name" in e for e in errs))

    def test_saved_listing_keeps_compare_at_tags_and_status(self):
        listing = self._create("SOLO", publish_status="live")
        self.assertEqual(listing.status, ListingStatus.READY)
        self.assertEqual(listing.sale_price, Decimal("24.95"))
        self.assertEqual(listing.original_price, Decimal("29.95"))
        extras = shopify_products.parse_extras(listing)
        self.assertEqual(extras["publish_status"], "live")
        self.assertEqual(extras["tags"], "summer, cotton")

    def test_publish_creates_one_product_with_variants(self):
        m = self._create("TEE-M", parent="TEE", size="M")
        l = self._create("TEE-L", parent="TEE", size="L", sale_price="26.00", original_price="")
        fake = FakeShopify()
        with patch(GQL, side_effect=fake):
            res = listing_service.publish(self.user, self.store, [m.id])  # sibling L comes along
        self.assertTrue(res["ok"], res)
        created = fake.named("CreateProduct")
        self.assertEqual(len(created), 1)
        payload = created[0]["input"]
        self.assertEqual(payload["status"], "DRAFT")
        self.assertEqual(payload["productOptions"][0]["name"], "Size")
        self.assertEqual([v["name"] for v in payload["productOptions"][0]["values"]], ["M", "L"])
        by_sku = {v["sku"]: v for v in payload["variants"]}
        self.assertEqual(by_sku["TEE-M"]["price"], "24.95")
        self.assertEqual(by_sku["TEE-M"]["compareAtPrice"], "29.95")
        self.assertNotIn("compareAtPrice", by_sku["TEE-L"])
        self.assertEqual(by_sku["TEE-M"]["inventoryQuantities"][0]["locationId"], "gid://shopify/Location/77")
        self.assertEqual(payload["tags"], ["summer", "cotton"])
        self.assertIn("<p>Soft tee.</p>", payload["descriptionHtml"])
        self.assertEqual(payload["files"], [{"originalSource": "https://img.example.com/a.jpg", "contentType": "IMAGE"}])
        self.assertFalse(fake.named("publishablePublish"))  # draft: not put on the Online Store
        m.refresh_from_db()
        l.refresh_from_db()
        self.assertEqual(m.status, ListingStatus.UPLOADED_PRODUCTION)
        self.assertEqual(l.status, ListingStatus.UPLOADED_PRODUCTION)
        self.assertEqual(shopify_products.parse_extras(m)["product_id"], "900")
        self.assertEqual(shopify_products.parse_extras(l)["variant_id"], "902")

    def test_live_listing_is_active_and_published(self):
        listing = self._create("LIVE-1", publish_status="live")
        fake = FakeShopify()
        with patch(GQL, side_effect=fake):
            res = listing_service.publish(self.user, self.store, [listing.id])
        self.assertTrue(res["ok"], res)
        self.assertEqual(fake.named("CreateProduct")[0]["input"]["status"], "ACTIVE")
        self.assertEqual(fake.named("CreateProduct")[0]["input"]["productOptions"][0]["name"], "Title")
        self.assertEqual(len(fake.named("publishablePublish")), 1)

    def test_publish_links_existing_sku_instead_of_rebuilding(self):
        listing = self._create("OLD-1")
        fake = FakeShopify(existing={"OLD-1": ("555", "444")})
        fake.add_variant(555, sku="OLD-1", price="20.00", compare=None, available=1, product="444")
        with patch(GQL, side_effect=fake):
            res = listing_service.publish(self.user, self.store, [listing.id])
        self.assertTrue(res["ok"], res)
        self.assertFalse(fake.named("CreateProduct"))
        prices = fake.named("PushVariantPrices")
        self.assertEqual(prices[0]["variants"], [{
            "id": "gid://shopify/ProductVariant/555", "price": "24.95", "compareAtPrice": "29.95",
        }])
        self.assertEqual(fake.named("PushStock")[0]["input"]["quantities"][0]["quantity"], 4)
        listing.refresh_from_db()
        self.assertEqual(listing.status, ListingStatus.UPLOADED_PRODUCTION)
        self.assertEqual(shopify_products.parse_extras(listing)["variant_id"], "555")

    def test_push_inventory_clears_compare_at_and_skips_unknown(self):
        a = self._create("PUSH-A", original_price="")
        b = self._create("PUSH-B")
        StoreListing.objects.filter(id__in=[a.id, b.id]).update(status=ListingStatus.UPLOADED_PRODUCTION)
        extras = shopify_products.parse_extras(a)
        extras["variant_id"] = "701"
        StoreListing.objects.filter(id=a.id).update(external_data_object_json=json.dumps(extras))
        fake = FakeShopify()
        fake.add_variant(701, sku="PUSH-A", price="24.95", compare="40.00", available=4)
        with patch(GQL, side_effect=fake):
            res = listing_service.push_inventory(self.user, self.store)
        self.assertEqual(res["pushed"], 1)
        self.assertEqual(res["skipped"], 1)
        self.assertEqual(fake.named("PushVariantPrices")[0]["variants"], [{
            "id": "gid://shopify/ProductVariant/701", "compareAtPrice": None,
        }])
        a.refresh_from_db()
        b.refresh_from_db()
        self.assertEqual(a.inventory_sync_status, "synced")
        self.assertNotEqual(b.inventory_sync_status, "synced")

    def test_mapped_listing_needs_the_sku_on_shopify(self):
        fake = FakeShopify(existing={"MAP-1": ("321", "123")})
        with patch(GQL, side_effect=fake):
            listing = listing_service.create(self.user, self.store, {
                "sku": "MAP-1", "title": "Mapped", "sale_price": "10", "inventory": 1,
            }, action="mapped")
            self.assertEqual(shopify_products.parse_extras(listing)["variant_id"], "321")
            self.assertEqual(listing.status, ListingStatus.UPLOADED_PRODUCTION)
            missing = listing_service.create(self.user, self.store, {
                "sku": "NOPE", "title": "Mapped", "sale_price": "10", "inventory": 1,
            }, action="mapped")
        self.assertNotEqual(missing.status, ListingStatus.UPLOADED_PRODUCTION)

    def test_delete_sets_stock_zero_and_drafts_single_product(self):
        listing = self._create("DEL-1")
        extras = shopify_products.parse_extras(listing)
        extras.update({"variant_id": "801", "product_id": "800"})
        StoreListing.objects.filter(id=listing.id).update(
            external_data_object_json=json.dumps(extras), status=ListingStatus.UPLOADED_PRODUCTION)
        listing.refresh_from_db()
        fake = FakeShopify()
        fake.add_variant(801, sku="DEL-1", available=6, product="800")
        with patch(GQL, side_effect=fake):
            res = listing_service.delete(self.user, self.store, listing)
        self.assertTrue(res["marketplace_deleted"])
        self.assertEqual(fake.named("PushStock")[0]["input"]["quantities"][0]["quantity"], 0)
        self.assertEqual(fake.named("ProductStatus")[0]["input"]["status"], "DRAFT")
        self.assertFalse(StoreListing.objects.filter(id=listing.id).exists())

    def test_template_has_shopify_columns(self):
        from listings import csv_import

        text = csv_import.build_template_csv("create", store=self.store)
        header = text.splitlines()[0]
        self.assertIn("Tags (Optional)", header)
        self.assertIn("status (Optional)", header)
        self.assertNotIn("Option 4", header)

    # -------------------------------------------------------------------- orders

    def test_fetch_saves_orders_and_skips_copies(self):
        fake = FakeShopify(orders=[
            _order_node(1001),
            _order_node(1002, source="sellerpilot"),
            _order_node(1003, attrs=[{"key": "marketplace_order_key", "value": "reverb:9"}]),
            _order_node(1004, cancelled="2026-12-15T03:00:00Z"),
        ])
        with patch(GQL, side_effect=fake):
            res = order_service.fetch(self.user, self.store)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["fetched"], 2)
        self.assertIn("Skipped 2", res["message"])
        order = MarketplaceOrder.objects.get(store=self.store, external_order_key="1001")
        self.assertEqual(order.status, OrderStatus.PAID)
        self.assertEqual(order.invoice_number, "#1001")
        self.assertEqual(order.total_amount_cents, 5990)
        self.assertEqual(order.shopify_order_gid, "gid://shopify/Order/1001")
        self.assertEqual(order.customer_info_json["shippingAddress"]["postcode"], "2000")
        self.assertEqual(order.line_items_json[0]["sku"], "TEE-M")
        self.assertEqual(order.line_items_json[0]["priceCents"], 2495)
        cancelled = MarketplaceOrder.objects.get(store=self.store, external_order_key="1004")
        self.assertEqual(cancelled.status, OrderStatus.CANCELLED)
        self.assertFalse(MarketplaceOrder.objects.filter(external_order_key__in=["1002", "1003"]).exists())

    def test_next_fetch_starts_from_shopify_time_not_local_edits(self):
        fake = FakeShopify(orders=[_order_node(1101)])
        with patch(GQL, side_effect=fake):
            order_service.fetch(self.user, self.store)
        # A local edit later must not move the cutoff.
        MarketplaceOrder.objects.filter(external_order_key="1101").update(edits_json={"notes": "edited"})
        with patch(GQL, side_effect=fake):
            order_service.fetch(self.user, self.store)
        last_query = fake.named("ShopOrders")[-1]["query"]
        self.assertEqual(last_query, "updated_at:>='2026-12-15T00:00:00Z'")  # 02:00 less 2 hours

    def test_fetch_without_customer_access_still_loads_orders(self):
        from listings.shopify.client import ShopifyError

        fake = FakeShopify(orders=[_order_node(2001)])

        def answer(store, query, variables=None, **kw):
            if "ShopOrders" in query and "shippingAddress" in query:
                raise ShopifyError("Shopify GraphQL error: This app is not approved to access the Customer object.")
            return fake(store, query, variables, **kw)

        with patch(GQL, side_effect=answer):
            res = order_service.fetch(self.user, self.store)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["fetched"], 1)
        self.assertIn("Protected customer data", res["message"])
        self.assertIn('Shopify said: "This app is not approved to access the Customer object."', res["message"])

    def test_refused_customer_data_retries_once_with_a_fresh_token(self):
        from datetime import timedelta

        from django.utils import timezone

        from listings.shopify.client import ShopifyError

        Store.objects.filter(pk=self.store.pk).update(
            shopify_access_token="old-token", shopify_token_expires_at=timezone.now() + timedelta(hours=10))
        self.store.refresh_from_db()
        fake = FakeShopify(orders=[_order_node(2002)])
        seen_tokens = []

        def answer(store, query, variables=None, **kw):
            if "ShopOrders" in query and "shippingAddress" in query:
                seen_tokens.append(store.shopify_access_token)
                if store.shopify_access_token == "old-token":
                    raise ShopifyError("This app is not approved to access the Customer object.")
            return fake(store, query, variables, **kw)

        with patch(GQL, side_effect=answer):
            res = order_service.fetch(self.user, self.store)
        self.assertEqual(seen_tokens, ["old-token", ""])
        self.assertNotIn("Protected customer data", res["message"])
        order = MarketplaceOrder.objects.get(external_order_key="2002")
        self.assertEqual(order.customer_info_json["name"], "Sam Lee")
        self.store.refresh_from_db()
        self.assertEqual(self.store.shopify_access_token, "")

    def test_ship_sends_tracking_and_notifies_customer(self):
        fake = FakeShopify(orders=[_order_node(3001)])
        with patch(GQL, side_effect=fake):
            order_service.fetch(self.user, self.store)
        order = MarketplaceOrder.objects.get(store=self.store, external_order_key="3001")
        with patch(ORDERS_GQL, side_effect=fake):
            res = shipping_service.submit(order, tracking_number="TRK1", carrier="Australia Post")
        self.assertTrue(res["ok"], res)
        sent = fake.named("FulfillmentCreate")[0]["fulfillment"]
        self.assertTrue(sent["notifyCustomer"])
        self.assertEqual(sent["trackingInfo"], {"number": "TRK1", "company": "Australia Post"})
        order.refresh_from_db()
        self.assertEqual(order.status, OrderStatus.SHIPPING_SUBMITTED)
        self.assertEqual(order.shipments.first().status, "submitted")

    def test_ship_with_nothing_open_fails_cleanly(self):
        fake = FakeShopify(orders=[_order_node(3002)], fulfillment_open=False)
        with patch(GQL, side_effect=fake):
            order_service.fetch(self.user, self.store)
        order = MarketplaceOrder.objects.get(store=self.store, external_order_key="3002")
        with patch(ORDERS_GQL, side_effect=fake):
            res = shipping_service.submit(order, tracking_number="TRK2", carrier="")
        self.assertFalse(res["ok"])
        self.assertIn("nothing left to fulfil", res["message"])

    def test_cancel_is_left_to_shopify_admin(self):
        order = MarketplaceOrder.objects.create(
            store=self.store, user=self.user, external_order_key="4001", environment="production",
        )
        with self.assertRaises(MarketplaceError):
            order_service.cancel(order)
        self.assertEqual(order_service.cancel_reasons(self.store)["reasons"], [])

    def test_managed_store_check_requires_order_scopes(self):
        from listings.shopify import catalog as shop

        self.assertEqual(
            shop.missing_scopes(["write_products", "write_inventory", "read_locations"], managed=True),
            ["read_orders", "write_merchant_managed_fulfillment_orders"],
        )
        self.assertEqual(
            shop.missing_scopes(["write_products", "write_inventory", "read_locations", "write_orders",
                                 "write_merchant_managed_fulfillment_orders"], managed=True),
            [],
        )


class BuyerFromOrderTests(TestCase):
    """Buyer details come from the order, so read_customers is not needed."""

    def test_query_does_not_ask_for_the_customer_record(self):
        self.assertNotIn("customer {", store_orders.ORDERS_QUERY)
        self.assertIn("shippingAddress", store_orders.ORDERS_QUERY)
        self.assertIn("email", store_orders.ORDERS_QUERY)

    def test_buyer_is_read_from_order_fields(self):
        node = _order_node(7001)
        node.pop("customer")
        node["shippingAddress"]["firstName"] = "Sam"
        node["shippingAddress"]["lastName"] = "Lee"
        out = store_orders.normalize_customer(node)
        self.assertEqual((out["firstName"], out["lastName"], out["name"]), ("Sam", "Lee", "Sam Lee"))
        self.assertEqual(out["email"], "buyer@example.com")
        self.assertEqual(out["phone"], "0400000000")
        self.assertEqual(out["shippingAddress"]["postcode"], "2000")

    def test_billing_name_is_used_when_there_is_no_shipping_address(self):
        node = _order_node(7002)
        node.pop("customer")
        node["shippingAddress"] = None
        node["billingAddress"] = {"name": "Ana Ruiz", "firstName": "Ana", "lastName": "Ruiz", "phone": "0411"}
        out = store_orders.normalize_customer(node)
        self.assertEqual(out["name"], "Ana Ruiz")
        self.assertEqual(out["phone"], "0411")
        self.assertNotIn("shippingAddress", out)


class TokenRequestMessageTests(TestCase):
    """The token request must explain what Shopify sent instead of showing raw HTML."""

    def _store(self):
        from types import SimpleNamespace
        return SimpleNamespace(
            shopify_shop_domain="t.myshopify.com", shopify_client_id="cid", shopify_client_secret="sec",
            shopify_access_token="", shopify_token_expires_at=None, save=lambda **kw: None,
        )

    def _resp(self, status, body="", headers=None):
        from unittest.mock import MagicMock
        r = MagicMock(status_code=status, text=body, headers=headers or {})
        r.json.side_effect = ValueError("no json")
        return r

    def _error(self, resp):
        from listings.shopify.client import ShopifyError, get_access_token
        with patch("listings.shopify.client.requests.post", return_value=resp) as post:
            with self.assertRaises(ShopifyError) as ctx:
                get_access_token(self._store())
        self.assertFalse(post.call_args.kwargs["allow_redirects"])
        return str(ctx.exception)

    def test_redirect_names_the_target_and_asks_for_myshopify_domain(self):
        msg = self._error(self._resp(301, headers={"Location": "https://www.myshop.com/admin"}))
        self.assertIn("https://www.myshop.com/admin", msg)
        self.assertIn(".myshopify.com", msg)

    def test_html_page_shows_title_not_markup(self):
        msg = self._error(self._resp(
            200, "<!DOCTYPE html><html><head><title>Shop is unavailable</title></head></html>",
            {"Content-Type": "text/html"}))
        self.assertIn("web page instead of a token", msg)
        self.assertIn("Shop is unavailable", msg)
        self.assertNotIn("<html", msg)

    def test_bot_check_page_has_plain_message(self):
        msg = self._error(self._resp(
            403, "<!DOCTYPE html><title>Verifying your connection...</title>", {"Content-Type": "text/html"}))
        self.assertIn("bot check", msg)
        self.assertNotIn("<!DOCTYPE", msg)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _blank_buyer(node):
    node = dict(node)
    node.update({"email": None, "phone": None, "customer": None, "shippingAddress": None})
    return node


@override_settings(ENCRYPTION_KEY=Fernet.generate_key().decode())
class HiddenBuyerDetailsTests(TestCase):
    """Orders fetched before Level 2 customer fields are approved get their buyer later."""

    def setUp(self):
        from datetime import timedelta
        from django.utils import timezone

        mp, _ = Marketplace.objects.get_or_create(code="shopify", defaults={"name": "Shopify"})
        self.user = User.objects.create_user(username="hb", email="hb@example.com", password="pw12345")
        self.store = Store.objects.create(
            user=self.user, name="Hidden", region="AU", api_token="", marketplace=mp,
            management_mode="full_store", shopify_shop_domain="h.myshopify.com", shopify_client_id="cid",
            shopify_client_secret="sec", shopify_location_id="77", connection_status="connected",
        )
        now = timezone.now().replace(microsecond=0)
        self.created = now - timedelta(days=3)
        self.updated = now - timedelta(days=3) + timedelta(hours=1)

    def _node(self, num, **kw):
        node = _order_node(num, **kw)
        node["createdAt"] = _iso(self.created)
        node["updatedAt"] = _iso(self.updated)
        return node

    def _fetch(self, nodes):
        fake = FakeShopify(orders=nodes)
        with patch(GQL, side_effect=fake):
            res = order_service.fetch(self.user, self.store)
        return res, fake

    def _make_newer_order(self):
        from datetime import timedelta
        from django.utils import timezone

        newer = self._node(9999)
        newer["updatedAt"] = _iso(timezone.now().replace(microsecond=0) - timedelta(minutes=10))
        return newer

    def test_empty_buyer_is_flagged_and_the_message_says_what_to_turn_on(self):
        res, _ = self._fetch([_blank_buyer(self._node(5001))])
        self.assertTrue(res["ok"], res)
        self.assertIn("Level 2", res["message"])
        order = MarketplaceOrder.objects.get(external_order_key="5001")
        self.assertTrue(order.raw_response_json["customerHidden"])
        self.assertIsNone(order.customer_info_json)

    def test_next_fetch_reaches_back_and_fills_the_buyer(self):
        from datetime import timedelta

        # A newer order saved in the same fetch moves the normal cutoff past order 5002.
        self._fetch([_blank_buyer(self._node(5002)), self._make_newer_order()])
        res, fake = self._fetch([self._node(5002)])
        query = fake.named("ShopOrders")[0]["query"]
        self.assertEqual(query, f"updated_at:>='{_iso(self.created - timedelta(minutes=5))}'")
        order = MarketplaceOrder.objects.get(external_order_key="5002")
        self.assertEqual(order.customer_info_json["name"], "Sam Lee")
        self.assertEqual(order.customer_info_json["shippingAddress"]["postcode"], "2000")
        self.assertFalse(order.raw_response_json["customerHidden"])
        self.assertNotIn("Level 2", res["message"])

    def test_refused_customer_fields_are_flagged_too(self):
        from listings.shopify.client import ShopifyError

        fake = FakeShopify(orders=[self._node(5003)])

        def answer(store, query, variables=None, **kw):
            if "ShopOrders" in query and "shippingAddress" in query:
                raise ShopifyError("This app is not approved to access the Customer object.")
            return fake(store, query, variables, **kw)

        with patch(GQL, side_effect=answer):
            res = order_service.fetch(self.user, self.store)
        self.assertTrue(res["ok"], res)
        self.assertTrue(MarketplaceOrder.objects.get(external_order_key="5003").raw_response_json["customerHidden"])

    def test_point_of_sale_order_without_buyer_is_not_re_read(self):
        self._fetch([_blank_buyer(self._node(5004, source="pos"))])
        order = MarketplaceOrder.objects.get(external_order_key="5004")
        self.assertFalse(order.raw_response_json["customerHidden"])
        from listings.shopify.store_orders import _refill_since
        self.assertIsNone(_refill_since(self.store))

    def test_order_saved_before_this_fix_is_re_read(self):
        from listings.shopify.store_orders import _refill_since

        MarketplaceOrder.objects.create(
            store=self.store, user=self.user, external_order_key="5005", environment="production",
            status=OrderStatus.PAID,
            customer_info_json={"firstName": "", "lastName": "", "name": "", "email": "", "phone": ""},
            raw_response_json={"createdAt": _iso(self.created), "updatedAt": _iso(self.updated)},
        )
        self.assertIsNotNone(_refill_since(self.store))
        self._fetch([self._node(5005)])
        order = MarketplaceOrder.objects.get(external_order_key="5005")
        self.assertEqual(order.customer_info_json["email"], "buyer@example.com")
        self.assertEqual(order.customer_info_json["shippingAddress"]["city"], "Sydney")
        self.assertIsNone(_refill_since(self.store))
