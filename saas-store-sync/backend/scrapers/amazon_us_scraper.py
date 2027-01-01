"""
Amazon US product scraper.

Primary method: requests + BeautifulSoup (fast, no browser needed).
Fallback: Selenium headless Chrome (for pages that require JS rendering).

Architecture:
  AmazonParser   — stateless HTML→data extraction (price, stock, title)
  AmazonHTTP     — requests-based fetch with USD cookie, retry, block detection
  AmazonDriver   — creates & manages a stealth Chrome instance (fallback only)
  AmazonScraper  — Selenium orchestrator (fallback only)

Public API (consumed by scrapers/__init__.py):
  scrape_amazon_us(vendor_url, region, session) -> {"price": float|None, "stock": int|None, "title": str|None}
  close_amazon_us_session(session)
"""
import os
import re
import json
import time
import random
import logging
from datetime import date, datetime
from typing import Dict, Any, List, Optional
from urllib.parse import unquote, urlsplit
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup
from curl_cffi import requests as curl_requests
from curl_cffi.requests import exceptions as curl_errors

from .stop_signal import raise_if_scrape_stopped
from .core import (
    ScrapeResult, detect_block, is_amazon_captcha_page, is_amazon_dog_page, is_amazon_shopping_prompt,
    save_debug_html, random_delay, backoff_delay, parse_price_text, classify_failure, should_retry_failure,
    USER_AGENTS, logger as _parent_logger,
)
from .amazon_us_rules import AmazonUSBusinessRules
from . import amazon_us_breaker
from . import amazon_us_diagnostics

logger = logging.getLogger("scrapers.amazon_us")

RETRY_LIMIT = 3
AMAZON_ZIP = "10001"
MAX_DELIVERY_DAYS = 7
_US_EASTERN = ZoneInfo("America/New_York")

_MONTH_NAME_TO_NUM = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}

_MAP_PRICE_PHRASES = (
    "see price in cart",
    "see price at checkout",
    "see price in checkout",
)

_BUYBOX_ROOT_SELECTORS = (
    "#buybox",
    "#desktop_buybox",
    "#apex_desktop",
    "#corePrice_feature_div",
    "#corePriceDisplay_desktop_feature_div",
)

_RELATED_WIDGET_ID_MARKERS = (
    "similarities",
    "purchase-sims",
    "sp_detail",
    "anoncarousel",
    "desktop-dp-tts",
    "p13n",
    "productsrelated",
    "fbt",
    "bundle",
)

_BUYBOX_FORM_SELECTORS = (
    "form#addToCart",
    "form[action*='handle-buy-box']",
)

_NO_FEATURED_OFFER_PHRASE_RE = re.compile(r"no featured offers available", re.I)
# #availability wording for a product nobody can buy right now (checked only with no price and no buy button).
_UNAVAILABLE_PHRASES = ("currently unavailable", "out of stock", "sold out")

_ADD_TO_CART_SELECTORS = (
    "#add-to-cart-button",
    "input#add-to-cart-button",
    "input[name='submit.add-to-cart']",
    "#buy-now-button",
    "input#buy-now-button",
)

_SEE_ALL_BUYING_OPTIONS_SELECTORS = (
    "#buybox-see-all-buying-options",
    "#buybox-see-all-buying-options-announce",
    "span#buybox-see-all-buying-options",
    "a#buybox-see-all-buying-options-announce",
)

_EMPTY_OFFSCREEN_VALUES = {"", "null", "none", "n/a"}
_ALWAYS_FOREIGN_CURRENCY_PREFIXES = (
    "PKR", "INR", "AED", "EUR", "GBP", "CAD", "JPY", "CNY", "₹", "€", "£", "¥",
)

_PRIMARY_DELIVERY_DATE_SELECTORS = (
    "#mir-layout-DELIVERY_BLOCK-slot-PRIMARY_DELIVERY_MESSAGE_LARGE span.a-text-bold",
    "#deliveryBlockMessage span.a-text-bold",
    "#mir-layout-DELIVERY_BLOCK span.a-text-bold",
)

# Attribute / text values Amazon uses when the primary promise is free.
_FREE_DELIVERY_PRICE_VALUES = {
    "",
    "free",
    "0",
    "$0",
    "$0.00",
    "usd0",
    "usd0.00",
    "usd 0",
    "usd 0.00",
}
_PAID_DELIVERY_TEXT_RE = re.compile(r"\$(\d[\d,.]*)\s+delivery\b", re.IGNORECASE)
_FREE_DELIVERY_TEXT_RE = re.compile(r"\bfree\s+delivery\b", re.IGNORECASE)

_DATE_WITH_WEEKDAY_RE = re.compile(
    r"(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday),?\s+"
    r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+"
    r"(\d{1,2})(?:,?\s+(\d{4}))?",
    re.IGNORECASE,
)
_DATE_MONTH_DAY_RE = re.compile(
    r"(january|february|march|april|may|june|july|august|september|october|november|december)\s+"
    r"(\d{1,2})(?:,?\s+(\d{4}))?",
    re.IGNORECASE,
)


def _today_us_eastern() -> date:
    return datetime.now(_US_EASTERN).date()


def _parse_delivery_days_from_text(text: str, today: date) -> Optional[int]:
    """Return calendar days from ``today`` until the Amazon delivery date in ``text``."""
    if not text:
        return None
    normalized = " ".join(str(text).split()).lower()
    if not normalized:
        return None

    if "today" in normalized:
        return 0
    if "tomorrow" in normalized:
        return 1

    match = _DATE_WITH_WEEKDAY_RE.search(normalized) or _DATE_MONTH_DAY_RE.search(normalized)
    if not match:
        return None

    month = _MONTH_NAME_TO_NUM.get(match.group(1).lower())
    if not month:
        return None
    try:
        day = int(match.group(2))
    except (TypeError, ValueError):
        return None

    year = today.year
    if match.lastindex and match.lastindex >= 3 and match.group(3):
        try:
            year = int(match.group(3))
        except (TypeError, ValueError):
            year = today.year

    try:
        delivery = date(year, month, day)
    except ValueError:
        return None

    if delivery < today and year == today.year:
        try:
            delivery = date(today.year + 1, month, day)
        except ValueError:
            return None

    return (delivery - today).days


# ═══════════════════════════════════════════════════════════════════════════
# HTML parser — stateless extraction from BeautifulSoup / raw HTML
# ═══════════════════════════════════════════════════════════════════════════

