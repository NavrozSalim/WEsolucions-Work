"""Managed Shopify store: create products from StoreListing rows and keep them in sync.

Rows that share a Parent SKU (``external_product_key``) become one Shopify product
with one variant per SKU. Sale Price is the Shopify price; Original Price becomes the
compare-at price when it is higher.

Publishing only *creates* products with ``productSet``. ``productSet`` replaces a
product's whole variant list on update, which would delete variants made in Shopify
by hand, so a product that is already on Shopify is linked instead: its variants are
found by SKU and get price and stock, and nothing else on it changes.
"""
from __future__ import annotations

import html
import json
import logging
from collections import OrderedDict
from decimal import Decimal, InvalidOperation

from django.utils import timezone

from ..errors import MarketplaceError
from ..models import ListingStatus, StoreListing
from . import catalog as shop
from .client import ShopifyError, location_gid, numeric_id_from_gid

logger = logging.getLogger("listings.shopify")

MAX_OPTIONS = 3
MAX_IMAGES = 20

PRODUCT_SET = """
mutation CreateProduct($input: ProductSetInput!) {
  productSet(input: $input, synchronous: true) {
    product {
      id
      handle
      status
      variants(first: 250) { nodes { id sku } }
    }
    userErrors { field message }
  }
}
"""

VARIANT_LOOKUP = """
query ListingBySku($query: String!) {
  productVariants(first: 5, query: $query) {
    nodes { id sku product { id title status handle } }
  }
}
"""

PUBLICATIONS = """
query Publications { publications(first: 25) { nodes { id name } } }
"""

PUBLISH = """
mutation Publish($id: ID!, $input: [PublicationInput!]!) {
  publishablePublish(id: $id, input: $input) { userErrors { field message } }
}
"""

PRODUCT_STATUS = """
mutation ProductStatus($input: ProductUpdateInput!) {
  productUpdate(product: $input) { product { id status } userErrors { field message } }
}
"""


# ------------------------------------------------------------------ extras / fields

def parse_extras(listing_or_json) -> dict:
    raw = listing_or_json
    if hasattr(listing_or_json, "external_data_object_json"):
        raw = listing_or_json.external_data_object_json
    if isinstance(raw, dict):
        data = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            data = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError):
            data = {}
    else:
        data = {}
    if not isinstance(data, dict):
        return {}
    if str(data.get("marketplace") or "").lower() != "shopify":
        return {}
    return data


def normalize_publish_status(value) -> str:
    text = str(value or "").strip().lower()
    if text in ("live", "active", "publish", "published", "true", "1", "yes"):
        return "live"
    return "draft"


def _tags_text(value) -> str:
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        parts = str(value or "").replace(";", ",").replace("|", ",").split(",")
    seen = []
    for part in parts:
        tag = part.strip()[:255]
        if tag and tag.lower() not in {t.lower() for t in seen}:
            seen.append(tag)
    return ", ".join(seen)


def build_extras(data: dict, previous=None) -> str:
    """Shopify fields kept on ``external_data_object_json``. Saved Shopify ids survive edits."""
    prev = parse_extras(previous) if previous is not None else {}
    extras = {
        "marketplace": "shopify",
        "publish_status": normalize_publish_status(
            data.get("publish_status") if data.get("publish_status") not in (None, "") else (
                data.get("status") if str(data.get("status") or "").lower() in ("active", "draft", "live") else ""
            )
        ),
        "tags": _tags_text(data.get("tags")),
        "product_id": str(data.get("shopify_product_id") or prev.get("product_id") or "").strip(),
        "variant_id": str(data.get("shopify_variant_id") or prev.get("variant_id") or "").strip(),
    }
    return json.dumps(extras)


def _dec(value):
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None


