"""Managed Shopify store: pull the shop's own orders into Orders, send tracking back.

Not to be confused with ``orders.py``, which copies *other* marketplaces' orders into
a Shopify shop. Those copies are skipped here (source ``sellerpilot`` or a
``marketplace_order_key`` attribute), so one sale is never imported twice and
Auto Purchasing never buys it twice.

Cancelling or refunding is done in Shopify admin, not from this app.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from datetime import timezone as dt_timezone
from decimal import Decimal, InvalidOperation

from django.utils import timezone
from django.utils.dateparse import parse_datetime

from ..errors import MarketplaceError
from ..models import Environment, MarketplaceOrder, OrderShipment, OrderStatus
from ..order_upsert import persist_marketplace_order
from . import catalog as shop
from .client import ShopifyError, numeric_id_from_gid

logger = logging.getLogger("listings.shopify")

FIRST_SYNC_DAYS = 30
OVERLAP = timedelta(hours=2)
PAGE_SIZE = 50
MAX_PAGES = 40
COPY_SOURCE = "sellerpilot"
COPY_ATTRIBUTE = "marketplace_order_key"

# Buyer details come from the order itself (protected customer fields), not from the
# linked Customer record, which would also need the read_customers permission.
_CUSTOMER_FIELDS = """
      email
      phone
      billingAddress { name firstName lastName phone }
      shippingAddress {
        name firstName lastName company address1 address2 city province provinceCode
        zip country countryCodeV2 phone
      }
