"""
Reverb API adapter for Wesolutions.
Uses Bearer token auth. Base URL: api.reverb.com (production only — no sandbox in our flow).
"""
import logging
import time
from decimal import Decimal
from urllib.parse import quote

import requests

from . import reverb_pacer
from .base import BaseStoreAdapter

logger = logging.getLogger(__name__)

REVERB_API_BASE = "https://api.reverb.com"

HEADERS = {
    "Content-Type": "application/hal+json",
    "Accept": "application/hal+json",
    "Accept-Version": "3.0",
}

# Allowed selling-order list endpoints (see Reverb Order Retrieval guide).
_ORDER_LIST_ENDPOINTS = frozenset({"all", "unpaid", "awaiting_shipment"})


# Price/stock updates: how often to retry after Reverb answers 429 (too many
# requests), and how long to pause when Reverb sends no Retry-After header.
UPDATE_429_RETRIES = 3
UPDATE_429_DEFAULT_WAIT_SEC = 60.0
UPDATE_429_MAX_WAIT_SEC = 600.0


class ReverbAPIError(Exception):
    """Reverb API call failed."""
    def __init__(self, message, status_code=None, response_body=None, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.response_body = response_body
        self.retry_after = retry_after


def _retry_after_sec(value) -> float | None:
    """Seconds from a Retry-After header (number form only)."""
    try:
        sec = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return sec if sec > 0 else None


class ReverbAdapter(BaseStoreAdapter):
    """Reverb API adapter. Listings + order retrieval for managed stores."""

    def __init__(self, store):
        super().__init__(store)
        # Always production Reverb — we do not use sandbox.reverb.com.
        self._base_url = REVERB_API_BASE
        self._session = requests.Session()
        self._session.headers.update(HEADERS)
        if self._token:
            self._session.headers["Authorization"] = f"Bearer {self._token}"

    def _request(self, method, path, json=None, params=None, timeout=30):
        url = path if str(path).startswith("http") else f"{self._base_url}{path}"
        try:
            resp = self._session.request(
                method, url, json=json, params=params, timeout=timeout,
            )
        except requests.RequestException as e:
            raise ReverbAPIError(str(e))
        if resp.status_code >= 400:
            detail = ""
            try:
                body = resp.json() if resp.text else {}
                if isinstance(body, dict):
                    detail = (
                        body.get("message")
                        or body.get("error")
                        or body.get("detail")
                        or ""
                    )
                    if not detail and isinstance(body.get("errors"), dict):
                        detail = "; ".join(
                            f"{k}: {v}" for k, v in body["errors"].items()
                        )
            except Exception:  # noqa: BLE001
                detail = (resp.text or "")[:300]
            msg = f"Reverb API {method} {path}: {resp.status_code}"
            if detail:
                msg = f"{msg} — {detail}"
            raise ReverbAPIError(
                msg,
                status_code=resp.status_code,
                response_body=resp.text[:500] if resp.text else None,
                retry_after=_retry_after_sec(resp.headers.get("Retry-After")),
            )
        return resp.json() if resp.text else None

    def validate_connection(self):
        """Validate API token by calling /api/shop."""
        if not self._token or len(str(self._token)) < 10:
            return False
        try:
            self._request("GET", "/api/shop")
            return True
        except ReverbAPIError:
            return False

    def lookup_listing_by_sku(self, sku: str) -> str | None:
        """Find listing ID by SKU. Returns listing ID (UUID) or None."""
        try:
            listings = self.find_listings_by_sku(sku)
        except ReverbAPIError:
            return None
        if not listings:
            return None
        first = listings[0]
        lid = first.get("id") or first.get("uuid") if isinstance(first, dict) else None
        return str(lid) if lid else None

    def find_listings_by_sku(self, sku: str) -> list[dict]:
        """GET /api/my/listings?sku=…&state=all — live + draft matches."""
        text = (sku or "").strip()
        if not text:
            return []
        data = self._request(
            "GET",
            f"/api/my/listings?sku={quote(text)}&state=all",
        )
        if not data:
            return []
        listings = data.get("listings")
        if not listings and isinstance(data.get("_embedded"), dict):
            listings = data["_embedded"].get("listings")
        if not isinstance(listings, list):
            return []
        return [row for row in listings if isinstance(row, dict)]

    def get_orders_selling(
        self,
        *,
        endpoint: str = "all",
        updated_start_date: str | None = None,
        updated_end_date: str | None = None,
        page: int | None = None,
        extra_query: dict | None = None,
    ) -> dict:
        """
        GET /api/my/orders/selling/{all|unpaid|awaiting_shipment}.

        ``updated_start_date`` / ``updated_end_date`` are ISO 8601 UTC strings.
        Pagination: pass ``page`` when the API accepts it; also follow
        ``_links.next.href`` from the previous response when available.
        """
        if endpoint not in _ORDER_LIST_ENDPOINTS:
            raise ValueError(f"Unsupported Reverb order endpoint: {endpoint!r}")
        params: dict = {}
        if updated_start_date:
            params["updated_start_date"] = updated_start_date
        if updated_end_date:
            params["updated_end_date"] = updated_end_date
        if page is not None:
            params["page"] = int(page)
        if extra_query:
            for key, value in extra_query.items():
                if value is not None:
                    params[key] = value
        path = f"/api/my/orders/selling/{endpoint}"
        data = self._request("GET", path, params=params or None)
        return data if isinstance(data, dict) else {"orders": []}

    def get_order_selling(self, order_id: str) -> dict | None:
        """GET /api/my/orders/selling/{order_id}."""
        oid = (order_id or "").strip()
        if not oid:
            return None
        data = self._request("GET", f"/api/my/orders/selling/{quote(oid)}")
        return data if isinstance(data, dict) else None

    def iter_orders_selling_all(
        self,
        *,
        endpoint: str = "all",
        updated_start_date: str | None = None,
        updated_end_date: str | None = None,
        max_pages: int = 100,
    ):
        """
        Yield every order from selling/all (or another ``endpoint``) across pages.

        Prefers HAL ``_links.next.href`` when present; otherwise increments
        ``page`` until ``current_page >= total_pages`` or a page returns no orders.
        """
        page = 1
        next_url = None
        for _ in range(max_pages):
            if next_url:
                data = self._request("GET", next_url)
            else:
                data = self.get_orders_selling(
                    endpoint=endpoint,
                    updated_start_date=updated_start_date,
                    updated_end_date=updated_end_date,
                    page=page,
                )
            if not isinstance(data, dict):
                break
            orders = data.get("orders")
            if not isinstance(orders, list):
                embedded = data.get("_embedded")
                orders = embedded.get("orders") if isinstance(embedded, dict) else None
            if not isinstance(orders, list):
                orders = []
            for order in orders:
                if isinstance(order, dict):
                    yield order

            links = data.get("_links") if isinstance(data.get("_links"), dict) else {}
            next_link = links.get("next") if isinstance(links, dict) else None
            next_href = None
            if isinstance(next_link, dict):
                next_href = next_link.get("href")
            elif isinstance(next_link, str):
                next_href = next_link

            current = int(data.get("current_page") or page or 1)
            total_pages = int(data.get("total_pages") or current)

            if next_href:
                next_url = next_href
                page = current + 1
                continue

            next_url = None
            if current >= total_pages or not orders:
                break
            page = current + 1

    # --- Conversations / messages (Tickets) -------------------------------- #

    def list_conversations(self, *, unread_only: bool = False, page: int | None = None) -> dict:
        """GET /api/my/conversations."""
        params: dict = {}
        if unread_only:
            params["unread_only"] = "true"
        if page is not None:
            params["page"] = int(page)
        data = self._request("GET", "/api/my/conversations", params=params or None)
        return data if isinstance(data, dict) else {"conversations": []}

    def get_conversation(self, conversation_id: str) -> dict | None:
        """GET /api/my/conversations/{id} — includes messages."""
        cid = str(conversation_id or "").strip()
        if not cid:
            return None
        data = self._request("GET", f"/api/my/conversations/{quote(cid)}")
        return data if isinstance(data, dict) else None

    def mark_conversation_read(self, conversation_id: str) -> bool:
        """PUT /api/my/conversations/{id} with ``{"read": true}``."""
        cid = str(conversation_id or "").strip()
        if not cid:
            return False
        self._request("PUT", f"/api/my/conversations/{quote(cid)}", json={"read": True})
        return True

    def reply_to_conversation(self, conversation_id: str, body: str) -> dict | None:
        """POST /api/my/conversations/{id}/messages with ``{"body": "..."}``."""
        cid = str(conversation_id or "").strip()
        text = (body or "").strip()
        if not cid or not text:
            raise ValueError("conversation_id and body are required")
        data = self._request(
            "POST",
            f"/api/my/conversations/{quote(cid)}/messages",
            json={"body": text},
        )
        return data if isinstance(data, dict) else None

    def iter_conversations(self, *, unread_only: bool = False, max_pages: int = 50):
        """Yield conversation summary objects across pages."""
        page = 1
        next_url = None
        for _ in range(max_pages):
            if next_url:
                data = self._request("GET", next_url)
            else:
                data = self.list_conversations(unread_only=unread_only, page=page)
            if not isinstance(data, dict):
                break
            conversations = data.get("conversations")
            if not isinstance(conversations, list):
                embedded = data.get("_embedded")
                conversations = (
                    embedded.get("conversations") if isinstance(embedded, dict) else None
                )
            if not isinstance(conversations, list):
                conversations = []
            for conv in conversations:
                if isinstance(conv, dict):
                    yield conv

            links = data.get("_links") if isinstance(data.get("_links"), dict) else {}
            next_link = links.get("next") if isinstance(links, dict) else None
            next_href = None
            if isinstance(next_link, dict):
                next_href = next_link.get("href")
            elif isinstance(next_link, str):
                next_href = next_link

            current = int(data.get("current_page") or page or 1)
            total_pages = int(data.get("total_pages") or current)

            if next_href:
                next_url = next_href
                page = current + 1
                continue

            next_url = None
            if current >= total_pages or not conversations:
                break
            page = current + 1

    def create_product(self, sku, title, price, stock, **kwargs):
        """Create a Reverb listing via POST /api/listings.

        Prefer ``create_listing(payload)`` with a full Reverb body. This thin
        wrapper exists for BaseStoreAdapter compatibility.
        """
        body = {
            "sku": sku,
            "title": title,
            "price": {
                "amount": str(Decimal(str(price)).quantize(Decimal("0.01"))),
                "currency": kwargs.get("currency", "USD"),
            },
            "has_inventory": True,
            "inventory": max(0, int(stock or 0)),
            "make": kwargs.get("make") or "Unknown",
            "model": kwargs.get("model") or title or "Unknown",
            "publish": bool(kwargs.get("publish", True)),
        }
        if kwargs.get("description"):
            body["description"] = kwargs["description"]
        if kwargs.get("condition_uuid"):
            body["condition"] = {"uuid": kwargs["condition_uuid"]}
        if kwargs.get("category_uuid"):
            body["categories"] = [{"uuid": kwargs["category_uuid"]}]
        if kwargs.get("photos"):
            body["photos"] = list(kwargs["photos"])
        return self.create_listing(body)

    def create_listing(self, payload: dict) -> dict:
        """POST /api/listings — create (and optionally publish) a listing."""
        data = self._request("POST", "/api/listings", json=payload or {})
        return data if isinstance(data, dict) else {"raw": data}

    def publish_listing(self, listing_id: str) -> dict | None:
        """PUT /api/listings/{id} with state published if still a draft."""
        lid = str(listing_id or "").strip()
        if not lid:
            raise ValueError("listing_id is required")
        data = self._request(
            "PUT",
            f"/api/listings/{quote(lid)}",
            json={"state": {"slug": "live"}},
        )
        return data if isinstance(data, dict) else None

    def list_listing_conditions(self) -> list:
        """GET /api/listing_conditions — condition UUID catalog."""
        data = self._request("GET", "/api/listing_conditions")
        if isinstance(data, dict):
            conditions = data.get("conditions") or data.get("listing_conditions")
            if isinstance(conditions, list):
                return conditions
            embedded = data.get("_embedded")
            if isinstance(embedded, dict):
                conditions = embedded.get("conditions") or embedded.get("listing_conditions")
                if isinstance(conditions, list):
                    return conditions
        return data if isinstance(data, list) else []

    def list_categories_flat(self) -> list:
        """GET /api/categories/flat — category UUID + full_name catalog."""
        data = self._request("GET", "/api/categories/flat")
        if isinstance(data, dict):
            categories = data.get("categories")
            if isinstance(categories, list):
                return categories
            embedded = data.get("_embedded")
            if isinstance(embedded, dict):
                categories = embedded.get("categories")
                if isinstance(categories, list):
                    return categories
        return data if isinstance(data, list) else []

    def update_product(self, external_id, price=None, stock=None, **kwargs):
        """Update listing price and/or inventory. PUT /api/listings/{id}."""
        body = {}
        if price is not None:
            amt = str(Decimal(str(price)).quantize(Decimal("0.01")))
            body["price"] = {"amount": amt, "currency": kwargs.get("currency", "USD")}
        if stock is not None:
            body["inventory"] = max(0, int(stock))
            body["has_inventory"] = True
        if not body:
            return None
        self._paced_update(f"/api/listings/{external_id}", body)
        return True

    def _pace_key(self) -> str:
        return reverb_pacer.account_key(self._token, getattr(self.store, "id", None))

    def _push_stopped(self) -> bool:
        store_id = getattr(self.store, "id", None)
        if not store_id:
            return False
        try:
            from sync.push_listings_cancel import should_abort_push_listings

            return should_abort_push_listings(str(store_id))
        except Exception:  # noqa: BLE001 - a cache error must not stop the push
            return False

    def _paced_update(self, path: str, body: dict, *, sleep=None):
        """PUT one listing update, paced per Reverb account (see ``reverb_pacer``).

        On 429 every worker pauses this account, then the same update is retried.
        """
        sleep = sleep or time.sleep
        key = self._pace_key()
        attempt = 0
        while True:
            try:
                reverb_pacer.wait_for_slot(key, should_abort=self._push_stopped, sleep=sleep)
            except reverb_pacer.ReverbPushStopped as exc:
                raise ReverbAPIError(str(exc)) from exc
            try:
                return self._request("PUT", path, json=body)
            except ReverbAPIError as exc:
                if exc.status_code != 429 or attempt >= UPDATE_429_RETRIES:
                    raise
                attempt += 1
                wait = min(exc.retry_after or UPDATE_429_DEFAULT_WAIT_SEC, UPDATE_429_MAX_WAIT_SEC)
                logger.warning(
                    "Reverb answered 429 on a price/stock update; pausing this account %.0f s (retry %d of %d).",
                    wait, attempt, UPDATE_429_RETRIES,
                )
                if reverb_pacer.enabled():
                    reverb_pacer.block_for(key, wait)
                else:
                    sleep(wait)

    def update_inventory(self, external_id, stock):
        """Update only stock."""
        return self.update_product(external_id, stock=stock)

    def delete_product(self, external_id):
        """Remove listing from Reverb.

        Live listings: PUT /api/my/listings/{id}/state/end with reason not_sold.
        Drafts cannot be "ended" (Reverb returns 422) — DELETE /api/listings/{id}.
        """
        lid = str(external_id or "").strip()
        if not lid:
            raise ValueError("listing id is required")

        state_slug = ""
        try:
            data = self._request("GET", f"/api/listings/{quote(lid)}")
            if isinstance(data, dict):
                state = data.get("state")
                if isinstance(state, dict):
                    state_slug = str(state.get("slug") or state.get("name") or "").lower()
                elif state:
                    state_slug = str(state).lower()
        except ReverbAPIError:
            state_slug = ""

        # Drafts / unpublished → delete resource; live → end listing
        if state_slug in ("draft", "unpublished", "pending"):
            self._request("DELETE", f"/api/listings/{quote(lid)}")
            return True

        try:
            self._request(
                "PUT",
                f"/api/my/listings/{quote(lid)}/state/end",
                json={"reason": "not_sold"},
            )
            return True
        except ReverbAPIError as exc:
            # Already ended, or was actually a draft — try DELETE as fallback
            if exc.status_code in (404, 406, 422):
                try:
                    self._request("DELETE", f"/api/listings/{quote(lid)}")
                    return True
                except ReverbAPIError as del_exc:
                    # If already gone, treat as success for local cleanup
                    if del_exc.status_code == 404:
                        return True
                    raise
            raise

    def create_seller_refund_request(
        self,
        order_number: str,
        *,
        reason: str,
        amount: str,
        currency: str = "USD",
        state: str = "approved",
        note_to_buyer: str = "",
    ) -> dict | None:
        """POST /api/my/orders/selling/{order_number}/refund_requests.

        Seller-initiated refund (used to cancel a paid order). ``reason`` must be
        one of Reverb's documented codes (e.g. sold_elsewhere, accidental_order).
        """
        oid = str(order_number or "").strip()
        if not oid:
            raise ValueError("order_number is required")
        body = {
            "state": state or "approved",
            "reason": reason,
            "refund_amount": {
                "amount": str(amount),
                "currency": (currency or "USD").upper(),
            },
        }
        if note_to_buyer:
            body["note_to_buyer"] = note_to_buyer
        return self._request(
            "POST",
            f"/api/my/orders/selling/{quote(oid)}/refund_requests",
            json=body,
        )

    def list_shipping_providers(self):
        """GET /api/shipping/providers: the carrier names Reverb accepts on ship."""
        return self._request("GET", "/api/shipping/providers")

    def ship_order(
        self,
        order_number: str,
        *,
        provider: str,
        tracking_number: str,
        send_notification: bool = True,
    ) -> dict | None:
        """POST /api/my/orders/selling/{order_number}/ship (Reverb "Ship Orders" guide).

        ``provider`` must be one of the names from ``list_shipping_providers``.
        ``send_notification`` emails the buyer that the item has shipped.
        """
        oid = str(order_number or "").strip()
        if not oid:
            raise ValueError("order_number is required")
        return self._request(
            "POST",
            f"/api/my/orders/selling/{quote(oid)}/ship",
            json={
                "provider": provider,
                "tracking_number": tracking_number,
                "send_notification": bool(send_notification),
            },
        )