def sale_and_compare(data: dict) -> tuple[Decimal | None, Decimal | None]:
    """(price, compare-at). Price is Sale Price, else Price, else Original Price."""
    sale = _dec(data.get("sale_price"))
    if sale is None:
        sale = _dec(data.get("price"))
    original = _dec(data.get("original_price"))
    if sale is None:
        sale = original
    compare = original if (original is not None and sale is not None and original > sale) else None
    return sale, compare


def validate_listing(data: dict) -> list[str]:
    errors: list[str] = []
    sku = str(data.get("sku") or data.get("variant_key") or data.get("product_key") or "").strip()
    label = sku or "(no SKU)"
    if not sku:
        errors.append("SKU (or Parent SKU) is required.")
    if not str(data.get("title") or "").strip():
        errors.append(f"Title is required for {label}.")
    price, _compare = sale_and_compare(data)
    if price is None:
        errors.append(f"Price (Sale Price) must be a number for {label}.")
    elif price <= 0:
        errors.append(f"Price must be more than 0 for {label}.")
    original = _dec(data.get("original_price"))
    if data.get("original_price") not in (None, "") and original is None:
        errors.append(f"Original Price (compare-at) must be a number for {label}.")
    if not data.get("infinite_quantity"):
        try:
            if int(data.get("inventory") or 0) < 0:
                errors.append(f"Inventory cannot be negative for {label}.")
        except (TypeError, ValueError):
            errors.append(f"Inventory must be a whole number for {label}.")
    for i in (1, 2, 3, 4):
        name = str(data.get(f"option_{i}_name") or "").strip()
        value = str(data.get(f"option_{i}_value") or "").strip()
        if i > MAX_OPTIONS and (name or value):
            errors.append(f"Shopify allows at most {MAX_OPTIONS} options; clear Option {i} for {label}.")
        elif name and not value:
            errors.append(f"Option {i} Value is required for {label} when Option {i} Name is set.")
        elif value and not name:
            errors.append(f"Option {i} Name is required for {label} when Option {i} Value is set.")
    product_key = str(data.get("product_key") or "").strip()
    if product_key and sku and product_key != sku:
        if not str(data.get("option_1_name") or "").strip():
            errors.append(
                f"Variants need Option 1 Name and Value (e.g. Size / XL) for {label}, "
                "because its Parent SKU differs from its SKU."
            )
    return errors


def listing_sku(listing) -> str:
    return (getattr(listing, "sku", None) or getattr(listing, "external_variant_key", None) or "").strip()


def parent_key(listing) -> str:
    return (getattr(listing, "external_product_key", None) or "").strip() or listing_sku(listing)


def _options(listing) -> list[tuple[str, str]]:
    out = []
    for i in range(1, MAX_OPTIONS + 1):
        name = str(getattr(listing, f"option_{i}_name", "") or "").strip()
        value = str(getattr(listing, f"option_{i}_value", "") or "").strip()
        if name and value:
            out.append((name, value))
    return out


def _image_list(listing) -> list[str]:
    return [u.strip() for u in str(getattr(listing, "image_urls", "") or "").split("|") if u.strip().startswith("http")]


def description_html(text: str) -> str:
    """Plain text becomes paragraphs; text that already has HTML tags is sent as-is."""
    text = (text or "").strip()
    if not text:
        return ""
    if "<" in text and ">" in text:
        return text
    paragraphs = [p.strip() for p in text.replace("\r\n", "\n").split("\n\n") if p.strip()]
    return "".join(
        "<p>" + "<br>".join(html.escape(line) for line in p.split("\n")) + "</p>" for p in paragraphs
    )


def _listing_money(listing) -> tuple[Decimal | None, Decimal | None]:
    return sale_and_compare({
        "sale_price": getattr(listing, "sale_price", None),
        "original_price": getattr(listing, "original_price", None),
    })


def _quantity(listing) -> int | None:
    if getattr(listing, "infinite_quantity", False):
        return None
    try:
        return max(0, int(getattr(listing, "inventory", 0) or 0))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------- payloads

