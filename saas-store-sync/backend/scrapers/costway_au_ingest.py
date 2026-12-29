"""
Costway AU ingest — downloads the dropship CSV and looks up price/stock per SKU.

Unlike Vevor (public S3 XLSX, fetched on the main ``light`` worker), the Costway
feed is **AU-IP only**:

  https://au.costway.com/media/feed/Dropship-AU.csv

Fetching it from the main/EU/US app returns HTML or 403. Catalog ingest therefore
runs on the AU feed worker (queue ``feed-au``), separate from browser scrapes
on ``heavy-au``. The HTTP client **must not** use ``HTTP_PROXY`` / ``PROXY_URL``
— those would egress as a non-AU IP.

Feed columns (Dropship-AU.csv):

  SKU | Item NO. | Title | Description | Price | Category | Link | QTY | Weight | Image

Price (vendor cost) and QTY (stock) are applied only when Vendor ID equals
Item NO. + "-" + SKU (for example ``73982054-TP10003``). The same SKU with a
different Item NO. is a different product and is left unchanged. A product
Link is used only when the row has no Vendor ID. Weight is never treated as qty.

A header without SKU, Item NO., Price, QTY and Link, or values that do not look
like prices and stock, fail the feed (``scrapers.feed_format``) so a changed
layout never reaches the marketplace as wrong prices or stock.
"""
from __future__ import annotations

import csv
import logging
import os
import re
import tempfile
from typing import Iterable

import requests

from scrapers.feed_format import check_feed_quality, require_columns
from scrapers.vevor_au_ingest import (
    clean_id,
    compact_id,
    lookup_sku,
    round_precise,
)

logger = logging.getLogger("scrapers.costway_au_ingest")
FEED_LABEL = "Costway AU"

DEFAULT_COSTWAY_AU_FEED_URL = "https://au.costway.com/media/feed/Dropship-AU.csv"

# Live Dropship-AU.csv layout, for reference only: A=SKU, B=Item NO., E=Price, G=Link, H=QTY.
# Columns are found by name; a header without them fails the feed (FeedFormatError).
COSTWAY_SKU_COL = 0
COSTWAY_ITEM_NO_COL = 1
COSTWAY_PRICE_COL = 4
COSTWAY_LINK_COL = 6
COSTWAY_QTY_COL = 7

_GEO_BLOCK_MSG = (
    "Costway AU feed is geo-restricted to Australian IPs. "
    "catalog.run_costway_au_ingest must run on the AU feed worker (queue feed-au) "
    "with a direct connection (no HTTP_PROXY / PROXY_URL)."
)


def resolve_costway_au_feed_url(raw: str | None = None) -> str:
    """Return feed URL; treat unset/blank env as the public AU default."""
    if raw is None:
        raw = os.getenv("COSTWAY_AU_FEED_URL")
    url = (raw or "").strip()
    return url or DEFAULT_COSTWAY_AU_FEED_URL


COSTWAY_AU_FEED_URL = resolve_costway_au_feed_url()


def _ingest_only_result() -> dict:
    """Sentinel for scrapers.get_price_and_stock — force VendorPrice fallback."""
    return {
        "price": None,
        "inventory": None,
        "title": None,
        "error_code": "costway_ingest_only",
        "error_message": (
            "Costway AU is fed from the dropship CSV, not scraped per-URL. "
            "Run catalog.tasks.run_costway_au_ingest on the AU feed worker (feed-au)."
        ),
    }


def is_costway_vendor_code(code: str | None) -> bool:
    """True for Costway / Costway AU codes. Never matches Costco."""
    c = (code or "").strip().lower().replace("-", "").replace("_", "").replace(" ", "")
    return c == "costway" or c.startswith("costway")


def is_costway_product_url(url: str | None) -> bool:
    u = (url or "").strip().lower()
    if not u or "costco." in u:
        return False
    return "costway.com" in u


def normalize_costway_product_url(url: str | None) -> str:
    """Strip scheme, www, query, and trailing slash for Link-column matching."""
    s = (url or "").strip()
    if not s:
        return ""
    s = s.split("#", 1)[0].split("?", 1)[0].rstrip("/").lower()
    s = re.sub(r"^https?://(www\.)?", "", s)
    return s


# Kogan listing SKU: COW-{item number}-{Vendor ID}-New. Vendor ID may contain hyphens.
_KOGAN_COSTWAY_SKU_RE = re.compile(r"^COW-(\d+)-(.+)-New$", re.IGNORECASE)