class AmazonParser:
    """Extract price, stock, and other data from an Amazon product page."""

    PRICE_SELECTORS = [
        "div.a-section.aok-hidden.twister-plus-buying-options-price-data",  # hidden JSON blob
        "#corePrice_feature_div span.a-offscreen",
        "#corePrice_feature_div .a-price",
        ".apex-pricetopay-value span.a-offscreen",
        ".apex-pricetopay-value",
        "span.priceToPay span.a-offscreen",
        "span.priceToPay",
        ".apexPriceToPay span.a-offscreen",
        ".apexPriceToPay",
        "span.a-price span.a-offscreen",
        "#priceblock_ourprice",
        "#priceblock_dealprice",
        "#priceblock_saleprice",
        "#corePriceDisplay_desktop_feature_div .a-price",
        "#corePriceDisplay_desktop_feature_div .a-offscreen",
        "span.a-price",
        "span.a-price-whole",
    ]

    # Full-page fallback must not use bare ``span.a-price`` / ``a-price-whole`` —
    # those match related-item carousels ($100.89 stored as 10089).
    SAFE_PAGE_PRICE_SELECTORS = [
        "#corePrice_feature_div span.a-offscreen",
        "#corePrice_feature_div .a-price",
        ".apex-pricetopay-value span.a-offscreen",
        ".apex-pricetopay-value",
        "span.priceToPay span.a-offscreen",
        "span.priceToPay",
        ".apexPriceToPay span.a-offscreen",
        ".apexPriceToPay",
        "#priceblock_ourprice",
        "#priceblock_dealprice",
        "#priceblock_saleprice",
        "#corePriceDisplay_desktop_feature_div .a-price",
        "#corePriceDisplay_desktop_feature_div .a-offscreen",
    ]

    PRICE_JSON_PATTERNS = [
        r'"priceAmount":\s*([\d.]+)',
        r'"displayAmount"\s*:\s*"\$?([\d,.]+)"',
        r'"lowPrice"\s*:\s*"([\d.]+)"',
        r'"currentPrice"\s*:\s*{\s*"value"\s*:\s*"([\d.]+)"',
    ]

    # Too broad for a full PDP (recs / widgets). Only used inside a buy-box root.
    PRICE_JSON_GENERIC_PATTERNS = [
        r'"price"\s*:\s*"([\d.]+)"',
    ]

    AVAILABILITY_SELECTORS = [
        "#availability span",
        "span.a-color-price.a-text-bold",
        "div.a-spacing-base.a-spacing-top-micro",
        "#availability",
    ]

    TITLE_SELECTORS = [
        "#productTitle",
        "span#productTitle",
        "#title",
        "h1.a-size-large.product-title-word-break",
        "h1 span#productTitle",
    ]

    LIST_PRICE_SELECTORS = [
        "#corePriceDisplay_desktop_feature_div .basisPrice .a-offscreen",
        "#corePrice_feature_div .a-text-price .a-offscreen",
        ".apex-basis-price-value .a-offscreen",
        "span.a-price.a-text-price[data-a-strike='true'] .a-offscreen",
    ]

    @classmethod
    def _buybox_roots(cls, soup: BeautifulSoup):
        roots = []
        seen = set()
        for sel in _BUYBOX_ROOT_SELECTORS:
            el = soup.select_one(sel)
            if el is None:
                continue
            marker = id(el)
            if marker in seen:
                continue
            seen.add(marker)
            roots.append(el)
        return roots

    @classmethod
    def _buybox_root(cls, soup: BeautifulSoup):
        roots = cls._buybox_roots(soup)
        return roots[0] if roots else None

    @classmethod
    def has_visible_add_to_cart(cls, soup: BeautifulSoup) -> bool:
        """True when the featured offer can be added to cart (not a hidden leftover form)."""
        if soup is None:
            return False
        for sel in _ADD_TO_CART_SELECTORS:
            el = soup.select_one(sel)
            if el is not None and not _amazon_node_hidden(el):
                return True
        return False

    @classmethod
    def has_no_featured_offer(cls, soup: BeautifulSoup) -> bool:
        """True for PDPs with no buy box (See All Buying Options / Add to List only)."""
        if soup is None:
            return False

        for text_node in soup.find_all(string=_NO_FEATURED_OFFER_PHRASE_RE):
            parent = getattr(text_node, "parent", None)
            name = getattr(parent, "name", None)
            if name in ("script", "style", "noscript"):
                continue
            if parent is not None and _amazon_node_hidden(parent):
                continue
            return True

        unq = soup.select_one("#unqualifiedBuyBox")
        if unq is not None and not _amazon_node_hidden(unq) and not cls.has_visible_add_to_cart(soup):
            return True

        for sel in _SEE_ALL_BUYING_OPTIONS_SELECTORS:
            el = soup.select_one(sel)
            if el is not None and not _amazon_node_hidden(el) and not cls.has_visible_add_to_cart(soup):
                return True
        return False

    @classmethod
    def oos_without_offer_result(cls, soup: BeautifulSoup):
        """Successful scrape: no featured offer, so stock 0 and no leftover 3P price."""
        if not cls.has_no_featured_offer(soup):
            return None
        return ScrapeResult.ok(price=None, stock=0, title=cls.extract_title(soup))

    @classmethod
    def unavailable_without_price_result(cls, soup: BeautifulSoup):
        """Successful scrape: "Currently unavailable" with no price and no buy button, so stock 0.

        Before, this page was "no price" and went to Chrome, which read the same
        page for 1-2 minutes and ended at stock 0 anyway. Seen 2026-12-22: 184 of
        188 Chrome runs in 30 minutes started from "no price".
        """
        el = soup.select_one("#availability") if soup is not None else None
        if el is None or _amazon_node_hidden(el) or cls.has_visible_add_to_cart(soup):
            return None
        text = " ".join(el.get_text(" ", strip=True).split()).lower()
        if not any(phrase in text for phrase in _UNAVAILABLE_PHRASES):
            return None
        return ScrapeResult.ok(price=None, stock=0, title=cls.extract_title(soup))

    @classmethod
    def is_map_price_page(cls, soup: BeautifulSoup, page_html: str = "") -> bool:
        """True when Amazon hides the advertised price (MAP / see-price-in-cart)."""
        if page_html:
            low_html = page_html.lower()
            if any(phrase in low_html for phrase in _MAP_PRICE_PHRASES):
                return True
        buybox = cls._buybox_root(soup)
        if buybox:
            low_box = buybox.get_text(" ", strip=True).lower()
            if any(phrase in low_box for phrase in _MAP_PRICE_PHRASES):
                return True
        return False

    @classmethod
    def extract_buybox_form_price(cls, soup: BeautifulSoup) -> Optional[float]:
        """Read MAP / buy-box price from hidden add-to-cart form fields.

        Ignores page-wide "frequently bought together" add-to-cart forms.
        """
        forms = []
        for sel in _BUYBOX_FORM_SELECTORS:
            forms.extend(soup.select(sel))
        if not forms:
            for buybox in cls._buybox_roots(soup):
                forms.extend(buybox.select("form"))

        seen = set()
        for form in forms:
            form_id = id(form)
            if form_id in seen:
                continue
            seen.add(form_id)

            amount_inp = form.select_one('input[name="items[0.base][customerVisiblePrice][amount]"]')
            if amount_inp and amount_inp.get("value"):
                p = parse_price_text(amount_inp["value"])
                if p:
                    return p

            display_inp = form.select_one('input[name="items[0.base][customerVisiblePrice][displayString]"]')
            if display_inp and display_inp.get("value"):
                p = parse_price_text(display_inp["value"])
                if p:
                    return p

        for buybox in cls._buybox_roots(soup):
            box_html = str(buybox)
            m = re.search(
                r'customerVisiblePrice\]\[amount\]"[^>]*value="([\d.]+)"',
                box_html,
                re.IGNORECASE,
            )
            if m:
                p = parse_price_text(m.group(1))
                if p:
                    return p
        return None

    @classmethod
    def _extract_price_from_scope(
        cls,
        scope,
        page_html: str = "",
        *,
        allow_regex: bool = True,
        allow_aud: bool = False,
        allow_generic_json: bool = False,
        selectors=None,
    ) -> Optional[float]:
        if scope is None:
            return None

        json_div = scope.select_one("div.a-section.aok-hidden.twister-plus-buying-options-price-data")
        if json_div:
            try:
                data = json.loads(json_div.get_text(strip=True))
                group = data.get("desktop_buybox_group_1", [{}])[0]
                for key in ("priceAmount", "displayPrice"):
                    val = group.get(key)
                    if val is None:
                        continue
                    if isinstance(val, (int, float)):
                        if 0.01 <= float(val) < 999_999:
                            return float(val)
                    text = str(val)
                    if any(p in text.lower() for p in _MAP_PRICE_PHRASES):
                        continue
                    if _currency_rejected(text, allow_aud=allow_aud):
                        continue
                    p = parse_price_text(text)
                    if p:
                        return p
            except (json.JSONDecodeError, KeyError, IndexError, TypeError, ValueError, AttributeError):
                pass

        for sel in selectors or cls.PRICE_SELECTORS[1:]:
            for elem in scope.select(sel):
                if _is_strikethrough_price(elem) or _is_related_widget(elem):
                    continue
                p = _price_from_amazon_node(elem, allow_aud=allow_aud)
                if p:
                    return p

        if allow_regex:
            scoped_html = str(scope)
            patterns = list(cls.PRICE_JSON_PATTERNS)
            if allow_generic_json:
                patterns.extend(cls.PRICE_JSON_GENERIC_PATTERNS)
            for pat in patterns:
                m = re.search(pat, scoped_html)
                if m:
                    p = parse_price_text(m.group(1))
                    if p:
                        return p
        return None

    @classmethod
    def extract_title(cls, soup: BeautifulSoup) -> Optional[str]:
        for sel in cls.TITLE_SELECTORS:
            el = soup.select_one(sel)
            if el:
                t = el.get_text(separator=" ", strip=True)
                if t and len(t) > 2:
                    return t[:500]
        return None

    @classmethod
    def extract_price(
        cls,
        soup: BeautifulSoup,
        page_html: str = "",
        *,
        market: str = "US",
    ) -> Optional[float]:
        """Try buybox-scoped selectors; MAP pages use hidden customerVisiblePrice fields.

        ``market="AU"`` accepts AUD / A$ offscreen text. US still skips those so a
        mis-geolocated AU page is not stored as a USD price.
        """
        if cls.has_no_featured_offer(soup):
            return None

        form_price = cls.extract_buybox_form_price(soup)
        if form_price is not None:
            return form_price

        is_map = cls.is_map_price_page(soup, page_html)
        if is_map:
            return None

        allow_aud = str(market or "").upper() in ("AU", "AUD", "AMAZONAU")
        for buybox in cls._buybox_roots(soup):
            price = cls._extract_price_from_scope(
                buybox,
                page_html,
                allow_regex=True,
                allow_aud=allow_aud,
                allow_generic_json=True,
            )
            if price is not None:
                return price

        return cls._extract_price_from_scope(
            soup,
            page_html,
            allow_regex=True,
            allow_aud=allow_aud,
            allow_generic_json=False,
            selectors=cls.SAFE_PAGE_PRICE_SELECTORS,
        )

    @classmethod
    def extract_delivery_days(cls, soup: BeautifulSoup, *, today: Optional[date] = None) -> Optional[int]:
        """Days until primary delivery date (US Eastern calendar days)."""
        today = today or _today_us_eastern()
        days_found = []
        for sel in _PRIMARY_DELIVERY_DATE_SELECTORS:
            for elem in soup.select(sel):
                text = elem.get_text(" ", strip=True)
                days = _parse_delivery_days_from_text(text, today)
                if days is not None:
                    days_found.append(days)
            if days_found:
                break
        if not days_found:
            return None
        return min(days_found)

    @classmethod
    def _delivery_price_in_scope(cls, scope) -> Optional[float]:
        """Shipping in one delivery block. 0 is free, None means this block has no promise."""
        if scope is None:
            return None
        for el in scope.select("[data-csa-c-delivery-price]"):
            if _inside_secondary_delivery(el):
                continue
            raw = el.get("data-csa-c-delivery-price") or ""
            token = " ".join(raw.strip().lower().split())
            compact = token.replace(" ", "")
            if (
                token in _FREE_DELIVERY_PRICE_VALUES
                or compact in _FREE_DELIVERY_PRICE_VALUES
                or token.startswith("free")
            ):
                return 0.0
            amount = parse_price_text(raw)
            if amount is not None:
                return amount
            # An unreadable value is not proof of free shipping: fall through to
            # the visible "$X delivery" text below. (It used to return 0.0 here.)
            break

        text = scope.get_text(" ", strip=True)
        match = _PAID_DELIVERY_TEXT_RE.search(text)
        if match:
            amount = parse_price_text(match.group(1))
            if amount is not None:
                return amount
        if _FREE_DELIVERY_TEXT_RE.search(text):
            return 0.0
        return None

    @classmethod
    def extract_delivery_price(cls, soup: BeautifulSoup) -> float:
        """Paid shipping on the primary delivery promise. Free or missing is 0.

        Slot ids vary (LARGE / MEDIUM / SMALL). The stable signal is
        ``data-csa-c-delivery-price`` on the primary promise, then the visible
        ``$X delivery`` text. Faster secondary upgrades are ignored.
        """
        if soup is None:
            return 0.0

        primary = []
        seen = set()
        for el in soup.select('[id*="PRIMARY_DELIVERY_MESSAGE"]'):
            marker = id(el)
            if marker in seen:
                continue
            seen.add(marker)
            primary.append(el)

        scopes = primary
        if not scopes:
            for sel in ("#deliveryBlockMessage", "#mir-layout-DELIVERY_BLOCK"):
                el = soup.select_one(sel)
                if el is not None:
                    scopes.append(el)
                    break

        for scope in scopes:
            amount = cls._delivery_price_in_scope(scope)
            if amount is not None:
                return amount
        return 0.0

    @classmethod
    def apply_delivery_shipping(cls, soup: BeautifulSoup, price: Optional[float]) -> Optional[float]:
        """Catalog vendor price: item price plus primary paid shipping."""
        if price is None:
            return None
        shipping = cls.extract_delivery_price(soup)
        if not shipping:
            return float(price)
        return round(float(price) + float(shipping), 2)

    @classmethod
    def _availability_stock(cls, soup: BeautifulSoup) -> Optional[int]:
        """Derive stock from availability text only (before delivery-day gate)."""
        if cls.has_no_featured_offer(soup):
            return 0

        texts = []
        for sel in cls.AVAILABILITY_SELECTORS:
            elem = soup.select_one(sel)
            if elem:
                texts.append(elem.get_text(strip=True).lower())

        combined = " ".join(texts)

        if any(
            kw in combined
            for kw in (
                "unavailable",
                "out of stock",
                "sold out",
                "not available",
                "no featured offers",
            )
        ):
            return 0

        m = re.search(r"only\s+(\d+)\s+left", combined)
        if m:
            return int(m.group(1))

        m = re.search(r"(\d+)\s+left", combined)
        if m:
            return int(m.group(1))

        if "in stock" in combined:
            return 99

        return None

    @classmethod
    def extract_stock(cls, soup: BeautifulSoup, *, today: Optional[date] = None) -> Optional[int]:
        """Derive stock from availability; zero when primary delivery is more than 7 days out."""
        stock = cls._availability_stock(soup)
        if stock is None or stock <= 0:
            return stock

        delivery_days = cls.extract_delivery_days(soup, today=today)
        if delivery_days is not None and delivery_days > MAX_DELIVERY_DAYS:
            logger.info(
                "Amazon US stock zeroed: delivery in %s days (> %s)",
                delivery_days,
                MAX_DELIVERY_DAYS,
            )
            return 0

        return stock

    @classmethod
    def is_valid_product_page(cls, soup: BeautifulSoup) -> bool:
        return bool(
            soup.select_one("#productTitle")
            or soup.select_one("#title")
            or soup.select_one("span#productTitle")
        )

    @classmethod
    def parse_full(cls, soup: BeautifulSoup, url: str, page_html: str = "") -> Dict[str, Any]:
        main_price_raw = "N/A"
        price = cls.extract_price(soup, page_html)
        if price is not None:
            main_price_raw = str(price)

        inv_el = soup.select_one("#availability span")
        inventory_text = inv_el.get_text(strip=True) if inv_el else "N/A"

        cu_el = soup.select_one("span.a-color-price.a-text-bold")
        cu_text = cu_el.get_text(strip=True) if cu_el else ""

        handling_el = soup.find(string=re.compile(r"Usually (?:ships|dispatched) within", re.IGNORECASE))
        handling_time = handling_el.strip() if handling_el else ""

        title = cls.extract_title(soup)

        return {
            "URL": url,
            "Title": title or "",
            "Main Price": main_price_raw,
            "Inventory": inventory_text,
            "Currently Unavailable": cu_text,
            "Handling Time": handling_time,
            "Scrape Time": datetime.now().strftime("%m-%d-%Y / %I:%M %p"),
        }

    # ── extra fields ("large amount of data") ───────────────────────────────

    @classmethod
    def extract_details(cls, soup: BeautifulSoup, page_html: str = "", url: str = "") -> Dict[str, Any]:
        """Everything useful on the page besides price/stock/title. Each field is best-effort."""

        def text(sel: str) -> Optional[str]:
            el = soup.select_one(sel)
            if el is None:
                return None
            t = " ".join(el.get_text(" ", strip=True).split())
            return t or None

        d: Dict[str, Any] = {"asin": _extract_asin(url, soup)}

        brand = text("#bylineInfo")
        if brand:
            brand = re.sub(r"^(visit the\s+|brand:\s*)", "", brand, flags=re.I)
            brand = re.sub(r"\s+store$", "", brand, flags=re.I).strip() or None
        d["brand"] = brand

        rating_txt = None
        pop = soup.select_one("#acrPopover")
        if pop is not None and pop.get("title"):
            rating_txt = pop["title"]
        rating_txt = rating_txt or text("#averageCustomerReviews .a-icon-alt") or text(
            "span[data-hook=rating-out-of-text]")
        m = re.search(r"([\d.]+)\s+out of", rating_txt or "")
        d["rating"] = float(m.group(1)) if m else None

        m = re.search(r"([\d,]+)", text("#acrCustomerReviewText") or "")
        d["reviews_count"] = int(m.group(1).replace(",", "")) if m else None

        list_price = None
        for sel in cls.LIST_PRICE_SELECTORS:
            el = soup.select_one(sel)
            if el is not None:
                list_price = parse_price_text(el.get_text(strip=True))
                if list_price:
                    break
        d["list_price"] = list_price

        d["availability"] = text("#availability")
        d["sold_by"] = (
            text("#merchantInfoFeature_feature_div .offer-display-feature-text-message")
            or text("#sellerProfileTriggerId")
        )
        d["ships_from"] = text("#fulfillerInfoFeature_feature_div .offer-display-feature-text-message")
        d["delivery_days"] = cls.extract_delivery_days(soup)
        d["shipping"] = cls.extract_delivery_price(soup)
        d["is_map_price"] = cls.is_map_price_page(soup, page_html)
        d["has_buy_box"] = not cls.has_no_featured_offer(soup)
        d["coupon"] = text("#couponBadgeRegularVpc") or text("#promoPriceBlockMessage_feature_div .couponLabelText")
        d["images"] = _extract_images(soup, page_html)
        d["bullets"] = [
            " ".join(li.get_text(" ", strip=True).split())
            for li in soup.select("#feature-bullets li span.a-list-item, #featurebullets_feature_div li span.a-list-item")
            if li.get_text(strip=True)
        ][:10]
        d["categories"] = [
            a.get_text(strip=True)
            for a in soup.select("#wayfinding-breadcrumbs_feature_div ul li a")
            if a.get_text(strip=True)
        ]
        d["best_sellers_rank"] = _extract_bsr(soup)
        d["page_location"] = text("#glow-ingress-line2")
        return d