def product_set_input(members: list, *, location_id: str) -> dict:
    """``ProductSetInput`` for a new product made of ``members`` (rows sharing a Parent SKU)."""
    first = members[0]
    extras = parse_extras(first)
    option_names: list[str] = [name for name, _v in _options(first)]
    multi = len(members) > 1
    if multi and not option_names:
        raise MarketplaceError(
            f'Rows with Parent SKU "{parent_key(first)}" need Option 1 Name and Value to be variants.'
        )
    for m in members[1:]:
        names = [name for name, _v in _options(m)]
        if names != option_names:
            raise MarketplaceError(
                f'All variants of Parent SKU "{parent_key(first)}" must use the same option names '
                f'({", ".join(option_names) or "none"}); SKU "{listing_sku(m)}" has {", ".join(names) or "none"}.'
            )

    files: list[dict] = []
    seen_urls: set[str] = set()

    def _add_file(url: str) -> dict:
        spec = {"originalSource": url, "contentType": "IMAGE"}
        if url not in seen_urls:
            seen_urls.add(url)
            files.append(spec)
        return spec

    for m in members:
        for url in _image_list(m):
            if len(files) >= MAX_IMAGES:
                break
            _add_file(url)

    variants = []
    combos = set()
    loc = location_gid(location_id)
    for m in members:
        opts = _options(m) if option_names else [("Title", "Default Title")]
        combo = tuple(v for _n, v in opts)
        if combo in combos:
            raise MarketplaceError(
                f'Two variants of Parent SKU "{parent_key(first)}" have the same options ({" / ".join(combo)}).'
            )
        combos.add(combo)
        price, compare = _listing_money(m)
        if price is None or price <= 0:
            raise MarketplaceError(f'SKU "{listing_sku(m)}" has no price.')
        variant = {
            "optionValues": [{"optionName": n, "name": v} for n, v in opts],
            "sku": listing_sku(m),
            "price": str(price.quantize(Decimal("0.01"))),
            "inventoryItem": {"tracked": not getattr(m, "infinite_quantity", False)},
        }
        if compare is not None:
            variant["compareAtPrice"] = str(compare.quantize(Decimal("0.01")))
        if (getattr(m, "barcode", "") or "").strip():
            variant["barcode"] = m.barcode.strip()
        qty = _quantity(m)
        if qty is not None:
            variant["inventoryQuantities"] = [{"locationId": loc, "name": "available", "quantity": qty}]
        vimg = str(getattr(m, "variation_image_url", "") or "").strip()
        if vimg.startswith("http"):
            variant["file"] = _add_file(vimg)
        variants.append(variant)

    if option_names:
        product_options = []
        for idx, name in enumerate(option_names):
            values: list[str] = []
            for m in members:
                value = dict(_options(m)).get(name)
                if value and value not in values:
                    values.append(value)
            product_options.append({"name": name, "position": idx + 1, "values": [{"name": v} for v in values]})
    else:
        product_options = [{"name": "Title", "position": 1, "values": [{"name": "Default Title"}]}]

    payload = {
        "title": (first.title or listing_sku(first))[:255],
        "status": "ACTIVE" if extras.get("publish_status") == "live" else "DRAFT",
        "productOptions": product_options,
        "variants": variants,
    }
    body = description_html(first.description or "")
    if body:
        payload["descriptionHtml"] = body
    if (first.brand or "").strip():
        payload["vendor"] = first.brand.strip()[:255]
    if (first.category or "").strip():
        payload["productType"] = first.category.strip()[:255]
    tags = [t.strip() for t in (extras.get("tags") or "").split(",") if t.strip()]
    if tags:
        payload["tags"] = tags
    if files:
        payload["files"] = files
    return payload


# ---------------------------------------------------------------------- lookups