def costway_vendor_id_from_listing_sku(value) -> str:
    """Return the Vendor ID embedded in ``COW-{item}-{vendorId}-New``."""
    match = _KOGAN_COSTWAY_SKU_RE.match(clean_id(value))
    if not match:
        return ""
    return clean_id(match.group(2))


def costway_pair_from_listing_sku(value) -> str:
    """Return Item NO. + '-' + SKU embedded in ``COW-{item}-{vendorId}-New``."""
    match = _KOGAN_COSTWAY_SKU_RE.match(clean_id(value))
    if not match:
        return ""
    return costway_feed_key(match.group(1), match.group(2))


def costway_effective_vendor_id(
    *,
    vendor_id: str = "",
    sku: str = "",
    variant_key: str = "",
    product_key: str = "",
) -> str:
    """Vendor ID to match, and to store when the saved one is only the bare SKU.

    ``COW-72618359-NP10497-New`` with Vendor ID ``NP10497`` (or ``NP10497-New``)
    is the old value. The feed key is ``72618359-NP10497``. A Vendor ID that is
    already a different string, including another Item NO., is left unchanged.
    """
    saved = clean_id(vendor_id)
    pair = ""
    bare = ""
    for val in (sku, variant_key, product_key):
        if not pair:
            pair = costway_pair_from_listing_sku(val)
        if not bare:
            bare = costway_vendor_id_from_listing_sku(val)
    if pair and bare:
        saved_l = saved.lower()
        bare_l = bare.lower()
        if not saved or saved_l == bare_l or saved_l == f"{bare_l}-new":
            return pair
    return saved


def is_costway_feed_listing(
    *,
    source_vendor_code: str = "",
    vendor_url: str = "",
    vendor_id: str = "",
    sku: str = "",
    variant_key: str = "",
    product_key: str = "",
) -> bool:
    """True when this row should use the Costway CSV, not a product page.

    A Kogan ``COW-{item}-{vendorId}-New`` SKU is enough. The vendor code and
    ``costway.com`` link are the other signals. The shared item number in the
    middle of that SKU is not.
    """
    if is_costway_vendor_code(source_vendor_code) or is_costway_product_url(vendor_url):
        return True
    for val in (vendor_id, sku, variant_key, product_key):
        if costway_vendor_id_from_listing_sku(val):
            return True
    return False


def costway_feed_key(item_no: str | None, sku: str | None) -> str:
    """Vendor ID the scrape matches: Item NO. + '-' + SKU."""
    item = clean_id(item_no)
    code = clean_id(sku)
    if not item or not code:
        return ""
    return f"{item}-{code}"


def costway_identity_candidates(
    *,
    vendor_id: str = "",
    sku: str = "",
    variant_key: str = "",
    product_key: str = "",
    vendor_url: str = "",
) -> list[str]:
    """Vendor ID first, including the ID inside a Kogan ``COW-…-New`` SKU.

    The shared Item NO. inside that Kogan SKU is not a candidate. Several
    colors share it, and the feed keeps only one price on that key.
    """
    from urllib.parse import parse_qs, unquote, urlparse

    keys: list[str] = []
    seen: set[str] = set()

    def add(val) -> None:
        s = clean_id(val)
        if not s:
            return
        marker = s.lower()
        if marker in seen:
            return
        seen.add(marker)
        keys.append(s)

    raw_values = (vendor_id, sku, variant_key, product_key)
    for val in raw_values:
        add(costway_pair_from_listing_sku(val))
    add(vendor_id)
    for val in raw_values:
        add(costway_vendor_id_from_listing_sku(val))
    for val in raw_values[1:]:
        add(val)
    url = (vendor_url or "").strip()
    if url:
        parsed = urlparse(url)
        qs = parse_qs(parsed.query)
        for qk in ("sku", "SKU", "id", "product_id", "productId", "item_no", "item"):
            for val in qs.get(qk, []):
                add(unquote(val or ""))
    return keys


