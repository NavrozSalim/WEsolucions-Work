"""The four statuses of an order in a US store that buys by itself, as the owner wants them (2027-01-01):

- Ready to buy: the order has its vendor link and nothing is wrong. Also while it is checked or being bought.
- Purchased: bought at the vendor, its tracking is not on the marketplace yet.
- Completed: the tracking is on the marketplace (the bot, or "Mark uploaded"), or the marketplace says it is shipped.
- Needs attention: something failed: no vendor link, a loss, out of stock, the purchase, the vendor cancelled, the upload.

An order that is cancelled, refunded, not paid yet or only kept for the record has none of them.
The Orders page works it out the same way in ``frontend/src/pages/Orders/usStatus.js``: change both.
"""
from .models import OrderStatus, PurchaseCheckStatus, PurchaseStatus, TrackingStatus

READY, PURCHASED, COMPLETED, ATTENTION = 'ready', 'purchased', 'completed', 'attention'
LABELS = {READY: 'Ready to buy', PURCHASED: 'Purchased', COMPLETED: 'Completed', ATTENTION: 'Needs attention'}
SHIPPED = (OrderStatus.SENT, OrderStatus.SHIPPING_SUBMITTED, OrderStatus.SHIPPING_COMPLETE)
UPLOADED = ('manual', 'verified', 'already')
UPLOAD_FAILED = ('failed', 'not_verified')


def has_us_statuses(store) -> bool:
    return bool(store is not None and store.region == 'USA' and store.auto_buy_vendor)


def takes_only_open_orders(store) -> bool:
    """A US store that buys by itself gets only the orders that wait for shipment, and every one of them whatever its date
    (the owner's rule, 2027-01-01). Here for the stores that are connected to Reverb or Etsy directly; the orders file of a
    fetch laptop has only these orders anyway."""
    return has_us_statuses(store)


def us_status(order, check) -> str:
    """One of the four, or ''. Reads ``order.trackings``: prefetch it for a list."""
    from .order_file_import import is_waiting_for_payment

    if order.is_history or order.status in (OrderStatus.CANCELLED, OrderStatus.REFUNDED):
        return ''
    uploads = {t.upload_status for t in order.trackings.all() if t.replaced_at is None}
    if order.status in SHIPPED or uploads.intersection(UPLOADED):
        return COMPLETED
    if is_waiting_for_payment(order):
        return ''
    if check is None:
        return ATTENTION
    if check.purchase_status == PurchaseStatus.PURCHASED:
        wrong = check.tracking_status == TrackingStatus.CANCELLED or uploads.intersection(UPLOAD_FAILED)
        return ATTENTION if wrong else PURCHASED
    if check.purchase_status in (PurchaseStatus.QUEUED, PurchaseStatus.PURCHASING):
        return READY
    if check.purchase_status == PurchaseStatus.FAILED or check.status == PurchaseCheckStatus.BLOCKED:
        return ATTENTION
    return READY
