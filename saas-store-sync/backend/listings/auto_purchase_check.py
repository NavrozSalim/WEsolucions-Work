"""Auto Purchasing check: can an imported order be bought, and does it make money?

For each line of the order:
  1. Match: search the line's marketplace SKU in this store's catalog (ProductMapping).
     The mapped product gives the Vendor ID (``vendor_sku``), the vendor and the vendor URL.
     Not found -> the item the user typed for this SKU ("Add item ID", ``order_item_links``), else "Not mapped":
     the user types the item, or maps the product and clicks Recheck. A typed item and a catalog product can have
     alternatives ("Add alternative"): the first one that is in stock and makes money is used (``pick_item``).
  2. Scrape the vendor page for the current price and stock (Costway AU: latest feed price).

Then for the order (the sheet in the Auto Purchasing prompt):
  Total Sale = unit price x quantity
  Fee        = Kogan: Total Sale x the store's Marketplace Fees (%) for that vendor
               BigW:  the Commission Fee from the orders file
  After Fees = Total Sale - Fee
  Cost       = vendor price x quantity
  Shipping   = vendor delivery to the order's postcode (0 when the vendor shows none):
               Amazon AU: delivery price on the page after setting the postcode
               eBay AU:   the item's postage calculator for the postcode and quantity
               Costco AU: prices include delivery (0); Costway AU: feed price (0)
  Earning    = After Fees - Cost - Shipping

Shipping the customer paid is not added: the marketplace price already includes it.

The order is ``buyable`` only when every line is mapped to the store's Auto buying
vendor, has vendor stock >= its quantity, and the order's Earning is above 0.
Nothing here buys anything.

A vendor page the scraper could not see (bot wall, captcha, timeout) is not an
answer about the order, so it is tried again instead of blocking the order:
  - the same page up to AUTO_PURCHASE_SCRAPE_ATTEMPTS times in a row (default 3), each
    on a fresh eBay session, waiting AUTO_PURCHASE_RETRY_WAIT_SEC (default 10) x try between;
  - then the order stays "Checking" and the whole check is queued again after
    AUTO_PURCHASE_RETRY_DELAY_SEC (default 300), up to AUTO_PURCHASE_RETRY_ROUNDS
    (default 6) more times. Only after the last round does the order show
    "Scrape failed" (the user can still click Recheck).
A page that loaded but has no price or no item (not found) is never retried.

Amazon US can open another product than the link asks for (it took the old one's place). Its price is not used: the order
shows "Product changed" with both ASINs, and an alternative of the SKU is tried.

Laptop fallback: when the scraper still cannot read a line's page after those tries, and an order
laptop is online, the check does not wait for the later rounds. It keeps what the scraper did read, stays
"Checking", and queues a ``read_product`` job: the order bot opens just those product pages in the
purchase account's Chrome (customer's postcode, variant) and reports price and stock, buying nothing
(``auto_purchase_jobs.start_product_read``). The result is then decided by the same rules
(``apply_laptop_readings``). Delivery is not read from the page; the bot compares the checkout total with
the profit limit before it pays. With no laptop online, or AUTO_PURCHASE_LAPTOP_FALLBACK=0, the retry
rounds above run as before. A job no laptop takes in 30 minutes is ended and the order shows "Scrape failed".
"""
from __future__ import annotations

import logging
import os
import random
import re
import time
from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Q
from django.utils import timezone

logger = logging.getLogger(__name__)

# Line results
LINE_OK = 'ok'
LINE_NOT_MAPPED = 'not_mapped'
LINE_OTHER_VENDOR = 'other_vendor'
LINE_OUT_OF_STOCK = 'out_of_stock'
LINE_STOCK_UNKNOWN = 'stock_unknown'
LINE_SCRAPE_FAILED = 'scrape_failed'
LINE_NO_DELIVERY = 'no_delivery'
LINE_OTHER_PRODUCT = 'other_product'     # Amazon US opens another product than the link asks for

AUTO_BUY_LABELS = {
    'amazon': 'Amazon US', 'ebay': 'eBay US', 'amazon_au': 'Amazon AU',
    'ebay_au': 'eBay AU', 'costco_au': 'Costco AU', 'costway_au': 'Costway AU',
}
# Vendor.code values (and older aliases) for each Auto buying vendor.
_AUTO_BUY_CODES = {
    'amazon': {'amazonus', 'amazon', 'amazon_us', 'amazon-us'},
    'ebay': {'ebayus', 'ebay', 'ebay_us', 'ebay-us'},
    'amazon_au': {'amazonau', 'amazon_au', 'amazon-au'},
    'ebay_au': {'ebayau', 'ebay_au', 'ebay-au'},
}


def vendor_matches_auto_buy(vendor_code: str, auto_buy: str) -> bool:
    code = (vendor_code or '').strip().lower()
    if not code or not auto_buy:
        return False
    if auto_buy == 'costco_au':
        from catalog.vendor_url_resolve import is_costco_vendor_code

        return is_costco_vendor_code(code)
    if auto_buy == 'costway_au':
        from scrapers.costway_au_ingest import is_costway_vendor_code

        return is_costway_vendor_code(code)
    return code in _AUTO_BUY_CODES.get(auto_buy, set())