def lookup_costway_price_stock(
    lookup: dict,
    lookup_compact: dict,
    lookup_by_url: dict | None = None,
    *,
    vendor_id: str = "",
    sku: str = "",
    variant_key: str = "",
    product_key: str = "",
    vendor_url: str = "",
) -> dict | None:
    """Find a feed row by Vendor ID, which is Item NO. + '-' + SKU.

    A saved Vendor ID is matched on its own. When that saved value is only the
    bare SKU inside ``COW-{item}-{sku}-New``, the match key is Item NO. plus
    that SKU. A different Vendor ID is not replaced by the SKU. Link is used
    only when Vendor ID is empty and the row has no Kogan item-sku pair.
    """
    explicit = costway_effective_vendor_id(
        vendor_id=vendor_id,
        sku=sku,
        variant_key=variant_key,
        product_key=product_key,
    )
    if explicit:
        return lookup_sku(lookup, lookup_compact, explicit)
    named_pairs: list[str] = []
    seen_pairs: set[str] = set()
    for val in (sku, variant_key, product_key):
        pair = costway_pair_from_listing_sku(val)
        marker = pair.lower()
        if not pair or marker in seen_pairs:
            continue
        seen_pairs.add(marker)
        named_pairs.append(pair)
    if named_pairs:
        for pair in named_pairs:
            hit = lookup_sku(lookup, lookup_compact, pair)
            if hit:
                return hit
        return None
    for key in costway_identity_candidates(
        vendor_id=vendor_id,
        sku=sku,
        variant_key=variant_key,
        product_key=product_key,
        vendor_url=vendor_url,
    ):
        hit = lookup_sku(lookup, lookup_compact, key)
        if hit:
            return hit
    url = (vendor_url or "").strip()
    if url and lookup_by_url:
        return lookup_by_url.get(normalize_costway_product_url(url))
    return None


def _normalize_header(value) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip().lower())


def resolve_costway_feed_columns(header_row) -> tuple[int, int, int, int | None, int | None, str]:
    """
    Map the CSV header to ``(sku, price, qty, item_no, link, mode)``.

    Raises ``FeedFormatError`` when SKU, Item NO., Price, QTY or Link is
    missing; columns are never guessed by position. ``mode`` is ``"header"``.
    """
    sku_idx = price_idx = qty_idx = None
    item_no_idx = link_idx = None
    for idx, cell in enumerate(header_row or ()):
        name = _normalize_header(cell)
        if not name:
            continue
        name_key = name.rstrip(".")
        if sku_idx is None and name_key == "sku":
            sku_idx = idx
        elif price_idx is None and name_key in ("price", "posted price"):
            price_idx = idx
        elif qty_idx is None and name_key in ("qty", "q'ty", "quantity"):
            qty_idx = idx
        elif item_no_idx is None and name_key in ("item no", "item number", "item_no"):
            item_no_idx = idx
        elif link_idx is None and name_key in ("link", "product link", "product url"):
            link_idx = idx
    require_columns(FEED_LABEL, header_row, {
        "SKU": sku_idx,
        "Item NO.": item_no_idx,
        "Price": price_idx,
        "QTY": qty_idx,
        "Link": link_idx,
    })
    return sku_idx, price_idx, qty_idx, item_no_idx, link_idx, "header"


def _cell(row, idx):
    if idx is None or idx < 0 or idx >= len(row):
        return None
    return row[idx]


_BARE_PRICE_RE = re.compile(r"^\$?\d+(?:\.\d+)?$")
_BARE_QTY_RE = re.compile(r"^-?\d+$")
_PRODUCT_URL_RE = re.compile(
    r"https?://[^\s\"']*costway\.com/[^\s\"']+\.html",
    re.IGNORECASE,
)
# Price, category, product URL, qty — still visible when a quote inside
# Description splits the earlier columns.
_PRICE_QTY_NEAR_URL_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*,\s*[^,\n]{0,120}?,\s*"
    r"(https?://[^\s,\"']*costway\.com/[^\s,\"']+\.html)\s*,\s*(-?\d+)",
    re.IGNORECASE,
)


def _bare_price(value):
    """A price cell is only a number. Do not pull a digit out of a sentence."""
    text = str(value or "").strip().replace(",", "")
    if not _BARE_PRICE_RE.match(text):
        return None
    return round_precise(float(text.replace("$", "")), 2)


def _bare_qty(value):
    """Whole number. Costway writes sold out as a negative number (-10), so that is stock 0."""
    text = str(value or "").strip()
    if not _BARE_QTY_RE.match(text):
        return None
    return max(0, int(text))


def _is_image_url(text: str) -> bool:
    path = text.lower().split("?", 1)[0]
    return path.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif"))