def _extract_images(soup: BeautifulSoup, page_html: str) -> List[str]:
    """Hi-res gallery from the colorImages JSON, else the main image."""
    images: List[str] = []
    idx = page_html.find("'colorImages'") if page_html else -1
    if idx != -1:
        start = page_html.find("[", idx)
        if start != -1:
            try:
                arr, _ = json.JSONDecoder().raw_decode(page_html[start:start + 300_000])
                images = [x.get("hiRes") or x.get("large") for x in arr if isinstance(x, dict)]
                images = [u for u in images if u]
            except ValueError:
                images = []
    if images:
        return images[:20]

    img = soup.select_one("#landingImage, #imgBlkFront")
    if img is not None:
        dyn = img.get("data-a-dynamic-image")
        if dyn:
            try:
                return list(json.loads(dyn).keys())[:20]
            except ValueError:
                pass
        for attr in ("data-old-hires", "src"):
            if img.get(attr):
                return [img[attr]]
    return []


def _extract_bsr(soup: BeautifulSoup) -> List[Dict[str, Any]]:
    """[{"rank": 1234, "category": "Kitchen & Dining"}, ...]"""
    out: List[Dict[str, Any]] = []
    for node in soup.find_all(string=re.compile(r"Best Sellers Rank", re.I)):
        container = node.find_parent(["tr", "li"]) or node.parent
        if container is None:
            continue
        txt = " ".join(container.get_text(" ", strip=True).split())
        for rank, cat in re.findall(r"#([\d,]+)\s+in\s+([^#(]+)", txt):
            out.append({"rank": int(rank.replace(",", "")), "category": cat.strip()})
        if out:
            break
    return out


def _extract_asin(url: str, soup: BeautifulSoup = None) -> Optional[str]:
    m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", url or "", re.IGNORECASE)
    if m:
        return m.group(1).upper()
    if soup is not None:
        for sel in ('input#ASIN', 'input[name="ASIN"]'):
            el = soup.select_one(sel)
            if el and el.get("value"):
                return str(el["value"]).upper()
    return None


def _extract_asin(url: str, soup: BeautifulSoup = None) -> Optional[str]:
    m = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", url or "", re.IGNORECASE)
    if m:
        return m.group(1).upper()
    if soup is not None:
        for sel in ('input#ASIN', 'input[name="ASIN"]'):
            el = soup.select_one(sel)
            if el and el.get("value"):
                return str(el["value"]).upper()
    return None


_ASIN = r"(?:B[0-9A-Z]{9}|[0-9]{9}[0-9X])"


