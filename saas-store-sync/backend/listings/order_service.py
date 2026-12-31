"""Retrieve and persist orders/invoices from the store's marketplace (Lasoo / Reverb)."""
import logging
from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.utils import timezone

from stores.credentials import marketplace_kind

from .errors import MarketplaceError
from .lasoo.client import LasooClient
from .lasoo.queries import build_payload
from .models import MarketplaceOrder, OrderStatus
from .order_upsert import persist_marketplace_order

logger = logging.getLogger("listings")

# Invoices_Search defaults to oldest-first (Marketplacer invoices with no sort).
# One page of 50 therefore never includes invoices past that first page.
LASOO_ORDER_TAKE = 50
LASOO_NEWEST_PAGES = 8
LASOO_PAGE_PROBE_CAP = 200

_ORDER_CONNECTION_KEYS = ("invoices", "orders")
_ORDER_LIST_KEYS = ("results", "body", "data", "records", "items", "nodes", "edges")
_TOTAL_KEYS = ("totalCount", "total", "totalRecords", "recordCount")
_SKIP_LIST_KEYS = {
    "lineItems", "line_items", "shipment", "shipments", "refunds",
    "messages", "notes",
}


def _require_lasoo(store):
    kind = marketplace_kind(store.marketplace)
    if kind != "lasoo":
        raise MarketplaceError(
            f'Order management is not supported yet for "{kind or "this marketplace"}". '
            'Currently only Lasoo stores can fetch orders.'
        )


def fetch(user, store, page: int = 1, take: int = 50) -> dict:
    """Pull orders from the store's marketplace and upsert them locally.

    Auto-buy stores (an Auto buying vendor is set): new open orders then go to the stock and profit
    check, the same as orders fetched by the worker laptop.
    """
    result = _fetch_from_marketplace(user, store, page=page, take=take)
    if getattr(store, "is_auto_purchase", False):
        try:
            queued = queue_new_order_checks(store)
            if queued and isinstance(result, dict):
                result["checking"] = queued
        except Exception:  # noqa: BLE001 - the fetch itself worked; the check can be started with Recheck
            logger.exception("Auto purchase check after API fetch failed store=%s", store.id)
    return result


# New API orders older than this are not checked automatically (Recheck all still checks them).
AUTO_CHECK_ORDER_DAYS = 3


def queue_new_order_checks(store) -> int:
    """Auto-buy store fed by a marketplace API: check the open orders that were never checked."""
    from datetime import timedelta

    from django.utils import timezone

    from .auto_purchase_check import queue_purchase_checks
    from .models import MarketplaceOrder, OrderStatus

    since = timezone.now() - timedelta(days=AUTO_CHECK_ORDER_DAYS)
    ids = list(
        MarketplaceOrder.objects.filter(
            store=store, is_history=False, purchase_check__isnull=True,
            status__in=[OrderStatus.NEW, OrderStatus.PAID], created_at__gte=since,
        ).values_list("id", flat=True)
    )
    if not ids:
        return 0
    return int(queue_purchase_checks(store, ids).get("queued") or 0)


def _fetch_from_marketplace(user, store, page: int = 1, take: int = 50) -> dict:
    kind = marketplace_kind(store.marketplace)
    if kind == "reverb":
        from .reverb import orders as reverb_orders
        return reverb_orders.fetch(user, store)
    if kind == "mydeal":
        from .mydeal import orders as mydeal_orders
        return mydeal_orders.fetch(user, store, page=page, take=take)
    if kind == "etsy":
        from .etsy import orders as etsy_orders
        return etsy_orders.fetch(user, store)
    if kind == "bunnings":
        from .bunnings import orders as bunnings_orders
        return bunnings_orders.fetch(user, store, page=page, take=take)
    if kind == "temu":
        from .temu import orders as temu_orders
        return temu_orders.fetch(user, store, page=page, take=take)
    if kind == "shopify":
        from .shopify import store_orders as shopify_store_orders
        return shopify_store_orders.fetch(user, store, page=page, take=take)
    if kind != "lasoo":
        raise MarketplaceError(
            f'Order management is not supported yet for "{kind or "this marketplace"}". '
            'Currently Lasoo, Reverb, MyDeal, Etsy, Bunnings, Temu, and Shopify managed stores '
            'can fetch orders.'
        )
    return _fetch_lasoo(user, store, page=page, take=take)


def _fetch_lasoo(user, store, page: int = 1, take: int = 50) -> dict:
    """Pull the newest Lasoo invoices (Invoices_Search) and upsert them locally.

    ``page`` is accepted for callers that still pass it. The search is not limited
    to that single page: unsorted Invoices_Search returns the oldest invoices first,
    so a one-page fetch never sees invoices created after the first page fills up.
    """
    del page  # newest-window scan, not a single page index
    environment = store.lasoo_environment or 'staging'
    client = LasooClient(store, environment)
    page_size = max(1, min(int(take or LASOO_ORDER_TAKE), 100))

    result, raw_orders = _collect_lasoo_orders(client, page_size)
    if not result.ok:
        return {"ok": False, "message": result.message, "fetched": 0}

    saved = 0
    seen: set[str] = set()
    for raw in raw_orders:
        if not isinstance(raw, dict):
            continue
        key = str(_first(
            raw.get("legacyId"), raw.get("id"), raw.get("invoiceId"),
            raw.get("invoiceNumber"), raw.get("externalOrderKey"),
        ) or "")
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        _upsert_order(user, store, environment, raw)
        saved += 1

    logger.info(
        "Lasoo order sync store=%s env=%s fetched=%s",
        getattr(store, "id", None), environment, saved,
    )
    return {"ok": True, "message": f"Retrieved {saved} order(s) from {environment}.", "fetched": saved}


def _orders_search_data(*, page: int = 1, take: int = 50, newest_first: bool = False, **extra) -> dict:
    """Flags for Invoices_Search so customer + shipping address come back with line items."""
    data = {
        "page": page,
        "take": take,
        "includeLineItems": True,
        "includeCustomer": True,
        "includeShipping": True,
        "includeShippingAddress": True,
        "includeDeliveryAddress": True,
        "includeAddresses": True,
        "includeInvoice": True,
        "includeShipments": True,
    }
    if newest_first:
        # Marketplacer invoice sort. If Connect rejects it, the caller retries without it
        # and still reads the last pages, which are the newest when the default order is ascending.
        data["sort"] = {"fields": ["CREATED_AT"], "ordering": "DESCENDING"}
    data.update(extra)
    return data


def _collect_lasoo_orders(client, take: int):
    """Return ``(result, rows)`` covering the newest invoices, not only page 1."""
    cache: dict = {}
    result, rows, meta = _load_lasoo_order_page(client, 1, take, newest_first=True, cache=cache)
    newest_first = True
    if not result.ok or not rows:
        plain, plain_rows, plain_meta = _load_lasoo_order_page(
            client, 1, take, newest_first=False, cache=cache,
        )
        if plain.ok and (plain_rows or not result.ok):
            result, rows, meta = plain, plain_rows, plain_meta
            newest_first = False
        elif not result.ok:
            return result, []
    if not rows or _lasoo_page_is_complete(rows, take, meta):
        return result, rows

    if _page_is_descending(rows) is True:
        return result, _walk_lasoo_forward(
            client, rows, take, newest_first=newest_first, cache=cache,
        )

    # Sort was ignored or rejected by the payload above. Later pages must use the
    # same unsorted query, which is oldest-first, so the last page holds the newest invoices.
    if newest_first:
        plain, plain_rows, plain_meta = _load_lasoo_order_page(
            client, 1, take, newest_first=False, cache=cache,
        )
        if plain.ok and plain_rows:
            result, rows, meta = plain, plain_rows, plain_meta
            newest_first = False
            if _lasoo_page_is_complete(rows, take, meta):
                return result, rows

    last_page, last_rows, last_result = _find_lasoo_last_page(
        client, take, newest_first=newest_first, cache=cache,
        first_rows=rows, meta=meta,
    )
    if last_page <= 1 or not last_rows or _pages_identical(rows, last_rows):
        return result, rows
    if _page_is_newer(rows, last_rows):
        return result, _walk_lasoo_forward(
            client, rows, take, newest_first=newest_first, cache=cache,
        )
    return last_result or result, _walk_lasoo_backward(
        client, last_page, last_rows, take, newest_first=newest_first, cache=cache,
    )


def _load_lasoo_order_page(client, page: int, take: int, *, newest_first: bool, cache: dict):
    key = (page, newest_first)
    if key in cache:
        return cache[key]
    payload = build_payload(
        "orders",
        data=_orders_search_data(page=page, take=take, newest_first=newest_first),
        auth=client.auth_key,
    )
    result = client.send("orders", payload)
    rows, meta = ([], {})
    if result.ok:
        rows, meta = _extract_order_page(result.data)
    loaded = (result, rows, meta)
    cache[key] = loaded
    return loaded


def _lasoo_page_is_complete(rows: list, take: int, meta: dict) -> bool:
    total = meta.get("total")
    has_next = meta.get("has_next")
    if isinstance(total, int) and total > len(rows):
        return False
    if has_next is False:
        return True
    if isinstance(total, int) and total <= len(rows):
        return True
    return len(rows) < take and has_next is not True


def _walk_lasoo_forward(client, first_rows, take, *, newest_first: bool, cache: dict) -> list:
    collected = list(first_rows)
    prev_sig = _page_signature(first_rows)
    for page in range(2, LASOO_NEWEST_PAGES + 1):
        result, rows, meta = _load_lasoo_order_page(
            client, page, take, newest_first=newest_first, cache=cache,
        )
        if not result.ok or not rows or _page_signature(rows) == prev_sig:
            break
        collected.extend(rows)
        prev_sig = _page_signature(rows)
        if len(rows) < take or meta.get("has_next") is False:
            break
        if isinstance(meta.get("total"), int) and meta["total"] <= take * page:
            break
    return collected


