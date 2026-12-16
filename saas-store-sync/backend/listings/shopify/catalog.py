"""Shopify as a store of its own: connection check, product match, price and stock push.

A Shopify store (marketplace code ``shopify``) uses the same shop domain, Client ID
and Client secret fields as the order copy, but here the shop *is* the marketplace:
catalog rows (``ProductMapping``) point at Shopify variants and the sync pushes
their price and stock to the store's chosen location.

``ProductMapping.marketplace_id`` holds the numeric variant id.
"""
from __future__ import annotations

import logging
import time
import uuid
from decimal import Decimal, InvalidOperation

from .client import (
    CATALOG_API_VERSION,
    ShopifyError,
    graphql,
    location_gid,
    normalize_location_id,
    numeric_id_from_gid,
)

logger = logging.getLogger("listings.shopify")

REQUIRED_SCOPES = ("write_products", "write_inventory", "read_locations")
# A write scope also grants the matching read scope.
_SCOPE_IMPLIES = {
    "write_products": "read_products",
    "write_inventory": "read_inventory",
    "write_orders": "read_orders",
    "write_merchant_managed_fulfillment_orders": "read_merchant_managed_fulfillment_orders",
}
# A managed (full_store) Shopify store also brings its orders in and sends tracking back.
MANAGED_SCOPES = ("read_orders", "write_merchant_managed_fulfillment_orders")

READ_CHUNK = 50          # variants per ``nodes`` read
STOCK_CHUNK = 100        # quantities per inventorySetQuantities call
LIST_PAGE = 100          # variants per page when listing the whole shop
MATCH_TIME_BUDGET = 90.0  # seconds; gunicorn kills requests at 120 s


# --------------------------------------------------------------------------- helpers

def _gql(store, query: str, variables: dict | None = None) -> dict:
    return graphql(store, query, variables, api_version=CATALOG_API_VERSION)