def page_asin(soup: BeautifulSoup, landed_url: str = "") -> str:
    """The ASIN of the product the page shows, '' when it does not say. Amazon can open another product than the link asks
    for. Read in the same places as the Order bot (``vendors/product_id.py``): what the buy box buys, else the page's details."""
    def whole(value) -> str:
        value = str(value or "").strip().upper()
        return value if re.fullmatch(_ASIN, value) else ""

    for sel in ("#addToCart input[name='ASIN']", "#addToCart input#ASIN", "#addToCart input[name$='[asin]']", "input#ASIN"):
        for el in soup.select(sel):
            if whole(el.get("value")):
                return whole(el.get("value"))
    for el in soup.select("th, span.a-text-bold, td.a-span3, span.a-color-secondary"):
        if re.sub(r"[^a-z0-9-]", "", el.get_text().lower()) not in ("asin", "isbn-10"):
            continue
        for near in (el.find_next_sibling(), el.parent):
            found = re.search(rf"\b{_ASIN}\b", near.get_text(" ").upper()) if near is not None else None
            if found:
                return found.group(0)
    for sel, key in (("#averageCustomerReviews[data-asin]", "data-asin"), ("#cerberus-data-metrics[data-asin]", "data-asin"),
                     ("#title_feature_div[data-csa-c-asin]", "data-csa-c-asin"), ("#centerCol [data-csa-c-asin]", "data-csa-c-asin")):
        for el in soup.select(sel):
            if whole(el.get(key)):
                return whole(el.get(key))
    for script in soup.find_all("script"):
        found = re.search(r"""["']?currentAsin["']?\s*:\s*["']([A-Z0-9]{10})["']""", script.string or "")
        if found and whole(found.group(1)):
            return whole(found.group(1))
    return _extract_asin(landed_url) or ""


def _with_page_asin(result: ScrapeResult, soup: BeautifulSoup, landed_url: str = "") -> ScrapeResult:
    try:
        found = page_asin(soup, landed_url)
    except Exception as exc:  # an extra field must never fail a price scrape
        logger.debug("Amazon US page ASIN not read: %s", exc)
        return result
    if found:
        result.metadata["page_asin"] = found
    return result


def _landed(driver) -> str:
    try:
        return str(driver.current_url or "")
    except Exception:
        return ""


def _inside_secondary_delivery(elem) -> bool:
    """True when the node sits in a faster/secondary delivery slot, not the primary promise."""
    cur = elem
    for _ in range(14):
        if cur is None or not getattr(cur, "get", None):
            break
        eid = (cur.get("id") or "").upper()
        if "SECONDARY_DELIVERY" in eid:
            return True
        cur = getattr(cur, "parent", None)
    return False


def _amazon_node_hidden(elem) -> bool:
    """True when Amazon hides the node with aok-hidden / display:none."""
    cur = elem
    for _ in range(14):
        if cur is None or not getattr(cur, "get", None):
            break
        classes = " ".join(_css_classes(cur)).lower()
        if "aok-hidden" in classes:
            return True
        style = (cur.get("style") or "").lower().replace(" ", "")
        if "display:none" in style or "visibility:hidden" in style:
            return True
        hidden_attr = cur.get("hidden")
        if hidden_attr is not None and hidden_attr is not False:
            return True
        cur = getattr(cur, "parent", None)
    return False


def _css_classes(elem) -> tuple:
    if elem is None:
        return ()
    raw = elem.get("class")
    if not raw:
        return ()
    if isinstance(raw, str):
        return tuple(raw.split())
    return tuple(raw)


def _currency_rejected(price_text: str, *, allow_aud: bool = False) -> bool:
    """True when offscreen / JSON price text is a foreign currency we should skip."""
    if not price_text:
        return False
    stripped = price_text.strip()
    upper = stripped.upper()
    if upper.startswith("A$") or upper.startswith("AU$") or upper.startswith("AUD"):
        return not allow_aud
    for pfx in _ALWAYS_FOREIGN_CURRENCY_PREFIXES:
        if upper.startswith(pfx):
            return True
    return False


def _is_non_usd(price_text: str) -> bool:
    """Detect non-USD currency prefixes so we can skip mis-geolocated prices."""
    return _currency_rejected(price_text, allow_aud=False)


def _is_strikethrough_price(elem) -> bool:
    cur = elem
    for _ in range(6):
        if cur is None or not getattr(cur, "get", None):
            break
        classes = _css_classes(cur)
        if "a-text-price" in classes or "basisPrice" in classes or "apex-basis-price-value" in classes:
            return True
        cur = getattr(cur, "parent", None)
    return False


def _is_related_widget(elem) -> bool:
    """True for recommendation / carousel prices, not the featured buy box."""
    cur = elem
    for _ in range(14):
        if cur is None or not getattr(cur, "get", None):
            break
        eid = (cur.get("id") or "").lower()
        if any(marker in eid for marker in _RELATED_WIDGET_ID_MARKERS):
            return True
        classes = " ".join(_css_classes(cur)).lower()
        if "p13n" in classes or "carousel" in classes or "_fbt_" in classes:
            return True
        cur = getattr(cur, "parent", None)
    return False


def _offscreen_text_usable(text: str) -> bool:
    t = (text or "").strip()
    if not t or t.lower() in _EMPTY_OFFSCREEN_VALUES:
        return False
    if any(p in t.lower() for p in _MAP_PRICE_PHRASES):
        return False
    return True


def _closest_a_price(elem):
    cur = elem
    while cur is not None:
        if "a-price" in _css_classes(cur):
            return cur
        cur = getattr(cur, "parent", None)
    return None


def _whole_dollar_digits(whole_el) -> str:
    """Integer dollars from ``a-price-whole``, never concatenated cents."""
    if whole_el is None:
        return ""
    parts = []
    for child in whole_el.children:
        name = getattr(child, "name", None)
        if name is None:
            parts.append(str(child))
            continue
        classes = _css_classes(child)
        if "a-price-decimal" in classes or "a-price-fraction" in classes:
            continue
        parts.append(child.get_text() if hasattr(child, "get_text") else "")
    raw = "".join(parts).replace(",", "").strip()
    match = re.search(r"(\d+)", raw)
    return match.group(1) if match else ""


def _price_from_amazon_node(elem, *, allow_aud: bool = False) -> Optional[float]:
    """Parse one Amazon price node without turning $13.99 into 1399."""
    if elem is None:
        return None

    classes = _css_classes(elem)
    price_el = elem if "a-price" in classes else _closest_a_price(elem)

    if "a-offscreen" in classes:
        text = elem.get_text(strip=True)
        if _offscreen_text_usable(text):
            if _currency_rejected(text, allow_aud=allow_aud):
                return None
            return parse_price_text(text)
        price_el = price_el or _closest_a_price(elem.parent if elem.parent else elem)

    search_root = price_el or elem
    off = None
    if search_root is not None:
        off = search_root.find("span", class_="a-offscreen", recursive=False)
        if off is None:
            off = search_root.select_one("span.a-offscreen")
    if off is not None:
        text = off.get_text(strip=True)
        if _offscreen_text_usable(text):
            if _currency_rejected(text, allow_aud=allow_aud):
                return None
            return parse_price_text(text)

    whole_el = None
    frac_el = None
    if "a-price-whole" in classes:
        whole_el = elem
        parent = elem.parent
        if parent is not None:
            frac_el = parent.find("span", class_="a-price-fraction")
        if frac_el is None:
            frac_el = elem.find("span", class_="a-price-fraction")
    elif search_root is not None:
        whole_el = search_root.select_one("span.a-price-whole")
        frac_el = search_root.select_one("span.a-price-fraction")

    if whole_el is not None:
        whole = _whole_dollar_digits(whole_el)
        if not whole:
            return None
        frac = ""
        if frac_el is not None:
            frac = re.sub(r"\D", "", frac_el.get_text() or "")
        if frac:
            return parse_price_text(f"{whole}.{frac}")
        return parse_price_text(whole)

    # Never concatenate visible whole+fraction (e.g. 100 + 89 → 10089).
    if "a-price" in classes or price_el is not None:
        return None

    text = elem.get_text(strip=True)
    if _offscreen_text_usable(text) and not _currency_rejected(text, allow_aud=allow_aud):
        return parse_price_text(text)
    return None


# ═══════════════════════════════════════════════════════════════════════════
# HTTP-based scraper (primary, fast) — requests + BeautifulSoup
# ═══════════════════════════════════════════════════════════════════════════

_USD_COOKIES = {
    "i18n-prefs": "USD",
    "lc-main": "en_US",
}
_US_COOKIE_DOMAIN = ".amazon.com"

FETCH_TIMEOUT = 30
# Amazon US answers Python's own HTTP client (``requests``) with its
# /checkpoint/ page on nearly every request, from proxies and server IPs alike,
# while the same page loads for a client that talks like Chrome. Tested
# 2026-12-21: 0 of 8 product pages with ``requests``, 7 of 9 with curl_cffi.
HTTP_IMPERSONATE = "chrome"
# Errors from either client, so callers catch both the same way.
HTTP_TIMEOUT_ERRORS = (requests.Timeout, curl_errors.Timeout)
HTTP_CONNECTION_ERRORS = (requests.ConnectionError, curl_errors.ConnectionError)
HTTP_REQUEST_ERRORS = (requests.RequestException, curl_errors.RequestException)
_SESSION_PROXY_KEY = "amazon_us_http_proxy"
# Sessions of the other proxies this lane has used, by proxy index (rotation).
_PARKED_SESSIONS_KEY = "amazon_us_http_parked"
# What belongs to one proxy's HTTP session and moves with it when parked.
_PER_PROXY_KEYS = ("amazon_http_session", _SESSION_PROXY_KEY, "amazon_http_zip_set", "amazon_http_zip_tries")
ZIP_MAX_TRIES = 2  # delivery-location resets per HTTP session
_SHOPPING_PROMPT = "blocked_shopping_prompt"
# HTTP answers that mean the product page does not exist (Amazon's 404).
_PRODUCT_GONE_CODES = frozenset({"not_found", "http_404", "http_410"})