def _walk_lasoo_backward(client, last_page, last_rows, take, *, newest_first: bool, cache: dict) -> list:
    collected = list(last_rows)
    prev_sig = _page_signature(last_rows)
    pages_left = LASOO_NEWEST_PAGES - 1
    page = last_page - 1
    while page >= 1 and pages_left > 0:
        result, rows, _meta = _load_lasoo_order_page(
            client, page, take, newest_first=newest_first, cache=cache,
        )
        if not result.ok or not rows or _page_signature(rows) == prev_sig:
            break
        collected.extend(rows)
        prev_sig = _page_signature(rows)
        pages_left -= 1
        page -= 1
    return collected


def _find_lasoo_last_page(client, take, *, newest_first: bool, cache: dict, first_rows, meta):
    total = meta.get("total")
    if isinstance(total, int) and total > take:
        last_page = min(LASOO_PAGE_PROBE_CAP, max(2, (total + take - 1) // take))
        result, rows, _meta = _load_lasoo_order_page(
            client, last_page, take, newest_first=newest_first, cache=cache,
        )
        if result.ok and rows and not _pages_identical(first_rows, rows):
            return last_page, rows, result
        if result.ok and not rows:
            return _binary_last_page(
                client, take, newest_first=newest_first, cache=cache,
                first_rows=first_rows, lo=1, hi=last_page, last_rows=first_rows,
            )
    return _probe_lasoo_last_page(
        client, take, newest_first=newest_first, cache=cache, first_rows=first_rows,
    )


def _probe_lasoo_last_page(client, take, *, newest_first: bool, cache: dict, first_rows):
    last_page = 1
    last_rows = first_rows
    last_result = None
    page = 2
    empty_at = None
    while page <= LASOO_PAGE_PROBE_CAP:
        result, rows, _meta = _load_lasoo_order_page(
            client, page, take, newest_first=newest_first, cache=cache,
        )
        if not result.ok:
            break
        if not rows or _pages_identical(first_rows, rows) or _pages_identical(last_rows, rows):
            if rows and _pages_identical(first_rows, rows):
                return 1, first_rows, None
            empty_at = page
            break
        last_page = page
        last_rows = rows
        last_result = result
        if len(rows) < take:
            return last_page, last_rows, last_result
        page *= 2
    if empty_at is None:
        return last_page, last_rows, last_result
    return _binary_last_page(
        client, take, newest_first=newest_first, cache=cache,
        first_rows=first_rows, lo=last_page, hi=empty_at,
        last_rows=last_rows, last_result=last_result,
    )


def _binary_last_page(client, take, *, newest_first, cache, first_rows, lo, hi, last_rows, last_result=None):
    while lo + 1 < hi:
        mid = (lo + hi) // 2
        result, rows, _meta = _load_lasoo_order_page(
            client, mid, take, newest_first=newest_first, cache=cache,
        )
        if result.ok and rows and not _pages_identical(first_rows, rows):
            lo = mid
            last_rows = rows
            last_result = result
        else:
            hi = mid
    return lo, last_rows, last_result


def _pages_identical(a, b) -> bool:
    return bool(a) and _page_signature(a) == _page_signature(b)


def _page_signature(rows) -> tuple:
    picked = list(rows[:2])
    if len(rows) > 2:
        picked.append(rows[-1])
    ids = []
    for raw in picked:
        if not isinstance(raw, dict):
            ids.append("")
            continue
        ids.append(str(_first(
            raw.get("legacyId"), raw.get("id"), raw.get("invoiceId"), raw.get("invoiceNumber"),
        ) or ""))
    return tuple(ids)


def _page_is_descending(rows) -> bool | None:
    if len(rows) < 2:
        return None
    first = _row_rank(rows[0])
    last = _row_rank(rows[-1])
    if first > last:
        return True
    if first < last:
        return False
    return None


def _page_is_newer(a, b) -> bool:
    if not a or not b:
        return False
    return max(_row_rank(row) for row in a) > max(_row_rank(row) for row in b)


def _row_rank(raw: dict) -> tuple:
    if not isinstance(raw, dict):
        return (datetime.min.replace(tzinfo=timezone.utc), 0)
    number = None
    for candidate in (
        raw.get("legacyId"), raw.get("legacy_id"),
        raw.get("id"), raw.get("invoiceId"), raw.get("invoiceNumber"),
        _dig(raw, "invoice.id"),
    ):
        number = _coerce_int(candidate)
        if number is not None:
            break
    stamp = _order_dates(raw).get("orderedAt") or raw.get("updatedAt")
    return (_parse_stamp(stamp), number or 0)


def _coerce_int(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _parse_stamp(value):
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        text = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return datetime.min.replace(tzinfo=timezone.utc)
    else:
        return datetime.min.replace(tzinfo=timezone.utc)
    if timezone.is_naive(parsed):
        return timezone.make_aware(parsed, timezone.utc)
    return parsed


def create_test_order(user, store) -> dict:
    """Ask Lasoo to create a test order (staging) so the flow can be tested."""
    kind = marketplace_kind(store.marketplace)
    if kind == "reverb":
        raise MarketplaceError(
            "Reverb has no test-order API. Use Fetch orders to pull real selling orders "
            "from api.reverb.com."
        )
    if kind == "mydeal":
        raise MarketplaceError(
            "MyDeal has no test-order API. Use Fetch orders to pull ReadytoFulfill orders "
            "from the WMP Universal API (sandbox or production)."
        )
    if kind == "bunnings":
        raise MarketplaceError(
            "Bunnings has no test-order API. Use Fetch orders to pull live Mirakl orders "
            "(OR11) from the connected shop."
        )
    if kind == "temu":
        raise MarketplaceError(
            "Temu has no test-order API. Use Fetch orders to pull live orders "
            "(bg.order.list.v2.get) from the authorized mall."
        )
    if kind == "shopify":
        raise MarketplaceError(
            "Shopify test orders are made in Shopify admin (Bogus Gateway or a draft order). "
            "Then use Fetch orders."
        )
    _require_lasoo(store)
    environment = store.lasoo_environment or 'staging'
    client = LasooClient(store, environment)

    payload = build_payload("create_test_order", data={}, auth=client.auth_key)
    result = client.send("create_test_order", payload)
    if not result.ok:
        return {"ok": False, "message": result.message}

    for raw in _extract_orders(result.data):
        if isinstance(raw, dict):
            _upsert_order(user, store, environment, raw)

    # CreateTestOrder often returns a thin payload (no customer/shipping).
    # Immediately re-fetch invoices with full includes so the UI can show address.
    refresh = fetch(user, store, page=1, take=50)
    if refresh.get("ok"):
        return {
            "ok": True,
            "message": "Test order created and orders refreshed (including shipping when Lasoo provides it).",
        }
    return {
        "ok": True,
        "message": (
            "Test order created. Refresh orders to load it. "
            f"(Full refresh note: {refresh.get('message') or 'unavailable'})"
        ),
    }


def _extract_orders(data) -> list:
    """Dig through Lasoo's response envelope to find the list of invoices."""
    rows, _meta = _extract_order_page(data)
    return rows


def _extract_order_page(data) -> tuple[list, dict]:
    """Return ``(invoice rows, paging meta)`` from a Lasoo or Marketplacer envelope.

    Marketplacer puts invoices on ``invoices.nodes`` (or ``edges[].node``). A bare
    list under ``results.data`` is the Lasoo Connect shape.
    """
    found = _search_invoice_list(data)
    if not found:
        return [], {}
    rows, container = found
    return _unwrap_order_rows(rows), _page_meta(container, data if isinstance(data, dict) else None)


def _search_invoice_list(data):
    """Return ``(rows, container)`` for the first invoice list, or None."""
    if isinstance(data, list):
        if data and any(_looks_like_invoice(row) for row in data[:5] if isinstance(row, dict)):
            return data, {}
        return None
    if not isinstance(data, dict):
        return None

    for key in _ORDER_CONNECTION_KEYS:
        found = _list_under(data, key)
        if found:
            return found

    for key in _ORDER_LIST_KEYS:
        found = _list_under(data, key)
        if found:
            return found
    return None


def _list_under(data: dict, key: str):
    if key in _SKIP_LIST_KEYS:
        return None
    value = data.get(key)
    if isinstance(value, list):
        if value and any(_looks_like_invoice(row) for row in value[:5] if isinstance(row, dict)):
            return value, data
        return None
    if isinstance(value, dict):
        for inner in ("nodes", "edges", "items", "records", "data", "invoices", "orders"):
            rows = value.get(inner)
            if isinstance(rows, list) and rows and any(
                _looks_like_invoice(row) for row in rows[:5] if isinstance(row, dict)
            ):
                return rows, value
        return _search_invoice_list(value)
    return None


def _looks_like_invoice(row) -> bool:
    if not isinstance(row, dict):
        return False
    node = row.get("node")
    if isinstance(node, dict) and set(row.keys()) <= {"node", "cursor"}:
        return _looks_like_invoice(node)
    if any(key in row for key in (
        "invoiceNumber", "invoiceId", "legacyId", "buyerEmailAddress",
        "externalOrderKey", "statusFlags", "invoiceStatus",
    )):
        return True
    if "lineItems" in row or "line_items" in row:
        return True
    return "id" in row and any(key in row for key in ("status", "createdAt", "created_at", "order"))


def _unwrap_order_rows(rows: list) -> list:
    unwrapped = []
    for row in rows:
        if (
            isinstance(row, dict)
            and isinstance(row.get("node"), dict)
            and set(row.keys()) <= {"node", "cursor"}
        ):
            unwrapped.append(row["node"])
        else:
            unwrapped.append(row)
    return unwrapped


def _page_meta(*sources) -> dict:
    total = None
    has_next = None
    for src in sources:
        if not isinstance(src, dict):
            continue
        candidates = [src]
        info = src.get("pageInfo")
        if isinstance(info, dict):
            candidates.append(info)
        for candidate in candidates:
            if total is None:
                total = _int_field(candidate, _TOTAL_KEYS)
            if has_next is None and "hasNextPage" in candidate:
                has_next = bool(candidate.get("hasNextPage"))
            elif has_next is None and "has_next" in candidate:
                has_next = bool(candidate.get("has_next"))
    return {"total": total, "has_next": has_next}


def _int_field(src: dict, keys) -> int | None:
    for key in keys:
        if key not in src:
            continue
        number = _coerce_int(src.get(key))
        if number is not None:
            return number
    return None


def _first(*values):
    for v in values:
        if v is None:
            continue
        if isinstance(v, str) and not v.strip():
            continue
        if isinstance(v, (list, dict)) and not v:
            continue
        return v
    return None


def _dig(obj, *paths):
    """Return the first non-empty value found by dotted-key paths on a dict."""
    if not isinstance(obj, dict):
        return None
    for path in paths:
        cur = obj
        ok = True
        for part in path.split("."):
            if not isinstance(cur, dict) or part not in cur:
                ok = False
                break
            cur = cur[part]
        if ok and cur not in (None, "", [], {}):
            return cur
    return None


def _place_text(value) -> str | None:
    """Turn Marketplacer place objects (state/country) or plain strings into text."""
    if value is None or value == "":
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        for key in ("name", "short", "code", "label", "title", "value"):
            text = value.get(key)
            if isinstance(text, str) and text.strip():
                return text.strip()
        return None
    text = str(value).strip()
    return text or None


def _sibling_address(obj: dict | None) -> dict | None:
    """Build an address from flat sibling fields (legacy customer include shape)."""
    if not isinstance(obj, dict):
        return None
    # Only treat as a flat address when street/city/postcode live on the same object
    # and ``address`` is not itself a nested dict (Marketplacer Address wrapper).
    if isinstance(obj.get("address"), dict):
        return None
    built = {
        "line1": _first(
            obj.get("line1"), obj.get("address1"), obj.get("street"),
            obj.get("addressLine1"), obj.get("address"),
        ),
        "line2": _first(
            obj.get("line2"), obj.get("address2"), obj.get("subaddress"),
            obj.get("addressLine2"),
        ),
        "city": _first(obj.get("city"), obj.get("suburb"), obj.get("town")),
        "state": obj.get("state") or obj.get("region") or obj.get("province"),
        "postcode": _first(
            obj.get("postcode"), obj.get("postalCode"), obj.get("zip"), obj.get("zipCode"),
        ),
        "country": obj.get("country") or obj.get("countryCode") or obj.get("countryName"),
        "company": _first(obj.get("company"), obj.get("companyName"), obj.get("businessName")),
    }
    if not any(v not in (None, "") for v in built.values()):
        return None
    # Require at least a street or city/postcode so we don't treat a person blob as an address.
    if not any(built.get(k) not in (None, "") for k in ("line1", "city", "postcode")):
        return None
    return built


def _looks_like_person(obj) -> bool:
    """True when a dict has buyer identity fields (not a wrapper like order.customer)."""
    if not isinstance(obj, dict):
        return False
    for key in (
        "firstName", "first_name", "givenName",
        "surname", "lastName", "last_name", "familyName",
        "email", "emailAddress", "email_address",
        "phone", "phoneNumber", "mobile", "mobileNumber",
        "name", "fullName",
    ):
        val = obj.get(key)
        if val not in (None, ""):
            return True
    return False


def _lasoo_buyer_blob(raw: dict) -> dict | None:
    """Buyer person dict from Lasoo Connect invoice shapes.

    Production payloads use either:
    - ``order`` flat person+address fields, or
    - ``order.customer`` / ``order.billingCustomer`` nested person blobs.
    """
    order = raw.get("order") if isinstance(raw.get("order"), dict) else None
    if not order:
        return None
    nested = order.get("customer")
    if isinstance(nested, dict) and (_looks_like_person(nested) or _sibling_address(nested)):
        return nested
    if _looks_like_person(order):
        return order
    return None


def _lasoo_billing_blob(raw: dict) -> dict | None:
    order = raw.get("order") if isinstance(raw.get("order"), dict) else None
    if not order:
        return None
    nested = order.get("billingCustomer")
    if isinstance(nested, dict) and (_looks_like_person(nested) or _sibling_address(nested)):
        return nested
    return None


def _address_candidates(raw: dict, cust: dict) -> list:
    """Collect possible address blobs from Lasoo invoice / customer shapes."""
    # Lasoo Connect Invoices_Search nests buyer + flat address under ``order``
    # or ``order.customer`` / ``order.billingCustomer``.
    order_blob = raw.get("order") if isinstance(raw.get("order"), dict) else {}
    order_customer = order_blob.get("customer") if isinstance(order_blob.get("customer"), dict) else {}
    order_billing = order_blob.get("billingCustomer") if isinstance(order_blob.get("billingCustomer"), dict) else {}
    return [
        cust.get("shippingAddress"),
        cust.get("shipping_address"),
        cust.get("deliveryAddress"),
        cust.get("shipToAddress"),
        cust.get("shipTo"),
        raw.get("shippingAddress"),
        raw.get("shipping_address"),
        raw.get("deliveryAddress"),
        raw.get("delivery_address"),
        raw.get("shipToAddress"),
        raw.get("shipTo"),
        raw.get("destinationAddress"),
        _dig(raw, "shipping.address"),
        _dig(raw, "shipping.shippingAddress"),
        _dig(raw, "shipping.deliveryAddress"),
        _dig(raw, "shipping.destination"),
        _dig(raw, "shipment.address"),
        _dig(raw, "shipment.shippingAddress"),
        _dig(raw, "invoice.shippingAddress"),
        _dig(raw, "invoice.deliveryAddress"),
        _dig(raw, "invoice.shipTo"),
        _dig(raw, "invoice.customer.shippingAddress"),
        _dig(raw, "invoice.customer.address"),
        order_blob.get("shippingAddress"),
        order_customer.get("shippingAddress"),
        _sibling_address(cust),
        _sibling_address(order_customer),
        _sibling_address(order_billing),
        _sibling_address(order_blob),
        _sibling_address(raw),
        _flatten_prefixed_address(raw, "shipping"),
        _flatten_prefixed_address(raw, "delivery"),
        _flatten_prefixed_address(raw, "shipTo"),
        _flatten_prefixed_address(cust, "shipping"),
        _flatten_prefixed_address(cust, "delivery"),
        # Last: raw string street-only on customer (legacy).
        cust.get("address") if isinstance(cust.get("address"), str) else None,
        order_customer.get("address") if isinstance(order_customer.get("address"), str) else None,
        order_blob.get("address") if isinstance(order_blob.get("address"), str) else None,
    ]


def _flatten_prefixed_address(obj: dict | None, prefix: str) -> dict | None:
    """Build an address dict from flat keys like shippingLine1 / deliverySuburb."""
    if not isinstance(obj, dict):
        return None
    prefixes = (prefix, prefix.lower(), prefix[:1].upper() + prefix[1:] if prefix else prefix)
    keys = {
        "line1": ("Line1", "Address1", "Street", "Street1", "AddressLine1", "Address"),
        "line2": ("Line2", "Address2", "Street2", "AddressLine2", "Subaddress"),
        "city": ("City", "Suburb", "Town"),
        "state": ("State", "Region", "Province"),
        "postcode": ("Postcode", "PostalCode", "Zip", "ZipCode"),
        "country": ("Country", "CountryCode", "CountryName"),
        "company": ("Company", "CompanyName", "BusinessName"),
    }
    built = {}
    for field, suffixes in keys.items():
        for pfx in prefixes:
            for suf in suffixes:
                for candidate in (f"{pfx}{suf}", f"{pfx}_{suf}", f"{pfx}{suf[0].lower()}{suf[1:]}"):
                    val = obj.get(candidate)
                    if val not in (None, ""):
                        built[field] = val
                        break
                if field in built:
                    break
            if field in built:
                break
    return built or None


def _normalize_customer(raw: dict) -> dict | None:
    """Flatten customer + contact fields from Lasoo / Marketplacer invoice shapes."""
    cust = _first(
        raw.get("customer"),
        raw.get("customerInfo"),
        raw.get("buyer"),
        raw.get("recipient"),
        raw.get("consignee"),
        _dig(raw, "invoice.customer"),
        _dig(raw, "invoice.buyer"),
        _dig(raw, "shipping.customer"),
        # Prefer order.customer (current Lasoo Connect) over wrapper ``order``.
        _lasoo_buyer_blob(raw),
    )
    if not isinstance(cust, dict):
        cust = {}

    first = _first(
        cust.get("firstName"), cust.get("first_name"), cust.get("givenName"),
        # Marketplacer Invoice top-level buyer fields
        raw.get("buyerFirstName"), raw.get("buyer_first_name"),
        raw.get("customerFirstName"), raw.get("shippingFirstName"),
        _dig(raw, "order.customer.firstName"),
        _dig(raw, "order.firstName"),
        _dig(raw, "shipping.firstName"),
        _dig(raw, "invoice.buyerFirstName"),
    )
    last = _first(
        cust.get("lastName"), cust.get("last_name"), cust.get("familyName"),
        cust.get("surname"), cust.get("Surname"),
        # Marketplacer Invoice top-level buyer fields
        raw.get("buyerSurname"), raw.get("buyer_surname"), raw.get("buyerLastName"),
        raw.get("customerLastName"), raw.get("shippingLastName"),
        _dig(raw, "order.customer.surname"),
        _dig(raw, "order.customer.lastName"),
        _dig(raw, "order.surname"),
        _dig(raw, "order.lastName"),
        _dig(raw, "shipping.lastName"),
        _dig(raw, "invoice.buyerSurname"),
    )
    name = _first(
        cust.get("name"),
        cust.get("fullName"),
        raw.get("customerName"),
        raw.get("shippingName"),
        raw.get("buyerName"),
        " ".join(p for p in (first, last) if p).strip() or None,
    )
    email = _first(
        cust.get("email"), cust.get("emailAddress"), cust.get("email_address"),
        raw.get("buyerEmailAddress"), raw.get("buyer_email_address"), raw.get("buyerEmail"),
        raw.get("customerEmail"), raw.get("email"),
        _dig(raw, "order.customer.emailAddress"),
        _dig(raw, "order.customer.email"),
        _dig(raw, "order.emailAddress"),
        _dig(raw, "order.email"),
        _dig(raw, "shipping.email"),
        _dig(raw, "invoice.buyerEmailAddress"),
    )
    phone = _first(
        cust.get("phone"), cust.get("phoneNumber"), cust.get("mobile"),
        cust.get("mobileNumber"),
        raw.get("buyerPhone"), raw.get("buyer_phone"),
        raw.get("customerPhone"), raw.get("phone"),
        _dig(raw, "order.customer.phone"),
        _dig(raw, "order.phone"),
        _dig(raw, "shipping.phone"),
        _dig(raw, "invoice.buyerPhone"),
    )

    shipping = None
    for candidate in _address_candidates(raw, cust):
        shipping = _normalize_address(candidate)
        if shipping:
            break

    billing_person = _lasoo_billing_blob(raw)
    billing = _normalize_address(
        _first(
            cust.get("billingAddress"),
            cust.get("billing_address"),
            raw.get("buyerBillingAddress"),
            raw.get("billingAddress"),
            _dig(raw, "invoice.billingAddress"),
            _dig(raw, "invoice.buyerBillingAddress"),
            _sibling_address(billing_person),
            _flatten_prefixed_address(raw, "billing"),
        )
    )

    out = {
        "firstName": first or "",
        "lastName": last or "",
        "name": name or "",
        "email": email or "",
        "phone": phone or "",
    }
    company = _first(
        cust.get("company"), cust.get("companyName"),
        raw.get("companyName"), raw.get("billingCompanyName"),
    )
    if company:
        out["company"] = str(company).strip()
    if shipping:
        out["shippingAddress"] = shipping
    if billing:
        out["billingAddress"] = billing
    # Keep original customer blob for anything we didn't map.
    if cust:
        out["_raw"] = cust
    return out if any(out.get(k) for k in ("name", "email", "phone", "firstName", "lastName")) or shipping or billing else None


def _normalize_address(addr) -> dict | None:
    if isinstance(addr, str) and addr.strip():
        # Single-line address string from some Lasoo payloads.
        return {
            "line1": addr.strip(),
            "line2": "",
            "city": "",
            "state": "",
            "postcode": "",
            "country": "",
            "company": "",
        }
    if not isinstance(addr, dict):
        return None
    # Nested { address: {...} } wrappers (not Marketplacer's string ``address`` field)
    nested = addr.get("address")
    if not isinstance(nested, dict):
        nested = _first(addr.get("shippingAddress"), addr.get("deliveryAddress"))
    if isinstance(nested, dict) and not any(
        addr.get(k) for k in ("line1", "address1", "street", "city", "suburb", "postcode", "postalCode")
    ):
        addr = nested
    line1 = _first(
        addr.get("line1"), addr.get("address1"), addr.get("street"), addr.get("street1"),
        addr.get("addressLine1"),
        addr.get("address") if not isinstance(addr.get("address"), dict) else None,
        addr.get("addressLine"),
        addr.get("fullAddress"),
    )
    line2 = _first(
        addr.get("line2"), addr.get("address2"), addr.get("street2"),
        addr.get("addressLine2"), addr.get("subaddress"), addr.get("unit"),
    )
    city = _first(addr.get("city"), addr.get("suburb"), addr.get("town"), addr.get("locality"))
    state = _place_text(
        _first(addr.get("state"), addr.get("region"), addr.get("province"), addr.get("stateCode"))
    )
    postcode = _first(
        addr.get("postcode"), addr.get("postalCode"), addr.get("zip"),
        addr.get("zipCode"), addr.get("postCode"),
    )
    country = _place_text(
        _first(addr.get("country"), addr.get("countryCode"), addr.get("countryName"), addr.get("nation"))
    )
    company = _first(addr.get("company"), addr.get("companyName"), addr.get("businessName"), addr.get("organisation"))
    out = {
        "line1": str(line1 or "").strip(),
        "line2": str(line2 or "").strip(),
        "city": str(city or "").strip(),
        "state": str(state or "").strip(),
        "postcode": str(postcode or "").strip(),
        "country": str(country or "").strip(),
        "company": str(company or "").strip(),
    }
    if not any(out.values()):
        return None
    return out


def _normalize_line_items(raw: dict) -> list:
    items = _first(
        raw.get("lineItems"),
        raw.get("items"),
        raw.get("products"),
        raw.get("variants"),
        _dig(raw, "invoice.lineItems"),
        _dig(raw, "invoice.items"),
    )
    if not isinstance(items, list):
        return []

    normalized = []
    for it in items:
        if not isinstance(it, dict):
            continue
        title = _first(
            it.get("title"), it.get("name"), it.get("productName"),
            it.get("variantName"), it.get("description"),
        )
        # Lasoo Connect nests the keys under ``item`` (variantSKU / externalVariantKey / externalProductKey).
        nested_item = it.get("item") if isinstance(it.get("item"), dict) else {}
        sku = _first(
            it.get("sku"), it.get("SKU"), it.get("sellerSku"),
            nested_item.get("variantSKU"), nested_item.get("sku"),
        )
        variant_key = _first(
            it.get("externalVariantKey"), it.get("variantKey"),
            it.get("external_variant_key"), nested_item.get("externalVariantKey"), sku,
        )
        product_key = _first(
            it.get("externalProductKey"), it.get("productKey"),
            it.get("external_product_key"), nested_item.get("externalProductKey"),
        )
        qty = it.get("quantity") if it.get("quantity") is not None else it.get("qty")
        try:
            qty = int(qty) if qty is not None else 1
        except (TypeError, ValueError):
            qty = 1
        price_cents = _to_cents(
            _first(
                it.get("priceCents"), it.get("salePriceCents"),
                it.get("unitPriceCents"), it.get("lineTotalCents"),
                it.get("price"), it.get("salePrice"), it.get("unitPrice"), it.get("amount"),
            )
        )
        normalized.append({
            "title": title or "",
            "sku": sku or "",
            "externalVariantKey": variant_key or "",
            "externalProductKey": product_key or "",
            "quantity": qty,
            "priceCents": price_cents,
            "lineItemId": _first(it.get("lineItemId"), it.get("id"), it.get("lineId")),
            "imageUrl": _first(it.get("imageUrl"), it.get("image"), it.get("thumbnail")),
            "_raw": it,
        })
    return normalized


def _normalize_totals(raw: dict) -> dict:
    return {
        "totalCents": _to_cents(_first(
            raw.get("totalCents"), raw.get("grandTotalCents"),
            raw.get("total"), raw.get("totalAmount"), raw.get("grandTotal"),
            _dig(raw, "invoice.totalCents"), _dig(raw, "invoice.total"),
        )),
        "subtotalCents": _to_cents(_first(
            raw.get("subtotalCents"), raw.get("subTotalCents"),
            raw.get("subtotal"), raw.get("subTotal"),
            _dig(raw, "invoice.subtotalCents"),
        )),
        "shippingCents": _to_cents(_first(
            raw.get("shippingCents"), raw.get("shippingTotalCents"),
            raw.get("shippingCost"), raw.get("shippingFee"),
            _dig(raw, "shipping.totalCents"), _dig(raw, "invoice.shippingCents"),
        )),
        "taxCents": _to_cents(_first(
            raw.get("taxCents"), raw.get("gstCents"), raw.get("tax"), raw.get("gst"),
            _dig(raw, "invoice.taxCents"),
        )),
        "discountCents": _to_cents(_first(
            raw.get("discountCents"), raw.get("discount"),
            _dig(raw, "invoice.discountCents"),
        )),
        "currency": _first(raw.get("currency"), raw.get("currencyCode"), "AUD") or "AUD",
    }


def _normalize_shipping_info(raw: dict) -> dict | None:
    ship = _first(
        raw.get("shipping"),
        raw.get("shipment"),
        raw.get("shipments"),
        raw.get("delivery"),
        _dig(raw, "invoice.shipping"),
        _dig(raw, "invoice.shipment"),
    )
    if isinstance(ship, list) and ship:
        ship = ship[0]
    if isinstance(ship, dict):
        addr = _normalize_address(_first(
            ship.get("address"),
            ship.get("shippingAddress"),
            ship.get("deliveryAddress"),
            ship.get("destination"),
            ship.get("shipTo"),
        ))
        info = {
            "status": _first(ship.get("status"), ship.get("shippingStatus"), ship.get("state")),
            "method": _first(ship.get("method"), ship.get("shippingMethod"), ship.get("carrier")),
            "trackingNumber": _first(
                ship.get("trackingNumber"), ship.get("shipmentTrackingNumber"), ship.get("tracking"),
            ),
            "trackingUrl": _first(
                ship.get("trackingUrl"), ship.get("shipmentTrackingLink"), ship.get("trackingLink"),
            ),
            "carrier": _first(ship.get("carrier"), ship.get("shipmentCarrier")),
            "dispatchedAt": _first(ship.get("dispatchedAt"), ship.get("shippedAt"), ship.get("dispatched_at")),
            "address": addr,
            "_raw": ship,
        }
        if addr or any(info.get(k) for k in ("status", "method", "trackingNumber", "carrier")):
            return info

    for candidate in _address_candidates(raw, {}):
        addr = _normalize_address(candidate)
        if addr:
            return {"address": addr}
    return None


def _merge_customer(stored: dict | None, from_raw: dict | None) -> dict:
    """Prefer non-empty stored fields; fill gaps from a fresh parse of Lasoo raw JSON."""
    a = stored if isinstance(stored, dict) else {}
    b = from_raw if isinstance(from_raw, dict) else {}
    out = {
        "firstName": a.get("firstName") or b.get("firstName") or "",
        "lastName": a.get("lastName") or b.get("lastName") or "",
        "name": a.get("name") or b.get("name") or "",
        "email": a.get("email") or b.get("email") or "",
        "phone": a.get("phone") or b.get("phone") or "",
    }
    ship = a.get("shippingAddress") if isinstance(a.get("shippingAddress"), dict) else None
    if not ship or not any(ship.values()):
        ship = b.get("shippingAddress") if isinstance(b.get("shippingAddress"), dict) else None
    bill = a.get("billingAddress") if isinstance(a.get("billingAddress"), dict) else None
    if not bill or not any(bill.values()):
        bill = b.get("billingAddress") if isinstance(b.get("billingAddress"), dict) else None
    if ship:
        out["shippingAddress"] = ship
    if bill:
        out["billingAddress"] = bill
    return out


def _order_dates(raw: dict) -> dict:
    return {
        "orderedAt": _first(
            raw.get("orderedAt"), raw.get("orderDate"), raw.get("createdAt"),
            raw.get("created_at"), raw.get("date"),
            _dig(raw, "invoice.createdAt"), _dig(raw, "invoice.orderDate"),
        ),
        "paidAt": _first(raw.get("paidAt"), raw.get("paid_at"), _dig(raw, "invoice.paidAt")),
        "updatedAt": _first(raw.get("updatedAt"), raw.get("updated_at")),
        # Etsy's "Ship by" day, from the orders file. Etsy orders only.
        "shipBy": (raw.get("shipBy") or None) if raw.get("fileFormat") == "etsy" else None,
    }


def build_order_details(raw: dict | None, customer_info=None, line_items=None, total_cents=None) -> dict:
    """Normalized view of an order for the API/UI (works from raw and/or stored fields)."""
    raw = raw if isinstance(raw, dict) else {}
    from_raw = _normalize_customer(raw) or {}
    stored = customer_info if isinstance(customer_info, dict) else {}
    # Always re-parse raw so shipping/customer apply even when older thin
    # customer_info_json was persisted (e.g. CreateTestOrder).
    customer = _merge_customer(stored, from_raw)
    items = line_items if isinstance(line_items, list) else _normalize_line_items(raw)
    # If stored line items look un-normalized (no title keys), re-normalize from raw.
    if items and isinstance(items[0], dict) and "title" not in items[0] and raw:
        items = _normalize_line_items(raw) or items
    totals = _normalize_totals(raw)
    if totals.get("totalCents") is None and total_cents is not None:
        totals["totalCents"] = total_cents
    shipping = _normalize_shipping_info(raw)
    if (not shipping or not shipping.get("address")) and isinstance(customer.get("shippingAddress"), dict):
        shipping = {**(shipping or {}), "address": customer["shippingAddress"]}
    dates = _order_dates(raw)
    return {
        "customer": {
            "firstName": customer.get("firstName") or "",
            "lastName": customer.get("lastName") or "",
            "name": customer.get("name") or "",
            "email": customer.get("email") or "",
            "phone": customer.get("phone") or "",
        },
        "shippingAddress": (
            (shipping or {}).get("address")
            or customer.get("shippingAddress")
            or None
        ),
        "billingAddress": customer.get("billingAddress") or None,
        "lineItems": items,
        "totals": totals,
        "shipping": shipping,
        "dates": dates,
        "marketplaceStatus": _first(raw.get("status"), raw.get("invoiceStatus"), _dig(raw, "invoice.status")),
    }


def _norm_match_key(value) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _db_match_key(field):
    """Database version of :func:`_norm_match_key`: lower case, trimmed, runs of spaces made one."""
    from django.db.models import Value
    from django.db.models.functions import Lower, Replace, Trim

    expr = Lower(Trim(field))
    for _ in range(3):  # "    " -> "  " -> " ": enough for the double spaces seen in titles
        expr = Replace(expr, Value("  "), Value(" "))
    return expr


def _listing_lookup_indexes(store, keys=None, titles=None):
    """Build match indexes from local StoreListing rows for order line enrichment.

    ``keys`` / ``titles`` (normalised with :func:`_norm_match_key`) limit the read to the
    listings that can match those orders, instead of every listing of the store.
    """
    from django.db.models import Q

    from .models import StoreListing

    by_variant: dict[str, object] = {}
    by_sku: dict[str, object] = {}
    by_title: dict[str, object] = {}
    rows = StoreListing.objects.filter(store=store).only(
        "sku", "external_variant_key", "external_product_key", "title", "vendor_url",
    )
    if keys is not None or titles is not None:
        keys = sorted(set(keys or ()) - {""})
        titles = sorted(set(titles or ()) - {""})
        if not keys and not titles:
            return by_variant, by_sku, by_title
        rows = rows.annotate(
            _variant_k=_db_match_key("external_variant_key"),
            _product_k=_db_match_key("external_product_key"),
            _sku_k=_db_match_key("sku"),
            _title_k=_db_match_key("title"),
        ).filter(
            Q(_variant_k__in=keys) | Q(_product_k__in=keys) | Q(_sku_k__in=keys) | Q(_title_k__in=titles)
        )
    for listing in rows:
        vk = _norm_match_key(listing.external_variant_key)
        if vk and vk not in by_variant:
            by_variant[vk] = listing
        pk = _norm_match_key(listing.external_product_key)
        if pk and pk not in by_variant:
            by_variant[pk] = listing
        sku = _norm_match_key(listing.sku)
        if sku and sku not in by_sku:
            by_sku[sku] = listing
        title = _norm_match_key(listing.title)
        if title and title not in by_title:
            by_title[title] = listing
    return by_variant, by_sku, by_title


def _line_item_match_keys(item: dict):
    """(SKU-like keys in match order, title key) of one order line, all normalised."""
    raw = item.get("_raw") if isinstance(item.get("_raw"), dict) else {}
    nested = raw.get("item") if isinstance(raw.get("item"), dict) else {}
    keys = [
        _norm_match_key(key) for key in (
            item.get("externalVariantKey"),
            item.get("externalProductKey"),
            item.get("sku"),
            nested.get("variantSKU"),
            nested.get("externalVariantKey"),
            nested.get("externalProductKey"),
            raw.get("externalVariantKey"),
            raw.get("variantKey"),
            raw.get("externalProductKey"),
            raw.get("sku"),
            raw.get("SKU"),
            raw.get("sellerSku"),
        )
    ]
    title = _norm_match_key(item.get("title") or item.get("name") or raw.get("title") or raw.get("productName"))
    return keys, title


def _match_listing_for_line_item(item: dict, by_variant, by_sku, by_title):
    if not isinstance(item, dict):
        return None
    keys, title = _line_item_match_keys(item)
    for nk in keys:
        if nk and nk in by_variant:
            return by_variant[nk]
        if nk and nk in by_sku:
            return by_sku[nk]
    if title and title in by_title:
        return by_title[title]
    return None


def listing_lookup_cache(store, orders=None):
    """Return a callable giving the store's listing indexes, built at most once.

    Pass it as ``indexes`` to ``enrich_order_line_items`` when enriching many
    orders of one store, so the store's listings are read once per request
    instead of once per order. With ``orders``, only the listings that can match
    those orders' lines are read (a store can have tens of thousands of listings).
    """
    built = []

    def get():
        if not built:
            if orders is None:
                built.append(_listing_lookup_indexes(store))
            else:
                keys, titles = set(), set()
                for order in orders:
                    details = build_order_details(
                        order.raw_response_json,
                        customer_info=order.customer_info_json,
                        line_items=order.line_items_json,
                        total_cents=order.total_amount_cents,
                    )
                    for item in details.get("lineItems") or []:
                        if isinstance(item, dict):
                            item_keys, title = _line_item_match_keys(item)
                            keys.update(item_keys)
                            titles.add(title)
                built.append(_listing_lookup_indexes(store, keys=keys, titles=titles))
        return built[0]

    return get


def enrich_order_line_items(details: dict, store, indexes=None) -> dict:
    """Attach marketplaceSku / vendorUrl from local StoreListing matches.

    Also sets top-level ``sourceLinks`` for the orders list column:
    unique vendor URLs across line items (empty when none matched).
    ``indexes`` is an optional ``listing_lookup_cache(store)`` to reuse.
    """
    if not isinstance(details, dict) or store is None:
        return details
    items = details.get("lineItems")
    if not isinstance(items, list) or not items:
        details["sourceLinks"] = []
        return details

    by_variant, by_sku, by_title = indexes() if indexes else _listing_lookup_indexes(store)
    enriched = []
    source_links: list[str] = []
    seen_links: set[str] = set()
    for it in items:
        if not isinstance(it, dict):
            enriched.append(it)
            continue
        row = dict(it)
        listing = _match_listing_for_line_item(row, by_variant, by_sku, by_title)
        marketplace_sku = ""
        vendor_url = ""
        if listing is not None:
            marketplace_sku = (listing.sku or listing.external_variant_key or "").strip()
            vendor_url = (listing.vendor_url or "").strip()
        # Prefer Lasoo-provided SKU when present; otherwise use our listing SKU.
        if not (row.get("sku") or "").strip() and marketplace_sku:
            row["sku"] = marketplace_sku
        row["marketplaceSku"] = marketplace_sku or (row.get("sku") or row.get("externalVariantKey") or "")
        row["vendorUrl"] = vendor_url
        if vendor_url and vendor_url not in seen_links:
            seen_links.add(vendor_url)
            source_links.append(vendor_url)
        enriched.append(row)

    details["lineItems"] = enriched
    details["sourceLinks"] = source_links
    return details


def _upsert_order(user, store, environment, raw: dict) -> MarketplaceOrder:
    invoice_id = _first(
        raw.get("id"),
        raw.get("invoiceId"),
        raw.get("invoiceNumber"),
        raw.get("externalOrderKey"),
        raw.get("orderKey"),
        _dig(raw, "invoice.id"),
        _dig(raw, "invoice.invoiceNumber"),
    )
    order_key = str(invoice_id or "")
    invoice_number = str(
        _first(raw.get("invoiceNumber"), raw.get("invoice"), _dig(raw, "invoice.invoiceNumber"), invoice_id)
        or ""
    )
    customer = _normalize_customer(raw)
    line_items = _normalize_line_items(raw)
    totals = _normalize_totals(raw)

    defaults = {
        "user": user,
        "invoice_number": invoice_number,
        "customer_info_json": customer,
        "line_items_json": line_items,
        "total_amount_cents": totals.get("totalCents"),
        "status": _map_status(_lasoo_status_value(raw)),
        "raw_response_json": raw,
    }
    order, created = persist_marketplace_order(
        store=store,
        external_order_key=order_key,
        environment=environment,
        defaults=defaults,
    )
    from .shopify.orders import push_new_order_to_shopify
    push_new_order_to_shopify(order, store, created=created)
    return order


def _to_cents(value):
    if value is None:
        return None
    try:
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            # Heuristic: values >= 1000 without a decimal are usually already cents
            # for marketplace totals; leave small ints as cents too (Lasoo uses cents).
            return value
        text = str(value).strip().replace(",", "")
        if "." in text:
            return int(round(float(text) * 100))
        return int(text)
    except (TypeError, ValueError):
        return None


def _lasoo_status_value(raw: dict):
    """Invoice status from Lasoo Connect shapes (string, nested, or status object)."""
    return _status_text(_first(
        raw.get("status"),
        raw.get("invoiceStatus"),
        _dig(raw, "invoice.status"),
        _dig(raw, "invoice.invoiceStatus"),
    ))


def _status_text(value):
    if value is None or value == "":
        return None
    if isinstance(value, dict):
        return _status_text(_first(
            value.get("name"), value.get("code"), value.get("status"),
            value.get("label"), value.get("value"),
        ))
    text = str(value).strip()
    return text or None


def _map_status(raw_status) -> str | None:
    """Map a Lasoo/Marketplacer status string. Unknown/empty → None (keep local)."""
    text = _status_text(raw_status)
    if not text:
        return None
    text = text.lower().replace(" ", "_").replace("-", "_")
    mapping = {
        "new": OrderStatus.NEW,
        "paid": OrderStatus.PAID,
        "cancelled": OrderStatus.CANCELLED,
        "canceled": OrderStatus.CANCELLED,
        "refunded": OrderStatus.REFUNDED,
        "sent": OrderStatus.SENT,
        "shipped": OrderStatus.SENT,
        "out_for_delivery": OrderStatus.SHIPPING_SUBMITTED,
        "shipping_submitted": OrderStatus.SHIPPING_SUBMITTED,
        "delivered": OrderStatus.SHIPPING_COMPLETE,
        "shipping_complete": OrderStatus.SHIPPING_COMPLETE,
        "complete": OrderStatus.SHIPPING_COMPLETE,
        "completed": OrderStatus.SHIPPING_COMPLETE,
    }
    return mapping.get(text)


_CANCEL_BLOCKED = {
    OrderStatus.CANCELLED,
    OrderStatus.REFUNDED,
    OrderStatus.SHIPPING_COMPLETE,
}

# Lasoo (Marketplacer) seller cancel reasons — pre-dispatch.
# Connect does not expose RefundReason.preDispatchRefundReasons, so we ship the
# marketplace’s usual cancel set and merge any reasons already used via Refunds_Search.
LASOO_PRE_DISPATCH_CANCEL_REASONS = [
    "Out of stock",
    "Unable to fulfill",
    "Pricing error",
    "Incorrect listing",
    "Damaged / unsellable",
    "Shipping restriction",
    "Customer requested cancellation",
    "Other",
]


def _invoice_id_for_api(order: MarketplaceOrder):
    for candidate in (order.external_order_key, order.invoice_number):
        text = str(candidate or "").strip()
        if text.isdigit():
            return int(text)
    return order.external_order_key or order.invoice_number


def _cents(value, default=0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _lasoo_item_id(value):
    """Lasoo refund lines store the connect line id as an Int itemId."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    text = str(value or "").strip()
    if text.isdigit():
        return int(text)
    return value


def _refund_line_items(order: MarketplaceOrder, reason: str) -> list[dict]:
    items = order.line_items_json
    if not isinstance(items, list):
        return []

    out = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        nested = raw.get("_raw") if isinstance(raw.get("_raw"), dict) else {}
        line_id = (
            raw.get("lineItemId")
            or raw.get("id")
            or nested.get("id")
            or nested.get("lineItemId")
            or nested.get("itemId")
        )
        if line_id is None:
            continue
        item_id = _lasoo_item_id(line_id)
        qty = raw.get("quantity")
        if qty is None:
            qty = raw.get("qty")
        if qty is None:
            qty = nested.get("quantity")
        qty = _cents(qty, default=1)
        if qty < 1:
            qty = 1
        sale = _cents(
            raw.get("priceCents")
            if raw.get("priceCents") is not None
            else raw.get("salePriceCents")
            if raw.get("salePriceCents") is not None
            else nested.get("salePriceCents")
        )
        original = _cents(
            nested.get("originalPriceCents")
            if nested.get("originalPriceCents") is not None
            else raw.get("originalPriceCents")
            if raw.get("originalPriceCents") is not None
            else nested.get("originalPricePerItemCents"),
            default=sale,
        )
        if original <= 0:
            original = sale
        total = raw.get("totalCents")
        if total is None:
            total = nested.get("totalCents")
        if total is None:
            total = sale * qty
        total = _cents(total)
        out.append(
            {
                "itemId": item_id,
                "lineItemId": item_id,
                "quantity": qty,
                "purchasedQuantity": qty,
                # A full line refund returns every unit. A partial amount sets this to 0.
                "refundQuantity": qty,
                "reason": reason,
                "salePriceCents": sale,
                "purchasePricePerItemCents": sale,
                "originalPricePerItemCents": original,
                "amountPerItemCents": sale,
                "totalCents": total,
                "refundAmountCents": total,
            }
        )
    return out


# The fields of a Lasoo refund item, as Refunds_Search returns them. Lasoo
# writes each entry of ``items`` straight to its database after it has already
# saved the refund, so one extra key fails the insert and leaves a refund with
# no items behind (invoice 1077863 got two that way on 2026-11-26).
LASOO_REFUND_ITEM_FIELDS = (
    "itemId",
    "purchasePricePerItemCents",
    "originalPricePerItemCents",
    "purchasedQuantity",
    "refundQuantity",
    "refundAmountCents",
)

# Refund statuses that no longer pay anything back.
_LASOO_DEAD_REFUND_WORDS = ("VOID", "CANCEL", "REJECT", "DECLIN")


def _lasoo_refund_items(lines: list[dict]) -> list[dict]:
    return [{k: line[k] for k in LASOO_REFUND_ITEM_FIELDS if k in line} for line in lines]


def _lasoo_invoice_refunds(client: LasooClient, order: MarketplaceOrder) -> list[dict] | None:
    """Live refunds Lasoo has on this invoice, or None when Lasoo could not be asked."""
    invoice_id = _invoice_id_for_api(order)
    payload = build_payload(
        "refunds_search",
        data={"page": 1, "take": 50, "invoiceId": invoice_id},
        auth=client.auth_key,
    )
    result = client.send("refunds_search", payload)
    if not _lasoo_results_ok(result) or not isinstance(result.data, dict):
        return None
    results = result.data.get("results")
    refunds = results.get("refunds") if isinstance(results, dict) else None
    if not isinstance(refunds, list):
        return None
    live = []
    for raw in refunds:
        if not isinstance(raw, dict) or str(raw.get("invoiceId")) != str(invoice_id):
            continue
        status = str(raw.get("status") or "").upper()
        if any(word in status for word in _LASOO_DEAD_REFUND_WORDS):
            continue
        live.append(raw)
    return live


def _describe_lasoo_refunds(order: MarketplaceOrder, refunds: list[dict]) -> str:
    currency = _order_currency(order, "lasoo")
    parts = []
    for raw in refunds:
        status = str(raw.get("status") or "").replace("_", " ").lower() or "unknown status"
        amount = _money_label(_cents(raw.get("refundAmountCents")), currency)
        parts.append(f"#{raw.get('id')} ({amount}, {status})")
    return ", ".join(parts)


def _lasoo_refund_block(order: MarketplaceOrder, refunds: list[dict] | None) -> str | None:
    """Why a new Lasoo refund must not be sent, or None when it is safe to send.

    Lasoo can save a refund and still answer with an error, so a retry would
    pay the buyer twice. Refunds on Lasoo beyond what SellerPilot recorded mean
    that happened (or someone refunded in the Lasoo portal), so stop.
    """
    if refunds is None:
        return (
            "Could not check Lasoo for refunds already on this invoice, so nothing was sent. "
            "Try again in a minute."
        )
    on_lasoo = sum(_cents(r.get("refundAmountCents")) for r in refunds)
    recorded = int(order.refunded_amount_cents or 0)
    if on_lasoo > recorded:
        return (
            f"Lasoo already has refund {_describe_lasoo_refunds(order, refunds)} on invoice "
            f"{order.invoice_number or order.external_order_key} that SellerPilot did not record. "
            "Nothing was sent, so no new refund was made. Check the invoice in the Lasoo portal "
            "and void any duplicate there."
        )
    return None


def _send_lasoo_refund(
    client: LasooClient, order: MarketplaceOrder, data: dict, refunds_before: list[dict]
) -> tuple[bool, str]:
    """Send Refunds_Create. Returns (accepted, error message for the user)."""
    payload = build_payload("refunds_create", data=data, auth=client.auth_key)
    result = client.send("refunds_create", payload)
    if _lasoo_results_ok(result):
        return True, ""
    message = _lasoo_error_message(result)
    reason = message.removeprefix("Lasoo refused the refund: ").removesuffix(" The order was left unchanged.")
    before_ids = {r.get("id") for r in refunds_before}
    after = _lasoo_invoice_refunds(client, order)
    saved = [r for r in (after or []) if r.get("id") not in before_ids]
    if saved:
        message = (
            f"Lasoo saved refund {_describe_lasoo_refunds(order, saved)} but then returned an "
            f"error ({reason}). Do not retry. "
            "Check the refund in the Lasoo portal and void it if this order should not be refunded. "
            "The order was left unchanged here."
        )
    elif after is None:
        message = (
            f"{message.removesuffix(' The order was left unchanged.')} Lasoo may still have saved "
            "the refund; check the invoice in the Lasoo portal before you retry. "
            "The order was left unchanged here."
        )
    logger.warning(
        "Lasoo refund rejected order=%s invoice=%s: %s",
        order.external_order_key,
        order.invoice_number,
        message,
    )
    return False, message


def _lasoo_results_ok(result) -> bool:
    """True when Lasoo HTTP layer succeeded and nested results.success is not false."""
    if not result.ok:
        return False
    data = result.data
    if not isinstance(data, dict):
        return True
    results = data.get("results")
    if isinstance(results, dict) and results.get("success") is False:
        return False
    return True


def _lasoo_error_message(result) -> str:
    data = result.data if isinstance(result.data, dict) else {}
    results = data.get("results") if isinstance(data.get("results"), dict) else {}
    for candidate in (
        results.get("message"),
        results.get("error"),
        result.message,
        data.get("message"),
        data.get("error"),
    ):
        text = str(candidate or "").strip()
        if not text or text.lower() == "no message":
            continue
        # Lasoo passes database (Prisma) errors through as one long dump. Show
        # the line that says what was wrong instead of the whole dump.
        if "prisma" in text.lower() or "Invalid `" in text:
            reason = _prisma_error_reason(text)
            if reason:
                return f"Lasoo refused the refund: {reason}"
            return "Lasoo refund API failed (server error). The order was left unchanged."
        return text[:400]
    return "Lasoo cancel/refund request failed."


_PRISMA_REASON_HINTS = (
    "unknown arg",
    "unknown field",
    "argument",
    "is missing",
    "invalid value",
    "got invalid",
    "must not be null",
    "constraint",
    "not found",
    "required",
    "expected",
    "no record",
)


def _prisma_error_reason(text: str) -> str:
    """Return the useful line of a Prisma error, or "" when there is none.

    A Prisma error repeats the whole query, then says what was wrong on the last
    lines, for example "Unknown argument `itemId`" or "Argument `x` is missing.".
    """
    lines = [ln.strip() for ln in str(text).replace("\\n", "\n").splitlines()]
    lines = [ln for ln in lines if ln]
    found = []
    for line in lines:
        low = line.lower()
        if low.startswith("invalid `") or "invocation" in low:
            continue
        # Lines of the echoed query are bits of JSON, not sentences.
        if line[0] in "{}[]+~-→" or line.endswith((",", "{", "[")):
            continue
        if any(h in low for h in _PRISMA_REASON_HINTS):
            found.append(line)
    if not found and lines:
        last = lines[-1]
        if last[0] not in "{}[]" and not last.lower().startswith("invalid `"):
            found.append(last)
    return " ".join(found)[:300].strip()


def _reason_option(label: str) -> dict:
    text = (label or "").strip()
    return {"value": text, "label": text}


def _lasoo_reasons_from_refunds(client: LasooClient) -> list[str]:
    """Collect distinct refundReason values already present for this retailer."""
    payload = build_payload(
        "refunds_search",
        data={"page": 1, "take": 100, "includeReasons": True},
        auth=client.auth_key,
    )
    result = client.send("refunds_search", payload)
    if not result.ok or not isinstance(result.data, dict):
        return []
    results = result.data.get("results") if isinstance(result.data.get("results"), dict) else {}
    refunds = results.get("refunds") if isinstance(results.get("refunds"), list) else []
    found = []
    seen = set()
    for raw in refunds:
        if not isinstance(raw, dict):
            continue
        reason = str(raw.get("refundReason") or raw.get("reason") or "").strip()
        if not reason or reason.lower() in seen:
            continue
        seen.add(reason.lower())
        found.append(reason)
    return found


def cancel_reasons(store) -> dict:
    """Return cancel/refund reasons for the store's marketplace (for the Orders UI)."""
    kind = marketplace_kind(store.marketplace)
    if kind == "reverb":
        from .reverb import orders as reverb_orders
        return reverb_orders.cancel_reasons()
    if kind == "mydeal":
        from .mydeal import orders as mydeal_orders
        return mydeal_orders.cancel_reasons()
    if kind == "etsy":
        from .etsy import orders as etsy_orders
        return {
            "ok": True,
            "marketplace": "etsy",
            "environment": "production",
            "source": "etsy_unsupported",
            "reasons": etsy_orders.cancel_reasons(store),
        }
    if kind == "bunnings":
        from .bunnings import orders as bunnings_orders
        return bunnings_orders.cancel_reasons()
    if kind == "temu":
        from .temu import orders as temu_orders
        return temu_orders.cancel_reasons()
    if kind == "shopify":
        from .shopify import store_orders as shopify_store_orders
        return shopify_store_orders.cancel_reasons()
    if kind != "lasoo":
        raise MarketplaceError(
            f'Cancel reasons are not available for "{kind or "this marketplace"}" yet.'
        )

    environment = store.lasoo_environment or "staging"
    client = LasooClient(store, environment)

    # Start with Lasoo pre-dispatch (cancellation) reasons, then merge live history.
    ordered = list(LASOO_PRE_DISPATCH_CANCEL_REASONS)
    seen = {r.lower() for r in ordered}
    source = "lasoo_pre_dispatch"
    try:
        for reason in _lasoo_reasons_from_refunds(client):
            if reason.lower() in seen:
                continue
            # Keep "Other" last if present.
            if ordered and ordered[-1].lower() == "other":
                ordered.insert(-1, reason)
            else:
                ordered.append(reason)
            seen.add(reason.lower())
            source = "lasoo_pre_dispatch+refunds_search"
    except Exception:  # noqa: BLE001
        logger.exception("Could not enrich Lasoo cancel reasons from Refunds_Search")

    return {
        "ok": True,
        "marketplace": "lasoo",
        "environment": environment,
        "source": source,
        "reasons": [_reason_option(r) for r in ordered],
    }


def cancel(order: MarketplaceOrder, *, reason: str = "") -> dict:
    """Cancel an order on the marketplace and mark it cancelled locally.

    Lasoo: Refunds_Create. Reverb: seller-initiated refund_requests (full refund).
    MyDeal: POST /orders/{id}/cancel for unshipped orders.
    A Lasoo order is marked cancelled here only after Lasoo accepts the refund.
    Shopify is cancelled only when the marketplace accepted.
    """
    kind = marketplace_kind(order.store.marketplace)
    if kind == "reverb":
        from .reverb import orders as reverb_orders
        result = reverb_orders.cancel(order, reason=reason)
    elif kind == "mydeal":
        from .mydeal import orders as mydeal_orders
        result = mydeal_orders.cancel(order, reason=reason)
    elif kind == "etsy":
        from .etsy import orders as etsy_orders
        result = etsy_orders.cancel(order, reason=reason)
    elif kind == "bunnings":
        from .bunnings import orders as bunnings_orders
        result = bunnings_orders.cancel(order, reason=reason)
    elif kind == "temu":
        from .temu import orders as temu_orders
        result = temu_orders.cancel(order, reason=reason)
    elif kind == "shopify":
        from .shopify import store_orders as shopify_store_orders
        result = shopify_store_orders.cancel(order, reason=reason)
    else:
        result = _cancel_lasoo(order, reason=reason)
    if result.get("marketplace_ok"):
        from .shopify.orders import cancel_shopify_order
        cancel_shopify_order(order, order.store)
    return result


def _cancel_lasoo(order: MarketplaceOrder, *, reason: str = "") -> dict:
    _require_lasoo(order.store)
    if order.status in _CANCEL_BLOCKED:
        return {
            "ok": True,
            "marketplace_ok": True,
            "message": f"Order is already {order.status.replace('_', ' ')}.",
        }

    reason_text = (reason or "").strip() or "Seller cancellation"
    client = LasooClient(order.store, order.environment)
    line_items = _refund_line_items(order, reason_text)
    amount = order.total_amount_cents
    if amount is None:
        amount = sum(int(i.get("totalCents") or 0) for i in line_items)
    amount = int(amount or 0)
    already = int(order.refunded_amount_cents or 0)
    # A later cancel refunds only what is still unpaid back, so a prior
    # partial refund is not sent to Lasoo a second time.
    if already > 0:
        amount = max(0, amount - already)
        line_items = _scale_refund_lines(line_items, amount) if amount else []

    refunds_before = _lasoo_invoice_refunds(client, order)
    blocked = _lasoo_refund_block(order, refunds_before)
    if blocked:
        return {"ok": False, "marketplace_ok": False, "message": blocked}

    data = {
        "invoiceId": _invoice_id_for_api(order),
        "refundReason": reason_text,
        "items": _lasoo_refund_items(line_items),
        "lineItemIds": [i["itemId"] for i in line_items],
        "itemsToBeReturned": False,
        "partialRefund": already > 0,
        "refundAmountCents": amount,
        "refundPostage": False,
        "returnAddress": "",
        "partialRefundNote": "Remainder after a partial refund." if already > 0 else "",
        "notes": reason_text,
    }
    accepted, message = _send_lasoo_refund(client, order, data, refunds_before)
    if not accepted:
        if "left unchanged" not in message.lower():
            message = f"{message} The order was left unchanged."
        return {
            "ok": False,
            "marketplace_ok": False,
            "message": message,
        }

    order.status = OrderStatus.CANCELLED
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    order.raw_response_json = {
        **raw,
        "_local_cancel": {
            "reason": reason_text,
            "marketplace_ok": True,
            "marketplace_message": None,
        },
    }
    order.save(update_fields=["status", "raw_response_json", "updated_at"])
    return {
        "ok": True,
        "marketplace_ok": True,
        "message": "Order cancelled on Lasoo and marked cancelled here.",
    }


# Marketplaces whose clients already expose a refund call. Etsy, Bunnings, and
# Temu only cancel, so a percent of the total cannot be sent there.
PARTIAL_REFUND_MARKETPLACES = ("lasoo", "reverb", "mydeal")


def _parse_refund_percent(value) -> Decimal:
    text = str(value if value is not None else "").strip()
    if not text:
        raise MarketplaceError("Enter the percent of the order to refund.")
    try:
        percent = Decimal(text)
    except InvalidOperation as exc:
        raise MarketplaceError("Percent must be a number.") from exc
    # JSON numbers can carry binary noise (15.11 -> 15.10999...). Snap to cents of a percent.
    percent = percent.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if percent <= 0 or percent >= 100:
        raise MarketplaceError("A partial refund must be more than 0% and less than 100% of the order.")
    return percent


def _refund_cents_for_percent(total_cents: int, percent: Decimal) -> int:
    amount = (Decimal(int(total_cents)) * percent / Decimal(100)).quantize(
        Decimal("1"),
        rounding=ROUND_HALF_UP,
    )
    return int(amount)


def allocate_cents(weights: list[int], amount: int) -> list[int]:
    """Split ``amount`` across ``weights`` so the shares sum to ``amount``."""
    if not weights:
        return []
    total_weight = sum(max(0, int(w)) for w in weights)
    if amount <= 0 or total_weight <= 0:
        return [0] * len(weights)
    shares = [(int(amount) * max(0, int(w))) // total_weight for w in weights]
    leftover = int(amount) - sum(shares)
    order = sorted(
        range(len(weights)),
        key=lambda i: (int(amount) * max(0, int(weights[i]))) % total_weight,
        reverse=True,
    )
    for index in order:
        if leftover <= 0:
            break
        shares[index] += 1
        leftover -= 1
    return shares


def _order_currency(order: MarketplaceOrder, kind: str) -> str:
    raw = order.raw_response_json if isinstance(order.raw_response_json, dict) else {}
    currency = str(raw.get("currency") or "").strip().upper()
    if not currency:
        reverb = raw.get("_reverb") if isinstance(raw.get("_reverb"), dict) else {}
        total = reverb.get("total") if isinstance(reverb.get("total"), dict) else {}
        currency = str(total.get("currency") or "").strip().upper()
    if currency:
        return currency
    return "USD" if kind == "reverb" else "AUD"


def _money_label(cents: int, currency: str) -> str:
    return f"{currency} {int(cents) / 100:.2f}".strip()


def _record_partial_refund(
    order: MarketplaceOrder,
    *,
    percent: Decimal,
    refund_cents: int,
    reason: str,
    note: str,
    marketplace: str,
) -> None:
    history = order.partial_refunds_json if isinstance(order.partial_refunds_json, list) else []
    history = list(history)
    history.append(
        {
            "percent": format(percent, "f"),
            "refund_amount_cents": int(refund_cents),
            "reason": reason,
            "note": note,
            "marketplace": marketplace,
            "at": timezone.now().isoformat(),
        }
    )
    order.refunded_amount_cents = int(order.refunded_amount_cents or 0) + int(refund_cents)
    order.partial_refunds_json = history
    order.save(update_fields=["refunded_amount_cents", "partial_refunds_json", "updated_at"])


def partial_refund(order: MarketplaceOrder, *, percent, reason: str = "", note: str = "") -> dict:
    """Refund a portion of the order total and leave the order open.

    Lasoo uses Refunds_Create with partialRefund. Reverb posts a smaller
    refund_amount. MyDeal posts /orders/{id}/refund for a shipped order.
    The local refund total is stored only after the marketplace accepts.
    """
    kind = marketplace_kind(order.store.marketplace)
    if kind not in PARTIAL_REFUND_MARKETPLACES:
        raise MarketplaceError(
            "Partial refund is available for Lasoo, Reverb, and MyDeal. "
            "This marketplace has no refund route."
        )
    if order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        raise MarketplaceError(f"Order is already {order.status.replace('_', ' ')}.")

    parsed = _parse_refund_percent(percent)
    if order.total_amount_cents is None or int(order.total_amount_cents) <= 0:
        raise MarketplaceError("Order total is missing. Fetch orders again and retry.")
    total = int(order.total_amount_cents)
    refund_cents = _refund_cents_for_percent(total, parsed)
    already = int(order.refunded_amount_cents or 0)
    remaining = total - already
    if refund_cents <= 0:
        raise MarketplaceError("That percent rounds to 0.00. Choose a larger percent.")
    if refund_cents > remaining:
        raise MarketplaceError(
            f"Only {_money_label(max(remaining, 0), _order_currency(order, kind))} "
            "is still refundable on this order."
        )
    if refund_cents == remaining and already + refund_cents >= total:
        raise MarketplaceError(
            "That percent would refund the rest of the order. Use Cancel for a full refund."
        )

    reason_text = (reason or "").strip() or "Partial refund"
    note_text = (note or "").strip()
    if kind == "reverb":
        from .reverb import orders as reverb_orders
        result = reverb_orders.partial_refund(
            order,
            refund_cents=refund_cents,
            reason=reason_text,
            note=note_text,
            percent=parsed,
        )
    elif kind == "mydeal":
        from .mydeal import orders as mydeal_orders
        result = mydeal_orders.partial_refund(
            order,
            refund_cents=refund_cents,
            reason=reason_text,
            note=note_text,
            percent=parsed,
        )
    else:
        result = _partial_refund_lasoo(
            order,
            refund_cents=refund_cents,
            reason=reason_text,
            note=note_text,
            percent=parsed,
        )

    if not result.get("marketplace_ok"):
        return result

    _record_partial_refund(
        order,
        percent=parsed,
        refund_cents=refund_cents,
        reason=reason_text,
        note=note_text,
        marketplace=kind,
    )
    currency = _order_currency(order, kind)
    result.update(
        {
            "ok": True,
            "marketplace_ok": True,
            "percent": format(parsed, "f"),
            "refund_amount_cents": refund_cents,
            "refunded_amount_cents": order.refunded_amount_cents,
            "message": (
                f"Refunded {format(parsed, 'f')}% ({_money_label(refund_cents, currency)}) "
                f"on {kind.title()}. The order stays open."
            ),
        }
    )
    return result


def _scale_refund_lines(lines: list[dict], refund_cents: int) -> list[dict]:
    """Put ``refund_cents`` on the lines without changing the price the buyer paid.

    Lasoo copies ``salePriceCents`` into ``purchasePricePerItemCents``. Writing the
    partial amount there makes the refund line look like a cheaper item and leaves
    ``refundAmountCents`` at 0. A partial amount also keeps ``refundQuantity`` at 0
    so one unit is not returned at the full price.
    """
    if not lines:
        return []
    weights = [max(0, int(line.get("totalCents") or 0)) for line in lines]
    if sum(weights) <= 0:
        weights = [1] * len(lines)
    shares = allocate_cents(weights, refund_cents)
    scaled = []
    for line, share in zip(lines, shares):
        if share <= 0:
            continue
        purchased = _cents(line.get("purchasedQuantity") or line.get("quantity"), default=1)
        if purchased < 1:
            purchased = 1
        sale = _cents(line.get("salePriceCents"))
        line_total = _cents(line.get("totalCents"))
        whole_line = line_total > 0 and share == line_total
        scaled.append(
            {
                **line,
                "quantity": purchased,
                "purchasedQuantity": purchased,
                "salePriceCents": sale,
                "purchasePricePerItemCents": sale,
                "amountPerItemCents": sale,
                "totalCents": line_total,
                "refundAmountCents": int(share),
                "refundQuantity": purchased if whole_line else 0,
            }
        )
    return scaled


def _partial_refund_lasoo(
    order: MarketplaceOrder,
    *,
    refund_cents: int,
    reason: str,
    note: str,
    percent: Decimal,
) -> dict:
    _require_lasoo(order.store)
    client = LasooClient(order.store, order.environment)
    refunds_before = _lasoo_invoice_refunds(client, order)
    blocked = _lasoo_refund_block(order, refunds_before)
    if blocked:
        return {"ok": False, "marketplace_ok": False, "message": blocked}
    lines = _scale_refund_lines(_refund_line_items(order, reason), refund_cents)
    note_text = note or f"{format(percent, 'f')}% of the order total"
    data = {
        "invoiceId": _invoice_id_for_api(order),
        "refundReason": reason,
        "items": _lasoo_refund_items(lines),
        "lineItemIds": [i["itemId"] for i in lines],
        "itemsToBeReturned": False,
        "partialRefund": True,
        "refundAmountCents": int(refund_cents),
        "refundPostage": False,
        "returnAddress": "",
        "partialRefundNote": note_text,
        "notes": note_text,
    }
    accepted, message = _send_lasoo_refund(client, order, data, refunds_before)
    if accepted:
        return {"ok": True, "marketplace_ok": True}
    return {"ok": False, "marketplace_ok": False, "message": message}