"""

_ORDERS_QUERY = """
query ShopOrders($first: Int!, $after: String, $query: String!) {
  orders(first: $first, after: $after, query: $query, sortKey: UPDATED_AT) {
    pageInfo { hasNextPage endCursor }
    nodes {
      id
      name
      createdAt
      updatedAt
      cancelledAt
      sourceName
      tags
      displayFinancialStatus
      displayFulfillmentStatus
      currencyCode
      customAttributes { key value }
      totalPriceSet { shopMoney { amount currencyCode } }
      subtotalPriceSet { shopMoney { amount } }
      totalShippingPriceSet { shopMoney { amount } }
      totalTaxSet { shopMoney { amount } }
      shippingLines(first: 5) { nodes { title } }
%s
      lineItems(first: 50) {
        nodes {
          id
          name
          title
          quantity
          sku
          variantTitle
          variant { id product { id } }
          image { url }
          originalUnitPriceSet { shopMoney { amount } }
          discountedTotalSet { shopMoney { amount } }
        }
      }
    }
  }
}
"""

ORDERS_QUERY = _ORDERS_QUERY % _CUSTOMER_FIELDS
ORDERS_QUERY_NO_CUSTOMER = _ORDERS_QUERY % ""


def _cents(money_set) -> int | None:
    try:
        amount = ((money_set or {}).get("shopMoney") or {}).get("amount")
        if amount in (None, ""):
            return None
        return int((Decimal(str(amount)) * 100).quantize(Decimal("1")))
    except (InvalidOperation, TypeError, ValueError):
        return None


def is_copied_order(node: dict) -> bool:
    """An order this app copied into Shopify from another marketplace."""
    if str(node.get("sourceName") or "").strip().lower() == COPY_SOURCE:
        return True
    for attr in node.get("customAttributes") or []:
        if isinstance(attr, dict) and str(attr.get("key") or "").strip() == COPY_ATTRIBUTE:
            return True
    return False


def map_status(node: dict) -> tuple[str, str]:
    """(order status, shipping status)."""
    financial = str(node.get("displayFinancialStatus") or "").upper()
    fulfillment = str(node.get("displayFulfillmentStatus") or "").upper()
    if node.get("cancelledAt"):
        return OrderStatus.CANCELLED, "cancelled"
    if financial == "REFUNDED":
        return OrderStatus.REFUNDED, "cancelled"
    if financial == "VOIDED":
        return OrderStatus.CANCELLED, "cancelled"
    if fulfillment == "FULFILLED":
        return OrderStatus.SENT, "shipped"
    if financial in ("PAID", "PARTIALLY_PAID", "PARTIALLY_REFUNDED", "AUTHORIZED"):
        return OrderStatus.PAID, "pending"
    return OrderStatus.NEW, "pending"


def _address(addr: dict | None) -> dict | None:
    if not isinstance(addr, dict):
        return None
    out = {
        "name": (addr.get("name") or " ".join(
            p for p in (addr.get("firstName"), addr.get("lastName")) if p
        ) or "").strip(),
        "company": (addr.get("company") or "").strip(),
        "line1": (addr.get("address1") or "").strip(),
        "line2": (addr.get("address2") or "").strip(),
        "city": (addr.get("city") or "").strip(),
        "state": (addr.get("provinceCode") or addr.get("province") or "").strip(),
        "postcode": (addr.get("zip") or "").strip(),
        "country": (addr.get("countryCodeV2") or addr.get("country") or "").strip(),
        "phone": (addr.get("phone") or "").strip(),
    }
    if not any(out.get(k) for k in ("line1", "city", "postcode", "name")):
        return None
    return out


def normalize_customer(node: dict) -> dict:
    cust = node.get("customer") or {}  # only present in older saved payloads
    ship_raw = node.get("shippingAddress") if isinstance(node.get("shippingAddress"), dict) else {}
    bill_raw = node.get("billingAddress") if isinstance(node.get("billingAddress"), dict) else {}
    addr = _address(ship_raw or None)
    first = (ship_raw.get("firstName") or bill_raw.get("firstName") or cust.get("firstName") or "").strip()
    last = (ship_raw.get("lastName") or bill_raw.get("lastName") or cust.get("lastName") or "").strip()
    name = (
        (addr or {}).get("name")
        or (bill_raw.get("name") or "").strip()
        or " ".join(p for p in (first, last) if p)
    )
    if not first and name:
        first, _, last = name.partition(" ")
    out = {
        "firstName": first,
        "lastName": last,
        "name": name,
        "email": (node.get("email") or cust.get("email") or "").strip(),
        "phone": (
            node.get("phone") or (addr or {}).get("phone") or bill_raw.get("phone") or cust.get("phone") or ""
        ).strip(),
    }
    if addr:
        out["shippingAddress"] = addr
    return out


def normalize_line_items(node: dict) -> list:
    out = []
    for item in ((node.get("lineItems") or {}).get("nodes") or []):
        if not isinstance(item, dict):
            continue
        qty = int(item.get("quantity") or 1)
        unit = _cents(item.get("originalUnitPriceSet"))
        total = _cents(item.get("discountedTotalSet"))
        if total is None and unit is not None:
            total = unit * qty
        variant = item.get("variant") or {}
        product = variant.get("product") or {}
        sku = (item.get("sku") or "").strip()
        out.append({
            "title": (item.get("name") or item.get("title") or sku).strip(),
            "sku": sku,
            "externalVariantKey": sku,
            "externalProductKey": numeric_id_from_gid(product.get("id") or ""),
            "variantId": numeric_id_from_gid(variant.get("id") or ""),
            "options": (item.get("variantTitle") or "").strip(),
            "quantity": qty,
            "priceCents": unit,
            "totalCents": total,
            "lineItemId": numeric_id_from_gid(item.get("id") or ""),
            "imageUrl": ((item.get("image") or {}).get("url") or "").strip(),
        })
    return out


def to_ui_raw_shape(node: dict, *, customer_hidden: bool = False) -> dict:
    shipping_titles = [
        (s or {}).get("title") for s in ((node.get("shippingLines") or {}).get("nodes") or []) if s
    ]
    return {
        "id": numeric_id_from_gid(node.get("id") or ""),
        "invoiceNumber": node.get("name") or "",
        "status": node.get("displayFinancialStatus") or "",
        "fulfillmentStatus": node.get("displayFulfillmentStatus") or "",
        "createdAt": node.get("createdAt"),
        "updatedAt": node.get("updatedAt"),
        "totalCents": _cents(node.get("totalPriceSet")),
        "subtotalCents": _cents(node.get("subtotalPriceSet")),
        "shippingCents": _cents(node.get("totalShippingPriceSet")),
        "taxCents": _cents(node.get("totalTaxSet")),
        "currency": node.get("currencyCode") or "AUD",
        "shippingMethod": ", ".join(t for t in shipping_titles if t),
        "customer": None if customer_hidden else normalize_customer(node),
        # True when Shopify hid buyer details (protected customer data not approved yet):
        # such orders are fetched again once the details are allowed.
        "customerHidden": bool(customer_hidden),
        "lineItems": normalize_line_items(node),
        "orderSource": "Shopify",
        "tags": node.get("tags") or [],
    }


def upsert_order(user, store, node: dict, *, customer_hidden: bool = False) -> MarketplaceOrder | None:
    gid = (node or {}).get("id") or ""
    if not gid or is_copied_order(node):
        return None
    numeric = numeric_id_from_gid(gid)
    status, shipping_status = map_status(node)
    if not customer_hidden:
        # Without approved customer fields Shopify may send them empty instead of refusing.
        # An online order always has a buyer, so all-empty means hidden; a POS sale may not.
        source = str(node.get("sourceName") or "").strip().lower()
        customer_hidden = source != "pos" and _customer_blank(normalize_customer(node))
    ui = to_ui_raw_shape(node, customer_hidden=customer_hidden)
    order, _created = persist_marketplace_order(
        store=store,
        external_order_key=numeric,
        environment=Environment.PRODUCTION,
        defaults={
            "user": user,
            "invoice_number": (node.get("name") or numeric)[:255],
            "total_amount_cents": ui.get("totalCents"),
            "customer_info_json": ui.get("customer"),
            "line_items_json": ui.get("lineItems") or [],
            "raw_response_json": ui,
            "status": status,
            "shipping_status": shipping_status,
            # The order *is* a Shopify order: keep its id where the shipping code looks.
            "shopify_order_gid": gid[:128],
            "shopify_order_id": numeric[:64],
            "shopify_order_name": (node.get("name") or "")[:64],
        },
    )
    return order


def _since(store):
    """Newest Shopify ``updatedAt`` already saved, less an overlap.

    Uses Shopify's own time, not the local ``updated_at``: editing an order in this
    app must not move the cutoff past changes that were never fetched.
    """
    stamps = (
        MarketplaceOrder.objects.filter(
            store=store, environment=Environment.PRODUCTION, raw_response_json__has_key="updatedAt",
        )
        .order_by("-raw_response_json__updatedAt")
        .values_list("raw_response_json__updatedAt", flat=True)[:1]
    )
    latest = parse_datetime(str(stamps[0])) if stamps else None
    if latest:
        if timezone.is_naive(latest):
            latest = timezone.make_aware(latest, dt_timezone.utc)
        return latest - OVERLAP
    return timezone.now() - timedelta(days=FIRST_SYNC_DAYS)


def _is_customer_access_error(exc: Exception) -> bool:
    text = str(exc).lower()
    return "customer" in text and ("not approved" in text or "access" in text or "protected" in text)


REFILL_DAYS = 60  # Shopify serves orders this old without read_all_orders


def _customer_blank(customer) -> bool:
    if not isinstance(customer, dict):
        return True
    ship = customer.get("shippingAddress") if isinstance(customer.get("shippingAddress"), dict) else {}
    return not any(customer.get(k) for k in ("name", "firstName", "lastName", "email", "phone")) and not any(
        ship.values()
    )


def _refill_since(store):
    """Oldest Shopify ``createdAt`` of an open order saved without buyer details.

    An order fetched while Shopify hid buyer details is read again once, so the
    details fill in after protected customer data is approved. Orders saved by a
    full read (``customerHidden`` False) are left alone, so an order that really
    has no buyer (point of sale) is not re-read on every fetch.
    """
    cutoff = timezone.now() - timedelta(days=REFILL_DAYS)
    rows = (
        MarketplaceOrder.objects.filter(store=store, environment=Environment.PRODUCTION, created_at__gte=cutoff)
        .exclude(status__in=[OrderStatus.SHIPPING_SUBMITTED, OrderStatus.SHIPPING_COMPLETE,
                             OrderStatus.CANCELLED, OrderStatus.REFUNDED])
        .values_list("customer_info_json", "raw_response_json")
    )
    oldest = None
    for customer, raw in rows:
        raw = raw if isinstance(raw, dict) else {}
        if raw.get("customerHidden") is False or not _customer_blank(customer):
            continue
        created = parse_datetime(str(raw.get("createdAt") or ""))
        if not created:
            continue
        if timezone.is_naive(created):
            created = timezone.make_aware(created, dt_timezone.utc)
        if oldest is None or created < oldest:
            oldest = created
    if oldest is None:
        return None
    return max(oldest - timedelta(minutes=5), cutoff)


def _drop_cached_token(store) -> None:
    """Forget the saved Admin API token so the next call asks Shopify for a new one."""
    store.shopify_access_token = ""
    store.shopify_token_expires_at = None
    if getattr(store, "pk", None):
        store.save(update_fields=["shopify_access_token", "shopify_token_expires_at", "updated_at"])


def _shopify_reason(exc: Exception) -> str:
    text = str(exc).strip()
    for prefix in ("Shopify GraphQL error:", "Shopify GraphQL errors:"):
        if text.startswith(prefix):
            text = text[len(prefix):].strip()
    return text[:240]


def fetch(user, store, *, page: int = 1, take: int = PAGE_SIZE) -> dict:
    """Pull orders changed since the last fetch (first fetch: last 30 days)."""
    since = _since(store)
    refill = _refill_since(store)
    if refill and refill < since:
        since = refill
    since_utc = since.astimezone(dt_timezone.utc)
    query = f"updated_at:>='{since_utc.strftime('%Y-%m-%dT%H:%M:%SZ')}'"
    gql = ORDERS_QUERY
    warning = ""
    token_renewed = False
    saved = skipped_copies = hidden = 0
    after = None
    try:
        for _ in range(MAX_PAGES):
            variables = {"first": max(1, min(int(take or PAGE_SIZE), 100)), "after": after, "query": query}
            try:
                data = shop._gql(store, gql, variables)
            except ShopifyError as exc:
                if not (gql is ORDERS_QUERY and _is_customer_access_error(exc)):
                    raise
                refused = exc
                data = None
                if not token_renewed:
                    # A token made before customer data was approved may still be refused.
                    token_renewed = True
                    _drop_cached_token(store)
                    try:
                        data = shop._gql(store, gql, variables)
                    except ShopifyError as again:
                        if not _is_customer_access_error(again):
                            raise
                        refused = again
                if data is None:
                    gql = ORDERS_QUERY_NO_CUSTOMER
                    warning = (
                        " Customer names and addresses were not loaded. Shopify said: "
                        f'"{_shopify_reason(refused)}". In the Shopify Dev Dashboard, Protected customer data '
                        "access must have Level 1 and the Level 2 fields (name, email, phone, address) selected "
                        "and saved; a change can take a few minutes."
                    )
                    data = shop._gql(store, gql, variables)
            conn = data.get("orders") or {}
            for node in conn.get("nodes") or []:
                if is_copied_order(node or {}):
                    skipped_copies += 1
                    continue
                order = upsert_order(user, store, node, customer_hidden=gql is ORDERS_QUERY_NO_CUSTOMER)
                if order:
                    saved += 1
                    if (order.raw_response_json or {}).get("customerHidden"):
                        hidden += 1
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage"):
                break
            after = info.get("endCursor")
    except ShopifyError as exc:
        message = str(exc)
        if "access denied" in message.lower() or "read_orders" in message.lower():
            message += " Add read_orders to the app's permissions."
        if saved == 0:
            return {"ok": False, "message": message[:400], "fetched": 0}
        warning = f" Stopped early: {message[:200]}" + warning
    message = f"Retrieved {saved} Shopify order(s)."
    if hidden and not warning:
        warning = (
            f" {hidden} order(s) came without buyer name and address: in the Shopify Dev Dashboard, "
            "Protected customer data access, select Level 2 fields (name, email, phone, address). "
            "The next Fetch fills them in."
        )
    if skipped_copies:
        message += f" Skipped {skipped_copies} order(s) this app had copied into Shopify from other marketplaces."
    return {"ok": True, "message": message + warning, "fetched": saved}


def ship(order: MarketplaceOrder, *, tracking_number: str, carrier: str = "", tracking_url: str = "") -> dict:
    """Create the Shopify fulfillment with tracking; Shopify emails the customer."""
    from .orders import _fulfill_existing

    tracking = (tracking_number or "").strip()
    if not tracking:
        raise MarketplaceError("Tracking number is required for Shopify shipments.")
    if not (order.shopify_order_gid or order.shopify_order_id):
        raise MarketplaceError("This order has no Shopify id. Fetch orders again, then retry.")
    shipment = OrderShipment.objects.create(
        order=order,
        tracking_number=tracking,
        carrier=(carrier or "").strip(),
        tracking_url=(tracking_url or "").strip(),
        shipped_at=timezone.now(),
        status="submitted",
    )
    try:
        outcome = _fulfill_existing(
            order, order.store,
            tracking_number=tracking, carrier=carrier, tracking_url=tracking_url,
            notify_customer=True,
        )
    except ShopifyError as exc:
        shipment.status = "failed"
        shipment.marketplace_response_json = {"error": str(exc)}
        shipment.save(update_fields=["status", "marketplace_response_json"])
        return {"ok": False, "message": f"Shopify did not accept the tracking: {exc}", "shipment_id": str(shipment.id)}
    if outcome == "nothing_open":
        shipment.status = "failed"
        shipment.marketplace_response_json = {"error": "no open fulfillment orders"}
        shipment.save(update_fields=["status", "marketplace_response_json"])
        return {
            "ok": False,
            "message": (
                "Shopify shows nothing left to fulfil on this order. It may already be fulfilled in Shopify, "
                "or the app is missing read/write_merchant_managed_fulfillment_orders."
            ),
            "shipment_id": str(shipment.id),
        }
    shipment.marketplace_request_json = {"tracking_number": tracking, "carrier": carrier, "tracking_url": tracking_url}
    shipment.marketplace_response_json = {"result": outcome}
    shipment.save(update_fields=["marketplace_request_json", "marketplace_response_json"])
    order.shipping_status = "submitted"
    order.status = OrderStatus.SHIPPING_SUBMITTED
    order.save(update_fields=["shipping_status", "status", "updated_at"])
    return {"ok": True, "message": "Tracking sent to Shopify; the order is fulfilled there.", "shipment_id": str(shipment.id)}


def cancel_reasons() -> dict:
    return {
        "ok": True,
        "marketplace": "shopify",
        "environment": "production",
        "source": "shopify_unsupported",
        "reasons": [],
    }


def cancel(order: MarketplaceOrder, *, reason: str = "") -> dict:
    raise MarketplaceError(
        "Cancel or refund Shopify orders in Shopify admin. The next Fetch brings the new status here."
    )