def _cents(value) -> int | None:
    if value is None:
        return None
    return int((Decimal(str(value)) * 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def _money(cents: int | None) -> str:
    if cents is None:
        return '?'
    sign = '-' if cents < 0 else ''
    return f'{sign}{abs(cents) / 100:.2f}'


# --------------------------------------------------------------------------- matching

KOGAN_SKU_PREFIX = 'TFS-'


def catalog_sku_candidates(store, sku: str) -> list[str]:
    """SKUs to look up in the catalog, most exact first.

    Kogan order files carry a leading ``TFS-`` (e.g. TFS-COW-123-New). For Kogan stores the
    catalog is also searched without it. The order keeps its full SKU; only the lookup ignores the prefix.
    """
    from stores.credentials import marketplace_kind

    sku = (sku or '').strip()
    out = [sku] if sku else []
    if sku.upper().startswith(KOGAN_SKU_PREFIX) and marketplace_kind(store.marketplace) == 'kogan':
        rest = sku[len(KOGAN_SKU_PREFIX):].strip()
        if rest and rest not in out:
            out.append(rest)
    return out


def find_catalog_mapping(store, sku: str):
    """The store's catalog listing for a marketplace SKU (exact first, then case-insensitive).

    Kogan stores also match a SKU whose leading ``TFS-`` is ignored.
    """
    from catalog.models import ProductMapping

    # Active listings first when the same SKU appears more than once.
    qs = (
        ProductMapping.objects.filter(store=store)
        .select_related('product', 'product__vendor')
        .order_by('-is_active', 'id')
    )
    for candidate in catalog_sku_candidates(store, sku):
        for lookup in (
            {'marketplace_child_sku': candidate},
            {'marketplace_child_sku__iexact': candidate},
            {'marketplace_parent_sku__iexact': candidate},
        ):
            pm = qs.filter(**lookup).first()
            if pm is not None and pm.product_id:
                return pm
    return None


def find_product_via_listing(store, candidates: list[str]):
    """Catalog product for a store listing that has no catalog mapping row.

    A store can have listings (pushed to the marketplace) without ``ProductMapping`` rows.
    The listing carries the source vendor code and Vendor ID (for Costway SKUs the Vendor ID is
    also embedded in ``COW-{item}-{vendorId}-New``), which identify the product among the
    products owned by the store's organization.
    """
    from listings.models import StoreListing
    from products.models import Product
    from scrapers.costway_au_ingest import costway_pair_from_listing_sku, costway_vendor_id_from_listing_sku
    from users.org_scope import organization_user_ids

    owner_ids = organization_user_ids(store.user) if store.user_id else []
    if not owner_ids:
        return None
    for candidate in candidates:
        listing = (
            StoreListing.objects.filter(store=store)
            .filter(Q(sku__iexact=candidate) | Q(external_variant_key__iexact=candidate))
            .first()
        )
        if listing is None:
            continue
        vendor_code = (listing.source_vendor_code or '').strip()
        # Costway is saved either as the bare SKU (SP38881) or Item NO.-SKU (75749804-SP38881).
        vendor_ids: list[str] = []
        for value in (
            listing.vendor_id,
            costway_vendor_id_from_listing_sku(candidate),
            costway_pair_from_listing_sku(candidate),
        ):
            value = (value or '').strip()
            if value and value.lower() not in {v.lower() for v in vendor_ids}:
                vendor_ids.append(value)
        base = Product.objects.filter(owner_id__in=owner_ids).select_related('vendor')
        if vendor_code:
            base = base.filter(vendor__code__iexact=vendor_code)
        elif candidate.upper().startswith('COW-'):
            base = base.filter(vendor__code__icontains='costway')
        for vendor_id in vendor_ids:
            found = list(base.filter(vendor_sku__iexact=vendor_id)[:2])
            if len(found) == 1:  # ambiguous (two products) is left for the user to map
                return found[0]
    return None


def _line_sku_candidates(store, item: dict, session: dict) -> list[str]:
    """SKUs to try for one order line, best first.

    Lasoo lines often carry the SKU as a variant key (or inside the raw line) instead of ``sku``.
    When the line has no SKU or key at all, the store listing the Orders page matches it to
    (by variant key or title) supplies one, so the check agrees with the Source link.
    """
    raw = item.get('_raw') if isinstance(item.get('_raw'), dict) else {}
    nested = raw.get('item') if isinstance(raw.get('item'), dict) else {}  # Lasoo: item.variantSKU etc.
    out: list[str] = []

    def add(value) -> None:
        text = str(value or '').strip()
        if text and text not in out:
            out.append(text)

    for value in (
        item.get('sku'), item.get('externalVariantKey'), item.get('externalProductKey'),
        nested.get('variantSKU'), nested.get('externalVariantKey'), nested.get('externalProductKey'),
        raw.get('sku'), raw.get('SKU'), raw.get('sellerSku'), raw.get('variantKey'),
        raw.get('externalVariantKey'), raw.get('externalProductKey'),
    ):
        add(value)
    if not out:
        from listings.order_service import _match_listing_for_line_item, listing_lookup_cache

        lookup = session.get('_listing_lookup')
        if lookup is None:
            lookup = session['_listing_lookup'] = listing_lookup_cache(store)
        listing = _match_listing_for_line_item(item, *lookup())
        if listing is not None:
            for value in (listing.sku, listing.external_variant_key, listing.external_product_key):
                add(value)
    return out


def _store_fee_percent(store, vendor) -> Decimal | None:
    from stores.models import StoreVendorPriceSettings

    if vendor is None:
        return None
    pct = (
        StoreVendorPriceSettings.objects.filter(store=store, vendor=vendor)
        .values_list('marketplace_fees_percentage', flat=True)
        .first()
    )
    return None if pct is None else Decimal(str(pct))


# --------------------------------------------------------------------------- vendor price

def _feed_price_stock(product) -> dict:
    """Costway AU has no live scraper: use the latest price/stock from the Costway feed."""
    from vendor.models import VendorPrice

    vp = (
        VendorPrice.objects.filter(product=product, error_code__isnull=True)
        .order_by('-scraped_at')
        .values('price', 'stock', 'scraped_at')
        .first()
    )
    if not vp or vp['price'] is None:
        return {'error_code': 'no_feed_price', 'error_message': 'No Costway feed price yet for this product.'}
    return {'price': vp['price'], 'inventory': vp['stock'], 'source': 'feed', 'seen_at': vp['scraped_at']}


def _live_price_stock(url: str, store, vendor_code: str, session: dict) -> dict:
    from scrapers import get_price_and_stock
    from sync.tasks import _inventory_from_scrape_result

    result = get_price_and_stock(url, store.region or '', session, vendor_code=vendor_code or None) or {}
    return {
        'price': result.get('price'),
        'shipping': result.get('shipping'),
        'shipping_status': result.get('shipping_status'),
        'shipping_postcode': result.get('shipping_postcode'),
        'shipping_text': result.get('shipping_text'),
        'inventory': _inventory_from_scrape_result(result),
        'error_code': result.get('error_code'),
        'error_message': result.get('error_message'),
        'page_asin': result.get('page_asin'),
        'source': 'live',
    }


def _env_number(name: str, default: float, low: float, high: float) -> float:
    try:
        return max(low, min(high, float((os.environ.get(name) or '').strip() or default)))
    except ValueError:
        return default


def scrape_attempts() -> int:
    """Tries at one vendor page before the line is left for a later round (AUTO_PURCHASE_SCRAPE_ATTEMPTS)."""
    return int(_env_number('AUTO_PURCHASE_SCRAPE_ATTEMPTS', 3, 1, 10))


def retry_rounds() -> int:
    """Later rounds an order may wait in Checking (AUTO_PURCHASE_RETRY_ROUNDS; 0 = no later rounds)."""
    return int(_env_number('AUTO_PURCHASE_RETRY_ROUNDS', 6, 0, 48))


def retry_delay_sec() -> int:
    """Seconds between rounds (AUTO_PURCHASE_RETRY_DELAY_SEC)."""
    return int(_env_number('AUTO_PURCHASE_RETRY_DELAY_SEC', 300, 5, 3600))


# A scrape that says one of these did not see the page; asking again can work.
# A dead or slow proxy shows up as connection_error / request_error / max_retries.
_TRANSIENT_WORDS = (
    'block', 'captcha', 'challenge', 'timeout', 'timed_out', 'proxy', 'exception',
    'connection', 'request_error', 'max_retries',
)


def is_transient_failure(got: dict) -> bool:
    """True when the scraper was refused or crashed, not when the vendor page said "no price"/"gone"."""
    code = str((got or {}).get('error_code') or '').lower()
    return bool(code) and (got or {}).get('price') is None and any(w in code for w in _TRANSIENT_WORDS)


def _fresh_vendor_session(session: dict) -> None:
    """Drop the eBay browser/HTTP state so the next try starts as a new visitor."""
    try:
        from scrapers.ebay_common import close_ebay_session

        close_ebay_session(session)
    except Exception:
        logger.debug('Auto purchase check: could not close eBay session', exc_info=True)
    for key in [k for k in session if isinstance(k, str) and k.startswith('ebay_')]:
        session.pop(key, None)


def _wait_before_retry(attempt: int) -> None:
    base = _env_number('AUTO_PURCHASE_RETRY_WAIT_SEC', 10, 0, 120)
    if base > 0:
        time.sleep(base * attempt + random.uniform(0, base / 2))


def _vendor_price_stock(product, url: str, store, session: dict, *, auto_buy: str = '', postcode: str = '') -> dict:
    from scrapers.costway_au_ingest import is_costway_vendor_code

    vendor_code = (product.vendor.code if product.vendor else '') or ''
    if is_costway_vendor_code(vendor_code.lower()):
        return _feed_price_stock(product)
    if auto_buy == 'amazon_au' and postcode:
        from scrapers.amazon_au_scraper import SESSION_POSTCODE_KEY

        session[SESSION_POSTCODE_KEY] = postcode  # deliver-to = the order's postcode

    def _try_once() -> dict:
        token = None
        if auto_buy == 'ebay_au':
            from scrapers.ebay_common import ADD_POSTAGE_TO_PRICE

            token = ADD_POSTAGE_TO_PRICE.set(False)  # item price only; postage is quoted for the postcode
        try:
            return _live_price_stock(url, store, vendor_code, session)
        except Exception as exc:  # scraper crashed: report it on the line, keep checking others
            logger.exception('Auto purchase check: scrape failed for %s', url[:120])
            return {'error_code': 'scrape_exception', 'error_message': str(exc)[:300]}
        finally:
            if token is not None:
                from scrapers.ebay_common import ADD_POSTAGE_TO_PRICE

                ADD_POSTAGE_TO_PRICE.reset(token)

    attempts = scrape_attempts()
    got: dict = {}
    for attempt in range(attempts):
        if attempt:
            logger.info(
                'Auto purchase check: %s refused, try %s of %s for %s',
                got.get('error_code'), attempt + 1, attempts, url[:90],
            )
            _wait_before_retry(attempt)
            _fresh_vendor_session(session)
            if auto_buy == 'amazon_au' and postcode:
                from scrapers.amazon_au_scraper import SESSION_POSTCODE_KEY

                session[SESSION_POSTCODE_KEY] = postcode
        got = _try_once()
        if not is_transient_failure(got):
            break
    return got


def _vendor_shipping(auto_buy: str, got: dict, url: str, postcode: str, qty: int, session: dict) -> dict:
    """Delivery cost of one line to the order's postcode.

    Returns ``{"cents", "source", "text"}``; ``source == 'no_delivery'`` when the vendor
    does not deliver there. A vendor that shows no delivery price counts as 0.
    """
    page_cents = _cents(got.get('shipping')) if got.get('shipping') is not None else None
    if auto_buy == 'costco_au':
        return {'cents': 0, 'source': 'included', 'text': 'Costco price includes delivery'}
    if auto_buy == 'costway_au':
        return {'cents': 0, 'source': 'feed', 'text': 'Costway feed price; delivery not quoted'}
    if auto_buy == 'ebay_au':
        from scrapers import shipping_quote as sq

        q = sq.quote_ebay_au(url, postcode, qty, session) if postcode else {'status': sq.UNAVAILABLE, 'text': ''}
        if q['status'] in (sq.FREE, sq.PAID):
            return {'cents': _cents(q['amount']), 'source': 'quoted', 'text': q.get('text') or ''}
        if q['status'] == sq.NO_DELIVERY:
            return {'cents': None, 'source': 'no_delivery', 'text': q.get('text') or 'Item does not post there'}
        if page_cents is not None:
            return {'cents': page_cents, 'source': 'page',
                    'text': 'Postage shown on the item page (postcode quote unavailable)'}
        return {'cents': 0, 'source': 'none', 'text': q.get('text') or 'eBay showed no postage'}
    if auto_buy == 'amazon_au':
        status = got.get('shipping_status')
        matched = bool(postcode) and (got.get('shipping_postcode') or '') == postcode
        if matched and status in ('free', 'paid') and page_cents is not None:
            return {'cents': page_cents, 'source': 'quoted', 'text': got.get('shipping_text') or ''}
        if matched and status == 'first_order_only':
            return {'cents': 0, 'source': 'none', 'text': 'Amazon shows free delivery on a first order only'}
        return {'cents': 0, 'source': 'none',
                'text': f'Amazon showed no delivery price for {postcode}' if postcode else 'No postcode on the order'}
    if page_cents is not None:
        return {'cents': page_cents, 'source': 'page', 'text': 'Shipping shown on the vendor page'}
    return {'cents': 0, 'source': 'none', 'text': ''}


# --------------------------------------------------------------------------- one order

def order_postcode(order) -> str:
    """Postcode of the order's shipping address ('' when the file has none)."""
    cust = order.customer_info_json if isinstance(order.customer_info_json, dict) else {}
    addr = cust.get('shippingAddress') if isinstance(cust.get('shippingAddress'), dict) else {}
    from .order_sheet import edited_contact

    _, addr = edited_contact(cust, addr, order.edits_json)
    return str(addr.get('postcode') or '').strip()


def _check_line(store, item: dict, session: dict, *, scrape: bool, postcode: str = '') -> dict:
    from sync.tasks import resolve_vendor_scrape_url

    candidates = _line_sku_candidates(store, item, session)
    sku = candidates[0] if candidates else ''
    qty = int(item.get('quantity') or 1)
    unit_sale = item.get('priceCents')
    line = {
        'sku': sku,
        'title': item.get('title') or '',
        'quantity': qty,
        'unit_sale_cents': unit_sale,
        'sale_cents': None if unit_sale is None else unit_sale * qty,
        'commission_cents': item.get('commissionCents'),
        'mapping_id': None, 'vendor_code': '', 'vendor_name': '', 'vendor_id': '', 'vendor_url': '',
        'vendor_price_cents': None, 'vendor_stock': None, 'price_source': '',
        'cost_cents': None, 'fee_cents': None, 'fee_percent': None,
        'postcode': postcode, 'shipping_cents': None, 'shipping_source': '', 'shipping_text': '',
        'result': LINE_OK, 'message': '',
    }

    pm = None
    for candidate in candidates:
        pm = find_catalog_mapping(store, candidate)
        if pm is not None:
            line['sku'] = candidate
            break
    product = pm.product if pm is not None else find_product_via_listing(store, candidates)
    url = (resolve_vendor_scrape_url(product, store) or '') if product is not None else ''
    from .order_item_links import find_item_link

    # The items the user typed for this SKU: in place of a catalog product that can be bought, or after it.
    link = find_item_link(store, candidates)
    items = link.items(mapped=bool(url)) if link is not None else []
    if any(not it.get('catalog') for it in items):
        checked = _check_items(store, line, items, product, url, session, pm=pm, scrape=scrape)
        if checked is not None:
            return checked
    if product is None:
        line.update(result=LINE_NOT_MAPPED, message='SKU not found in the catalog. Map the product, then Recheck.')
        return line
    return _check_product(store, line, product, url, session, pm=pm, scrape=scrape)


def catalog_item(line: dict) -> dict:
    """The catalog product of a checked line, as it stands between the typed items in ``link_items``."""
    saved = next((it for it in line.get('link_items') or [] if it.get('catalog')), None)
    return saved or {'catalog': True, 'vendor_name': line['vendor_name'], 'item_id': line['vendor_id'], 'url': line['vendor_url']}


def _check_items(store, line: dict, items: list, product, url: str, session: dict, *, pm, scrape: bool) -> dict | None:
    """The items of this SKU, read one after the other until one can be bought. None: none of them can be checked.

    ``product`` and ``url`` are the catalog product, for {'catalog': True} in ``items``."""
    from products.models import Product

    from .order_item_links import link_vendor

    items = [catalog_item({'vendor_name': product.vendor.name if product.vendor else '', 'vendor_url': url,
                           'vendor_id': (product.vendor_sku or '').strip()}) if it.get('catalog') else it for it in items]
    reads = []
    for n, item in enumerate(items):
        if item.get('catalog'):
            found, mapping = product, pm
        else:
            vendor, mapping = link_vendor(store, item['vendor']), None
            if vendor is None:
                continue
            found = Product(vendor=vendor, vendor_sku=item['item_id'], vendor_url=item['url'])   # never saved
        reads.append(_check_product(
            store, {**line, 'linked': True, 'link_items': items, 'item_no': n}, found, item['url'], session, pm=mapping,
            scrape=scrape))
        if not scrape or _makes_money(reads[-1]):
            break
    if len(reads) < 2:
        return reads[0] if reads else None
    return {**pick_item(reads, wait=_laptop_can_try), 'options': reads}


def _line_earning(line: dict) -> int | None:
    if any(line.get(k) is None for k in ('sale_cents', 'fee_cents', 'cost_cents')):
        return None
    return line['sale_cents'] - line['fee_cents'] - line['cost_cents'] - (line.get('shipping_cents') or 0)


def _makes_money(line: dict) -> bool:
    return line['result'] == LINE_OK and (_line_earning(line) or 0) > 0


def _laptop_can_try(line: dict) -> bool:
    return line['result'] == LINE_SCRAPE_FAILED and not line.get('laptop_tried')


def pick_item(reads: list, wait=None) -> dict:
    """Which item of a SKU to buy: the first that is in stock and makes money.

    ``wait``: an item before it whose page could not be read goes first when this says so (the laptop opens it), so an
    alternative is not bought only because the scraper was refused. When none can be bought: the smallest loss (Force
    process can buy it), else the first item.
    """
    for line in reads:
        if _makes_money(line) or (wait is not None and wait(line)):
            return line
    known = [ln for ln in reads if ln['result'] == LINE_OK and _line_earning(ln) is not None]
    return max(known, key=_line_earning) if known else reads[0]


_NOT_BOUGHT = {
    LINE_OK: 'loss', LINE_OUT_OF_STOCK: 'out of stock', LINE_STOCK_UNKNOWN: 'stock unknown',
    LINE_OTHER_PRODUCT: 'another product opens', LINE_SCRAPE_FAILED: 'page not read', LINE_NO_DELIVERY: 'no delivery', LINE_OTHER_VENDOR: 'not a vendor of this store',
}


def _settle_items(line: dict) -> dict:
    """The line with its item chosen for good. ``tried`` says why the other items are not used."""
    reads = line.get('options')
    if not reads:
        return line
    chosen = pick_item(reads)
    out = {k: v for k, v in chosen.items() if k not in ('retryable', 'laptop_tried')}
    if not _makes_money(chosen) and any(ln.get('retryable') for ln in reads):
        out['retryable'] = True   # an item whose page was refused may still be good: the check can run again later
    out['tried'] = [{
        'item_no': ln['item_no'], 'vendor_name': ln['vendor_name'], 'vendor_id': ln['vendor_id'], 'vendor_url': ln['vendor_url'],
        'why': _NOT_BOUGHT.get(ln['result'], ln['result']), 'message': ln['message'], 'earning_cents': _line_earning(ln),
    } for ln in reads if ln is not chosen]
    return out


def _check_product(store, line: dict, product, url: str, session: dict, *, pm=None, scrape: bool) -> dict:
    """Put the product's vendor, fee, price, stock and delivery on the line."""
    vendor = product.vendor
    line.update(
        mapping_id=str(pm.id) if pm is not None else None,
        vendor_code=(vendor.code if vendor else '') or '',
        vendor_name=(vendor.name if vendor else '') or '',
        vendor_id=(product.vendor_sku or '').strip(),
        vendor_url=url,
    )

    # Fee: BigW from the file; Kogan from the store's Marketplace Fees (%) for this vendor.
    if line['commission_cents'] is not None:
        line['fee_cents'] = line['commission_cents']
    elif line['sale_cents'] is not None:
        pct = _store_fee_percent(store, vendor)
        if pct is not None:
            line['fee_percent'] = str(pct)
            line['fee_cents'] = int(
                (Decimal(line['sale_cents']) * pct / 100).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
            )

    if not url:
        line.update(result=LINE_NOT_MAPPED, message='Mapped product has no vendor URL. Fix the mapping, then Recheck.')
        return line
    from stores.auto_buy import auto_buy_vendor_codes, entry_for_vendor_code

    entry = entry_for_vendor_code(store, line['vendor_code'])
    if entry is None:
        buys_from = ', '.join(AUTO_BUY_LABELS.get(v, v) for v in auto_buy_vendor_codes(store)) or 'no vendor'
        line.update(
            result=LINE_OTHER_VENDOR,
            message=(
                f"Sold by {line['vendor_name'] or line['vendor_code'] or 'another vendor'}; this store buys from "
                f"{buys_from}."
            ),
        )
        return line
    line['auto_buy_vendor'] = entry[0]
    if not scrape:
        return line

    got = _vendor_price_stock(product, url, store, session, auto_buy=entry[0], postcode=line['postcode'])
    if _other_product(url, got, entry[0]):      # look once more, as the Order bot does
        got = _vendor_price_stock(product, url, store, session, auto_buy=entry[0], postcode=line['postcode'])
    apply_reading(line, got, entry[0], session)
    return line


def _other_product(url: str, got: dict, auto_buy: str) -> str:
    """The ASIN of the page when Amazon US opened another product than ``url`` asks for, else ''.

    Amazon replaces a product or merges its variants: the old link then opens the new one, with its price and stock. The
    Order bot refuses to buy it. A page that does not show its ASIN is not judged here; the bot looks again."""
    from scrapers.amazon_us_scraper import _extract_asin

    found = str(got.get('page_asin') or '').upper()
    wanted = _extract_asin(url) if auto_buy == 'amazon' and found else None
    return found if wanted and found != wanted else ''


def _set_other_product(line: dict, shop: str, name: str, found: str, wanted: str) -> None:
    """The price on the page is of another product: it is not used."""
    line.update(
        result=LINE_OTHER_PRODUCT, vendor_price_cents=None, cost_cents=None, vendor_stock=None,
        shipping_cents=None, shipping_source='', shipping_text='',
        opens=found, message=f'the link has {name} {wanted}, {shop} opens {found} now; if it is the right product, click Add '
                             f'alternative and type {found}')


def apply_reading(line: dict, got: dict, auto_buy: str, session: dict | None = None) -> dict:
    """Put a vendor reading (price, stock, delivery) on a check line and set the line's result.

    ``got`` comes from the scraper (``source`` 'live' / 'feed') or from the order laptop ('laptop'):
    the laptop opens the page in the purchase account's Chrome when the scraper could not.
    """
    qty, postcode, url = int(line.get('quantity') or 1), line.get('postcode') or '', line.get('vendor_url') or ''
    price, stock = got.get('price'), got.get('inventory')
    line.update(result=LINE_OK, message='')
    line['price_source'] = got.get('source') or ''
    other = _other_product(url, got, auto_buy)
    if other:
        from scrapers.amazon_us_scraper import _extract_asin

        _set_other_product(line, 'Amazon', 'ASIN', other, _extract_asin(url))
        return line
    line['vendor_stock'] = stock
    line['vendor_price_cents'] = _cents(price) if price is not None else None
    line['cost_cents'] = line['vendor_price_cents'] * qty if line['vendor_price_cents'] is not None else None
    line['shipping_cents'], line['shipping_source'], line['shipping_text'] = None, '', ''
    # Vendor delivery to the order's postcode; a vendor that shows none counts as 0.
    if not got.get('error_code') and price is not None:
        if got.get('source') == 'laptop':
            # The laptop reads the product page only. The bot compares the checkout total (items + delivery)
            # with the profit limit before it pays, so a dear delivery still stops the purchase.
            ship = {'cents': 0, 'source': 'laptop',
                    'text': 'Delivery not read from the page; the bot checks the checkout total before paying'}
        else:
            ship = _vendor_shipping(auto_buy, got, url, postcode, qty, session if session is not None else {})
        line['shipping_cents'] = ship['cents']
        line['shipping_source'] = ship['source']
        line['shipping_text'] = (ship['text'] or '')[:200]

    if got.get('error_code'):
        line.update(result=LINE_SCRAPE_FAILED, message=got.get('error_message') or got['error_code'])
        if is_transient_failure(got):
            line['retryable'] = True  # removed before saving; the order is checked again later
    elif stock is not None and stock < qty:
        line.update(result=LINE_OUT_OF_STOCK, message=f'Vendor stock {stock}, order needs {qty}.')
    elif price is None:
        line.update(result=LINE_SCRAPE_FAILED, message='Vendor page showed no price.')
    elif stock is None:
        line.update(result=LINE_STOCK_UNKNOWN, message='Vendor page did not show a stock level.')
    elif line['shipping_source'] == 'no_delivery':
        line.update(result=LINE_NO_DELIVERY,
                    message=f"Vendor does not deliver to {postcode}: {line['shipping_text']}")
    return line


def _line_reason(line: dict) -> str:
    sku = line['sku']
    others = ', '.join(f"{t['vendor_name']} {t['vendor_id']} ({t['why']})" for t in line.get('tried') or [])
    return {
        LINE_NOT_MAPPED: f'Not mapped: {sku}',
        LINE_OTHER_VENDOR: f'Other vendor: {sku} ({line["message"]})',
        LINE_OUT_OF_STOCK: f'Out of stock: {sku} ({line["message"]})',
        LINE_STOCK_UNKNOWN: f'Stock unknown: {sku}',
        LINE_SCRAPE_FAILED: f'Scrape failed: {sku} ({line["message"]})',
        LINE_OTHER_PRODUCT: f'Product changed: {sku} ({line["message"]})',
        LINE_NO_DELIVERY: f'No delivery: {sku} ({line["message"]})',
    }.get(line['result'], f'{sku}: {line["message"]}') + (f'. Not possible either: {others}' if others else '')


def evaluate_order(order, *, session: dict | None = None, scrape: bool = True) -> dict:
    """Work out the check for one order. Returns the fields to save on OrderPurchaseCheck."""
    store = order.store
    session = session if session is not None else {}
    items = order.line_items_json if isinstance(order.line_items_json, list) else []
    postcode = order_postcode(order)
    lines = [
        _check_line(store, it, session, scrape=scrape, postcode=postcode) for it in items if isinstance(it, dict)
    ]

    retry = False
    for ln in lines:
        refused = bool(ln.pop('retryable', False))
        if not ln.get('options'):   # else it depends on the SKU's other items (_settle_items)
            retry = refused or retry
    result = summarize_lines(lines)
    result['retry'] = retry
    return result


def summarize_lines(lines: list) -> dict:
    """Totals, reasons and the buyable flag for an order's checked lines (no scraping)."""
    reasons = [_line_reason(ln) for ln in lines if ln['result'] != LINE_OK]
    if not lines:
        reasons.append('Order has no line items.')

    def total(key):
        values = [ln[key] for ln in lines]
        return None if not values or any(v is None for v in values) else sum(values)

    sale, fee, cost = total('sale_cents'), total('fee_cents'), total('cost_cents')
    if lines and fee is None and not any(ln['result'] == LINE_NOT_MAPPED for ln in lines):
        missing = sorted({ln['vendor_name'] or ln['vendor_code'] for ln in lines if ln['fee_cents'] is None})
        reasons.append(
            'No marketplace fee: set Marketplace Fees (%) on the Price step for ' + ', '.join(missing or ['the vendor'])
        )
    shipping = sum(ln.get('shipping_cents') or 0 for ln in lines)
    after_fees = None if sale is None or fee is None else sale - fee
    earning = None if after_fees is None or cost is None else after_fees - cost - shipping
    # The laptop buys one vendor per job: an order split across vendors is bought by hand.
    split = sorted({ln.get('auto_buy_vendor') for ln in lines if ln.get('auto_buy_vendor')})
    if len(split) > 1:
        reasons.append(
            'Lines are from different vendors (' + ', '.join(AUTO_BUY_LABELS.get(v, v) for v in split)
            + '); buy this order by hand.'
        )
    if earning is not None and earning <= 0:
        reasons.append(f'Loss: earning {_money(earning)}')

    buyable = bool(lines) and not reasons and earning is not None and earning > 0
    return {
        'lines_json': lines,
        'reasons': reasons,
        'total_sale_cents': sale,
        'fee_cents': fee,
        'after_fees_cents': after_fees,
        'cost_cents': cost,
        'shipping_cents': shipping,
        'earning_cents': earning,
        'buyable': buyable,
    }


def check_order(order, *, session: dict | None = None, retry_round: int | None = None):
    """Run the check for one order and save it. Returns the OrderPurchaseCheck.

    ``retry_round`` is the worker's round (0 = first). When a vendor page was
    refused and rounds are left, the check stays Checking with a note instead of
    being saved as Blocked, and the caller queues the order again. ``None`` (a
    direct call) always saves the result.
    """
    from .models import OrderPurchaseCheck, PurchaseCheckStatus

    result = evaluate_order(order, session=session)
    check, _ = OrderPurchaseCheck.objects.get_or_create(order=order, defaults={'store': order.store})
    if retry_round is not None and _hand_to_laptop(order, check, result):
        return check
    if any(ln.get('options') for ln in result['lines_json']):
        lines = [_settle_items(ln) for ln in result['lines_json']]
        refused = [ln.pop('retryable', False) for ln in lines]
        result = {**summarize_lines(lines), 'retry': result['retry'] or any(refused)}
    buyable = result.pop('buyable')
    retry = result.pop('retry', False)
    if retry and retry_round is not None and retry_round < retry_rounds():
        check.status = PurchaseCheckStatus.CHECKING
        check.reasons = [
            'The vendor site refused the page. Checking again automatically in '
            f'{max(1, retry_delay_sec() // 60)} min (try {retry_round + 2} of {retry_rounds() + 1}).'
        ]
        check.save(update_fields=['status', 'reasons'])
        return check
    for k, v in result.items():
        setattr(check, k, v)
    check.status = PurchaseCheckStatus.BUYABLE if buyable else PurchaseCheckStatus.BLOCKED
    check.checked_at = timezone.now()
    check.save()
    return check


# --------------------------------------------------------------------------- laptop fallback

def laptop_fallback_enabled() -> bool:
    """AUTO_PURCHASE_LAPTOP_FALLBACK (default on): a page the scraper could not read is opened on the order laptop."""
    return (os.environ.get('AUTO_PURCHASE_LAPTOP_FALLBACK') or '1').strip().lower() not in ('0', 'false', 'no', 'off')


def _hand_to_laptop(order, check, result: dict) -> bool:
    """The scraper could not read some lines: have the order laptop open those product pages instead.

    The lines the scraper did read are kept on the check; the check stays Checking until the laptop
    reports (``apply_laptop_readings``), which then decides Buyable or Blocked. Returns True when the
    laptop job was queued (the caller leaves the check alone). Nothing is queued, and the normal retry
    rounds and "Scrape failed" result apply, when the fallback is off, no order laptop is online, or the
    lines cannot be bought by one purchase account.
    """
    from .models import PURCHASE_LOCKED, PurchaseCheckStatus

    lines = result.get('lines_json') or []
    failed = [i for i, ln in enumerate(lines) if ln.get('result') == LINE_SCRAPE_FAILED]
    if not failed or not laptop_fallback_enabled() or check.purchase_status in PURCHASE_LOCKED:
        return False
    from .auto_purchase_jobs import start_product_read

    run = start_product_read(order, lines, failed)
    if run is None:
        return False
    for k, v in result.items():
        if k not in ('buyable', 'retry'):
            setattr(check, k, v)
    n = len(failed)
    check.status = PurchaseCheckStatus.CHECKING
    check.reasons = [
        f"The scraper could not read {n} vendor page{'s' if n != 1 else ''}. "
        'The order laptop is opening them in the purchase account instead.'
    ]
    check.save()
    logger.info('Auto purchase check: order %s handed to the laptop (%s page(s), run %s)', order.id, n, run.id)
    return True


# The bot's words for it (``vendors/product_id.py``): "Amazon opened ASIN B0..., this order needs B0...".
_BOT_OTHER_PRODUCT = re.compile(r'\b(\w+) opened (ASIN|item number) (\w+), this order needs (\w+)')


def apply_laptop_readings(order, check, rows: list, why: str = '') -> None:
    """The laptop opened the pages the scraper could not read: decide the order from what it saw.

    ``rows`` are the bot's result rows for this order (``status`` product_read with ``vendor_price`` and
    ``stock_seen``); a page it could not read keeps the line "Scrape failed" with the reason. No scraping
    happens here: the other lines keep what the scraper read. When the item turns out to be no good and the next typed
    item of the SKU was not read either, the laptop is asked for that one (the check stays Checking).
    """
    from decimal import InvalidOperation

    from .models import PurchaseCheckStatus

    by_sku = {str(r.get('sku') or '').strip().upper(): r for r in rows}
    lines, more = [dict(ln) for ln in check.lines_json or []], []
    for i, ln in enumerate(lines):
        if ln.get('result') != LINE_SCRAPE_FAILED:
            continue
        row = by_sku.get(str(ln.get('sku') or '').strip().upper())
        price = stock = None
        if row is not None and row.get('status') == 'product_read':
            try:  # 0 is a real stock reading: only a blank means "not seen"
                price = Decimal(str(row['vendor_price']).strip()) if str(row.get('vendor_price', '')).strip() else None
            except (InvalidOperation, ValueError):
                price = None
            try:
                stock = int(float(row['stock_seen'])) if str(row.get('stock_seen', '')).strip() else None
            except (TypeError, ValueError):
                stock = None
        if price is not None and price > 0:
            apply_reading(ln, {'price': price, 'inventory': stock, 'source': 'laptop'}, ln.get('auto_buy_vendor') or '')
        else:
            reason = str((row or {}).get('error') or '').strip() or why or 'the order laptop did not report this page'
            other = _BOT_OTHER_PRODUCT.search(reason)
            if other:
                _set_other_product(ln, *other.groups())
            else:
                ln['message'] = f'Scraper and order laptop could not read the page: {reason}'[:300]
        if ln.get('options'):
            done = {**{k: v for k, v in ln.items() if k != 'options'}, 'laptop_tried': True}
            reads = [done if o.get('item_no') == ln.get('item_no') else o for o in ln['options']]
            lines[i] = {**pick_item(reads, wait=_laptop_can_try), 'options': reads}
            if _laptop_can_try(lines[i]):
                more.append(i)
    if more:
        from .auto_purchase_jobs import start_product_read

        if start_product_read(order, lines, more) is not None:
            check.lines_json = lines
            check.status = PurchaseCheckStatus.CHECKING
            check.reasons = ['The first item cannot be bought. The order laptop is opening the alternative.']
            check.save()
            return
    lines = [_settle_items(ln) for ln in lines]
    for ln in lines:
        ln.pop('retryable', None)
    result = summarize_lines(lines)
    buyable = result.pop('buyable')
    for k, v in result.items():
        setattr(check, k, v)
    check.status = PurchaseCheckStatus.BUYABLE if buyable else PurchaseCheckStatus.BLOCKED
    check.checked_at = timezone.now()
    check.save()


# --------------------------------------------------------------------------- queueing

def mark_checking(store, order_ids) -> list:
    """Set the orders' checks to Checking (creating them) and return the ids to check."""
    from .models import PURCHASE_LOCKED, MarketplaceOrder, OrderPurchaseCheck, PurchaseCheckStatus
    from .order_file_import import waiting_for_payment

    now = timezone.now()
    # Orders being bought or already bought keep their check as it was. An order the customer has not paid yet is not
    # checked, so it can never be ready to buy.
    ids = [
        str(i) for i in MarketplaceOrder.objects.filter(store=store, id__in=list(order_ids), is_history=False)
        .exclude(purchase_check__purchase_status__in=PURCHASE_LOCKED)
        .exclude(id__in=waiting_for_payment(store).values('id'))
        .values_list('id', flat=True)
    ]
    existing = set(
        str(i) for i in OrderPurchaseCheck.objects.filter(order_id__in=ids).values_list('order_id', flat=True)
    )
    OrderPurchaseCheck.objects.filter(order_id__in=ids).update(
        status=PurchaseCheckStatus.CHECKING, requested_at=now,
    )
    OrderPurchaseCheck.objects.bulk_create([
        OrderPurchaseCheck(order_id=i, store=store, status=PurchaseCheckStatus.CHECKING, requested_at=now)
        for i in ids if i not in existing
    ])
    return ids


def queue_purchase_checks(store, order_ids) -> dict:
    """Mark the orders Checking and send them to the scrape worker for the store's region."""
    from django.db import transaction

    from .models import OrderPurchaseCheck, PurchaseCheckStatus

    ids = mark_checking(store, order_ids)
    if not ids:
        return {'queued': 0}

    def _send():
        from .tasks import check_auto_purchase_orders

        try:
            check_auto_purchase_orders.apply_async(args=[str(store.id), ids])
        except Exception:
            logger.exception('Could not queue Auto Purchasing check for store %s', store.id)
            OrderPurchaseCheck.objects.filter(order_id__in=ids, status=PurchaseCheckStatus.CHECKING).update(
                status=PurchaseCheckStatus.BLOCKED,
                reasons=['Could not start the check (worker queue unavailable). Click Recheck.'],
            )

    transaction.on_commit(_send)
    return {'queued': len(ids)}


def run_purchase_checks(store_id: str, order_ids, retry_round: int = 0) -> dict:
    """Worker side: check each order in turn with one shared scraper session.

    Orders whose vendor page was refused stay Checking and are queued again
    (see the module notes); ``retry_round`` counts those later rounds.
    """
    from scrapers import close_amazon_session

    from .models import MarketplaceOrder

    orders = list(
        MarketplaceOrder.objects.filter(store_id=store_id, id__in=list(order_ids)).select_related('store')
    )
    session: dict = {}
    if orders and orders[0].store.user_id:
        session['aliexpress_user_id'] = str(orders[0].store.user_id)
    counts = {'checked': 0, 'buyable': 0, 'blocked': 0, 'retry': 0}
    again: list[MarketplaceOrder] = []
    try:
        for order in orders:
            from django.db import close_old_connections

            close_old_connections()
            try:
                check = check_order(order, session=session, retry_round=retry_round)
            except Exception as exc:
                logger.exception('Auto purchase check failed for order %s', order.id)
                _save_failure(order, str(exc))
                counts['blocked'] += 1
                continue
            if check.status == 'checking' and _laptop_read_active(order):
                counts['laptop'] = counts.get('laptop', 0) + 1  # the order laptop reports; no scraper round
                continue
            if check.status == 'checking':
                again.append(order)
                counts['retry'] += 1
                continue
            counts['checked'] += 1
            counts['buyable' if check.status == 'buyable' else 'blocked'] += 1
    finally:
        close_amazon_session(session)
    if again:
        _queue_next_round(store_id, again, retry_round + 1)
    return counts


def _laptop_read_active(order) -> bool:
    from .auto_purchase_jobs import active_product_read

    return active_product_read(order.id) is not None


def _queue_next_round(store_id: str, orders, next_round: int) -> None:
    """Check these orders again after the delay; if that cannot be queued, show them as Blocked."""
    try:
        from .tasks import check_auto_purchase_orders

        check_auto_purchase_orders.apply_async(
            args=[str(store_id), [str(o.id) for o in orders]],
            kwargs={'retry_round': next_round},
            countdown=retry_delay_sec(),
        )
    except Exception:
        logger.exception('Could not queue the next Auto Purchasing check round for store %s', store_id)
        for order in orders:
            _save_failure(order, 'could not queue the next try')


def _save_failure(order, message: str) -> None:
    from .models import OrderPurchaseCheck, PurchaseCheckStatus

    OrderPurchaseCheck.objects.update_or_create(
        order=order,
        defaults={
            'store': order.store,
            'status': PurchaseCheckStatus.BLOCKED,
            'reasons': [f'Check failed: {message[:300]}. Click Recheck.'],
            'checked_at': timezone.now(),
        },
    )


def is_loss_only(check) -> bool:
    """Blocked only because the order loses money: every line is OK, the earning is known and <= 0."""
    reasons = check.reasons or []
    lines = check.lines_json or []
    return (
        check.status == 'blocked' and bool(reasons) and bool(lines)
        and all(str(r).startswith('Loss:') for r in reasons)
        and all(ln.get('result') == LINE_OK for ln in lines)
        and check.earning_cents is not None and check.earning_cents <= 0
    )


def delivery_late(check) -> bool:
    """The bot did not buy because every delivery option at checkout was later than its limit."""
    from .auto_purchase_jobs import BOT_STATUS_LABELS

    # The saved error is read too: a Recheck replaces the lines, not the last purchase's error.
    return any(ln.get('delivery_late') for ln in check.lines_json or []) or (
        check.purchase_status == 'failed' and BOT_STATUS_LABELS['delivery_too_late'] in (check.purchase_error or ''))


def force_reasons(check) -> list[str]:
    """The problems Force process would accept for this order: 'loss', 'late', both, or none (no Force button).

    Other problems cannot be forced: without stock, a vendor URL or a price there is nothing to buy.
    """
    from .models import PURCHASE_LOCKED

    loss = is_loss_only(check)
    if check.purchase_status in PURCHASE_LOCKED or not (loss or check.status == 'buyable'):
        return []
    return (['loss'] if loss else []) + (['late'] if delivery_late(check) else [])


def can_force(check) -> bool:
    return bool(force_reasons(check))


def forced_late(check) -> bool:
    """The order was sent with Force process and a late delivery was accepted."""
    return bool(check.forced_at) and any(ln.get('late_accepted') for ln in check.lines_json or [])


def can_say_item(check, line: dict) -> bool:
    """Add item ID / Add alternative: the user can say which item this SKU is, or which other one to buy.

    For a SKU that is not mapped, and for a US item that is out of stock or that became another product: the check or the
    bot says so. Once items are saved they can always be changed."""
    if line.get('linked') or line.get('result') == LINE_NOT_MAPPED:
        return True
    if line.get('auto_buy_vendor') not in ('amazon', 'ebay'):
        return False
    if line.get('result') in (LINE_OUT_OF_STOCK, LINE_OTHER_PRODUCT):
        return True
    sku = re.escape(str(line.get('sku') or '').strip().upper())
    said = re.search(rf'(?:^|\s){sku}: ([^;]*)', check.purchase_error or '')      # as the bot's result is saved
    return check.purchase_status == 'failed' and bool(said) and (
        said.group(1).startswith('out_of_stock') or bool(_BOT_OTHER_PRODUCT.search(said.group(1))))


def check_payload(check) -> dict | None:
    """What the Orders page shows for an order's check."""
    from .auto_purchase_jobs import may_be_paid
    from .remove_orders import is_bought_before

    if check is None:
        return None
    return {
        'status': check.status,
        'reasons': check.reasons or [],
        'lines': [{**ln, 'can_say_item': can_say_item(check, ln)} for ln in check.lines_json or []],
        'total_sale_cents': check.total_sale_cents,
        'fee_cents': check.fee_cents,
        'after_fees_cents': check.after_fees_cents,
        'cost_cents': check.cost_cents,
        'shipping_cents': check.shipping_cents,
        'earning_cents': check.earning_cents,
        'can_force': can_force(check),
        'force_reasons': force_reasons(check),
        'forced_late': forced_late(check),
        'forced_at': check.forced_at.isoformat() if check.forced_at else None,
        'forced_loss_cents': check.forced_loss_cents,
        'requested_at': check.requested_at.isoformat() if check.requested_at else None,
        'checked_at': check.checked_at.isoformat() if check.checked_at else None,
        'purchase_status': check.purchase_status or '',
        'vendor_order_number': check.vendor_order_number or '',
        'purchase_error': check.purchase_error or '',
        'may_be_paid': may_be_paid(check),  # Process all leaves it out
        'bought_before': is_bought_before(check),
        'purchase_requested_at': check.purchase_requested_at.isoformat() if check.purchase_requested_at else None,
        'purchased_at': check.purchased_at.isoformat() if check.purchased_at else None,
        'purchased_manually': bool(check.purchased_manually),
        'delivery': delivery_summary(check),
        **_order_id_lookup(check),
    }


# The laptop bot prefers delivery within this many days of buying (up to 15); later shows as late.
DELIVERY_PREFERRED_DAYS = 8


def delivery_summary(check) -> dict | None:
    """The delivery the bot picked at checkout: the latest arrival date over the order's lines."""
    lines = [ln for ln in check.lines_json or [] if ln.get('delivery_date')]
    extra = sum(int(ln.get('checkout_extra_cents') or 0) for ln in check.lines_json or [])
    if not lines:
        return {'checkout_extra_cents': extra} if extra else None
    last = max(lines, key=lambda ln: ln['delivery_date'])
    fees = [ln.get('delivery_fee_cents') for ln in lines if ln.get('delivery_fee_cents') is not None]
    days = last.get('delivery_days')
    return {
        'date': last['delivery_date'],
        'days': days,
        'text': last.get('delivery_text') or '',
        'fee_cents': sum(fees) if fees else None,
        'checkout_extra_cents': extra or None,
        'late': days is not None and days > DELIVERY_PREFERRED_DAYS,
    }


def _order_id_lookup(check) -> dict:
    """Recheck order ID button: shown for a processed order without a vendor order number."""
    from .auto_purchase_jobs import active_lookup, needs_order_number

    can = needs_order_number(check)
    lookup = active_lookup(check.order_id) if can else None
    return {'can_recheck_order_id': can,
            'order_id_lookup_pending': lookup is not None,
            'attention': _attention(check, lookup)}


def _attention(check, lookup) -> str:
    """What the bot is waiting for on the laptop (sign-in, captcha) while it buys or looks up this order."""
    from stores.models import AutoOrderRun

    run = lookup
    if run is None and check.purchase_status in ('queued', 'purchasing') and check.purchase_run_id:
        run = AutoOrderRun.objects.filter(id=check.purchase_run_id).only('status', 'attention').first()
    return (run.attention or '') if run is not None and run.status == 'running' else ''