def variant_gid(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if text.startswith("gid://"):
        return text
    return f"gid://shopify/ProductVariant/{text}"


def money(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError):
        return None


def norm_sku(value) -> str:
    text = str(value or "").strip()
    if text.endswith(".0") and text[:-2].isdigit():
        text = text[:-2]
    return text.lower()


def _available(inventory_item: dict | None) -> int | None:
    """Available quantity at the location the query asked for, or None when not stocked there."""
    level = (inventory_item or {}).get("inventoryLevel")
    if not isinstance(level, dict):
        return None
    for q in level.get("quantities") or []:
        if (q or {}).get("name") == "available":
            try:
                return int(q.get("quantity"))
            except (TypeError, ValueError):
                return None
    return None


def store_is_shopify(store) -> bool:
    from stores.credentials import marketplace_kind

    return marketplace_kind(getattr(store, "marketplace", None)) == "shopify"


# ------------------------------------------------------------------ connection check

CONNECTION_QUERY = """
query ShopifyConnection {
  shop { name myshopifyDomain currencyCode }
  currentAppInstallation { accessScopes { handle } }
}
"""

LOCATIONS_QUERY = """
query ShopifyLocations {
  locations(first: 50) { nodes { id name isActive } }
}
"""


def missing_scopes(granted: list[str], *, managed: bool = False) -> list[str]:
    have = set(granted or [])
    for scope in list(have):
        implied = _SCOPE_IMPLIES.get(scope)
        if implied:
            have.add(implied)
    wanted = REQUIRED_SCOPES + (MANAGED_SCOPES if managed else ())
    return [s for s in wanted if s not in have]


def list_locations(store) -> list[dict]:
    data = _gql(store, LOCATIONS_QUERY)
    out = []
    for node in ((data.get("locations") or {}).get("nodes") or []):
        if not isinstance(node, dict) or node.get("isActive") is False:
            continue
        out.append({"id": numeric_id_from_gid(node.get("id") or ""), "name": node.get("name") or ""})
    return out


def check_connection(store) -> dict:
    """Read the shop, the app's permissions and the active locations.

    Returns ``{"ok", "message", "shop", "locations", "missing_scopes"}``. Never raises.
    """
    result = {"ok": False, "message": "", "shop": {}, "locations": [], "missing_scopes": []}
    try:
        data = _gql(store, CONNECTION_QUERY)
    except ShopifyError as exc:
        result["message"] = str(exc)
        return result
    shop = data.get("shop") or {}
    result["shop"] = {
        "name": shop.get("name") or "",
        "domain": shop.get("myshopifyDomain") or "",
        "currency": shop.get("currencyCode") or "",
    }
    scopes = [
        (s or {}).get("handle") or ""
        for s in ((data.get("currentAppInstallation") or {}).get("accessScopes") or [])
    ]
    managed = (getattr(store, "management_mode", "") or "") == "full_store"
    missing = missing_scopes(scopes, managed=managed)
    result["missing_scopes"] = missing
    if missing:
        result["message"] = (
            f"Connected to {result['shop']['name'] or 'the shop'}, but the app is missing these "
            f"permissions: {', '.join(missing)}. Add them in the app's Configuration in the "
            "Shopify Dev Dashboard, release a new version, and approve it on the shop."
        )
        return result
    try:
        result["locations"] = list_locations(store)
    except ShopifyError as exc:
        result["message"] = f"Connected, but Shopify locations could not be read: {exc}"
        return result
    if not result["locations"]:
        result["message"] = "Connected, but the shop has no active location to hold stock."
        return result

    chosen = normalize_location_id(getattr(store, "shopify_location_id", "") or "")
    ids = {loc["id"] for loc in result["locations"]}
    if chosen and chosen not in ids:
        names = ", ".join(f"{loc['name']} ({loc['id']})" for loc in result["locations"])
        result["message"] = (
            f"Location {chosen} is not an active location of this shop. Pick one of: {names}."
        )
        return result
    if not chosen and len(result["locations"]) > 1:
        names = ", ".join(f"{loc['name']} ({loc['id']})" for loc in result["locations"])
        result["message"] = (
            f"This shop has {len(result['locations'])} locations. Choose which one gets the stock: {names}."
        )
        return result
    result["ok"] = True
    loc_name = next(
        (loc["name"] for loc in result["locations"] if loc["id"] == (chosen or result["locations"][0]["id"])),
        "",
    )
    result["message"] = (
        f"Connected to {result['shop']['name'] or result['shop']['domain']}. "
        f"Stock goes to location {loc_name}."
    )
    return result


def resolve_location_id(store) -> str:
    """The store's location id; picks and saves the only location when none is set."""
    chosen = normalize_location_id(getattr(store, "shopify_location_id", "") or "")
    if chosen:
        return chosen
    locations = list_locations(store)
    if len(locations) == 1:
        chosen = locations[0]["id"]
        store.shopify_location_id = chosen
        if getattr(store, "pk", None):
            store.save(update_fields=["shopify_location_id"])
        return chosen
    if not locations:
        raise ShopifyError("The Shopify shop has no active location to hold stock.")
    names = ", ".join(f"{loc['name']} ({loc['id']})" for loc in locations)
    raise ShopifyError(f"Choose the Shopify location for stock in store settings: {names}.")


# ------------------------------------------------------------------- reading variants

VARIANT_FIELDS = """
      id
      sku
      title
      price
      compareAtPrice
      product { id title handle status }
      inventoryItem {
        id
        tracked
        inventoryLevel(locationId: $loc) { quantities(names: ["available"]) { name quantity } }
      }
"""

VARIANTS_BY_ID_QUERY = (
    "query VariantsForPush($ids: [ID!]!, $loc: ID!) {\n"
    "  nodes(ids: $ids) {\n"
    "    ... on ProductVariant {" + VARIANT_FIELDS + "    }\n"
    "  }\n"
    "}\n"
)

VARIANTS_PAGE_QUERY = (
    "query VariantsPage($first: Int!, $after: String, $loc: ID!) {\n"
    "  productVariants(first: $first, after: $after) {\n"
    "    pageInfo { hasNextPage endCursor }\n"
    "    nodes {" + VARIANT_FIELDS + "    }\n"
    "  }\n"
    "}\n"
)

VARIANT_BY_SKU_QUERY = """
query VariantBySku($query: String!) {
  productVariants(first: 5, query: $query) { nodes { id sku } }
}
"""


def _variant_row(node: dict) -> dict | None:
    if not isinstance(node, dict) or not node.get("id"):
        return None
    product = node.get("product") or {}
    item = node.get("inventoryItem") or {}
    title = product.get("title") or ""
    vtitle = node.get("title") or ""
    if vtitle and vtitle != "Default Title":
        title = f"{title} - {vtitle}" if title else vtitle
    return {
        "variant_gid": node["id"],
        "variant_id": numeric_id_from_gid(node["id"]),
        "sku": (node.get("sku") or "").strip(),
        "title": title,
        "price": money(node.get("price")),
        "compare_at": money(node.get("compareAtPrice")),
        "product_gid": product.get("id") or "",
        "product_id": numeric_id_from_gid(product.get("id") or ""),
        "handle": product.get("handle") or "",
        "status": product.get("status") or "",
        "inventory_item_gid": item.get("id") or "",
        "tracked": bool(item.get("tracked")),
        "available": _available(item),
    }


def fetch_variants(store, listing_ids, location_id: str) -> dict[str, dict]:
    """Variant rows keyed by numeric variant id. Missing ids are left out."""
    loc = location_gid(location_id)
    wanted = []
    seen = set()
    for raw in listing_ids:
        gid = variant_gid(raw)
        if gid and gid not in seen:
            seen.add(gid)
            wanted.append(gid)
    out: dict[str, dict] = {}
    for i in range(0, len(wanted), READ_CHUNK):
        data = _gql(store, VARIANTS_BY_ID_QUERY, {"ids": wanted[i:i + READ_CHUNK], "loc": loc})
        for node in data.get("nodes") or []:
            row = _variant_row(node)
            if row:
                out[row["variant_id"]] = row
    return out


def iter_all_variants(store, location_id: str, *, deadline: float | None = None):
    """Yield every variant in the shop, page by page.

    Raises ``TimeoutError`` when another page is still left after ``deadline``
    (a ``time.monotonic()`` value); callers report the result as incomplete.
    """
    loc = location_gid(location_id)
    after = None
    while True:
        data = _gql(store, VARIANTS_PAGE_QUERY, {"first": LIST_PAGE, "after": after, "loc": loc})
        conn = data.get("productVariants") or {}
        for node in conn.get("nodes") or []:
            row = _variant_row(node)
            if row:
                yield row
        page = conn.get("pageInfo") or {}
        if not page.get("hasNextPage"):
            return
        after = page.get("endCursor")
        if deadline is not None and time.monotonic() > deadline:
            raise TimeoutError("Shopify product list took too long")


def lookup_variant_id_by_sku(store, sku: str) -> str | None:
    """Numeric variant id whose SKU equals ``sku`` exactly (case-insensitive)."""
    sku = (sku or "").strip()
    if not sku:
        return None
    escaped = sku.replace("\\", "\\\\").replace('"', '\\"')
    data = _gql(store, VARIANT_BY_SKU_QUERY, {"query": f'sku:"{escaped}"'})
    target = norm_sku(sku)
    for node in ((data.get("productVariants") or {}).get("nodes") or []):
        if norm_sku((node or {}).get("sku")) == target:
            return numeric_id_from_gid(node.get("id") or "")
    return None


# ---------------------------------------------------------------- matching the catalog

def _mapping_sku_candidates(pm) -> list[str]:
    prod = getattr(pm, "product", None)
    return [
        s for s in (
            getattr(pm, "marketplace_child_sku", None),
            getattr(pm, "marketplace_parent_sku", None),
            getattr(prod, "vendor_sku", None) if prod is not None else None,
        )
        if str(s or "").strip()
    ]


def planned_change(pm, variant: dict) -> dict:
    """What a push would change for this row (price and stock at the location)."""
    from catalog.marketplace_push import quantize_posted_price
    from catalog.temporary_ofs import clamp_mapping_stock

    new_price = quantize_posted_price(pm.store_price)
    new_stock = clamp_mapping_stock(pm, int(pm.store_stock or 0)) if pm.store_price is not None else None
    price_change = bool(new_price is not None and money(new_price) != variant.get("price"))
    stock_change = bool(new_stock is not None and new_stock != variant.get("available"))
    return {
        "price_from": str(variant.get("price")) if variant.get("price") is not None else None,
        "price_to": str(money(new_price)) if new_price is not None else None,
        "stock_from": variant.get("available"),
        "stock_to": new_stock,
        "price_change": price_change,
        "stock_change": stock_change,
    }


def match_store_catalog(store, *, save: bool = True, sample_size: int = 25) -> dict:
    """Read every Shopify variant, link catalog rows to them by SKU, preview the push.

    With ``save`` the variant id goes into ``ProductMapping.marketplace_id`` (so Manual
    sync and scheduled updates can push). Nothing is written to Shopify.
    """
    from catalog.models import ProductMapping

    location_id = resolve_location_id(store)
    deadline = time.monotonic() + MATCH_TIME_BUDGET

    by_sku: dict[str, dict] = {}
    by_id: dict[str, dict] = {}
    duplicate_skus: set[str] = set()
    no_sku = 0
    total = 0
    complete = True
    try:
        for row in iter_all_variants(store, location_id, deadline=deadline):
            total += 1
            by_id[row["variant_id"]] = row
            key = norm_sku(row["sku"])
            if not key:
                no_sku += 1
                continue
            if key in by_sku:
                duplicate_skus.add(row["sku"])
                continue
            by_sku[key] = row
    except TimeoutError:
        complete = False

    linked = relinked = already = 0
    price_changes = stock_changes = 0
    not_in_shopify: list[str] = []
    not_in_shopify_count = 0
    changes: list[dict] = []
    matched_variant_ids: set[str] = set()

    dup_keys = {norm_sku(d) for d in duplicate_skus}
    qs = (
        ProductMapping.objects.filter(store=store, is_active=True)
        .select_related("product")
        .order_by("pk")
    )
    for pm in qs.iterator(chunk_size=500):
        variant = None
        current = str(pm.marketplace_id or "").strip()
        if current:
            variant = by_id.get(numeric_id_from_gid(current))
        if variant is None:
            for cand in _mapping_sku_candidates(pm):
                hit = by_sku.get(norm_sku(cand))
                if hit is not None and norm_sku(cand) not in dup_keys:
                    variant = hit
                    break
        if variant is None:
            if complete:
                not_in_shopify_count += 1
                if len(not_in_shopify) < sample_size:
                    not_in_shopify.append(
                        (pm.marketplace_child_sku or pm.marketplace_parent_sku
                         or (pm.product.vendor_sku if pm.product else "") or "")
                    )
            continue
        matched_variant_ids.add(variant["variant_id"])
        if current == variant["variant_id"]:
            already += 1
        else:
            if current:
                relinked += 1
            else:
                linked += 1
            if save:
                pm.marketplace_id = variant["variant_id"]
                fields = ["marketplace_id"]
                if not (pm.marketplace_child_sku or "").strip() and variant["sku"]:
                    pm.marketplace_child_sku = variant["sku"]
                    fields.append("marketplace_child_sku")
                pm.save(update_fields=fields)
        plan = planned_change(pm, variant)
        if plan["price_change"]:
            price_changes += 1
        if plan["stock_change"]:
            stock_changes += 1
        if (plan["price_change"] or plan["stock_change"]) and len(changes) < sample_size:
            changes.append({"sku": variant["sku"], "title": variant["title"][:120], **plan})

    shopify_only = [
        row for vid, row in by_id.items()
        if vid not in matched_variant_ids and row["sku"]
    ]
    return {
        "complete": complete,
        "location_id": location_id,
        "shopify_variants": total,
        "shopify_without_sku": no_sku,
        "duplicate_skus": sorted(duplicate_skus)[:sample_size],
        "duplicate_sku_count": len(duplicate_skus),
        "matched": linked + relinked + already,
        "newly_linked": linked,
        "relinked": relinked,
        "already_linked": already,
        "catalog_not_in_shopify": not_in_shopify_count,
        "catalog_not_in_shopify_sample": not_in_shopify,
        "shopify_not_in_catalog": len(shopify_only),
        "shopify_not_in_catalog_sample": [r["sku"] for r in shopify_only[:sample_size]],
        "price_changes": price_changes,
        "stock_changes": stock_changes,
        "changes_sample": changes,
        "saved": bool(save),
    }


EXPORT_HEADERS = [
    "Vendor Name",
    "Vendor ID",
    "Is Variation",
    "Variation ID",
    "Marketplace Name",
    "Store Name",
    "Marketplace Parent SKU",
    "Marketplace Child SKU",
    "Marketplace ID",
    "Vendor SKU",
    "Vendor URL",
    "Action",
    "Pack QTY",
    "Prep Fees",
    "Shipping Fees",
    "Shopify Title",
    "Shopify Price",
    "Shopify Stock",
    "Shopify Status",
    "In Catalog",
]


def export_rows(store, *, only_missing: bool = True) -> tuple[list[list[str]], bool]:
    """Catalog-upload rows for the shop's variants (vendor columns left for the owner).

    Returns ``(rows, complete)``. The first columns match the catalog upload template,
    so after filling Vendor Name and Vendor URL the file uploads as-is.
    """
    from catalog.models import ProductMapping

    location_id = resolve_location_id(store)
    deadline = time.monotonic() + MATCH_TIME_BUDGET
    linked_ids = {
        numeric_id_from_gid(str(v))
        for v in ProductMapping.objects.filter(store=store)
        .exclude(marketplace_id__isnull=True).exclude(marketplace_id="")
        .values_list("marketplace_id", flat=True)
    }
    catalog_skus = set()
    for child, parent in ProductMapping.objects.filter(store=store).values_list(
        "marketplace_child_sku", "marketplace_parent_sku",
    ):
        for s in (child, parent):
            if s:
                catalog_skus.add(norm_sku(s))

    rows: list[list[str]] = []
    complete = True
    try:
        for v in iter_all_variants(store, location_id, deadline=deadline):
            in_catalog = v["variant_id"] in linked_ids or (v["sku"] and norm_sku(v["sku"]) in catalog_skus)
            if only_missing and in_catalog:
                continue
            rows.append([
                "", "", "No", "",
                "Shopify", store.name,
                v["sku"], v["sku"], v["variant_id"],
                "", "", "Add", "", "", "",
                v["title"],
                str(v["price"]) if v["price"] is not None else "",
                "" if v["available"] is None else str(v["available"]),
                v["status"],
                "Yes" if in_catalog else "No",
            ])
    except TimeoutError:
        complete = False
    return rows, complete


# ------------------------------------------------------------------------ the push

VARIANTS_BULK_UPDATE = """
mutation PushVariantPrices($productId: ID!, $variants: [ProductVariantsBulkInput!]!) {
  productVariantsBulkUpdate(productId: $productId, variants: $variants, allowPartialUpdates: true) {
    productVariants { id }
    userErrors { field message }
  }
}
"""

INVENTORY_SET = """
mutation PushStock($input: InventorySetQuantitiesInput!, $idempotencyKey: String!) {
  inventorySetQuantities(input: $input) @idempotent(key: $idempotencyKey) {
    inventoryAdjustmentGroup { id }
    userErrors { code field message }
  }
}
"""

INVENTORY_ACTIVATE = """
mutation StockAtLocation($inventoryItemId: ID!, $locationId: ID!, $available: Int, $idempotencyKey: String!) {
  inventoryActivate(inventoryItemId: $inventoryItemId, locationId: $locationId, available: $available)
    @idempotent(key: $idempotencyKey) {
    inventoryLevel { id }
    userErrors { field message }
  }
}
"""


def _errors_text(errors) -> str:
    parts = []
    for err in errors or []:
        if isinstance(err, dict):
            parts.append(str(err.get("message") or err))
        else:
            parts.append(str(err))
    return "; ".join(parts)[:500]


def _variant_index_from_field(field) -> int | None:
    """``["variants", "2", "price"]`` -> 2."""
    if not isinstance(field, list):
        return None
    for i, part in enumerate(field[:-1]):
        if part in ("variants", "quantities"):
            try:
                return int(field[i + 1])
            except (TypeError, ValueError):
                return None
    return None


CLEAR_COMPARE_AT = "clear"


def push_price_stock(store, items, *, dry_run: bool = False, should_abort=None, on_progress=None) -> dict:
    """Push many ``(listing_id, price, stock)`` or ``(listing_id, price, stock, compare_at)``
    rows. Only values that differ are sent.

    ``compare_at``: None leaves Shopify's compare-at price alone, a number sets it,
    ``CLEAR_COMPARE_AT`` removes it.

    Returns ``{"ok": set(listing_id), "failed": [{"sku", "error"}], "cancelled": bool,
    "changes": [...] (dry run only), "unchanged": int}``. ``listing_id`` is reported back
    exactly as given so the sync can find its rows.
    """
    result = {"ok": set(), "failed": [], "cancelled": False, "changes": [], "unchanged": 0}
    if not items:
        return result
    location_id = resolve_location_id(store)
    loc = location_gid(location_id)

    wanted = []
    compare_by_key: dict[str, object] = {}
    for item in items:
        listing_id, price, stock = item[0], item[1], item[2]
        key = str(listing_id or "").strip()
        if key:
            wanted.append((key, price, stock))
            if len(item) > 3 and item[3] is not None:
                compare_by_key[key] = item[3]
    failed: dict[str, str] = {}

    variants: dict[str, dict] = {}
    ids = [key for key, _p, _s in wanted]
    for i in range(0, len(ids), READ_CHUNK):
        if should_abort and should_abort():
            result["cancelled"] = True
            break
        try:
            variants.update(fetch_variants(store, ids[i:i + READ_CHUNK], location_id))
        except ShopifyError as exc:
            for key in ids[i:i + READ_CHUNK]:
                failed[key] = str(exc)[:500]

    price_by_product: dict[str, list[tuple[str, dict]]] = {}
    stock_rows: list[tuple[str, dict, int]] = []
    activate_rows: list[tuple[str, dict, int]] = []
    # Writes still owed per row; a row is pushed once this reaches 0 with no error.
    writes_left: dict[str, int] = {}

    for key, price, stock in wanted:
        if key in failed:
            continue
        variant = variants.get(numeric_id_from_gid(variant_gid(key)))
        if variant is None:
            if not result["cancelled"]:
                failed[key] = "Shopify variant not found (deleted, or the id is wrong). Run Match products again."
            continue
        new_price = money(price)
        price_change = new_price is not None and new_price != variant["price"]
        compare_raw = compare_by_key.get(key)
        compare_change = False
        new_compare = None
        if compare_raw == CLEAR_COMPARE_AT:
            compare_change = variant.get("compare_at") is not None
        elif compare_raw is not None:
            new_compare = money(compare_raw)
            compare_change = new_compare is not None and new_compare != variant.get("compare_at")
        new_stock = None if stock is None else max(0, int(stock))
        stock_change = new_stock is not None and (
            variant["available"] is None or new_stock != variant["available"] or not variant["tracked"]
        )
        change = {
            "sku": variant["sku"],
            "listing_id": key,
            "price_from": str(variant["price"]) if variant["price"] is not None else None,
            "price_to": str(new_price) if price_change else None,
            "compare_at_to": (
                (str(new_compare) if new_compare is not None else None) if compare_change else None
            ),
            "stock_from": variant["available"],
            "stock_to": new_stock if stock_change else None,
            "start_tracking": bool(stock_change and not variant["tracked"]),
        }
        if not price_change and not stock_change and not compare_change:
            result["unchanged"] += 1
            result["ok"].add(key)
            continue
        if dry_run:
            result["changes"].append(change)
            result["ok"].add(key)
            continue
        if price_change or compare_change or (stock_change and not variant["tracked"]):
            entry = {"id": variant["variant_gid"]}
            if price_change:
                entry["price"] = str(new_price)
            if compare_change:
                entry["compareAtPrice"] = str(new_compare) if new_compare is not None else None
            if stock_change and not variant["tracked"]:
                entry["inventoryItem"] = {"tracked": True}
            price_by_product.setdefault(variant["product_gid"], []).append((key, entry))
            writes_left[key] = writes_left.get(key, 0) + 1
        if stock_change:
            writes_left[key] = writes_left.get(key, 0) + 1
            if variant["available"] is None:
                activate_rows.append((key, variant, new_stock))
            else:
                stock_rows.append((key, variant, new_stock))

    if dry_run:
        result["failed"] = [{"sku": k, "error": e} for k, e in failed.items()]
        return result

    done = 0
    total_writes = len(price_by_product) + len(activate_rows) + (len(stock_rows) + STOCK_CHUNK - 1) // STOCK_CHUNK

    def _progress():
        if on_progress:
            try:
                on_progress(done, total_writes)
            except Exception:  # noqa: BLE001
                pass

    # 1) Prices (and switching on stock tracking), one call per product.
    for product_gid, entries in price_by_product.items():
        if should_abort and should_abort():
            result["cancelled"] = True
            break
        try:
            data = _gql(store, VARIANTS_BULK_UPDATE, {
                "productId": product_gid,
                "variants": [entry for _key, entry in entries],
            })
            errs = ((data.get("productVariantsBulkUpdate") or {}).get("userErrors")) or []
        except ShopifyError as exc:
            errs = [{"field": None, "message": str(exc)}]
        for err in errs:
            idx = _variant_index_from_field(err.get("field"))
            targets = [entries[idx][0]] if idx is not None and 0 <= idx < len(entries) else [k for k, _e in entries]
            for key in targets:
                failed.setdefault(key, f"Price not saved: {err.get('message') or err}"[:500])
        for key, _entry in entries:
            writes_left[key] -= 1
        done += 1
        _progress()

    # 2) Variants not yet stocked at the location: activate them with the quantity.
    for key, variant, qty in activate_rows:
        if result["cancelled"] or (should_abort and should_abort()):
            result["cancelled"] = True
            break
        if key in failed:
            continue
        try:
            data = _gql(store, INVENTORY_ACTIVATE, {
                "inventoryItemId": variant["inventory_item_gid"],
                "locationId": loc,
                "available": qty,
                "idempotencyKey": str(uuid.uuid4()),
            })
            errs = ((data.get("inventoryActivate") or {}).get("userErrors")) or []
            if errs:
                failed[key] = f"Stock not saved: {_errors_text(errs)}"[:500]
        except ShopifyError as exc:
            failed[key] = f"Stock not saved: {exc}"[:500]
        writes_left[key] -= 1
        done += 1
        _progress()

    # 3) Stock at the location, in batches.
    pending = [(k, v, q) for k, v, q in stock_rows if k not in failed]
    for i in range(0, len(pending), STOCK_CHUNK):
        if result["cancelled"] or (should_abort and should_abort()):
            result["cancelled"] = True
            break
        batch = pending[i:i + STOCK_CHUNK]
        errs = _set_quantities(store, loc, batch)
        if errs:
            # The batch is all-or-nothing: send each row alone so one bad row
            # does not hold back the others.
            for key, variant, qty in batch:
                one = _set_quantities(store, loc, [(key, variant, qty)])
                if one:
                    failed[key] = f"Stock not saved: {_errors_text(one)}"[:500]
        for key, _variant, _qty in batch:
            writes_left[key] -= 1
        done += 1
        _progress()

    for key, left in writes_left.items():
        if left <= 0 and key not in failed:
            result["ok"].add(key)
    result["failed"] = [{"sku": k, "error": e} for k, e in failed.items()]
    return result


def _set_quantities(store, loc: str, batch) -> list:
    try:
        data = _gql(store, INVENTORY_SET, {
            "input": {
                "name": "available",
                "reason": "correction",
                "quantities": [
                    {
                        "inventoryItemId": variant["inventory_item_gid"],
                        "locationId": loc,
                        "quantity": qty,
                        "changeFromQuantity": None,
                    }
                    for _key, variant, qty in batch
                ],
            },
            "idempotencyKey": str(uuid.uuid4()),
        })
    except ShopifyError as exc:
        return [{"message": str(exc)}]
    return ((data.get("inventorySetQuantities") or {}).get("userErrors")) or []