def lookup_sku(store, sku: str) -> dict | None:
    """``{"variant_id", "product_id", "sku", "title", "status"}`` for an exact SKU, or None."""
    sku = (sku or "").strip()
    if not sku:
        return None
    escaped = sku.replace("\\", "\\\\").replace('"', '\\"')
    try:
        data = shop._gql(store, VARIANT_LOOKUP, {"query": f'sku:"{escaped}"'})
    except ShopifyError as exc:
        raise MarketplaceError(str(exc)) from exc
    target = shop.norm_sku(sku)
    for node in ((data.get("productVariants") or {}).get("nodes") or []):
        if shop.norm_sku((node or {}).get("sku")) == target:
            product = node.get("product") or {}
            return {
                "variant_id": numeric_id_from_gid(node.get("id") or ""),
                "product_id": numeric_id_from_gid(product.get("id") or ""),
                "sku": node.get("sku") or sku,
                "title": product.get("title") or "",
                "status": (product.get("status") or "").lower(),
                "handle": product.get("handle") or "",
            }
    return None


def _save_ids(listing: StoreListing, *, product_id: str = "", variant_id: str = "") -> None:
    extras = parse_extras(listing) or {"marketplace": "shopify", "publish_status": "draft", "tags": ""}
    changed = False
    if product_id and extras.get("product_id") != product_id:
        extras["product_id"] = product_id
        changed = True
    if variant_id and extras.get("variant_id") != variant_id:
        extras["variant_id"] = variant_id
        changed = True
    if changed:
        listing.external_data_object_json = json.dumps(extras)
        if listing.pk:
            listing.save(update_fields=["external_data_object_json", "updated_at"])


def resolve_variant_id(store, listing: StoreListing) -> str:
    """Saved variant id, else look it up by SKU (and remember it)."""
    extras = parse_extras(listing)
    vid = str(extras.get("variant_id") or "").strip()
    if vid:
        return vid
    found = lookup_sku(store, listing_sku(listing))
    if not found:
        return ""
    _save_ids(listing, product_id=found["product_id"], variant_id=found["variant_id"])
    return found["variant_id"]


def _mark(listing: StoreListing, *, status: str, request=None, response=None, errors=None) -> None:
    listing.status = status
    if request is not None:
        listing.marketplace_request_json = request
    if response is not None:
        listing.marketplace_response_json = response if isinstance(response, (dict, list)) else {"raw": response}
    listing.validation_errors_json = errors
    if status in (ListingStatus.UPLOADED_PRODUCTION, ListingStatus.UPLOADED_STAGING):
        listing.last_uploaded_at = timezone.now()
    listing.save(update_fields=[
        "status", "marketplace_request_json", "marketplace_response_json",
        "last_uploaded_at", "validation_errors_json", "updated_at",
    ])


def _group(listings) -> list[list[StoreListing]]:
    groups: "OrderedDict[str, list]" = OrderedDict()
    for listing in listings:
        groups.setdefault(parent_key(listing), []).append(listing)
    return list(groups.values())


def _publish_to_online_store(store, product_gid: str) -> str:
    """Show an Active product on the Online Store. Returns a warning, or "" when done."""
    try:
        data = shop._gql(store, PUBLICATIONS)
        pubs = (data.get("publications") or {}).get("nodes") or []
        online = next((p for p in pubs if (p or {}).get("name") == "Online Store"), None)
        if not online:
            return "No Online Store sales channel was found, so the product is not shown on the shop yet."
        data = shop._gql(store, PUBLISH, {"id": product_gid, "input": [{"publicationId": online["id"]}]})
        errs = ((data.get("publishablePublish") or {}).get("userErrors")) or []
        if errs:
            return f"Not shown on the Online Store: {errs[0].get('message')}"
        return ""
    except ShopifyError as exc:
        return (
            "Product created but not shown on the Online Store "
            f"(add read_publications and write_publications to the app, or publish it in Shopify): {exc}"
        )


# ---------------------------------------------------------------------- publish