def _details_enabled() -> bool:
    """Extra product fields (brand, rating, images ...) are off unless AMAZON_US_DETAILS=1."""
    return (os.environ.get("AMAZON_US_DETAILS") or "").strip().lower() in ("1", "true", "yes", "on")


def _check_zip(soup: BeautifulSoup, session_dict: Optional[dict]) -> Optional[str]:
    """Read the delivery location shown on the page.

    If it is not the US ZIP, forget that the ZIP was set so the next product on
    this session sets it again (at most ZIP_MAX_TRIES times per session).
    Returns the location text (for logs) or None when the page shows none.
    """
    el = soup.select_one("#glow-ingress-line2") if soup is not None else None
    if el is None:
        return None
    label = " ".join(el.get_text(" ", strip=True).split())
    if label and AMAZON_ZIP not in label and session_dict is not None:
        tries = session_dict.get("amazon_http_zip_tries", 0)
        logger.warning("Amazon US page shows delivery location %r, not %s", label[:60], AMAZON_ZIP)
        if tries < ZIP_MAX_TRIES:
            session_dict["amazon_http_zip_tries"] = tries + 1
            session_dict.pop("amazon_http_zip_set", None)
    return label


def _us_shopping_url(url: str) -> bool:
    """Only ordinary Amazon US navigation can use the shopping button."""
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    path = unquote(parts.path).lower()
    return (
        parts.scheme == "https"
        and parts.hostname in ("amazon.com", "www.amazon.com")
        and not any(marker in path for marker in ("checkpoint", "captcha", "challenge", "/ap/", "verify"))
    )


def _selenium_with_proxies(var: str) -> bool:
    """Opt back in to the Chrome fallback while HTTP proxies are configured."""
    return (os.environ.get(var) or "").strip().lower() in ("1", "true", "yes", "on")


def _paused_result(url: str, until: Optional[float]) -> ScrapeResult:
    """The Amazon US pause switch is on: answer at once, send nothing to Amazon."""
    logger.debug("Amazon US paused; skipping %s", url[:80])
    return ScrapeResult(
        success=False,
        error_code=amazon_us_breaker.PAUSED_CODE,
        error_message=amazon_us_breaker.paused_message(until),
    )


class AmazonHTTP:
    """Fast requests-based Amazon scraper. No browser needed."""

    _ZIP_CHANGE_URL = "https://www.amazon.com/gp/delivery/ajax/address-change.html"

    @classmethod
    def _get_session(cls, session_dict: dict, rotate: bool = False) -> curl_requests.Session:
        """HTTP session bound to one proxy. ``rotate`` moves it to the next proxy.

        Cookies (including the delivery ZIP) belong to one IP, so a new proxy
        gets a fresh session and the ZIP is set again. The session talks like
        Chrome and sends Chrome's own headers (see ``HTTP_IMPERSONATE``).
        """
        existing = session_dict.get("amazon_http_session") if session_dict is not None else None
        if existing is not None and not rotate:
            return existing

        from .amazon_us_proxies import acquire_proxy

        assignment = acquire_proxy(force_rotate=rotate)
        if existing is not None:
            try:
                existing.close()
            except Exception:
                pass
        s = cls._new_http_session(assignment)
        if session_dict is not None:
            session_dict["amazon_http_session"] = s
            session_dict[_SESSION_PROXY_KEY] = assignment
            session_dict.pop("amazon_http_zip_set", None)
        return s

    @staticmethod
    def _new_http_session(assignment) -> curl_requests.Session:
        s = curl_requests.Session(impersonate=HTTP_IMPERSONATE)
        for name, value in _USD_COOKIES.items():
            s.cookies.set(name, value, domain=_US_COOKIE_DOMAIN, path="/", secure=True)
        if assignment is not None:
            s.proxies = assignment.as_requests_proxy()
            logger.info("Amazon US HTTP session via proxy %s", assignment.label)
        return s

    @classmethod
    def _use_proxy(cls, session_dict: dict, assignment) -> curl_requests.Session:
        """Make ``assignment``'s own HTTP session current and park the one in use.

        Cookies and the delivery ZIP belong to one IP, so each proxy keeps its
        own session for the whole lane: the ZIP is set once per proxy, not
        again every time the lane comes back to it.
        """
        current = session_dict.get(_SESSION_PROXY_KEY)
        existing = session_dict.get("amazon_http_session")
        if existing is not None and current is not None and current.index == assignment.index:
            return existing
        parked = session_dict.setdefault(_PARKED_SESSIONS_KEY, {})
        if existing is not None and current is not None:
            older = parked.get(current.index, {}).get("amazon_http_session")
            if older is not None and older is not existing:
                try:
                    older.close()  # replaced after a retry moved this lane back to the proxy
                except Exception:
                    pass
            parked[current.index] = {k: session_dict[k] for k in _PER_PROXY_KEYS if k in session_dict}
        elif existing is not None:
            try:
                existing.close()
            except Exception:
                pass
        for key in _PER_PROXY_KEYS:
            session_dict.pop(key, None)
        saved = parked.pop(assignment.index, None)
        if saved:
            session_dict.update(saved)
            return session_dict["amazon_http_session"]
        s = cls._new_http_session(assignment)
        session_dict["amazon_http_session"] = s
        session_dict[_SESSION_PROXY_KEY] = assignment
        return s

    @classmethod
    def _ensure_zip(cls, s: curl_requests.Session, seed_url: str, session_dict: dict):
        """Set delivery location to US ZIP 10001 via Amazon's address-change API.

        Tried once per HTTP session (a proxy rotation starts a new session). A
        failed attempt used to be repeated before every product: two extra
        requests, one of them a second load of the product page.
        """
        if session_dict is not None and "amazon_http_zip_set" in session_dict:
            return
        try:
            s.get(seed_url, timeout=FETCH_TIMEOUT)
            resp = s.post(
                cls._ZIP_CHANGE_URL,
                data={
                    "locationType": "LOCATION_INPUT",
                    "zipCode": AMAZON_ZIP,
                    "storeContext": "generic",
                    "deviceType": "web",
                    "pageType": "Detail",
                    "actionSource": "glow",
                },
                headers={
                    "x-requested-with": "XMLHttpRequest",
                    "referer": seed_url,
                },
                timeout=FETCH_TIMEOUT,
            )
            ok = resp.status_code == 200 and resp.json().get("isAddressUpdated")
            if ok:
                logger.info("HTTP session ZIP set to %s", AMAZON_ZIP)
            else:
                logger.warning("ZIP update response: %s", resp.text[:200])
        except Exception as exc:
            logger.warning("Failed to set ZIP via HTTP: %s", exc)
            ok = False
        if session_dict is not None:
            session_dict["amazon_http_zip_set"] = ok

    @classmethod
    def fetch(cls, url: str, session_dict: dict = None) -> ScrapeResult:
        """Fetch an Amazon product page via HTTP and parse price/stock/title."""
        from .amazon_us_proxies import reserve_ready_proxy, wait_for_gap

        # Rotation: the page goes to whichever proxy is free (its shared gap has
        # passed on every worker). Without one, the lane keeps its own proxy and
        # waits out that proxy's gap, as before.
        free = reserve_ready_proxy() if session_dict is not None else None
        if free is not None:
            s = cls._use_proxy(session_dict, free)
            cls._ensure_zip(s, url, session_dict)
        else:
            s = cls._get_session(session_dict)
            cls._ensure_zip(s, url, session_dict)
            wait_for_gap((session_dict or {}).get(_SESSION_PROXY_KEY))
        try:
            resp = s.get(url, timeout=FETCH_TIMEOUT, allow_redirects=True)
        except HTTP_TIMEOUT_ERRORS:
            return ScrapeResult.fail("timeout", "HTTP request timed out", "", "amazon_us", url)
        except HTTP_CONNECTION_ERRORS as exc:
            return ScrapeResult.fail("connection_error", str(exc), "", "amazon_us", url)
        except HTTP_REQUEST_ERRORS as exc:
            return ScrapeResult.fail("request_error", str(exc), "", "amazon_us", url)

        html = resp.text
        if resp.status_code != 200:
            failure_code = classify_failure(resp.status_code, html, parse_failed=False)
            return ScrapeResult.fail(
                f"http_{resp.status_code}" if failure_code == "unknown" else failure_code,
                f"HTTP {resp.status_code}",
                html,
                "amazon_us",
                url,
            )

        blocked, reason = detect_block(html)
        if blocked:
            if reason == "blocked" and is_amazon_shopping_prompt(html) and _us_shopping_url(resp.url):
                amazon_us_diagnostics.log_classification(html, resp.url, resp.status_code, url, _SHOPPING_PROMPT)
                return ScrapeResult.fail(_SHOPPING_PROMPT, "Continue shopping prompt", html, "amazon_us", url)
            amazon_us_diagnostics.log_classification(html, resp.url, resp.status_code, url, f"blocked_{reason}")
            return ScrapeResult.fail(f"blocked_{reason}", f"Blocked: {reason}", html, "amazon_us", url)

        try:
            soup = BeautifulSoup(html, "lxml")
        except Exception:
            soup = BeautifulSoup(html, "html.parser")

        if not AmazonParser.is_valid_product_page(soup):
            amazon_us_diagnostics.log_classification(html, resp.url, resp.status_code, url, "not_product_page")
            save_debug_html(html, "amazon_us", url, "not_product_page")
            return ScrapeResult.fail("not_product_page", "Not a product page", html, "amazon_us", url)

        _check_zip(soup, session_dict)
        return _with_page_asin(cls._read_page(soup, html, url), soup, str(resp.url or ""))

    @staticmethod
    def _read_page(soup: BeautifulSoup, html: str, url: str) -> ScrapeResult:
        """Price, stock and title of a product page that came by HTTP."""
        oos = AmazonParser.oos_without_offer_result(soup)
        if oos is not None:
            return oos

        price = AmazonParser.apply_delivery_shipping(
            soup, AmazonParser.extract_price(soup, html)
        )
        stock = AmazonParser.extract_stock(soup)
        title = AmazonParser.extract_title(soup)

        if price is None and AmazonParser.is_map_price_page(soup, html):
            return ScrapeResult.fail(
                "map_price_unavailable",
                "MAP price hidden and customerVisiblePrice not found via HTTP",
                html,
                "amazon_us",
                url,
            )

        if price is None:
            unavailable = AmazonParser.unavailable_without_price_result(soup)
            if unavailable is not None:
                return unavailable
            return ScrapeResult.fail("no_price", "Price not found via HTTP", html, "amazon_us", url)

        if stock is None and price is not None:
            stock = 2

        meta = {}
        if _details_enabled():
            try:
                meta["details"] = {**AmazonParser.extract_details(soup, html, url), "source": "http"}
            except Exception as exc:  # extra fields must never fail a price scrape
                logger.debug("Amazon US detail extraction failed: %s", exc)
        return ScrapeResult.ok(price=price, stock=stock, title=title, **meta)

    @classmethod
    def scrape_with_retry(cls, url: str, session_dict: dict = None, *, first_allowed=False) -> ScrapeResult:
        """Fetch + parse with retries. A blocked proxy is swapped without a backoff."""
        from .amazon_us_proxies import mark_blocked, mark_success, proxies_configured

        use_proxies = proxies_configured()
        last_result = None
        rotated = False
        for attempt in range(RETRY_LIMIT):
            raise_if_scrape_stopped()
            if attempt or not first_allowed:
                allowed, until, probe = amazon_us_breaker.reserve(allow_probe=attempt == 0)
                if not allowed:
                    return _paused_result(url, until)
                if probe is not None:
                    return _run_probe(url, session_dict, probe, browser=False)
            if attempt > 0 and not rotated:
                backoff_delay(attempt, base=2.0, jitter=1.5)
                logger.info("HTTP retry %d/%d for %s", attempt + 1, RETRY_LIMIT, url)
            rotated = False

            try:
                result = cls.fetch(url, session_dict)
            except Exception:
                # A failed fetch must also account for its reserved test slot.
                amazon_us_breaker.record("fetch_exception")
                raise
            amazon_us_breaker.record(result.error_code, success=result.success)
            assignment = (session_dict or {}).get(_SESSION_PROXY_KEY)
            if result.success:
                mark_success(assignment)
                return result
            last_result = result

            if result.error_code in ("http_404", "not_found", "not_product_page"):
                break
            ip_problem = (
                result.error_code.startswith(("blocked", "http_5", "http_403", "http_429", "captcha"))
                or result.error_code in (
                    "timeout", "connection_error", "request_error", "upstream_error", "response_invalid",
                )
            )
            if use_proxies and ip_problem:
                mark_blocked(assignment)
                cls._get_session(session_dict, rotate=True)
                rotated = True
                continue
            if not should_retry_failure(result.error_code):
                break
            if result.error_code.startswith("blocked") or result.error_code in {"blocked", "captcha"}:
                # No proxy to move to: start over with fresh cookies instead.
                cls._get_session(session_dict, rotate=True)

        return last_result or ScrapeResult.fail("max_retries", "All HTTP attempts failed", "", "amazon_us", url)


