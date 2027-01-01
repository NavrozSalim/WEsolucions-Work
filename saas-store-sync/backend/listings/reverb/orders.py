"""Reverb order normalization + sync helpers for managed stores.

Maps Reverb selling-order payloads into the same MarketplaceOrder shape the
Orders UI already expects (customer_info_json, line_items_json, etc.).
Always talks to production api.reverb.com — there is no Reverb staging API.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from django.utils import timezone

from store_adapters import get_adapter
from store_adapters.reverb_adapter import ReverbAPIError

from ..errors import MarketplaceError
from ..models import Environment, MarketplaceOrder, OrderShipment, OrderStatus
from ..order_upsert import persist_marketplace_order
from ..us_order_status import takes_only_open_orders

logger = logging.getLogger("listings.reverb")

# Overlap so boundary updates are not missed (Reverb Order Retrieval guide).
SYNC_OVERLAP = timedelta(minutes=5)
# First sync looks back this far when last_order_sync_at is unset.
INITIAL_LOOKBACK = timedelta(days=90)


def read_money(value) -> dict:
    """Extract amount_cents + currency from a Reverb money object."""
    if not isinstance(value, dict):
        return {"amount_cents": None, "currency": None, "amount": None}
    cents = value.get("amount_cents")
    try:
        cents = int(cents) if cents is not None else None
    except (TypeError, ValueError):
        cents = None
    currency = value.get("currency")
    if not isinstance(currency, str) or not currency.strip():
        currency = None
    amount = value.get("amount")
    return {
        "amount_cents": cents,
        "currency": currency,
        "amount": str(amount) if amount is not None else None,
    }


def map_reverb_status(raw_status) -> str | None:
    """Map Reverb order status → local OrderStatus. Unknown/empty → None."""
    if not raw_status:
        return None
    text = str(raw_status).strip().lower().replace(" ", "_").replace("-", "_")
    mapping = {
        "unpaid": OrderStatus.NEW,
        "payment_pending": OrderStatus.NEW,
        "pending_review": OrderStatus.NEW,
        "blocked": OrderStatus.NEW,
        "paid": OrderStatus.PAID,
        "shipped": OrderStatus.SENT,
        "picked_up": OrderStatus.SENT,
        "received": OrderStatus.SHIPPING_COMPLETE,
        "refunded": OrderStatus.REFUNDED,
        "cancelled": OrderStatus.CANCELLED,
        "canceled": OrderStatus.CANCELLED,
    }
    return mapping.get(text)


def map_shipping_status(raw_status) -> str:
    text = str(raw_status or "").strip().lower().replace(" ", "_").replace("-", "_")
    if text in ("shipped", "picked_up"):
        return "shipped"
    if text in ("received",):
        return "complete"
    if text in ("refunded", "cancelled", "canceled", "blocked"):
        return "cancelled"
    if text == "paid":
        return "pending"
    return "pending"


def _shipping_address(raw: dict) -> dict | None:
    addr = raw.get("shipping_address")
    if not isinstance(addr, dict):
        return None
    out = {
        "line1": str(addr.get("street_address") or "").strip(),
        "line2": str(addr.get("extended_address") or "").strip(),
        "city": str(addr.get("locality") or "").strip(),
        "state": str(addr.get("region") or "").strip(),
        "postcode": str(addr.get("postal_code") or "").strip(),
        "country": str(addr.get("country_code") or "").strip(),
        "company": "",
        "name": str(addr.get("name") or "").strip(),
        "phone": str(
            addr.get("phone") or addr.get("unformatted_phone") or ""
        ).strip(),
    }
    if not any(out.get(k) for k in ("line1", "city", "postcode", "country", "name")):
        return None
    return out


def normalize_customer(raw: dict) -> dict | None:
    first = str(raw.get("buyer_first_name") or "").strip()
    last = str(raw.get("buyer_last_name") or "").strip()
    name = str(raw.get("buyer_name") or "").strip() or (
        " ".join(p for p in (first, last) if p).strip()
    )
    shipping = _shipping_address(raw)
    phone = ""
    if shipping:
        phone = shipping.get("phone") or ""
    out = {
        "firstName": first,
        "lastName": last,
        "name": name,
        "email": "",
        "phone": phone,
        "buyerId": str(raw.get("buyer_id")) if raw.get("buyer_id") is not None else "",
    }
    if shipping:
        out["shippingAddress"] = shipping
    if not any(out.get(k) for k in ("name", "firstName", "lastName", "phone")) and not shipping:
        return None
    return out


def normalize_line_items(raw: dict) -> list:
    """Reverb orders are typically one listing per order — build a single line item."""
    product = read_money(raw.get("amount_product_subtotal") or raw.get("amount_product"))
    qty = raw.get("quantity")
    try:
        qty = int(qty) if qty is not None else 1
    except (TypeError, ValueError):
        qty = 1
    sku = str(raw.get("sku") or "").strip()
    product_id = raw.get("product_id")
    title = str(raw.get("title") or "").strip()
    image_url = None
    links = raw.get("_links") if isinstance(raw.get("_links"), dict) else {}
    photo = links.get("photo")
    if isinstance(photo, dict):
        image_url = photo.get("href")
    photos = raw.get("photos")
    if not image_url and isinstance(photos, list) and photos:
        first = photos[0]
        if isinstance(first, dict):
            plinks = first.get("_links") if isinstance(first.get("_links"), dict) else {}
            for key in ("thumbnail", "small_crop", "large_crop", "full"):
                node = plinks.get(key)
                if isinstance(node, dict) and node.get("href"):
                    image_url = node["href"]
                    break
    return [{
        "title": title,
        "sku": sku,
        "externalVariantKey": sku,
        "externalProductKey": str(product_id) if product_id is not None else "",
        "quantity": qty,
        "priceCents": product.get("amount_cents"),
        "lineItemId": str(product_id) if product_id is not None else "",
        "imageUrl": image_url or "",
        "_raw": {
            "order_number": raw.get("order_number"),
            "product_id": product_id,
            "sku": sku,
        },
    }]


def normalize_totals(raw: dict) -> dict:
    total = read_money(raw.get("total"))
    product = read_money(raw.get("amount_product_subtotal") or raw.get("amount_product"))
    shipping = read_money(raw.get("shipping"))
    tax = read_money(raw.get("amount_tax"))
    return {
        "totalCents": total.get("amount_cents"),
        "subtotalCents": product.get("amount_cents"),
        "shippingCents": shipping.get("amount_cents"),
        "taxCents": tax.get("amount_cents"),
        "discountCents": None,
        "currency": total.get("currency") or product.get("currency") or "USD",
    }


def to_ui_raw_shape(raw: dict) -> dict:
    """
    Build a Lasoo-compatible raw envelope so build_order_details() can render
    Reverb orders without UI changes. Original Reverb payload stays under
    ``_reverb``.
    """
    customer = normalize_customer(raw) or {}
    shipping_addr = customer.pop("shippingAddress", None) if "shippingAddress" in customer else None
    if shipping_addr is None:
        shipping_addr = _shipping_address(raw)
    totals = normalize_totals(raw)
    line_items = normalize_line_items(raw)
    status = raw.get("status")
    return {
        "id": raw.get("order_number"),
        "invoiceNumber": str(raw.get("order_number") or ""),
        "status": status,
        "createdAt": raw.get("created_at"),
        "updatedAt": raw.get("updated_at"),
        "paidAt": raw.get("paid_at"),
        "totalCents": totals.get("totalCents"),
        "subtotalCents": totals.get("subtotalCents"),
        "shippingCents": totals.get("shippingCents"),
        "taxCents": totals.get("taxCents"),
        "currency": totals.get("currency"),
        "customer": {
            "firstName": customer.get("firstName") or "",
            "lastName": customer.get("lastName") or "",
            "name": customer.get("name") or "",
            "email": customer.get("email") or "",
            "phone": customer.get("phone") or "",
            "shippingAddress": shipping_addr,
        },
        "shippingAddress": shipping_addr,
        "lineItems": line_items,
        "shipping": {
            "status": map_shipping_status(status),
            "method": raw.get("shipping_method"),
            "carrier": raw.get("shipping_provider"),
            "trackingNumber": raw.get("shipping_code"),
            "shippedAt": raw.get("shipped_at"),
            "localPickup": bool(raw.get("local_pickup")),
        },
        "shopName": raw.get("shop_name"),
        "orderType": raw.get("order_type"),
        "orderBundleId": raw.get("order_bundle_id"),
        "_links": raw.get("_links"),
        "_reverb": raw,
    }


def upsert_order(user, store, raw: dict) -> MarketplaceOrder | None:
    """Upsert one Reverb selling order into MarketplaceOrder."""
    order_number = raw.get("order_number")
    if order_number is None or str(order_number).strip() == "":
        logger.warning("Skipping Reverb order without order_number store=%s", store.id)
        return None
    order_key = str(order_number).strip()
    ui_raw = to_ui_raw_shape(raw)
    customer = normalize_customer(raw)
    line_items = normalize_line_items(raw)
    totals = normalize_totals(raw)
    status = map_reverb_status(raw.get("status"))
    shipping_status = map_shipping_status(raw.get("status"))

    order, created = persist_marketplace_order(
        store=store,
        external_order_key=order_key,
        environment=Environment.PRODUCTION,
        defaults={
            "user": user,
            "invoice_number": order_key,
            "customer_info_json": customer,
            "line_items_json": line_items,
            "total_amount_cents": totals.get("totalCents"),
            "status": status,
            "shipping_status": shipping_status,
            "raw_response_json": ui_raw,
        },
    )
    from ..shopify.orders import push_new_order_to_shopify
    push_new_order_to_shopify(order, store, created=created)
    return order


def fetch(user, store) -> dict:
    """
    Pull Reverb selling orders (incremental by updated_at) and upsert locally.

    A US store that buys by itself: every order that waits for shipment, whatever its date. Other orders are not added;
    the changed ones only bring the orders that are here up to date (shipped, refunded, cancelled).

    Advances ``store.reverb_last_order_sync_at`` only after a full successful pull.
    """
    if not (getattr(store, "api_token", None) or "").strip():
        raise MarketplaceError(
            "No Reverb API token configured for this store. Add it in store settings."
        )

    adapter = get_adapter(store)
    if not hasattr(adapter, "iter_orders_selling_all"):
        raise MarketplaceError("Store adapter is not Reverb — cannot fetch Reverb orders.")

    end = timezone.now()
    previous = getattr(store, "reverb_last_order_sync_at", None)
    if previous:
        start = previous - SYNC_OVERLAP
    else:
        start = end - INITIAL_LOOKBACK

    start_iso = start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    end_iso = end.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    saved = 0
    open_only = takes_only_open_orders(store)
    here = set(
        MarketplaceOrder.objects.filter(store=store, environment=Environment.PRODUCTION)
        .values_list("external_order_key", flat=True)
    ) if open_only else set()
    waiting: set[str] = set()
    try:
        if open_only:
            for raw in adapter.iter_orders_selling_all(endpoint="awaiting_shipment"):
                if map_reverb_status(raw.get("status")) == OrderStatus.PAID and upsert_order(user, store, raw):
                    waiting.add(str(raw["order_number"]).strip())
        for raw in adapter.iter_orders_selling_all(
            updated_start_date=start_iso,
            updated_end_date=end_iso,
        ):
            if open_only and str(raw.get("order_number") or "").strip() not in here - waiting:
                continue
            if upsert_order(user, store, raw):
                saved += 1
    except ReverbAPIError as exc:
        status_code = getattr(exc, "status_code", None)
        logger.error(
            "Reverb order sync failed store=%s status=%s err=%s",
            store.id, status_code, exc,
        )
        if status_code == 401:
            return {
                "ok": False,
                "message": (
                    "Reverb rejected the API token (401). "
                    "Reconnect the store with a token that has the read_orders scope."
                ),
                "fetched": 0,
            }
        if status_code == 429:
            return {
                "ok": False,
                "message": "Reverb rate-limited this request. Try again in a minute.",
                "fetched": 0,
            }
        return {
            "ok": False,
            "message": str(exc)[:400] or "Reverb order sync failed.",
            "fetched": 0,
        }

    store.reverb_last_order_sync_at = end
    store.save(update_fields=["reverb_last_order_sync_at", "updated_at"])

    if open_only:
        new = len(waiting - here)
        return {
            "ok": True,
            "message": f"Reverb: {len(waiting)} order(s) awaiting shipment. {new} new, {len(waiting) - new} already here.",
            "fetched": len(waiting) + saved,
        }
    return {
        "ok": True,
        "message": f"Retrieved {saved} order(s) from Reverb.",
        "fetched": saved,
    }


# Seller-initiated refund/cancel reasons required by Reverb API.
# value = API code, label = UI text.
REVERB_CANCEL_REASONS = [
    ("sold_elsewhere", "Sold elsewhere / unable to fulfill"),
    ("accidental_order", "Accidental order"),
    ("buyer_return", "Buyer return"),
    ("lost_shipment", "Lost shipment"),
    ("shipping_damage", "Shipping damage"),
    ("change_shipping_address", "Change shipping address"),
    ("shipping_adjustments", "Shipping adjustments"),
]

_REVERB_REASON_CODES = {code for code, _ in REVERB_CANCEL_REASONS}
_REVERB_REASON_BY_LABEL = {
    label.lower(): code for code, label in REVERB_CANCEL_REASONS
}


def cancel_reasons() -> dict:
    """Static Reverb refund reason codes for the Orders cancel modal."""
    return {
        "ok": True,
        "marketplace": "reverb",
        "environment": "production",
        "source": "reverb_api_docs",
        "reasons": [
            {"value": code, "label": label}
            for code, label in REVERB_CANCEL_REASONS
        ],
    }


def normalize_cancel_reason(reason: str) -> str:
    """Map UI selection / free text to a Reverb API reason code."""
    text = (reason or "").strip()
    if not text:
        return "sold_elsewhere"
    key = text.lower().replace(" ", "_").replace("-", "_")
    if key in _REVERB_REASON_CODES:
        return key
    by_label = _REVERB_REASON_BY_LABEL.get(text.lower())
    if by_label:
        return by_label
    # Common seller phrasing → closest Reverb code
    lowered = text.lower()
    if any(w in lowered for w in ("stock", "fulfill", "inventory", "sold")):
        return "sold_elsewhere"
    if "accident" in lowered or "mistake" in lowered:
        return "accidental_order"
    if "return" in lowered:
        return "buyer_return"
    if "lost" in lowered:
        return "lost_shipment"
    if "damage" in lowered:
        return "shipping_damage"
    if "address" in lowered:
        return "change_shipping_address"
    if "shipping" in lowered:
        return "shipping_adjustments"
    return "sold_elsewhere"


def _refund_money(order: MarketplaceOrder) -> tuple[str, str]:
    """Return (amount_str, currency) for a full refund from the local order."""
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    reverb = raw.get("_reverb") if isinstance(raw.get("_reverb"), dict) else {}
    currency = (
        (raw.get("currency") or "")
        or ((reverb.get("total") or {}).get("currency") if isinstance(reverb.get("total"), dict) else "")
        or "USD"
    )
    cents = order.total_amount_cents
    if cents is None and isinstance(reverb.get("total"), dict):
        try:
            cents = int(reverb["total"].get("amount_cents"))
        except (TypeError, ValueError):
            cents = None
    if cents is None and isinstance(reverb.get("fully_refundable_amount"), dict):
        try:
            cents = int(reverb["fully_refundable_amount"].get("amount_cents"))
        except (TypeError, ValueError):
            cents = None
    if cents is None:
        # Prefer display amount from Reverb when cents missing
        for key in ("fully_refundable_amount", "total"):
            block = reverb.get(key)
            if isinstance(block, dict) and block.get("amount") is not None:
                return str(block["amount"]), str(currency or "USD").upper()
        raise MarketplaceError(
            "Cannot cancel on Reverb: order total is missing. Fetch orders again and retry."
        )
    amount = f"{int(cents) / 100:.2f}"
    return amount, str(currency or "USD").upper()


def cancel(order: MarketplaceOrder, *, reason: str = "") -> dict:
    """Cancel a Reverb order via seller-initiated refund request; mark local cancelled."""
    if order.status in (
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
        OrderStatus.SHIPPING_COMPLETE,
    ):
        return {
            "ok": True,
            "marketplace_ok": True,
            "message": f"Order is already {order.status.replace('_', ' ')}.",
        }

    store = order.store
    if not (getattr(store, "api_token", None) or "").strip():
        raise MarketplaceError(
            "No Reverb API token configured for this store. Add it in store settings."
        )

    reason_code = normalize_cancel_reason(reason)
    amount, currency = _refund_money(order)
    already = int(order.refunded_amount_cents or 0)
    if already > 0 and order.total_amount_cents is not None:
        remaining = max(0, int(order.total_amount_cents) - already)
        amount = f"{remaining / 100:.2f}"
    adapter = get_adapter(store)
    marketplace_ok = False
    marketplace_message = None

    try:
        adapter.create_seller_refund_request(
            order.external_order_key or order.invoice_number,
            reason=reason_code,
            amount=amount,
            currency=currency,
            state="approved",
            note_to_buyer=(reason or "").strip()[:500],
        )
        marketplace_ok = True
    except ReverbAPIError as exc:
        marketplace_message = str(exc)[:400]
        logger.warning(
            "Reverb cancel/refund failed order=%s: %s",
            order.external_order_key,
            marketplace_message,
        )
    except Exception as exc:  # noqa: BLE001
        marketplace_message = str(exc)[:400]
        logger.exception("Reverb cancel unexpected error order=%s", order.external_order_key)

    order.status = OrderStatus.CANCELLED
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    order.raw_response_json = {
        **raw,
        "_local_cancel": {
            "reason": reason_code,
            "reason_text": (reason or "").strip(),
            "marketplace_ok": marketplace_ok,
            "marketplace_message": marketplace_message,
            "refund_amount": amount,
            "currency": currency,
        },
    }
    order.save(update_fields=["status", "raw_response_json", "updated_at"])

    if marketplace_ok:
        return {
            "ok": True,
            "marketplace_ok": True,
            "message": "Order refunded/cancelled on Reverb and marked cancelled here.",
        }

    return {
        "ok": True,
        "marketplace_ok": False,
        "message": (
            "Order marked cancelled here. "
            f"{marketplace_message or 'Reverb refund request failed.'} "
            "If the order is unpaid, cancel it in the Reverb seller portal."
        ),
    }


def partial_refund(
    order: MarketplaceOrder,
    *,
    refund_cents: int,
    reason: str,
    note: str,
    percent,
) -> dict:
    """Seller refund for part of the order total. Does not cancel the order."""
    store = order.store
    if not (getattr(store, "api_token", None) or "").strip():
        raise MarketplaceError(
            "No Reverb API token configured for this store. Add it in store settings."
        )

    reason_code = normalize_cancel_reason(reason)
    _amount, currency = _refund_money(order)
    amount = f"{int(refund_cents) / 100:.2f}"
    note_to_buyer = note or f"Partial refund {format(percent, 'f')}%: {reason}"
    adapter = get_adapter(store)
    try:
        adapter.create_seller_refund_request(
            order.external_order_key or order.invoice_number,
            reason=reason_code,
            amount=amount,
            currency=currency,
            state="approved",
            note_to_buyer=note_to_buyer[:500],
        )
    except ReverbAPIError as exc:
        logger.warning(
            "Reverb partial refund failed order=%s: %s",
            order.external_order_key,
            exc,
        )
        return {"ok": False, "marketplace_ok": False, "message": str(exc)[:400]}
    except Exception as exc:  # noqa: BLE001
        logger.exception("Reverb partial refund unexpected error order=%s", order.external_order_key)
        return {"ok": False, "marketplace_ok": False, "message": str(exc)[:400]}
    return {"ok": True, "marketplace_ok": True, "currency": currency}


# Used only when GET /api/shipping/providers fails, so the Ship form still has
# choices. The live list from Reverb is the source of truth.
REVERB_FALLBACK_PROVIDERS = (
    "USPS", "UPS", "FedEx", "DHL", "DHL Express", "Australia Post",
    "Canada Post", "Royal Mail", "Other",
)


def normalize_shipping_providers(payload) -> list[dict]:
    """Turn Reverb's provider list into ``[{"code", "name"}]`` rows.

    ``code`` is the exact text Reverb expects as ``provider`` on ship. The doc
    does not show the response body, so plain strings and objects under the
    usual keys are both accepted.
    """
    rows = payload
    if isinstance(payload, dict):
        rows = None
        for key in ("shipping_providers", "providers", "data", "results"):
            if isinstance(payload.get(key), list):
                rows = payload[key]
                break
    if not isinstance(rows, list):
        return []
    out, seen = [], set()
    for row in rows:
        if isinstance(row, str):
            code, name = row.strip(), row.strip()
        elif isinstance(row, dict):
            code = str(
                row.get("provider") or row.get("name") or row.get("code")
                or row.get("value") or row.get("id") or ""
            ).strip()
            name = str(row.get("display_name") or row.get("name") or code).strip()
        else:
            continue
        if not code or code.lower() in seen:
            continue
        seen.add(code.lower())
        out.append({"code": code, "name": name or code})
    return out


def shipping_providers(store) -> dict:
    """Carrier choices for the Reverb Ship form (live list, fallback on error)."""
    fallback = [{"code": p, "name": p} for p in REVERB_FALLBACK_PROVIDERS]
    if not (getattr(store, "api_token", None) or "").strip():
        return {"carriers": fallback, "source": "fallback",
                "detail": "No Reverb API token configured for this store."}
    try:
        rows = normalize_shipping_providers(get_adapter(store).list_shipping_providers())
    except Exception as exc:  # noqa: BLE001
        logger.warning("Reverb shipping providers failed store=%s: %s", store.pk, exc)
        return {"carriers": fallback, "source": "fallback", "detail": str(exc)[:300]}
    if not rows:
        return {"carriers": fallback, "source": "fallback",
                "detail": "Reverb returned no shipping providers."}
    return {"carriers": rows, "source": "reverb"}


def ship(order: MarketplaceOrder, *, tracking_number: str, carrier: str,
         send_notification: bool = True) -> dict:
    """Mark a Reverb order shipped: POST /my/orders/selling/{order}/ship."""
    tracking = (tracking_number or "").strip()
    provider = (carrier or "").strip()
    if not tracking:
        raise MarketplaceError("Tracking number is required for Reverb shipments.")
    if not provider:
        raise MarketplaceError("Choose a Reverb shipping provider.")
    order_number = (order.external_order_key or order.invoice_number or "").strip()
    if not order_number:
        raise MarketplaceError("Reverb order number is missing on this order.")
    if not (getattr(order.store, "api_token", None) or "").strip():
        raise MarketplaceError(
            "No Reverb API token configured for this store. Add it in store settings."
        )

    body = {
        "provider": provider,
        "tracking_number": tracking,
        "send_notification": bool(send_notification),
    }
    shipment = OrderShipment.objects.create(
        order=order,
        tracking_number=tracking,
        carrier=provider,
        tracking_url="",
        shipped_at=timezone.now(),
        status="submitted",
        marketplace_request_json=body,
    )
    try:
        data = get_adapter(order.store).ship_order(
            order_number,
            provider=provider,
            tracking_number=tracking,
            send_notification=send_notification,
        )
    except Exception as exc:  # noqa: BLE001
        if not isinstance(exc, ReverbAPIError):
            logger.exception("Reverb ship unexpected error order=%s", order_number)
        message = str(exc)[:400] or "Reverb ship failed."
        shipment.status = "failed"
        shipment.marketplace_response_json = {"error": message}
        shipment.save(update_fields=["status", "marketplace_response_json"])
        return {"ok": False, "message": message, "shipment_id": str(shipment.id)}

    shipment.marketplace_response_json = data if isinstance(data, (dict, list)) else {}
    shipment.save(update_fields=["marketplace_response_json"])
    order.shipping_status = "submitted"
    order.status = OrderStatus.SHIPPING_SUBMITTED
    order.save(update_fields=["shipping_status", "status", "updated_at"])
    return {
        "ok": True,
        "message": "Shipping info sent to Reverb."
        + (" The buyer was emailed." if send_notification else ""),
        "shipment_id": str(shipment.id),
    }