def publish_listings(user, store, listings: list[StoreListing]) -> dict:
    """Create new Shopify products; link rows whose SKU is already on Shopify."""
    try:
        location_id = shop.resolve_location_id(store)
    except ShopifyError as exc:
        raise MarketplaceError(str(exc)) from exc

    # Unpublished siblings of the same Parent SKU go in the same new product.
    keys = {parent_key(l) for l in listings}
    ids = {l.pk for l in listings}
    siblings = [
        s for s in StoreListing.objects.filter(
            store=store, external_product_key__in=keys,
            status__in=[ListingStatus.READY, ListingStatus.FAILED],
        ).exclude(pk__in=ids)
    ]
    published = failed = linked = 0
    warnings: list[str] = []
    last_error = ""

    for members in _group(list(listings) + siblings):
        # Already on Shopify? Link by SKU and push price/stock; never rebuild the product.
        found_by_sku: dict[int, dict] = {}
        try:
            for m in members:
                hit = lookup_sku(store, listing_sku(m))
                if hit:
                    found_by_sku[m.pk] = hit
        except MarketplaceError as exc:
            last_error = str(exc)[:400]
            for m in members:
                _mark(m, status=ListingStatus.FAILED, errors=[last_error])
            failed += len(members)
            continue

        if found_by_sku:
            for m in members:
                hit = found_by_sku.get(m.pk)
                if not hit:
                    msg = (
                        f'Product "{parent_key(m)}" is already on Shopify but SKU "{listing_sku(m)}" is not. '
                        "Add this variant in Shopify, then save it here as Mapped."
                    )
                    _mark(m, status=ListingStatus.FAILED, errors=[msg])
                    failed += 1
                    last_error = msg
                    continue
                _save_ids(m, product_id=hit["product_id"], variant_id=hit["variant_id"])
                _mark(m, status=ListingStatus.UPLOADED_PRODUCTION,
                      request={"linked_existing": True, "sku": listing_sku(m)},
                      response={"product_id": hit["product_id"], "variant_id": hit["variant_id"]})
                linked += 1
            to_push = [m for m in members if m.pk in found_by_sku]
            if to_push:
                res = push_inventory(to_push, store)
                if not res.get("ok"):
                    warnings.append(res.get("message") or "")
            continue

        try:
            payload = product_set_input(members, location_id=location_id)
        except MarketplaceError as exc:
            for m in members:
                m.status = ListingStatus.VALIDATION_FAILED
                m.validation_errors_json = [str(exc)]
                m.save(update_fields=["status", "validation_errors_json", "updated_at"])
            failed += len(members)
            last_error = str(exc)
            continue

        try:
            data = shop._gql(store, PRODUCT_SET, {"input": payload})
            result = data.get("productSet") or {}
            errs = result.get("userErrors") or []
            product = result.get("product") or {}
        except ShopifyError as exc:
            errs = [{"message": str(exc)}]
            product = {}
        if errs or not product.get("id"):
            msg = "; ".join(str((e or {}).get("message") or e) for e in errs)[:400] or "Shopify did not create the product."
            last_error = msg
            for m in members:
                _mark(m, status=ListingStatus.FAILED, request={"productSet": payload},
                      response={"userErrors": errs}, errors=[msg])
            failed += len(members)
            continue

        product_id = numeric_id_from_gid(product["id"])
        by_sku = {
            shop.norm_sku(v.get("sku")): numeric_id_from_gid(v.get("id") or "")
            for v in ((product.get("variants") or {}).get("nodes") or [])
        }
        for m in members:
            _save_ids(m, product_id=product_id, variant_id=by_sku.get(shop.norm_sku(listing_sku(m)), ""))
            _mark(m, status=ListingStatus.UPLOADED_PRODUCTION,
                  request={"product_handle": product.get("handle"), "status": payload["status"]},
                  response={"product_id": product_id, "status": product.get("status")})
        published += len(members)
        if payload["status"] == "ACTIVE":
            warn = _publish_to_online_store(store, product["id"])
            if warn:
                warnings.append(warn)

    done = published + linked
    parts = []
    if published:
        parts.append(f"Created {published} listing(s) on Shopify.")
    if linked:
        parts.append(f"Linked {linked} listing(s) that were already on Shopify and updated their price and stock.")
    if failed:
        parts.append(f"{failed} failed" + (f": {last_error}" if last_error else "."))
    uniq_warnings = [w for i, w in enumerate(warnings) if w and w not in warnings[:i]]
    if uniq_warnings:
        parts.append(uniq_warnings[0])
    return {
        "ok": done > 0 and failed == 0,
        "published": done,
        "uploaded": done,
        "failed": failed,
        "message": " ".join(parts) or (last_error or "Nothing was published."),
        "environment": "production",
    }