# ═══════════════════════════════════════════════════════════════════════════
# Selenium-based scraper (fallback only)
# ═══════════════════════════════════════════════════════════════════════════

class AmazonDriver:
    """Create and configure a stealth headless Chrome for Amazon."""

    @staticmethod
    def create():
        import os

        from selenium import webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        opts = Options()
        opts.add_argument("--headless=new")
        opts.add_argument("--no-sandbox")
        opts.add_argument("--disable-dev-shm-usage")
        opts.add_argument("--disable-gpu")
        opts.add_argument("--window-size=1920,1080")
        opts.add_argument("--lang=en-US")
        opts.add_argument("--disable-blink-features=AutomationControlled")
        opts.add_argument("--disable-infobars")
        opts.add_argument("--disable-popup-blocking")
        opts.add_argument(f"--user-agent={random.choice(USER_AGENTS)}")
        opts.add_experimental_option("excludeSwitches", ["enable-automation"])
        opts.add_experimental_option("useAutomationExtension", False)

        # Prefer image-bundled Chromium + chromedriver (CHROME_BIN / CHROMEDRIVER_PATH).
        # ChromeDriverManager() pulls the latest driver and often mismatches apt Chromium.
        chrome_bin = os.environ.get("CHROME_BIN")
        if chrome_bin:
            opts.binary_location = chrome_bin

        chromedriver_path = os.environ.get("CHROMEDRIVER_PATH")
        if chromedriver_path and os.path.isfile(chromedriver_path):
            service = Service(executable_path=chromedriver_path)
        else:
            try:
                from webdriver_manager.chrome import ChromeDriverManager

                service = Service(ChromeDriverManager().install())
            except Exception:
                service = Service()

        driver = webdriver.Chrome(service=service, options=opts)

        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument",
            {"source": """
                Object.defineProperty(navigator, 'webdriver', {get: () => undefined});
                Object.defineProperty(navigator, 'languages', {get: () => ['en-US', 'en']});
                Object.defineProperty(navigator, 'plugins', {get: () => [1, 2, 3, 4, 5]});
                window.chrome = {runtime: {}};
            """},
        )

        logger.info(
            "Chrome driver created (stealth mode, fallback) bin=%s driver=%s",
            chrome_bin or "default",
            chromedriver_path if chromedriver_path and os.path.isfile(chromedriver_path) else "auto",
        )
        return driver

    @classmethod
    def create_us(cls):
        """Set preferences before the first navigation. Chrome keeps site cookies for this session."""
        driver = cls.create()
        try:
            driver.execute_cdp_cmd("Network.setCookies", {
                "cookies": [
                    {"name": name, "value": value, "domain": _US_COOKIE_DOMAIN, "path": "/", "secure": True}
                    for name, value in _USD_COOKIES.items()
                ],
            })
        except Exception:
            logger.warning("Could not initialize Amazon US browser preferences")
        return driver

    @staticmethod
    def us_navigation_html(driver, product_url: str) -> str:
        """Click a standalone Continue shopping button once, before reading a US product."""
        html = driver.page_source or ""
        if not is_amazon_shopping_prompt(html):
            return html

        from selenium.common.exceptions import WebDriverException
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait

        def product_loaded(browser):
            raise_if_scrape_stopped()
            return browser.find_elements(By.CSS_SELECTOR, "#productTitle, #title")

        try:
            if not _us_shopping_url(driver.current_url) or product_loaded(driver):
                return html
            for button in driver.find_elements(By.CSS_SELECTOR, "button, input[type=submit], input[type=button]"):
                if not button.is_displayed() or not button.is_enabled():
                    continue
                label = button.text or button.accessible_name or button.get_attribute("value") or ""
                if " ".join(label.split()).casefold() != "continue shopping":
                    continue
                if button.get_attribute("aria-disabled") == "true":
                    continue
                target = driver.execute_script(
                    "const b = arguments[0]; return b.hasAttribute('formaction') ? b.formAction : b.form?.action;",
                    button,
                )
                if target and not _us_shopping_url(target):
                    return html
                button.click()
                logger.info("Amazon US clicked Continue shopping for asin=%s", _extract_asin(product_url))
                WebDriverWait(driver, 6).until(product_loaded)
                landed = driver.current_url
                expected = _extract_asin(product_url)
                if not _us_shopping_url(landed) or (expected and _extract_asin(landed) != expected):
                    logger.warning("Continue shopping did not return to the requested Amazon US product")
                    return html
                return driver.page_source or html
        except WebDriverException:
            logger.info("Amazon US Continue shopping did not load a product")
        return html

    @staticmethod
    def read_us_product_html(driver, product_url: str = "") -> str:
        """Expose the next viewport to lazy-loaded product sections, then restore the view."""
        raise_if_scrape_stopped()
        html = AmazonDriver.us_navigation_html(driver, product_url) if product_url else driver.page_source or ""
        if detect_block(html)[0] or is_amazon_dog_page(html):
            return html
        try:
            start = driver.execute_script("""
                if (!document.querySelector('#productTitle, #title')) return null;
                const y = window.scrollY;
                const bottom = document.scrollingElement.scrollHeight - window.innerHeight;
                if (bottom <= y) return null;
                window.scrollTo({top: Math.min(y + window.innerHeight, bottom), behavior: 'instant'});
                return y;
            """)
            if start is None:
                return html
            try:
                time.sleep(0.4)
                raise_if_scrape_stopped()
            finally:
                driver.execute_script("window.scrollTo({top: arguments[0], behavior: 'instant'});", start)
            return driver.page_source or html
        except Exception as exc:
            logger.debug("Could not scroll Amazon US product page: %s", exc)
            return html

    @staticmethod
    def quit_safe(driver):
        if driver:
            try:
                driver.quit()
            except Exception:
                pass

    @staticmethod
    def set_zoom(driver, scale: float = 0.5):
        try:
            size = driver.get_window_size()
            driver.execute_cdp_cmd("Emulation.setDeviceMetricsOverride", {
                "mobile": False,
                "width": size.get("width", 1920),
                "height": size.get("height", 1080),
                "deviceScaleFactor": 1,
                "screenWidth": size.get("width", 1920),
                "screenHeight": size.get("height", 1080),
                "positionX": 0, "positionY": 0,
            })
            driver.execute_cdp_cmd("Emulation.setPageScaleFactor", {"pageScaleFactor": scale})
        except Exception as exc:
            logger.debug("CDP zoom failed, using CSS fallback: %s", exc)
            try:
                driver.execute_script(
                    "document.body.style.transformOrigin='0 0';"
                    f"document.body.style.transform='scale({scale})';"
                    f"document.body.style.width='{int(100/scale)}%';"
                )
            except Exception:
                pass