def _product_url_in_text(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    if " " not in text:
        lowered = text.lower()
        if lowered.startswith("http") and "costway.com" in lowered and not _is_image_url(text):
            return text
    match = _PRODUCT_URL_RE.search(text)
    return match.group(0) if match else ""


def _anchored_price_qty_link(row):
    """Find Price and QTY next to the product URL, ignoring a shifted Description."""
    for idx in range(len(row) - 1, -1, -1):
        cell = str(row[idx] or "")
        url = _product_url_in_text(cell)
        if not url:
            continue
        if cell.strip() == url or cell.strip().startswith(url):
            qty = _bare_qty(row[idx + 1]) if idx + 1 < len(row) else None
            price = None
            for back in range(1, 8):
                pos = idx - back
                if pos < 0:
                    break
                price = _bare_price(row[pos])
                if price is not None:
                    break
            if price is not None and qty is not None:
                return price, qty, url
        buried = _PRICE_QTY_NEAR_URL_RE.search(cell)
        if buried:
            return (
                round_precise(float(buried.group(1)), 2),
                max(0, int(buried.group(3))),
                buried.group(2),
            )
    return None


def _row_price_qty_link(row, price_idx, qty_idx, link_idx):
    """Return ``(price, qty, link)`` or None when the row has no real product URL."""
    link = str(_cell(row, link_idx) or "").strip()
    price = _bare_price(_cell(row, price_idx))
    qty = _bare_qty(_cell(row, qty_idx))
    url = _product_url_in_text(link)
    if price is not None and qty is not None and url and url == link:
        return price, qty, url
    return _anchored_price_qty_link(row)


def load_costway_via_csv(path: str, *, stats: dict | None = None) -> tuple[dict, dict, int]:
    """
    Read the Costway AU CSV into SKU lookups.

    Returns ``(lookup, lookup_compact, data_rows_scanned)``.
    Each entry is ``{'Posted Price': float, 'Posted Inventory': int}`` and may
    include ``Product Link``.

    ``stats`` (optional) gets ``rows`` (rows with Item NO. and SKU), ``priced``
    and ``skipped`` (rows whose price / qty / link could not be read) for the
    format check. Raises ``FeedFormatError`` when a required column is missing.
    """
    lookup: dict[str, dict] = {}
    lookup_compact: dict[str, dict] = {}
    pos_rows = 0
    priced_rows = 0
    skipped_rows = 0
    sku_idx = price_idx = qty_idx = None
    item_no_idx = link_idx = None
    mode = "header"
    keyed_rows = 0
    header_seen = False

    with open(path, "r", encoding="utf-8-sig", newline="") as handle:
        sample = handle.read(8192)
        handle.seek(0)
        delimiter = ","
        try:
            sniffed = csv.Sniffer().sniff(sample, delimiters=",;\t")
            if sniffed.delimiter:
                delimiter = sniffed.delimiter
        except csv.Error:
            delimiter = ","
        # Always quote with ". The sniffer's quote character splits Description
        # on an inch mark and moves Price onto a stray "2".
        reader = csv.reader(
            handle, delimiter=delimiter, quotechar='"', doublequote=True,
        )
        for idx, row in enumerate(reader):
            if idx == 0:
                sku_idx, price_idx, qty_idx, item_no_idx, link_idx, mode = (
                    resolve_costway_feed_columns(row)
                )
                header_seen = True
                continue
            if not row or not any(str(cell).strip() for cell in row if cell is not None):
                continue
            pos_rows += 1
            sku = clean_id(_cell(row, sku_idx))
            item_no = clean_id(_cell(row, item_no_idx))
            pair = costway_feed_key(item_no, sku)
            if not pair:
                continue
            keyed_rows += 1
            parsed = _row_price_qty_link(row, price_idx, qty_idx, link_idx)
            if parsed is None:
                skipped_rows += 1
                continue
            price, stock, link = parsed
            if price > 0:
                priced_rows += 1
            entry = {"Posted Price": price, "Posted Inventory": int(stock)}
            if link:
                entry["Product Link"] = link
            lookup[pair] = entry
            ckey = compact_id(pair)
            if ckey:
                lookup_compact[ckey] = entry
            if pair.startswith("0"):
                # Excel drops the leading 0 of Item NO., so listing SKUs often have 8769143 for 08769143.
                lookup_compact.setdefault(compact_id(pair.lstrip("0")), entry)

    if lookup and priced_rows == 0:
        logger.warning(
            "Costway AU feed parsed %s SKUs but every price is 0 "
            "(mode=%s, price column index=%s) — feed layout may have changed.",
            len(lookup), mode, price_idx,
        )
    else:
        logger.info(
            "Costway AU feed parsed: %s SKUs, %s with price > 0, %s rows skipped "
            "because Description shifted the price column (mode=%s, "
            "sku=%s price=%s qty=%s).",
            len(lookup), priced_rows, skipped_rows, mode, sku_idx, price_idx, qty_idx,
        )
    if not header_seen:
        resolve_costway_feed_columns(())   # empty file: report the missing columns
    if stats is not None:
        stats.update(rows=keyed_rows, priced=priced_rows, skipped=skipped_rows)
    return lookup, lookup_compact, pos_rows


def _looks_like_html(chunk: bytes) -> bool:
    head = (chunk or b"").lstrip()[:512].lower()
    return head.startswith(b"<!doctype") or head.startswith(b"<html") or b"<html" in head[:200]


def fetch_costway_feed(url: str | None = None, timeout: int = 90) -> str:
    """Download the Costway AU CSV with **no proxy** and return a temp file path."""
    feed_url = resolve_costway_au_feed_url(url)
    if not feed_url.startswith(("http://", "https://")):
        raise ValueError(f"COSTWAY_AU_FEED_URL must be an http(s) URL; got {feed_url!r}")

    session = requests.Session()
    session.trust_env = False
    session.proxies = {"http": None, "https": None}

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/csv,text/plain,application/octet-stream,*/*;q=0.8",
    }
    try:
        resp = session.get(
            feed_url,
            timeout=timeout,
            stream=True,
            allow_redirects=True,
            headers=headers,
            proxies={"http": None, "https": None},
        )
        resp.raise_for_status()
    except requests.HTTPError as exc:
        status = getattr(exc.response, "status_code", None)
        if status in (401, 403, 451):
            raise RuntimeError(f"{_GEO_BLOCK_MSG} HTTP {status}.") from exc
        raise

    tmp = tempfile.NamedTemporaryFile(prefix="costway_au_", suffix=".csv", delete=False)
    first = b""
    try:
        for chunk in resp.iter_content(chunk_size=65536):
            if not chunk:
                continue
            if not first:
                first = chunk
                if _looks_like_html(first):
                    raise RuntimeError(
                        f"{_GEO_BLOCK_MSG} Server returned HTML instead of CSV."
                    )
            tmp.write(chunk)
    finally:
        tmp.close()

    if not first.strip():
        try:
            os.unlink(tmp.name)
        except OSError:
            pass
        raise RuntimeError("Costway AU feed download was empty.")
    return tmp.name


def build_costway_url_index(lookup: dict) -> dict[str, dict]:
    """Map normalized product Link values to feed price/stock entries."""
    lookup_by_url: dict[str, dict] = {}
    for entry in lookup.values():
        link = (entry.get("Product Link") or "").strip()
        if not link:
            continue
        key = normalize_costway_product_url(link)
        if key:
            lookup_by_url[key] = entry
    return lookup_by_url


def load_costway_feed_lookups() -> dict:
    """Download and parse the live Costway AU CSV once per scrape job."""
    csv_path = fetch_costway_feed(COSTWAY_AU_FEED_URL)
    stats: dict = {}
    try:
        lookup, lookup_compact, pos_rows = load_costway_via_csv(csv_path, stats=stats)
        check_feed_quality(
            "costway", FEED_LABEL,
            rows=stats.get("rows", 0), priced=stats.get("priced", 0), skipped=stats.get("skipped", 0),
        )
    finally:
        try:
            os.unlink(csv_path)
        except OSError:
            pass
    return {
        "lookup": lookup,
        "lookup_compact": lookup_compact,
        "lookup_by_url": build_costway_url_index(lookup),
        "feed_rows": pos_rows,
    }


def iter_costway_entries(lookup: dict) -> Iterable[tuple[str, dict]]:
    return lookup.items()


__all__ = [
    "DEFAULT_COSTWAY_AU_FEED_URL",
    "COSTWAY_AU_FEED_URL",
    "COSTWAY_SKU_COL",
    "COSTWAY_PRICE_COL",
    "COSTWAY_QTY_COL",
    "resolve_costway_au_feed_url",
    "_ingest_only_result",
    "is_costway_vendor_code",
    "is_costway_product_url",
    "normalize_costway_product_url",
    "costway_feed_key",
    "costway_pair_from_listing_sku",
    "costway_effective_vendor_id",
    "costway_identity_candidates",
    "lookup_costway_price_stock",
    "build_costway_url_index",
    "load_costway_feed_lookups",
    "resolve_costway_feed_columns",
    "load_costway_via_csv",
    "fetch_costway_feed",
]