# ------------------------------------------------------------- price and stock

def push_inventory(listings: list[StoreListing], store) -> dict:
    """Send each listing's Sale Price, compare-at price and stock to its Shopify variant."""
    if not listings:
        return {"ok": False, "message": "No listings to push.", "updated": 0, "skipped": 0}
    items = []
    keys: dict[str, StoreListing] = {}
    skipped: list[str] = []
    try:
        for listing in listings:
            vid = resolve_variant_id(store, listing)
            if not vid:
                skipped.append(listing_sku(listing))
                continue
            price, compare = _listing_money(listing)
            items.append((vid, price, _quantity(listing), compare if compare is not None else shop.CLEAR_COMPARE_AT))
            keys[vid] = listing
    except MarketplaceError as exc:
        return {"ok": False, "message": str(exc), "updated": 0, "skipped": len(skipped)}
    if not items:
        sample = ", ".join(skipped[:8])
        return {
            "ok": False,
            "message": "None of these SKUs were found on Shopify. Publish them first, or fix the SKU."
            + (f" Not found: {sample}." if sample else ""),
            "updated": 0,
            "skipped": len(skipped),
        }
    try:
        res = shop.push_price_stock(store, items)
    except ShopifyError as exc:
        return {"ok": False, "message": str(exc), "updated": 0, "skipped": len(skipped)}
    ok_count = len(res["ok"])
    failed = res["failed"]
    message = f"Price and stock sent to Shopify for {ok_count} listing(s)."
    if failed:
        message += f" {len(failed)} failed: {failed[0]['error']}"
    if skipped:
        message += f" Skipped {len(skipped)} SKU(s) not on Shopify ({', '.join(skipped[:8])})."
    return {
        "ok": not failed and ok_count > 0,
        "message": message,
        "updated": ok_count,
        "skipped": len(skipped),
        "failed_skus": [keys[f["sku"]].sku for f in failed if f["sku"] in keys],
        "synced_ids": [keys[k].pk for k in res["ok"] if k in keys],
    }


def end_listing(store, listing: StoreListing) -> bool:
    """Deleting a listing here sets its Shopify stock to 0 and, for a single-variant
    product, sets the product to Draft. The Shopify product itself is kept."""
    try:
        vid = resolve_variant_id(store, listing)
    except MarketplaceError:
        raise
    if not vid:
        return False
    try:
        res = shop.push_price_stock(store, [(vid, None, 0)])
    except ShopifyError as exc:
        raise MarketplaceError(f"Could not set Shopify stock to 0: {exc}") from exc
    if res["failed"]:
        raise MarketplaceError(f"Could not set Shopify stock to 0: {res['failed'][0]['error']}")
    product_id = str(parse_extras(listing).get("product_id") or "").strip()
    others = StoreListing.objects.filter(store=store, external_product_key=parent_key(listing)).exclude(pk=listing.pk)
    if product_id and not others.exists():
        try:
            shop._gql(store, PRODUCT_STATUS, {"input": {"id": f"gid://shopify/Product/{product_id}", "status": "DRAFT"}})
        except ShopifyError as exc:
            logger.info("Shopify product %s left active after stock 0: %s", product_id, exc)
    return True