class AmazonScraper:
    """Selenium orchestrator — used as fallback when HTTP scrape fails."""

    @staticmethod
    def solve_captcha(driver) -> bool:
        try:
            from amazoncaptcha import AmazonCaptcha
        except ImportError:
            logger.warning("amazoncaptcha not installed")
            return False
        try:
            from selenium.webdriver.common.by import By
            img = driver.find_element(By.XPATH, "//div[@class='a-row a-text-center']//img")
            link = img.get_attribute("src")
            captcha = AmazonCaptcha.fromlink(link)
            value = captcha.solve()
            inp = driver.find_element(By.ID, "captchacharacters")
            inp.clear()
            inp.send_keys(value)
            driver.find_element(By.CLASS_NAME, "a-button-text").click()
            time.sleep(random.uniform(2, 4))
            logger.info("CAPTCHA solved")
            return True
        except Exception as exc:
            logger.debug("CAPTCHA solve failed: %s", exc)
            return False

    @classmethod
    def _safe_click(cls, driver, elem):
        try:
            driver.execute_script("arguments[0].scrollIntoView({block:'center'});", elem)
            try:
                elem.click()
            except Exception:
                driver.execute_script("arguments[0].click();", elem)
            return True
        except Exception:
            return False

    @classmethod
    def set_zip_on_product_page(cls, driver, product_url: str, *, probe=False) -> bool:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.common.keys import Keys
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        try:
            driver.get(product_url)
            AmazonDriver.set_zoom(driver, 0.5)
            random_delay(2, 4)

            html = AmazonDriver.us_navigation_html(driver, product_url)
            if probe and (detect_block(html)[0] or "/checkpoint/" in driver.current_url):
                return False
            if is_amazon_shopping_prompt(html):
                return False
            if is_amazon_captcha_page(html):
                cls.solve_captcha(driver)
                random_delay(1, 2)
            if is_amazon_dog_page(html):
                save_debug_html(html, "amazon_us", product_url, "dog_page_zip")
                return False

            wait = WebDriverWait(driver, 8)
            try:
                consent = wait.until(EC.element_to_be_clickable(
                    (By.CSS_SELECTOR, "#sp-cc-accept, input#sp-cc-accept, button#sp-cc-accept")
                ))
                cls._safe_click(driver, consent)
            except Exception:
                pass

            random_delay(1.5, 3)
            loc_selectors = [
                "#contextualIngressPt", "#glow-ingress-block",
                "a[data-csa-c-content-id='nav_cs_gb_td_address']",
                "#nav-global-location-popover-link", "span#nav-global-location-slot",
            ]
            clicked = False
            for sel in loc_selectors:
                try:
                    elem = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
                    cls._safe_click(driver, elem)
                    random_delay(2, 4)
                    clicked = True
                    break
                except Exception:
                    continue

            if not clicked:
                return True

            if is_amazon_captcha_page(driver.page_source):
                if probe:
                    return False
                cls.solve_captcha(driver)

            zip_input = None
            for sel in [
                "input.GLUX_Full_Width", "#GLUXZipUpdateInput",
                "#GLUXPostalCodeWithCity_PostalCodeInput",
                "input[placeholder*='ZIP']", "input[placeholder*='zip']",
            ]:
                try:
                    zip_input = wait.until(EC.presence_of_element_located((By.CSS_SELECTOR, sel)))
                    break
                except Exception:
                    continue

            if not zip_input:
                return True

            zip_input.clear()
            zip_input.send_keys(AMAZON_ZIP)
            random_delay(1, 2)

            for sel in [
                "#GLUXZipUpdate input",
                "#GLUXPostalCodeWithCityApplyButton input",
                "#GLUXPostalCodeWithCityApplyButton .a-button-input",
            ]:
                try:
                    btn = wait.until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
                    cls._safe_click(driver, btn)
                    break
                except Exception:
                    continue
            else:
                zip_input.send_keys(Keys.RETURN)

            random_delay(2, 4)
            driver.refresh()
            AmazonDriver.set_zoom(driver, 0.5)
            random_delay(2, 4)
            html = AmazonDriver.us_navigation_html(driver, product_url)
            if probe and (detect_block(html)[0] or "/checkpoint/" in driver.current_url):
                return False
            if is_amazon_shopping_prompt(html):
                return False
            if is_amazon_captcha_page(html):
                cls.solve_captcha(driver)

            logger.info("ZIP set to %s", AMAZON_ZIP)
            return True

        except Exception as exc:
            logger.error("ZIP setup failed: %s", exc)
            return False

    @classmethod
    def _parse_product_page(cls, soup: BeautifulSoup, url: str, html: str) -> ScrapeResult:
        if not AmazonParser.is_valid_product_page(soup):
            save_debug_html(html, "amazon_us", url, "not_product_page")
            return ScrapeResult.fail("not_product_page", "Not a product page", html, "amazon_us", url)

        oos = AmazonParser.oos_without_offer_result(soup)
        if oos is not None:
            return oos

        price = AmazonParser.extract_price(soup, html)
        stock = AmazonParser.extract_stock(soup)
        title = AmazonParser.extract_title(soup)

        if price is None and AmazonParser.is_map_price_page(soup, html):
            return ScrapeResult.fail(
                "map_price_unavailable",
                "MAP price hidden and customerVisiblePrice not found",
                html,
                "amazon_us",
                url,
            )

        if price is None:
            unavailable = AmazonParser.unavailable_without_price_result(soup)
            if unavailable is not None:
                return unavailable
            data = AmazonParser.parse_full(soup, url, html)
            processed = AmazonUSBusinessRules.process_scraped_data(data)
            if processed.get("error_details"):
                return ScrapeResult.fail("parse_failed", processed["error_details"], html, "amazon_us", url)
            price = processed.get("final_price")
            stock = processed.get("final_inventory")

        if price is None:
            return ScrapeResult.fail("no_price", "Price not found", html, "amazon_us", url)

        price = AmazonParser.apply_delivery_shipping(soup, price)

        return ScrapeResult.ok(
            price=float(price),
            stock=int(stock) if stock is not None else None,
            title=title,
        )

    @classmethod
    def extract_cart_price(cls, soup: BeautifulSoup, asin: str) -> Optional[float]:
        if not asin:
            return None
        row = soup.select_one(f'[data-asin="{asin}"], div.sc-list-item[data-asin="{asin}"]')
        if row:
            for sel in (
                "span.a-price span.a-offscreen",
                ".sc-product-price",
                ".sc-price",
                "span.sc-product-price",
            ):
                el = row.select_one(sel)
                if el:
                    p = parse_price_text(el.get_text(strip=True))
                    if p:
                        return p
        for sel in (
            "#sc-active-cart .sc-product-price",
            "#activeCartViewForm span.a-price span.a-offscreen",
        ):
            el = soup.select_one(sel)
            if el:
                p = parse_price_text(el.get_text(strip=True))
                if p:
                    return p
        return None

    @classmethod
    def fetch_map_price_via_cart(cls, url: str, driver, soup: BeautifulSoup = None) -> Optional[float]:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        asin = _extract_asin(url, soup)
        if not asin:
            return None

        add_selectors = [
            "#add-to-cart-button",
            "input#add-to-cart-button",
            "input[name='submit.add-to-cart']",
            "#submit.add-to-cart input",
            "#addToCart input[name='submit.add-to-cart']",
        ]
        clicked = False
        for sel in add_selectors:
            try:
                btn = WebDriverWait(driver, 6).until(EC.element_to_be_clickable((By.CSS_SELECTOR, sel)))
                cls._safe_click(driver, btn)
                clicked = True
                break
            except Exception:
                continue
        if not clicked:
            logger.warning("MAP cart flow: add-to-cart button not found for %s", url[:80])
            return None

        random_delay(2, 4)
        current = (driver.current_url or "").lower()
        if "cart" not in current:
            try:
                driver.get("https://www.amazon.com/gp/cart/view.html")
                random_delay(2, 3)
            except Exception:
                pass

        html = driver.page_source
        try:
            cart_soup = BeautifulSoup(html, "lxml")
        except Exception:
            cart_soup = BeautifulSoup(html, "html.parser")
        price = cls.extract_cart_price(cart_soup, asin)
        if price is not None:
            logger.info("MAP cart price for %s: %s", asin, price)
        return price

    @classmethod
    def fetch_and_parse(cls, url: str, driver) -> ScrapeResult:
        from selenium.webdriver.common.by import By
        from selenium.webdriver.support.ui import WebDriverWait
        from selenium.webdriver.support import expected_conditions as EC

        try:
            driver.get(url)
            random_delay(2, 4)
            AmazonDriver.set_zoom(driver, 0.6)

            html = AmazonDriver.us_navigation_html(driver, url)

            if is_amazon_captcha_page(html):
                solved = cls.solve_captcha(driver)
                if not solved:
                    return ScrapeResult.fail("captcha", "CAPTCHA unsolvable", html, "amazon_us", url)
                html = driver.page_source
                if is_amazon_captcha_page(html):
                    return ScrapeResult.fail("captcha_unsolved", "CAPTCHA persisted", html, "amazon_us", url)

            if is_amazon_dog_page(html):
                return ScrapeResult.fail("dog_page", "Amazon block page", html, "amazon_us", url)

            blocked, reason = detect_block(html)
            if blocked:
                return ScrapeResult.fail(f"blocked_{reason}", f"Blocked: {reason}", html, "amazon_us", url)

            for sel in [
                "span.a-price",
                ".apex-pricetopay-value",
                "#corePrice_feature_div",
                ".apexPriceToPay",
                "#availability",
            ]:
                    try:
                        WebDriverWait(driver, 6).until(EC.presence_of_element_located((By.CSS_SELECTOR, sel)))
                        break
                    except Exception:
                        continue
            time.sleep(1)

            html = AmazonDriver.read_us_product_html(driver, url)
            blocked, reason = detect_block(html)
            if blocked:
                return ScrapeResult.fail(f"blocked_{reason}", f"Blocked: {reason}", html, "amazon_us", url)
            try:
                soup = BeautifulSoup(html, "lxml")
            except Exception:
                soup = BeautifulSoup(html, "html.parser")

            result = _with_page_asin(cls._parse_product_page(soup, url, html), soup, _landed(driver))
            if result.success:
                return result

            if (
                result.error_code in ("map_price_unavailable", "no_price", "parse_failed")
                and AmazonParser.is_map_price_page(soup, html)
            ):
                cart_price = cls.fetch_map_price_via_cart(url, driver, soup)
                if cart_price is not None:
                    stock = AmazonParser.extract_stock(soup)
                    title = AmazonParser.extract_title(soup)
                    cart_price = AmazonParser.apply_delivery_shipping(soup, cart_price)
                    return _with_page_asin(
                        ScrapeResult.ok(price=float(cart_price), stock=stock, title=title), soup, url)

            return result

        except Exception as exc:
            logger.exception("Selenium scrape error for %s", url)
            try:
                html = driver.page_source
            except Exception:
                html = ""
            return ScrapeResult.fail("exception", str(exc), html, "amazon_us", url)

    @classmethod
    def scrape_with_retry(cls, url: str, driver) -> ScrapeResult:
        last_result = None
        for attempt in range(RETRY_LIMIT):
            raise_if_scrape_stopped()
            if attempt > 0:
                backoff_delay(attempt, base=3.0, jitter=2.0)
            result = cls.fetch_and_parse(url, driver)
            if result.success:
                return result
            last_result = result
            if result.error_code in ("captcha_unsolved", "dog_page", "not_product_page"):
                # A second Chrome load of a page that was not a product page
                # gave the same answer every time (15 of 15 on 2026-12-21) and
                # cost about 40 s each.
                break
            if result.error_code == "parse_failed" and attempt >= 1:
                break
        return last_result or ScrapeResult.fail("max_retries", "All Selenium retries exhausted", "", "amazon_us", url)


