"""Shopify Admin GraphQL client using the client-credentials grant.

Dev Dashboard apps no longer expose a permanent Admin token. We store
client_id + client_secret and request a ~24h access token as needed.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import timedelta

import requests
from django.utils import timezone

logger = logging.getLogger("listings.shopify")

API_VERSION = "2025-10"
# Price/stock sync and product import. 2026-04 is the first version where
# inventory mutations take ``changeFromQuantity`` and ``@idempotent``.
CATALOG_API_VERSION = "2026-04"
THROTTLE_RETRIES = 4
TOKEN_SKEW = timedelta(minutes=2)
HTTP_TIMEOUT = 30


class ShopifyError(Exception):
    def __init__(self, message: str, *, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def normalize_shop_domain(raw: str) -> str:
    text = (raw or "").strip().lower()
    text = text.replace("https://", "").replace("http://", "")
    text = text.split("?")[0].strip().rstrip(".")
    if "admin.shopify.com/store/" in text:
        handle = text.split("/store/", 1)[1].split("/")[0].strip()
        if handle:
            return f"{handle}.myshopify.com"
    text = text.split("/")[0].strip().rstrip(".")
    if text and "." not in text:
        text = f"{text}.myshopify.com"
    return text


def shop_handle(domain: str) -> str:
    domain = normalize_shop_domain(domain)
    if domain.endswith(".myshopify.com"):
        return domain[: -len(".myshopify.com")]
    return domain.split(".")[0] if domain else ""


def normalize_location_id(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return ""
    if "gid://shopify/Location/" in text:
        return text.rsplit("/", 1)[-1].strip()
    if "/locations/" in text:
        return text.rstrip("/").rsplit("/", 1)[-1].split("?")[0].strip()
    return text


def location_gid(raw: str) -> str:
    loc = normalize_location_id(raw)
    if not loc:
        return ""
    if loc.startswith("gid://"):
        return loc
    return f"gid://shopify/Location/{loc}"


def numeric_id_from_gid(gid: str) -> str:
    text = (gid or "").strip()
    if not text:
        return ""
    return text.rsplit("/", 1)[-1]


def store_shopify_ready(store) -> bool:
    if store is None or not getattr(store, "shopify_enabled", False):
        return False
    domain = normalize_shop_domain(getattr(store, "shopify_shop_domain", "") or "")
    client_id = (getattr(store, "shopify_client_id", None) or "").strip()
    secret = (getattr(store, "shopify_client_secret", None) or "").strip()
    return bool(domain and client_id and secret)


def _token_url(domain: str) -> str:
    return f"https://{normalize_shop_domain(domain)}/admin/oauth/access_token"


def _graphql_url(domain: str, api_version: str | None = None) -> str:
    version = api_version or API_VERSION
    return f"https://{normalize_shop_domain(domain)}/admin/api/{version}/graphql.json"


def _describe_body(resp) -> str:
    """Short, readable reason from an error or non-JSON body (never raw HTML)."""
    text = (resp.text or "").strip()
    low = text.lower()
    if "verifying your connection" in low or "checkpoint" in low:
        return (
            "Shopify's bot check blocked this request. Wait a minute and try again; if it keeps happening "
            "from this server, Shopify is challenging the server's address."
        )
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if "html" in ctype or low.startswith("<!doctype") or low.startswith("<html"):
        match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
        title = re.sub(r"\s+", " ", match.group(1)).strip()[:120] if match else ""
        return f'Page title: "{title}". Check the shop domain is the .myshopify.com address.' if title else (
            "Check the shop domain is the .myshopify.com address."
        )
    return text[:240]


def get_access_token(store) -> str:
    """Return a valid Admin API token, refreshing when expired."""
    existing = (getattr(store, "shopify_access_token", None) or "").strip()
    expires = getattr(store, "shopify_token_expires_at", None)
    now = timezone.now()
    if existing and expires and expires > now + TOKEN_SKEW:
        return existing

    domain = normalize_shop_domain(getattr(store, "shopify_shop_domain", "") or "")
    client_id = (getattr(store, "shopify_client_id", None) or "").strip()
    client_secret = (getattr(store, "shopify_client_secret", None) or "").strip()
    if not domain or not client_id or not client_secret:
        raise ShopifyError("Shopify is enabled but shop domain, Client ID, or Client secret is missing.")

    try:
        resp = requests.post(
            _token_url(domain),
            data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": client_secret,
            },
            headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
            timeout=HTTP_TIMEOUT,
            allow_redirects=False,  # a redirect would turn this POST into a page fetch
        )
    except requests.RequestException as exc:
        raise ShopifyError(f"Could not reach Shopify token endpoint: {exc}") from exc

    if 300 <= resp.status_code < 400:
        target = (resp.headers.get("Location") or "").strip()
        raise ShopifyError(
            f"Shopify redirected the token request to {target or 'another address'}. "
            "Use the shop's .myshopify.com address as the shop domain, exactly as Shopify shows it "
            "(Settings > Domains), and check the shop is not paused or closed.",
            status_code=resp.status_code,
        )
    if resp.status_code >= 400:
        raise ShopifyError(
            f"Shopify token request failed ({resp.status_code}). {_describe_body(resp)}".strip(),
            status_code=resp.status_code,
        )
    try:
        payload = resp.json()
    except ValueError as exc:
        raise ShopifyError(
            f"Shopify answered the token request ({resp.status_code}) with a web page instead of a token. "
            f"{_describe_body(resp)}",
            status_code=resp.status_code,
        ) from exc
    token = str(payload.get("access_token") or "").strip()
    if not token:
        raise ShopifyError("Shopify did not return an access token. Install the app on the shop first.")
    expires_in = payload.get("expires_in")
    try:
        seconds = int(expires_in) if expires_in is not None else 86399
    except (TypeError, ValueError):
        seconds = 86399
    store.shopify_access_token = token
    store.shopify_token_expires_at = now + timedelta(seconds=max(60, seconds))
    store.save(update_fields=["shopify_access_token", "shopify_token_expires_at", "updated_at"])
    return token


def _is_throttled(payload: dict) -> bool:
    errors = payload.get("errors") if isinstance(payload, dict) else None
    if not isinstance(errors, list):
        return False
    for err in errors:
        ext = err.get("extensions") if isinstance(err, dict) else None
        if isinstance(ext, dict) and str(ext.get("code") or "").upper() == "THROTTLED":
            return True
    return False


def _throttle_wait_seconds(payload: dict, attempt: int) -> float:
    """Seconds until the cost bucket has room again (from Shopify's throttleStatus)."""
    try:
        cost = payload["extensions"]["cost"]
        status = cost["throttleStatus"]
        needed = float(cost.get("requestedQueryCost") or 0) - float(status.get("currentlyAvailable") or 0)
        rate = float(status.get("restoreRate") or 0)
        if needed > 0 and rate > 0:
            return min(20.0, needed / rate + 0.5)
    except (KeyError, TypeError, ValueError):
        pass
    return min(20.0, 2.0 * (attempt + 1))


def graphql(store, query: str, variables: dict | None = None, *, api_version: str | None = None) -> dict:
    """Run one Admin GraphQL call. Waits and retries when Shopify throttles the app."""
    domain = normalize_shop_domain(getattr(store, "shopify_shop_domain", "") or "")
    token = get_access_token(store)
    for attempt in range(THROTTLE_RETRIES + 1):
        try:
            resp = requests.post(
                _graphql_url(domain, api_version),
                json={"query": query, "variables": variables or {}},
                headers={
                    "Content-Type": "application/json",
                    "X-Shopify-Access-Token": token,
                },
                timeout=HTTP_TIMEOUT,
            )
        except requests.RequestException as exc:
            raise ShopifyError(f"Shopify GraphQL request failed: {exc}") from exc
        if resp.status_code == 429 and attempt < THROTTLE_RETRIES:
            try:
                wait = float(resp.headers.get("Retry-After") or 0)
            except (TypeError, ValueError):
                wait = 0
            time.sleep(min(20.0, wait or 2.0 * (attempt + 1)))
            continue
        if resp.status_code >= 400:
            raise ShopifyError(
                f"Shopify GraphQL HTTP {resp.status_code}: {(resp.text or '')[:240]}",
                status_code=resp.status_code,
            )
        try:
            payload = resp.json()
        except ValueError as exc:
            raise ShopifyError("Shopify GraphQL response was not JSON.") from exc
        if _is_throttled(payload) and attempt < THROTTLE_RETRIES:
            time.sleep(_throttle_wait_seconds(payload, attempt))
            continue
        errors = payload.get("errors")
        if errors:
            first = errors[0] if isinstance(errors, list) and errors else errors
            message = first.get("message") if isinstance(first, dict) else str(first)
            raise ShopifyError(f"Shopify GraphQL error: {message}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise ShopifyError("Shopify GraphQL returned no data.")
        return data
    raise ShopifyError("Shopify kept throttling this app. Try again in a minute.", status_code=429)
