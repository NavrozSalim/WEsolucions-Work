"""Tests for managed-store Excel exports."""
from django.contrib.auth import get_user_model
from django.test import TestCase
from openpyxl import load_workbook
from rest_framework.test import APIClient
import io

from marketplace.models import Marketplace
from stores.models import Store

from listings.export_xlsx import build_orders_xlsx
from listings.models import MarketplaceOrder, OrderShipment, OrderStatus


class OrdersExportXlsxTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.user = User.objects.create_user(username="ex", email="ex@example.com", password="pw")
        self.mp, _ = Marketplace.objects.get_or_create(
            code="reverb",
            defaults={"name": "Reverb"},
        )
        self.store = Store.objects.create(
            user=self.user,
            name="IQ",
            region="USA",
            marketplace=self.mp,
            management_mode="full_store",
        )

    def test_orders_export_includes_customer_address_and_tracking(self):
        order = MarketplaceOrder.objects.create(
            user=self.user,
            store=self.store,
            external_order_key="26084333",
            invoice_number="26084333",
            status=OrderStatus.SHIPPING_COMPLETE,
            shipping_status="submitted",
            total_amount_cents=1747,
            environment="production",
            customer_info_json={
                "firstName": "Christopher",
                "lastName": "Emerson",
                "email": "chris@example.com",
                "phone": "555-0100",
            },
            line_items_json=[
                {
                    "title": "Cable Adapter",
                    "quantity": 1,
                    "priceCents": 1499,
                    "sku": "CAB-1",
                }
            ],
            raw_response_json={
                "status": "shipped",
                "shipping": {
                    "status": "shipped",
                    "carrier": "USPS",
                    "trackingNumber": "9400TRACK",
                    "trackingUrl": "https://track.example/9400TRACK",
                    "method": "Priority",
                    "address": {
                        "line1": "12 Main St",
                        "line2": "Apt 4",
                        "city": "Austin",
                        "state": "TX",
                        "postcode": "78701",
                        "country": "US",
                    },
                },
                "totals": {
                    "subtotalCents": 1499,
                    "shippingCents": 248,
                    "taxCents": 0,
                    "totalCents": 1747,
                    "currency": "USD",
                },
            },
        )
        OrderShipment.objects.create(
            order=order,
            carrier="USPS",
            tracking_number="APP-TRACK-1",
            tracking_url="https://app.example/track/1",
            status="submitted",
        )

        content = build_orders_xlsx([order], self.store)
        wb = load_workbook(io.BytesIO(content))
        ws = wb.active
        headers = [c.value for c in ws[1]]
        self.assertIn("Email", headers)
        self.assertIn("Ship address 1", headers)
        self.assertIn("Tracking (marketplace)", headers)
        self.assertIn("Tracking (submitted)", headers)
        self.assertIn("Vendor URL", headers)

        row = [c.value for c in ws[2]]
        data = dict(zip(headers, row))
        self.assertEqual(data["Order ID"], "26084333")
        self.assertEqual(data["Buyer Name"], "Christopher Emerson")
        self.assertEqual(data["Email"], "chris@example.com")
        self.assertEqual(data["Phone"], "555-0100")
        self.assertEqual(data["Ship address 1"], "12 Main St")
        self.assertEqual(data["Ship city"], "Austin")
        self.assertEqual(data["Ship postcode"], "78701")
        self.assertEqual(data["Title"], "Cable Adapter")
        self.assertEqual(data["SKU"], "CAB-1")
        self.assertEqual(data["Quantity"], 1)
        self.assertEqual(data["Carrier (marketplace)"], "USPS")
        self.assertEqual(data["Tracking (marketplace)"], "9400TRACK")
        self.assertEqual(data["Tracking (submitted)"], "APP-TRACK-1")
        self.assertEqual(data["Order total"], 17.47)


class OrdersExportDaysTests(TestCase):
    """The date filter of an AU store whose marketplace sends the time in UTC: the days are Sydney days."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="au", email="au@example.com", password="pw")
        lasoo = Marketplace.objects.get_or_create(code="lasoo", defaults={"name": "Lasoo"})[0]
        self.store = Store.objects.create(user=self.user, name="AU Shop", region="AU", marketplace=lasoo,
                                          management_mode="full_store")
        self.c = APIClient()
        self.c.force_authenticate(self.user)
        for key, created, paid in (
            ("A", "2026-12-14T12:30:00Z", "2026-12-14T12:31:00Z"),   # 23:30 on the 14th in Sydney
            ("B", "2026-12-14T21:00:00Z", "2026-12-14T21:05:00Z"),   # 08:00 on the 15th in Sydney
            ("C", "2026-12-15", None),                               # an orders file gives the day only
            ("D", "2026-12-15T13:30:00Z", None),                     # 00:30 on the 16th in Sydney
        ):
            MarketplaceOrder.objects.create(
                user=self.user, store=self.store, external_order_key=key, invoice_number=key, status=OrderStatus.PAID,
                environment="production", raw_response_json={"createdAt": created, "paidAt": paid})

    def export(self, **params):
        return self.c.get(f"/api/v1/stores/{self.store.id}/orders/export/", params)

    def rows(self, res):
        ws = load_workbook(io.BytesIO(res.content)).active
        head = [c.value for c in ws[1]]
        return {r["Invoice"]: (r["Date"], r["Paid at"])
                for r in (dict(zip(head, row)) for row in ws.iter_rows(min_row=2, values_only=True))}

    def test_the_days_are_the_stores_own(self):
        res = self.export(date_from="2026-12-15", date_to="2026-12-15")
        self.assertEqual(self.rows(res), {"B": ("12/15/2026", "12/15/2026"), "C": ("12/15/2026", None)})
        self.assertIn('filename="orders_AU_Shop_15_Dec_2026.xlsx"', res["Content-Disposition"])

    def test_without_days_every_order_is_in_the_file(self):
        res = self.export()
        self.assertEqual({key: day for key, (day, _paid) in self.rows(res).items()},
                         {"A": "12/14/2026", "B": "12/15/2026", "C": "12/15/2026", "D": "12/16/2026"})
        self.assertIn('filename="orders_AU_Shop.xlsx"', res["Content-Disposition"])

    def test_name_has_the_status_and_the_days(self):
        res = self.export(status="paid", date_from="2026-12-01", date_to="2026-12-31")
        self.assertIn('filename="orders_AU_Shop_paid_1_Dec_2026_to_31_Dec_2026.xlsx"', res["Content-Disposition"])

    def test_the_page_knows_the_stores_time_zone(self):
        row = next(s for s in self.c.get("/api/v1/catalog/stores/").data if s["name"] == "AU Shop")
        self.assertEqual(row["timezone"], "Australia/Sydney")