# ═══════════════════════════════════════════════════════════════════════════
# Public API
# ═══════════════════════════════════════════════════════════════════════════

def scrape_amazon_us(vendor_url: str, region: str, session: dict = None) -> dict:
    """
    Scrape Amazon US product page for price, stock, and title.

    Strategy: try fast HTTP scrape first; fall back to Selenium if blocked or
    price not found (Amazon sometimes requires JS for pricing).
    """
    if session is not None:
        return _scrape_in_session(vendor_url, session)
    # A single-product call has no owner to close the temporary cookie jars.
    session = {}
    try:
        return _scrape_in_session(vendor_url, session)
    finally:
        close_amazon_us_session(session)


def _scrape_in_session(vendor_url: str, session: dict) -> dict:
    raise_if_scrape_stopped()
    allowed, until, probe = amazon_us_breaker.reserve()
    if not allowed:
        return _paused_result(vendor_url, until).to_legacy()
    if probe is not None:
        result = _run_probe(vendor_url, session, probe, browser=True)
        if not result.success:
            # A single recovery attempt is not a full inventory check.
            return ScrapeResult(
                error_code="blocked_recovery",
                error_message=f"Amazon US recovery test failed ({result.error_code}). Price and stock unchanged.",
            ).to_legacy()
        return result.to_legacy()

    http_result = AmazonHTTP.scrape_with_retry(vendor_url, session, first_allowed=True)
    if http_result.success:
        logger.info("HTTP scrape OK for %s (price=%s)", vendor_url[:60], http_result.price)
        return http_result.to_legacy()
    if http_result.error_code == amazon_us_breaker.PAUSED_CODE:
        return http_result.to_legacy()
    if http_result.error_code in _PRODUCT_GONE_CODES:
        # Amazon said 404: Chrome only finds the same "page not found" dog page,
        # after 40-120 s. Seen 2026-12-21: 6 of 6 such products failed in Chrome.
        logger.info("Amazon US product not found (%s); no Chrome fallback for %s",
                    http_result.error_code, vendor_url[:60])
        return http_result.to_legacy()
    return _browser_fallback(vendor_url, session, http_result).to_legacy()


def _run_probe(url: str, session: Optional[dict], number: int, *, browser: bool) -> ScrapeResult:
    """One recovery slot covers one lookup, including any price rendering."""
    from .amazon_us_proxies import mark_blocked, mark_success

    http_code = "fetch_exception"
    outcome = "fetch_exception"
    success = False
    try:
        result = AmazonHTTP.fetch(url, session)
        http_code = "ok" if result.success else result.error_code
        assignment = (session or {}).get(_SESSION_PROXY_KEY)
        if result.success:
            mark_success(assignment)
        elif browser and http_code in ("no_price", _SHOPPING_PROMPT):
            # Chrome must independently check the live page before any click.
            result = _browser_fallback(url, session, result, probe=True)
        elif amazon_us_breaker.is_refusal(http_code):
            mark_blocked(assignment)
        success = result.success
        outcome = "ok" if success else result.error_code
        return result
    finally:
        logger.warning(
            "Amazon US recovery %d/%d asin=%s http=%s result=%s",
            number, amazon_us_breaker.probes(), _extract_asin(url), http_code, outcome,
        )
        amazon_us_breaker.record(outcome, success=success)


def _browser_fallback(vendor_url: str, session: dict, http_result: ScrapeResult, *, probe=False) -> ScrapeResult:
    from .amazon_us_proxies import proxies_configured

    if os.environ.get("AMAZON_US_SELENIUM_FALLBACK", "1").strip().lower() in ("0", "false", "no", "off"):
        return http_result
    if proxies_configured() and not _selenium_with_proxies("AMAZON_US_SELENIUM_WITH_PROXIES"):
        # Chrome has no proxy here, so it would load the page from the VPS IP.
        logger.info("Amazon US proxies on; skipping Chrome fallback for %s", vendor_url[:60])
        return http_result

    logger.info(
        "HTTP scrape failed [%s], trying Selenium fallback for %s",
        http_result.error_code, vendor_url[:60],
    )

    # --- Fallback: Selenium ---
    use_selenium = True
    try:
        from selenium import webdriver  # noqa: F401
    except ImportError:
        logger.warning("Selenium not installed — cannot fall back to browser scrape")
        use_selenium = False

    if not use_selenium:
        return http_result

    try:
        driver = session.get("amazon_us_driver")
        if driver is None:
            driver = AmazonDriver.create_us()
            session["amazon_us_driver"] = driver

        loaded = False
        navigation_html = None
        if not session.get("amazon_us_location_set"):
            loaded = AmazonScraper.set_zip_on_product_page(driver, vendor_url, probe=probe)
        elif probe:
            driver.get(vendor_url)
            random_delay(2, 4)
            navigation_html = AmazonDriver.us_navigation_html(driver, vendor_url)
            loaded = True
        if probe:
            # Keep the original block if the click timed out or landed on another ASIN.
            html = navigation_html if navigation_html is not None else driver.page_source or ""
            blocked, reason = detect_block(html)
            if blocked or "/checkpoint/" in driver.current_url:
                return ScrapeResult(error_code=f"blocked_{reason or 'verification'}",
                                    error_message="Amazon US browser test blocked")
            if not loaded:
                return ScrapeResult(error_code="zip_failed", error_message="US location setup failed")
        if loaded:
            session["amazon_us_location_set"] = True
            try:
                # ZIP setup and the reused-session path already handled probe navigation.
                html = AmazonDriver.read_us_product_html(driver, "" if probe else vendor_url)
                soup = BeautifulSoup(html, "html.parser")
                if not detect_block(html)[0] and AmazonParser.is_valid_product_page(soup):
                    oos = AmazonParser.oos_without_offer_result(soup)
                    landed = _landed(driver)
                    if oos is not None:
                        return _with_page_asin(oos, soup, landed)
                    price = AmazonParser.extract_price(soup, html)
                    stock = AmazonParser.extract_stock(soup)
                    tit = AmazonParser.extract_title(soup)
                    if not probe and price is None and AmazonParser.is_map_price_page(soup, html):
                        price = AmazonScraper.fetch_map_price_via_cart(vendor_url, driver, soup)
                    if price is not None:
                        price = AmazonParser.apply_delivery_shipping(soup, price)
                        return _with_page_asin(
                            ScrapeResult.ok(float(price), int(stock) if stock is not None else None, tit), soup, landed)
            except Exception:
                pass

        if probe:
            return http_result
        result = AmazonScraper.scrape_with_retry(vendor_url, driver)
        if not result.success:
            logger.warning(
                "Selenium fallback also failed: url=%s code=%s msg=%s",
                vendor_url, result.error_code, result.error_message,
            )
        return result

    except Exception as exc:
        logger.exception("Selenium fallback exception for %s: %s", vendor_url, exc)
        return http_result


def close_amazon_us_session(session):
    """Release the session's Chrome profile and HTTP cookies."""
    if session is None:
        return
    driver = session.pop("amazon_us_driver", None)
    AmazonDriver.quit_safe(driver)
    session.pop("amazon_us_location_set", None)
    session.pop("amazon_http_zip_set", None)
    session.pop("amazon_http_zip_tries", None)
    session.pop(_SESSION_PROXY_KEY, None)
    http_sess = session.pop("amazon_http_session", None)
    parked = session.pop(_PARKED_SESSIONS_KEY, None) or {}
    for sess in [http_sess, *(p.get("amazon_http_session") for p in parked.values())]:
        if sess:
            try:
                sess.close()
            except Exception:
                pass
